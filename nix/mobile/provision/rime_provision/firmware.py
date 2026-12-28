"""Takes the 7a's firmware out of the owner's own Google factory image, and records what stock looks like."""

import json
import re
import shutil
import struct
import subprocess
import tempfile
import zipfile
from pathlib import Path

from . import avb, camera, tpu
from . import avb, modem, tpu
from .common import (
    Refused, is_count, is_digest, load_json, need_space, need_tool, new_directory, sha256_file,
)
from .device import BOOT_IMAGES, CODENAME, COMPATIBLE, FOOTER_REQUIRED

STOCK_FORMAT = "rime-mobile-stock"
ATH11K = "ath11k/WCN6855/hw2.1"
SPEAKERS = f"cirrus/cs35l41-dsp1-spk-prot-{CODENAME}"

# /vendor path -> path under kernel/, which is laid out like linux-firmware. The list and the checks below follow
# OmaMobile's extractor (MIT), which these names have been used with on a 7a.
FIRMWARE = {
    "firmware/aoc.bin": "aoc.bin",
    "firmware/cs40l26.wmfw": "cs40l26.wmfw",
    "firmware/cs40l26-calib.wmfw": "cs40l26-calib.wmfw",
    "firmware/cs40l26.bin": "cs40l26.bin",
    "firmware/cs40l26-svc.bin": "cs40l26-svc.bin",
    "firmware/cs40l26-dvl.bin": "cs40l26-dvl.bin",
    # The speakers' protection, and what it knows about each of the two. The "R-" one is the bottom speaker's.
    "firmware/cs35l41-dsp1-spk-prot.wmfw": f"{SPEAKERS}.wmfw",
    "firmware/cs35l41-dsp1-spk-prot.bin": f"{SPEAKERS}-top.bin",
    "firmware/R-cs35l41-dsp1-spk-prot.bin": f"{SPEAKERS}-bottom.bin",
    "firmware/amss20.bin": f"{ATH11K}/amss.bin",
    "firmware/m3.bin": f"{ATH11K}/m3.bin",
    "firmware/regdb.bin": f"{ATH11K}/regdb.bin",
    "firmware/bdwlan.elf": f"{ATH11K}/board-2.bin",
}
SENSORS = "etc/sensors/registry"


