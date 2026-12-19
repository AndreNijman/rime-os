"""Unit tests of nix/pkgs/rime-boot/rime-boot.py against fake profiles, toplevels and boot filesystems.

Run by checks.x86_64-linux.boot-hook-unit (nix/tests/boot.nix) as
    python3 -I boot-hook-test.py <path to rime-boot>
and runnable by hand the same way. Every test builds its own tree under a temporary directory.
"""
import contextlib
import errno
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import time
import unittest

HOOK = None  # the module under test, loaded in __main__
MiB = 1024 * 1024


def load_hook(path):
    loader = importlib.machinery.SourceFileLoader("rime_boot", path)
    spec = importlib.util.spec_from_loader("rime_boot", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def slurp(path, mode="rb"):
    with open(path, mode) as f:
        return f.read()


def sha(path):
    return hashlib.sha256(slurp(path)).hexdigest()


def tree(root):
    """{relative path: ('l', target) | ('f', sha256, inode, mtime_ns)} of everything under root."""
    out = {}
    for d, dirs, files in os.walk(root):
        for n in dirs + files:
            p = os.path.join(d, n)
            rel = os.path.relpath(p, root)
            if os.path.islink(p):
                out[rel] = ("l", os.readlink(p))
            elif os.path.isfile(p):
                st = os.stat(p)
                out[rel] = ("f", sha(p), st.st_ino, st.st_mtime_ns)
    return out


class Fixture:
    def __init__(self, t):
        self.t = t
        self.root = tempfile.mkdtemp(prefix="rime-boot-test-")
        self.store = os.path.join(self.root, "store")
        self.profiles = os.path.join(self.root, "profiles")
        self.boot = os.path.join(self.root, "boot")
        self.pins = os.path.join(self.root, "gcroots-rime")
        self.host = os.path.join(self.root, "host.toml")
        for d in (self.store, self.profiles, os.path.join(self.boot, "grub2")):
            os.makedirs(d)
        self.cfg = {
            "layout": "auto",
            "bootDir": self.boot,
            "profileDir": self.profiles,
            "profile": "system",
            "hostToml": self.host,
            "pinDir": self.pins,
            "bootedSystem": os.path.join(self.root, "booted-system"),
            "configurationLimit": 10,
            "timeout": 5,
            "reserveMiB": 0,
            "grubPath": "",
        }

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def blob(self, name, content):
        d = os.path.join(self.store, name)
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "bzImage" if "linux" in name else "initrd")
        with open(p, "wb") as f:
            f.write(content)
        return p

    def toplevel(self, n, kernel=b"kernel-A", initrd=b"initrd-A", params=("console=ttyS0",), signed_kernel=None,
                 ucode=None):
        """A fake toplevel. `signed_kernel`: <toplevel>/kernel points at a different (signed) image than bootspec's
        `kernel`, the way nix/modules/kernel.nix relinks it."""
        top = os.path.join(self.store, f"top{n}-nixos-system")
        os.makedirs(top, exist_ok=True)
        k = self.blob(f"k{hashlib.md5(kernel).hexdigest()[:6]}-linux-7.3", kernel)
        i = self.blob(f"i{hashlib.md5(initrd).hexdigest()[:6]}-initrd-linux-7.3", initrd)
        target = k
        if signed_kernel is not None:
            target = self.blob(f"s{hashlib.md5(signed_kernel).hexdigest()[:6]}-linux-image-signed", signed_kernel)
        for name, dst in (("kernel", target), ("initrd", i)):
            p = os.path.join(top, name)
            if os.path.lexists(p):
                os.unlink(p)
            os.symlink(dst, p)
        with open(os.path.join(top, "init"), "w") as f:
            f.write("#!/bin/sh\n")
        doc = {"org.nixos.bootspec.v1": {
            "init": os.path.join(top, "init"), "kernel": k, "initrd": i,
            "kernelParams": list(params), "label": "NixOS test", "system": "x86_64-linux", "toplevel": top,
        }, "org.nixos.specialisation.v1": {}}
        if ucode:  # nix/modules/boot.nix's org.rimeos.microcode.v1: {vendor: <store>/<vendor>-ucode.img}
            ext = {}
            for vendor, data in ucode.items():
                d = os.path.join(self.store, f"u{hashlib.md5(data).hexdigest()[:6]}-microcode-{vendor}")
                os.makedirs(d, exist_ok=True)
                ext[vendor] = os.path.join(d, f"{vendor}-ucode.img")
                with open(ext[vendor], "wb") as fh:
                    fh.write(data)
            doc["org.rimeos.microcode.v1"] = ext
        with open(os.path.join(top, "boot.json"), "w") as f:
            json.dump(doc, f)
        return top

    def generation(self, n, current=True, **kw):
        top = self.toplevel(n, **kw)
        link = os.path.join(self.profiles, f"system-{n}-link")
        if os.path.lexists(link):
            os.unlink(link)
        os.symlink(top, link)
        if current:
            self.set_current(n)
        return top

    def variant(self, top, name, title="game kernel, anti-cheat", kernel=b"K-ac", initrd=b"I-ac", mark=True):
        """A specialisation <top>/specialisation/<name>, with the rime-boot-entry mark (its title) unless mark=False."""
        n = f"{os.path.basename(top)}-{name}"
        vt = self.toplevel(n, kernel=kernel, initrd=initrd, params=("console=ttyS0", "lockdown=integrity"))
        if mark:
            with open(os.path.join(vt, "rime-boot-entry"), "w") as fh:
                fh.write(title + "\n")
        os.makedirs(os.path.join(top, "specialisation"), exist_ok=True)
        os.symlink(vt, os.path.join(top, "specialisation", name))
        return vt

    def set_current(self, n):
        p = os.path.join(self.profiles, "system")
        if os.path.lexists(p):
            os.unlink(p)
        os.symlink(f"system-{n}-link", p)

    def write_cfg(self):
        p = os.path.join(self.root, "cfg.json")
        with open(p, "w") as f:
            json.dump(self.cfg, f)
        return p

    def run(self, *args):
        err, out = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            rc = HOOK.main(["--config", self.write_cfg(), *args])
        self.stderr, self.stdout = err.getvalue(), out.getvalue()
        return rc

    def read(self, rel):
        return slurp(os.path.join(self.boot, rel), "r")

    def entries(self):
        d = os.path.join(self.boot, "loader", "entries")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def nixos_files(self):
        d = os.path.join(self.boot, "rime", "nixos")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def host_toml(self, text):
        with open(self.host, "w") as fh:
            fh.write(text)

    def initrd_lines(self, text):
        return [l.strip() for l in text.splitlines() if l.strip().startswith("initrd ")]

    def blob_of(self, rel):
        return slurp(os.path.join(self.boot, rel.lstrip("/")))

    def virtual_capacity(self, mib):
        """Make the boot filesystem hold `mib` MiB of file data (free = capacity - what is under boot)."""
        def used():
            return sum(os.lstat(os.path.join(d, n)).st_size for d, _, ns in os.walk(self.boot) for n in ns)
        real = HOOK.free_bytes
        HOOK.free_bytes = lambda path: max(0, int(mib * MiB) - used())
        self.t.addCleanup(setattr, HOOK, "free_bytes", real)

    def make_ostree_boot(self):
        """bootc's /boot: loader -> loader.1 with ostree's entry, an ostree dir, and the bootc installer's Windows
        entry already in custom.cfg."""
        os.makedirs(os.path.join(self.boot, "loader.1", "entries"))
        os.makedirs(os.path.join(self.boot, "ostree", "default-0123"))
        with open(os.path.join(self.boot, "ostree", "default-0123", "vmlinuz"), "w") as f:
            f.write("bootc kernel")
        os.symlink("loader.1", os.path.join(self.boot, "loader"))
        with open(os.path.join(self.boot, "loader.1", "entries", "ostree-1.conf"), "w") as f:
            f.write("title Fedora Linux 45 (ostree:0)\nversion 1\nlinux /boot/ostree/default-0123/vmlinuz\n")
        self.windows = "menuentry 'Windows' --id rime-windows {\n  chainloader /EFI/Microsoft/Boot/bootmgfw.efi\n}\n"
        with open(os.path.join(self.boot, "grub2", "custom.cfg"), "w") as f:
            f.write(self.windows)


# A machine that has not opted in to any boot-entry specialisation must get exactly the menu and loader files main's
# hook wrote before the anti-cheat entry existed (docs/nixos/anticheat.md: "byte for byte"). Each scenario runs on a
# fresh Fixture; every file the hook writes under the boot filesystem is read with the fixture's temporary root
# replaced by "ROOT" and hashed. An entry's title carries its generation link's mtime in local time, so every link is
# dated PARITY_TIME and the runs use TZ=UTC.
PARITY_TIME = 1766102400  # 2025-12-19 00:00 UTC


def _parity_run(f, *args):
    for n in os.listdir(f.profiles):
        os.utime(os.path.join(f.profiles, n), (PARITY_TIME, PARITY_TIME), follow_symlinks=False)
    return f.run(*args)


def _parity_plain(f):
    return _parity_run(f, "install", f.generation(1))


def _parity_unmarked_specialisation(f):
    t1 = f.generation(1)
    f.variant(t1, "changed", mark=False)
    return _parity_run(f, "install", t1)


def _parity_two_generations(f):
    f.generation(1, current=False)
    return _parity_run(f, "install", f.generation(2))


def _parity_custom_cfg(f):
    f.make_ostree_boot()
    f.cfg["grubPath"] = "/boot"
    f.generation(1, kernel=b"K1")
    f.generation(2, kernel=b"K2")
    f.set_current(2)
    return _parity_run(f, "install")


def _parity_luks_params(f):
    # A LUKS machine's host.toml kernel parameters (the installer writes rd.luks.uuid and the console keymap).
    f.host_toml('[boot]\nkernel_params = ["rd.luks.uuid=0b1c", "rd.vconsole.keymap=gb"]\n')
    return _parity_run(f, "install", f.generation(1))


def _parity_mok_cert(f):
    # The Rime MOK certificate placed on the ESP, with the "Enrol the Rime OS Secure Boot key" block.
    cert = os.path.join(f.root, "rime-mok.der")
    with open(cert, "wb") as fh:
        fh.write(FAKE_DER)
    f.cfg["mokCert"] = cert
    mm = os.path.join(f.boot, "EFI", "fedora", "mmx64.efi")
    os.makedirs(os.path.dirname(mm), exist_ok=True)
    with open(mm, "wb") as fh:
        fh.write(b"MZ mokmanager")
    return _parity_run(f, "install", f.generation(1))


def _parity_microcode(f):
    # Early microcode as separate initrd lines (org.rimeos.microcode.v1), two generations sharing it.
    uc = {"intel": b"INTEL-UCODE", "amd": b"AMD-UCODE"}
    f.generation(1, current=False, kernel=b"K1", initrd=b"I1", ucode=uc)
    return _parity_run(f, "install", f.generation(2, kernel=b"K2", initrd=b"I2", ucode=uc))


PARITY_SCENARIOS = {
    "plain": _parity_plain,
    "unmarked-specialisation": _parity_unmarked_specialisation,
    "two-generations": _parity_two_generations,
    "custom-cfg": _parity_custom_cfg,
    "luks-params": _parity_luks_params,
    "mok-cert": _parity_mok_cert,
    "microcode": _parity_microcode,
}


def written_files(f):
    """{path under the boot filesystem: sha256} of the menu and loader files, with the fixture root normalised."""
    out = {}
    for d, _, names in os.walk(f.boot):
        for n in names:
            if n.endswith((".conf", ".cfg", ".env", ".der")):
                p = os.path.join(d, n)
                out[os.path.relpath(p, f.boot)] = hashlib.sha256(
                    slurp(p).replace(f.root.encode(), b"ROOT")).hexdigest()
    return out


