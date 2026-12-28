#!/usr/bin/env python3
"""Tell the Pixel 7a's bootloader that the slot this system started from works.

After `fastboot --set-active` the bootloader gives a slot three starts. Each start spends one, and at none left it
goes back to the other slot, until the running system sets the slot's "successful" bit. The bit is in the devinfo
partition:

  0x00  "DEVI", then the layout version: u16 major, u16 minor
  0x30  slot a, 0x34 slot b: retry count, flags, two unused bytes

The field positions come from Google's boot-control source, which uses the same ones for every version from 3.3 on.
devinfo also holds the bootloader's own state, so this changes one bit, only in a version listed in CONFIRMED, reads
the whole partition back, and leaves it read-only as the ramdisk's storage guard (nix/mobile/stage1) had it.

usage: rime-slot-success
"""
import fcntl
import os
import re
import stat
import struct
import sys

# Versions in which writing the bit has been compared with what stock Android writes on a 7a. None yet: the 7a's
# December 2026 bootloader has 3.19, whose slot bytes have only been read. Until one is here nothing is written.
CONFIRMED = frozenset()

BOOTCONFIG = "/proc/bootconfig"
SIZE = 8192
SLOTS = {"a": 0x30, "b": 0x34}
UNBOOTABLE, SUCCESSFUL, ACTIVE = 0x01, 0x02, 0x04
BLKROSET, BLKFLSBUF = 0x125D, 0x1261


class Refused(Exception):
    """Nothing was written; str() says why."""


def started_slot(bootconfig):
    """The slot the bootloader named, or None on a machine without an Android bootloader."""
    found = set(re.findall(r'^androidboot\.slot_suffix\s*=\s*"(.*)"\s*$', bootconfig, re.MULTILINE))
    if not found:
        return None
    if len(found) != 1 or (slot := found.pop().removeprefix("_")) not in SLOTS:
        raise Refused("the bootloader's slot is not clear")
    return slot


def plan(data, slot, confirmed):
    """The partition's new contents, or None if the slot is already marked."""
    if len(data) != SIZE or data[:4] != b"DEVI":
        raise Refused("this is not a devinfo partition")
    offset = SLOTS[slot] + 1
    flags = data[offset]
    if flags & SUCCESSFUL:
        return None
    version = struct.unpack_from("<HH", data, 4)
    if version not in confirmed:
        raise Refused("devinfo version {}.{} is not confirmed for writing".format(*version))
    if not flags & ACTIVE or flags & UNBOOTABLE:
        raise Refused(f"slot {slot} has flags {flags:#04x}, not those of a slot that is starting")
    return data[:offset] + bytes([flags | SUCCESSFUL]) + data[offset + 1:]


def find_devinfo(sysfs="/sys/class/block"):
    found = []
    for name in sorted(os.listdir(sysfs)):
        with open(os.path.join(sysfs, name, "uevent"), encoding="utf-8") as f:
            if "PARTNAME=devinfo" in f.read().splitlines():
                found.append(name)
    if len(found) != 1:
        raise Refused(f"{len(found)} partitions are called devinfo")
    disk = os.path.basename(os.path.dirname(os.path.realpath(os.path.join(sysfs, found[0]))))
    return f"/dev/{found[0]}", f"/dev/{disk}"


def set_read_only(device, value):
    fd = os.open(device, os.O_RDONLY)
    try:
        fcntl.ioctl(fd, BLKROSET, struct.pack("i", value))
    finally:
        os.close(fd)


def read(path):
    """The partition from the storage itself, not from memory."""
    fd = os.open(path, os.O_RDONLY)
    try:
        if stat.S_ISBLK(os.fstat(fd).st_mode):
            fcntl.ioctl(fd, BLKFLSBUF, 0)
        return os.pread(fd, SIZE + 1, 0)
    finally:
        os.close(fd)


def write(path, old, new):
    changed = [i for i in range(SIZE) if old[i] != new[i]]
    if len(changed) != 1 or changed[0] not in (SLOTS["a"] + 1, SLOTS["b"] + 1):
        raise Refused(f"would change bytes {changed}")
    if read(path) != old:
        raise Refused("devinfo changed while it was being read")
    fd = os.open(path, os.O_WRONLY | os.O_DSYNC)
    try:
        if os.pwrite(fd, new[changed[0]:changed[0] + 1], changed[0]) != 1:
            raise OSError("short write")
    finally:
        os.close(fd)
    if read(path) != new:
        raise OSError("devinfo does not read back as written")


def mark(slot, partition, disk=None, confirmed=CONFIRMED):
    """Mark the slot. True if that took a write."""
    old = read(partition)
    new = plan(old, slot, confirmed)
    if new is None:
        return False
    # A partition is writable only on a writable disk. The disk's other partitions keep their own read-only flags.
    devices = [disk, partition] if disk else []
    try:
        for device in devices:
            set_read_only(device, 0)
        write(partition, old, new)
    finally:
        for device in reversed(devices):
            set_read_only(device, 1)
    return True


def main(confirmed=CONFIRMED):
    try:
        with open(BOOTCONFIG, encoding="utf-8") as f:
            slot = started_slot(f.read())
        if slot is None:
            print("no Android bootloader started this machine; nothing to do")
            return 0
        written = mark(slot, *find_devinfo(), confirmed=confirmed)
    except (Refused, OSError) as error:
        print(f"slot not marked as working: {error}", file=sys.stderr)
        return 1
    print(f"slot {slot} " + ("is now marked as working" if written else "was already marked as working"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
