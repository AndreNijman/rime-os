"""Runs the real tools against made-up images, a made-up phone file tree and a stand-in fastboot.

Needs mke2fs, debugfs, mkfs.erofs, fsck.erofs, img2simg, simg2img, busybox and ssh, and what the image builder runs
(avbtool, mkbootimg, mkdtboimg, dtc, fdtoverlay, lz4) with openssl for its key: a missing one fails the run, never skips it.
"""

import contextlib
import functools
import hashlib
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from rime_provision import avb, backup, camera, device, firmware, flasher, images, rescue, tpu
from rime_provision import avb, backup, device, firmware, flasher, images, modem, rescue, tpu
from rime_provision.__main__ import main
from rime_provision.common import Refused

SERIAL = "38TEST"
BOOTLOADER = "lynx-17.0-15199429"
STOCK_INDEX = 1783209600
SIZES = dict.fromkeys(device.BOOT_IMAGES, 256 * 1024)
MAGIC = {"boot": b"ANDROID!", "init_boot": b"ANDROID!", "vendor_boot": b"VNDRBOOT",
         "vendor_kernel_boot": b"VNDRBOOT", "dtbo": b"\xd7\xb7\xab\x1e"}
# What a real 7a has beside the partitions Rime may write; none of these may ever be a flash target.
FORBIDDEN = [
    *(f"{n}_a" for n in device.BOOT_IMAGES), *device.BOOT_IMAGES, "super", "metadata", "misc", "frp", "devinfo",
    "persist", "efs", "efs_backup", "modem_userdata", "modem", "modem_a", "modem_b", "radio", "bootloader",
    "vbmeta", "vbmeta_a", "vbmeta_b", "vbmeta_system_b", "vbmeta_vendor_b", "abl_a", "abl_b", "bl1_b", "bl2_b",
    "bl31_b", "pbl_b", "tzsw_b", "gsa_b", "ldfw_b", "mfg_data", "avb_custom_key", "gpt", "all", "",
    "userdata ", " userdata", "USERDATA", "Boot_b", "boot_b\n", "boot_b:modem_b", "boot_b,persist",
]


def footered(body, size, index):
    """An image padded to `size` with an unsigned vbmeta header and an AVB footer."""
    header = bytearray(256)
    header[:4] = b"AVB0"
    struct.pack_into(">Q", header, 112, index)
    data = bytearray(size)
    data[: len(body)] = body
    data[4096 : 4096 + 256] = header
    data[-64:] = struct.pack(">4sIIQQQ28x", b"AVBf", 1, 0, 4096, 4096, 256)
    return bytes(data)


def boot_image(name, index=STOCK_INDEX):
    if name in device.FOOTER_REQUIRED:
        return footered(MAGIC[name] + b"kernel", SIZES[name], index)
    return MAGIC[name] + bytes(4096)


WORK = Path(tempfile.mkdtemp(prefix="provision-sets-"))
unittest.addModuleCleanup(shutil.rmtree, WORK)
BUILDER = Path(images.rime_mobile_images.__file__).with_name("build_images.py")
BOARD = Path(__file__).parents[3] / "tests/mobile-images-board.dts"


@functools.cache
def small_descriptor(index):
    """The phone's descriptor with small partitions, so that a set is quick to hash and write."""
    data = json.loads(BUILDER.with_name("lynx.json").read_text())
    data["avb"]["partition_sizes"] = {name: hex(SIZES[name]) for name in data["avb"]["partition_sizes"]}
    data["avb"]["rollback_index"] = str(index)
    path = WORK / f"small-{index}.json"
    path.write_text(json.dumps(data))
    return path


@functools.cache
def builder_inputs():
    folder = WORK / "inputs"
    (folder / "root").mkdir(parents=True)
    (folder / "root/data").write_bytes(os.urandom(2 * backup.MIB))
    (folder / "Image").write_bytes(bytes(56) + b"ARM\x64" + bytes(4096))
    for command in (
        ["dtc", "-q", "-@", "-O", "dtb", "-o", folder / "board.dtb", BOARD],
        ["openssl", "genrsa", "-out", folder / "key.pem", "4096"],
        # Not a whole number of MiB, and longer than the pieces the rescue tests send.
        ["mke2fs", "-q", "-t", "ext4", "-b", "4096", "-L", "rime-root", "-d", folder / "root", folder / "rootfs", "3076k"],
        ["sh", "-c", 'cd "$1" && mkdir ramdisk && printf "#!/bin/sh\\n" > ramdisk/init && chmod 755 ramdisk/init && '
                     'cd ramdisk && echo init | busybox cpio -o -H newc > ../ramdisk.cpio', "sh", folder],
    ):
        subprocess.run(command, check=True, capture_output=True)
    return folder


@functools.cache
def built_set(index=STOCK_INDEX, small=True):
    """A set from the real builder, which also runs the real checker on it. Copy it before changing it."""
    inputs, out = builder_inputs(), WORK / f"set-{index}-{small}"
    env = {**os.environ, "RIME_MOBILE_DEVICE": str(small_descriptor(index))} if small else None
    subprocess.run([sys.executable, "-B", BUILDER, "--kernel", inputs / "Image", "--dtb", inputs / "board.dtb", "--ramdisk",
                    inputs / "ramdisk.cpio", "--rootfs", inputs / "rootfs", "--avb-key", inputs / "key.pem",
                    "--source-revision", "a" * 40, "--out", out], check=True, env=env)
    return out


def quiet(function, *args, **kwargs):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        result = function(*args, **kwargs)
    return result, out.getvalue()


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="provision test "))
        self.addCleanup(shutil.rmtree, self.tmp)

    def refused(self, words, function, *args, **kwargs):
        with self.assertRaises(Refused) as caught:
            quiet(function, *args, **kwargs)
        self.assertIn(words, str(caught.exception))


def make_backup(directory, serial=SERIAL):
    directory.mkdir()
    entries = []
    for name in sorted(device.BACKUP_REQUIRED):
        data = name.encode() * 100
        (directory / f"{name}.img").write_bytes(data)
        entries.append({"partition": name, "file": f"{name}.img", "size": len(data),
                        "sha256": hashlib.sha256(data).hexdigest()})
    (directory / "manifest.json").write_text(json.dumps({
        "format": "rime-mobile-backup", "version": 1, "device": "lynx", "serial": serial,
        "taken": "2026-12-28T00:00:00+00:00", "partitions": entries}))