# What main's nix/pkgs/rime-boot/rime-boot.py (as of d28c08d60) writes for each scenario, generated
# by running that hook on these fixtures. A change to an opted-out machine's menu has to change this table on purpose.
MAIN_WRITES = {
    "plain": {
        "grub2/custom.cfg":
            "e832a32038622553eedc1056a12bbad76687baf9b266310c9e49ae23ab57b186",
        "grub2/rime-nixos.cfg":
            "003dbaa5e364025ba0a0bf047b5aeba272c0704dd8c89433d299650e39efac31",
        "loader/entries/rime-generation-1.conf":
            "ec78a099a5873686883b7d94784c6aeaa26e3f650e8fb54d9a70e284848421b2",
    },
    "unmarked-specialisation": {
        "grub2/custom.cfg":
            "e832a32038622553eedc1056a12bbad76687baf9b266310c9e49ae23ab57b186",
        "grub2/rime-nixos.cfg":
            "003dbaa5e364025ba0a0bf047b5aeba272c0704dd8c89433d299650e39efac31",
        "loader/entries/rime-generation-1.conf":
            "ec78a099a5873686883b7d94784c6aeaa26e3f650e8fb54d9a70e284848421b2",
    },
    "two-generations": {
        "grub2/custom.cfg":
            "e832a32038622553eedc1056a12bbad76687baf9b266310c9e49ae23ab57b186",
        "grub2/rime-nixos.cfg":
            "fea801da4796b630ff8259019d209959a47053cf2cad44f862c35f9a6b8955c9",
        "loader/entries/rime-generation-1.conf":
            "ec78a099a5873686883b7d94784c6aeaa26e3f650e8fb54d9a70e284848421b2",
        "loader/entries/rime-generation-2.conf":
            "727c0f71cacee7d80d9897a81f53c009cb55cbec6ac13493fa4f2870d0f2b6e7",
    },
    "custom-cfg": {
        "grub2/custom.cfg":
            "07caf43983d60fdd81099e16e762f32b9623a3f77fc354e53a802e20329f14e8",
        "grub2/rime-nixos.cfg":
            "f21e4284ae6348ddaf72ff3c7b2fcaef6f9f6dae872a1d5e08801ed19ab0f9d2",
        "loader.1/entries/ostree-1.conf":
            "08bd4807a3b28d75ad4d9fb3db7dbcc1918c3414418335371c64ecb1d4c7e3f7",
    },
    "luks-params": {
        "grub2/custom.cfg":
            "e832a32038622553eedc1056a12bbad76687baf9b266310c9e49ae23ab57b186",
        "grub2/rime-nixos.cfg":
            "003dbaa5e364025ba0a0bf047b5aeba272c0704dd8c89433d299650e39efac31",
        "loader/entries/rime-generation-1.conf":
            "8b423b5c435d9cdd0afd9667228b4cce55bb67d792b00c513334871d18481a7d",
    },
    "mok-cert": {
        "EFI/rime/rime-mok.der":
            "30418c478829cc005f22f1de5d8d6529292c4319b2e38118e944bd0fd3b1059f",
        "grub2/custom.cfg":
            "cf422431d24fb7894c773c2bdfb37868b5a6c14a0447a0708e3c35c409e21a0d",
        "grub2/rime-nixos.cfg":
            "003dbaa5e364025ba0a0bf047b5aeba272c0704dd8c89433d299650e39efac31",
        "loader/entries/rime-generation-1.conf":
            "ec78a099a5873686883b7d94784c6aeaa26e3f650e8fb54d9a70e284848421b2",
    },
    "microcode": {
        "grub2/custom.cfg":
            "e832a32038622553eedc1056a12bbad76687baf9b266310c9e49ae23ab57b186",
        "grub2/rime-nixos.cfg":
            "fea801da4796b630ff8259019d209959a47053cf2cad44f862c35f9a6b8955c9",
        "loader/entries/rime-generation-1.conf":
            "97ed9c1d6d4d231e2d614bff38c2951cc2e805b558567dc1b308336a5fadff6e",
        "loader/entries/rime-generation-2.conf":
            "eabe53b6398fef237cfb1357bc1bda0a1c9abc9341d0821b72ee800d92239f97",
    },
}


def parity_tz():
    """Run in UTC (the entry titles' dates); returns the undo."""
    old = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()

    def undo():
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()
    return undo


class MainParityTest(unittest.TestCase):
    def test_an_opted_out_machine_gets_mains_menu_and_loader_files_byte_for_byte(self):
        self.addCleanup(parity_tz())
        for name, scenario in PARITY_SCENARIOS.items():
            with self.subTest(name):
                f = Fixture(self)
                try:
                    self.assertEqual(scenario(f), 0, f.stderr)
                    self.assertEqual(written_files(f), MAIN_WRITES[name])
                finally:
                    f.cleanup()


