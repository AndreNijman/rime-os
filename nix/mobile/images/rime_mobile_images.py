#!/usr/bin/env python3
"""Check a Rime Mobile image set: the five slot B boot images and the root image of one phone.

An image set is a directory holding exactly manifest.json, boot.img, init_boot.img, vendor_boot.img,
vendor_kernel_boot.img, dtbo.img and rootfs.img. The flasher (nix/mobile/provision) writes it to a phone, so this
file is the one place that says what a good set is: the builder runs it on its own output and the flasher runs it
again before it talks to the phone.

  check_set(directory, stock_rollback)        the parsed manifest, or ImageSetError with a one-line reason
  structure(directory)                        what the five boot images are made of, for comparing two sets

Two other kinds have no rootfs.img, and a format name of their own so that nothing takes one for a whole system. A boot
set changes the kernel of a phone that runs Rime (nix/mobile/update). A rescue set's ramdisk only ever opens the rescue
shell. check_set(kind=…) and --kind accept the kind they are told and no other.

Nothing here trusts the manifest: slot, device and rollback index are read out of the images themselves. Python
standard library only, and nothing is executed or written.

usage: rime-mobile-image-check [--kind images|boot|rescue] DIR [--stock-rollback-index boot=N --stock-rollback-index init_boot=N]
       rime-mobile-image-check --structure DIR
"""
import argparse
import hashlib
import json
import os
import re
import stat
import struct
import sys

KINDS = ("images", "boot", "rescue")
VERSION = 1
BOOT_IMAGES = ("boot", "init_boot", "vendor_boot", "vendor_kernel_boot", "dtbo")
ROOT_FILE = "rootfs.img"
MANIFEST = "manifest.json"
IDENTITY_DIR = "etc/rime-mobile"

BOOT_PAGE = 4096
BOOT_HEADER_SIZE = 1584
VENDOR_HEADER_SIZE = 2128
RAMDISK_ENTRY_SIZE = 108
RAMDISK_TYPE_PLATFORM = 1
AVB_SHA256_RSA4096 = 2
AVB_TAGS = {0: "property", 1: "hashtree", 2: "hash", 3: "kernel_cmdline", 4: "chain_partition"}
LZ4_LEGACY_MAGIC = b"\x02\x21\x4c\x18"
LZ4_LEGACY_BLOCK = 8 << 20
MAX_RAMDISK = 256 << 20
# DigestInfo prefix for SHA-256 in a PKCS#1 v1.5 signature
SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


class ImageSetError(Exception):
    """The set must not be flashed; str() says why in one line."""


def fail(message):
    raise ImageSetError(message)


def load_device(path=None):
    """The device descriptor beside this file, with its numbers parsed."""
    path = path or os.environ.get("RIME_MOBILE_DEVICE") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "lynx.json")
    with open(path, encoding="utf-8") as f:
        dev = json.load(f)
    dev["soc_compatible"] = {
        name: {key: int(value, 0) for key, value in entry.items()} for name, entry in dev["soc_compatible"].items()
    }
    for key in ("id", "rev", "page_size"):
        dev["dtbo"][key] = int(dev["dtbo"][key], 0)
    dev["vendor_page_size"] = int(dev["vendor_page_size"], 0)
    avb = dev["avb"]
    avb["partition_sizes"] = {name: int(size, 0) for name, size in avb["partition_sizes"].items()}
    avb["rollback_index"] = int(avb["rollback_index"], 0)
    return dev


# --- Reading the formats ----------------------------------------------------------------------------------------

def padded(size, page):
    return (size + page - 1) // page * page


def take(data, offset, size, what):
    if offset < 0 or size < 0 or offset + size > len(data):
        fail(f"{what} runs past the end of the image")
    return data[offset:offset + size]


def text(raw, what):
    try:
        return raw.split(b"\0", 1)[0].decode("ascii")
    except UnicodeDecodeError:
        fail(f"{what} is not ASCII")


def os_version(packed):
    version, patch = packed >> 11, packed & 0x7FF
    return {
        "version": f"{version >> 14}.{version >> 7 & 0x7F}.{version & 0x7F}",
        "patch_level": f"{2000 + (patch >> 4)}-{patch & 0xF:02d}",
    } if packed else None