class FlashCase(Case):
    def setUp(self):
        super().setUp()
        self.set = self.tmp / "set"
        shutil.copytree(built_set(), self.set)
        descriptor = images.rime_mobile_images.load_device(small_descriptor(STOCK_INDEX))
        patch = mock.patch.object(images, "DESCRIPTOR", descriptor)
        patch.start()
        self.addCleanup(patch.stop)

        self.stock = self.tmp / "stock.json"
        self.stock_data = {
            "format": "rime-mobile-stock", "version": 1, "device": "lynx", "build": "google/lynx", "baseband": "g5300",
            "factory_sha256": "0" * 64, "bootloader": BOOTLOADER,
            "rollback_index": {n: STOCK_INDEX if n in device.FOOTER_REQUIRED else 0 for n in device.BOOT_IMAGES}}
        self.stock.write_text(json.dumps(self.stock_data))
        self.backup = self.tmp / "backup"
        make_backup(self.backup)

        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        shutil.copy(Path(__file__).parent / "fake-fastboot", bin_dir / "fastboot")
        self.log = self.tmp / "log"
        self.vars = {
            "product": "lynx", "serialno": SERIAL, "unlocked": "yes", "is-userspace": "no", "current-slot": "a",
            "version-bootloader": BOOTLOADER, "battery-soc-ok": "yes", "partition-size:userdata": "0x1000000",
            **{f"partition-size:{n}_b": hex(s) for n, s in SIZES.items()}}
        env = mock.patch.dict(os.environ, {"PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_LOG": str(self.log)})
        env.start()
        self.addCleanup(env.stop)

    def write_manifest(self, **changes):
        entries = []
        for partition, file in images.FILES.items():
            data = (self.set / file).read_bytes()
            entries.append({"partition": partition, "file": file, "size": len(data),
                            "sha256": hashlib.sha256(data).hexdigest()})
        manifest = {"format": "rime-mobile-images", "version": 1, "device": "lynx", "slot": "b",
                    "rollback_index": STOCK_INDEX, "source_revision": "a" * 40, "images": entries, **changes}
        (self.set / "manifest.json").write_text(json.dumps(manifest))
        return manifest

    def flash(self, **options):
        options = {"slot_b_bootloader": BOOTLOADER, "backup_is_current": True, "ask": lambda _prompt: SERIAL, **options}
        os.environ["FAKE_VARS"] = json.dumps(self.vars)
        return flasher.flash(self.set, self.stock, self.backup, SERIAL, **options)

    def writes(self):
        calls = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return [c for c in calls if c != ["devices"] and c != ["-s", SERIAL, "getvar", "all"]]

    def refused_flash(self, words, **options):
        """Refused in a dry run and in a real one, and neither sent the phone anything but queries."""
        self.refused(words, self.flash, **options)
        self.refused(words, self.flash, write=True, **options)
        self.assertEqual(self.writes(), [])


class Allowlist(FlashCase):
    def test_list_is_exactly_slot_b_and_userdata(self):
        self.assertEqual(device.WRITABLE, {
            "boot_b", "init_boot_b", "vendor_boot_b", "vendor_kernel_boot_b", "dtbo_b", "userdata"})
        self.assertFalse(device.WRITABLE & device.BACKUP_REQUIRED)

    def test_every_other_partition_is_refused_at_the_gate(self):
        phone = flasher.Fastboot(SERIAL, write=True)
        for name in FORBIDDEN:
            with self.subTest(partition=name):
                self.refused("allowlist", phone.change, "flash", name, "/tmp/x.img")
        self.assertEqual(self.writes(), [])

    def test_every_other_command_is_refused_at_the_gate(self):
        phone = flasher.Fastboot(SERIAL, write=True)
        for argv in (
            ["erase", "userdata"], ["format", "userdata"], ["-w"], ["flashing", "lock"], ["flashing", "lock_critical"],
            ["flashing", "unlock"], ["oem", "disable-verity"], ["--set-active=a"], ["--set-active=b", "reboot"],
            ["flash", "boot_b"], ["flash", "boot_b", "/x", "flash", "persist", "/y"], ["flashall"], ["update", "/x"],
            ["--slot=all", "flash", "boot_b", "/x"], ["flash", "boot_b", "--slot=a"], ["flash:raw", "boot_b", "/x"],
            ["boot", "/x"], ["set_active", "a"], ["snapshot-update", "cancel"], ["wipe-super"], ["reboot"], [],
        ):
            with self.subTest(argv=argv):
                self.refused("refusing", phone.change, *argv)
        self.assertEqual(self.writes(), [])

    def test_image_set_naming_another_partition_is_refused(self):
        for name in FORBIDDEN:
            with self.subTest(partition=name):
                manifest = self.write_manifest()
                manifest["images"][0]["partition"] = name
                (self.set / "manifest.json").write_text(json.dumps(manifest))
                self.refused_flash("can't be flashed")


class Flashing(FlashCase):
    expected = [f"{n}_b" for n in device.BOOT_IMAGES]

    def test_default_is_a_dry_run(self):
        _, out = quiet(self.flash, ask=lambda _p: self.fail("a dry run must not ask"))
        self.assertEqual(self.writes(), [])
        self.assertIn("Dry run: nothing was written", out)
        self.assertEqual(out.count("would run:"), 7)

    def test_command_line_default_is_a_dry_run(self):
        os.environ["FAKE_VARS"] = json.dumps(self.vars)
        status, _ = quiet(main, ["flash", str(self.set), "--stock", str(self.stock), "--backup", str(self.backup),
                                 "--serial", SERIAL, "--slot-b-bootloader", BOOTLOADER,
                                 "--backup-is-current"])
        self.assertEqual((status, self.writes()), (0, []))

    def test_write_sends_exactly_the_plan(self):
        quiet(self.flash, write=True)
        files = {**images.FILES}
        self.assertEqual(self.writes(), [
            *(["-s", SERIAL, "flash", p, str(self.set / files[p])] for p in [*self.expected, "userdata"]),
            ["-s", SERIAL, "--set-active=b"]])

    def test_keep_userdata(self):
        quiet(self.flash, write=True, keep_userdata=True)
        self.assertEqual([c[3] for c in self.writes()[:-1]], self.expected)

    def test_wrong_confirmation(self):
        for answer in ("", "yes", "lynx", SERIAL.lower()):
            self.refused("not confirmed", self.flash, write=True, ask=lambda _p, a=answer: a)

        def closed(_prompt):
            raise EOFError
        self.refused("not confirmed", self.flash, write=True, ask=closed)
        self.assertEqual(self.writes(), [])

    def test_failure_stops_before_the_slot_switch(self):
        with mock.patch.dict(os.environ, {"FAKE_FAIL": "vendor_boot_b"}):
            self.refused("Stopped at vendor_boot_b; written before it: boot_b, init_boot_b", self.flash, write=True)
        self.assertEqual([c[3] for c in self.writes()], self.expected[:3])

    def test_image_changed_while_waiting_for_the_answer(self):
        def swap(_prompt):
            (self.set / "boot.img").write_bytes(boot_image("boot", STOCK_INDEX + 1))
            return SERIAL
        self.refused("does not match", self.flash, write=True, ask=swap)
        self.assertEqual(self.writes(), [])