class HookTest(unittest.TestCase):
    def setUp(self):
        self.f = Fixture(self)

    def tearDown(self):
        self.f.cleanup()

    # (a) fresh install: BLS entries, content-addressed files, default = the profile's current generation
    def test_bls_entries_default_and_files(self):
        f = self.f
        f.generation(1, kernel=b"K1", initrd=b"I1")
        top2 = f.generation(2, kernel=b"K2", initrd=b"I2", params=("console=ttyS0", "quiet"))
        self.assertEqual(f.run("install", top2), 0, f.stderr)
        self.assertEqual(f.entries(), ["rime-generation-1.conf", "rime-generation-2.conf"])
        e2 = f.read("loader/entries/rime-generation-2.conf")
        self.assertRegex(e2, r"^title Rime \(generation 2, \d{4}-\d\d-\d\d \d\d:\d\d\)\n")
        self.assertIn(f"options init={top2}/init console=ttyS0 quiet\n", e2)
        menu = f.read("grub2/rime-nixos.cfg")
        self.assertIn("set default=rime-generation-2\n", menu)
        self.assertIn("set timeout_style=menu\nset timeout=5\n", menu)
        self.assertNotIn("menuentry", menu)  # blscfg lists the entries in this layout
        self.assertEqual(f.read("grub2/custom.cfg").count("source ${prefix}/rime-nixos.cfg"), 1)
        # content-addressed: <sha256[:32]>-..., and the bytes are the source's
        names = f.nixos_files()
        self.assertEqual(len(names), 4)
        for line in e2.splitlines():
            if line.startswith(("linux ", "initrd ")):
                name = os.path.basename(line.split()[1])
                data = slurp(os.path.join(f.boot, "rime", "nixos", name))
                self.assertTrue(name.startswith(hashlib.sha256(data).hexdigest()[:32] + "-"), name)
                self.assertIn(data, (b"K2", b"I2"))
        self.assertIn("linux /rime/nixos/", e2)  # grubPath "" = ESP root

    def test_default_follows_profile_rollback(self):
        f = self.f
        f.generation(1, kernel=b"K1")
        f.generation(2, kernel=b"K2")
        f.set_current(1)  # what `rime rollback` / `nix-env --switch-generation 1` does before running the hook
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertIn("set default=rime-generation-1\n", f.read("grub2/rime-nixos.cfg"))
        self.assertEqual(f.entries(), ["rime-generation-1.conf", "rime-generation-2.conf"])

    def test_signed_kernel_link_wins_over_bootspec(self):
        f = self.f
        top = f.generation(1, kernel=b"UNSIGNED", signed_kernel=b"MZ-signed-image")
        self.assertEqual(f.run("install", top), 0, f.stderr)
        e = f.read("loader/entries/rime-generation-1.conf")
        kname = [l.split()[1] for l in e.splitlines() if l.startswith("linux ")][0]
        self.assertEqual(slurp(os.path.join(f.boot, kname.lstrip("/"))), b"MZ-signed-image")

    # GC: entries and files of deleted generations go; foreign entries stay
    def test_gc_removes_only_rime_leftovers(self):
        f = self.f
        f.generation(1, kernel=b"K1", initrd=b"I1")
        f.generation(2, kernel=b"K2", initrd=b"I2")
        os.makedirs(os.path.join(f.boot, "loader", "entries"), exist_ok=True)
        foreign = os.path.join(f.boot, "loader", "entries", "fedora-other.conf")
        with open(foreign, "w") as fh:
            fh.write("title someone else's\n")
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertEqual(len(f.nixos_files()), 4)
        os.unlink(os.path.join(f.profiles, "system-1-link"))  # nix-env --delete-generations 1
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertEqual(f.entries(), ["fedora-other.conf", "rime-generation-2.conf"])
        self.assertEqual(slurp(foreign, "r"), "title someone else's\n")
        left = [slurp(os.path.join(f.boot, "rime", "nixos", n)) for n in f.nixos_files()]
        self.assertEqual(sorted(left), [b"I2", b"K2"])

    def test_limit_keeps_current_booted_and_pinned(self):
        f = self.f
        for n in range(1, 7):
            f.generation(n, kernel=b"K%d" % n)
        f.cfg["configurationLimit"] = 2
        os.makedirs(f.pins)
        os.symlink("/dev/null", os.path.join(f.pins, "pin-1"))
        os.symlink(os.path.realpath(os.path.join(f.profiles, "system-2-link")), f.cfg["bootedSystem"])
        f.set_current(3)
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertEqual(f.entries(), [f"rime-generation-{n}.conf" for n in (1, 2, 3, 5, 6)])
        self.assertIn("set default=rime-generation-3\n", f.read("grub2/rime-nixos.cfg"))

    def test_idempotent_second_run_changes_nothing(self):
        f = self.f
        f.generation(1)
        f.generation(2, kernel=b"K2")
        self.assertEqual(f.run("install"), 0, f.stderr)
        before = tree(f.boot)
        time.sleep(0.02)
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertEqual(tree(f.boot), before)

    # (e) the floor: refuse by name, write nothing
    def test_space_floor_refuses_and_writes_nothing(self):
        f = self.f
        f.generation(1)
        f.cfg["reserveMiB"] = 1 << 40  # a floor no filesystem has
        before = tree(f.boot)
        self.assertEqual(f.run("install"), 3)
        self.assertIn("REFUSED: not enough space on", f.stderr)
        self.assertIn("Nothing was written", f.stderr)
        self.assertEqual(tree(f.boot), before)

    def test_floor_does_not_block_when_nothing_new_is_copied(self):
        f = self.f
        f.generation(1)
        self.assertEqual(f.run("install"), 0, f.stderr)
        f.cfg["reserveMiB"] = 1 << 40
        f.set_current(1)
        self.assertEqual(f.run("install"), 0, f.stderr)  # a rollback needs no new files

    def test_failure_mid_copy_leaves_the_old_menu(self):
        f = self.f
        f.generation(1, kernel=b"K1", initrd=b"I1")
        self.assertEqual(f.run("install"), 0, f.stderr)
        before_menu = f.read("grub2/rime-nixos.cfg")
        before_entries = f.entries()
        f.generation(2, kernel=b"K2", initrd=b"I2")
        real, calls = HOOK.atomic_copy, []

        def flaky(src, dst):
            calls.append(src)
            if len(calls) == 2:
                raise OSError(28, "No space left on device (simulated)")
            real(src, dst)

        HOOK.atomic_copy = flaky
        try:
            self.assertEqual(f.run("install"), 2)
        finally:
            HOOK.atomic_copy = real
        self.assertEqual(f.read("grub2/rime-nixos.cfg"), before_menu)
        self.assertEqual(f.entries(), before_entries)
        self.assertEqual(f.run("install"), 0, f.stderr)  # the next run recovers (stale temp files swept)
        self.assertNotIn(".rime-boot-tmp-", " ".join(f.nixos_files()))
        self.assertIn("set default=rime-generation-2\n", f.read("grub2/rime-nixos.cfg"))

    # (b) migrated bootc machine: custom.cfg, ostree untouched
    def test_custom_cfg_on_ostree_boot(self):
        f = self.f
        f.make_ostree_boot()
        f.cfg["grubPath"] = "/boot"
        f.generation(1, kernel=b"K1")
        f.generation(2, kernel=b"K2")
        f.generation(3, kernel=b"K3")
        f.set_current(2)
        ostree_before = {k: v for k, v in tree(f.boot).items() if k.startswith(("loader", "ostree"))}
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertIn("layout custom-cfg", f.stderr)
        ostree_after = {k: v for k, v in tree(f.boot).items() if k.startswith(("loader", "ostree"))}
        self.assertEqual(ostree_after, ostree_before)
        menu = f.read("grub2/rime-nixos.cfg")
        ids = [l.split("--id ")[1].split()[0] for l in menu.splitlines() if l.startswith("menuentry")]
        self.assertEqual(ids, ["rime-generation-2", "rime-generation-3", "rime-generation-1"])  # default first
        self.assertIn("menuentry 'Rime (generation 1, ", menu)
        self.assertIn("  linux /boot/rime/nixos/", menu)
        self.assertIn("set default=rime-generation-2\n", menu)
        custom = f.read("grub2/custom.cfg")
        self.assertTrue(custom.startswith(f.windows), custom)  # the Windows entry, byte for byte
        self.assertEqual(custom.count(HOOK.BLOCK_BEGIN), 1)
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertEqual(f.read("grub2/custom.cfg"), custom)

    def test_host_toml_layout_wins_and_ostree_refuses_bls(self):
        f = self.f
        f.generation(1)
        f.cfg["layout"] = "bls"
        with open(f.host, "w") as h:
            h.write('[boot]\nlayout = "custom-cfg"\n')
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertIn("menuentry 'Rime (generation 1", f.read("grub2/rime-nixos.cfg"))
        self.assertEqual(f.entries(), [])
        g = Fixture(self)
        try:
            g.make_ostree_boot()
            g.generation(1)
            with open(g.host, "w") as h:
                h.write('[boot]\nlayout = "bls"\n')
            before = tree(g.boot)
            self.assertEqual(g.run("install"), 3)
            self.assertIn("refusing to write BLS entries there", g.stderr)
            self.assertEqual(tree(g.boot), before)
        finally:
            g.cleanup()

    def test_host_kernel_params_and_unsafe_params(self):
        f = self.f
        f.generation(1)
        with open(f.host, "w") as h:
            h.write('[boot]\nkernel_params = ["rd.luks.uuid=0b1c", "rd.vconsole.keymap=gb"]\n')
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertIn(" console=ttyS0 rd.luks.uuid=0b1c rd.vconsole.keymap=gb\n",
                      f.read("loader/entries/rime-generation-1.conf"))
        g = Fixture(self)
        try:
            g.generation(1, params=("console=ttyS0", "foo=$bar"))
            before = tree(g.boot)
            self.assertEqual(g.run("install"), 3)
            self.assertIn("'foo=$bar'", g.stderr)
            self.assertEqual(tree(g.boot), before)
        finally:
            g.cleanup()
        # GRUB globs `*` and `?` and treats a word starting with `#` as a comment: refused too.
        for bad in ("foo=*", "foo=a?b", "#x"):
            g = Fixture(self)
            try:
                g.generation(1, params=("console=ttyS0", bad))
                before = tree(g.boot)
                self.assertEqual(g.run("install"), 3, bad)
                self.assertIn(repr(bad), g.stderr)
                self.assertEqual(tree(g.boot), before)
            finally:
                g.cleanup()
        # host.toml kernel_params must be a list of strings: a bare string is not split into characters.
        for toml in ('kernel_params = "rd.luks.uuid=0b1c"', "kernel_params = [1]"):
            g = Fixture(self)
            try:
                g.generation(1)
                with open(g.host, "w") as h:
                    h.write("[boot]\n" + toml + "\n")
                before = tree(g.boot)
                self.assertEqual(g.run("install"), 3, toml)
                self.assertIn("kernel_params must be a list of strings", g.stderr)
                self.assertEqual(tree(g.boot), before)
            finally:
                g.cleanup()

    # D3 ESP rules (R20): Windows' ESP is refused by name, any letter case (FAT), with nothing written
    def test_refuses_a_windows_esp(self):
        f = self.f
        f.generation(1)
        for parts in (("EFI", "Microsoft", "Boot"), ("efi", "MICROSOFT", "boot")):
            g = Fixture(self)
            try:
                g.generation(1)
                d = os.path.join(g.boot, *parts)
                os.makedirs(d)
                with open(os.path.join(d, "bootmgfw.efi" if parts[0] == "EFI" else "BOOTMGFW.EFI"), "wb") as fh:
                    fh.write(b"MZ windows")
                before = tree(g.boot)
                self.assertEqual(g.run("install"), 3, parts)
                self.assertIn("this is a Windows EFI system partition", g.stderr)
                self.assertIn("Nothing was written", g.stderr)
                self.assertEqual(tree(g.boot), before)
            finally:
                g.cleanup()
        # The bootc installer's custom.cfg Windows ENTRY (a chainloader line) is not Windows' ESP: still written.
        f.make_ostree_boot()
        self.assertEqual(f.run("install"), 0, f.stderr)

    # PLAN.md D2 keymap gate / R19: host.toml [keyboard] console reaches the initrd as rd.vconsole.keymap=, and a
    # LUKS machine whose keymap the generation does not ship is refused by name (checks.keymap-luks is the VM proof).
    def keymap_fixture(self, toml, keymaps=("xkb/gb.map.gz",)):
        g = Fixture(self)
        top = g.generation(1)
        for rel in keymaps:
            km = os.path.join(top, "etc", "kbd", "keymaps", rel)
            os.makedirs(os.path.dirname(km), exist_ok=True)
            with open(km, "wb") as fh:
                fh.write(b"keymap")
        with open(g.host, "w") as h:
            h.write(toml)
        return g

    def entry_options(self, g):
        return [ln for ln in g.read("loader/entries/rime-generation-1.conf").splitlines() if ln.startswith("options ")][0]

    def test_console_keymap_reaches_the_initrd(self):
        cases = [
            # host.toml, keymaps the generation ships, expected rd.vconsole.keymap params
            ('[keyboard]\nconsole = "gb"\n', ("xkb/gb.map.gz",), ["rd.vconsole.keymap=gb"]),
            ('[keyboard]\nconsole = "sg"\n[[luks]]\nname = "root"\ndevice = "UUID=0b1c"\n',
             ("i386/qwertz/sg.map.gz",), ["rd.vconsole.keymap=sg"]),
            ('[keyboard]\nconsole = "us"\n[[luks]]\nname = "root"\ndevice = "UUID=0b1c"\n', (), []),
            ('[keyboard]\nxkb_layout = "gb"\n', ("xkb/gb.map.gz",), []),
            # [boot] kernel_params naming a keymap wins; it is not repeated
            ('[boot]\nkernel_params = ["rd.vconsole.keymap=uk"]\n[keyboard]\nconsole = "gb"\n', ("xkb/gb.map.gz",),
             ["rd.vconsole.keymap=uk"]),
            # not shipped, no LUKS: a warning, the console stays on us
            ('[keyboard]\nconsole = "gb"\n', (), []),
        ]
        for toml, keymaps, want in cases:
            g = self.keymap_fixture(toml, keymaps)
            try:
                self.assertEqual(g.run("install"), 0, (toml, g.stderr))
                got = [w for w in self.entry_options(g).split() if w.startswith("rd.vconsole.keymap=")]
                self.assertEqual(got, want, toml)
                if not keymaps and "gb" in toml:
                    self.assertIn("warning: [keyboard] console = 'gb' is not a keymap of generation 1", g.stderr)
            finally:
                g.cleanup()

    def test_luks_machine_without_its_keymap_is_refused(self):
        for toml in ('[keyboard]\nconsole = "ch"\n[[luks]]\nname = "root"\ndevice = "UUID=0b1c"\n',
                     '[boot]\nkernel_params = ["rd.luks.uuid=0b1c"]\n[keyboard]\nconsole = "ch"\n'):
            g = self.keymap_fixture(toml, ("xkb/gb.map.gz",))
            try:
                before = tree(g.boot)
                self.assertEqual(g.run("install"), 3, toml)
                self.assertIn("console = 'ch' is not a keymap of generation 1", g.stderr)
                self.assertIn("passphrase prompt would read the us layout", g.stderr)
                self.assertEqual(tree(g.boot), before)
            finally:
                g.cleanup()
        for bad in ("g b", "$x", "../gb"):
            g = self.keymap_fixture('[keyboard]\nconsole = "%s"\n' % bad)
            try:
                self.assertEqual(g.run("install"), 3, bad)
                self.assertIn("is not a keymap name", g.stderr)
            finally:
                g.cleanup()

    def test_refuses_without_grub(self):
        f = self.f
        f.generation(1)
        os.rmdir(os.path.join(f.boot, "grub2"))
        self.assertEqual(f.run("install"), 3)
        self.assertIn("rime-boot never installs GRUB", f.stderr)

    # D6 8.7: read-only --check
    def test_check(self):
        f = self.f
        f.generation(1, kernel=b"K1")
        f.generation(2, kernel=b"K2")
        self.assertEqual(f.run("check"), 1)  # no menu yet
        self.assertEqual(f.run("install"), 0, f.stderr)
        before = tree(f.boot)
        self.assertEqual(f.run("check"), 0, f.stdout)
        out = json.loads(f.stdout)
        self.assertEqual((out["default_generation"], out["profile_generation"], out["up_to_date"]), (2, 2, True))
        self.assertEqual(out["default_toplevel"], os.path.realpath(os.path.join(f.profiles, "system-2-link")))
        self.assertEqual(tree(f.boot), before)
        f.generation(3, kernel=b"K3")  # profile moved, hook not run (interrupted update)
        self.assertEqual(f.run("check"), 1)
        self.assertFalse(json.loads(f.stdout)["up_to_date"])
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertEqual(f.run("check"), 0)
        for n in f.nixos_files():
            os.unlink(os.path.join(f.boot, "rime", "nixos", n))
        self.assertEqual(f.run("check"), 1)
        self.assertTrue(json.loads(f.stdout)["missing"])

    # ── early microcode as separate initrd files (org.rimeos.microcode.v1, host.toml [boot] microcode) ──
    def test_microcode_split_dedupe_and_vendor(self):
        f = self.f
        uc = {"intel": b"INTEL-UCODE", "amd": b"AMD-UCODE"}
        f.generation(1, kernel=b"K1", initrd=b"I1", ucode=uc)
        f.generation(2, kernel=b"K2", initrd=b"I2", ucode=uc)
        self.assertEqual(f.run("install"), 0, f.stderr)
        e2 = f.read("loader/entries/rime-generation-2.conf")
        got = [f.blob_of(l.split()[1]) for l in f.initrd_lines(e2)]
        self.assertEqual(got, [b"INTEL-UCODE", b"AMD-UCODE", b"I2"])  # one line per file, microcode first
        # each microcode file is stored once for both generations
        self.assertEqual(len(f.nixos_files()), 6)
        e1 = f.read("loader/entries/rime-generation-1.conf")
        self.assertEqual(f.initrd_lines(e1)[:2], f.initrd_lines(e2)[:2])
        self.assertEqual(f.run("check"), 0, f.stdout)
        # the CPU's vendor only: the other vendor's file leaves the ESP
        f.host_toml('[boot]\nmicrocode = "intel"\n')
        self.assertEqual(f.run("install"), 0, f.stderr)
        e2 = f.read("loader/entries/rime-generation-2.conf")
        self.assertEqual([f.blob_of(l.split()[1]) for l in f.initrd_lines(e2)], [b"INTEL-UCODE", b"I2"])
        self.assertEqual(len(f.nixos_files()), 5)
        f.host_toml('[boot]\nmicrocode = "none"\n')
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertEqual(len(f.initrd_lines(f.read("loader/entries/rime-generation-2.conf"))), 1)
        self.assertEqual(len(f.nixos_files()), 4)
        # anything else is refused by name, before a write
        f.host_toml('[boot]\nmicrocode = "arm"\n')
        before = tree(f.boot)
        self.assertEqual(f.run("install"), 3)
        self.assertIn("[boot] microcode must be one of both, intel, amd, none", f.stderr)
        self.assertEqual(tree(f.boot), before)

    def test_microcode_custom_cfg_one_line_and_check_sees_every_file(self):
        f = self.f
        f.cfg["layout"] = "custom-cfg"
        f.generation(1, kernel=b"K1", initrd=b"I1", ucode={"intel": b"INTEL-UCODE", "amd": b"AMD-UCODE"})
        self.assertEqual(f.run("install"), 0, f.stderr)
        lines = f.initrd_lines(f.read("grub2/rime-nixos.cfg"))
        self.assertEqual(len(lines), 1, lines)
        self.assertEqual([f.blob_of(p) for p in lines[0].split()[1:]], [b"INTEL-UCODE", b"AMD-UCODE", b"I1"])
        self.assertEqual(f.run("check"), 0, f.stdout)
        # check names a missing file even when it is the 2nd path on the line
        amd = lines[0].split()[2]
        os.unlink(os.path.join(f.boot, amd.lstrip("/")))
        self.assertEqual(f.run("check"), 1)
        self.assertEqual([os.path.basename(m) for m in json.loads(f.stdout)["missing"]], [os.path.basename(amd)])

    def test_generation_without_microcode_extension_has_one_initrd(self):
        f = self.f
        f.generation(1, kernel=b"K1", initrd=b"I1")
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertEqual(len(f.initrd_lines(f.read("loader/entries/rime-generation-1.conf"))), 1)

    # ── space: prune to fit, never run out (docs/nixos/boot-matrix.md "ESP budget") ──
    def big(self, n, **kw):
        """Generation n with a 1 MiB kernel and a 1 MiB initrd of its own."""
        return self.f.generation(n, kernel=bytes([n]) * MiB, initrd=bytes([100 + n]) * MiB, **kw)

    def test_prune_leaves_out_the_oldest_generations_that_do_not_fit(self):
        f = self.f
        f.cfg["reserveMiB"] = 1
        for n in range(1, 5):
            self.big(n)
        f.virtual_capacity(1 + 4.5)  # the floor + two generations
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertEqual(f.entries(), ["rime-generation-3.conf", "rime-generation-4.conf"])
        self.assertIn("generation 1 left out of the menu", f.stderr)
        self.assertIn("generation 2 left out of the menu", f.stderr)
        self.assertEqual(f.run("check"), 0, f.stdout)

    def test_prune_reclaims_through_a_bootable_menu(self):
        f = self.f
        f.cfg["reserveMiB"] = 1
        f.virtual_capacity(1 + 4.5)
        self.big(1)
        top2 = self.big(2)
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertEqual(f.entries(), ["rime-generation-1.conf", "rime-generation-2.conf"])
        os.symlink(top2, f.cfg["bootedSystem"])  # running generation 2 (mandatory)
        self.big(3)
        self.big(4)
        # Making room removes only Rime's own files: another loader's entry, Fedora's shim directory and a file at
        # the filesystem's root survive it, byte for byte.
        foreign = {os.path.join(f.boot, "loader", "entries", "fedora-other.conf"): b"title someone else's\n",
                   os.path.join(f.boot, "EFI", "fedora", "shimx64.efi"): b"shim",
                   os.path.join(f.boot, "stray.bin"): b"stray"}
        for p, data in foreign.items():
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as fh:
                fh.write(data)
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertIn("making room: menu of generation(s) 2", f.stderr)
        for p, data in foreign.items():
            self.assertEqual(slurp(p), data, p)
        self.assertEqual(f.entries(), ["fedora-other.conf", "rime-generation-2.conf", "rime-generation-4.conf"])
        self.assertIn("set default=rime-generation-4\n", f.read("grub2/rime-nixos.cfg"))
        self.assertEqual(len(f.nixos_files()), 4)
        self.assertEqual(f.run("check"), 0, f.stdout)

    def test_prune_keeps_a_file_a_kept_generation_shares_with_a_dropped_one(self):
        f = self.f
        f.cfg["reserveMiB"] = 1
        f.virtual_capacity(1 + 4.5)
        self.big(1)
        top2 = self.big(2)
        self.assertEqual(f.run("install"), 0, f.stderr)
        os.symlink(top2, f.cfg["bootedSystem"])
        self.big(3)
        f.generation(4, kernel=bytes([1]) * MiB, initrd=bytes([104]) * MiB)  # generation 1's kernel, a new initrd
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertIn("making room", f.stderr)
        self.assertEqual(f.entries(), ["rime-generation-2.conf", "rime-generation-4.conf"])
        self.assertEqual(f.run("check"), 0, f.stdout)  # the shared kernel was not removed while making room

    def interrupted_after_making_room(self, layout):
        f = self.f
        f.cfg["layout"] = layout
        f.cfg["reserveMiB"] = 1
        f.virtual_capacity(1 + 4.5)
        self.big(1)
        top2 = self.big(2)
        self.assertEqual(f.run("install"), 0, f.stderr)
        os.symlink(top2, f.cfg["bootedSystem"])
        self.big(3)
        self.big(4)
        real = HOOK.atomic_copy

        def dies(src, dst):
            raise OSError(5, "Input/output error (simulated power cut)")

        HOOK.atomic_copy = dies
        try:
            self.assertEqual(f.run("install"), 2)
        finally:
            HOOK.atomic_copy = real
        # what a power cut here would boot: a menu of generation 2 alone, every file it names present
        menu = f.read("grub2/rime-nixos.cfg")
        self.assertIn("set default=rime-generation-2\n", menu)
        if layout == "bls":
            self.assertEqual(f.entries(), ["rime-generation-2.conf"])
        else:
            self.assertEqual(re.findall(r"--id (rime-generation-\d+)", menu), ["rime-generation-2"])
        f.run("check")
        self.assertEqual(json.loads(f.stdout)["missing"], [])
        self.assertEqual(f.run("install"), 0, f.stderr)  # the next run finishes the job
        self.assertEqual(f.run("check"), 0, f.stdout)
        self.assertEqual(json.loads(f.stdout)["default_generation"], 4)

    def test_prune_interrupted_after_making_room_still_boots_bls(self):
        self.interrupted_after_making_room("bls")

    def test_prune_interrupted_after_making_room_still_boots_custom_cfg(self):
        self.interrupted_after_making_room("custom-cfg")

    def test_prune_refuses_when_current_booted_and_pinned_do_not_fit(self):
        f = self.f
        f.cfg["reserveMiB"] = 1
        f.virtual_capacity(1 + 3)
        self.big(1)
        self.big(2)
        os.makedirs(f.pins)
        os.symlink("/dev/null", os.path.join(f.pins, "pin-1"))
        before = tree(f.boot)
        self.assertEqual(f.run("install"), 3)
        self.assertIn("current, booted and pinned generation(s) 2, 1", f.stderr)
        self.assertIn("Nothing was written", f.stderr)
        self.assertEqual(tree(f.boot), before)

    def test_prune_refuses_to_make_room_when_nothing_kept_is_on_disk(self):
        f = self.f
        f.cfg["reserveMiB"] = 1
        f.virtual_capacity(1 + 2.5)
        self.big(1)
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.big(2)
        os.unlink(os.path.join(f.profiles, "system-1-link"))  # deleted, so only 2 (not on disk) is kept
        before = tree(f.boot)
        self.assertEqual(f.run("install"), 3)
        self.assertIn("making room would leave nothing to boot", f.stderr)
        self.assertEqual(tree(f.boot), before)

    def test_grub_path_from_mountinfo(self):
        f = self.f
        f.cfg["grubPath"] = None
        mi = os.path.join(f.root, "mountinfo")
        f.cfg["mountinfo"] = mi
        boot = os.path.realpath(f.boot)
        cases = [
            ("24 1 0:22 / / rw - ext4 /dev/vda2 rw\n30 24 0:30 / %s rw - vfat /dev/vda1 rw\n" % boot, ""),
            ("24 1 0:22 / / rw - ext4 /dev/vda2 rw\n31 24 0:31 /boot %s rw - btrfs /dev/vda2 rw\n" % boot, "/boot"),
            ("24 1 0:22 / %s rw - btrfs /dev/vda2 rw\n" % os.path.dirname(boot), "/boot"),
            ("24 1 0:22 /@nixos / rw - btrfs /dev/vda2 rw\n", "/@nixos" + boot),
        ]
        for text, want in cases:
            with open(mi, "w") as fh:
                fh.write(text)
            self.assertEqual(HOOK.grub_path_of(f.cfg), want, text)


