"""Writes an image set to slot B with fastboot. A dry run unless told otherwise."""

import re
import subprocess
from pathlib import Path

from . import backup, firmware, images
from .common import SERIAL, Refused, need_tool
from .device import BOOT_PARTITIONS, CODENAME, FOOTER_REQUIRED, WRITABLE

ACTIVATE = ("--set-active=b",)


def check_partition(name):
    """The one list in front of every partition write, by fastboot or over SSH."""
    if name not in WRITABLE:
        raise Refused(f"refusing to write {name!r}: it is not on the allowlist ({', '.join(sorted(WRITABLE))})")


def check_write(argv):
    """The one gate in front of every state-changing fastboot command."""
    if tuple(argv) == ACTIVATE:
        return
    if len(argv) != 3 or argv[0] != "flash":
        raise Refused(f"refusing fastboot {' '.join(argv)}: only flash and {ACTIVATE[0]} are allowed")
    check_partition(argv[1])
    if not Path(argv[2]).is_absolute():
        raise Refused(f"refusing to write {argv[2]!r}: not an absolute path")


class Fastboot:
    def __init__(self, serial, write=False):
        if not SERIAL.fullmatch(serial):
            raise Refused(f"{serial!r} is not a serial number")
        need_tool("fastboot")
        self.serial = serial
        self.write = write

    def _query(self, *argv):
        try:
            done = subprocess.run(
                ["fastboot", *argv], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, errors="replace", timeout=60,
            )
        except subprocess.TimeoutExpired:
            raise Refused(f"fastboot {' '.join(argv)} did not answer within a minute") from None
        if done.returncode != 0:
            raise Refused(f"fastboot {' '.join(argv)} failed: {done.stdout.strip()}")
        return done.stdout

    def check_connected(self):
        found = [line.split() for line in self._query("devices").splitlines() if line.strip()]
        serials = [fields[0] for fields in found if fields[-1] == "fastboot"]
        if serials != [self.serial]:
            raise Refused(f"expected only {self.serial} in fastboot mode, found: {', '.join(serials) or 'nothing'}")

    def variables(self):
        values = {}
        for line in self._query("-s", self.serial, "getvar", "all").splitlines():
            match = re.fullmatch(r"\(bootloader\) (\S+):\s*([^\s:]*)\s*", line)
            if match:
                name, value = match.groups()
                if values.setdefault(name, value) != value:
                    raise Refused(f"the phone reports two values for {name}")
        return values

    def change(self, *argv):
        check_write(argv)
        command = ["fastboot", "-s", self.serial, *argv]
        if not self.write:
            print("  would run:", *command)
            return
        print("  running:", *command, flush=True)
        if subprocess.run(command, stdin=subprocess.DEVNULL).returncode != 0:
            raise Refused(f"fastboot {' '.join(argv)} failed")


def _partition_size(variables, partition):
    value = variables.get(f"partition-size:{partition}", "")
    if not re.fullmatch(r"0x[0-9a-fA-F]{1,16}", value):
        raise Refused(f"the phone reports no size for {partition}")
    return int(value, 16)


def check_sizes(image_set, sizes):
    for partition, image in image_set.items():
        size = sizes[partition]
        if image.size > size:
            raise Refused(f"{image.path.name} is {image.size} bytes and {partition} is only {size}")
        if partition.removesuffix("_b") in FOOTER_REQUIRED and image.size != size:
            raise Refused(f"{image.path.name} is {image.size} bytes, not {size}: its AVB footer would be misplaced")


def announce(serial, order, keep_userdata):
    print(f"Pixel 7a {serial}: every check passed.")
    print("Will write:", ", ".join(order))
    if keep_userdata:
        print("Keeps userdata.")
    else:
        print("ERASES userdata: stock Android on slot a will not start again without a factory reset.")


def confirm(serial, ask):
    try:
        answer = ask(f"Type the phone's serial number ({serial}) to go ahead: ")
    except EOFError:
        answer = ""
    if answer.strip() != serial:
        raise Refused("not confirmed; nothing was written")


