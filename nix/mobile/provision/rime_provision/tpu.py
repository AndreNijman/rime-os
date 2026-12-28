"""Takes the TPU's firmware and the Android programs that drive it out of the 7a's own vendor and system images."""

import hashlib
import re
import struct

from .common import Refused

UTIL = "lib64/libedgetpu_util.so"
COMPILER = "lib64/libedgetpu_tflite_compiler.so"
KERNEL_FIRMWARE = "firmware/google/edgetpu-janeiro.fw"

# The firmware, runtime and compiler that go together, by SHA-256. Hashes and not build names, because Google ships the
# same three files in several builds and on the Pixel 7 Pro, where they have been shown to work (../tpu/README.md).
ACCEPTED = {
    # CP2A.260705.006
    (
        "52c1cccdf0e243d12fbc9f3b3911fe9c780a11d9a5bfda61744c7c3fdaded7c3",
        "90908694f78f8b876f92a48ba5a621f6606b1779566a6880242b130afc5af245",
        "a302ab50ea03acc3ad9f7df624360669537c8bcf188bf186abe48cf3c5521c2f",
    ),
    # CP4A.261105.040.A1 and CP4A.261205.008.B2
    (
        "38cd904a1ee22e0b23aa490831462745af29254677b88e09d1f8fc0aefc3774e",
        "1403649b848b6ac43159469e66dc7ae7e26757ccf3b47c49818cda9e13234c6c",
        "3b12d70598cb4e1dd6e9d555845c3569ab9856d002b23682ab6f056c4df6f80c",
    ),
}

# What to start from. Everything these are linked to is found from the files themselves. The list follows OmaMobile's
# extractor (MIT): the last three vendor libraries are loaded by name at run time, and the runtime waits for ever
# without a service manager, which answers from the vintf manifests.
VENDOR = (
    UTIL, COMPILER, "lib64/libmetrics_logger.so", "lib64/android.frameworks.stats-V2-ndk.so",
    "lib64/com.google.edgetpu_app_service-V3-ndk.so",
)
SERVICE_MANAGER = "system/bin/servicemanager"
SYSTEM = (SERVICE_MANAGER, "system/lib64/libbinder_ndk.so", "system/lib64/liblog.so")
RUNTIME_APEX = "system/apex/com.android.runtime.apex"
RUNTIME = "apex/com.android.runtime"
LINKER = "bin/linker64"
# Android's C library. /system/lib64 only has links to it.
BIONIC = ("libc.so", "libm.so", "libdl.so", "libdl_android.so")


def needed(data, name):
    """The libraries that a 64-bit ELF file is linked to."""
    try:
        if data[:6] != b"\x7fELF\x02\x01":
            raise ValueError
        (table,), (size, count) = struct.unpack_from("<Q", data, 32), struct.unpack_from("<HH", data, 54)
        segments = [struct.unpack_from("<IIQQQQ", data, table + i * size) for i in range(count)]
        entries = []
        for kind, _, offset, _, _, length in segments:
            if kind == 2:  # PT_DYNAMIC
                entries += struct.iter_unpack("<QQ", data[offset : offset + length // 16 * 16])
        if (0, 0) in entries:
            entries = entries[: entries.index((0, 0))]
        names = [value for tag, value in entries if tag == 1]  # DT_NEEDED
        if not names:
            return []
        address = next(value for tag, value in entries if tag == 5)  # DT_STRTAB
        strings = next(
            offset + address - start for kind, _, offset, start, _, length in segments
            if kind == 1 and start <= address < start + length  # PT_LOAD
        )
        found = [data[strings + n : data.index(b"\0", strings + n)].decode("ascii") for n in names]
    except (struct.error, ValueError, StopIteration):
        raise Refused(f"{name} is not a sound 64-bit program or library") from None
    for library in found:
        # These become paths, here and in debugfs commands.
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@+-]*", library):
            raise Refused(f"{name} needs a library with an unexpected name: {library!r}")
    return found


def accepted(vendor):
    """Whether this image holds a firmware, runtime and compiler that are known to work together."""
    files = (KERNEL_FIRMWARE, UTIL, COMPILER)
    if not all(map(vendor.has, files)):
        return False
    return tuple(hashlib.sha256(vendor.read(f)).hexdigest() for f in files) in ACCEPTED


def closure(vendor, system, vendor_paths, system_paths):
    """These programs and libraries and all they are linked to, as path in the tree -> content, Android's C library aside."""
    files = {}
    todo = [("vendor", path) for path in vendor_paths] + [("system", path) for path in system_paths]
    while todo:
        partition, path = todo.pop()
        target = path if partition == "system" else f"vendor/{path}"
        if target in files:
            continue
        files[target] = (system if partition == "system" else vendor).read(path)
        for library in needed(files[target], f"/{target}"):
            if library in BIONIC:
                continue
            places = [("vendor", f"lib64/{library}"), ("system", f"system/lib64/{library}")]
            if partition == "system":
                places.reverse()
            for place in places:
                if (system if place[0] == "system" else vendor).has(place[1]):
                    todo.append(place)
                    break
            else:
                raise Refused(f"/{target} needs {library}, which is not in this factory image")
    return files


def runtime_files(runtime):
    """Android's C library and the program that loads it, as path in the tree -> content."""
    return {f"{RUNTIME}/{path}": runtime.read(path) for path in (LINKER, *(f"lib64/bionic/{name}" for name in BIONIC))}


def extract(vendor, system, runtime, staging):
    """Writes the kernel's copy of the firmware, and tpu/: the tree that the programs see as their root."""
    firmware = vendor.read(KERNEL_FIRMWARE)
    files = closure(vendor, system, VENDOR, SYSTEM)
    files[f"vendor/{KERNEL_FIRMWARE}"] = firmware
    files.update(runtime_files(runtime))
    root = staging / "tpu"
    targets = {root / path: data for path, data in files.items()}
    targets[staging / "kernel/google/edgetpu-janeiro.fw"] = firmware
    for path, data in targets.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    for path in (SERVICE_MANAGER, f"{RUNTIME}/{LINKER}"):
        (root / path).chmod(0o755)
    vendor.copy_directory("etc/vintf", root / "vendor/etc/vintf")
    system.copy_directory("system/etc/vintf", root / "system/etc/vintf")