class PhoneState(FlashCase):
    def test_wrong_state(self):
        for name, value, words in (
            ("product", "cheetah", "wrong phone"), ("serialno", "OTHER1", "serial"), ("unlocked", "no", "unlock"),
            ("is-userspace", "yes", "fastbootd"), ("battery-soc-ok", "no", "battery"),
            ("version-bootloader", "lynx-16.0-1", "different factory image"), ("current-slot", "b", "--reinstall"),
            ("current-slot", "", "current slot"), ("partition-size:boot_b", "0x8000", "only 32768"),
            ("partition-size:boot_b", "0x80000", "misplaced"), ("partition-size:dtbo_b", "junk", "no size"),
            ("partition-size:userdata", "0x1000", "only 4096"),
        ):
            with self.subTest(name=name, value=value), mock.patch.dict(self.vars, {name: value}):
                self.refused_flash(words)

    def test_missing_answers(self):
        for name in ("product", "unlocked", "version-bootloader", "current-slot", "partition-size:boot_b"):
            with self.subTest(name=name), mock.patch.dict(self.vars):
                del self.vars[name]
                self.refused_flash("the phone reports")

    def test_which_phone(self):
        for found in ([], ["OTHER1"], [SERIAL, "OTHER1"]):
            with self.subTest(found=found), mock.patch.dict(os.environ, {"FAKE_DEVICES": json.dumps(found)}):
                self.refused_flash("expected only")

    def test_slot_b_bootloader(self):
        self.refused_flash("--slot-b-bootloader", slot_b_bootloader=None)
        self.refused_flash("they must match", slot_b_bootloader="lynx-16.0-1")

    def test_owner_must_say_the_backup_is_current(self):
        self.refused_flash("--backup-is-current", backup_is_current=False)
        self.refused_flash("--backup-is-current", backup_is_current=False, keep_userdata=True)

    def test_reinstall_from_slot_b(self):
        self.vars["current-slot"] = "b"
        quiet(self.flash, write=True, reinstall=True, slot_b_bootloader=None)
        self.assertEqual(len(self.writes()), 7)

    def test_backup_is_required_and_must_be_this_phones(self):
        with open(self.backup / "persist.img", "ab") as file:
            file.write(b"x")
        self.refused_flash("damaged")
        shutil.rmtree(self.backup)
        self.refused_flash("cannot read")
        make_backup(self.backup, serial="OTHER1")
        self.refused_flash("the backup is of phone OTHER1")


class ImageSet(FlashCase):
    """What the set's own checker refuses, `flash` refuses; nix/tests/mobile-images.py breaks sets in many more ways."""

    def test_rollback_index_above_stock(self):
        higher = built_set(STOCK_INDEX + 1)
        for name in sorted(device.FOOTER_REQUIRED):
            with self.subTest(name=name):
                shutil.copy(higher / f"{name}.img", self.set)
                self.write_manifest(rollback_index=STOCK_INDEX + 1)
                self.refused_flash("above stock's")
                shutil.copy(built_set() / f"{name}.img", self.set)

    def test_footer(self):
        good = (self.set / "boot.img").read_bytes()
        broken = good.replace(b"AVB0", b"XXXX", 1)
        for data, words in ((good[:-64] + bytes(64), "no AVB footer"), (broken, "malformed AVB")):
            (self.set / "boot.img").write_bytes(data)
            self.write_manifest()
            self.refused_flash(words)

    def test_wrong_set(self):
        for changes, words in (({"slot": "a"}, "wrong slot"), ({"device": "cheetah"}, "cheetah"), ({"version": 2}, "version 1"),
                               ({"format": "rime-mobile-rescue"}, "is not rime-mobile-images"), ({"images": []}, "does not write"),
                               ({"rollback_index": 0}, "the images have")):
            with self.subTest(changes=changes):
                self.write_manifest(**changes)
                self.refused_flash(words)
        self.write_manifest()
        (self.set / "modem.img").write_bytes(b"x")
        self.refused_flash("not part of it")
        shutil.rmtree(self.set)
        self.refused_flash("not a directory")

    def lying_checker(self, manifest):
        """A checker that finds nothing wrong, to test what must hold without it."""
        return mock.patch.object(images.rime_mobile_images, "check_set", lambda *args, **kwargs: manifest)

    def test_allowlist_holds_without_the_checker(self):
        for name in FORBIDDEN:
            manifest = self.write_manifest()
            manifest["images"][0]["partition"] = name
            with self.subTest(partition=name), self.lying_checker(manifest):
                self.refused_flash("allowlist")
        for change in (lambda entries: entries.pop(), lambda entries: entries.append(entries[0])):
            manifest = self.write_manifest()
            change(manifest["images"])
            with self.lying_checker(manifest):
                self.refused_flash("exactly once")

    def test_rollback_comparison_holds_without_the_checker(self):
        for name, data in (("boot", (built_set(STOCK_INDEX + 1) / "boot.img").read_bytes()),
                           ("dtbo", footered(MAGIC["dtbo"], SIZES["dtbo"], 1))):
            old = (self.set / f"{name}.img").read_bytes()
            (self.set / f"{name}.img").write_bytes(data)
            with self.subTest(name=name), self.lying_checker(self.write_manifest()):
                self.refused_flash("refuse stock Android for good")
            (self.set / f"{name}.img").write_bytes(old)


class ShippedDescriptor(unittest.TestCase):
    """The other tests give the checker small partitions; these use the phone's own."""

    def test_agrees_with_this_package(self):
        self.assertEqual(set(images.DESCRIPTOR["writable"]), device.WRITABLE)
        self.assertEqual((images.DESCRIPTOR["codename"], images.DESCRIPTOR["compatible"], images.DESCRIPTOR["slot"]),
                         (device.CODENAME, device.COMPATIBLE, "b"))
        self.assertEqual(images.DESCRIPTOR["avb"]["partition_sizes"].keys(), device.FOOTER_REQUIRED)

    def test_full_size_set(self):
        stock = dict.fromkeys(device.FOOTER_REQUIRED, STOCK_INDEX)
        found = images.load_set(built_set(small=False), stock)
        self.assertEqual(found.keys(), device.WRITABLE)
        self.assertEqual(found["boot_b"].size, 64 * backup.MIB)
        with mock.patch.dict(os.environ, {"RIME_MOBILE_DEVICE": str(small_descriptor(STOCK_INDEX))}):
            with self.assertRaisesRegex(Refused, "not its partition's"):
                images.load_set(built_set(), stock)


class LocalPhone(rescue.Rescue):
    """The real probe and read scripts, run here against a file tree instead of over SSH."""

    def __init__(self, root):
        super().__init__("unused", root=str(root), kind="file")
        self.after = None
        self.shell = ["sh", "-c"]

    def command(self, script):
        return [*self.shell, script]

    def run(self, script, data=b""):
        result = super().run(script, data)
        return self.after(script, result) if self.after else result


class PhoneTree(Case):
    """A made-up /proc, /sys and /dev, and a phone that reads and writes them."""

    def setUp(self):
        super().setUp()
        self.root = self.tmp / "phone"
        for path in ("proc/device-tree", "proc/self", "dev", "sys/class/block"):
            (self.root / path).mkdir(parents=True)
        (self.root / "proc/device-tree/compatible").write_bytes(b"google,gs201-lynx\0google,gs201\0")
        (self.root / "proc/bootconfig").write_text(f'androidboot.serialno = "{SERIAL}"\nandroidboot.x = "y"\n')
        (self.root / "proc/self/mountinfo").write_text("20 1 8:99 / / rw - ext4 /dev/root rw\n")
        self.count = 0
        for name in sorted(device.BACKUP_REQUIRED | {"mfg_data", "boot_a", "misc"}):
            self.add(name, name.encode() * 64)
        self.add("persist_big", os.urandom(backup.MIB + 512))
        for name in ("userdata", "super", "boot_b"):
            self.add(name, b"rime" * 128, read_only=0, number="8:99")
        self.phone = LocalPhone(self.root)
        self.out = self.tmp / "out/backup"
        patch = mock.patch("time.sleep")
        patch.start()
        self.addCleanup(patch.stop)

    def add(self, name, data, read_only=1, number=None, node=None):
        self.count += 1
        node = node or f"sda{self.count}"
        data = data + bytes(-len(data) % 512)
        sys_dir = self.root / "sys/class/block" / node
        (sys_dir / "holders").mkdir(parents=True)
        (sys_dir / "uevent").write_text(f"DEVNAME={node}\nPARTNAME={name}\n")
        (sys_dir / "ro").write_text(f"{read_only}\n")
        (sys_dir / "size").write_text(f"{len(data) // 512}\n")
        (sys_dir / "dev").write_text(f"{number or f'8:{self.count}'}\n")
        (self.root / "dev" / node).write_bytes(data)
        return node

    def node(self, name):
        for uevent in self.root.glob("sys/class/block/*/uevent"):
            if f"PARTNAME={name}\n" in uevent.read_text():
                return uevent.parent
        raise KeyError(name)

    def content(self, name):
        return (self.root / "dev" / self.node(name).name).read_bytes()


