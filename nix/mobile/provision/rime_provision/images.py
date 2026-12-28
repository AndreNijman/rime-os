"""The image set nix/mobile/images builds. What a good set is, its own checker says (rime_mobile_images.check_set).

What stays here is what must hold even if that checker is wrong: the allowlist, the rollback comparison, and hashing
each image again just before it is sent.
"""

from dataclasses import dataclass
from pathlib import Path

import rime_mobile_images

from . import avb
from .common import Refused, regular_file, sha256_file
from .device import BOOT_IMAGES, WRITABLE

FILES = {**{f"{name}_b": f"{name}.img" for name in BOOT_IMAGES}, "userdata": "rootfs.img"}
# The descriptor beside the checker, by path: its own default would follow an environment variable.
DESCRIPTOR = rime_mobile_images.load_device(Path(rime_mobile_images.__file__).with_name("lynx.json"))


@dataclass(frozen=True)
class Image:
    partition: str
    path: Path
    size: int
    sha256: str

    def check_unchanged(self):
        if not regular_file(self.path) or self.path.stat().st_size != self.size or sha256_file(self.path) != self.sha256:
            raise Refused(f"{self.path} does not match its manifest entry")


def load_set(directory, stock_rollback):
    """The verified images by partition. `stock_rollback` is stock.json's map from image name to rollback index."""
    directory = Path(directory).absolute()
    try:
        manifest = rime_mobile_images.check_set(str(directory), stock_rollback=stock_rollback, device=DESCRIPTOR)
    except (rime_mobile_images.ImageSetError, OSError) as error:
        raise Refused(f"{directory} can't be flashed: {error}") from None

    found = {}
    for entry in manifest["images"]:
        partition = entry["partition"]
        if partition not in WRITABLE or entry["file"] != FILES[partition]:
            raise Refused(f"the image set writes {entry['file']!r} to {partition!r}, which is not on the allowlist")
        found[partition] = Image(partition, directory / entry["file"], entry["size"], entry["sha256"])
    if found.keys() != WRITABLE or len(manifest["images"]) != len(WRITABLE):
        raise Refused("the image set must write each of its six partitions exactly once")

    for name in BOOT_IMAGES:
        index = avb.rollback_index(found[f"{name}_b"].path) or 0
        if index > stock_rollback.get(name, 0):
            raise Refused(
                f"{name}.img has rollback index {index}, above stock's {stock_rollback.get(name, 0)}: "
                "the bootloader could then refuse stock Android for good"
            )
    return found
