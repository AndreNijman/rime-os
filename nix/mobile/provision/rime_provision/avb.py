"""Android Verified Boot footers: only as much as the rollback check needs."""

import os
import struct

from .common import Refused

FOOTER = struct.Struct(">4sIIQQQ28x")
HEADER_SIZE = 256
ROLLBACK_INDEX_OFFSET = 112


def rollback_index(path):
    """The rollback index in an image's AVB footer, or None if the image has no footer."""
    size = os.path.getsize(path)
    if size < FOOTER.size:
        return None
    with open(path, "rb") as file:
        file.seek(size - FOOTER.size)
        magic, _major, _minor, original, offset, length = FOOTER.unpack(file.read(FOOTER.size))
        if magic != b"AVBf":
            return None
        if original > offset or length < HEADER_SIZE or offset + length > size - FOOTER.size:
            raise Refused(f"{path} has a damaged AVB footer")
        file.seek(offset)
        header = file.read(HEADER_SIZE)
    if header[:4] != b"AVB0":
        raise Refused(f"{path} has an AVB footer that points at no vbmeta header")
    return struct.unpack_from(">Q", header, ROLLBACK_INDEX_OFFSET)[0]