def parse_boot(data, name):
    """An Android boot image with a version 4 header (boot, init_boot)."""
    head = take(data, 0, BOOT_HEADER_SIZE, f"{name}.img's header")
    if head[:8] != b"ANDROID!":
        fail(f"{name}.img is not an Android boot image")
    kernel_size, ramdisk_size, version, header_size = struct.unpack_from("<4I", head, 8)
    header_version, = struct.unpack_from("<I", head, 40)
    if header_version != 4 or header_size != BOOT_HEADER_SIZE:
        fail(f"{name}.img has boot header version {header_version}, not 4")
    signature_size, = struct.unpack_from("<I", head, 44 + 1536)
    offset = BOOT_PAGE
    kernel = take(data, offset, kernel_size, f"{name}.img's kernel")
    offset += padded(kernel_size, BOOT_PAGE)
    ramdisk = take(data, offset, ramdisk_size, f"{name}.img's ramdisk")
    offset += padded(ramdisk_size, BOOT_PAGE) + padded(signature_size, BOOT_PAGE)
    return {
        "kernel": kernel, "ramdisk": ramdisk, "os": os_version(version), "signature_size": signature_size,
        "cmdline": text(head[44:44 + 1536], f"{name}.img's command line"), "end": offset,
    }


def parse_vendor(data, name):
    """An Android vendor boot image with a version 4 header (vendor_boot, vendor_kernel_boot)."""
    head = take(data, 0, VENDOR_HEADER_SIZE, f"{name}.img's header")
    if head[:8] != b"VNDRBOOT":
        fail(f"{name}.img is not a vendor boot image")
    header_version, page, _kernel_addr, _ramdisk_addr, ramdisk_size = struct.unpack_from("<5I", head, 8)
    header_size, dtb_size = struct.unpack_from("<2I", head, 28 + 2048 + 4 + 16)
    table_size, entries, entry_size, bootconfig_size = struct.unpack_from("<4I", head, 28 + 2048 + 4 + 16 + 16)
    if header_version != 4 or header_size != VENDOR_HEADER_SIZE:
        fail(f"{name}.img has vendor boot header version {header_version}, not 4")
    if page not in (2048, 4096, 8192, 16384):
        fail(f"{name}.img has page size {page}")
    if entry_size != RAMDISK_ENTRY_SIZE or table_size != entries * entry_size:
        fail(f"{name}.img has a malformed ramdisk table")
    offset = padded(VENDOR_HEADER_SIZE, page)
    ramdisk = take(data, offset, ramdisk_size, f"{name}.img's ramdisk")
    offset += padded(ramdisk_size, page)
    dtb = take(data, offset, dtb_size, f"{name}.img's device tree")
    offset += padded(dtb_size, page)
    table = take(data, offset, table_size, f"{name}.img's ramdisk table")
    offset += padded(table_size, page) + padded(bootconfig_size, page)
    fragments = []
    for i in range(entries):
        size, start, kind = struct.unpack_from("<3I", table, i * entry_size)
        label = text(table[i * entry_size + 12:i * entry_size + 44], f"{name}.img's ramdisk name")
        fragments.append({"type": kind, "name": label, "data": take(ramdisk, start, size, f"{name}.img's ramdisk")})
    return {
        "page_size": page, "cmdline": text(head[28:28 + 2048], f"{name}.img's command line"), "dtb": dtb,
        "fragments": fragments, "ramdisk_size": ramdisk_size, "bootconfig_size": bootconfig_size, "end": offset,
    }


def parse_dtbo(data):
    if data[:4] != b"\xd7\xb7\xab\x1e":
        fail("dtbo.img is not a device tree table")
    fields = struct.unpack(">8I", take(data, 0, 32, "dtbo.img's header"))
    _magic, total, header_size, entry_size, count, entries_offset, page, version = fields
    if header_size != 32 or entry_size != 32 or total > len(data):
        fail("dtbo.img has a malformed header")
    entries = []
    for i in range(count):
        size, offset, board_id, board_rev = struct.unpack_from(
            ">4I", take(data, entries_offset + i * entry_size, entry_size, "dtbo.img's entry"))
        entries.append({"id": board_id, "rev": board_rev, "dtb": take(data, offset, size, "dtbo.img's overlay")})
    return {"page_size": page, "version": version, "entries": entries, "total": total}