# The bootc helper's custom_cfg_with_block (rime-os files/system/libexec/rime-secureboot-key), verbatim: what a
# migrated machine's last bootc boot wrote. The hook's Python must produce what this does, so a machine that ran both
# keeps exactly one block whichever ran last.
BOOTC_AWK = r'''
      $0 == b { skip = 1; next }
      $0 == e { skip = 0; next }
      !skip   { lines[++n] = $0 }
      END {
        while (n > 0 && lines[n] == "") n--
        for (i = 1; i <= n; i++) print lines[i]
        if (n > 0) print ""
      }'''
# sha256 of `rime-secureboot-key block` at rime-os 5861e11f (PR #147): the block text, byte for byte.
BOOTC_BLOCK_SHA256 = "383086ae74dbd3f849058a976e3f865476c03cd5f3af02c65835fb2cce587f89"
FAKE_DER = b"\x30\x82\x01\x0a" + bytes(range(256))  # DER SEQUENCE header; the hook only checks the first byte
MAIN_HIDE_BLOCK_SHA256 = "ac75414b253556f9f089ac46a4fa035368855ea78e140c7407a2a805330e1c78"


def esl(*certs):
    """An EFI_SIGNATURE_LIST of X.509 certificates (one list per certificate), as MokListRT and db hold them."""
    out = b""
    for c in certs:
        sig = bytes(16) + c  # owner GUID, then the DER
        out += bytes.fromhex("a159c0a5e494a74a87b5ab155c2bf072") + struct.pack("<III", 28 + len(sig), 0, len(sig)) + sig
    return out


UB_DER = b"\x30\x82\x00\x10" + b"universal blue c"  # stands in for the vendor certificate
OTHER_DER = b"\x30\x82\x00\x10" + b"someone else's c"