class Backup(PhoneTree):
    def take(self, **options):
        return quiet(backup.take, self.phone, self.out, **options)

    def refused_take(self, words, **options):
        self.refused(words, backup.take, self.phone, self.out, **options)
        self.assertFalse(self.out.exists())
        self.assertEqual(list(self.out.parent.iterdir()) if self.out.parent.exists() else [], [])

    def test_copies_everything_but_ours_and_super(self):
        before = {p: p.read_bytes() for p in (self.root / "dev").iterdir()}
        self.take()
        manifest = backup.verify(self.out)
        names = {e["partition"] for e in manifest["partitions"]}
        self.assertEqual(names, device.BACKUP_REQUIRED | {"mfg_data", "boot_a", "misc", "persist_big"})
        self.assertEqual(manifest["serial"], SERIAL)
        for name in names:
            self.assertEqual((self.out / f"{name}.img").read_bytes(), before[self.root / "dev" / self.node(name).name])
        self.assertEqual(before, {p: p.read_bytes() for p in (self.root / "dev").iterdir()})
        self.assertEqual({oct(p.stat().st_mode & 0o777) for p in self.out.iterdir()}, {"0o600"})
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o700)
        subprocess.run(["sha256sum", "-c", "--quiet", "--strict", "SHA256SUMS"], cwd=self.out, check=True)

    def test_chunks(self):
        with mock.patch.object(backup, "CHUNK_MIB", 1):
            self.take()
        self.assertEqual((self.out / "persist_big.img").stat().st_size, backup.MIB + 512)

    def test_unsafe_partition(self):
        for file, value, words in (("ro", "0\n", "writable"), ("size", "0\n", "no size"), ("dev", "8:99\n", "in use")):
            with self.subTest(file=file):
                path = self.node("efs") / file
                old = path.read_text()
                path.write_text(value)
                self.refused_take(words)
                path.write_text(old)
        (self.node("efs") / "holders/dm-0").mkdir()
        self.refused_take("in use")

    def test_missing_or_doubled_partition(self):
        self.add("efs", b"second", node="sdb1")
        self.refused_take("efs: found 2 times")
        shutil.rmtree(self.root / "sys/class/block/sdb1")
        shutil.rmtree(self.node("persist"))
        self.refused_take("persist: found 0 times")

    def test_doubled_optional_partition_keeps_both(self):
        self.add("spare", b"one", node="sdb1")
        self.add("spare", b"two", node="sdc1")
        self.take()
        self.assertTrue((self.out / "spare.sdb1.img").exists() and (self.out / "spare.sdc1.img").exists())

    def test_wrong_phone_or_serial(self):
        self.refused_take("not OTHER1", serial="OTHER1")
        (self.root / "proc/bootconfig").write_text("")
        self.refused_take("--serial")
        self.take(serial=SERIAL)
        self.assertEqual(backup.verify(self.out)["serial"], SERIAL)
        (self.root / "proc/device-tree/compatible").write_bytes(b"google,gs201-cheetah\0")
        self.refused("not google,gs201-lynx", backup.take, self.phone, self.tmp / "second")

    def test_short_reads_are_retried_then_refused(self):
        failures = [2]

        def flaky(script, data):
            if script.startswith("dd") and failures[0]:
                failures[0] -= 1
                return data[:-1]
            return data
        self.phone.after = flaky
        self.take()
        shutil.rmtree(self.out)
        failures[0] = -1
        self.refused_take("failed 5 times")

    def test_corrupted_transfer(self):
        self.phone.after = lambda script, data: b"\xff" + data[1:] if script.startswith("dd") else data
        self.refused_take("read back differently")

    def test_change_during_the_copy(self):
        def remount(script, data):
            if script.startswith("sha256sum"):
                (self.node("efs") / "ro").write_text("0\n")
            return data
        self.phone.after = remount
        self.refused_take("writable")

    def test_probe_cut_short(self):
        self.phone.after = lambda script, data: data.removesuffix(b"end\n")
        self.refused_take("cut short")

    def test_output_directory(self):
        self.out.mkdir(parents=True)
        self.refused("already exists", backup.take, self.phone, self.out)
        (self.tmp / "repo/.git").mkdir(parents=True)
        self.refused("git work tree", backup.take, self.phone, self.tmp / "repo/a/b")

    def test_compare(self):
        self.take()
        self.assertTrue(quiet(backup.compare, self.phone, self.out)[0])
        (self.root / "dev" / self.node("devinfo").name).write_bytes(b"flags".ljust(512, b"\0"))
        self.assertTrue(quiet(backup.compare, self.phone, self.out)[0])
        (self.root / "dev" / self.node("mfg_data").name).write_bytes(b"changed".ljust(512, b"\0"))
        same, out = quiet(backup.compare, self.phone, self.out)
        self.assertFalse(same)
        self.assertIn("mfg_data.img: DIFFERENT", out)

    def test_real_command_is_ssh_with_the_host_as_an_argument(self):
        phone = backup.Phone("-oProxyCommand=x")
        command = phone.command("true")
        phone._control.cleanup()
        self.assertEqual((command[0], command[-3:]), ("ssh", ["--", "-oProxyCommand=x", "true"]))

    def test_ssh_reads_the_key_and_known_hosts_options_as_meant(self):
        """Asks the real ssh what it made of them, with a path that has a space and a % in it."""
        folder = self.tmp / "keys 100%h"
        folder.mkdir()
        (folder / "id").write_text("key")
        phone = backup.Phone("root@192.0.2.1", str(folder / "id"), str(folder / "hosts"))
        command = phone.command("true")
        phone._control.cleanup()
        self.assertEqual(command[-3:], ["--", "root@192.0.2.1", "true"])
        shown = subprocess.run([command[0], "-F", "none", "-G", *command[1:-1]], check=True, capture_output=True, text=True)
        settings = shown.stdout.splitlines()
        self.assertEqual([s for s in settings if s.startswith("identityfile")],
                         [f"identityfile {str(folder).replace('%', '%%')}/id"])
        for line in ("identitiesonly yes", "stricthostkeychecking accept-new", "globalknownhostsfile /dev/null"):
            self.assertIn(line, settings)
        self.assertEqual([s for s in settings if s.startswith("userknownhostsfile") and "keys 100" in s and "/hosts" in s],
                         [s for s in settings if s.startswith("userknownhostsfile")])

    def test_ssh_options_that_cannot_work(self):
        self.refused("no SSH key", backup.Phone, "root@192.0.2.1", str(self.tmp / "missing"))
        self.refused("not a directory", backup.Phone, "root@192.0.2.1", None, str(self.tmp / "missing/hosts"))