def parse_fdts(blob, what):
    """Every flattened device tree in blob, back to back: a list of {node path: {property: bytes}}."""
    trees = []
    while blob:
        if len(blob) < 40 or blob[:4] != b"\xd0\x0d\xfe\xed":
            fail(f"{what} is not a device tree")
        total, struct_offset, strings_offset = struct.unpack_from(">3I", blob, 4)
        tree = take(blob, 0, total, what) if total >= 40 else fail(f"{what} is not a device tree")
        blob = blob[total:]
        nodes, path, offset = {}, [], struct_offset
        while True:
            token, = struct.unpack(">I", take(tree, offset, 4, what))
            offset += 4
            if token == 1:
                end = tree.find(b"\0", offset)
                if end < 0:
                    fail(f"{what} is malformed")
                path.append(tree[offset:end].decode("ascii", "replace"))
                name = "/" + "/".join(path[1:])
                if name in nodes:
                    fail(f"{what} has {name} twice")
                nodes[name] = {}
                offset = padded(end + 1, 4)
            elif token == 2:
                if not path:
                    fail(f"{what} is malformed")
                path.pop()
            elif token == 3:
                size, name_offset = struct.unpack(">2I", take(tree, offset, 8, what))
                key = tree[strings_offset + name_offset:].split(b"\0", 1)[0].decode("ascii", "replace")
                if not path:
                    fail(f"{what} is malformed")
                nodes["/" + "/".join(path[1:])][key] = take(tree, offset + 8, size, what)
                offset = padded(offset + 8 + size, 4)
            elif token == 9:
                break
            elif token != 4:
                fail(f"{what} is malformed")
        if path or "/" not in nodes:
            fail(f"{what} is malformed")
        trees.append(nodes)
    return trees


