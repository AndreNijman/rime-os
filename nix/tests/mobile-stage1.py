#!/usr/bin/env python3
"""Boot a set's own ramdisk in an emulated arm64 machine and hold its storage guard to the disk's contents.

usage: mobile-stage1.py SET CHECKER-DIR KERNEL MODULES-CPIO RESCUE-SET UNATTENDED-RESCUE-SET
       mobile-stage1.py SET CHECKER-DIR KERNEL - rime     start the whole phone system once (mobile-image-boot)

The machine carries the Pixel 7a's board name and a disk laid out like the phone's. The set's root image has a
stand-in system whose init writes to every partition it can and reports; the disk is then compared from outside, so
the guard is judged by what changed on it and not only by what the guest says. MODULES-CPIO is appended for a kernel
without the disk driver built in, and holds /test-init.
"""
import concurrent.futures
import hashlib
import os
import re
import struct
import subprocess
import sys
import tempfile

SET, MODULES, KERNEL, EXTRA = sys.argv[1:5]
WHOLE_SYSTEM = sys.argv[5:] == ["rime"]
sys.path.insert(0, MODULES)
import rime_mobile_images as images

DEV = images.load_device()
MIB = 1 << 20
SMALL = ["boot_a", "boot_b", "efs", "persist", "modem_userdata"]
GROWTH = 128 * MIB


def make_disk(path, partitions):
    """A GPT disk; partitions is [(name, size, content file or None)]. Returns {name: (offset, size)}."""
    script, where, start = "label: gpt\n", {}, MIB
    for name, size, _ in partitions:
        script += f"start={start // 512}, size={size // 512}, name={name}\n"
        where[name] = (start, size)
        start += size
    with open(path, "wb") as f:
        f.truncate(start + MIB)
    subprocess.run(["sfdisk", "-q", path], input=script.encode(), check=True)
    with open(path, "r+b") as disk:
        for name, size, content in partitions:
            disk.seek(where[name][0])
            if content:
                with open(content, "rb") as f:
                    while block := f.read(MIB):
                        disk.write(block)
            else:
                disk.write(name.encode().ljust(512, b"."))
    return where


def made_up_devinfo(path):
    """The bootloader's partition with a real 7a's version and slot bytes, on its first start of slot b."""
    data = bytearray(i * 7 % 251 for i in range(8192))
    data[:8] = b"DEVI\x03\x00\x13\x00"
    data[0x30:0x38] = bytes.fromhex("020a000002040000")
    with open(path, "wb") as f:
        f.write(data)


def digest(path, where):
    offset, size = where
    with open(path, "rb") as f:
        f.seek(offset)
        return hashlib.sha256(f.read(size)).hexdigest()


class Log(str):
    """A machine's console, and whether the machine ended by itself (.ended)."""


def bootconfig(text):
    """What the phone's bootloader appends to the ramdisk; the kernel shows it in /proc/bootconfig."""
    data = text.encode() + b"\0"
    data += b"\0" * (-len(data) % 4)
    return data + struct.pack("<II", len(data), sum(data)) + b"#BOOTCONFIG\n"


