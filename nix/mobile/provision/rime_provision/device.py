"""What the tools know about the Pixel 7a. Every list here is a safety boundary: see README.md."""

CODENAME = "lynx"
COMPATIBLE = "google,gs201-lynx"

# Slot B's boot chain, in the order it is written.
BOOT_IMAGES = ("boot", "init_boot", "vendor_boot", "vendor_kernel_boot", "dtbo")
BOOT_PARTITIONS = tuple(f"{name}_b" for name in BOOT_IMAGES)

# The only partitions anything in this package may write. Slot A is the way back to stock Android, and the rest
# hold the bootloader, the modem and calibration that cannot be downloaded again.
WRITABLE = frozenset((*BOOT_PARTITIONS, "userdata"))

# The bootloader refuses slot B images of these two without an AVB footer, so they are padded to partition size.
FOOTER_REQUIRED = frozenset(("boot", "init_boot"))

# A backup without every one of these is not a backup: radio identity and calibration, both modem slots, and the
# bootloader's slot record.
BACKUP_REQUIRED = frozenset(("efs", "efs_backup", "modem_userdata", "persist", "modem_a", "modem_b", "devinfo"))

# Not backed up: what Rime itself writes, and Android's system image, which is in every factory image.
BACKUP_SKIPPED = WRITABLE | {"super"}

# Expected to change without anyone touching calibration: the bootloader keeps slot flags and boot requests here.
MAY_CHANGE = frozenset(("devinfo", "misc"))
