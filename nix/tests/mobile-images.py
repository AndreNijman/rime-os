#!/usr/bin/env python3
"""The image checker against a good set, and against one broken in each way that matters.

usage: mobile-images.py SET CHECKER-DIR AVB-KEY OMAMOBILE-STRUCTURE

SET is a set the real builder made. Every case below breaks a copy and then makes the copy agree with itself again
(sizes, hashes, AVB footers re-signed), so what refuses it is the rule under test and not a stale checksum.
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

SET, MODULES, KEY, REFERENCE = sys.argv[1:5]
sys.path.insert(0, MODULES)
import build_images
import rime_mobile_images as images

DEV = images.load_device()
INDEX = DEV["avb"]["rollback_index"]
STOCK = {"boot": INDEX, "init_boot": INDEX}


class Checker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = os.path.join(self.tmp.name, "set")
        os.mkdir(self.dir)
        for name in os.listdir(SET):
            # The root image is large and only its own cases change it; those replace the link first.
            source, target = os.path.join(SET, name), os.path.join(self.dir, name)
            if name == images.ROOT_FILE:
                os.link(self.root_copy, target)
            else:
                shutil.copyfile(source, target)

    @classmethod
    def setUpClass(cls):
        cls.shared = tempfile.TemporaryDirectory()
        cls.root_copy = os.path.join(cls.shared.name, "root")
        shutil.copyfile(os.path.join(SET, images.ROOT_FILE), cls.root_copy)

    @classmethod
    def tearDownClass(cls):
        cls.shared.cleanup()

    # --- helpers
    def path(self, name):
        return os.path.join(self.dir, name)

    def read(self, name):
        with open(self.path(name), "rb") as f:
            return f.read()

    def write(self, name, data):
        if os.path.lexists(self.path(name)):
            os.unlink(self.path(name))
        with open(self.path(name), "wb") as f:
            f.write(data)

    def manifest(self, change=None, **values):
        manifest = json.loads(self.read("manifest.json"))
        manifest.update(values)
        if change:
            change(manifest)
        self.write("manifest.json", json.dumps(manifest).encode())

    def rehash(self):
        def change(manifest):
            for entry in manifest["images"]:
                data = self.read(entry["file"])
                entry["size"], entry["sha256"] = len(data), hashlib.sha256(data).hexdigest()
        self.manifest(change)

    def refooter(self, name, body=None, **avb):
        """Replace a footer image's content and sign it again, with any footer value changed."""
        if body is None:
            data = self.read(f"{name}.img")
            body = data[:images.avb_footer(data, name)["original_size"]]
        self.write(f"{name}.img", body)
        dev = {**DEV, "avb": {**DEV["avb"], **avb}}
        build_images.add_footer(self.path(f"{name}.img"), name, dev, KEY)
        self.rehash()

    def vendor_kernel_boot(self, dtb=None, identity=None):
        """Pack vendor_kernel_boot.img again with another device tree or other identity files."""
        image = images.parse_vendor(self.read("vendor_kernel_boot.img"), "vendor_kernel_boot")
        ramdisk = image["fragments"][0]["data"]
        work = tempfile.mkdtemp(dir=self.tmp.name)
        if identity:
            raw = os.path.join(work, "cpio")
            with open(raw, "wb") as f:
                f.write(images.lz4_legacy(ramdisk, "ramdisk"))
                f.write(build_images.cpio({f"{images.IDENTITY_DIR}/{k}": v.encode() for k, v in identity.items()}))
            build_images.compress(raw, os.path.join(work, "ramdisk"))
        else:
            with open(os.path.join(work, "ramdisk"), "wb") as f:
                f.write(ramdisk)
        with open(os.path.join(work, "dtb"), "wb") as f:
            f.write(dtb if dtb is not None else image["dtb"])
        os.unlink(self.path("vendor_kernel_boot.img"))
        subprocess.run(["mkbootimg", "--header_version", "4", "--pagesize", str(DEV["vendor_page_size"]), "--vendor_cmdline", "",
                        "--dtb", os.path.join(work, "dtb"), "--ramdisk_type", "1", "--ramdisk_name", "",
                        "--vendor_ramdisk_fragment", os.path.join(work, "ramdisk"),
                        "--vendor_boot", self.path("vendor_kernel_boot.img")], check=True)
        self.rehash()

    def dtb_with(self, old, new):
        """The set's device tree with one same-length byte string replaced."""
        dtb = images.parse_vendor(self.read("vendor_kernel_boot.img"), "vendor_kernel_boot")["dtb"]
        self.assertEqual(len(old), len(new))
        self.assertEqual(dtb.count(old), 1)
        return dtb.replace(old, new)

    def refuses(self, reason, stock=None):
        with self.assertRaises(images.ImageSetError) as caught:
            images.check_set(self.dir, stock)
        self.assertIn(reason, str(caught.exception))
        self.assertNotIn("\n", str(caught.exception))

    # --- the good set
    def test_accepts_the_built_set(self):
        manifest = images.check_set(self.dir, STOCK)
        self.assertEqual({e["partition"] for e in manifest["images"]}, set(DEV["writable"]))

    def test_repacked_set_is_still_good(self):
        # The helpers above must not be what the other cases trip over.
        self.refooter("boot")
        self.refooter("init_boot")
        self.vendor_kernel_boot(identity=images.identity_files(DEV))
        images.check_set(self.dir, STOCK)

    def test_structure_matches_omamobile(self):
        """The five images are put together as a signed OmaMobile release's are, but for what names the phone."""
        with open(REFERENCE, encoding="utf-8") as f:
            want = json.load(f)
        self.assertEqual(want["dtbo"]["boards"], ["0x30306 0x10000"])
        want["dtbo"]["boards"] = ["0x30506 0x10000"]
        # The Pixel 7 Pro's bootloader wants a tree per chip revision; the 7a's matches /soc_compatible in one tree.
        self.assertEqual(want["vendor_kernel_boot"]["device_trees"], 2)
        want["vendor_kernel_boot"]["device_trees"] = 1
        # Only ours names the GPU's highest clock.
        self.assertEqual(want["vendor_boot"]["cmdline"].count(" printk"), 1)
        want["vendor_boot"]["cmdline"] = want["vendor_boot"]["cmdline"].replace(
            " printk", " clk_acpm.gs201_gpu_max_khz=572000 printk")
        self.assertEqual(images.structure(self.dir), want)

    # --- wrong slot
    def test_wrong_slot_in_manifest(self):
        self.manifest(slot="a")
        self.refuses("wrong slot")

    def test_wrong_slot_partition(self):
        for target in ("boot_a", "boot"):
            with self.subTest(target):
                self.manifest(lambda m, target=target: m["images"][0].update(partition=target))
                self.refuses(f"{target!r}")

    def test_wrong_slot_in_ramdisk(self):
        self.vendor_kernel_boot(identity={"slot": "_a"})
        self.refuses("wrong slot: the ramdisk")

    def test_ramdisk_would_open_slot_a(self):
        self.vendor_kernel_boot(identity={"writable": " ".join(DEV["writable"]) + " boot_a"})
        self.refuses("wrong slot: the ramdisk leaves boot_a writable")

    def test_ramdisk_would_open_calibration(self):
        self.vendor_kernel_boot(identity={"writable": " ".join(DEV["writable"]) + " efs"})
        self.refuses("leaves efs writable")

    # --- wrong device
    def test_wrong_device_in_manifest(self):
        self.manifest(device="cheetah")
        self.refuses("wrong device")

    def test_wrong_device_tree(self):
        self.vendor_kernel_boot(dtb=self.dtb_with(b"google,gs201-lynx\0", b"google,gs201-lyra\0"))
        self.refuses("wrong device: the device tree")

    def test_wrong_chip_package(self):
        self.vendor_kernel_boot(dtb=self.dtb_with(struct.pack(">I", 0x9855), struct.pack(">I", 0x9845)))
        self.refuses("wrong device: /soc_compatible")

    def test_second_device_tree(self):
        dtb = images.parse_vendor(self.read("vendor_kernel_boot.img"), "vendor_kernel_boot")["dtb"]
        self.vendor_kernel_boot(dtb=dtb + dtb)
        self.refuses("2 device trees")

    def test_wrong_board_in_dtbo(self):
        data = bytearray(self.read("dtbo.img"))
        struct.pack_into(">I", data, 32 + 8, 0x30306)
        self.write("dtbo.img", bytes(data))
        self.rehash()
        self.refuses("wrong device: dtbo.img")

    def test_wrong_device_in_ramdisk(self):
        for key, value in (("device", "cheetah"), ("compatible", "google,gs201-cheetah")):
            with self.subTest(key):
                self.vendor_kernel_boot(identity={key: value})
                self.refuses("wrong device: the ramdisk")

    # --- rollback index
    def test_rollback_index_above_stock(self):
        for name in ("boot", "init_boot"):
            with self.subTest(name):
                self.refooter(name, rollback_index=INDEX + 1)
                self.manifest(rollback_index=INDEX + 1)
                self.refuses(f"rollback index too high: {name}.img", STOCK)
                self.refuses("rollback index too high")
                self.refooter(name)

    def test_rollback_index_above_an_older_stock(self):
        for name in STOCK:
            with self.subTest(name):
                self.refuses(f"rollback index too high: {name}.img", {**STOCK, name: INDEX - 1})

    def test_stock_index_missing_counts_as_zero(self):
        self.refuses("rollback index too high: init_boot.img", {"boot": INDEX})

    def test_rollback_index_hidden_from_manifest(self):
        self.refooter("boot", rollback_index=INDEX + 1)
        self.refuses("rollback index too high")

    def test_rollback_index_below_stock_is_fine(self):
        images.check_set(self.dir, {name: INDEX + 1 for name in STOCK})

    def test_manifest_rollback_index_disagrees(self):
        self.manifest(rollback_index=INDEX - 1)
        self.refuses("the images have")

    # --- AVB footers
    def test_missing_footer(self):
        data = self.read("init_boot.img")
        self.write("init_boot.img", data[:images.avb_footer(data, "init_boot")["original_size"]])
        self.rehash()
        self.refuses("no AVB footer")

    def test_footer_for_another_partition(self):
        data = self.read("init_boot.img")
        self.write("boot.img", data[:images.avb_footer(data, "init_boot")["original_size"]])
        dev = {**DEV, "avb": {**DEV["avb"], "partition_sizes": {"recovery": DEV["avb"]["partition_sizes"]["boot"]}}}
        build_images.add_footer(self.path("boot.img"), "recovery", dev, KEY)
        self.rehash()
        self.refuses("for partition 'recovery'")

    def test_edited_rollback_index(self):
        data = bytearray(self.read("boot.img"))
        struct.pack_into(">Q", data, images.avb_footer(bytes(data), "boot")["vbmeta_offset"] + 112, 0)
        self.write("boot.img", bytes(data))
        self.rehash()
        self.refuses("does not match its own hash")

    def test_edited_signature(self):
        data = bytearray(self.read("boot.img"))
        data[images.avb_footer(bytes(data), "boot")["vbmeta_offset"] + 256 + 32 + 100] ^= 1
        self.write("boot.img", bytes(data))
        self.rehash()
        self.refuses("signature is wrong")

    def test_edited_kernel(self):
        data = bytearray(self.read("boot.img"))
        data[100_000] ^= 1
        self.write("boot.img", bytes(data))
        self.rehash()
        self.refuses("does not match its AVB hash")

    def test_footer_where_none_belongs(self):
        self.write("dtbo.img", self.read("dtbo.img"))
        dev = {**DEV, "avb": {**DEV["avb"], "partition_sizes": {"dtbo": 16 << 20}}}
        build_images.add_footer(self.path("dtbo.img"), "dtbo", dev, KEY)
        self.rehash()
        self.refuses("dtbo.img has an AVB footer")

    # --- contents
    def test_images_swapped(self):
        vendor, kernel = self.read("vendor_boot.img"), self.read("vendor_kernel_boot.img")
        self.write("vendor_boot.img", kernel)
        self.write("vendor_kernel_boot.img", vendor)
        self.rehash()
        self.refuses("vendor_boot.img")

    def test_x86_kernel(self):
        work = os.path.join(self.tmp.name, "k")
        with open(work, "wb") as f:
            f.write(b"MZ" + b"\0" * 4096)
        build_images.compress(work, work + ".lz4")
        subprocess.run(["mkbootimg", "--header_version", "4", "--kernel", work + ".lz4", "--cmdline", "", "--output", work + ".img"], check=True)
        with open(work + ".img", "rb") as f:
            self.refooter("boot", body=f.read())
        self.refuses("not an arm64 Image")

    def test_changed_command_line(self):
        data = bytearray(self.read("vendor_boot.img"))
        at = data.index(b"bootconfig")
        data[at:at + 10] = b"init=/evil"
        self.write("vendor_boot.img", bytes(data))
        self.rehash()
        self.refuses("command line")

    def test_ramdisk_without_identity(self):
        self.vendor_kernel_boot(identity={"root-label": "omamobile-root"})
        self.refuses("root-label")

    def test_truncated_images(self):
        for name in ("vendor_boot.img", "vendor_kernel_boot.img", "dtbo.img"):
            with self.subTest(name):
                whole = self.read(name)
                self.write(name, whole[:len(whole) // 2] if name != "dtbo.img" else whole[:100])
                self.rehash()
                self.refuses(name.removesuffix(".img"))
                self.write(name, whole)

    # --- the root image
    def test_root_image(self):
        with open(self.root_copy, "rb") as f:
            root = f.read()
        label = root.index(DEV["root_label"].encode(), 1024)
        for reason, data in (
            ("labelled 'data-root'", root[:label] + b"data-root" + root[label + 9:]),
            ("different size", root + b"\0" * 4096),
            ("1024-byte blocks", root[:1024 + 0x18] + b"\0\0\0\0" + root[1024 + 0x1C:]),
            ("not an ext4", b"\x3a\xff\x26\xed" + b"\0" * 8192),
        ):
            with self.subTest(reason):
                self.write(images.ROOT_FILE, data)
                self.rehash()
                self.refuses(reason)

    # --- the directory and the manifest
    def test_corrupt_file(self):
        data = bytearray(self.read("dtbo.img"))
        data[200] ^= 1
        self.write("dtbo.img", bytes(data))
        self.refuses("does not match its sha256")

    def test_extra_missing_and_linked_files(self):
        self.write("vbmeta.img", b"x")
        self.refuses("vbmeta.img, which is not part of it")
        os.unlink(self.path("vbmeta.img"))
        os.rename(self.path("dtbo.img"), os.path.join(self.tmp.name, "dtbo.img"))
        self.refuses("dtbo.img is missing")
        os.symlink(os.path.join(self.tmp.name, "dtbo.img"), self.path("dtbo.img"))
        self.refuses("not a regular file")

    def test_protected_partition(self):
        for target in ("persist", "efs", "modem_b", "vbmeta_b", "bootloader_b", "../boot_b", ""):
            with self.subTest(target):
                self.manifest(lambda m, target=target: m["images"][0].update(partition=target))
                self.refuses("never writes")

    def test_malformed_manifest(self):
        good = json.loads(self.read("manifest.json"))
        first = good["images"][0]
        for reason, raw in (
            ("not valid JSON", b"{"),
            ("not valid JSON", b"\xff"),
            ("'slot' twice", json.dumps(good).replace('"slot"', '"slot": "b", "slot"', 1).encode()),
            ("unknown or missing keys: note", json.dumps({**good, "note": 1}).encode()),
            ("unknown or missing keys: slot", json.dumps({k: v for k, v in good.items() if k != "slot"}).encode()),
            ("version 1", json.dumps({**good, "version": True}).encode()),
            ("version 1", json.dumps({**good, "version": 2}).encode()),
            ("source_revision", json.dumps({**good, "source_revision": "main"}).encode()),
            ("rollback_index", json.dumps({**good, "rollback_index": "1"}).encode()),
            ("twice", json.dumps({**good, "images": good["images"] + [first]}).encode()),
            ("does not write boot_b", json.dumps({**good, "images": good["images"][1:]}).encode()),
            ("'dtbo.img' to boot_b", json.dumps({**good, "images": [{**first, "file": "dtbo.img"}] + good["images"][1:]}).encode()),
            ("not an object", b"[]"),
        ):
            with self.subTest(reason):
                self.write("manifest.json", raw)
                self.refuses(reason)


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1], verbosity=2)
