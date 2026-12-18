"""checks.anticheat-checker: the shipped `rime-anticheat check` against fake machines.

    python3 -I anticheat-checker.py RIME-ANTICHEAT FIXTURES.json

FIXTURES (nix/tests/anticheat.nix): kernel (the vendor bzImage), modules (a module tree holding /lib/modules/<rel>
with real signed modules), rel, ub (Universal Blue's DER certificate), fedora / rime (TEST certificates with
Fedora's and an unlisted subject). Each test builds a tree, sets RIME_ANTICHEAT_ROOT and runs the program; a passing
machine must say ready, and every way a requirement can be missed must turn exactly that line to FAIL.
"""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

PROG = sys.argv.pop(1)
with open(sys.argv.pop(1)) as _f:
    FX = json.load(_f)
EFI_GLOBAL = "8be4df61-93ca-11d2-aa0d-00e098032b8c"
DB_GUID = "d719b2cb-3d3a-4596-a3bc-dad00e67656f"
X509 = bytes.fromhex("a159c0a5e494a74a87b5ab155c2bf072")
PARAMS = "lockdown=integrity module.sig_enforce=1 sysctl.kernel.kexec_load_disabled=1 intel_iommu=on iommu.passthrough=0"


def slurp(p):
    with open(p, "rb") as f:
        return f.read()


def esl(certs):
    out = b""
    for c in certs:
        sig = b"\0" * 16 + c
        out += X509 + struct.pack("<III", 28 + len(sig), 0, len(sig)) + sig
    return out


def event_log(events):
    """A TCG2 crypto-agile log: the Spec ID event (SHA-256 only), then (pcr, type, data) events."""
    spec = b"Spec ID Event03\0" + struct.pack("<IBBBBI", 0, 0, 2, 0, 2, 1) + struct.pack("<HH", 0x0B, 32) + b"\0"
    out = struct.pack("<II20sI", 0, 3, b"\0" * 20, len(spec)) + spec
    for pcr, etype, data in events:
        out += struct.pack("<III", pcr, etype, 1) + struct.pack("<H", 0x0B) + b"\0" * 32
        out += struct.pack("<I", len(data)) + data
    return out


class Machine:
    """A tree that passes every requirement; each test breaks one thing."""

    def __init__(self):
        self.root = tempfile.mkdtemp(prefix="rime-ac-")
        self.cmdline = "BOOT_IMAGE=/rime/nixos/x init=/nix/store/x/init quiet " + PARAMS
        self.files = {
            f"sys/firmware/efi/efivars/SecureBoot-{EFI_GLOBAL}": b"\x06\0\0\0\x01",
            f"sys/firmware/efi/efivars/SetupMode-{EFI_GLOBAL}": b"\x06\0\0\0\x00",
            "sys/class/tpm/tpm0/tpm_version_major": "2\n",
            "proc/sys/kernel/osrelease": FX["rel"] + "\n",
            "proc/modules": "nvidia 1 0 - Live 0x0\nntsync 1 0 - Live 0x0\n",
            "sys/module/module/parameters/sig_enforce": "Y\n",
            "sys/firmware/efi/mok-variables/MokListRT": esl([slurp(FX["fedora"]), slurp(FX["ub"])]),
            "sys/kernel/security/tpm0/binary_bios_measurements": event_log([
                (8, 0x0D, b"grub_cmd: linux /rime/nixos/k " + PARAMS.encode() + b"\0"),
                (9, 0x0D, b"/rime/nixos/k\0"),
                (8, 0x0D, b"kernel_cmdline: /rime/nixos/k " + PARAMS.encode() + b"\0"),
            ]),
            "sys/class/iommu/dmar0/.keep": "",
            "sys/kernel/iommu_groups/0/type": "DMA-FQ\n",
            "sys/kernel/iommu_groups/1/type": "identity\n",
            "sys/kernel/security/lockdown": "none [integrity] confidentiality\n",
            "proc/sys/kernel/kexec_load_disabled": "1\n",
            "sys/kernel/security/lsm": "lockdown,capability,landlock,yama,bpf\n",
        }
        self.kernel = FX["kernel"]

    def run(self, *argv):
        """`check --json`'s document (plus rc), or with argv the (rc, stderr) of that command."""
        for rel, data in {**self.files, "proc/cmdline": self.cmdline + "\n"}.items():
            p = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb" if isinstance(data, bytes) else "w") as f:
                f.write(data)
        os.makedirs(os.path.join(self.root, "run", "booted-system"), exist_ok=True)
        os.symlink(self.kernel, os.path.join(self.root, "run", "booted-system", "kernel"))
        os.makedirs(os.path.join(self.root, "lib", "modules"), exist_ok=True)
        os.symlink(os.path.join(FX["modules"], "lib", "modules", FX["rel"]),
                   os.path.join(self.root, "lib", "modules", FX["rel"]))
        r = subprocess.run([PROG, *(argv or ("check", "--json"))], capture_output=True, text=True,
                           env={"RIME_ANTICHEAT_ROOT": self.root, "PATH": "/no-path"})
        if argv:
            return r.returncode, r.stderr
        doc = json.loads(r.stdout)
        doc["rc"] = r.returncode
        doc["by"] = {c["key"]: c for c in doc["checks"]}
        return doc


