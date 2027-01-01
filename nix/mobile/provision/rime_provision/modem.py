"""Takes Google's two modem programs, and the Android files they need, out of the 7a's own vendor and system images."""

import hashlib

from . import tpu
from .common import Refused

BOOT = "bin/cbd"
FILES = "bin/rfsd"

# cbd starts the modem and rfsd serves its stored settings, among them the phone's own radio calibration. So only versions
# that somebody has looked at are taken, by SHA-256.
ACCEPTED = {
    # CP2A.260705.006
    (
        "9b2fc0a9f3c28f3b611c6983e7ba181393dd6f2ae54310e2599cb955988ebc2b",
        "58d7f885e7533a328268f0de47ef9eb9995cdfa6b317d755b57973d4f5dfb71b",
    ),
    # CP4A.261105.040.A1 and CP4A.261205.008.B2
    (
        "3a6b16b719f2ff3ac9e13664d78bf36a377daf92516b4f717605615693498291",
        "6c2345646ec6177ed69544eabd9428491b49a609d845a037232ab47cb1f93d5a",
    ),
}

# cbd calls tar and a few other commands through the shell while it starts the modem.
PROGRAMS = ("system/bin/sh", "system/bin/toybox")
PROPERTIES = "build.prop"
# The networks' settings: rfsd hands them to the modem, and the radio software picks the SIM's from cfg.db.
CARRIERS = "firmware/carrierconfig"


def accepted(vendor):
    """Whether this image holds two programs that are known."""
    if not all(map(vendor.has, (BOOT, FILES))):
        return False
    return tuple(hashlib.sha256(vendor.read(f)).hexdigest() for f in (BOOT, FILES)) in ACCEPTED


def extract(vendor, system, runtime, staging):
    """Writes modem/: the tree that the programs see as their root. rime-modem-setup adds the links on the phone."""
    files = tpu.closure(vendor, system, (BOOT, FILES), PROGRAMS)
    files[f"vendor/{PROPERTIES}"] = vendor.read(PROPERTIES)
    files[f"system/{PROPERTIES}"] = system.read(f"system/{PROPERTIES}")
    files.update(tpu.runtime_files(runtime))
    root = staging / "modem"
    for path, data in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(data)
    for path in (f"vendor/{BOOT}", f"vendor/{FILES}", *PROGRAMS, f"{tpu.RUNTIME}/{tpu.LINKER}"):
        (root / path).chmod(0o755)
    vendor.copy_directory(CARRIERS, root / "vendor" / CARRIERS)