def lz4_legacy(data, what, limit=MAX_RAMDISK):
    """Decompress lz4's legacy format, the one the bootloader and the kernel both read, up to limit bytes."""
    if data[:4] != LZ4_LEGACY_MAGIC:
        fail(f"{what} is not lz4 (legacy format)")
    out, pos = bytearray(), 4
    try:
        while pos < len(data) and len(out) < limit:
            size, = struct.unpack_from("<I", data, pos)
            pos += 4
            block = take(data, pos, size, what)
            pos += size
            start, i = len(out), 0
            while i < len(block) and len(out) < limit:
                token = block[i]
                i += 1
                length = token >> 4
                if length == 15:
                    while True:
                        length += block[i]
                        i += 1
                        if block[i - 1] != 255:
                            break
                out += take(block, i, length, what)
                i += length
                if i == len(block):
                    break
                distance = block[i] | block[i + 1] << 8
                i += 2
                length = token & 15
                if length == 15:
                    while True:
                        length += block[i]
                        i += 1
                        if block[i - 1] != 255:
                            break
                length += 4
                begin = len(out) - distance
                if distance == 0 or begin < start:
                    fail(f"{what} is corrupt")
                if distance >= length:
                    out += out[begin:begin + length]
                else:
                    out += (out[begin:] * (length // distance + 1))[:length]
                if len(out) - start > LZ4_LEGACY_BLOCK:
                    fail(f"{what} is corrupt")
    except (IndexError, struct.error):
        fail(f"{what} is corrupt")
    if pos < len(data) and len(out) >= limit == MAX_RAMDISK:
        fail(f"{what} unpacks to more than {MAX_RAMDISK} bytes")
    return bytes(out)


def parse_cpio(data, what):
    """newc archives back to back, as the kernel unpacks them: {name: (mode, content)}, a later entry winning."""
    entries, pos = {}, 0
    while pos < len(data):
        if data[pos] == 0:
            pos += 1
            continue
        head = take(data, pos, 110, what)
        if head[:6] != b"070701":
            fail(f"{what} is not a newc cpio archive")
        try:
            fields = [int(head[6 + i * 8:14 + i * 8], 16) for i in range(13)]
        except ValueError:
            fail(f"{what} has a malformed entry")
        mode, size, name_size = fields[1], fields[6], fields[11]
        name = take(data, pos + 110, name_size, what).rstrip(b"\0").decode("utf-8", "replace")
        start = pos + padded(110 + name_size, 4) if pos % 4 == 0 else fail(f"{what} has a misaligned entry")
        content = take(data, start, size, what)
        pos = padded(start + size, 4)
        if name == "TRAILER!!!":
            continue
        entries[name.removeprefix("./").strip("/")] = (mode, content)
    return entries


def avb_footer(data, name):
    """The image's AVB footer, checked: its hash, its signature and its descriptors. None when it has none."""
    if len(data) < 64 or data[-64:-60] != b"AVBf":
        return None
    major, _minor, original, vbmeta_offset, vbmeta_size = struct.unpack(">2I3Q", data[-60:-28])
    vbmeta = take(data, vbmeta_offset, vbmeta_size, f"{name}.img's AVB metadata")
    if major != 1 or len(vbmeta) < 256 or vbmeta[:4] != b"AVB0" or original > vbmeta_offset:
        fail(f"{name}.img has malformed AVB metadata")
    auth_size, aux_size, algorithm = struct.unpack_from(">2QI", vbmeta, 12)
    hash_at, hash_len, sig_at, sig_len, key_at, key_len, _, _, desc_at, desc_len, rollback = struct.unpack_from(">11Q", vbmeta, 32)
    flags, location = struct.unpack_from(">2I", vbmeta, 120)
    auth = take(vbmeta, 256, auth_size, f"{name}.img's AVB metadata")
    aux = take(vbmeta, 256 + auth_size, aux_size, f"{name}.img's AVB metadata")
    if algorithm != AVB_SHA256_RSA4096:
        fail(f"{name}.img's AVB footer is not signed with SHA256_RSA4096")
    digest = hashlib.sha256(vbmeta[:256] + aux).digest()
    if take(auth, hash_at, hash_len, f"{name}.img's AVB hash") != digest:
        fail(f"{name}.img's AVB metadata does not match its own hash")
    key = take(aux, key_at, key_len, f"{name}.img's AVB key")
    if len(key) != 8 + 1024 or struct.unpack_from(">I", key)[0] != 4096:
        fail(f"{name}.img's AVB key is not RSA-4096")
    modulus = int.from_bytes(key[8:520], "big")
    signature = take(auth, sig_at, sig_len, f"{name}.img's AVB signature")
    signed = pow(int.from_bytes(signature, "big"), 65537, modulus).to_bytes(512, "big") if sig_len == 512 else b""
    if signed != b"\0\1" + b"\xff" * (512 - 3 - 51) + b"\0" + SHA256_PREFIX + digest:
        fail(f"{name}.img's AVB signature is wrong")
    descriptors, props, hashes, pos = [], {}, [], 0
    table = take(aux, desc_at, desc_len, f"{name}.img's AVB descriptors")
    while pos < len(table):
        tag, size = struct.unpack(">2Q", take(table, pos, 16, f"{name}.img's AVB descriptor"))
        body = take(table, pos + 16, size, f"{name}.img's AVB descriptor")
        pos += 16 + size
        descriptors.append(AVB_TAGS.get(tag, f"unknown {tag}"))
        if tag == 0:
            key_size, value_size = struct.unpack(">2Q", take(body, 0, 16, f"{name}.img's AVB property"))
            prop = take(body, 16, key_size, f"{name}.img's AVB property").decode("utf-8", "replace")
            props[prop] = take(body, 17 + key_size, value_size, f"{name}.img's AVB property").decode("utf-8", "replace")
        elif tag == 2:
            image_size, algo, name_len, salt_len, digest_len = struct.unpack(
                ">Q32s3I", take(body, 0, 52, f"{name}.img's AVB hash descriptor"))
            rest = take(body, 116, name_len + salt_len + digest_len, f"{name}.img's AVB hash descriptor")
            hashes.append({
                "partition": rest[:name_len].decode("utf-8", "replace"), "image_size": image_size,
                "algorithm": text(algo, "the hash algorithm"), "salt": rest[name_len:name_len + salt_len],
                "digest": rest[name_len + salt_len:],
            })
    return {
        "original_size": original, "vbmeta_offset": vbmeta_offset, "rollback_index": rollback, "flags": flags,
        "rollback_index_location": location, "descriptors": descriptors, "props": props, "hashes": hashes,
        "key_sha1": hashlib.sha1(key).hexdigest(),
    }


def ramdisk_files(vendor, name):
    if len(vendor["fragments"]) != 1:
        fail(f"{name}.img has {len(vendor['fragments'])} ramdisks, not one")
    what = f"{name}.img's ramdisk"
    return parse_cpio(lz4_legacy(vendor["fragments"][0]["data"], what), what)


# --- The rules --------------------------------------------------------------------------------------------------

def read_manifest(directory, dev, kind="images"):
    def no_duplicates(pairs):
        keys = [key for key, _ in pairs]
        for key in keys:
            if keys.count(key) > 1:
                fail(f"{MANIFEST} has {key!r} twice")
        return dict(pairs)

    try:
        with open(os.path.join(directory, MANIFEST), "rb") as f:
            manifest = json.loads(f.read().decode("utf-8"), object_pairs_hook=no_duplicates)
    except (ValueError, RecursionError) as error:
        fail(f"{MANIFEST} is not valid JSON: {error}")

    def typed(value, kind):
        return isinstance(value, kind) and not isinstance(value, bool)

    def exact(value, keys, what):
        if not isinstance(value, dict):
            fail(f"{what} is not an object")
        if set(value) != set(keys):
            odd = sorted(set(value) ^ set(keys))
            fail(f"{what} has unknown or missing keys: {', '.join(odd)}")

    exact(manifest, ("format", "version", "device", "slot", "rollback_index", "source_revision", "images"), MANIFEST)
    expected = f"rime-mobile-{kind}"
    if manifest["format"] != expected or not typed(manifest["version"], int) or manifest["version"] != VERSION:
        fail(f"{MANIFEST} is not {expected} version {VERSION}")
    if manifest["device"] != dev["codename"]:
        fail(f"wrong device: the set is for {manifest['device']!r}, not {dev['codename']!r}")
    if manifest["slot"] != dev["slot"]:
        fail(f"wrong slot: the set is for slot {manifest['slot']!r}, and Rime writes slot {dev['slot']!r} only")
    if not typed(manifest["rollback_index"], int) or manifest["rollback_index"] < 0:
        fail(f"{MANIFEST} has no usable rollback_index")
    if not (isinstance(manifest["source_revision"], str) and re.fullmatch(r"[0-9a-f]{40}", manifest["source_revision"])):
        fail(f"{MANIFEST}'s source_revision is not a 40-digit commit")
    want = {f"{name}_{dev['slot']}": f"{name}.img" for name in BOOT_IMAGES}
    if kind == "images":
        want["userdata"] = ROOT_FILE
    if not isinstance(manifest["images"], list):
        fail(f"{MANIFEST}'s images is not a list")
    seen = set()
    for entry in manifest["images"]:
        exact(entry, ("partition", "file", "size", "sha256"), f"an image in {MANIFEST}")
        partition = entry["partition"]
        if not isinstance(partition, str) or partition not in want:
            other = isinstance(partition, str) and partition.rsplit("_", 1)[0] in BOOT_IMAGES
            fail(f"wrong slot: {MANIFEST} writes {partition!r}" if other else f"{MANIFEST} writes {partition!r}, which Rime never writes")
        if partition in seen:
            fail(f"{MANIFEST} writes {partition} twice")
        seen.add(partition)
        if entry["file"] != want[partition]:
            fail(f"{MANIFEST} writes {entry['file']!r} to {partition}, not {want[partition]}")
        if not typed(entry["size"], int) or entry["size"] <= 0:
            fail(f"{MANIFEST} has no usable size for {partition}")
        if not (isinstance(entry["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])):
            fail(f"{MANIFEST} has no usable sha256 for {partition}")
    if seen != set(want):
        fail(f"{MANIFEST} does not write {', '.join(sorted(set(want) - seen))}")
    return manifest


def check_files(directory, manifest):
    files = {entry["file"]: entry for entry in manifest["images"]}
    for name in sorted(os.listdir(directory)):
        if name != MANIFEST and name not in files:
            fail(f"the set holds {name}, which is not part of it")
    for name, entry in files.items():
        path = os.path.join(directory, name)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            fail(f"{name} is missing")
        if not stat.S_ISREG(info.st_mode):
            fail(f"{name} is not a regular file")
        if info.st_size != entry["size"]:
            fail(f"{name} is {info.st_size} bytes, and {MANIFEST} says {entry['size']}")
        with open(path, "rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != entry["sha256"]:
                fail(f"{name} does not match its sha256 in {MANIFEST}")


def check_avb(images, dev, manifest, stock_rollback):
    highest = 0
    for name in BOOT_IMAGES:
        footer = avb_footer(images[name], name)
        size = dev["avb"]["partition_sizes"].get(name)
        if size is None:
            if footer:
                fail(f"{name}.img has an AVB footer, which this phone's {name} does not take")
            continue
        if footer is None:
            fail(f"{name}.img has no AVB footer, and this phone's bootloader refuses it without one")
        # Before the rest: the one mistake here that can lock stock Android out for good.
        stock = stock_rollback.get(name, 0)
        if footer["rollback_index"] > stock:
            fail(f"rollback index too high: {name}.img has {footer['rollback_index']}, above stock's {stock}")
        if len(images[name]) != size:
            fail(f"{name}.img is {len(images[name])} bytes, not its partition's {size}")
        if footer["flags"] or footer["rollback_index_location"]:
            fail(f"{name}.img's AVB footer sets flags or a rollback index location, which Rime never does")
        if sorted(set(footer["descriptors"])) != ["hash", "property"] or len(footer["hashes"]) != 1:
            fail(f"{name}.img's AVB footer holds {', '.join(footer['descriptors'])}, not one hash and its properties")
        entry = footer["hashes"][0]
        if entry["partition"] != name:
            fail(f"{name}.img's AVB footer is for partition {entry['partition']!r}")
        if entry["algorithm"] != "sha256" or entry["image_size"] != footer["original_size"]:
            fail(f"{name}.img's AVB hash does not cover the image")
        if hashlib.sha256(entry["salt"] + images[name][:entry["image_size"]]).digest() != entry["digest"]:
            fail(f"{name}.img does not match its AVB hash")
        patch = footer["props"].get(f"com.android.build.{name}.security_patch")
        if patch != dev["avb"]["security_patch"]:
            fail(f"{name}.img's AVB footer has security patch {patch}, not {dev['avb']['security_patch']}")
        highest = max(highest, footer["rollback_index"])
        images[name] = images[name][:footer["original_size"]]
    if manifest["rollback_index"] != highest:
        fail(f"{MANIFEST} says rollback index {manifest['rollback_index']}, and the images have {highest}")


def check_device_tree(blob, dev):
    trees = parse_fdts(blob, "vendor_kernel_boot.img's device tree")
    if len(trees) != 1:
        fail(f"vendor_kernel_boot.img has {len(trees)} device trees, not one")
    nodes = trees[0]
    compatible = nodes["/"].get("compatible", b"").split(b"\0", 1)[0].decode("ascii", "replace")
    if compatible != dev["compatible"]:
        fail(f"wrong device: the device tree is for {compatible!r}, not {dev['compatible']!r}")
    found = {}
    for path, props in nodes.items():
        parts = path.split("/")
        if len(parts) == 3 and parts[1] == "soc_compatible":
            found[parts[2]] = {
                key: int.from_bytes(props[key], "big") for key in ("product_id", "major", "minor", "pkg_mode") if key in props
            }
    if found != dev["soc_compatible"]:
        fail(f"wrong device: /soc_compatible holds {', '.join(sorted(found)) or 'nothing'}, which is not this phone's chip")


def check_dtbo(data, dev):
    table = parse_dtbo(data)
    want = dev["dtbo"]
    if len(table["entries"]) != 1 or table["page_size"] != want["page_size"] or table["version"] != 0:
        fail("dtbo.img is not a table with this board's one entry")
    entry = table["entries"][0]
    if (entry["id"], entry["rev"]) != (want["id"], want["rev"]):
        fail(f"wrong device: dtbo.img is for board {entry['id']:#x} rev {entry['rev']:#x}, not {want['id']:#x} rev {want['rev']:#x}")
    if len(parse_fdts(entry["dtb"], "dtbo.img's overlay")) != 1:
        fail("dtbo.img's entry is not one overlay")


def identity_files(dev, kind="images"):
    """What the builder writes into the ramdisk so it knows its phone (nix/mobile/stage1/init reads these)."""
    return ({"rescue": "1"} if kind == "rescue" else {}) | {
        "device": dev["codename"], "compatible": dev["compatible"], "slot": f"_{dev['slot']}",
        "writable": " ".join(dev["writable"]), "root-label": dev["root_label"],
        "panel-trigger": " ".join(dev["panel_trigger"]),
    }


def check_ramdisk(files, dev, kind="images"):
    name = "init"
    for _ in range(8):
        mode, content = files.get(name, (0, b""))
        if not stat.S_ISLNK(mode):
            break
        name = os.path.normpath(os.path.join("/", os.path.dirname(name), content.decode("utf-8", "replace"))).strip("/")
    if not stat.S_ISREG(mode) or not mode & 0o111 or not content:
        fail("the ramdisk has no executable /init")
    if kind != "rescue" and f"{IDENTITY_DIR}/rescue" in files:
        fail("the ramdisk is a rescue one, which never starts Rime")
    for name, value in identity_files(dev, kind).items():
        mode, content = files.get(f"{IDENTITY_DIR}/{name}", (0, b""))
        got = content.decode("utf-8", "replace").strip()
        if not stat.S_ISREG(mode):
            fail(f"the ramdisk has no /{IDENTITY_DIR}/{name}")
        if got == value:
            continue
        if name in ("device", "compatible"):
            fail(f"wrong device: the ramdisk is for {got!r}, not {value!r}")
        if name == "slot":
            fail(f"wrong slot: the ramdisk is for {got!r}, not {value!r}")
        if name == "writable":
            extra = sorted(set(got.split()) - set(dev["writable"]))
            fail(f"{'wrong slot: ' if any(p.endswith('_a') for p in extra) else ''}the ramdisk leaves "
                 f"{', '.join(extra) or 'the wrong partitions'} writable")
        fail(f"the ramdisk's {name} is {got!r}, not {value!r}")


def check_boot_images(images, dev, kind="images"):
    boot = parse_boot(images["boot"], "boot")
    if boot["ramdisk"] or boot["cmdline"] or boot["signature_size"] or boot["end"] != len(images["boot"]):
        fail("boot.img holds more than a kernel")
    kernel = lz4_legacy(boot["kernel"], "boot.img's kernel", limit=64)
    if kernel[56:60] != b"ARM\x64":
        fail("boot.img's kernel is not an arm64 Image")

    init_boot = parse_boot(images["init_boot"], "init_boot")
    if init_boot["kernel"] or init_boot["cmdline"] or init_boot["signature_size"] or init_boot["end"] != len(images["init_boot"]):
        fail("init_boot.img holds more than a ramdisk")
    if parse_cpio(init_boot["ramdisk"], "init_boot.img's ramdisk") or not init_boot["ramdisk"]:
        fail("init_boot.img's ramdisk is not an empty archive")
    if init_boot["os"] != {"version": dev["os_version"], "patch_level": dev["os_patch_level"]}:
        fail(f"init_boot.img has OS version {init_boot['os']}, not {dev['os_version']} {dev['os_patch_level']}")

    vendor = parse_vendor(images["vendor_boot"], "vendor_boot")
    kernel_boot = parse_vendor(images["vendor_kernel_boot"], "vendor_kernel_boot")
    for name, image in (("vendor_boot", vendor), ("vendor_kernel_boot", kernel_boot)):
        if image["page_size"] != dev["vendor_page_size"] or image["end"] != len(images[name]) or image["bootconfig_size"]:
            fail(f"{name}.img is not laid out as this phone's bootloader expects")
        fragments = image["fragments"]
        if len(fragments) != 1 or fragments[0]["type"] != RAMDISK_TYPE_PLATFORM or fragments[0]["name"] \
                or len(fragments[0]["data"]) != image["ramdisk_size"]:
            fail(f"{name}.img does not hold one unnamed platform ramdisk")
    if vendor["cmdline"] != dev["cmdline"]:
        fail(f"vendor_boot.img's command line is {vendor['cmdline']!r}, not this phone's")
    if vendor["dtb"] or parse_cpio(vendor["fragments"][0]["data"], "vendor_boot.img's ramdisk"):
        fail("vendor_boot.img holds more than the command line")
    if kernel_boot["cmdline"]:
        fail("vendor_kernel_boot.img has a command line")
    check_device_tree(kernel_boot["dtb"], dev)
    check_ramdisk(ramdisk_files(kernel_boot, "vendor_kernel_boot"), dev, kind)
    check_dtbo(images["dtbo"], dev)


def check_root(path, dev):
    """The root image is a clean ext4 file system with Rime's label, exactly as large as its file."""
    with open(path, "rb") as f:
        size = os.fstat(f.fileno()).st_size
        f.seek(1024)
        block = f.read(1024)
    if len(block) != 1024 or struct.unpack_from("<H", block, 0x38)[0] != 0xEF53:
        fail(f"{ROOT_FILE} is not an ext4 file system (a sparse image must be unpacked first)")
    label = text(block[0x78:0x88], "the root image's label")
    if label != dev["root_label"]:
        fail(f"{ROOT_FILE} is labelled {label!r}, not {dev['root_label']!r}")
    blocks, = struct.unpack_from("<I", block, 4)
    if struct.unpack_from("<I", block, 0x60)[0] & 0x80:
        blocks |= struct.unpack_from("<I", block, 0x150)[0] << 32
    block_size = 1024 << struct.unpack_from("<I", block, 0x18)[0]
    if block_size != 4096:
        fail(f"{ROOT_FILE} has {block_size}-byte blocks, and the phone's storage needs 4096")
    if blocks * block_size != size:
        fail(f"{ROOT_FILE} is cut short or padded: its file system is a different size")
    if struct.unpack_from("<H", block, 0x3A)[0] != 1:
        fail(f"{ROOT_FILE} was not cleanly unmounted")


def check_set(directory, stock_rollback=None, device=None, kind="images"):
    """Return the set's manifest if it is safe to flash to its phone's slot B, else raise ImageSetError.

    stock_rollback maps an image to the rollback index in the owner's own stock copy of it; one that is not in the map
    counts as 0. Without a map the ceiling is the descriptor's, read from the stock build of July 2026.
    """
    dev = device or load_device()
    if stock_rollback is None:
        stock_rollback = dict.fromkeys(dev["avb"]["partition_sizes"], dev["avb"]["rollback_index"])
    if not os.path.isdir(directory):
        fail(f"{directory} is not a directory")
    path = os.path.join(directory, MANIFEST)
    if not os.path.lexists(path):
        fail(f"{directory} has no {MANIFEST}")
    if os.path.islink(path) or not os.path.isfile(path):
        fail(f"{MANIFEST} is not a regular file")
    manifest = read_manifest(directory, dev, kind)
    check_files(directory, manifest)
    images = {}
    for name in BOOT_IMAGES:
        with open(os.path.join(directory, f"{name}.img"), "rb") as f:
            images[name] = f.read()
    check_avb(images, dev, manifest, stock_rollback)
    check_boot_images(images, dev, kind)
    if kind == "images":
        check_root(os.path.join(directory, ROOT_FILE), dev)
    return manifest


def structure(directory):
    """How the five boot images are put together, without their contents. Works on any set with this layout."""
    images = {}
    for name in BOOT_IMAGES:
        with open(os.path.join(directory, f"{name}.img"), "rb") as f:
            images[name] = f.read()

    def packing(data):
        if not data:
            return None
        return "lz4-legacy" if data[:4] == LZ4_LEGACY_MAGIC else "cpio" if data[:6] == b"070701" else "other"

    result = {}
    for name in BOOT_IMAGES:
        footer = avb_footer(images[name], name)
        body = images[name][:footer["original_size"]] if footer else images[name]
        entry = {"avb": footer and {
            "partition_size": len(images[name]), "rollback_index": footer["rollback_index"], "flags": footer["flags"],
            "descriptors": footer["descriptors"], "props": footer["props"], "key_sha1": footer["key_sha1"],
            "partitions": [h["partition"] for h in footer["hashes"]],
        }}
        if name in ("boot", "init_boot"):
            image = parse_boot(body, name)
            entry |= {"header": "boot v4", "kernel": packing(image["kernel"]), "ramdisk": packing(image["ramdisk"]),
                      "cmdline": image["cmdline"], "os": image["os"], "signature_size": image["signature_size"],
                      "trailing_bytes": len(body) - image["end"]}
        elif name == "dtbo":
            table = parse_dtbo(body)
            entry |= {"header": f"dtbo v{table['version']}", "page_size": table["page_size"],
                      "boards": [f"{e['id']:#x} {e['rev']:#x}" for e in table["entries"]]}
        else:
            image = parse_vendor(body, name)
            entry |= {"header": "vendor_boot v4", "page_size": image["page_size"], "cmdline": image["cmdline"],
                      "ramdisks": [{"type": f["type"], "name": f["name"], "packing": packing(f["data"])} for f in image["fragments"]],
                      "device_trees": len(parse_fdts(image["dtb"], f"{name}.img's device tree")),
                      "bootconfig_size": image["bootconfig_size"], "trailing_bytes": len(body) - image["end"]}
        result[name] = entry
    return result


def rollback_argument(value):
    name, _, index = value.partition("=")
    if name not in BOOT_IMAGES or not index.isdecimal():
        raise argparse.ArgumentTypeError(f"{value!r} is not IMAGE=INDEX")
    return name, int(index)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rime-mobile-image-check", description="Check a Rime Mobile image set before it is flashed.")
    parser.add_argument("directory")
    parser.add_argument("--stock-rollback-index", type=rollback_argument, metavar="IMAGE=N", action="append",
                        help="the rollback index of the owner's own stock boot or init_boot image; give both (default: July 2026's)")
    parser.add_argument("--kind", choices=KINDS, default="images", help="what the set is for (default: a whole system)")
    parser.add_argument("--structure", action="store_true", help="print how the boot images are put together, as JSON, and check nothing")
    args = parser.parse_args(argv)
    try:
        if args.structure:
            print(json.dumps(structure(args.directory), indent=2, sort_keys=True))
            return 0
        manifest = check_set(args.directory, args.stock_rollback_index and dict(args.stock_rollback_index), kind=args.kind)
    except (ImageSetError, OSError) as error:
        print(f"rime-mobile-image-check: {error}", file=sys.stderr)
        return 1
    print(f"ok: {manifest['device']} {args.kind}, slot {manifest['slot']}, rollback index {manifest['rollback_index']}, "
          f"rime-os {manifest['source_revision'][:12]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