class CheckerTest(unittest.TestCase):
    def setUp(self):
        self.m = Machine()
        self.addCleanup(shutil.rmtree, self.m.root, True)

    def result(self, doc, key):
        return doc["by"][key]["result"]

    def assert_only(self, doc, key):
        """Exactly `key` fails, and the machine is not ready."""
        bad = {k: c["detail"] for k, c in doc["by"].items() if c["result"] != "pass"}
        self.assertEqual(list(bad), [key], bad)
        self.assertFalse(doc["ready"])
        self.assertEqual(doc["rc"], 1)

    def test_a_machine_that_meets_every_requirement_is_ready(self):
        doc = self.m.run()
        bad = {k: c["detail"] for k, c in doc["by"].items() if c["result"] != "pass"}
        self.assertEqual(bad, {})
        self.assertTrue(doc["ready"])
        self.assertEqual(doc["rc"], 0)
        self.assertEqual(len(doc["checks"]), 11)
        self.assertEqual(doc["by"]["modules"]["detail"],
                         "1 by 'Build time autogenerated kernel key'; 1 by 'ublue kernel'")

    def test_secure_boot_off(self):
        self.m.files[f"sys/firmware/efi/efivars/SecureBoot-{EFI_GLOBAL}"] = b"\x06\0\0\0\x00"
        self.assert_only(self.m.run(), "secure-boot")

    def test_no_tpm2(self):
        self.m.files["sys/class/tpm/tpm0/tpm_version_major"] = "1\n"
        self.assert_only(self.m.run(), "tpm")

    def test_another_kernel_image(self):
        d = os.path.join(self.m.root, "other-bzImage")
        with open(d, "wb") as f:
            f.write(b"not the vendor image")
        self.m.kernel = d
        self.assert_only(self.m.run(), "kernel")

    def test_an_unsigned_module_loaded(self):
        self.m.files["proc/modules"] += "rime_not_a_module 1 0 - Live 0x0\n"
        self.assert_only(self.m.run(), "modules")

    def test_sig_enforce_off(self):
        self.m.files["sys/module/module/parameters/sig_enforce"] = "N\n"
        self.assert_only(self.m.run(), "sig-enforce")

    def test_an_unlisted_mok_enrolled(self):
        certs = [slurp(FX[k]) for k in ("fedora", "ub", "rime")]
        self.m.files["sys/firmware/efi/mok-variables/MokListRT"] = esl(certs)
        doc = self.m.run()
        self.assert_only(doc, "mok")
        self.assertIn("NOT well-known", doc["by"]["mok"]["detail"])

    def test_no_kernel_command_line_measured(self):
        self.m.files["sys/kernel/security/tpm0/binary_bios_measurements"] = event_log([(9, 0x0D, b"/k\0")])
        self.assert_only(self.m.run(), "measured-boot")

    def test_iommu_in_passthrough(self):
        self.m.cmdline = self.m.cmdline.replace("iommu.passthrough=0", "iommu.passthrough=1")
        self.assert_only(self.m.run(), "iommu")

    def test_every_iommu_group_identity(self):
        self.m.files["sys/kernel/iommu_groups/0/type"] = "identity\n"
        self.assert_only(self.m.run(), "iommu")

    def test_lockdown_none(self):
        self.m.files["sys/kernel/security/lockdown"] = "[none] integrity confidentiality\n"
        self.assert_only(self.m.run(), "lockdown")

    def test_lockdown_not_from_the_command_line(self):
        self.m.cmdline = self.m.cmdline.replace("lockdown=integrity ", "")
        self.assert_only(self.m.run(), "lockdown")

    def test_kexec_allowed(self):
        self.m.files["proc/sys/kernel/kexec_load_disabled"] = "0\n"
        self.assert_only(self.m.run(), "kexec")

    def test_kexec_not_disabled_at_boot(self):
        self.m.cmdline = self.m.cmdline.replace("sysctl.kernel.kexec_load_disabled=1 ", "")
        self.assert_only(self.m.run(), "kexec")

    def test_no_bpf_lsm(self):
        self.m.files["sys/kernel/security/lsm"] = "lockdown,capability,landlock,yama\n"
        self.assert_only(self.m.run(), "bpf-lsm")