def check_phone(variables, stock, image_set, serial, slot_b_bootloader, reinstall):
    """Everything about the phone that must hold before slot B may be written."""

    def expect(name, wanted, why):
        if variables.get(name) != wanted:
            raise Refused(f"the phone reports {name} {variables.get(name)!r}, not {wanted!r}: {why}")

    expect("product", CODENAME, "wrong phone")
    # Every command already names the serial; not every bootloader also lists it here.
    if variables.get("serialno", serial) != serial:
        raise Refused(f"the phone reports serial {variables['serialno']!r}, not {serial!r}")
    expect("unlocked", "yes", "unlock the bootloader first")
    if variables.get("is-userspace", "no") != "no":
        raise Refused("the phone is in fastbootd: use the bootloader's own fastboot mode")
    if variables.get("battery-soc-ok", "yes") != "yes":
        raise Refused("the bootloader says the battery is too low to flash")
    # The rollback limit came from this factory image, so it only applies if the phone runs the same release.
    expect("version-bootloader", stock["bootloader"], "stock.json is from a different factory image than the phone's")
    slot = variables.get("current-slot")
    if slot == "a":
        if slot_b_bootloader is None:
            raise Refused(
                "the phone reports only slot a's bootloader version. Check slot b's and give it with "
                "--slot-b-bootloader: starting an older bootloader can leave the phone unbootable"
            )
        if slot_b_bootloader != stock["bootloader"]:
            raise Refused(f"slot b has bootloader {slot_b_bootloader}, slot a has {stock['bootloader']}: they must match")
    elif slot == "b":
        if not reinstall:
            raise Refused(
                "the phone runs from slot b. If that is stock Android, switch back to slot a first; "
                "if it is Rime, pass --reinstall"
            )
    else:
        raise Refused(f"the phone reports current slot {slot!r}")
    check_sizes(image_set, {partition: _partition_size(variables, partition) for partition in image_set})


def flash(images_dir, stock_file, backup_dir, serial, *, slot_b_bootloader=None, reinstall=False,
          backup_is_current=False, keep_userdata=False, write=False, ask=input):
    phone = Fastboot(serial, write)
    stock = firmware.load_stock(stock_file)
    image_set = images.load_set(images_dir, stock["rollback_index"])
    saved = backup.verify(backup_dir)
    if saved["serial"] != serial:
        raise Refused(f"the backup is of phone {saved['serial']}, not {serial}")
    if not backup_is_current:
        # Fastboot can't read these partitions back, so only the owner can say this.
        raise Refused(
            f"the backup is from {saved['taken']}, and stock Android rewrites efs, persist and modem_userdata whenever "
            "it starts. Pass --backup-is-current only if stock has not started since the backup was taken or last "
            "passed verify --phone; otherwise take a new one"
        )
    phone.check_connected()
    check_phone(phone.variables(), stock, image_set, serial, slot_b_bootloader, reinstall)

    order = [*BOOT_PARTITIONS, *(() if keep_userdata else ("userdata",))]
    announce(serial, order, keep_userdata)
    if write:
        confirm(serial, ask)

    begun = []
    try:
        for partition in order:
            # Hashed again here, so what is sent is what was checked however long the prompt waited.
            image_set[partition].check_unchanged()
            begun.append(partition)
            phone.change("flash", partition, str(image_set[partition].path))
        begun.append("the active slot")
        phone.change(*ACTIVATE)
    except (Refused, KeyboardInterrupt) as error:
        if write and begun:
            raise Refused(
                f"{str(error) or 'interrupted'}. Stopped at {begun[-1]}; written before it: "
                f"{', '.join(begun[:-1]) or 'nothing'}. Leave the phone in fastboot mode, fix the cause and run this again"
            ) from None
        raise
    if write:
        print(f"Done. Slot b is active. Start it with: fastboot -s {serial} reboot")
    else:
        print("Dry run: nothing was written. Add --write to do it.")