def boot(shared, name, compatible, slot, root, ramdisk="initrd", more="panic=-1"):
    work = os.path.join(shared, re.sub(r"\W+", "-", name))
    os.mkdir(work)
    main, other = os.path.join(work, "main.img"), os.path.join(work, "other.img")
    size = (os.path.getsize(root) + GROWTH + MIB - 1) // MIB * MIB
    layout = make_disk(main, [(p, MIB, None) for p in SMALL] + [("userdata", size, root)])
    made_up_devinfo(os.path.join(work, "devinfo"))
    # 8 KiB, as on the phone: the tool refuses any other size.
    layout_other = make_disk(other, [("bootloader_b", MIB, None), ("devinfo", 8192, os.path.join(work, "devinfo"))])
    before = {p: digest(main, layout[p]) for p in [*SMALL, "userdata"]} | {p: digest(other, layout_other[p]) for p in layout_other}

    machine = ["qemu-system-aarch64", "-machine", "virt,gic-version=3", "-cpu", "cortex-a76" if WHOLE_SYSTEM else "cortex-a72",
               "-smp", "4" if WHOLE_SYSTEM else "1", "-m", "3072" if WHOLE_SYSTEM else "1024", "-nographic", "-nodefaults", "-serial", "stdio", "-no-reboot", "-netdev", "user,id=n,restrict=on"]
    if not WHOLE_SYSTEM:
        machine += ["-device", "i6300esb", "-action", "watchdog=reset"]
    for disk in (main, other):
        machine += ["-drive", f"if=none,format=raw,cache=unsafe,file={disk},id={os.path.basename(disk)[:-4]}",
                    "-device", f"virtio-blk-pci,drive={os.path.basename(disk)[:-4]}"]
    tree = os.path.join(work, "virt.dtb")
    subprocess.run([*machine[:2], machine[2] + f",dumpdtb={tree}", *machine[3:]], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["fdtput", "-t", "s", tree, "/", "compatible", compatible, "linux,dummy-virt"], check=True)
    # The phone's bootloader uses bootconfig, which the phone's kernel has and the nixpkgs one has not.
    on_command_line = EXTRA != "-"
    initrd = os.path.join(work, "initrd")
    with open(os.path.join(shared, ramdisk), "rb") as f, open(initrd, "wb") as out:
        out.write(f.read())
        out.write(b"" if on_command_line else bootconfig(f'androidboot.slot_suffix = "{slot}"\n'))
    append = f"console=ttyAMA0 {more} " + (f"androidboot.slot_suffix={slot}" if on_command_line else "bootconfig") + (" rdinit=/test-init" if EXTRA != "-" else " rdinit=/init")
    with open(os.path.join(work, "log"), "w+b") as log:
        try:
            subprocess.run([*machine, "-dtb", tree, "-kernel", KERNEL, "-initrd", initrd, "-append", append],
                           stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=2700 if WHOLE_SYSTEM else 300, check=False)
            ended = True
        except subprocess.TimeoutExpired:
            ended = False
        log.seek(0)
        text = Log(log.read().decode("utf-8", "replace").replace("\r", ""))
        text.ended = ended
    changed = {p for p in before if digest(*((other, layout_other[p]) if p in layout_other else (main, layout[p]))) != before[p]}
    ro = {m[1]: m[2] for m in re.finditer(r"TEST ro (\S+) ([01])", text)}
    print(f"--- {name}\n" + "\n".join(line for line in text.splitlines() if "rime:" in line or "TEST" in line), flush=True)

    def expect(condition, message):
        if not condition:
            print(text[-6000:])
            sys.exit(f"FAIL {name}: {message}")
    return text, changed, ro, expect


def whole_system(work):
    """Rime itself, by way of the set's own kernel and ramdisk. The set's system has a unit that reports (boot-image.nix)."""
    text, changed, ro, expect = boot(work, "Rime", DEV["compatible"], "_b", os.path.join(SET, images.ROOT_FILE))
    expect("TEST rimed active" in text, "rimed is not running, or the system never came up")
    # The one unit that may fail: it refuses to write to this devinfo version (nix/mobile/slot-success).
    expect(re.search(r"TEST failed: rime-slot-success\.service$", text, re.MULTILINE), "another unit failed, or that one did not")
    expect("TEST store database loaded" in text, "the Nix database was not loaded")
    expect("TEST modules match" in text, "the modules are not the running kernel's")
    expect(changed == {"userdata"}, f"changed on disk: {sorted(changed)}")
    expect({p for p, v in ro.items() if v == "1"} == {"boot_a", "efs", "persist", "modem_userdata", "bootloader_b", "devinfo"}, f"read-only: {ro}")
    print("ok")


def unpack_ramdisk(directory, target):
    with open(os.path.join(directory, "vendor_kernel_boot.img"), "rb") as f:
        packed = images.parse_vendor(f.read(), "vendor_kernel_boot")["fragments"][0]["data"]
    with open(target, "wb") as f:
        f.write(images.lz4_legacy(packed, "ramdisk"))
        if EXTRA != "-":
            with open(EXTRA, "rb") as extra:
                f.write(extra.read())


