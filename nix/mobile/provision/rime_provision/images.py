"""The image set nix/mobile/images builds: one directory, manifest.json and six images, nothing else."""

import re
from dataclasses import dataclass
from pathlib import Path

from . import avb
from .common import Refused, is_count, is_digest, load_json, regular_file, sha256_file
from .device import BOOT_IMAGES, FOOTER_REQUIRED

FORMAT = "rime-mobile-images"
FILES = {**{f"{name}_b": f"{name}.img" for name in BOOT_IMAGES}, "userdata": "rootfs.img"}
MAGIC = {
    "boot_b": b"ANDROID!",
    "init_boot_b": b"ANDROID!",
    "vendor_boot_b": b"VNDRBOOT",
    "vendor_kernel_boot_b": b"VNDRBOOT",
    "dtbo_b": b"\xd7\xb7\xab\x1e",
}
ROOT_LABEL = b"rime-root"


@dataclass(frozen=True)
class Image:
    partition: str
    path: Path
    size: int
    sha256: str

    def check_unchanged(self):
        if not regular_file(self.path) or self.path.stat().st_size != self.size or sha256_file(self.path) != self.sha256:
            raise Refused(f"{self.path} does not match its manifest entry")


def _check_kind(image):
    with open(image.path, "rb") as file:
        if image.partition == "userdata":
            file.seek(1024)
            superblock = file.read(1024)
            if superblock[0x38:0x3A] != b"\x53\xef" or superblock[0x78:0x88].rstrip(b"\0") != ROOT_LABEL:
                raise Refused(f"{image.path} is not an ext4 image labelled {ROOT_LABEL.decode()}")
        elif not file.read(8).startswith(MAGIC[image.partition]):
            raise Refused(f"{image.path} is not a {image.partition.removesuffix('_b')} image")


def load_set(directory, stock_rollback):
    """The verified images by partition. `stock_rollback` is stock.json's map from image name to rollback index."""
    directory = Path(directory).absolute()
    manifest = load_json(
        directory / "manifest.json", ("slot", "rollback_index", "source_revision", "images"), FORMAT
    )
    if manifest["slot"] != "b":
        raise Refused(f"the image set is for slot {manifest['slot']!r}: only slot b may be written")
    if not re.fullmatch(r"[0-9a-f]{40}", str(manifest["source_revision"])):
        raise Refused("the image set names no source revision")
    entries = manifest["images"]
    if not isinstance(entries, list) or not all(
        isinstance(e, dict) and set(e) == {"partition", "file", "size", "sha256"} for e in entries
    ):
        raise Refused("the image set's entries are not partition, file, size and sha256")
    named = [e["partition"] for e in entries]
    for name in named:
        if name not in FILES:
            raise Refused(f"the image set names the partition {name!r}, which is not on the allowlist")
    if sorted(named) != sorted(FILES):
        raise Refused("the image set must name each of its six partitions exactly once")
    present = {p.name for p in directory.iterdir()}
    if present != {"manifest.json", *FILES.values()}:
        raise Refused(f"unexpected or missing files in {directory}: {sorted(present ^ {'manifest.json', *FILES.values()})}")

    images = {}
    for entry in entries:
        partition = entry["partition"]
        if entry["file"] != FILES[partition] or not is_count(entry["size"]) or not is_digest(entry["sha256"]):
            raise Refused(f"the image set's entry for {partition} is malformed")
        image = Image(partition, directory / entry["file"], entry["size"], entry["sha256"])
        image.check_unchanged()
        _check_kind(image)
        images[partition] = image

    highest = 0
    for name in BOOT_IMAGES:
        index = avb.rollback_index(images[f"{name}_b"].path)
        if index is None:
            if name in FOOTER_REQUIRED:
                raise Refused(f"{name}.img has no AVB footer: this phone's bootloader would not start it")
            continue
        if index > stock_rollback.get(name, 0):
            raise Refused(
                f"{name}.img has rollback index {index}, above stock's {stock_rollback.get(name, 0)}: "
                "the bootloader could then refuse stock Android for good"
            )
        highest = max(highest, index)
    if manifest["rollback_index"] != highest or type(manifest["rollback_index"]) is not int:
        raise Refused(f"the manifest says rollback index {manifest['rollback_index']!r}, the images say {highest}")
    return images