class SpecialisationTest(unittest.TestCase):
    """Specialisations that ask for an entry (<toplevel>/rime-boot-entry: the anti-cheat game kernel) are listed for
    the current and the booted generation only, and `rime-boot oneshot` picks one for the next start only."""

    def setUp(self):
        self.f = Fixture(self)
        self.addCleanup(self.f.cleanup)

    def test_listed_for_the_current_generation_only(self):
        f = self.f
        t1 = f.generation(1, kernel=b"K1", initrd=b"I1")
        f.variant(t1, "anticheat", kernel=b"K1-ac", initrd=b"I1-ac")
        t2 = f.generation(2, kernel=b"K2", initrd=b"I2")
        v2 = f.variant(t2, "anticheat", kernel=b"K2-ac", initrd=b"I2-ac")
        self.assertEqual(f.run("install", t2), 0, f.stderr)
        self.assertEqual(f.entries(), ["rime-generation-1.conf", "rime-generation-2-anticheat.conf",
                                       "rime-generation-2.conf"])
        e = f.read("loader/entries/rime-generation-2-anticheat.conf")
        self.assertRegex(e, r"^title Rime \(generation 2, game kernel, anti-cheat, \d{4}-\d\d-\d\d \d\d:\d\d\)\n")
        self.assertIn(f"options init={v2}/init console=ttyS0 lockdown=integrity\n", e)
        kernel = os.path.basename(re.search(r"^linux (\S+)$", e, re.M).group(1))
        self.assertEqual(slurp(os.path.join(f.boot, "rime", "nixos", kernel)), b"K2-ac")
        menu = f.read("grub2/rime-nixos.cfg")
        self.assertIn("set default=rime-generation-2\n", menu)  # the default entry is never the specialisation
        # Generation 1's specialisation costs no ESP space.
        self.assertNotIn(b"K1-ac", [slurp(os.path.join(f.boot, "rime", "nixos", n)) for n in f.nixos_files()])

    def test_left_out_before_any_generation_when_space_is_short(self):
        f = self.f
        f.cfg["reserveMiB"] = 1
        f.generation(1, kernel=bytes([1]) * MiB, initrd=bytes([101]) * MiB)
        t2 = f.generation(2, kernel=bytes([2]) * MiB, initrd=bytes([102]) * MiB)
        f.variant(t2, "anticheat", kernel=bytes([3]) * MiB, initrd=bytes([103]) * MiB)
        f.virtual_capacity(1 + 4.5)  # the floor + two generations' files, not three
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertEqual(f.entries(), ["rime-generation-1.conf", "rime-generation-2.conf"])
        self.assertIn("generation 2 (anticheat) left out of the menu", f.stderr)
        self.assertNotIn("rime_boot_next", f.read("grub2/rime-nixos.cfg"))

    def test_a_specialisation_without_the_mark_is_not_listed(self):
        f = self.f
        t1 = f.generation(1)
        f.variant(t1, "changed", mark=False)
        self.assertEqual(f.run("install", t1), 0, f.stderr)
        self.assertEqual(f.entries(), ["rime-generation-1.conf"])
        self.assertNotIn("rime_oneshot", f.read("grub2/rime-nixos.cfg"))

    def test_the_booted_specialisations_generation_stays_listed_with_it(self):
        f = self.f
        f.cfg["configurationLimit"] = 1
        t1 = f.generation(1, kernel=b"K1", initrd=b"I1")
        v1 = f.variant(t1, "anticheat", kernel=b"K1-ac", initrd=b"I1-ac")
        os.symlink(v1, f.cfg["bootedSystem"])  # this start runs generation 1's game kernel
        t2 = f.generation(2, kernel=b"K2", initrd=b"I2")
        f.variant(t2, "anticheat", kernel=b"K2-ac", initrd=b"I2-ac")
        self.assertEqual(f.run("install", t2), 0, f.stderr)
        self.assertEqual(f.entries(), ["rime-generation-1-anticheat.conf", "rime-generation-1.conf",
                                       "rime-generation-2-anticheat.conf", "rime-generation-2.conf"])

    def test_custom_cfg_lists_it_after_its_generation(self):
        f = self.f
        f.make_ostree_boot()
        t1 = f.generation(1)
        t2 = f.generation(2, kernel=b"K2", initrd=b"I2")
        f.variant(t2, "anticheat")
        self.assertEqual(f.run("install", t2), 0, f.stderr)
        menu = f.read("grub2/rime-nixos.cfg")
        ids = re.findall(r"^menuentry '[^']*' --id (\S+) \{", menu, re.M)
        self.assertEqual(ids, ["rime-generation-2", "rime-generation-2-anticheat", "rime-generation-1"])
        self.assertIn("menuentry 'Rime (generation 2, game kernel, anti-cheat, ", menu)
        self.assertEqual(f.run("check"), 0, f.stdout + f.stderr)
        self.assertEqual(json.loads(f.stdout)["default_generation"], 2)

    def test_oneshot_block_clears_before_it_honours_and_names_only_listed_entries(self):
        f = self.f
        t1 = f.generation(1)
        f.variant(t1, "anticheat")
        self.assertEqual(f.run("install", t1), 0, f.stderr)
        menu = f.read("grub2/rime-nixos.cfg")
        blk = menu[menu.index("set default=rime-generation-1\n"):]
        self.assertIn("load_env --file ${rime_boot_esp}/EFI/rime/boot.env rime_oneshot", blk)
        save = blk.index("if save_env --file ${rime_boot_esp}/EFI/rime/boot.env rime_oneshot; then")
        cleared = blk.index("      set rime_oneshot=\n")
        honour = blk.index('if [ "${rime_boot_next}" = "anticheat" ]; then\n          set default=rime-generation-1-anticheat\n'
                           '          set fallback=rime-generation-1\n')
        self.assertLess(cleared, save)
        self.assertLess(save, honour)
        # One ESP search and one load_env for the one-shot and the hidden menu together (each GRUB command is
        # measured into PCR 8), and the hide test is still there.
        self.assertEqual(blk.count("regexp --set=1:rime_boot_esp"), 2, blk)  # $cmdpath, then $fw_path
        self.assertEqual(blk.count("load_env "), 1, blk)
        self.assertIn("load_env --file ${rime_boot_esp}/EFI/rime/boot.env rime_oneshot rime_boot_ok\n", blk)
        self.assertIn(HOOK.HIDE_TEST, blk)
        self.assertNotIn('set default="${', blk)  # never a value read from the file
        self.assertEqual(blk.count("if "), blk.count("fi\n"))

    def test_a_menu_without_an_entry_carries_the_hide_block_alone_as_before(self):
        # A machine that has not opted in: no one-shot block, and the hide block byte for byte as main wrote it
        # (sha256 of main's HIDE_BLOCK at the merge base, c34748b9d).
        f = self.f
        t1 = f.generation(1)
        f.variant(t1, "changed", mark=False)
        self.assertEqual(f.run("install", t1), 0, f.stderr)
        menu = f.read("grub2/rime-nixos.cfg")
        self.assertTrue(menu.endswith("set default=rime-generation-1\n" + HOOK.HIDE_BLOCK), menu)
        self.assertEqual(hashlib.sha256(HOOK.HIDE_BLOCK.encode()).hexdigest(), MAIN_HIDE_BLOCK_SHA256)
        self.assertNotIn("rime_oneshot", menu)
        self.assertNotIn("fallback", menu)

    def test_unsafe_title_is_refused_by_name(self):
        f = self.f
        t1 = f.generation(1)
        f.variant(t1, "anticheat", title="game'; reboot; '")
        self.assertEqual(f.run("install", t1), HOOK.EXIT_REFUSED)
        self.assertIn("specialisation 'anticheat'", f.stderr)
        self.assertEqual(f.entries(), [])


