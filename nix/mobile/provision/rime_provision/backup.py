"""A read-only copy of the phone's partitions, taken over SSH from Linux running on the phone."""

import hashlib
import json
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .common import (
    SERIAL, Refused, is_count, is_digest, load_json, need_space, need_tool, new_directory, regular_file, sha256_file,
)
from .device import BACKUP_REQUIRED, BACKUP_SKIPPED, CODENAME, COMPATIBLE, MAY_CHANGE

FORMAT = "rime-mobile-backup"
MIB = 1024 * 1024
# One long stream over the phone's USB link can die partway, so partitions are read in pieces and each is retried.
CHUNK_MIB = 16
TRIES = 5

# Reads only. R is empty on a phone; the tests point it at a fake tree. Partitions come from sysfs by GPT name, and
# "busy" counts mounts (by device number, so an alias in /proc/mounts can't hide one) and device-mapper holders.
PROBE = r"""
R='@ROOT@'
printf 'compatible\t%s\n' "$(tr '\0' '\n' < "$R/proc/device-tree/compatible" | sed -n 1p)"
sed -n 's/^androidboot\.serialno[[:space:]]*=[[:space:]]*"\([^"]*\)".*$/serial\t\1/p' "$R/proc/bootconfig"
for sys in "$R"/sys/class/block/*; do
  name=$(sed -n 's/^PARTNAME=//p' "$sys/uevent")
  [ -n "$name" ] || continue
  node=${sys##*/}
  kind=other
  [ -b "$R/dev/$node" ] && kind=block
  [ -f "$R/dev/$node" ] && kind=file
  number=$(cat "$sys/dev")
  mounts=$(awk -v n="$number" '$3 == n { c++ } END { print c + 0 }' "$R/proc/self/mountinfo")
  holders=$(ls "$sys/holders" | wc -l)
  printf 'part\t%s\t%s\t%s\t%s\t%s\t%s\n' "$name" "$node" "$kind" "$(cat "$sys/ro")" "$(cat "$sys/size")" \
    "$((mounts + holders))"
done
echo end
"""


@dataclass(frozen=True)
class Partition:
    name: str
    node: str
    size: int


def _ssh_path(path):
    """A path as an ssh option's value: ssh splits it at spaces and expands % itself."""
    text = str(path)
    if '"' in text or "\\" in text or "\n" in text:
        raise Refused(f"ssh can't be given the path {text!r}")
    return '"' + text.replace("%", "%%") + '"'