def _tool(*argv, cwd):
    done = subprocess.run(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if done.returncode != 0:
        raise Refused(f"{argv[0]} failed: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout.decode(errors="replace")


def _member(archive, pattern):
    """The one member whose base name matches. Member names are only ever compared, never used as paths."""
    found = [i for i in archive.infolist() if not i.is_dir() and re.fullmatch(pattern, i.filename.rsplit("/", 1)[-1])]
    if len(found) != 1:
        raise Refused(f"{archive.filename} has {len(found)} files matching {pattern}, expected one")
    return found[0]


def _unpack(archive, pattern, target):
    member = _member(archive, pattern)
    need_space(target.parent, member.file_size)
    # Reading to the end also checks the member's CRC.
    with archive.open(member) as source, open(target, "xb") as out:
        shutil.copyfileobj(source, out, 4 * 1024 * 1024)
    return target


def _magic(path, offset, length):
    with open(path, "rb") as file:
        file.seek(offset)
        return file.read(length)


class _Image:
    """Reads files out of a file system image without mounting it. `root` is where Android mounts it."""

    def __init__(self, image, root):
        self.root = root
        self.work = image.with_suffix(".files")
        self.work.mkdir()
        if _magic(image, 0, 4) == b"\x3a\xff\x26\xed":
            need_tool("simg2img")
            _tool("simg2img", image, "raw", cwd=self.work)
            image = self.work / "raw"
        self.image = image
        self.tree = None
        if _magic(image, 1080, 2) == b"\x53\xef":
            need_tool("debugfs")
        elif _magic(image, 1024, 4) == b"\xe2\xe1\xf5\xe0":
            need_tool("fsck.erofs")
            self.tree = self.work / "tree"
            _tool("fsck.erofs", "--extract=tree", "--no-preserve", image, cwd=self.work)
        else:
            raise Refused(f"the image of {root or '/'} is neither ext4 nor EROFS")

    def _in_tree(self, path):
        """The extracted file, refusing a link anywhere on the way: it could point at this computer's files."""
        current = self.tree
        for part in path.split("/"):
            current = current / part
            if current.is_symlink():
                raise Refused(f"{self.root}/{path} goes through a symbolic link")
        return current

    def _size(self, path):
        """The size of a regular file, or None if there is no such file."""
        if self.tree is not None:
            source = self._in_tree(path)
            return source.stat().st_size if source.is_file() else None
        info = _tool("debugfs", "-R", f"stat /{path}", self.image, cwd=self.work)
        size = re.search(r"\bSize: (\d+)", info)
        return int(size[1]) if size and re.search(r"\bType: regular\b", info) else None

    def has(self, path):
        return self._size(path) is not None

    def read(self, path):
        # debugfs exits 0 when a file is missing or short, so its size is asked for first and compared.
        size = self._size(path)
        if size is None:
            raise Refused(f"{self.root}/{path} is not in this factory image")
        if self.tree is not None:
            return self._in_tree(path).read_bytes()
        out = self.work / "dump"
        out.unlink(missing_ok=True)
        _tool("debugfs", "-R", f"dump /{path} dump", self.image, cwd=self.work)
        data = out.read_bytes() if out.is_file() else b""
        if len(data) != size:
            raise Refused(f"{self.root}/{path} could not be read whole")
        return data

    def copy_directory(self, path, target):
        """Copies one flat or nested directory of regular files."""
        if self.tree is not None:
            source = self._in_tree(path)
        else:
            parent = self.work / "rdump"
            shutil.rmtree(parent, ignore_errors=True)
            parent.mkdir()
            _tool("debugfs", "-R", f"rdump /{path} rdump", self.image, cwd=self.work)
            source = parent / path.rsplit("/", 1)[-1]
        files = [p for p in sorted(source.rglob("*")) if p.is_symlink() or not p.is_dir()] if source.is_dir() else []
        if not files:
            raise Refused(f"{self.root}/{path} is not in this factory image")
        for file in files:
            if file.is_symlink() or not file.is_file():
                raise Refused(f"{self.root}/{path} holds something that is not a regular file: {file.name}")
            destination = target / file.relative_to(source)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(file.read_bytes())


def _package(source, path, root, work, name):
    """The image inside one of Android's packages, which Android mounts at `root`."""
    package = work / f"{name}.apex"
    package.write_bytes(source.read(path))
    try:
        with zipfile.ZipFile(package) as archive:
            image = _unpack(archive, r"apex_payload\.img", work / f"{name}.img")
    except (zipfile.BadZipFile, NotImplementedError) as error:
        raise Refused(f"{source.root}/{path} is damaged: {error}") from None
    return _Image(image, root)


def _camera(vendor, staging, work):
    """Writes the cameras' settings. Returns why not, if this build's camera software is one that can't be read."""
    try:
        package = _package(vendor, camera.PACKAGE, "/apex/com.google.pixel.camera.hal", work, "camera-hal")
        files = camera.extract(package.read(camera.SOFTWARE), work)
    except Refused as error:
        return str(error)
    target = staging / camera.DIRECTORY
    target.mkdir(parents=True)
    for name, data in files.items():
        (target / name).write_bytes(data)
    return None


def _board_file(board):
    """Wraps the 7a's Wi-Fi board data in ath11k's board-2.bin container, under the name its driver looks up."""

    def element(kind, data):
        return struct.pack("<II", kind, len(data)) + data + bytes(-len(data) % 4)

    name = (
        "bus=pci,vendor=17cb,device=1103,subsystem-vendor=17cb,subsystem-device=0108,"
        f"qmi-chip-id=2,qmi-board-id=255,variant={COMPATIBLE}"
    )
    magic = b"QCA-ATH11K-BOARD\0"
    return magic + bytes(-len(magic) % 4) + element(0, element(0, name.encode()) + element(1, board))


def _check_firmware(source, data):
    name = source.rsplit("/", 1)[-1]
    good = bool(data)
    if name.endswith(".wmfw"):
        good = data[:4] == b"WMFW" and data[10:11] == b"\x04"
    elif name.startswith("cs40l26") or name.endswith("spk-prot.bin"):
        good = data[:4] == b"WMDR"
    elif name in ("amss20.bin", "m3.bin", "bdwlan.elf"):
        good = data[:4] == b"\x7fELF"
    if name == "cs40l26.wmfw":
        good = good and b"FIRMWARE_CS40L26" in data
    elif name == "cs35l41-dsp1-spk-prot.wmfw":
        good = good and b"FIRMWARE_HALO_CSPL" in data and b"CAL_CHECKSUM" in data
    elif name == "amss20.bin":
        good = good and b"QC_IMAGE_VERSION_STRING=WLAN.HSP." in data
    if not good:
        raise Refused(f"/vendor/{source} is not the kind of firmware the 7a uses")


def _properties(text):
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line and not line.startswith("#"))


def _require(info, key):
    values = re.findall(rf"^require {re.escape(key)}=(\S+)$", info, re.M)
    if len(values) != 1:
        raise Refused(f"android-info.txt names {len(values)} values for {key}, expected one")
    return values[0]


def extract(factory, directory, sha256=None):
    factory = Path(factory)
    if not factory.is_file():
        raise Refused(f"{factory} is not a file")
    digest = sha256_file(factory)
    # Google puts the first eight digits of the checksum in the file name.
    named = re.search(r"-factory-([0-9a-f]{8})\.zip$", factory.name)
    if sha256 is not None:
        if digest != sha256.lower():
            raise Refused(f"{factory.name} has SHA-256 {digest}, not {sha256}")
    elif named is None:
        raise Refused(f"{factory.name} has no checksum in its name: give Google's published one with --sha256")
    elif not digest.startswith(named[1]):
        raise Refused(f"{factory.name} is damaged: its SHA-256 is {digest}")

    with new_directory(directory) as staging, tempfile.TemporaryDirectory(dir=staging.parent, prefix=".unpack.") as tmp:
        work = Path(tmp)
        try:
            with zipfile.ZipFile(factory) as outer:
                _unpack(outer, rf"image-{CODENAME}-[^/]*\.zip", work / "image.zip")
            with zipfile.ZipFile(work / "image.zip") as inner:
                info = inner.read(_member(inner, r"android-info\.txt")).decode(errors="replace")
                if CODENAME not in _require(info, "board").split("|"):
                    raise Refused(f"this factory image is not for the Pixel 7a ({CODENAME})")
                rollback = {}
                for name in BOOT_IMAGES:
                    image = _unpack(inner, rf"{name}\.img", work / f"{name}.img")
                    index = avb.rollback_index(image)
                    image.unlink()
                    if index is None and name in FOOTER_REQUIRED:
                        raise Refused(f"stock {name}.img has no AVB footer, so its rollback index is unknown")
                    rollback[name] = index or 0
                _unpack(inner, r"vendor\.img", work / "vendor.img")
                _unpack(inner, r"system\.img", work / "system.img")
        except (zipfile.BadZipFile, NotImplementedError) as error:
            raise Refused(f"{factory.name} is damaged: {error}") from None
        (work / "image.zip").unlink()

        vendor = _Image(work / "vendor.img", "/vendor")
        properties = _properties(vendor.read("build.prop").decode(errors="replace"))
        if properties.get("ro.product.vendor.device") != CODENAME:
            raise Refused(f"the vendor image is for {properties.get('ro.product.vendor.device')!r}, not {CODENAME}")
        build = properties.get("ro.vendor.build.fingerprint")
        if not build:
            raise Refused("the vendor image names no build")

        for source, target in FIRMWARE.items():
            data = vendor.read(source)
            _check_firmware(source, data)
            if source == "firmware/bdwlan.elf":
                data = _board_file(data)
            path = staging / "kernel" / target
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        if len({(staging / f"kernel/{SPEAKERS}-{which}.bin").read_bytes() for which in ("top", "bottom")}) != 2:
            raise Refused("both speakers have the same tuning in this factory image")
        vendor.copy_directory(SENSORS, staging / "sensors/registry")
        taken = [part for part in (tpu, modem) if part.accepted(vendor)]
        if taken:
            system = _Image(work / "system.img", "")
            # Android's runtime package holds its C library and dynamic linker.
            runtime = _package(system, tpu.RUNTIME_APEX, f"/{tpu.RUNTIME}", work, "runtime")
            tpu.extract(vendor, system, runtime, staging)
        no_camera = _camera(vendor, staging, work)
            runtime = _runtime(system, work)
            for part in taken:
                part.extract(vendor, system, runtime, staging)

        stock = {
            "format": STOCK_FORMAT, "version": 1, "device": CODENAME, "build": build, "factory_sha256": digest,
            "bootloader": _require(info, "version-bootloader"), "baseband": _require(info, "version-baseband"),
            "rollback_index": rollback,
        }
        (staging / "stock.json").write_text(json.dumps(stock, indent=2) + "\n")
        files = sorted(p for p in staging.rglob("*") if p.is_file())
        (staging / "SHA256SUMS").write_text("".join(f"{sha256_file(p)}  {p.relative_to(staging)}\n" for p in files))
    print(f"{build}: {len(files)} files")
    if not with_tpu:
        print("The TPU's files are left out: Rime has not checked the versions in this build.")
    if no_camera:
        print(f"The cameras' settings are left out: {no_camera}.")
    for part, name in ((tpu, "TPU"), (modem, "modem")):
        if part not in taken:
            print(f"The {name}'s files are left out: Rime has not checked the versions in this build.")
    return stock


def load_stock(path):
    stock = load_json(path, ("build", "factory_sha256", "bootloader", "baseband", "rollback_index"), STOCK_FORMAT)
    index = stock["rollback_index"]
    if (
        not isinstance(index, dict) or set(index) != set(BOOT_IMAGES) or not all(map(is_count, index.values()))
        or not isinstance(stock["bootloader"], str) or not stock["bootloader"] or not is_digest(stock["factory_sha256"])
    ):
        raise Refused(f"{path} is malformed")
    return stock