class OneshotTest(unittest.TestCase):
    UUID = "1c417de2-5766-455f-9318-198610885424"
    BOOT = "0b6f1c9e-4d2a-4b8e-9f3c-2a7d5e1b8c40"   # this start's boot id (cfg bootId)

    def setUp(self):
        self.f = Fixture(self)
        self.addCleanup(self.f.cleanup)
        f = self.f
        t1 = f.generation(1)
        f.variant(t1, "anticheat")
        self.esp = os.path.join(f.root, "esp")
        os.makedirs(os.path.join(self.esp, "EFI", "fedora"))
        dev = os.path.join(f.root, "dev-nvme0n1p1")
        open(dev, "wb").close()
        devdir = os.path.join(f.root, "by-partuuid")
        os.makedirs(devdir)
        os.symlink(dev, os.path.join(devdir, self.UUID))
        efivars = os.path.join(f.root, "efivars")
        os.makedirs(efivars)
        with open(os.path.join(efivars, f"LoaderDevicePartUUID-{HOOK.LOADER_GUID}"), "wb") as fh:
            fh.write(b"\x06\x00\x00\x00" + (self.UUID.upper() + "\0").encode("utf-16-le"))
        mi = os.path.join(f.root, "mountinfo")
        with open(mi, "w") as fh:
            fh.write(f"24 1 0:22 / / rw - btrfs /dev/vda3 rw\n40 24 0:40 / {self.esp} rw,relatime - vfat {dev} rw\n")
        self.boot_id = os.path.join(f.root, "boot_id")
        self.new_start(self.BOOT)
        f.cfg.update(efivars=efivars, devDir=devdir, mountinfo=mi, espMountDir=os.path.join(f.root, "run-esp"),
                     hideMenu=True, bootId=self.boot_id)
        self.env = os.path.join(self.esp, "EFI", "rime", "boot.env")
        self.ONE = {"rime_oneshot": "anticheat", "rime_oneshot_boot": self.BOOT}
        self.assertEqual(f.run("install"), 0, f.stderr)  # the menu `oneshot` checks the entry against

    def new_start(self, boot_id):
        with open(self.boot_id, "w") as fh:
            fh.write(boot_id + "\n")

    def test_refuses_an_entry_the_written_menu_left_out(self):
        # The toplevel still has the specialisation, but the menu GRUB reads has no one-shot line for it (left out
        # for space): writing the variable would make the next start the default entry, silently.
        f = self.f
        menu = os.path.join(f.boot, "grub2", "rime-nixos.cfg")
        text = slurp(menu, "r")
        line = HOOK.oneshot_line(1, "anticheat") + "        fi\n"
        self.assertIn(line, text)
        with open(menu, "w") as fh:
            fh.write(text.replace(line, ""))
        self.assertEqual(f.run("oneshot", "anticheat"), HOOK.EXIT_REFUSED)
        self.assertIn("the boot menu does not list generation 1's 'anticheat' entry", f.stderr)
        self.assertFalse(os.path.exists(self.env))

    def test_sets_and_clears_keeping_the_other_variables(self):
        f = self.f
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertEqual(f.run("oneshot", "anticheat"), 0, f.stderr)
        self.assertEqual(HOOK.parse_envblock(slurp(self.env)), {"rime_boot_ok": "1", **self.ONE})
        self.assertEqual(f.run("oneshot", "--clear"), 0, f.stderr)
        self.assertEqual(HOOK.parse_envblock(slurp(self.env)), {"rime_boot_ok": "1", **self.ONE, "rime_oneshot": ""})

    def test_refuses_an_entry_the_menu_does_not_list_and_writes_nothing(self):
        f = self.f
        self.assertEqual(f.run("oneshot", "nosuch"), HOOK.EXIT_REFUSED)
        self.assertIn("has no boot entry 'nosuch' (it has: anticheat)", f.stderr)
        self.assertFalse(os.path.exists(self.env))

    def test_refuses_without_the_loaders_partition(self):
        f = self.f
        os.unlink(os.path.join(f.cfg["efivars"], f"LoaderDevicePartUUID-{HOOK.LOADER_GUID}"))
        self.assertEqual(f.run("oneshot", "anticheat"), HOOK.EXIT_REFUSED)
        self.assertIn("LoaderDevicePartUUID", f.stderr)
        self.assertFalse(os.path.exists(self.env))

    def test_never_writes_a_windows_esp(self):
        f = self.f
        os.makedirs(os.path.join(self.esp, "EFI", "Microsoft", "Boot"))
        open(os.path.join(self.esp, "EFI", "Microsoft", "Boot", "bootmgfw.efi"), "wb").close()
        self.assertEqual(f.run("oneshot", "anticheat"), HOOK.EXIT_REFUSED)
        self.assertFalse(os.path.exists(self.env))

    # ── an entry that cannot start is not offered (rime-boot-entry-keys) ──

    def efivar(self, name, guid, data):
        with open(os.path.join(self.f.cfg["efivars"], f"{name}-{guid}"), "wb") as fh:
            fh.write(b"\x07\x00\x00\x00" + data)

    def needs_key(self):
        t1 = os.path.realpath(os.path.join(self.f.cfg["profileDir"], "system-1-link"))
        v = os.path.realpath(os.path.join(t1, "specialisation", "anticheat"))
        with open(os.path.join(v, HOOK.VARIANT_KEYS), "w") as fh:
            fh.write(f"x509-sha256 {hashlib.sha256(UB_DER).hexdigest()}\n")

    def secure_boot(self, on=True):
        self.efivar("SecureBoot", HOOK.EFI_GLOBAL, b"\x01" if on else b"\x00")
        self.efivar("SetupMode", HOOK.EFI_GLOBAL, b"\x00")

    def listed(self):
        return "rime-generation-1-anticheat.conf" in self.f.entries()

    def test_an_entry_shim_would_refuse_is_left_out_under_secure_boot(self):
        f = self.f
        self.needs_key()
        self.secure_boot()
        mok = os.path.join(f.root, "mok-variables")
        os.makedirs(mok)
        f.cfg["mokVariables"] = mok
        with open(os.path.join(mok, "MokListRT"), "wb") as fh:
            fh.write(esl(OTHER_DER))
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertFalse(self.listed())
        self.assertIn("'anticheat' left out of the menu: Secure Boot is on and the certificate", f.stderr)
        self.assertNotIn("rime_oneshot", f.read("grub2/rime-nixos.cfg"))
        self.assertEqual(f.run("oneshot", "anticheat"), HOOK.EXIT_REFUSED)
        self.assertIn("'anticheat' entry cannot start: Secure Boot is on", f.stderr)
        self.assertFalse(os.path.exists(self.env))
        # Enrolled in the MOK list: listed.
        with open(os.path.join(mok, "MokListRT"), "wb") as fh:
            fh.write(esl(OTHER_DER, UB_DER))
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertTrue(self.listed())

    def test_the_key_in_db_counts_and_secure_boot_off_needs_none(self):
        f = self.f
        self.needs_key()
        f.cfg["mokVariables"] = os.path.join(f.root, "none")
        self.secure_boot()
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertFalse(self.listed())  # neither list readable: it cannot be shown to start
        self.assertIn("neither the MOK list nor db can be read", f.stderr)
        self.efivar("db", HOOK.DB_GUID, esl(UB_DER))
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertTrue(self.listed())
        os.unlink(os.path.join(f.cfg["efivars"], f"db-{HOOK.DB_GUID}"))
        self.secure_boot(on=False)
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertTrue(self.listed())

    # ── a one-shot the written menu cannot honour is cleared ──

    def test_install_clears_a_one_shot_whose_entry_it_left_out(self):
        # boot-once, then (before the restart) the entry is left out: here Secure Boot cannot start it. The
        # variable must not wait for a later menu that lists the entry again.
        f = self.f
        self.assertEqual(f.run("oneshot", "anticheat"), 0, f.stderr)
        self.assertEqual(HOOK.parse_envblock(slurp(self.env))["rime_oneshot"], "anticheat")
        self.needs_key()
        self.secure_boot()
        f.cfg["mokVariables"] = os.path.join(f.root, "none")
        self.efivar("db", HOOK.DB_GUID, esl(OTHER_DER))
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertFalse(self.listed())
        self.assertEqual(HOOK.parse_envblock(slurp(self.env))["rime_oneshot"], "")
        self.assertIn("cleared the pending one-shot start of 'anticheat'", f.stderr)
        # ... and a later menu that lists it again does not start it.
        self.efivar("db", HOOK.DB_GUID, esl(UB_DER))
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertTrue(self.listed())
        self.assertEqual(HOOK.parse_envblock(slurp(self.env))["rime_oneshot"], "")

    def test_install_keeps_a_one_shot_the_menu_still_honours(self):
        f = self.f
        self.assertEqual(f.run("oneshot", "anticheat"), 0, f.stderr)
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertEqual(HOOK.parse_envblock(slurp(self.env))["rime_oneshot"], "anticheat")
        self.assertNotIn("cleared the pending one-shot", f.stderr)

    def test_mark_good_clears_a_one_shot_the_menu_left_out(self):
        # The hook cannot mount: on a moved machine (ESP mounted nowhere) the next good start clears it.
        f = self.f
        self.assertEqual(f.run("oneshot", "anticheat"), 0, f.stderr)
        menu = os.path.join(f.boot, "grub2", "rime-nixos.cfg")
        text = slurp(menu, "r")
        with open(menu, "w") as fh:
            fh.write(text.replace(HOOK.oneshot_line(1, "anticheat") + "        fi\n", ""))
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertEqual(HOOK.parse_envblock(slurp(self.env)), {"rime_boot_ok": "1", **self.ONE, "rime_oneshot": ""})

    def test_mark_good_clears_a_stale_one_shot_with_the_menu_not_hidden(self):
        # hideMenu off: no flag is written, but a one-shot the menu left out is still cleared at the good start.
        f = self.f
        self.assertEqual(f.run("oneshot", "anticheat"), 0, f.stderr)
        menu = os.path.join(f.boot, "grub2", "rime-nixos.cfg")
        text = slurp(menu, "r")
        with open(menu, "w") as fh:
            fh.write(text.replace(HOOK.oneshot_line(1, "anticheat") + "        fi\n", ""))
        f.cfg["hideMenu"] = False
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertEqual(HOOK.parse_envblock(slurp(self.env)), {**self.ONE, "rime_oneshot": ""})
        self.assertIn("hideMenu is off", f.stderr)

    def mounted_nowhere(self):
        """The ESP mounted nowhere, and a MOUNT_FAT that mounts it read-only (its EFI/rime made unwritable) and makes
        it writable only through `.writable()`, as rime-boot-good does. Returns the calls made."""
        f = self.f
        with open(f.cfg["mountinfo"], "w") as fh:
            fh.write("24 1 0:22 / / rw - btrfs /dev/vda3 rw\n")
        calls = []
        rime = os.path.join(self.esp, "EFI", "rime")
        os.makedirs(rime, exist_ok=True)

        def perms(mode):
            os.chmod(rime, mode | 0o111)
            for n in os.listdir(rime):
                os.chmod(os.path.join(rime, n), mode)

        def fake_mount(dev, where, write=False):
            calls.append("mount-rw" if write else "mount")
            os.symlink(self.esp, where)
            state = {"rw": write}
            perms(0o644 if write else 0o444)

            def unmount():
                calls.append("umount")
                perms(0o644)
                os.unlink(where)

            def writable():
                if not state["rw"]:
                    calls.append("rw")
                    perms(0o644)
                    state["rw"] = True

            unmount.writable = writable
            return unmount

        real = HOOK.MOUNT_FAT
        HOOK.MOUNT_FAT = fake_mount
        self.addCleanup(setattr, HOOK, "MOUNT_FAT", real)
        self.addCleanup(perms, 0o644)
        return calls

    def test_mark_good_mounts_read_only_and_writes_only_what_it_has_to(self):
        # A read-write vfat mount marks the ESP dirty even when nothing is written: with hideMenu off and nothing
        # stale, the ESP is never made writable.
        f = self.f
        self.assertEqual(f.run("oneshot", "anticheat"), 0, f.stderr)
        f.cfg["hideMenu"] = False
        calls = self.mounted_nowhere()
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertEqual(calls, ["mount", "umount"])
        self.assertEqual(HOOK.parse_envblock(slurp(self.env)), self.ONE, "a valid one is kept")
        # The entry gone from the menu: the stale one-shot is cleared, and only then is the ESP made writable.
        menu = os.path.join(f.boot, "grub2", "rime-nixos.cfg")
        text = slurp(menu, "r")
        with open(menu, "w") as fh:
            fh.write(text.replace(HOOK.oneshot_line(1, "anticheat") + "        fi\n", ""))
        calls.clear()
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertEqual(calls, ["mount", "rw", "umount"])
        self.assertEqual(HOOK.parse_envblock(slurp(self.env)), {**self.ONE, "rime_oneshot": ""})
        # hideMenu on: the flag is a write at every good start, so the ESP is mounted read-write at once.
        f.cfg["hideMenu"] = True
        calls.clear()
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertEqual(calls, ["mount-rw", "umount"])
        self.assertEqual(HOOK.parse_envblock(slurp(self.env))["rime_boot_ok"], "1")

    def test_mark_good_reads_the_menu_on_the_esp_when_the_esp_is_the_boot_directory(self):
        # bootDir is the ESP and it is mounted nowhere: the menu is read from the ESP rime-boot-good mounted.
        f = self.f
        self.assertEqual(f.run("oneshot", "anticheat"), 0, f.stderr)
        f.cfg["hideMenu"] = False
        menu = os.path.join(f.boot, "grub2", "rime-nixos.cfg")
        text = slurp(menu, "r").replace(HOOK.oneshot_line(1, "anticheat") + "        fi\n", "")
        os.makedirs(os.path.join(self.esp, "grub2"), exist_ok=True)
        with open(os.path.join(self.esp, "grub2", "rime-nixos.cfg"), "w") as fh:
            fh.write(text)
        os.rename(os.path.join(f.boot, "grub2"), os.path.join(f.boot, "grub2.away"))
        calls = self.mounted_nowhere()
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertEqual(calls, ["mount", "rw", "umount"])
        self.assertEqual(HOOK.parse_envblock(slurp(self.env)), {**self.ONE, "rime_oneshot": ""})
        # Neither readable: a one-shot set during this start is left as it is, and said.
        os.unlink(os.path.join(self.esp, "grub2", "rime-nixos.cfg"))
        with open(self.env, "wb") as fh:
            fh.write(HOOK.envblock(self.ONE))
        calls.clear()
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertEqual(calls, ["mount", "umount"])
        self.assertEqual(HOOK.parse_envblock(slurp(self.env)), self.ONE)
        self.assertIn("no written menu to check a pending one-shot against", f.stderr)

    def test_boot_once_mounts_read_write_at_once(self):
        # A write is certain: no read-only mount that the kernel would refuse (EBUSY) while /efi holds it read-write.
        f = self.f
        calls = self.mounted_nowhere()
        self.assertEqual(f.run("oneshot", "anticheat"), 0, f.stderr)
        self.assertEqual(calls, ["mount-rw", "umount"])
        self.assertEqual(HOOK.parse_envblock(slurp(self.env)), self.ONE)

    def test_a_one_shot_grub_could_not_clear_never_outlives_the_start_after_it(self):
        # GRUB loaded it but its save_env failed, so it started the default entry and the variable stayed. The menu
        # still lists the entry, so the stale-entry rule keeps it; the boot id says it was set before this start.
        f = self.f
        self.assertEqual(f.run("oneshot", "anticheat"), 0, f.stderr)
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertEqual(HOOK.parse_envblock(slurp(self.env))["rime_oneshot"], "anticheat", "this start's is kept")
        self.assertTrue(self.listed())
        self.new_start("5d1e7a3c-8b2f-4e6d-a9c0-1f4b7e2d6a85")
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertEqual(HOOK.parse_envblock(slurp(self.env)),
                         {**self.ONE, "rime_oneshot": "", "rime_boot_ok": "1"})
        self.assertIn("cleared the one-shot start of 'anticheat' set before this start", f.stderr)
        # From the ESP mounted nowhere too (made writable first), and one with no boot id is from an earlier start.
        with open(self.env, "wb") as fh:
            fh.write(HOOK.envblock({"rime_oneshot": "anticheat"}))
        f.cfg["hideMenu"] = False
        calls = self.mounted_nowhere()
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertEqual(calls, ["mount", "rw", "umount"])
        self.assertEqual(HOOK.parse_envblock(slurp(self.env)), {"rime_oneshot": ""})

    @unittest.skipUnless(os.environ.get("GRUB_EDITENV"), "GRUB_EDITENV not set")
    def test_grub_editenv_reads_it(self):
        import subprocess
        f = self.f
        self.assertEqual(f.run("oneshot", "anticheat"), 0, f.stderr)
        out = subprocess.run([os.environ["GRUB_EDITENV"], self.env, "list"], check=True, capture_output=True,
                             text=True).stdout
        self.assertEqual(out.split(), ["rime_oneshot=anticheat", f"rime_oneshot_boot={self.BOOT}"])


def bootc_custom_cfg(old):
    """What the bootc helper writes for a custom.cfg holding `old` (None = no file)."""
    import subprocess
    head = ""
    if old:  # the helper runs awk only on a non-empty file ([ -s ])
        with tempfile.NamedTemporaryFile("w", delete=False) as fh:
            fh.write(old)
        try:
            head = subprocess.run(
                ["awk", "-v", "b=" + HOOK.SB_BEGIN, "-v", "e=" + HOOK.SB_END, BOOTC_AWK, fh.name],
                check=True, capture_output=True).stdout.decode()  # bytes: text mode would turn \r\n into \n
        finally:
            os.unlink(fh.name)
    return head + HOOK.SB_BLOCK


