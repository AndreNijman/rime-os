"""Teaches an Android vendor image's Mesa the phone's GPU. Installed into Waydroid as tools/helpers/mali_g710.py.

Mesa refuses a Mali GPU that its model table does not name, and the images' Mesa does not name the Mali-G710. It names
the Mali-G610, the same design with fewer cores, and Mesa's own entry for the G710 holds the G610's values under
another product number. So this changes that number, and the name, in every copy of the table. An image whose Mesa
already knows the G710 is left alone, and so is one laid out in a way this does not recognise.
"""
import logging
import mmap
import struct

OLD_NAME, NEW_NAME = b"\0Mali-G610\0", b"\0Mali-G710\0"


def entry(product):
    # struct pan_model: gpu_prod_id, gpu_prod_id_mask, gpu_variant
    return struct.pack("<III", product << 16, 0xFF0F0000, 0)


OLD_ENTRY, NEW_ENTRY = entry(0xA807), entry(0xA802)
# What follows the entry's two pointers, in 32-bit and in 64-bit code: any revision has anisotropic filtering, the two
# tile buffer sizes, and the pixel, texel and FMA rates.
VALUES = struct.pack("<IIIIII", 0, 32768, 16384, 4, 8, 64)
VALUES_AT = (len(OLD_ENTRY) + 8, len(OLD_ENTRY) + 4 + 16)


def find_all(data, needle):
    at = data.find(needle)
    while at != -1:
        yield at
        at = data.find(needle, at + 1)


def add(image):
    """Returns the number of tables changed."""
    with open(image, "r+b") as f, mmap.mmap(f.fileno(), 0) as data:
        if data.find(NEW_NAME) != -1:
            logging.info("The Android image already supports the Mali-G710")
            return 0
        entries = list(find_all(data, OLD_ENTRY))
        names = list(find_all(data, OLD_NAME))
        known = all(any(data[at + v:at + v + len(VALUES)] == VALUES for v in VALUES_AT) for at in entries)
        if not entries or len(entries) != len(names) or not known:
            logging.warning("The Android image's Mesa is laid out in a new way: no Mali-G710 support was added, "
                            "so Android apps may not start on this phone")
            return 0
        for at in entries:
            data[at:at + len(NEW_ENTRY)] = NEW_ENTRY
        for at in names:
            data[at:at + len(NEW_NAME)] = NEW_NAME
        data.flush()
        logging.info("Added Mali-G710 support to %d graphics drivers in the Android image", len(entries))
        return len(entries)