class Phone:
    """Linux on the phone, over SSH. `root` and `kind` are for the tests' fake tree only."""

    def __init__(self, host, identity=None, known_hosts=None, root="", kind="block"):
        self.host, self.root, self.kind = host, root, kind
        self.options = []
        if identity is not None:
            path = Path(identity).absolute()
            if not path.is_file():
                raise Refused(f"there is no SSH key at {path}")
            self.options += ["-o", f"IdentityFile={_ssh_path(path)}", "-o", "IdentitiesOnly=yes"]
        if known_hosts is not None:
            # The rescue makes a new host key at every boot. accept-new records the first one in this file and
            # still refuses a different one, so a file per boot keeps the check for the length of that boot.
            path = Path(known_hosts).absolute()
            if not path.parent.is_dir():
                raise Refused(f"{path.parent} is not a directory")
            self.options += [
                "-o", f"UserKnownHostsFile={_ssh_path(path)}", "-o", "GlobalKnownHostsFile=/dev/null",
                "-o", "StrictHostKeyChecking=accept-new",
            ]
        self._control = None

    def command(self, script):
        if self._control is None:
            need_tool("ssh")
            self._control = tempfile.TemporaryDirectory(prefix="rime-ssh-")
        return [
            "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=5",
            "-o", "ControlMaster=auto", "-o", "ControlPersist=20", "-o", f"ControlPath={self._control.name}/%C",
            *self.options, "--", self.host, script,
        ]

    def run(self, script, data=b""):
        done = subprocess.run(self.command(script), input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if done.returncode != 0:
            raise OSError(done.stderr.decode(errors="replace").strip() or f"exit status {done.returncode}")
        return done.stdout

    def survey(self):
        """PROBE's rows, once the phone has shown that it is a 7a."""
        try:
            lines = self.run(PROBE.replace("@ROOT@", self.root)).decode(errors="replace").splitlines()
        except OSError as error:
            raise Refused(f"cannot read the phone's partitions over SSH: {error}") from None
        if not lines or lines[-1] != "end":
            raise Refused("the phone's partition list was cut short")
        rows = [line.split("\t") for line in lines[:-1]]
        compatible = [row[1] for row in rows if row[0] == "compatible"]
        if compatible != [COMPATIBLE]:
            raise Refused(f"the phone says it is {compatible}, not {COMPATIBLE}")
        return rows

    def probe(self):
        """The phone's serial (None if it does not say) and every partition a backup covers."""
        rows = self.survey()
        serials = {row[1] for row in rows if row[0] == "serial"}
        if len(serials) > 1:
            raise Refused("the phone reports two serial numbers")
        found, problems = [], []
        for row in rows:
            if row[0] != "part":
                continue
            _, name, node, kind, read_only, sectors, busy = row
            if name in BACKUP_SKIPPED:
                continue
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or not re.fullmatch(r"[a-z0-9]+", node):
                problems.append(f"{name!r} on {node!r}: unexpected name")
            elif kind != self.kind:
                problems.append(f"{name}: /dev/{node} is not a block device")
            elif read_only != "1":
                problems.append(f"{name}: /dev/{node} is writable")
            elif busy != "0":
                problems.append(f"{name}: /dev/{node} is mounted or in use")
            elif not re.fullmatch(r"[1-9][0-9]*", sectors):
                problems.append(f"{name}: /dev/{node} has no size")
            else:
                found.append(Partition(name, node, int(sectors) * 512))
        names = [p.name for p in found]
        for name in sorted(BACKUP_REQUIRED):
            if names.count(name) != 1 and not any(p.startswith(f"{name}:") for p in problems):
                problems.append(f"{name}: found {names.count(name)} times, expected once")
        if problems:
            raise Refused("the phone is not safe to copy: " + "; ".join(problems))
        return (serials.pop() if serials else None), sorted(found, key=lambda p: (p.name, p.node))

    def retry(self, what, attempt):
        for tries_left in reversed(range(TRIES)):
            try:
                return attempt()
            except OSError as error:
                if not tries_left:
                    raise Refused(f"{what} failed {TRIES} times: {error}") from None
                time.sleep(1)

    def read_chunk(self, partition, offset):
        want = min(CHUNK_MIB * MIB, partition.size - offset)

        def attempt():
            data = self.run(
                f"dd if='{self.root}/dev/{partition.node}' bs={MIB} skip={offset // MIB} count={CHUNK_MIB} "
                "iflag=fullblock status=none"
            )
            if len(data) != want:
                raise OSError(f"got {len(data)} bytes of {want}")
            return data

        return self.retry(f"reading {partition.name} at {offset}", attempt)

    def digest(self, partition):
        def attempt():
            value = self.run(f"sha256sum < '{self.root}/dev/{partition.node}'").decode(errors="replace").split(" ")[0]
            if not is_digest(value):
                raise OSError("no checksum came back")
            return value

        return self.retry(f"reading {partition.name}'s checksum", attempt)


def file_name(partition, partitions):
    """NAME.img, or NAME.NODE.img where two storage units have a partition of the same name."""
    same = sum(p.name == partition.name for p in partitions)
    return f"{partition.name}.img" if same == 1 else f"{partition.name}.{partition.node}.img"


def take(phone, directory, serial=None):
    reported, partitions = phone.probe()
    if serial is not None and not SERIAL.fullmatch(serial):
        raise Refused(f"{serial!r} is not a serial number")
    if reported is None and serial is None:
        raise Refused("the phone does not report its serial number: give the one fastboot shows with --serial")
    if None not in (reported, serial) and reported != serial:
        raise Refused(f"the phone's serial number is {reported}, not {serial}")
    if reported is not None and not SERIAL.fullmatch(reported):
        raise Refused(f"the phone reports an unusable serial number {reported!r}")

    total = sum(p.size for p in partitions)
    print(f"Copying {len(partitions)} partitions, {total >> 20} MiB")
    with new_directory(directory) as staging:
        need_space(staging, total)
        entries = []
        for partition in partitions:
            name = file_name(partition, partitions)
            digest = hashlib.sha256()
            with open(staging / name, "xb") as out:
                (staging / name).chmod(0o600)
                for offset in range(0, partition.size, CHUNK_MIB * MIB):
                    data = phone.read_chunk(partition, offset)
                    digest.update(data)
                    out.write(data)
            if phone.digest(partition) != digest.hexdigest():
                raise Refused(f"{partition.name} read back differently from the phone; nothing was kept")
            print(f"  {partition.name}: {partition.size} bytes, matches the phone", flush=True)
            entries.append(
                {"partition": partition.name, "file": name, "size": partition.size, "sha256": digest.hexdigest()}
            )
        if phone.probe() != (reported, partitions):
            raise Refused("the phone's partitions changed during the copy; nothing was kept")
        manifest = {
            "format": FORMAT, "version": 1, "device": CODENAME, "serial": reported or serial,
            "taken": datetime.now(timezone.utc).isoformat(timespec="seconds"), "partitions": entries,
        }
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        (staging / "SHA256SUMS").write_text("".join(f"{e['sha256']}  {e['file']}\n" for e in entries))
        for name in ("manifest.json", "SHA256SUMS"):
            (staging / name).chmod(0o600)
        # Read back from this computer's disk, not from memory.
        verify(staging)


def verify(directory):
    """Checks a backup against its own manifest and returns the manifest."""
    directory = Path(directory)
    manifest = load_json(directory / "manifest.json", ("serial", "taken", "partitions"), FORMAT)
    entries = manifest["partitions"]
    if not isinstance(manifest["serial"], str) or not SERIAL.fullmatch(manifest["serial"]):
        raise Refused(f"{directory} names no phone")
    if not isinstance(entries, list) or not all(
        isinstance(e, dict) and set(e) == {"partition", "file", "size", "sha256"}
        and isinstance(e["partition"], str) and isinstance(e["file"], str)
        and re.fullmatch(r"[A-Za-z0-9_.-]+\.img", e["file"]) and is_count(e["size"]) and is_digest(e["sha256"])
        for e in entries
    ):
        raise Refused(f"{directory}'s manifest is malformed")
    names = [e["partition"] for e in entries]
    missing = sorted(name for name in BACKUP_REQUIRED if names.count(name) != 1)
    if missing:
        raise Refused(f"{directory} does not hold exactly one copy of: {', '.join(missing)}")
    for entry in entries:
        path = directory / entry["file"]
        if not regular_file(path) or path.stat().st_size != entry["size"] or sha256_file(path) != entry["sha256"]:
            raise Refused(f"{path} is missing or damaged: this backup can't be relied on")
    return manifest


def compare(phone, directory):
    """Compares the phone with a backup. True if nothing changed that should not have."""
    manifest = verify(directory)
    reported, partitions = phone.probe()
    if reported is not None and reported != manifest["serial"]:
        raise Refused(f"the backup is of phone {manifest['serial']}, and this is {reported}")
    saved = {e["file"]: e for e in manifest["partitions"]}
    current = {file_name(p, partitions): p for p in partitions}
    same = True
    for name in sorted(saved.keys() | current.keys()):
        if name not in saved or name not in current:
            print(f"  {name}: only {'on the phone' if name in current else 'in the backup'}")
            same = False
        elif phone.digest(current[name]) == saved[name]["sha256"]:
            print(f"  {name}: same")
        elif current[name].name in MAY_CHANGE:
            print(f"  {name}: different, which is normal for this one")
        else:
            print(f"  {name}: DIFFERENT")
            same = False
    return same
