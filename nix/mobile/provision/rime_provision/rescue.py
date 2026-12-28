"""Writes an image set to slot B from the RAM rescue over SSH, and reads every image back.

Fastboot can't read partitions, so there the owner has to say the backup is current and nothing shows what was really
written. Linux in the phone's memory can check both.
"""

import gzip
import re
from pathlib import Path

from . import avb, backup, firmware, flasher, images
from .common import Refused, is_digest
from .device import BOOT_IMAGES, FOOTER_REQUIRED, WRITABLE

MIB = backup.MIB

# What the bootloader told Linux at this boot, from /proc/bootconfig.
BOOT_KEYS = ("androidboot.bootloader", "androidboot.slot_suffix", "androidboot.vbmeta.device_state")

BOOT_STATE = r"""
R='@ROOT@'
sed -n 's/^\([a-z._]*\)[[:space:]]*=[[:space:]]*"\([^"]*\)".*$/\1\t\2/p' "$R/proc/bootconfig"
echo end
"""

# The phone checks the partition's name again before every piece, so a phone that restarted or renumbered its disks
# can't take a write meant for something else.
WRITE = r"""
R='@ROOT@'
if [ "$(sed -n 's/^PARTNAME=//p' "$R/sys/class/block/@NODE@/uevent")" != '@NAME@' ] ||
   [ "$(cat "$R/sys/class/block/@NODE@/ro")" != 0 ] || [ ! @TEST@ "$R/dev/@NODE@" ]; then
  echo '@NODE@ is no longer a writable @NAME@' >&2
  exit 1
fi
gzip -dc | dd of="$R/dev/@NODE@" bs=1048576 seek=@SEEK@ iflag=fullblock conv=notrunc,fsync status=none
"""

# Dropping the caches makes the checksum come from storage, not from what is still in the phone's memory.
READ_BACK = r"""
set -e
R='@ROOT@'
sync
echo 3 > "$R/proc/sys/vm/drop_caches"
head -c @SIZE@ "$R/dev/@NODE@" | sha256sum
"""


def _fill(script, **values):
    for key, value in values.items():
        script = script.replace(f"@{key}@", str(value))
    return script


class Rescue(backup.Phone):
    def boot_state(self):
        try:
            lines = self.run(_fill(BOOT_STATE, ROOT=self.root)).decode(errors="replace").splitlines()
        except OSError as error:
            raise Refused(f"cannot read how the phone started: {error}") from None
        if not lines or lines[-1] != "end":
            raise Refused("the phone's boot settings were cut short")
        rows = [line.split("\t") for line in lines[:-1]]
        state = {}
        for key in BOOT_KEYS:
            values = [value for name, value in rows if name == key]
            if len(values) != 1:
                raise Refused(f"the phone gives {key} {len(values)} times, expected once")
            state[key] = values[0]
        return state

    def targets(self):
        """The six partitions Rime may write, by name. Each must be there once, writable and not in use."""
        rows = [row for row in self.survey() if row[0] == "part" and row[1] in WRITABLE]
        found, problems = {}, []
        for name in sorted(WRITABLE):
            mine = [row for row in rows if row[1] == name]
            if len(mine) != 1:
                problems.append(f"{name}: found {len(mine)} times, expected once")
                continue
            _, _, node, kind, read_only, sectors, busy = mine[0]
            if not re.fullmatch(r"[a-z0-9]+", node) or kind != self.kind:
                problems.append(f"{name}: /dev/{node} is not a block device")
            elif read_only != "0":
                problems.append(f"{name}: /dev/{node} is read-only")
            elif busy != "0":
                problems.append(f"{name}: /dev/{node} is mounted or in use")
            elif not re.fullmatch(r"[1-9][0-9]*", sectors):
                problems.append(f"{name}: /dev/{node} has no size")
            else:
                found[name] = backup.Partition(name, node, int(sectors) * 512)
        if problems:
            raise Refused("the phone is not ready to be written: " + "; ".join(problems))
        return found

    def write_chunk(self, partition, offset, data):
        flasher.check_partition(partition.name)
        if offset % MIB or offset + len(data) > partition.size:
            raise Refused(f"refusing to write {len(data)} bytes at {offset} of {partition.name}")
        script = _fill(
            WRITE, ROOT=self.root, NODE=partition.node, NAME=partition.name, SEEK=offset // MIB,
            TEST="-b" if self.kind == "block" else "-f",
        )
        packed = gzip.compress(data, 1)
        self.retry(f"writing {partition.name} at {offset}", lambda: self.run(script, packed))

    def read_back(self, partition, size):
        def attempt():
            script = _fill(READ_BACK, ROOT=self.root, NODE=partition.node, SIZE=size)
            value = self.run(script).decode(errors="replace").split(" ")[0]
            if not is_digest(value):
                raise OSError("no checksum came back")
            return value

        return self.retry(f"reading {partition.name} back", attempt)