def main():
    with tempfile.TemporaryDirectory() as work:
        images.check_set(SET)
        unpack_ramdisk(SET, os.path.join(work, "initrd"))
        if WHOLE_SYSTEM:
            whole_system(work)
            return
        rescue = sys.argv[5]
        for directory, initrd in ((rescue, "rescue-initrd"), (sys.argv[6], "alone-initrd")):
            images.check_set(directory, kind="rescue")
            unpack_ramdisk(directory, os.path.join(work, initrd))
        root = os.path.join(SET, images.ROOT_FILE)
        android = os.path.join(work, "android")
        with open(android, "wb") as f:
            f.write(b"F2FS" * MIB)
        ours, cheetah = DEV["compatible"], "google,gs201-cheetah"
        cases = {
            "a good phone starts Rime": (ours, "_b", root),
            "slot A stays in rescue": (ours, "_a", root),
            "another board stays in rescue": (cheetah, "_b", root),
            "Android's userdata is left alone": (ours, "_b", android),
            "a rescue image never starts Rime": (ours, "_b", root, "rescue-initrd"),
            "left alone in slot A": (ours, "_a", root, "alone-initrd", "panic=-1 rime.alone=20 rime.test=silent"),
            "a kernel that hangs": (ours, "_a", root, "alone-initrd", "panic=0 rime.test=hang"),
        }
        with concurrent.futures.ThreadPoolExecutor() as pool:
            runs = {name: pool.submit(boot, work, name, *case) for name, case in cases.items()}
        results = {name: run.result() for name, run in runs.items()}

    protected = {"boot_a", "efs", "persist", "modem_userdata", "bootloader_b", "devinfo"}
    text, changed, ro, expect = results["a good phone starts Rime"]
    expect("TEST system started" in text, "the system did not start")
    expect(changed == {"boot_b", "userdata", "devinfo"}, f"changed on disk: {sorted(changed)}")
    expect("devinfo version 3.19 is not confirmed for writing" in text, "the shipped slot tool refused for another reason")
    expect("TEST slot shipped 1 02040000" in text, "the shipped slot tool did not refuse, or wrote")
    expect("TEST slot confirmed 0 02060000 ro 1 1" in text, "the slot was not marked, or devinfo stayed writable")
    expect({p for p, v in ro.items() if v == "1"} == protected, f"read-only: {ro}")
    expect("TEST disk node absent" in text, "the whole-disk node is still there")
    grown = re.search(r"TEST root MiB (\d+)", text)
    expect(grown and int(grown[1]) * MIB > os.path.getsize(root) + GROWTH // 2, "the root file system did not grow")

    # In rescue nothing may change. userdata stays writable only where the image is on its own phone and slot.
    for name, reason, writable in (
        ("slot A stays in rescue", "started from slot '_a'", set()),
        ("another board stays in rescue", f"this board is '{cheetah}'", set()),
        ("Android's userdata is left alone", "not Rime", {"boot_b", "userdata"}),
        ("a rescue image never starts Rime", "this is a rescue image", set()),
    ):
        text, changed, ro, expect = results[name]
        expect(reason in text and "staying in rescue" in text, "no refusal")
        expect("TEST rescue shell answers" in text, "no root shell on the USB serial port")
        expect("TEST crash log mounted" in text, "no crash log in /sys/fs/pstore")
        expect("Restarting system with command 'bootloader'" in text, "reboot-to did not restart the machine with its word")
        expect(("TEST tools rescue-sleep.sh" in text) == ("rescue image" in name), "the wrong tools in the ramdisk")
        expect(not changed, f"changed on disk: {sorted(changed)}")
        expect({p for p, v in ro.items() if v == "1"} == (protected | {"boot_b", "userdata"}) - writable, f"read-only: {ro}")
    text, changed, ro, expect = results["left alone in slot A"]
    expect("started from slot '_a'" in text and "left alone, going to fastboot" in text, "it did not leave by itself")
    expect("Restarting system with command 'bootloader'" in text, "it did not restart with its word")
    expect(not changed, f"changed on disk: {sorted(changed)}")
    text, changed, ro, expect = results["a kernel that hangs"]
    expect("TEST hanging the kernel" in text and "Kernel panic" in text, "the kernel did not hang")
    expect("Rebooting in" not in text and "Restarting system" not in text, "something other than the watchdog restarted it")
    expect(text.ended, "it hung for good")
    expect(not changed, f"changed on disk: {sorted(changed)}")
    print("ok")


if __name__ == "__main__":
    main()