class RescueWrites(PhoneTree, FlashCase):
    """`flash --rescue`: the real probe, write and read-back scripts on the made-up phone."""

    order = ["userdata", *device.BOOT_PARTITIONS]

    def setUp(self):
        super().setUp()
        for uevent in list(self.root.glob("sys/class/block/*/uevent")):
            if any(f"PARTNAME={n}\n" in uevent.read_text() for n in ("userdata", "boot_b", "boot_a")):
                (self.root / "dev" / uevent.parent.name).unlink()
                shutil.rmtree(uevent.parent)
        self.rootfs = (self.set / "rootfs.img").read_bytes()
        self.add("userdata", b"\xee" * (4 * backup.MIB), read_only=0)
        for name, size in SIZES.items():
            self.add(f"{name}_b", b"\xee" * size, read_only=0)
            self.add(f"{name}_a", boot_image(name))
        (self.root / "proc/sys/vm").mkdir(parents=True)
        self.boot = {"serialno": SERIAL, "bootloader": BOOTLOADER, "bootloader.el3": "other", "slot_suffix": "_b",
                     "vbmeta.device_state": "unlocked", "verifiedbootstate": "orange"}
        self.write_boot()
        chunk = mock.patch.object(backup, "CHUNK_MIB", 1)
        chunk.start()
        self.addCleanup(chunk.stop)
        shutil.rmtree(self.backup)
        quiet(backup.take, self.phone, self.backup)
        self.before = self.devices()

    def write_boot(self, **changes):
        self.boot.update({key.replace("__", "."): value for key, value in changes.items()})
        (self.root / "proc/bootconfig").write_text(
            "".join(f'androidboot.{k} = "{v}"\n' for k, v in self.boot.items() if v is not None))

    def devices(self):
        return {p.name: p.read_bytes() for p in (self.root / "dev").iterdir()}

    def install(self, **options):
        options = {"ask": lambda _prompt: SERIAL, **options}
        return rescue.install(self.phone, self.set, self.stock, self.backup, SERIAL, **options)

    def refused_install(self, words, **options):
        """Refused in a dry run and in a real one, and nothing on the phone changed."""
        before = self.devices()
        self.refused(words, self.install, **options)
        self.refused(words, self.install, write=True, **options)
        self.assertEqual(self.devices(), before)

    def test_default_is_a_dry_run(self):
        _, out = quiet(self.install, ask=lambda _p: self.fail("a dry run must not ask"))
        self.assertIn("Dry run: nothing was written", out)
        self.assertEqual(self.devices(), self.before)

    def test_writes_the_six_images_and_nothing_else(self):
        _, out = quiet(self.install, write=True)
        ours = {self.node(name).name for name in device.WRITABLE}
        for name in self.order:
            image = (self.set / images.FILES[name]).read_bytes()
            old = self.before[self.node(name).name]
            self.assertEqual(self.content(name), image + old[len(image):], name)
        after = self.devices()
        self.assertEqual({n: d for n, d in after.items() if n not in ours},
                         {n: d for n, d in self.before.items() if n not in ours})
        self.assertEqual(out.count("read back, matches"), 6)
        self.assertIn(f"fastboot -s {SERIAL} --set-active=b", out)
        self.assertNotIn("reboot bootloader", out)
        self.assertEqual((self.root / "proc/sys/vm/drop_caches").read_text(), "3\n")
        self.assertEqual([line.split(":")[0].strip() for line in out.splitlines() if "writing" in line], self.order)

    def test_keep_userdata(self):
        quiet(self.install, write=True, keep_userdata=True)
        self.assertEqual(self.content("userdata"), b"\xee" * (4 * backup.MIB))
        self.assertTrue(self.content("dtbo_b").startswith(MAGIC["dtbo"]))

    def test_wrong_confirmation(self):
        self.refused("not confirmed", self.install, write=True, ask=lambda _p: "yes")
        self.assertEqual(self.devices(), self.before)

    def test_every_other_partition_is_refused_at_the_gate(self):
        for name in FORBIDDEN:
            self.refused("not on the allowlist", self.phone.write_chunk, backup.Partition(name, "sda1", 1 << 30), 0, b"x")
        self.refused("refusing to write", self.phone.write_chunk, backup.Partition("dtbo_b", "sda1", 512), 0, bytes(513))
        self.refused("refusing to write", self.phone.write_chunk, backup.Partition("dtbo_b", "sda1", 4096), 512, b"x")
        self.assertEqual(self.devices(), self.before)

    def test_node_that_became_another_partition(self):
        efs = backup.Partition("dtbo_b", self.node("efs").name, 1 << 20)
        self.refused("no longer a writable dtbo_b", self.phone.write_chunk, efs, 0, b"x")
        node = self.node("dtbo_b")
        (node / "ro").write_text("1\n")
        self.refused("no longer a writable", self.phone.write_chunk, backup.Partition("dtbo_b", node.name, 512), 0, b"x")
        self.assertEqual(self.devices(), self.before)

    def test_how_the_phone_started(self):
        for words, change in (("started from slot '_a'", {"slot_suffix": "_a"}), ("'locked'", {"vbmeta__device_state": "locked"}),
                              ("slot b has bootloader", {"bootloader": "lynx-16.4-1"}), ("0 times", {"bootloader": None}),
                              ("0 times", {"slot_suffix": None}), ("0 times", {"vbmeta__device_state": None}),
                              ("the backup is of phone", {"serialno": "OTHER1"})):
            with self.subTest(words=words, change=change):
                old = dict(self.boot)
                self.write_boot(**change)
                self.refused_install(words)
                self.boot = old
                self.write_boot()

    def test_target_partitions(self):
        for file, value, words in (("ro", "1", "userdata: /dev/"), ("dev", "8:99", "mounted or in use")):
            old = (self.node("userdata") / file).read_text()
            (self.node("userdata") / file).write_text(value + "\n")
            self.refused_install(words)
            (self.node("userdata") / file).write_text(old)
        self.add("dtbo_b", b"second", read_only=0)
        self.refused_install("dtbo_b: found 2 times")

    def test_protected_partition_left_writable(self):
        (self.node("efs") / "ro").write_text("0\n")
        self.refused_install("efs: /dev/")

    def test_stale_backup(self):
        (self.root / "dev" / self.node("efs").name).write_bytes(b"new".ljust(len(self.content("efs")), b"\0"))
        self.refused_install("differ from the backup")

    def test_rollback_index_of_the_stock_really_on_slot_a(self):
        (self.root / "dev" / self.node("boot_a").name).write_bytes(boot_image("boot", STOCK_INDEX - 1))
        shutil.rmtree(self.backup)
        quiet(backup.take, self.phone, self.backup)
        self.refused_install("rollback index")
        self.assertEqual(rescue.slot_a_rollback(self.backup)["boot"], STOCK_INDEX - 1)

    def test_image_larger_than_its_partition(self):
        (self.node("userdata") / "size").write_text("8\n")
        self.refused_install("userdata is only 4096")

    def test_dropped_connection_is_retried(self):
        failures = [OSError("gone")] * 3

        def drop(script, data):
            if "gzip -dc" in script and failures:
                raise failures.pop()
            return data
        self.phone.after = drop
        quiet(self.install, write=True)
        self.assertEqual(failures, [])
        self.assertTrue(self.content("userdata").startswith(self.rootfs))

    def test_dead_connection_stops_and_says_where(self):
        def dead(script, data):
            if "gzip -dc" in script and "init_boot_b" in script:
                raise OSError("gone")
            return data
        self.phone.after = dead
        self.refused("Stopped at init_boot_b; written before it: userdata, boot_b. Don't restart", self.install, write=True)
        self.assertEqual(self.content("vendor_boot_b"), b"\xee" * SIZES["vendor_boot"])

    def test_bad_storage_is_caught_by_the_read_back(self):
        def corrupt(script, data):
            if "gzip -dc" in script and "userdata" in script:
                with open(self.root / "dev" / self.node("userdata").name, "r+b") as file:
                    file.seek(5000)
                    file.write(b"bad")
            return data
        self.phone.after = corrupt
        self.refused("userdata read back differently", self.install, write=True)
        self.assertEqual(self.content("boot_b"), b"\xee" * SIZES["boot"])

    def test_command_line(self):
        base = ["flash", str(self.set), "--stock", str(self.stock), "--backup", str(self.backup), "--serial", SERIAL]
        with mock.patch.object(rescue, "Rescue", lambda *args: self.phone):
            self.assertEqual(quiet(main, [*base, "--rescue", "root@192.0.2.1"])[0], 0)
            self.assertEqual(self.devices(), self.before)
            for extra in (["--reinstall"], ["--backup-is-current"], ["--slot-b-bootloader", BOOTLOADER]):
                self.assertEqual(quiet(main, [*base, "--rescue", "root@192.0.2.1", *extra])[0], 1)
        self.assertEqual(quiet(main, [*base, "--identity", "key"])[0], 1)
        self.assertEqual(self.writes(), [])