class SecureBootKeyTest(unittest.TestCase):
    """The way back when Secure Boot refuses the kernel: the Rime certificate on the ESP and the bootc helper's
    "Enrol the Rime OS Secure Boot key" block in custom.cfg."""

    def setUp(self):
        self.f = Fixture(self)
        self.addCleanup(self.f.cleanup)
        self.cert = os.path.join(self.f.root, "rime-mok.der")
        with open(self.cert, "wb") as fh:
            fh.write(FAKE_DER)
        self.f.cfg["mokCert"] = self.cert
        self.f.generation(1)

    def mokmanager(self, esp=None):
        p = os.path.join(esp or self.f.boot, "EFI", "fedora", "mmx64.efi")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(b"MZ mokmanager")

    def esp_cert(self, esp=None):
        return os.path.join(esp or self.f.boot, "EFI", "rime", "rime-mok.der")

    def custom(self, text=None):
        p = os.path.join(self.f.boot, "grub2", "custom.cfg")
        if text is not None:
            with open(p, "w") as fh:
                fh.write(text)
        return slurp(p, "r") if os.path.exists(p) else None

    def test_block_is_the_bootc_helpers_byte_for_byte(self):
        b = HOOK.SB_BLOCK
        self.assertEqual(hashlib.sha256(b.encode()).hexdigest(), BOOTC_BLOCK_SHA256)
        lines = b.splitlines()
        self.assertEqual((lines[0], lines[-1]), (HOOK.SB_BEGIN, HOOK.SB_END))
        self.assertEqual((HOOK.SB_BEGIN, HOOK.SB_END),
                         ("### BEGIN rime-secureboot-key ###", "### END rime-secureboot-key ###"))
        # Shown only when shim reports Secure Boot on: the menuentry sits inside the $shim_lock guard.
        guard = lines.index('  if [ "$shim_lock" = "y" ]; then')
        entry = next(i for i, l in enumerate(lines) if l.lstrip().startswith("menuentry "))
        self.assertLess(guard, entry)
        self.assertEqual(lines[-3:-1], ["  fi", "fi"])
        # The certificate it searches for is the one the hook places; it chainloads the MokManager the hook requires.
        self.assertIn("--set=rime_esp /" + "/".join(HOOK.SB_CERT_REL) + ";", b)
        self.assertIn("chainloader ($rime_esp)/" + "/".join(HOOK.SB_MOKMANAGER_REL) + "\n", b)
        # No machine-specific value: no UUID, no fs-uuid search, no hostname.
        self.assertNotRegex(b, r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-|--fs-uuid|[0-9A-F]{4}-[0-9A-F]{4}")

    def test_bls_places_the_certificate_and_the_entry(self):
        f = self.f
        self.mokmanager()
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertEqual(slurp(self.esp_cert()), FAKE_DER)
        self.assertEqual(os.listdir(os.path.dirname(self.esp_cert())), ["rime-mok.der"])  # no temporary left
        self.assertEqual(self.custom(), HOOK.INCLUDE_BLOCK + "\n" + HOOK.SB_BLOCK)
        self.assertIn("certificate written to", f.stderr)
        before = tree(f.boot)
        time.sleep(0.02)
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertEqual(tree(f.boot), before)  # identical certificate and custom.cfg: nothing rewritten
        self.assertNotIn("certificate written to", f.stderr)

    def test_a_different_certificate_is_replaced(self):
        f = self.f
        self.mokmanager()
        os.makedirs(os.path.dirname(self.esp_cert()))
        with open(self.esp_cert(), "wb") as fh:
            fh.write(b"\x30 an older key")
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertEqual(slurp(self.esp_cert()), FAKE_DER)

    def test_no_mokmanager_no_certificate_no_entry(self):
        f = self.f
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertFalse(os.path.exists(os.path.join(f.boot, "EFI", "rime")))
        self.assertNotIn(HOOK.SB_BEGIN, self.custom())
        self.assertIn("has no EFI/fedora/mmx64.efi", f.stderr)
        self.assertIn("the menu has no Secure Boot key entry (the rest of the menu is written)", f.stderr)
        self.assertNotIn("boot menu entry not written", f.stderr)

    def test_a_block_already_there_is_kept_when_the_hook_does_not_write_one(self):
        f = self.f
        old = "# mine\n\n" + HOOK.SB_BLOCK
        for why in ("no mokmanager", "no certificate", "unreadable certificate"):
            if why == "no certificate":
                f.cfg["mokCert"] = None
            elif why == "unreadable certificate":
                f.cfg["mokCert"] = os.path.join(f.root, "missing.der")
            self.custom(old)
            self.assertEqual(f.run("install"), 0, f.stderr)
            self.assertEqual(self.custom(), old + HOOK.INCLUDE_BLOCK, why)
            self.assertEqual(self.custom().count(HOOK.SB_BEGIN), 1, why)
            self.assertFalse(os.path.exists(self.esp_cert()), why)

    def test_existing_block_is_replaced_whole_and_everything_else_kept(self):
        f = self.f
        self.mokmanager()
        windows = "# Rime OS: Windows is installed beside Rime on this machine.\nmenuentry 'Windows' --id windows {\n}\n"
        stale = HOOK.SB_BEGIN + "\n# an older version of the entry\nmenuentry 'old' {\n}\n" + HOOK.SB_END + "\n"
        self.custom(windows + "\n" + stale + "\n" + HOOK.INCLUDE_BLOCK + "\n\n")
        self.assertEqual(f.run("install"), 0, f.stderr)
        got = self.custom()
        self.assertEqual(got.count(HOOK.SB_BEGIN), 1)
        self.assertEqual(got.count(HOOK.SB_END), 1)
        self.assertNotIn("an older version", got)
        # The blank lines around the old block stay, as with the bootc helper (only the marked lines go).
        self.assertEqual(got, windows + "\n\n" + HOOK.INCLUDE_BLOCK + "\n" + HOOK.SB_BLOCK)
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertEqual(self.custom(), got)

    def test_same_bytes_as_the_bootc_helper_and_a_fixed_point_of_both(self):
        win = "menuentry 'Windows' --id windows {\n  chainloader /EFI/Microsoft/Boot/bootmgfw.efi\n}\nset timeout=5\n"
        unterminated = win + HOOK.SB_BEGIN + "\nunterminated\n" + win
        cases = [None, "", "\n\n", win, win.rstrip("\n"), win + "\n\n\n",
                 win + "\n" + HOOK.SB_BLOCK, HOOK.SB_BLOCK + win, HOOK.SB_BLOCK + HOOK.SB_BLOCK,
                 unterminated, "a\r\n" + HOOK.SB_BEGIN + "\r\nb\n",
                 HOOK.INCLUDE_BLOCK + "\n" + HOOK.SB_BLOCK + "\n" + win]
        for old in cases:
            mine = HOOK.with_secureboot_block(old)
            self.assertEqual(mine, bootc_custom_cfg(old), repr(old))
            self.assertEqual(mine.count(HOOK.SB_BLOCK), 1, repr(old))
            self.assertTrue(mine.endswith(HOOK.SB_BLOCK), repr(old))
            self.assertEqual(HOOK.with_secureboot_block(mine), mine, repr(old))
            self.assertEqual(bootc_custom_cfg(mine), mine, repr(old))
            # What the hook writes: one include block, one Secure Boot block.
            new = HOOK.custom_cfg(old, True)
            self.assertEqual(new.count(HOOK.INCLUDE_BLOCK), 1, repr(old))
            self.assertEqual(new.split("\n").count(HOOK.SB_BEGIN), 1, repr(old))  # marker LINES ("...###\r" is none)
            if old is unterminated:
                # The unterminated BEGIN took the include block with it; it is put back, after the Secure Boot block,
                # and the next run settles.
                self.assertTrue(new.endswith(HOOK.SB_BLOCK + HOOK.INCLUDE_BLOCK), new)
                new = HOOK.custom_cfg(new, True)
            # A fixed point of the hook and of the bootc helper: a migrated machine never flips between the two.
            self.assertEqual(HOOK.custom_cfg(new, True), new, repr(old))
            self.assertEqual(bootc_custom_cfg(new), new, repr(old))
            self.assertTrue(new.endswith(HOOK.SB_BLOCK), repr(old))

    def test_custom_cfg_writes_only_a_mounted_fat_esp_at_boot_efi(self):
        f = self.f
        f.make_ostree_boot()
        f.cfg["grubPath"] = "/boot"
        esp = os.path.join(f.boot, "efi")
        self.mokmanager(esp)
        mi = os.path.join(f.root, "mountinfo")
        f.cfg["mountinfo"] = mi
        boot = os.path.realpath(f.boot)
        base = "24 1 0:22 / / rw - btrfs /dev/vda3 rw\n31 24 0:31 /boot %s rw - btrfs /dev/vda3 rw\n" % boot
        bootc_cfg = f.windows + "\n" + HOOK.SB_BLOCK  # what bootc's helper left there
        self.custom(bootc_cfg)
        # Not mounted (bootc never mounts it): the hook does not go looking for one. With no entry in the menu it says
        # so, and that the rest of the menu is written (it printed "boot menu entry not written" and wrote the menu).
        with open(mi, "w") as fh:
            fh.write(base)
        self.custom(f.windows)
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertIn("/efi is not a mounted FAT filesystem (not mounted)", f.stderr)
        self.assertIn("the certificate is not placed, and the menu has no Secure Boot key entry (the rest of the menu "
                      "is written)", f.stderr)
        self.assertFalse(os.path.exists(self.esp_cert(esp)))
        # bootc's block there and the helper's stamp naming this certificate and this block (a moved machine, every
        # hook run): nothing would change, and nothing is said; the block stays.
        stamp = os.path.join(f.root, "stamp")
        f.cfg["sbStamp"] = stamp
        with open(stamp, "w") as fh:
            fh.write(hashlib.sha256(FAKE_DER).hexdigest() + hashlib.sha256(HOOK.SB_BLOCK.encode()).hexdigest() + "\n")
        self.custom(bootc_cfg)
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertNotIn("secure boot key", f.stderr)
        self.assertIn("menu: ", f.stderr)  # the run logged, and wrote the menu
        self.assertFalse(os.path.exists(self.esp_cert(esp)))
        self.assertEqual(self.custom(), bootc_cfg + HOOK.INCLUDE_BLOCK)
        # The block in the menu is not the one the stamp names (edited since): said.
        edited = f.windows + "\n" + HOOK.SB_BLOCK.replace("press a key within 10 seconds", "press a key")
        self.custom(edited)
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertIn("the certificate is not placed (the certificate on the ESP is not known", f.stderr)
        self.assertEqual(self.custom(), edited + HOOK.INCLUDE_BLOCK)
        # The helper placed another certificate (a new key this run cannot put on the unmounted ESP), or recorded
        # nothing: said, every run.
        for recorded in (hashlib.sha256(b"\x30 an older key").hexdigest() + hashlib.sha256(HOOK.SB_BLOCK.encode()).hexdigest(),
                         None):
            if recorded is None:
                os.remove(stamp)
            else:
                with open(stamp, "w") as fh:
                    fh.write(recorded + "\n")
            self.custom(bootc_cfg)
            self.assertEqual(f.run("install"), 0, f.stderr)
            self.assertIn("the certificate is not placed (the certificate on the ESP is not known to be this one: "
                          "nothing recorded placing it), and the Secure Boot key entry already in the menu is kept as it "
                          "is", f.stderr)
            self.assertEqual(self.custom(), bootc_cfg + HOOK.INCLUDE_BLOCK)
        # A FAT filesystem mounted there that is Windows' ESP: never written.
        os.makedirs(os.path.join(esp, "EFI", "Microsoft", "Boot"))
        with open(os.path.join(esp, "EFI", "Microsoft", "Boot", "bootmgfw.efi"), "wb") as fh:
            fh.write(b"MZ windows")
        with open(mi, "w") as fh:
            fh.write(base + "40 31 0:40 / %s/efi rw - vfat /dev/vda1 rw\n" % boot)
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertIn("Windows Boot Manager", f.stderr)
        self.assertFalse(os.path.exists(self.esp_cert(esp)))
        # Rime's own ESP mounted at /boot/efi: certificate and entry, the Windows entry and the include kept.
        shutil.rmtree(os.path.join(esp, "EFI", "Microsoft"))
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertEqual(slurp(self.esp_cert(esp)), FAKE_DER)
        self.assertEqual(self.custom(), f.windows + "\n" + HOOK.INCLUDE_BLOCK + "\n" + HOOK.SB_BLOCK)

    def test_a_failed_placement_writes_no_entry_and_does_not_fail_the_switch(self):
        f = self.f
        self.mokmanager()
        real = HOOK.atomic_write

        def fails_on_esp(path, data, mode=0o644):
            if path.endswith("rime-mok.der"):
                raise OSError(28, "No space left on device")
            return real(path, data, mode)

        HOOK.atomic_write = fails_on_esp
        try:
            self.assertEqual(f.run("install"), 0, f.stderr)
        finally:
            HOOK.atomic_write = real
        self.assertIn("could not place", f.stderr)
        self.assertNotIn(HOOK.SB_BEGIN, self.custom())
        self.assertTrue(os.path.exists(os.path.join(f.boot, "loader", "entries", "rime-generation-1.conf")))

    def test_not_a_der_certificate(self):
        f = self.f
        self.mokmanager()
        with open(self.cert, "wb") as fh:
            fh.write(b"-----BEGIN CERTIFICATE-----\n")
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertIn("is not a DER certificate", f.stderr)
        self.assertFalse(os.path.exists(self.esp_cert()))
        self.assertNotIn(HOOK.SB_BEGIN, self.custom())

    def test_making_room_decides_once_and_both_menus_carry_the_entry(self):
        f = self.f
        self.mokmanager()
        f.cfg["reserveMiB"] = 1
        f.virtual_capacity(1 + 4.5)
        for n in (1, 2):
            f.generation(n, kernel=bytes([n]) * MiB, initrd=bytes([100 + n]) * MiB)
        self.assertEqual(f.run("install"), 0, f.stderr)
        os.symlink(os.path.realpath(os.path.join(f.profiles, "system-2-link")), f.cfg["bootedSystem"])
        for n in (3, 4):
            f.generation(n, kernel=bytes([n]) * MiB, initrd=bytes([100 + n]) * MiB)
        calls, customs = [], []
        real_place, real_write = HOOK.place_secureboot_key, HOOK.write_menus

        def place(*a):
            calls.append(a)
            return real_place(*a)

        def write(*a):
            real_write(*a)
            customs.append(self.custom())

        HOOK.place_secureboot_key, HOOK.write_menus = place, write
        try:
            self.assertEqual(f.run("install"), 0, f.stderr)
        finally:
            HOOK.place_secureboot_key, HOOK.write_menus = real_place, real_write
        self.assertIn("making room", f.stderr)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(customs), 2)
        for c in customs:
            self.assertTrue(c.endswith(HOOK.SB_BLOCK), c)
            self.assertEqual(c.count(HOOK.SB_BEGIN), 1)


