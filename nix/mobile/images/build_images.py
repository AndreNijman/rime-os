#!/usr/bin/env python3
"""Build a Rime Mobile image set (rime_mobile_images.py says what one is) from a kernel, a ramdisk and a root image.

The recipe is the one OmaMobile's released images use: with that project's inputs these commands give its signed
Pixel 7 Pro boot, init_boot, vendor_boot and vendor_kernel_boot images back byte for byte (docs/mobile/images.md).
The kernel, the device tree and the ramdisk go in uncompressed; lz4's legacy format is the one the bootloader reads.
The finished set is checked before it gets its name, so a set that exists is one that passed.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys

import rime_mobile_images as images


def run(*command, **kwargs):
    subprocess.run([str(part) for part in command], check=True, **kwargs)


def cpio(files):
    """A newc archive of {path: content}, with the directories it needs; the same bytes every time."""
    entries = {}
    for path, content in files.items():
        parts = path.split("/")
        for depth in range(1, len(parts)):
            entries["/".join(parts[:depth])] = (0o040755, b"")
        entries[path] = (0o100644, content)
    out = bytearray()

    def add(name, mode, content, inode):
        raw = name.encode() + b"\0"
        fields = (inode, mode, 0, 0, 1, 0, len(content), 0, 0, 0, 0, len(raw), 0)
        out.extend(b"070701" + b"".join(b"%08X" % field for field in fields) + raw)
        out.extend(b"\0" * (-len(out) % 4))
        out.extend(content)
        out.extend(b"\0" * (-len(out) % 4))

    for inode, name in enumerate(sorted(entries), 1):
        add(name, *entries[name], inode)
    add("TRAILER!!!", 0, b"", 0)
    out.extend(b"\0" * (-len(out) % 512))
    return bytes(out)


def compress(source, target):
    run("lz4", "-l", "-9", "-f", "-q", source, target)


def add_footer(path, name, dev, key):
    """Pad to the partition and add the AVB footer. The salt is the image's own hash, so the bytes are repeatable."""
    avb = dev["avb"]
    with open(path, "rb") as f:
        salt = hashlib.file_digest(f, "sha256").hexdigest()
    run("avbtool", "add_hash_footer", "--image", path, "--partition_name", name,
        "--partition_size", avb["partition_sizes"][name], "--algorithm", "SHA256_RSA4096", "--key", key,
        "--salt", salt, "--rollback_index", avb["rollback_index"],
        "--prop", f"com.android.build.{name}.os_version:{dev['os_version'].split('.')[0]}",
        "--prop", f"com.android.build.{name}.security_patch:{avb['security_patch']}")


def kind_of(args):
    return "images" if args.rootfs else "boot" if args.boot else "rescue"


