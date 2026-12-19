"""checks.anticheat-checker: the shipped `rime-anticheat check` against fake machines.

    python3 -I anticheat-checker.py RIME-ANTICHEAT FIXTURES.json

FIXTURES (nix/tests/anticheat.nix): kernel (the vendor bzImage), modules (a module tree holding /lib/modules/<rel>
with real signed modules), rel, ub (Universal Blue's DER certificate), fedora / rime (TEST certificates with
Fedora's subject, which is not Fedora's certificate, and an unlisted subject). Each test builds a tree, sets RIME_ANTICHEAT_ROOT and runs the program; a passing
machine must say ready, and every way a requirement can be missed must turn exactly that line to FAIL.
"""
import hashlib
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
    """A TCG2 crypto-agile log: the Spec ID event (SHA-256 only), then (pcr, type, data[, sha256 bytes]) events."""
    spec = b"Spec ID Event03\0" + struct.pack("<IBBBBI", 0, 0, 2, 0, 2, 1) + struct.pack("<HH", 0x0B, 32) + b"\0"
    out = struct.pack("<II20sI", 0, 3, b"\0" * 20, len(spec)) + spec
    for pcr, etype, data, *digest in events:
        out += struct.pack("<III", pcr, etype, 1) + struct.pack("<H", 0x0B) + (digest[0] if digest else b"\0" * 32)
        out += struct.pack("<I", len(data)) + data
    return out


TAIL = "init=/nix/store/x/init quiet " + PARAMS