class Busybox:
    """The same suite with nothing but busybox on the phone's side, as in the RAM rescue the README describes."""

    def setUp(self):
        super().setUp()
        busybox = shutil.which("busybox")
        self.assertIsNotNone(busybox, "busybox is not on PATH")
        applets = self.tmp / "applets"
        applets.mkdir()
        subprocess.run([busybox, "--install", "-s", str(applets)], check=True)
        self.phone.shell = [shutil.which("env"), "-i", f"PATH={applets}", busybox, "sh", "-c"]


class BusyboxBackup(Busybox, Backup):
    pass


class BusyboxRescueWrites(Busybox, RescueWrites):
    pass


def elf(*libraries):
    """The least that is a library linked to these, with file offsets that differ from the addresses, as in real ones."""
    strings = b"\0" + b"".join(name.encode() + b"\0" for name in libraries)
    entries, at = [(5, 0x10000 + 64 + 2 * 56)], 1  # DT_STRTAB
    for name in libraries:
        entries.append((1, at))  # DT_NEEDED
        at += len(name) + 1
    dynamic = b"".join(struct.pack("<QQ", *e) for e in (*entries, (0, 0)))
    start = 64 + 2 * 56
    header = b"\x7fELF\x02\x01".ljust(32, b"\0") + struct.pack("<QQIHHHHHH", 64, 0, 0, 64, 56, 2, 0, 0, 0)
    size = start + len(strings) + len(dynamic)
    load = struct.pack("<IIQQQQQQ", 1, 5, 0, 0x10000, 0, size, size, 0x4000)
    table = struct.pack("<IIQQQQQQ", 2, 6, start + len(strings), 0, 0, len(dynamic), len(dynamic), 8)
    return header + load + table + strings + dynamic


