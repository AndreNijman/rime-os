"""The checks on the BUILT phone kernel (./checks.nix, `mobile-kernel-gate`).

usage: gate.py KERNEL DEV MODULES RELEASE COMMITTED_CONFIG
Needs lz4, dtc, fdtget and fdtoverlay (dtc) and modinfo (kmod) on PATH. Prints what it measured; exits 1 naming every failure.
"""
import pathlib
import re
import subprocess
import sys
import tempfile

# The early-boot ramdisk carries no modules, so all of these must be built in.
BUILT_IN = """
BLK_DEV_INITRD RD_LZ4 BOOT_CONFIG DEVTMPFS CONFIGFS_FS EXT4_FS OVERLAY_FS EROFS_FS
SCSI_UFSHCD_PLATFORM SCSI_UFS_EXYNOS PHY_SAMSUNG_UFS BLK_DEV_SD
USB_DWC3_EXYNOS PHY_EXYNOS5_USBDRD USB_CONFIGFS_NCM USB_CONFIGFS_ACM
DRM_SIMPLEDRM FRAMEBUFFER_CONSOLE S3C2410_WATCHDOG PSTORE_RAM
MFD_MAX77759 NVMEM_MAX77759 NVMEM_REBOOT_MODE
CGROUPS AUTOFS_FS TMPFS_XATTR TMPFS_POSIX_ACL SECCOMP FHANDLE CRYPTO_USER_API_HASH
MODULE_SIG MODULE_SIG_ALL SECURITY_LANDLOCK SECURITY_YAMA SECURITY_LOCKDOWN_LSM
""".split()

# Modules the 7a's board file binds to, so a config change cannot lose the hardware without a word.
MODULES = """
panthor panel_samsung_s6e3fc5 gs_dsim_cmd gs_decon goodix_berlin_core goodix_berlin_spi hci_uart rfcomm
pwrseq_qcom_wcn ath11k_pci
max77759_charger max17042_battery cs40l26_vibra leds_lm3644 snd_soc_cs35l41_spi bcm4775x_gnss goodix_fp
trusty_core trusty_log trusty_ipc trusty_virtio gsa
gs201_aoc_rails gs201_aoc_sysmmu mailbox_wc aoc_core aoc_channel_dev aoc_alsa_dev aoc_char_dev
phy_gs201_pcie pci_pwrctrl_pwrseq pcie_gs201 pcie_gs201_cp cpif shm_ipc janeiro samsung_iommu samsung_iommu_group
imx386 lc898129 slg51002_regulator gpio_s2mpg13 gs201_csis phy_gs201_mipi_dcphy_rx
gs201_unused_blocks
""".split()

# What gs201-lynx-tpu.dtbo turns on, and nothing else.
TPU_NODES = """
/trusty /soc@0/gsa@17c90000 /soc@0/janeiro@1ce00000 /soc@0/sysmmu@1cc40000 /sysmmu-group
/soc@0/system-controller@18060000/power-domain@2900
""".split()

# Bring-up nodes: the boot image builder turns each on with an overlay, never the base device tree.
DISABLED_NODES = """
/trusty /soc@0/gsa@17c90000 /soc@0/sysmmu@1a090000 /soc@0/aoc@181d0000
/soc@0/mailbox@18300000 /soc@0/mailbox@18320000 /soc@0/mailbox@18340000
/soc@0/pcie@11920000 /soc@0/phy@11950000 /soc@0/usi@10da00c0
/soc@0/pcie@14520000 /soc@0/phy@14550000 /soc@0/sysmmu@145c0000
/soc@0/janeiro@1ce00000 /soc@0/sysmmu@1cc40000 /sysmmu-group
/soc@0/system-controller@18060000/power-domain@2900
/soc@0/dsi@1c2c0000 /soc@0/display-controller@1c240000
/firmware/power-management/pmic-2 /soc@0/csis@1a440000 /soc@0/csis@1a450000 /soc@0/csis@1a480000 /soc@0/phy@1a4f0000
/soc@0/usi@109000c0/i2c@10900000/camera@1a /soc@0/usi@109100c0/i2c@10910000/camera@1a
/soc@0/usi@109200c0/i2c@10920000/camera@1a /soc@0/usi@109700c0/i2c@10970000/pmic@75
""".split()

# Bluetooth loads the first at boot. Neither may bring the AoC with it: only the Wi-Fi start service starts that.
WAIT_FOR_AOC = ["pwrseq_qcom_wcn", "pcie_gs201"]
AOC_MODULES = {"aoc_core", "gsa", "trusty_core", "trusty_ipc", "trusty_virtio"}

BOOT_PARTITION = 64 * 1024 * 1024  # boot_b on the 7a

failures = []