class HideMenuTest(unittest.TestCase):
    """hideMenu: the menu waits 1 s hidden after a start that went well (EFI/rime/boot.env on the ESP GRUB was
    loaded from, set by `rime-boot mark-good`, cleared by GRUB at every start) and is shown otherwise."""

    UUID = "1c417de2-5766-455f-9318-198610885424"

    def setUp(self):
        self.f = Fixture(self)
        self.addCleanup(self.f.cleanup)
        f = self.f
        f.generation(1)
        self.esp = os.path.join(f.root, "esp")
        os.makedirs(os.path.join(self.esp, "EFI", "fedora"))
        self.devfile = os.path.join(f.root, "dev-nvme0n1p1")  # stands in for the block device
        with open(self.devfile, "wb"):
            pass
        devdir = os.path.join(f.root, "by-partuuid")
        os.makedirs(devdir)
        os.symlink(self.devfile, os.path.join(devdir, self.UUID))
        self.efivars = os.path.join(f.root, "efivars")
        os.makedirs(self.efivars)
        self.mi = os.path.join(f.root, "mountinfo")
        f.cfg.update(efivars=self.efivars, devDir=devdir, mountinfo=self.mi,
                     espMountDir=os.path.join(f.root, "run-esp"))
        self.loader_uuid(self.UUID.upper())  # GRUB writes it upper case
        self.mounts(f"40 24 0:40 / {self.esp} rw,relatime - vfat {self.devfile} rw\n")

    def test_block_finds_the_esp_in_fedoras_grub(self):
        # Fedora's GRUB leaves $cmdpath empty and names its own directory in $fw_path (measured in OVMF): a block
        # that read $cmdpath alone never hid the menu on a real Rime machine.
        b = HOOK.HIDE_BLOCK
        self.assertIn('"${cmdpath}"', b)
        self.assertIn('"${fw_path}"', b)
        self.assertLess(b.index('"${cmdpath}"'), b.index('"${fw_path}"'))
        self.assertIn('if [ -n "${rime_boot_esp}" ]; then', b)

    def loader_uuid(self, text):
        p = os.path.join(self.efivars, f"LoaderDevicePartUUID-{HOOK.LOADER_GUID}")
        if text is None:
            os.unlink(p)
            return
        with open(p, "wb") as fh:
            fh.write(b"\x06\x00\x00\x00" + (text + "\0").encode("utf-16-le"))

    def mounts(self, text):
        with open(self.mi, "w") as fh:
            fh.write("24 1 0:22 / / rw - btrfs /dev/vda3 rw\n" + text)

    def flag(self, esp=None):
        p = os.path.join(esp or self.esp, "EFI", "rime", "boot.env")
        return slurp(p) if os.path.exists(p) else None

    def menu(self):
        return self.f.read("grub2/rime-nixos.cfg")

    def test_bls_menu_ends_with_the_block_after_the_default(self):
        f = self.f
        self.assertEqual(f.run("install"), 0, f.stderr)
        m = self.menu()
        self.assertTrue(m.endswith(HOOK.HIDE_BLOCK), m)
        self.assertLess(m.index("\nset default=rime-generation-1\n"), m.index(HOOK.HIDE_BLOCK))
        self.assertIn("set timeout_style=menu\nset timeout=5\n", m)  # the menu is still the default
        # The flag is cleared before the menu is hidden, and hiding needs the write to have worked.
        self.assertLess(HOOK.HIDE_BLOCK.index("set rime_boot_ok=0"), HOOK.HIDE_BLOCK.index("save_env"))
        self.assertLess(HOOK.HIDE_BLOCK.index("if save_env"), HOOK.HIDE_BLOCK.index("timeout_style=hidden"))
        self.assertEqual(f.run("check"), 0, f.stdout + f.stderr)  # check still finds the default
        self.assertEqual(json.loads(f.stdout)["default_generation"], 1)

    def test_custom_cfg_block_after_every_entry_and_never_with_another_system(self):
        f = self.f
        f.make_ostree_boot()  # custom.cfg holds the bootc installer's Windows entry
        f.cfg["grubPath"] = "/boot"
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertNotIn("rime_boot_ok", self.menu())
        self.assertIn("entry for another system", f.stderr)
        # Only Rime's blocks left (the Secure Boot key entry is Rime's): the menu hides after a good start.
        with open(os.path.join(f.boot, "grub2", "custom.cfg"), "w") as fh:
            fh.write(HOOK.SB_BLOCK)
        self.assertEqual(f.run("install"), 0, f.stderr)
        m = self.menu()
        self.assertTrue(m.endswith(HOOK.HIDE_BLOCK), m)
        self.assertLess(m.rindex("menuentry "), m.index(HOOK.HIDE_BLOCK))
        self.assertEqual(f.run("check"), 0, f.stdout + f.stderr)

    def test_other_entries(self):
        self.assertFalse(HOOK.other_entries(None))
        self.assertFalse(HOOK.other_entries(HOOK.INCLUDE_BLOCK + "\n" + HOOK.SB_BLOCK))
        self.assertTrue(HOOK.other_entries("menuentry 'Windows' {\n}\n" + HOOK.INCLUDE_BLOCK))
        self.assertTrue(HOOK.other_entries(HOOK.SB_BLOCK + "  submenu 'More' {\n}\n"))
        self.assertTrue(HOOK.other_entries(HOOK.SB_BEGIN + "\n" + HOOK.SB_END + "\nmenuentry x {\n}\n"))

    def test_off(self):
        f = self.f
        f.cfg["hideMenu"] = False
        self.assertEqual(f.run("install"), 0, f.stderr)
        self.assertNotIn("rime_boot_ok", self.menu())
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertIsNone(self.flag())

    def test_mark_good_creates_the_block(self):
        f = self.f
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        data = self.flag()
        self.assertEqual(len(data), 1024)
        self.assertEqual(HOOK.parse_envblock(data), {"rime_boot_ok": "1"})
        self.assertTrue(data.startswith(b"# GRUB Environment Block\nrime_boot_ok=1\n#"))
        self.assertIn("the next start hides the menu", f.stderr)

    def test_mark_good_rewrites_grubs_block_in_place_and_keeps_its_other_variables(self):
        f = self.f
        p = os.path.join(self.esp, "EFI", "rime", "boot.env")
        os.makedirs(os.path.dirname(p))
        with open(p, "wb") as fh:  # what GRUB's save_env left: cleared, plus a variable of someone else's
            fh.write(HOOK.envblock({"other": "kept", "rime_boot_ok": "0"}))
        ino = os.stat(p).st_ino
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertEqual(os.stat(p).st_ino, ino)  # in place: the blocks GRUB writes stay the same
        self.assertEqual(HOOK.parse_envblock(self.flag()), {"other": "kept", "rime_boot_ok": "1"})
        before = os.stat(p).st_mtime_ns
        time.sleep(0.01)
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertIn("already set", f.stderr)
        self.assertEqual(os.stat(p).st_mtime_ns, before)  # nothing written the second time

    def test_mark_good_replaces_a_damaged_block(self):
        f = self.f
        p = os.path.join(self.esp, "EFI", "rime", "boot.env")
        os.makedirs(os.path.dirname(p))
        with open(p, "wb") as fh:
            fh.write(b"rime_boot_ok=1\n")  # not a 1024-byte block: GRUB would refuse it
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertEqual(HOOK.parse_envblock(self.flag()), {"rime_boot_ok": "1"})

    def test_mark_good_with_a_full_block_logs_and_exits_zero(self):
        # GRUB's block is 1024 bytes; one with no room left for the flag is left as it is, the unit does not fail.
        f = self.f
        p = os.path.join(self.esp, "EFI", "rime", "boot.env")
        os.makedirs(os.path.dirname(p))
        full = HOOK.envblock({"other": "x" * (1024 - len(HOOK.ENVBLK_HEADER) - len("other=\n"))})
        with open(p, "wb") as fh:
            fh.write(full)
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertIn("environment block too large", f.stderr)
        self.assertEqual(self.flag(), full)

    def test_mark_good_never_guesses(self):
        f = self.f
        self.loader_uuid(None)  # not started by a boot loader that says where from
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertIn("no LoaderDevicePartUUID", f.stderr)
        self.loader_uuid("not-a-uuid")
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.loader_uuid("00000000-0000-0000-0000-000000000000")  # a partition that is not here
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertIn("does not exist", f.stderr)
        self.assertIsNone(self.flag())

    def test_mark_good_never_writes_windows_esp(self):
        f = self.f
        d = os.path.join(self.esp, "EFI", "Microsoft", "Boot")
        os.makedirs(d)
        with open(os.path.join(d, "bootmgfw.efi"), "wb") as fh:
            fh.write(b"MZ windows")
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertIn("Windows Boot Manager", f.stderr)
        self.assertIsNone(self.flag())

    def test_mark_good_mounts_the_esp_when_it_is_not_mounted_read_write(self):
        f = self.f
        calls = []
        real = HOOK.MOUNT_FAT

        def fake_mount(dev, where, write=False):
            calls.append(("mount", dev, where, write))
            os.makedirs(where, exist_ok=True)

            def unmount():
                calls.append(("umount", where))

            unmount.writable = lambda: None if write else calls.append(("rw", where))
            return unmount

        HOOK.MOUNT_FAT = fake_mount
        self.addCleanup(setattr, HOOK, "MOUNT_FAT", real)
        # Mounted read-only only (or an autofs at /efi): not used.
        self.mounts(f"40 24 0:40 / {self.esp} ro,relatime - vfat {self.devfile} ro\n"
                    "41 24 0:41 / /efi rw,relatime - autofs systemd-1 rw\n")
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        run_esp = f.cfg["espMountDir"]
        dev = os.path.join(f.cfg["devDir"], self.UUID)
        # hideMenu on: the flag is certain, so read-write at once.
        self.assertEqual(calls, [("mount", dev, run_esp, True), ("umount", run_esp)])
        self.assertEqual(HOOK.parse_envblock(self.flag(run_esp)), {"rime_boot_ok": "1"})
        self.assertIsNone(self.flag())
        # Mounted read-write where this process cannot write (outside the unit's ReadWritePaths): passed over for a
        # mount of its own.
        real_access = os.access
        os.access = lambda path, mode, *a, **k: path != self.esp and real_access(path, mode, *a, **k)
        self.addCleanup(setattr, os, "access", real_access)
        self.mounts(f"40 24 0:40 / {self.esp} rw,relatime - vfat {self.devfile} rw\n")
        os.unlink(os.path.join(run_esp, "EFI", "rime", "boot.env"))
        calls.clear()
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertEqual(calls, [("mount", dev, run_esp, True), ("umount", run_esp)])
        self.assertEqual(HOOK.parse_envblock(self.flag(run_esp)), {"rime_boot_ok": "1"})
        # The mount fails (a write-protected ESP): exit 0, the menu stays shown.

        def failing(dev, where, write=False):
            raise OSError(errno.EROFS, "Read-only file system", dev)

        HOOK.MOUNT_FAT = failing
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertIn("could not mount the ESP", f.stderr)

    def test_the_hook_program_itself_never_mounts(self):
        """`rime-boot` is the boot hook: it cannot mount (no ctypes, boot-loader-scan). Only rime-boot-good, the
        service's program, hands it a mount; without one an unmounted ESP means the menu stays shown."""
        f = self.f
        self.assertIsNone(HOOK.MOUNT_FAT)
        self.mounts(f"40 24 0:40 / {self.esp} ro,relatime - vfat {self.devfile} ro\n")
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        self.assertIn("does not mount", f.stderr)
        self.assertIsNone(self.flag())
        self.assertIsNone(self.flag(f.cfg["espMountDir"]))

    @unittest.skipUnless(os.environ.get("GRUB_EDITENV"), "GRUB_EDITENV not set")
    def test_grub_editenv_reads_and_writes_the_same_block(self):
        """The block is GRUB's own format: grub-editenv (GRUB's code) reads what mark-good writes, and mark-good
        reads and rewrites what GRUB writes."""
        import subprocess
        f = self.f
        ed = os.environ["GRUB_EDITENV"]
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        p = os.path.join(self.esp, "EFI", "rime", "boot.env")
        out = subprocess.run([ed, p, "list"], check=True, capture_output=True, text=True).stdout
        self.assertEqual(out.split(), ["rime_boot_ok=1"])
        subprocess.run([ed, p, "set", "rime_boot_ok=0", "other=x"], check=True)
        self.assertEqual(HOOK.parse_envblock(self.flag()), {"rime_boot_ok": "0", "other": "x"})
        self.assertEqual(f.run("mark-good"), 0, f.stderr)
        out = subprocess.run([ed, p, "list"], check=True, capture_output=True, text=True).stdout
        self.assertEqual(sorted(out.split()), ["other=x", "rime_boot_ok=1"])


if __name__ == "__main__":
    HOOK = load_hook(sys.argv.pop(1))
    unittest.main(verbosity=2)