def build(args, dev, work, out):
    def tmp(name):
        return os.path.join(work, name)

    def img(name):
        return os.path.join(out, f"{name}.img")

    here = args.sources
    compress(args.kernel, tmp("Image.lz4"))

    tree = args.dtb
    names = [*dev["overlays"], *args.overlay]
    if names:
        overlays = []
        for name in names:
            overlays.append(tmp(f"{name}.dtbo"))
            run("dtc", "-q", "-@", "-I", "dts", "-O", "dtb", "-o", overlays[-1], os.path.join(here, "overlays", f"{name}.dtso"))
        tree = tmp("board.dtb")
        run("fdtoverlay", "-i", args.dtb, "-o", tree, *overlays)

    run("dtc", "-q", "-@", "-I", "dts", "-O", "dtb", "-o", tmp("board.dtbo"), os.path.join(here, dev["dtbo"]["source"]))
    run("mkdtboimg", "create", img("dtbo"), f"--page_size={dev['dtbo']['page_size']}",
        f"--id={dev['dtbo']['id']:#x}", f"--rev={dev['dtbo']['rev']:#x}", tmp("board.dtbo"))

    # The kernel unpacks archives in order, a later file replacing an earlier one: the phone's identity comes last.
    kind = kind_of(args)
    identity = {f"{images.IDENTITY_DIR}/{name}": f"{value}\n".encode() for name, value in images.identity_files(dev, kind).items()}
    for path in args.rescue or ():
        with open(path, "rb") as f:
            identity[f"tools/{os.path.basename(path)}"] = f.read()
    with open(args.ramdisk, "rb") as source, open(tmp("ramdisk.cpio"), "wb") as target:
        shutil.copyfileobj(source, target)
        target.write(b"\0" * (-target.tell() % 512))
        target.write(cpio(identity))
    compress(tmp("ramdisk.cpio"), tmp("ramdisk.lz4"))
    with open(tmp("empty.cpio"), "wb") as f:
        f.write(cpio({}))

    run("mkbootimg", "--header_version", 4, "--kernel", tmp("Image.lz4"), "--cmdline", "", "--output", img("boot"))
    run("mkbootimg", "--header_version", 4, "--ramdisk", tmp("empty.cpio"), "--os_version", dev["os_version"],
        "--os_patch_level", dev["os_patch_level"], "--output", img("init_boot"))
    vendor = ("mkbootimg", "--header_version", 4, "--pagesize", dev["vendor_page_size"], "--ramdisk_type", 1, "--ramdisk_name", "")
    run(*vendor, "--vendor_cmdline", dev["cmdline"], "--vendor_ramdisk_fragment", tmp("empty.cpio"), "--vendor_boot", img("vendor_boot"))
    run(*vendor, "--vendor_cmdline", "", "--dtb", tree, "--vendor_ramdisk_fragment", tmp("ramdisk.lz4"),
        "--vendor_boot", img("vendor_kernel_boot"))
    for name in dev["avb"]["partition_sizes"]:
        add_footer(img(name), name, dev, args.avb_key)

    if kind == "images":
        root = os.path.join(out, images.ROOT_FILE)
        run("cp", "--reflink=auto", "--sparse=always", "--no-preserve=mode", args.rootfs, root)

    entries = []
    for name in (*images.BOOT_IMAGES, *((None,) if kind == "images" else ())):
        file = f"{name}.img" if name else images.ROOT_FILE
        with open(os.path.join(out, file), "rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
            size = os.fstat(f.fileno()).st_size
        entries.append({"partition": f"{name}_{dev['slot']}" if name else "userdata", "file": file, "size": size, "sha256": digest})
    manifest = {
        "format": f"rime-mobile-{kind}", "version": images.VERSION, "device": dev["codename"], "slot": dev["slot"],
        "rollback_index": dev["avb"]["rollback_index"], "source_revision": args.source_revision, "images": entries,
    }
    with open(os.path.join(out, images.MANIFEST), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
        f.write("\n")


def main():
    parser = argparse.ArgumentParser(prog="rime-mobile-image-build", description="Build a Rime Mobile image set.")
    parser.add_argument("--kernel", required=True, help="the uncompressed arm64 Image")
    parser.add_argument("--dtb", required=True, help="the board's device tree, as the kernel built it")
    parser.add_argument("--ramdisk", required=True, help="the early-boot ramdisk (nix/mobile/stage1), an uncompressed cpio")
    kind = parser.add_mutually_exclusive_group(required=True)
    kind.add_argument("--rootfs", help="the raw ext4 root image")
    kind.add_argument("--boot", action="store_true", help="build boot images only, for a phone that runs Rime already")
    kind.add_argument("--rescue", nargs="*", metavar="FILE",
                      help="build boot images that only ever open the rescue shell, with these files in /tools")
    parser.add_argument("--overlay", action="append", default=[], help="one more device tree overlay from overlays/")
    parser.add_argument("--avb-key", required=True, help="the RSA-4096 key for the AVB footers")
    parser.add_argument("--source-revision", required=True, help="the rime-os commit, 40 digits")
    parser.add_argument("--sources", default=os.path.dirname(os.path.abspath(__file__)), help="where the overlays are")
    parser.add_argument("--out", required=True, help="the directory to create")
    args = parser.parse_args()
    dev = images.load_device()
    if os.path.lexists(args.out):
        sys.exit(f"rime-mobile-image-build: {args.out} already exists")
    work, unchecked = f"{args.out}.work", f"{args.out}.unchecked"
    for path in (work, unchecked):
        os.mkdir(path)
    try:
        build(args, dev, work, unchecked)
        images.check_set(unchecked, device=dev, kind=kind_of(args))
        os.rename(unchecked, args.out)
    except images.ImageSetError as error:
        sys.exit(f"rime-mobile-image-build: the built set is not usable: {error}")
    except subprocess.CalledProcessError as error:
        sys.exit(f"rime-mobile-image-build: {error.cmd[0]} failed")
    finally:
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(unchecked, ignore_errors=True)


if __name__ == "__main__":
    main()