class Machine:
    """A tree that passes every requirement; each test breaks one thing."""

    def __init__(self):
        self.root = tempfile.mkdtemp(prefix="rime-ac-")
        self.cmdline = "BOOT_IMAGE=/rime/nixos/k " + TAIL
        self.files = {
            f"sys/firmware/efi/efivars/SecureBoot-{EFI_GLOBAL}": b"\x06\0\0\0\x01",
            f"sys/firmware/efi/efivars/SetupMode-{EFI_GLOBAL}": b"\x06\0\0\0\x00",
            "sys/class/tpm/tpm0/tpm_version_major": "2\n",
            "proc/sys/kernel/osrelease": FX["rel"] + "\n",
            "proc/modules": "nvidia 1 0 - Live 0x0\nntsync 1 0 - Live 0x0\n",
            "sys/module/module/parameters/sig_enforce": "Y\n",
            "sys/firmware/efi/mok-variables/MokListRT": esl([slurp(FX["ub"])]),
            "sys/class/iommu/dmar0/.keep": "",
            "sys/kernel/iommu_groups/0/type": "DMA-FQ\n",
            "sys/kernel/iommu_groups/1/type": "identity\n",
            "sys/kernel/security/lockdown": "none [integrity] confidentiality\n",
            "proc/sys/kernel/kexec_load_disabled": "1\n",
            "sys/kernel/security/lsm": "lockdown,capability,landlock,yama,bpf\n",
        }
        self.kernel = FX["kernel"]
        self.measured = None  # the command line GRUB measured; None: this start's (self.cmdline)
        # What GRUB measures (nix/probe/ovmf/anticheat-nixos, boot2): the kernel file with its digest, the command
        # line, the initrd files. KERNEL stands for the digest of self.kernel, filled in by run().
        self.events = [
            (8, 0x0D, b"grub_cmd: linux /rime/nixos/k " + TAIL.encode() + b"\0"),
            (9, 0x0D, b"/rime/nixos/k\0", "KERNEL"),
            (8, 0x0D, "CMDLINE"),
            (8, 0x0D, b"grub_cmd: initrd /rime/nixos/u /rime/nixos/i\0"),
            (9, 0x0D, b"/rime/nixos/u\0"),
            (9, 0x0D, b"/rime/nixos/i\0"),
        ]

    def run(self, *argv):
        """`check --json`'s document (plus rc), or with argv the (rc, stderr) of that command."""
        files = dict(self.files)
        if self.events is not None:
            kd = hashlib.sha256(slurp(self.kernel)).digest()
            measured = self.measured or self.cmdline.removeprefix("BOOT_IMAGE=")
            cl = b"kernel_cmdline: " + measured.encode() + b"\0"
            files["sys/kernel/security/tpm0/binary_bios_measurements"] = event_log(
                [(e[0], e[1], cl if e[2] == "CMDLINE" else e[2]) + ((kd,) if e[3:] == ("KERNEL",) else e[3:])
                 for e in self.events])
        for rel, data in {**files, "proc/cmdline": self.cmdline + "\n"}.items():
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
        self.assertIn("the image GRUB loaded (/rime/nixos/k, PCR 9 event)", doc["by"]["kernel"]["detail"])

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
        certs = [slurp(FX[k]) for k in ("ub", "rime")]
        self.m.files["sys/firmware/efi/mok-variables/MokListRT"] = esl(certs)
        doc = self.m.run()
        self.assert_only(doc, "mok")
        self.assertEqual(doc["by"]["mok"]["result"], "fail")
        self.assertIn("NOT well-known", doc["by"]["mok"]["detail"])

    def test_a_subject_that_names_fedora_is_not_fedoras_certificate(self):
        # Anyone can write "Fedora Secure Boot CA" into a certificate's subject: it is never passed by name.
        self.m.files["sys/firmware/efi/mok-variables/MokListRT"] = esl([slurp(FX["ub"]), slurp(FX["fedora"])])
        doc = self.m.run()
        self.assert_only(doc, "mok")
        self.assertEqual(doc["by"]["mok"]["result"], "unknown")
        self.assertIn("is not a certificate Rime has measured: unconfirmed", doc["by"]["mok"]["detail"])

    def test_no_kernel_command_line_measured(self):
        self.m.events = [e for e in self.m.events if e[2] != "CMDLINE"]
        self.assert_only(self.m.run(), "measured-boot")

    def test_the_measured_command_line_is_not_this_starts(self):
        # The log holds a command line, but not the one this kernel was started with.
        self.m.measured = self.m.cmdline.removeprefix("BOOT_IMAGE=")
        self.m.cmdline = self.m.cmdline.replace(" quiet ", " ")
        doc = self.m.run()
        self.assert_only(doc, "measured-boot")
        self.assertIn("is not this start's (/proc/cmdline)", doc["by"]["measured-boot"]["detail"])

    def test_no_initrd_measured(self):
        self.m.events = [e for e in self.m.events if e[2] != b"/rime/nixos/i\0"]
        doc = self.m.run()
        self.assert_only(doc, "measured-boot")
        self.assertIn("no PCR 9 event for the initrd /rime/nixos/i", doc["by"]["measured-boot"]["detail"])

    def test_the_file_grub_loaded_is_not_the_vendor_image(self):
        # The store copy is the vendor's; the file GRUB measured is not: the kernel line follows what GRUB loaded.
        self.m.events = [e[:3] + ((b"\1" * 32,) if e[3:] == ("KERNEL",) else e[3:]) for e in self.m.events]
        doc = self.m.run()
        self.assert_only(doc, "kernel")
        self.assertIn("the image GRUB loaded (/rime/nixos/k, PCR 9 event)", doc["by"]["kernel"]["detail"])

    def test_without_the_event_log_the_kernel_line_says_what_it_hashed(self):
        self.m.events = None
        doc = self.m.run()
        self.assertEqual(doc["by"]["kernel"]["result"], "pass")
        self.assertIn("the store copy this system was built from (/run/booted-system/kernel), not the ESP copy",
                      doc["by"]["kernel"]["detail"])
        self.assertEqual(doc["by"]["measured-boot"]["result"], "fail")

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

    def test_the_refusal_states_what_enrolling_trusts_before_the_command(self):
        self.m.files["sys/firmware/efi/mok-variables/MokListRT"] = esl([slurp(FX["rime"])])
        rc, err = self.m.run("boot-once")
        self.assertEqual(rc, 4, err)
        trust = err.index("makes everything Universal Blue signs with that key trusted under Secure Boot")
        self.assertIn("Rime cannot revoke it", err)
        self.assertIn("sudo mokutil --delete with the certificate file it was enrolled from", err)
        self.assertLess(trust, err.index("mokutil --import"))

    def test_the_import_names_the_next_starts_certificate_until_it_is_in_etc(self):
        # Right after `rime anticheat enable` the system with the entry waits for the next start (a new kernel).
        self.m.files["sys/firmware/efi/mok-variables/MokListRT"] = esl([slurp(FX["rime"])])
        nxt = "nix/var/nix/profiles/system/etc/rime/anticheat/ub-kernel-signing.der"
        self.m.files[nxt] = slurp(FX["ub"])
        rc, err = self.m.run("boot-once")
        self.assertEqual(rc, 4, err)
        self.assertIn(f"mokutil --import /{nxt},", err)

    def test_the_import_names_etc_once_the_running_system_has_it(self):
        self.m.files["sys/firmware/efi/mok-variables/MokListRT"] = esl([slurp(FX["rime"])])
        self.m.files["nix/var/nix/profiles/system/etc/rime/anticheat/ub-kernel-signing.der"] = slurp(FX["ub"])
        self.m.files["etc/rime/anticheat/ub-kernel-signing.der"] = slurp(FX["ub"])
        rc, err = self.m.run("boot-once")
        self.assertEqual(rc, 4, err)
        self.assertIn("mokutil --import /etc/rime/anticheat/ub-kernel-signing.der,", err)

    def test_cancel_is_never_gated(self):
        self.m.files["sys/firmware/efi/mok-variables/MokListRT"] = esl([slurp(FX["fedora"])])
        rc, err = self.m.run("cancel")
        self.assertEqual(rc, 3, err)

class StatusTest(unittest.TestCase):
    def setUp(self):
        self.m = Machine()
        self.addCleanup(shutil.rmtree, self.m.root, True)

    def status(self):
        rc, _ = self.m.run("status", "--json")
        r = subprocess.run([PROG, "status", "--json"], capture_output=True, text=True,
                           env={"RIME_ANTICHEAT_ROOT": self.m.root, "PATH": "/no-path"})
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_says_what_is_missing_under_secure_boot_without_the_certificate(self):
        self.m.files["sys/firmware/efi/mok-variables/MokListRT"] = esl([slurp(FX["rime"])])
        doc = self.status()
        self.assertFalse(doc["can_start"])
        self.assertIn("Universal Blue's kernel certificate is not enrolled", " ".join(doc["missing"]))
        r = subprocess.run([PROG, "status"], capture_output=True, text=True,
                           env={"RIME_ANTICHEAT_ROOT": self.m.root, "PATH": "/no-path"})
        self.assertLess(r.stdout.index("Rime cannot revoke it"), r.stdout.index("mokutil --import"))

    def test_reports_the_pin_age(self):
        doc = self.status()
        self.assertRegex(doc["pinned"], r"^\d{4}-\d\d-\d\d$")
        self.assertGreaterEqual(doc["pin_age_days"], 0)
        self.assertEqual(doc["stale"], doc["pin_age_days"] > 45)


if __name__ == "__main__":
    unittest.main(verbosity=2)