def expect(ok, text):
    print(("ok    " if ok else "FAIL  ") + text)
    if not ok:
        failures.append(text)


def run(*argv):
    return subprocess.run(argv, check=True, capture_output=True, text=True).stdout.strip()


def statuses(dtb):
    """Every node's status property, by path."""
    found, path = {}, []
    for line in run("dtc", "-q", "-I", "dtb", "-O", "dts", dtb).splitlines():
        line = line.strip()
        if line.endswith("{"):
            path.append(line[:-1].split(":")[-1].strip().strip("/"))
        elif line == "};":
            path.pop()
        elif line.startswith("status = "):
            found["/".join(path) or "/"] = line.split('"')[1]
    return found


def main(kernel, dev, modules, release, committed):
    kernel, moddir = pathlib.Path(kernel), pathlib.Path(modules, "lib/modules", release)

    built = pathlib.Path(dev, "lib/modules", release, "build/.config").read_text().splitlines()
    expect(built == pathlib.Path(committed).read_text().splitlines(), "the kernel was built with the committed config")
    for option in BUILT_IN:
        expect(f"CONFIG_{option}=y" in built, f"CONFIG_{option}=y")

    image = (kernel / "Image").read_bytes()
    expect(image[0x38:0x3C] == b"ARM\x64", "Image is an uncompressed arm64 kernel")
    expect(f"Linux version {release} ".encode() in image, f"Image says it is {release}")
    packed = len(subprocess.run(["lz4", "-l", "-9", "-c", kernel / "Image"], check=True, capture_output=True).stdout)
    expect(packed < BOOT_PARTITION, f"Image: {len(image):,} bytes, {packed:,} as lz4, boot partition {BOOT_PARTITION:,}")

    dtb = kernel / "dtbs/exynos/google/gs201-lynx.dtb"
    expect(run("fdtget", dtb, "/", "compatible") == "google,gs201-lynx google,gs201", "device tree is the 7a's")
    bootargs = run("fdtget", dtb, "/chosen", "bootargs").split()
    expect("mem_sleep_default=s2idle" in bootargs, "suspend defaults to s2idle, not to firmware sleep")
    expect("reboot=panic_warm" in bootargs, "a panic restarts warm, which keeps its log")
    symbols = run("fdtget", "-p", dtb, "/__symbols__").splitlines()
    expect(len(symbols) > 100, f"device tree carries {len(symbols)} symbols for overlays")
    for node in DISABLED_NODES:
        expect(run("fdtget", "-d", "missing", dtb, node, "status") == "disabled", f"{node} is disabled")

    with tempfile.TemporaryDirectory() as tmp:
        applied = pathlib.Path(tmp, "applied.dtb")
        run("fdtoverlay", "-i", dtb, "-o", applied, dtb.with_name("gs201-lynx-tpu.dtbo"))
        before, after = statuses(dtb), statuses(applied)
    changed = {node for node in before.keys() | after.keys() if before.get(node) != after.get(node)}
    expect(changed == set(TPU_NODES), f"gs201-lynx-tpu.dtbo changes the status of the TPU's nodes only: {sorted(changed)}")
    expect(all(after.get(node) == "okay" for node in TPU_NODES), "gs201-lynx-tpu.dtbo turns every TPU node on")
    expect(run("fdtget", dtb, "/soc@0/gpu@28000000", "status") == "okay", "the GPU is enabled")

    files = {re.sub(r"\.ko.*", "", p.name).replace("-", "_"): p for p in moddir.rglob("*.ko*")}
    expect(len(files) > 1000, f"{len(files)} modules")
    for name in MODULES:
        expect(name in files, f"module {name}")
    for name in WAIT_FOR_AOC:
        needs, queue = set(), [name]
        while queue:
            for dep in run("modinfo", "-F", "depends", files[queue.pop()]).replace("-", "_").split(","):
                if dep and dep not in needs:
                    needs.add(dep)
                    queue.append(dep)
        expect(not needs & AOC_MODULES, f"{name} loads without the AoC (needs: {sorted(needs)})")
    unsigned = [n for n, p in files.items() if run("modinfo", "-F", "sig_id", p) != "PKCS#7"]
    expect(not unsigned, f"every module is signed (unsigned: {unsigned[:5]})")
    foreign = [n for n, p in files.items() if run("modinfo", "-F", "vermagic", p).split()[0] != release]
    expect(not foreign, f"every module is for {release} (others: {foreign[:5]})")
    expect((moddir / "modules.cer").stat().st_size > 0, "modules.cer holds the module certificates")

    if failures:
        sys.exit(f"GATE: FAIL ({len(failures)})\n  " + "\n  ".join(failures))
    print("GATE: PASS")


main(*sys.argv[1:])
