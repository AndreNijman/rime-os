"""Shared helpers. Every check in this package fails by raising Refused with one line for the owner."""

import contextlib
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

HEX64 = re.compile(r"[0-9a-f]{64}")
SERIAL = re.compile(r"[A-Za-z0-9]{4,64}")
READ_SIZE = 4 * 1024 * 1024


class Refused(Exception):
    """A safety check failed, or something needed to decide it is missing."""


def sha256_file(path):
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _no_duplicates(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("a key appears twice")
    return result


def load_json(path, keys, form):
    """A JSON object with exactly these keys, of format `form` version 1, for this device."""
    from .device import CODENAME

    try:
        data = json.loads(Path(path).read_text("utf-8"), object_pairs_hook=_no_duplicates)
    except (OSError, ValueError) as error:
        raise Refused(f"cannot read {path}: {error}") from None
    if not isinstance(data, dict) or set(data) != set(keys) | {"format", "version", "device"}:
        raise Refused(f"{path} does not have exactly the expected keys")
    if data["format"] != form or type(data["version"]) is not int or data["version"] != 1:
        raise Refused(f"{path} is not a {form} version 1 file")
    if data["device"] != CODENAME:
        raise Refused(f"{path} is for {data['device']!r}, not {CODENAME}")
    return data


def is_count(value):
    return type(value) is int and value >= 0


def is_digest(value):
    return isinstance(value, str) and HEX64.fullmatch(value) is not None


def regular_file(path):
    """The path itself is a regular file, not a link to one."""
    path = Path(path)
    return path.is_file() and not path.is_symlink()


def need_tool(name):
    if shutil.which(name) is None:
        raise Refused(f"{name} is not on PATH")


@contextlib.contextmanager
def new_directory(path):
    """Yields a private staging directory that becomes `path` only if the block succeeds.

    `path` must not exist: neither tool ever replaces an earlier backup or extraction. It must also be outside any
    git work tree, because a backup holds the phone's IMEI and the firmware is Google's.
    """
    path = Path(os.path.abspath(path))
    if path.exists() or path.is_symlink():
        raise Refused(f"{path} already exists: give a new directory")
    for parent in path.resolve().parents:
        if (parent / ".git").exists():
            raise Refused(f"{path} is inside the git work tree {parent}: these files must never be committed")
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{path.name}.", dir=path.parent))
    try:
        yield staging
        os.sync()
        staging.rename(path)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def need_space(directory, size):
    free = shutil.disk_usage(directory).free
    # Room to spare for the metadata and the file system's own overhead.
    if free < size + 256 * 1024 * 1024:
        raise Refused(f"{directory} has {free >> 20} MiB free and this needs {(size >> 20) + 256} MiB")
