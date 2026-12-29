"""Gives Android the phone's own battery level. Installed into Waydroid as tools/helpers/battery.py.

Android asks a small program in its vendor image about the battery. It is Android's usual one, which reads the kernel's
/sys/class/power_supply and hears of each change, but Waydroid ends every reading with a function that writes the same
values over it: 85 %, charging, 35 degrees. Here that function returns at once, in a copy that lies over the image's
own. A program that is laid out in a way this does not recognise is left alone.
"""
import glob
import logging
import os
import re
import struct

SERVICE = "bin/hw/android.hardware.health@2.0-service.waydroid"
# 85 %, 3600 mV, 35.0 degrees and 400000 uA, as they follow each other in BatteryProperties.
MADE_UP = struct.pack("<4i", 85, 3600, 350, 400000)
# The function, in 64-bit ARM code. It is the one that puts a charge of 1900000 uAh together, and it returns 0.
START = b"\xfd\x7b\xbf\xa9\xfd\x03\x00\x91"         # stp x29, x30, [sp, #-16]!; mov x29, sp
CHARGE = b"\x09\xbc\x9f\x52\x89\x03\xa0\x72"        # mov w9, #0xfde0; movk w9, #0x1c, lsl #16
END = b"\xe0\x03\x1f\x2a\xfd\x7b\xc1\xa8\xc0\x03\x5f\xd6"   # mov w0, wzr; ldp x29, x30, [sp], #16; ret
WITHIN = b"(?:(?!" + re.escape(END[-4:]) + b").{4}){1,24}?"
FUNCTION = re.compile(WITHIN.join(map(re.escape, (START, CHARGE, END))), re.DOTALL)
# mov w0, #1; ret. Not 0, which has every reading written to the kernel's log.
RETURN = b"\x20\x00\x80\x52\xc0\x03\x5f\xd6"


def honest(program):
    """The program without the made-up values, or None when it is not the one this knows."""
    found = [match for match in FUNCTION.finditer(program) if match.start() % 4 == 0]
    if len(found) != 1 or program.count(MADE_UP) != 1:
        return None
    at = found[0].start()
    return program[:at] + RETURN + program[at + len(RETURN):]


def has_battery(supplies="/sys/class/power_supply"):
    for kind in glob.glob(supplies + "/*/type"):
        with open(kind) as file:
            if file.read().strip() == "Battery":
                return True
    return False


def layer(vendor, folder):
    """Writes the copy into folder, which is to lie over vendor. Returns the folders to lay there: this one or none."""
    # Without a battery the made-up one is better than an empty one.
    if not has_battery():
        return []
    try:
        with open(f"{vendor}/{SERVICE}", "rb") as file:
            program = honest(file.read())
        if program is None:
            logging.warning("The Android image's battery service is laid out in a new way: Android apps will see 85 %")
            return []
        copy = f"{folder}/{SERVICE}"
        os.makedirs(os.path.dirname(copy), mode=0o755, exist_ok=True)
        with open(copy + ".new", "wb") as file:
            file.write(program)
        os.chmod(copy + ".new", 0o755)
        os.replace(copy + ".new", copy)
    except OSError as problem:
        logging.warning("Android apps will see a battery at 85 %%: %s", problem)
        return []
    return [folder]