def slot_a_rollback(backup_dir):
    """The rollback indexes of the stock system really on slot a, from this phone's backup."""
    found = {}
    for name in BOOT_IMAGES:
        path = Path(backup_dir) / f"{name}_a.img"
        if not path.is_file():
            raise Refused(f"the backup has no {name}_a, so slot a's rollback index can't be checked")
        index = avb.rollback_index(path)
        if index is None and name in FOOTER_REQUIRED:
            raise Refused(f"{name}_a has no AVB footer: slot a does not hold stock Android")
        found[name] = index or 0
    return found


def check_boot(state, stock):
    if state["androidboot.slot_suffix"] != "_b":
        raise Refused(f"the phone started from slot {state['androidboot.slot_suffix']!r}, not '_b': start the rescue")
    if state["androidboot.vbmeta.device_state"] != "unlocked":
        raise Refused(f"the bootloader is {state['androidboot.vbmeta.device_state']!r}: unlock it first")
    if state["androidboot.bootloader"] != stock["bootloader"]:
        raise Refused(
            f"slot b has bootloader {state['androidboot.bootloader']}, and stock.json is from {stock['bootloader']}"
        )


def _send(phone, image, partition):
    image.check_unchanged()
    print(f"  {partition.name}: writing {image.size >> 20} MiB", flush=True)
    with open(image.path, "rb") as file:
        offset = 0
        while data := file.read(backup.CHUNK_MIB * MIB):
            phone.write_chunk(partition, offset, data)
            offset += len(data)
    if phone.read_back(partition, image.size) != image.sha256:
        raise Refused(f"{partition.name} read back differently from its image")
    print(f"  {partition.name}: read back, matches", flush=True)


def install(phone, images_dir, stock_file, backup_dir, serial, *, keep_userdata=False, write=False, ask=input):
    stock = firmware.load_stock(stock_file)
    saved = backup.verify(backup_dir)
    if saved["serial"] != serial:
        raise Refused(f"the backup is of phone {saved['serial']}, not {serial}")
    slot_a = slot_a_rollback(backup_dir)
    limits = {name: min(slot_a[name], stock["rollback_index"].get(name, 0)) for name in BOOT_IMAGES}
    image_set = images.load_set(images_dir, limits)

    check_boot(phone.boot_state(), stock)
    targets = phone.targets()
    flasher.check_sizes(image_set, {name: partition.size for name, partition in targets.items()})
    print("Comparing the phone with its backup:")
    if not backup.compare(phone, backup_dir):
        raise Refused("the phone's protected partitions differ from the backup: take a new backup from this rescue first")

    # userdata goes first: until a boot image is replaced, a restart still comes back to the rescue.
    order = [*(() if keep_userdata else ("userdata",)), *flasher.BOOT_PARTITIONS]
    flasher.announce(serial, order, keep_userdata)
    if not write:
        print("Dry run: nothing was written. Add --write to do it.")
        return
    flasher.confirm(serial, ask)

    if phone.targets() != targets:
        raise Refused("the phone's partitions changed while waiting; nothing was written")
    done = []
    try:
        for name in order:
            _send(phone, image_set[name], targets[name])
            done.append(name)
    except (Refused, KeyboardInterrupt) as error:
        raise Refused(
            f"{str(error) or 'interrupted'}. Stopped at {order[len(done)]}; written before it: "
            f"{', '.join(done) or 'nothing'}. Don't restart the phone: fix the cause and run this again"
        ) from None
    print(
        "Done. Every image was read back and matches. Each start has used one of slot b's few tries, so go through "
        "fastboot mode and give it new ones. README.md says how to get there from the rescue. Then here:\n"
        f"  fastboot -s {serial} {flasher.ACTIVATE[0]}\n  fastboot -s {serial} reboot"
    )