class Firmware(Case):
    def setUp(self):
        super().setUp()
        self.vendor = self.tmp / "vendor"
        self.system = self.tmp / "system"
        self.runtime = self.tmp / "runtime"
        self.camera = self.tmp / "camera-hal"
        for source in firmware.FIRMWARE:
            name = source.rsplit("/", 1)[-1]
            data = b"plain"
            if name.startswith("cs35l41"):
                data = b"WMFW" + bytes(6) + b"\x04" + b"FIRMWARE_HALO_CSPL CAL_CHECKSUM"
            elif name.endswith(".wmfw"):
                data = b"WMFW" + bytes(6) + b"\x04" + b"FIRMWARE_CS40L26"
            elif name.startswith("cs40l26"):
                data = b"WMDR data"
            if name.endswith("spk-prot.bin"):
                data = b"WMDR " + name.encode()
            elif name in ("amss20.bin", "m3.bin", "bdwlan.elf"):
                data = b"\x7fELF QC_IMAGE_VERSION_STRING=WLAN.HSP.1.1" + bytes(9000)
            self.put(source, data)
        self.put("build.prop", b"ro.product.vendor.device=lynx\nro.vendor.build.fingerprint=google/lynx/lynx:17/TEST\n")
        self.put("etc/sensors/registry/lynx_a.reg", b"a")
        self.put("etc/sensors/registry/sub/b.reg", b"b")
        self.info = f"require board=lynx\nrequire version-bootloader={BOOTLOADER}\nrequire version-baseband=g5300q-1\n"
        self.indexes = {"boot": STOCK_INDEX, "init_boot": STOCK_INDEX - 1}

        for path in tpu.VENDOR:
            self.put(path, elf("libc.so"))
        self.put(tpu.KERNEL_FIRMWARE, b"tpu firmware")
        self.put(tpu.UTIL, elf("libboth.so", "libc.so"))
        self.put(tpu.COMPILER, elf("libdeep.so"))
        self.put("lib64/libboth.so", elf("libm.so"))
        self.put("lib64/unused.so", elf())
        self.put("etc/vintf/manifest/a.xml", b"vendor manifest")
        for path in tpu.SYSTEM:
            self.put(path, elf("libboth.so"), self.system)
        self.put("system/lib64/libboth.so", elf("libboth.so"), self.system)
        self.put("system/lib64/libdeep.so", elf("libdl.so"), self.system)
        self.put("system/etc/vintf/b.xml", b"system manifest", self.system)
        for path in (tpu.LINKER, *(f"lib64/bionic/{name}" for name in tpu.BIONIC)):
            self.put(path, path.encode(), self.runtime)

        self.put(modem.BOOT, elf("libmodem.so", "libc.so"))
        self.put(modem.FILES, elf("libboth.so"))
        self.put("lib64/libmodem.so", elf("libdeep.so"))
        self.put("firmware/carrierconfig/cfg.db", b"networks")
        self.put("firmware/carrierconfig/one/a.bin", b"a network")
        for path in modem.PROGRAMS:
            self.put(path, elf("libdeep.so"), self.system)
        self.put("system/build.prop", b"ro.build=system\n", self.system)
        self.accept()
        self.put(camera.SOFTWARE, b"camera software", self.camera)
        self.extractor("")

    def extractor(self, instead):
        """A stand-in for the camera extractor. `instead` runs before it writes anything."""
        script = self.tmp / "extractor"
        script.write_text(
            "import sys\nfrom pathlib import Path\n"
            "a = sys.argv[1:]\nvalue = lambda name: a[a.index(name) + 1]\n"
            "out, sensor = Path(value('-d')), value('--sensor')\n"
            f"{instead}\n"
            "data = Path(value('--hal')).read_bytes()\n"
            "(out / f'{sensor}.bin').write_bytes(b'OSCS' + sensor.encode() + data)\n"
            "'--no-phy' in a or Path(value('--phy-output')).write_bytes(b'ODPH' + data)\n"
        )
        patcher = mock.patch.dict(os.environ, {camera.EXTRACTOR: str(script)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def accept(self):
        """Makes the vendor image's own files the accepted ones."""
        for part, files in ((tpu, (tpu.KERNEL_FIRMWARE, tpu.UTIL, tpu.COMPILER)), (modem, (modem.BOOT, modem.FILES))):
            hashes = tuple(hashlib.sha256((self.vendor / f).read_bytes()).hexdigest() for f in files)
            patcher = mock.patch.object(part, "ACCEPTED", {hashes})
            patcher.start()
            self.addCleanup(patcher.stop)

    def put(self, path, data, root=None):
        file = (root or self.vendor) / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)

    def factory(self, kind="ext4", sparse=False, name=None, extra=()):
        def build(tree, sparse=False):
            image = self.tmp / f"{tree.name}.img"
            image.unlink(missing_ok=True)
            if kind == "ext4":
                command = ["mke2fs", "-q", "-t", "ext4", "-d", str(tree), str(image), "4M"]
            else:
                command = ["mkfs.erofs", "--quiet", str(image), str(tree)]
            subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
            if sparse:
                subprocess.run(["img2simg", image, self.tmp / "sparse"], check=True)
                (self.tmp / "sparse").rename(image)
            return image

        for apex, tree in ((self.system / tpu.RUNTIME_APEX, self.runtime), (self.vendor / camera.PACKAGE, self.camera)):
            if tree.exists():
                apex.parent.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(apex, "w") as archive:
                    archive.write(build(tree), "apex_payload.img")
        inner = io.BytesIO()
        with zipfile.ZipFile(inner, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("android-info.txt", self.info)
            for tree in (self.vendor, self.system):
                archive.write(build(tree, sparse), f"{tree.name}.img")
            for boot in device.BOOT_IMAGES:
                archive.writestr(f"{boot}.img", boot_image(boot, self.indexes.get(boot, 0)))
            for member, data in extra:
                archive.writestr(member, data)
        path = self.tmp / "unnamed.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("lynx-test/image-lynx-test.zip", inner.getvalue())
            archive.writestr("lynx-test/radio-lynx.img", b"radio")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return path.rename(self.tmp / (name or f"lynx-test-factory-{digest[:8]}.zip"))

    def extract(self, factory, **options):
        out = self.tmp / "out"
        shutil.rmtree(out, ignore_errors=True)
        quiet(firmware.extract, factory, out, **options)
        return out

    def refused_extract(self, words, factory, **options):
        self.refused(words, self.extract, factory, **options)
        self.assertFalse((self.tmp / "out").exists())
        self.assertEqual([p.name for p in self.tmp.iterdir() if p.name.startswith(".")], [])

    def test_every_image_type_gives_the_same_files(self):
        results = []
        for kind, sparse in (("ext4", False), ("ext4", True), ("erofs", False), ("erofs", True)):
            with self.subTest(kind=kind, sparse=sparse):
                out = self.extract(self.factory(kind, sparse))
                files = {str(p.relative_to(out)): p.read_bytes() for p in out.rglob("*") if p.is_file()}
                self.assertEqual(files["kernel/aoc.bin"], b"plain")
                self.assertEqual(files["sensors/registry/sub/b.reg"], b"b")
                self.assertEqual({f for f in files if "tpu" in f}, self.tpu_files())
                self.assertEqual(len(files), len(firmware.FIRMWARE) + 2 + 2 + len(self.tpu_files()) + len(camera.FILES))
                self.assertEqual({f for f in files if f.startswith("modem/")}, self.modem_files())
                self.assertEqual(len(files), len(firmware.FIRMWARE) + 2 + 2 + len(self.tpu_files()) + len(self.modem_files()))
                subprocess.run(["sha256sum", "-c", "--quiet", "--strict", "SHA256SUMS"], cwd=out, check=True)
                files.pop("stock.json")
                files.pop("SHA256SUMS")
                results.append(files)
        self.assertTrue(all(r == results[0] for r in results))

    def tpu_files(self):
        vendor = (*tpu.VENDOR, tpu.KERNEL_FIRMWARE, "lib64/libboth.so", "etc/vintf/manifest/a.xml")
        system = (*tpu.SYSTEM, "system/lib64/libboth.so", "system/lib64/libdeep.so", "system/etc/vintf/b.xml")
        runtime = (tpu.LINKER, *(f"lib64/bionic/{name}" for name in tpu.BIONIC))
        return {
            "kernel/google/edgetpu-janeiro.fw", *(f"tpu/vendor/{f}" for f in vendor), *(f"tpu/{f}" for f in system),
            *(f"tpu/apex/com.android.runtime/{f}" for f in runtime),
        }

    def modem_files(self):
        vendor = (modem.BOOT, modem.FILES, "build.prop", "lib64/libmodem.so", "lib64/libboth.so",
                  "firmware/carrierconfig/cfg.db", "firmware/carrierconfig/one/a.bin")
        system = (*modem.PROGRAMS, "system/build.prop", "system/lib64/libdeep.so")
        runtime = (tpu.LINKER, *(f"lib64/bionic/{name}" for name in tpu.BIONIC))
        return {
            *(f"modem/vendor/{f}" for f in vendor), *(f"modem/{f}" for f in system),
            *(f"modem/apex/com.android.runtime/{f}" for f in runtime),
        }

    def test_modem_programs_can_run(self):
        out = self.extract(self.factory()) / "modem"
        for path in ("vendor/bin/cbd", "vendor/bin/rfsd", *modem.PROGRAMS, "apex/com.android.runtime/bin/linker64"):
            self.assertTrue(os.access(out / path, os.X_OK), path)

    def test_modem_files_rime_has_not_checked(self):
        for path in (modem.BOOT, modem.FILES):
            with self.subTest(path=path):
                old = (self.vendor / path).read_bytes()
                for change in (lambda: self.put(path, old + b"x"), (self.vendor / path).unlink):
                    change()
                    out = self.extract(self.factory())
                    self.assertFalse((out / "modem").exists())
                    self.assertTrue((out / "tpu").exists())
                self.put(path, old)

    def test_tpu_tree(self):
        out = self.extract(self.factory())
        self.assertEqual((out / "kernel/google/edgetpu-janeiro.fw").read_bytes(), b"tpu firmware")
        # Each side finds its own copy of a library that both have.
        for path, root in (("tpu/vendor/lib64/libboth.so", self.vendor / "lib64"),
                           ("tpu/system/lib64/libboth.so", self.system / "system/lib64")):
            self.assertEqual((out / path).read_bytes(), (root / "libboth.so").read_bytes())
        for path in ("system/bin/servicemanager", "apex/com.android.runtime/bin/linker64"):
            self.assertTrue(os.access(out / "tpu" / path, os.X_OK))

    def test_tpu_files_rime_has_not_checked(self):
        for path in (tpu.KERNEL_FIRMWARE, tpu.UTIL, tpu.COMPILER):
            with self.subTest(path=path):
                old = (self.vendor / path).read_bytes()
                for change in (lambda: self.put(path, old + b"x"), (self.vendor / path).unlink):
                    change()
                    out = self.extract(self.factory())
                    self.assertFalse((out / "tpu").exists())
                    self.assertFalse((out / "kernel/google").exists())
                    self.assertTrue((out / "kernel/aoc.bin").exists())
                self.put(path, old)

    def test_tpu_library_missing(self):
        for kind in ("ext4", "erofs"):
            with self.subTest(kind=kind):
                (self.system / "system/lib64/libdeep.so").unlink()
                self.refused_extract("needs libdeep.so, which is not in", self.factory(kind))
                self.put("system/lib64/libdeep.so", b"\x7fELF", self.system)
                self.refused_extract("not a sound 64-bit", self.factory(kind))
                self.put("system/lib64/libdeep.so", elf("../../etc/passwd"), self.system)
                self.refused_extract("unexpected name", self.factory(kind))
                self.put("system/lib64/libdeep.so", elf(), self.system)

    def test_tpu_runtime_package(self):
        (self.runtime / "lib64/bionic/libc.so").unlink()
        self.refused_extract("/apex/com.android.runtime/lib64/bionic/libc.so is not in", self.factory())

    def test_camera_settings(self):
        out = self.extract(self.factory()) / camera.DIRECTORY
        self.assertEqual({p.name: p.read_bytes() for p in out.iterdir()}, {
            "lynx-imx712.bin": b"OSCSlynx-imx712camera software", "lynx-imx787.bin": b"OSCSlynx-imx787camera software",
            "lynx-dcphy.bin": b"ODPHcamera software",
        })

    def test_camera_software_that_cannot_be_read(self):
        def left_out(why):
            out = self.tmp / "out"
            shutil.rmtree(out, ignore_errors=True)
            _, said = quiet(firmware.extract, self.factory(), out)
            self.assertIn(f"The cameras' settings are left out: {why}", said)
            self.assertFalse((out / "kernel/rime").exists())
            self.assertTrue((out / "kernel/aoc.bin").exists())

        for instead, why in (
            ("print('a line', file=sys.stderr)\nsys.exit('error: unknown timing')", "error: unknown timing."),
            ("sys.exit(1)", "the extractor failed"),
            ("(out / f'{sensor}.bin').write_bytes(b'')\nsys.exit()", "the extractor did not write a sound"),
            ("if sensor == 'lynx-imx787':\n    sys.exit('second')", "second."),
        ):
            with self.subTest(why=why):
                self.extractor(instead)
                left_out(why)
        with mock.patch.object(camera, "TIMEOUT", 0.2):
            self.extractor("import time\ntime.sleep(5)")
            left_out("the extractor did not finish")
        self.extractor("")
        (self.camera / camera.SOFTWARE).unlink()
        left_out("/apex/com.google.pixel.camera.hal/lib64/liblyric_hwl.so is not in")
        shutil.rmtree(self.camera)
        (self.vendor / camera.PACKAGE).unlink()
        left_out("/vendor/apex/com.google.pixel.camera.hal.apex is not in")

    def test_stock_record_feeds_the_flasher(self):
        out = self.extract(self.factory())
        stock = firmware.load_stock(out / "stock.json")
        self.assertEqual(stock["bootloader"], BOOTLOADER)
        self.assertEqual(stock["rollback_index"], {"boot": STOCK_INDEX, "init_boot": STOCK_INDEX - 1, "vendor_boot": 0,
                                                   "vendor_kernel_boot": 0, "dtbo": 0})

    def test_board_file_layout(self):
        data = (self.extract(self.factory()) / f"kernel/{firmware.ATH11K}/board-2.bin").read_bytes()
        self.assertEqual(data[:20], b"QCA-ATH11K-BOARD\0\0\0\0")
        kind, length = struct.unpack_from("<II", data, 20)
        self.assertEqual((kind, length), (0, len(data) - 28))
        kind, length = struct.unpack_from("<II", data, 28)
        name = data[36 : 36 + length]
        self.assertEqual(kind, 0)
        self.assertTrue(name.endswith(b"variant=google,gs201-lynx"))
        at = 36 + length + (-length % 4)
        kind, length = struct.unpack_from("<II", data, at)
        self.assertEqual(kind, 1)
        self.assertEqual(data[at + 8 : at + 8 + length], (self.vendor / "firmware/bdwlan.elf").read_bytes())

    def test_checksum(self):
        good = self.factory()
        digest = hashlib.sha256(good.read_bytes()).hexdigest()
        renamed = shutil.copy(good, self.tmp / "image.zip")
        self.refused_extract("--sha256", renamed)
        self.refused_extract("not " + "0" * 64, renamed, sha256="0" * 64)
        self.extract(renamed, sha256=digest.upper())
        shutil.rmtree(self.tmp / "out")
        with open(good, "ab") as file:
            file.write(b"x")
        self.refused_extract("damaged", good)

    def test_another_phones_image(self):
        self.info = self.info.replace("board=lynx", "board=cheetah")
        self.refused_extract("not for the Pixel 7a", self.factory())
        self.info = self.info.replace("board=cheetah", "board=lynx")
        self.put("build.prop", b"ro.product.vendor.device=cheetah\nro.vendor.build.fingerprint=x\n")
        self.refused_extract("the vendor image is for 'cheetah'", self.factory())

    def test_missing_or_wrong_firmware(self):
        for kind in ("ext4", "erofs"):
            with self.subTest(kind=kind):
                self.put("firmware/aoc.bin", b"")
                self.refused_extract("aoc.bin", self.factory(kind))
                (self.vendor / "firmware/aoc.bin").unlink()
                self.refused_extract("aoc.bin is not in", self.factory(kind))
                self.put("firmware/aoc.bin", b"plain")
                self.put("firmware/m3.bin", b"not elf")
                self.refused_extract("m3.bin is not the kind", self.factory(kind))
                self.put("firmware/m3.bin", b"\x7fELF")

    def test_speaker_tunings(self):
        # Each speaker is held to its own limits, so the files must not trade places or be the same one twice.
        cirrus = self.extract(self.factory()) / "kernel/cirrus"
        for which, name in ("top", b"cs35l41"), ("bottom", b"R-cs35l41"):
            self.assertEqual((cirrus / f"cs35l41-dsp1-spk-prot-lynx-{which}.bin").read_bytes().split(b" ")[1],
                             name + b"-dsp1-spk-prot.bin")
        self.put("firmware/R-cs35l41-dsp1-spk-prot.bin", (self.vendor / "firmware/cs35l41-dsp1-spk-prot.bin").read_bytes())
        self.refused_extract("the same tuning", self.factory())

    def test_links_out_of_the_image(self):
        secret = self.tmp / "secret"
        secret.write_bytes(b"this computer's file")
        for kind in ("ext4", "erofs"):
            for path in ("firmware/aoc.bin", "etc/sensors/registry/lynx_a.reg"):
                with self.subTest(kind=kind, path=path):
                    old = (self.vendor / path).read_bytes()
                    (self.vendor / path).unlink()
                    (self.vendor / path).symlink_to(secret)
                    self.refused_extract("", self.factory(kind))
                    (self.vendor / path).unlink()
                    self.put(path, old)

    def test_duplicate_member(self):
        self.refused_extract("expected one", self.factory(extra=[("other/vendor.img", b"x")]))

    def test_damaged_footer_is_not_read_as_no_footer(self):
        image = self.tmp / "x.img"
        image.write_bytes(bytes(100))
        self.assertIsNone(avb.rollback_index(image))
        image.write_bytes(bytes(100) + struct.pack(">4sIIQQQ28x", b"AVBf", 1, 0, 0, 4096, 256))
        self.refused("damaged AVB footer", avb.rollback_index, image)


if __name__ == "__main__":
    unittest.main()