class BootOnceTest(unittest.TestCase):
    """boot-once writes nothing when shim could not verify the game kernel. The tests run unprivileged, so a
    boot-once that passes the key gate stops at the root check (rc 3) instead: that is how passing it shows."""

    def setUp(self):
        self.m = Machine()
        self.addCleanup(shutil.rmtree, self.m.root, True)

    def test_refused_under_secure_boot_without_universal_blues_certificate(self):
        self.m.files["sys/firmware/efi/mok-variables/MokListRT"] = esl([slurp(FX["fedora"]), slurp(FX["rime"])])
        rc, err = self.m.run("boot-once")
        self.assertEqual(rc, 4, err)
        self.assertIn("Universal Blue's kernel certificate is not enrolled", err)
        self.assertIn("mokutil --import /etc/rime/anticheat/ub-kernel-signing.der", err)

    def test_refused_when_no_key_list_can_be_read(self):
        del self.m.files["sys/firmware/efi/mok-variables/MokListRT"]
        rc, err = self.m.run("boot-once")
        self.assertEqual(rc, 4, err)
        self.assertIn("neither the MOK list nor the firmware's db could be read", err)

    def test_passes_the_gate_with_the_certificate_as_a_mok(self):
        rc, err = self.m.run("boot-once")
        self.assertEqual(rc, 3, err)
        self.assertIn("run it with sudo", err)

    def test_passes_the_gate_with_the_certificate_in_db(self):
        self.m.files["sys/firmware/efi/mok-variables/MokListRT"] = esl([slurp(FX["fedora"])])
        self.m.files[f"sys/firmware/efi/efivars/db-{DB_GUID}"] = b"\x27\0\0\0" + esl([slurp(FX["ub"])])
        rc, err = self.m.run("boot-once")
        self.assertEqual(rc, 3, err)

    def test_secure_boot_off_needs_no_key(self):
        self.m.files[f"sys/firmware/efi/efivars/SecureBoot-{EFI_GLOBAL}"] = b"\x06\0\0\0\x00"
        self.m.files["sys/firmware/efi/mok-variables/MokListRT"] = esl([slurp(FX["fedora"])])
        rc, err = self.m.run("boot-once")
        self.assertEqual(rc, 3, err)

    def test_cancel_is_never_gated(self):
        self.m.files["sys/firmware/efi/mok-variables/MokListRT"] = esl([slurp(FX["fedora"])])
        rc, err = self.m.run("cancel")
        self.assertEqual(rc, 3, err)

if __name__ == "__main__":
    unittest.main(verbosity=2)
