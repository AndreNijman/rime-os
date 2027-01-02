#!/usr/bin/env python3
"""rime-migrate: the bridge from a bootc Rime OS machine to Rime OS on NixOS (PLAN.md D1, D2, D3).

  check [--explain] [--json] [--backup DIR] [--payload DIR] [--disk DEV ...]
      Writes nothing. Names the machine's boot topology (A-F, PLAN.md D1 / out/understand-boot.md), the data and
      metadata space start needs against what the root btrfs has (H9, space_plan; --explain says what divergence after
      the move costs), the home size (the backup's), the backup destination, the signer the old system trusts (X3),
      the boot chain it read (every grub.cfg by shape) and every reason the machine is refused, by name. --disk DEV
      probes an unbooted disk read-only instead of the running system (every mount read-only, btrfs with
      rescue=nologreplay, ext4 with noload; a LUKS root is read only when its mapping is already open).
      --explain --payload DIR also verifies the payload's signature and prints the left-behind report the /etc
      carry WOULD write (rime-hostlayer carry --plan, the payload's own copy, run by this system's python): what
      will not come over is shown BEFORE start, never only after.
  repair-e [--confirm]
      Topology E only (a failed boot-v2 trial, katana): lists the trial's leftovers on Rime's own ESP (\\EFI\\systemd\\,
      \\EFI\\Linux\\, \\loader\\), its NVRAM entry and its /composefs and /state in the btrfs top level. With
      --confirm the ESP files and the NVRAM entry are archived under /var/lib/rime/boot-migrate/archive-*/ and
      deleted (the entry through efivarfs), and /composefs and /state are MOVED into that archive (a rename inside
      the same btrfs: nothing is deleted, nothing is copied). Never a Windows ESP, never BootOrder, never the entry
      that booted the machine, never the phase file.
  key-export --to DIR
      The machine's keys, off the disk: the LUKS2 header (luksHeaderBackup, read back with luksDump) and the rime
      backup keys and recipients (/var/lib/rime-backup/{keys,recipients}). start runs it into its backup.
  start [--backup DIR] --payload DIR --yes
      Topologies A and E only. The payload's signature, old side masked, a read-only @pre-nixos snapshot (the restore
      point: it holds the old system and home as they were, and is restore-tested), new subvolumes @nixos (/), @nix (/nix), @home (/var/home, a reflink
      copy), the payload's closure installed and registered, the /etc carry (rime-hostlayer carry), [boot] in
      host.toml (layout custom-cfg, and the /boot partition when /boot is one), the first activation, and the boot
      entry through the Rime boot hook in custom.cfg. The ostree entries stay; nothing is written to any ESP or NVRAM.
      The fsck containment gate (H8) runs before and after, and a failure removes what the bridge made.
      Needs no space beyond the disk itself: --backup DIR is OPTIONAL, an extra copy off the disk (home restore-tested,
      key-export) taken first, for anyone who wants one. Without it the restore point is @pre-nixos, which does not
      survive the disk failing and which `rime migrate finish` deletes.
  undo [--yes]
      Takes back a FINISHED move while the old system is still there (booted from its ostree entry, before
      `rime migrate finish`): the NixOS entry out of GRUB (custom.cfg's rime-boot block, rime-nixos.cfg, <boot>/rime/nixos),
      @nixos, @nix, @home (with every subvolume nested in them) and last @pre-nixos deleted, the label back, the old
      side unmasked and its update timers started, and the record marked rolled back (so `rime update` and a new
      `start` work again). Refused by name when NixOS reached multi-user.target (good-boots.json), when anything in
      @home changed after the move finished (its home could hold work the old one does not), when finish ran, or when
      one of those subvolumes is mounted. Without --yes it says what it would do and changes nothing (the top level
      mounted read-only). The old system and its home are never touched.

  recover
      A start that stopped without finishing or rolling itself back (the power went, the process was killed): on the
      booted bootc system, removes what that start made, as its own rollback would have, and records it rolled back,
      so `rime update` and a new start work again. Only when the start never wrote the NixOS boot entry (custom.cfg's
      rime-boot block, rime-nixos.cfg): a start that did is past its commit point and is refused by name (`committed`),
      nothing removed. With no such record it changes nothing. rime-migrate-recover.service runs it at every boot of
      the bootc system.

Exit codes: 0 ok, 2 usage, 3 refused (by name: "REFUSED [name] ..."), 10 failed.
Never runs bootctl, grub2-install or efibootmgr, and never uses NIXOS_LUSTRATE.
"""
import argparse
import contextlib
import base64
import datetime
import errno
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid

PROG = "rime-migrate"
EXIT_OK, EXIT_USAGE, EXIT_REFUSED, EXIT_FAILED = 0, 2, 3, 10
GB = 10**9

# A11 disk floor as `rime update` is designed (docs/nixos/closure.md §6): one system installed, room for one mass
# rebuild (~10.5 GB unpacked) and boot. H9 (space_plan) adds the old store, if rewritten, to it as DATA, and checks the
# METADATA the reflink copy of home duplicates separately; home's data is shared, not charged (space_plan says why).
FLOOR_BYTES = int(os.environ.get("RIME_MIGRATE_FLOOR_BYTES", 19 * GB))
# H9's metadata estimate (space_plan): per name in home (inode item, inode ref, dir item + dir index, one file extent
# item, the extra extent back-reference, item headers, at leaf fill) and the margin over the larger of the two
# estimates. Both are checked against a real `cp -a --reflink=always` in bridge-refusals (docs/nixos/bridge.md H9).
ENTRY_META_BYTES = 1024
META_MARGIN = 1.25
RENAMED_SIGNER = "https://github.com/AndreNijman/rime-os/.github/workflows/build-image.yml@refs/heads/main"
SIGNER_OVERRIDE = "usr/share/rime-os/trust/expected-signer"
STATE = "/var/lib/rime/nixos-bridge"
RUN_DIR = "/run/rime-migrate"  # start's mount points (tests point it at a temporary directory)
BOOT_MIGRATE_DIRS = ("var/lib/rime/boot-migrate", "var/lib/apex/boot-migrate")
ESP_TYPE = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
EFI_GLOBAL = "8be4df61-93ca-11d2-aa0d-00e098032b8c"
# Fixed paths, never from the environment: what check reads here decides whether a Secure Boot machine is refused
# (the tests set the module attributes)
EFIVARS = "/sys/firmware/efi/efivars"
ACCEPTED = ("A", "E")
SUBVOLS = ("@nixos", "@nix", "@home")
ROOT_LABEL = "rime-root"
OLD_LABELS = ("rime-root", "apex-root")
# Old-side units masked at start (D2): the update timer, the store compactor, bootupd's own update, boot-v2.
MASK_UNITS = ("rime-update-check.timer", "rime-update-check.service", "rime-store-compact.timer",
              "rime-store-compact.service", "bootloader-update.service", "rime-boot-migrate-confirm.service")
OLD_SIDE_TIMERS = ("rime-update-check.timer", "rime-store-compact.timer")
SYSTEMD_ETC = "/etc/systemd/system"
WAIT_UNITS = ("rime-store-compact.service", "rime-migrate-from-apex.service")
TRIAL_LEFTOVERS = ("EFI/systemd", "EFI/Linux", "loader")
# The trial's trees in the btrfs top level (rime-boot-migrate's composefs repository and its deployment state).
TRIAL_TOP = ("composefs", "state")
# A /boot partition the bridge hands to NixOS: ext4, what the installer's LUKS layout makes (label rime-boot).
BOOT_PART_FSTYPES = ("ext4",)
# rime backup's key store (rimed/rime-backup-core/src/keys.rs SYSTEM_ROOT): keys/<uid>.key, recipients/<uid>.pub.
BACKUP_KEYS_ROOT = "/var/lib/rime-backup"
# The system's Flatpak apps and runtimes, relative to the old /var (start reflink-copies them into the new system:
# NixOS's /var/lib/flatpak is its own, so without the copy every system Flatpak was gone after the move).
FLATPAK_REL = "lib/flatpak"
# D1/D3: the rest of the old /var that holds the owner's data, reflink-copied into the new system the way Flatpak is
# (same paths on NixOS). Everything else in the old /var/lib is listed in the carry report as left behind, by name:
# it stays on the old system until `rime migrate finish` deletes it, and nothing goes without a line saying so.
VAR_CARRY = (
    ("lib/containers", "rootful podman images, containers and volumes"),
    ("lib/libvirt", "libvirt virtual machines and their disk images"),
    ("lib/rime-secretd", "credentials kept by rime-secretd"),
    ("lib/fprint", "fingerprint enrolments"),
    ("lib/rime-backup", "`rime backup` keys and settings"),
    # The bootc Secure Boot helper's stamp: without it the NixOS boot hook, which cannot reach the ESP, cannot tell
    # the certificate there is current and warns on every update.
    ("lib/rime/secureboot-key", "the record of the Secure Boot certificate on the ESP"),
)
# The old system's own bookkeeping, which NixOS keeps its own of: reported as such, never as data.
VAR_OLD_SYSTEM = ("alternatives", "authselect", "dnf", "rpm", "rpm-state", "selinux", "systemd", "os-prober",
                  "logrotate", "plymouth", "sss", "tpm2-tss", "unbound", "chrony", "geoclue", "colord", "upower",
                  "NetworkManager", "polkit-1", "gssproxy", "nfs", "rpcbind", "dbus", "private", "misc", "boltd",
                  "fwupd")
# Carried by other steps of the move: Flatpak (carry_flatpak), Bluetooth pairings (rime-hostlayer).
VAR_CARRIED_ELSEWHERE = {"flatpak": "carried with the system Flatpak apps", "bluetooth": "pairings carried by "
                         "rime-hostlayer"}
# /var/lib/rime: the move writes host.toml and carries boot-migrate; pkg is the `rime install` list (named below);
# the bridge's and the automatic move's own records stay with the old system.
RIME_VAR_OWN = ("boot-migrate", "pkg", "nixos-bridge", "nixos-move", "host.toml", "secureboot-key")
# Where the move reads the owner's data from the root btrfs (cp from the top level's var, the reflink copy of home):
# a separate filesystem mounted at or under any of them, or over one of them, holds files the move never sees (H4).
CARRIED_PATHS = ("/var/home", "/home", "/var/" + FLATPAK_REL) + tuple("/var/" + rel for rel, _ in VAR_CARRY)
# The block-device chains under the root the matrix covers: a btrfs partition, or LUKS2 on one (M8). Anything else
# (LVM, md RAID, bcache, a loop device, a multi-device btrfs) is refused before any write.
ROOT_CHAINS = (("part", "disk"), ("crypt", "part", "disk"))
POWER_SUPPLY = "/sys/class/power_supply"
BATTERY_FLOOR = 30   # percent: below it the move waits even on mains, so a charger pulled half way cannot end it
# The EFI directories Rime's own ESP holds (bootupd's BOOT and fedora, the move's rime); systemd and Linux are the
# failed boot-v2 trial's (topology E), which repair-e archives. Anything else is another operating system's.
ESP_OWN_DIRS = ("boot", "fedora", "rime")
# An operating system's boot loader in EFI/<dir>: shim, GRUB, systemd-boot, rEFInd, Windows Boot Manager. A firmware
# vendor's directory (BIOS update capsules, diagnostics, logs) holds none of these and is left alone.
OS_LOADER = re.compile(r"^(shim|grub|systemd-boot|refind|bootmgfw|bootmgr)[\w.-]*\.efi$", re.I)
VAR_REPORT_REL = "lib/rime/carry/var-report.txt"
# The payload's manifest is signed (docs/nixos/bridge.md "The payload is signed"). This program is the only verifier
# (the readiness release's `rime migrate`, rimed/rime/src/nixos_bridge.rs, execs it with no check of its own); the
# format is what payload-sign.sh writes and `openssl pkeyutl -verify -rawin` accepts:
#   PAYLOAD_KEY_FILE   one line "<name>:<base64 of the 32-byte ed25519 public key>", shipped in the bootc image
#   manifest.json.sig  one line "<name>:<base64 of the 64-byte ed25519 signature>" over the exact bytes of
#                      manifest.json, signed by the key of the same name
PAYLOAD_KEY_FILE = "/usr/share/rime-os/trust/nixos-bridge-payload.pub"
PAYLOAD_SIG = "manifest.json.sig"
# None = trust PAYLOAD_KEY_FILE, the product. The OVMF lab's build replaces this one line with its TEST key
# (nix/probe/ovmf/bridge/lab-bridge.nix); no flag or environment variable can do the same.
TRUSTED_PAYLOAD_KEYS = None

TOPOLOGY_TEXT = {
    "A": "ostree + bootupd GRUB, shim in \\EFI\\fedora on Rime's own ESP (installer default)",
    "B": "ostree + GRUB in the Windows ESP (ISO partition mode)",
    "C": "a second Rime ESP made by the Windows installer (\\EFI\\rimeinst\\)",
    "D": "legacy \\EFI\\APEX\\SHIMX64.EFI on another disk's (Windows) ESP",
    "E": "a failed boot-v2 migration's leftovers (phase=failed) on top of A, B or D",
    "F": "composefs + unsigned systemd-boot, Type #1 entries on the ESP (a confirmed boot-v2 migration)",
    "unknown": "no boot topology Rime knows",
}


class Refused(Exception):
    def __init__(self, name, text):
        super().__init__(text)
        self.name = name


class Failed(Exception):
    pass


def log(msg):
    print(f"{PROG}: {msg}", file=sys.stderr, flush=True)


# M7 (2026-12-16): a start runs as its own system unit (rime-nixos-move starts it with systemd-run, KillMode=mixed, so
# only this process gets the stop signal) and holds a logind block inhibitor for as long as this process lives. A stop
# signal before the commit point rolls the start back like any failure; from the commit point on it is noted and the
# start finishes (the move then stands, as after a power cut there). A terminal that goes away mid-start costs the
# output, never the start: every write to a stream that can no longer take it is dropped.
INHIBIT_WHAT = "sleep:shutdown:idle:handle-lid-switch:handle-suspend-key:handle-hibernate-key:handle-power-key"
INHIBIT_WHY = "Moving this computer to Rime OS on NixOS"
STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)


class Interrupted(BaseException):
    """A stop signal before the commit point: a BaseException, so nothing between it and the rollback catches it."""


class Unbreakable:
    """A text stream whose writes never raise: a start's output is a courtesy, the start itself is not."""

    def __init__(self, inner):
        self.inner, self.broken = inner, False

    def write(self, text):
        if not self.broken:
            try:
                self.inner.write(text)
            except (OSError, ValueError):
                self.broken = True
        return len(text)

    def flush(self):
        if not self.broken:
            try:
                self.inner.flush()
            except (OSError, ValueError):
                self.broken = True

    def __getattr__(self, name):
        return getattr(self.inner, name)


class StopSignals:
    """Installed for a start: `phase` is "running" (a signal rolls back), "committing" or "rolling back" (noted)."""

    def __init__(self):
        self.phase, self.deferred, self.saved, self.inhibitor, self.boot = "running", [], {}, None, None

    def handle(self, n, _frame):
        name = signal.Signals(n).name
        if self.phase == "running":
            self.phase = "rolling back"
            raise Interrupted(f"stopped by {name} before the commit point")
        self.deferred.append(name)
        log(f"{name} while {self.phase}: finishing that first")

    def __enter__(self):
        for n in STOP_SIGNALS:
            self.saved[n] = signal.signal(n, self.handle)
        return self

    def __exit__(self, *exc):
        for n, h in self.saved.items():
            signal.signal(n, h)
        return False


def take_inhibitor():
    """A logind block inhibitor for sleep, shutdown, idle and the lid and power keys, held by a child that lives exactly
    as long as this process: `systemd-inhibit ... cat` reading a pipe only this process holds, so it ends (and logind
    drops the lock) when this process ends, however it ends. Refused, before anything is written, when the lock is
    not listed within 5 seconds."""
    holder = subprocess.Popen(["systemd-inhibit", f"--what={INHIBIT_WHAT}", "--mode=block", "--who=Rime OS",
                               f"--why={INHIBIT_WHY}", "cat"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)
    for _ in range(50):
        if holder.poll() is not None:
            break
        r = subprocess.run(["systemd-inhibit", "--list", "--no-pager", "--no-legend"], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, text=True)
        if r.returncode == 0 and INHIBIT_WHY in r.stdout:
            return holder
        time.sleep(0.1)
    release_inhibitor(holder)
    raise Refused("no-inhibitor", "logind did not take a lock against sleep and shutdown for the start "
                  "(systemd-inhibit); nothing was written")


def release_inhibitor(holder):
    if holder is None:
        return
    with contextlib.suppress(OSError, ValueError):
        holder.stdin.close()
    try:
        holder.wait(timeout=5)
    except subprocess.TimeoutExpired:
        holder.kill()
        holder.wait()


def run(cmd, check=True, capture=True, **kw):
    r = subprocess.run(cmd, check=False, text=True, stdout=subprocess.PIPE if capture else None,
                       stderr=subprocess.PIPE if capture else None, **kw)
    if check and r.returncode != 0:
        raise Failed(f"{' '.join(cmd)} exited {r.returncode}: {(r.stderr or '').strip()[-400:]}")
    return r


def read(path, default=None, limit=1 << 20):
    try:
        with open(path, "rb") as f:
            return f.read(limit).decode("utf-8", "replace")
    except OSError:
        return default


def du_bytes(path):
    """Allocated bytes under PATH on its own filesystem (hard links once)."""
    return du_tree(path)["bytes"]


def du_tree(path):
    """One walk of PATH on its own filesystem: allocated bytes (hard links once), every name in it (files and
    directories: each one is a directory entry, and all but the second name of a hard link an inode, in the btrfs
    trees a reflink copy duplicates), and the bytes of regular files smaller than one 4 KiB sector (btrfs keeps such a
    file's data INLINE, in the metadata tree, so its copy costs metadata, not data). The metadata half of H9 reads the
    last two (space_plan)."""
    total, entries, small, seen = 0, 0, 0, set()
    try:
        dev = os.lstat(path).st_dev
    except OSError:
        return {"bytes": 0, "entries": 0, "small_bytes": 0}
    for d, dirs, files in os.walk(path):
        try:
            if os.lstat(d).st_dev != dev:
                dirs[:] = []
                continue
        except OSError:
            continue
        for n in files + dirs:
            try:
                st = os.lstat(os.path.join(d, n))
            except OSError:
                continue
            entries += 1
            if st.st_nlink > 1:
                if (st.st_dev, st.st_ino) in seen:
                    continue
                seen.add((st.st_dev, st.st_ino))
            total += st.st_blocks * 512
            if stat.S_ISREG(st.st_mode) and st.st_size < 4096:
                small += st.st_size
    return {"bytes": total, "entries": entries, "small_bytes": small}


def find_ci(base, rel):
    """BASE/REL with every component matched case-insensitively (FAT), or None."""
    cur = base
    for part in [p for p in rel.replace("\\", "/").split("/") if p]:
        try:
            names = os.listdir(cur)
        except OSError:
            return None
        m = [n for n in names if n.lower() == part.lower()]
        if not m:
            return None
        cur = os.path.join(cur, m[0])
    return cur


# ── ed25519 (RFC 8032 §5.1.7 verification; the bootc side has no nix and no crypto library to lean on) ──────────


_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)


def _ed_x(y, sign):
    xx = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P:
        x = x * _SQRT_M1 % _P
    if (x * x - xx) % _P or (x == 0 and sign):
        return None
    return _P - x if x & 1 != sign else x


def _ed_add(p, q):
    a = (p[1] - p[0]) * (q[1] - q[0]) % _P
    b = (p[1] + p[0]) * (q[1] + q[0]) % _P
    c = p[3] * 2 * _D * q[3] % _P
    d = p[2] * 2 * q[2] % _P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _ed_mul(k, p):
    q = (0, 1, 1, 0)
    while k:
        if k & 1:
            q = _ed_add(q, p)
        p = _ed_add(p, p)
        k >>= 1
    return q


def _ed_decode(b):
    if len(b) != 32:
        return None
    y = int.from_bytes(b, "little")
    sign, y = y >> 255, y & ((1 << 255) - 1)
    if y >= _P:
        return None
    x = _ed_x(y, sign)
    return None if x is None else (x, y, 1, x * y % _P)


_ED_B = _ed_decode((4 * pow(5, _P - 2, _P) % _P).to_bytes(32, "little"))


def ed25519_verify(public, message, signature):
    """True when SIGNATURE (64 bytes) is PUBLIC's (32 bytes) ed25519 signature of MESSAGE: [S]B == R + [k]A."""
    if len(public) != 32 or len(signature) != 64:
        return False
    a, r = _ed_decode(public), _ed_decode(signature[:32])
    s = int.from_bytes(signature[32:], "little")
    if a is None or r is None or s >= _L:
        return False
    k = int.from_bytes(hashlib.sha512(signature[:32] + public + message).digest(), "little") % _L
    lhs, rhs = _ed_mul(s, _ED_B), _ed_add(r, _ed_mul(k, a))
    return (lhs[0] * rhs[2] - rhs[0] * lhs[2]) % _P == 0 and (lhs[1] * rhs[2] - rhs[1] * lhs[2]) % _P == 0


def parse_key(text):
    """A nix-style key "name:base64" -> (name, bytes), or (None, None)."""
    name, _, b64 = (text or "").strip().partition(":")
    try:
        raw = base64.b64decode(b64, validate=True)
    except ValueError:
        return None, None
    return (name, raw) if name and b64 else (None, None)


def payload_keys(path=None):
    """The keys a payload may be signed by: TRUSTED_PAYLOAD_KEYS when a lab build set it, else PAYLOAD_KEY_FILE.
    Refused by name: payload-key-missing (no key file: this system cannot check any payload), payload-key-bad."""
    if TRUSTED_PAYLOAD_KEYS is not None and path is None:
        return tuple(TRUSTED_PAYLOAD_KEYS)
    path = path or PAYLOAD_KEY_FILE
    text = read(path)
    if text is None:
        raise Refused("payload-key-missing", f"this system has no payload signing key ({path}), so no payload can be "
                      "checked; take the release that ships it first")
    name, raw = parse_key(text) if len(text.strip().splitlines()) == 1 else (None, None)
    if name is None or len(raw) != 32:
        raise Refused("payload-key-bad", f"{path} is not one \"<name>:<base64 ed25519 public key>\" line")
    return (text.strip(),)


def verify_manifest_signature(manifest_bytes, sig_text, trusted):
    """The payload manifest's signature check. Raises Refused by name: payload-unsigned, payload-key-untrusted,
    payload-signature-bad. Returns the key name that signed it."""
    if sig_text is None or not sig_text.strip():
        raise Refused("payload-unsigned", f"the payload has no {PAYLOAD_SIG}: a payload nobody signed is never "
                      "installed")
    name, sig = parse_key(sig_text) if len(sig_text.strip().splitlines()) == 1 else (None, None)
    if name is None or len(sig) != 64:
        raise Refused("payload-signature-bad", f"{PAYLOAD_SIG} is not one \"<key name>:<base64 ed25519 signature>\" "
                      "line")
    keys = dict(parse_key(k) for k in trusted)
    if name not in keys:
        raise Refused("payload-key-untrusted", f"the manifest is signed by {name!r}, not by a key this system trusts "
                      f"({', '.join(k.split(':')[0] for k in trusted)})")
    if not ed25519_verify(keys[name], manifest_bytes, sig):
        raise Refused("payload-signature-bad", f"{PAYLOAD_SIG} does not verify against {name}: the manifest was "
                      "changed after it was signed, or the signature belongs to another file")
    return name


# ── NVRAM (read-only parsing; the only write is repair-e's delete of one trial entry) ─────────────────────────


def parse_load_option(data):
    attrs, fplen = struct.unpack_from("<IH", data, 0)
    end = 6
    while end + 1 < len(data) and data[end:end + 2] != b"\0\0":
        end += 2
    desc = data[6:end].decode("utf-16-le", "replace")
    fp = data[end + 2:end + 2 + fplen]
    path = partuuid = None
    j = 0
    while j + 4 <= len(fp):
        t, st, ln = fp[j], fp[j + 1], struct.unpack_from("<H", fp, j + 2)[0]
        if ln < 4:
            break
        body = fp[j + 4:j + ln]
        if t == 4 and st == 1 and len(body) >= 38 and body[37] == 2:
            partuuid = str(uuid.UUID(bytes_le=bytes(body[20:36])))
        elif t == 4 and st == 4:
            path = body.decode("utf-16-le", "replace").rstrip("\0")
        elif t == 0x7F and st == 0xFF:
            break
        j += ln
    return {"label": desc, "path": path, "partuuid": partuuid, "active": bool(attrs & 1)}


def efivar(name):
    try:
        with open(os.path.join(EFIVARS, f"{name}-{EFI_GLOBAL}"), "rb") as f:
            return f.read()[4:]
    except OSError:
        return None


# Secure Boot trusts a kernel when shim finds its signer in MokList (published at runtime as MokListRT: a config table
# under /sys/firmware/efi/mok-variables on current kernels, else the MokListRT, MokListRT1, ... variables) or in the
# firmware's db. The payload kernel is signed by the Rime MOK (verify_secureboot); a machine whose lists hold neither
# would commit the move and then refuse to start NixOS (2026-12-19: a machine running a foreign-signed kernel with
# Secure Boot on and the Rime key in neither list).
SHIM_GUID = "605dab50-e046-4300-abb6-3dd810dd8b23"
DB_GUID = "d719b2cb-3d3a-4596-a3bc-dad00e67656f"
CERT_X509 = bytes.fromhex("a159c0a5e494a74a87b5ab155c2bf072")   # EFI_CERT_X509_GUID as stored (little-endian)
MOK_VARIABLES = "/sys/firmware/efi/mok-variables"


def esl_x509(data):
    """The DER certificates in a sequence of EFI_SIGNATURE_LISTs, or None when it does not parse."""
    out, i = [], 0
    while i < len(data):
        if len(data) - i < 28:
            return None
        typ = data[i:i + 16]
        lsize, hsize, ssize = struct.unpack_from("<III", data, i + 16)
        body = lsize - 28 - hsize
        # a signature is its owner GUID (16 bytes) and at least one byte: a size of 16 or less never parses, even in
        # a list with no entries (range() with a step of 0 raises)
        if body < 0 or i + lsize > len(data) or ssize <= 16 or body % ssize:
            return None
        if typ == CERT_X509:
            for j in range(i + 28 + hsize, i + lsize, ssize):
                out.append(bytes(data[j + 16:j + ssize]))
        i += lsize
    return out


def efivar_of(name, guid):
    """The variable's data (attributes dropped), None when it does not exist. Any other error raises."""
    try:
        with open(os.path.join(EFIVARS, f"{name}-{guid}"), "rb") as f:
            return f.read()[4:]
    except FileNotFoundError:
        return None


def mok_list():
    p = os.path.join(MOK_VARIABLES, "MokListRT")
    if os.path.exists(p):
        with open(p, "rb") as f:
            return f.read()
    parts = []
    while True:
        v = efivar_of("MokListRT" + (str(len(parts)) if parts else ""), SHIM_GUID)
        if v is None:
            return b"".join(parts) if parts else None
        parts.append(v)


def rime_key_state(cert_path=None):
    """'enrolled' (the Rime MOK certificate is in MokListRT or db), 'absent' (a list was read and it is in none), or
    'unreadable' (no list, a list that does not parse, or the certificate itself cannot be read)."""
    try:
        with open(cert_path or MOK_CERT, "rb") as f:
            cert = f.read()
        lists = [mok_list(), efivar_of("db", DB_GUID)]
    except OSError:
        return "unreadable"
    read_one = False
    for data in lists:
        if data is None:
            continue
        certs = esl_x509(data)
        if certs is None:
            return "unreadable"
        read_one = True
        if cert in certs:
            return "enrolled"
    return "absent" if read_one else "unreadable"


def nvram_facts():
    if not os.path.isdir(EFIVARS):
        return {"available": False}
    out = {"available": True, "entries": {}, "boot_current": None, "boot_order": [], "secure_boot": None}
    cur = efivar("BootCurrent")
    if cur and len(cur) >= 2:
        out["boot_current"] = "%04X" % struct.unpack_from("<H", cur)[0]
    order = efivar("BootOrder") or b""
    out["boot_order"] = ["%04X" % struct.unpack_from("<H", order, i)[0] for i in range(0, len(order) - 1, 2)]
    # SecureBoot absent: firmware without Secure Boot, nothing to check. Present but unreadable (or empty): whether
    # Secure Boot is on is unknown, and check refuses (secureboot-unreadable) rather than skip the key check.
    try:
        sb = efivar_of("SecureBoot", EFI_GLOBAL)
    except OSError as e:
        sb, out["secure_boot_error"] = None, f"{os.path.join(EFIVARS, 'SecureBoot-' + EFI_GLOBAL)}: {e}"
    if sb is not None and len(sb) < 1:
        out["secure_boot_error"] = "the SecureBoot variable holds no value"
        sb = None
    out["secure_boot"] = bool(sb[0]) if sb is not None else None
    out["rime_key"] = rime_key_state() if out["secure_boot"] else None
    for fn in sorted(os.listdir(EFIVARS)):
        m = re.fullmatch(r"Boot([0-9A-F]{4})-" + EFI_GLOBAL, fn)
        if m:
            data = efivar(f"Boot{m.group(1)}")
            if data:
                try:
                    out["entries"][m.group(1)] = parse_load_option(data)
                except (struct.error, IndexError):
                    out["entries"][m.group(1)] = {"label": "?", "path": None, "partuuid": None, "unparsed": True}
    return out


# ── probing ─────────────────────────────────────────────────────────────────────────────────────────────────────


class Mounts:
    """Mounts in a private directory, read-only unless mount() is asked otherwise, undone in reverse order."""

    def __init__(self):
        self.base = tempfile.mkdtemp(prefix="rime-migrate-")
        self.stack = []
        self.error = ""

    def ro(self, dev, fstype, extra=""):
        opts = {"btrfs": "ro,rescue=nologreplay", "ext4": "ro,noload", "xfs": "ro,norecovery",
                "vfat": "ro"}.get(fstype, "ro")
        if extra:
            opts += "," + extra
        return self.mount(dev, fstype, opts)

    def mount(self, dev, fstype, opts):
        """DEV mounted with OPTS in a private directory, or None (the reason in self.error)."""
        d = os.path.join(self.base, str(len(self.stack)))
        os.mkdir(d)
        r = run(["mount", "-t", fstype, "-o", opts, dev, d], check=False)
        if r.returncode != 0:
            os.rmdir(d)
            self.error = " ".join(((r.stderr or "") + " " + (r.stdout or "")).split()) or f"exit {r.returncode}"
            return None
        self.stack.append(d)
        return d

    def close(self):
        for d in reversed(self.stack):
            run(["umount", d], check=False)
            try:
                os.rmdir(d)
            except OSError:
                pass
        self.stack = []
        try:
            os.rmdir(self.base)
        except OSError:
            pass


def lsblk(disks=()):
    r = run(["lsblk", "-J", "-b", "-l", "-p", "-o",
             "NAME,KNAME,TYPE,FSTYPE,UUID,LABEL,PARTTYPE,PARTUUID,PKNAME,SIZE,MOUNTPOINTS", *disks])
    devs = json.loads(r.stdout)["blockdevices"]
    for d in devs:
        d["parttype"] = (d.get("parttype") or "").lower()
        d["partuuid"] = (d.get("partuuid") or "").lower()
        d["mountpoints"] = [m for m in (d.get("mountpoints") or []) if m]
    return devs


def disk_of(devs, name):
    by = {d["name"]: d for d in devs}
    by.update({d["kname"]: d for d in devs})
    d = by.get(name)
    seen = 0
    while d is not None and d.get("type") != "disk" and d.get("pkname") and seen < 8:
        d = by.get(d["pkname"])
        seen += 1
    return d["name"] if d else None


def efi_names(efi, n):
    """File names in EFI/N and one level below it (Windows keeps bootmgfw.efi in EFI/Microsoft/Boot)."""
    out, top = [], os.path.join(efi, n)
    for x in os.listdir(top):
        out.append(x)
        if os.path.isdir(os.path.join(top, x)) and not os.path.islink(os.path.join(top, x)):
            out += os.listdir(os.path.join(top, x))
    return out


def esp_facts(dev, path, disk):
    f = {"device": dev["name"], "disk": disk, "uuid": dev.get("uuid"), "partuuid": dev["partuuid"],
         "size": int(dev.get("size") or 0), "dirs": [], "loader_entries": [], "grub": {}, "mounted": path is not None}
    if path is None:
        return f
    efi = find_ci(path, "EFI")
    if efi:
        f["dirs"] = sorted(n for n in os.listdir(efi) if os.path.isdir(os.path.join(efi, n)))
        f["os_loaders"] = sorted(n for n in f["dirs"] if any(OS_LOADER.match(x) for x in efi_names(efi, n)))
        for n in f["dirs"]:
            g = find_ci(efi, f"{n}/grub.cfg")
            b = find_ci(efi, f"{n}/bootuuid.cfg")
            if g or b:
                m = re.search(r'BOOT_UUID="?([0-9A-Fa-f-]+)"?', read(b, "") if b else "")
                f["grub"][n.lower()] = {"grub_cfg": read(g, "", 1 << 16) if g else "",
                                        "boot_uuid": m.group(1).lower() if m else None}
        # shim in \EFI\BOOT with its fallback and no GRUB there hands over to \EFI\fedora (BOOTX64.CSV)
        f["fallback_csv"] = bool(find_ci(efi, "BOOT/fbx64.efi") and not find_ci(efi, "BOOT/grubx64.efi")
                                 and find_ci(efi, "fedora/BOOTX64.CSV"))
    le = find_ci(path, "loader/entries")
    if le:
        f["loader_entries"] = sorted(os.listdir(le))
    ld = find_ci(path, "loader")
    if ld and os.path.isdir(ld):
        f["loader"] = sorted(os.listdir(ld))
    f["top"] = sorted(os.listdir(path))
    return f


def deployment_dirs(top):
    out = []
    base = os.path.join(top, "ostree/deploy")
    if os.path.isdir(base):
        for sr in sorted(os.listdir(base)):
            dd = os.path.join(base, sr, "deploy")
            if os.path.isdir(dd):
                out += [os.path.join(dd, n) for n in sorted(os.listdir(dd)) if re.fullmatch(r"[0-9a-f]{64}\.\d+", n)]
    return out


def signer_facts(usr_roots):
    """X3: does the old system know the post-rename signer? Its override file decides when present, else the
    identity compiled into its rime (or apex) CLI."""
    for root in usr_roots:
        ov = os.path.join(root, SIGNER_OVERRIDE)
        if os.path.isfile(ov):
            ids = [ln.strip() for ln in read(ov, "").splitlines() if ln.strip() and not ln.startswith("#")]
            return {"renamed_known": RENAMED_SIGNER in ids, "evidence": f"/{SIGNER_OVERRIDE}"}
        for b in ("usr/bin/rime", "usr/bin/apex"):
            p = os.path.join(root, b)
            if os.path.isfile(p):
                with open(p, "rb") as f:
                    data = f.read()
                return {"renamed_known": RENAMED_SIGNER.encode() in data, "evidence": f"/{b}"}
    return {"renamed_known": False, "evidence": "no rime CLI and no signer override found"}


def migration_facts(var_root, top):
    m = {"phase": None, "state_dir": None, "files": [], "composefs_leftover": False, "trial_top": []}
    for d in BOOT_MIGRATE_DIRS:
        p = os.path.join(var_root, d.split("/", 1)[1]) if var_root else None
        if p and os.path.isdir(p):
            m["state_dir"] = "/" + d
            m["files"] = sorted(os.listdir(p))
            m["phase"] = (read(os.path.join(p, "phase"), "") or "").strip() or None
            break
    if top:
        m["composefs_leftover"] = os.path.isdir(os.path.join(top, "composefs"))
        m["trial_top"] = [n for n in TRIAL_TOP if os.path.lexists(os.path.join(top, n))]
    return m


def root_facts_from(top, dev, devs, src_fsroot="/"):
    st = os.statvfs(top)
    r = {"device": dev["name"], "disk": disk_of(devs, dev["name"]), "fstype": dev.get("fstype"),
         "uuid": dev.get("uuid"), "label": dev.get("label"), "free_bytes": st.f_bavail * st.f_frsize,
         "size_bytes": st.f_blocks * st.f_frsize, "subvol": src_fsroot}
    if dev.get("fstype") == "btrfs":
        r["usage"] = btrfs_usage(top)
    return r


def btrfs_usage(top):
    """`btrfs filesystem usage -b` of the filesystem mounted at TOP (read-only ioctls; a read-only mount answers too),
    parsed by parse_btrfs_usage. None when the command fails or prints no Data/Metadata line: H9 then refuses
    [space-unmeasured] instead of guessing."""
    r = run(["btrfs", "filesystem", "usage", "-b", top], check=False)
    return parse_btrfs_usage(r.stdout or "")


def parse_btrfs_usage(text):
    """The figures H9 needs from `btrfs filesystem usage -b` (bytes): Size and Used of each block-group type (logical,
    summed over profiles), the Data and Metadata ratios (raw bytes per logical byte: DUP and RAID1 are 2), the device
    space no chunk holds yet (Device unallocated, raw) and the global reserve (logical metadata the kernel keeps for
    itself). Mixed block groups (`Data+Metadata`, only on tiny filesystems) are one pool, `mixed` set."""
    u = {"data_size": 0, "data_used": 0, "meta_size": 0, "meta_used": 0, "mixed": False}
    seen = set()
    for key, rx in (("unallocated", r"^\s*Device unallocated:\s+(\d+)"), ("global_reserve", r"^\s*Global reserve:\s+(\d+)"),
                    ("data_ratio", r"^\s*Data ratio:\s+([\d.]+)"), ("meta_ratio", r"^\s*Metadata ratio:\s+([\d.]+)")):
        m = re.search(rx, text, re.M)
        if m is None:
            return None
        u[key] = float(m.group(1)) if "ratio" in key else int(m.group(1))
    for m in re.finditer(r"^(Data|Metadata|Data\+Metadata),[^:]*:\s*Size:(\d+),\s*Used:(\d+)", text, re.M):
        kind, size, used = m.group(1), int(m.group(2)), int(m.group(3))
        seen.add(kind)
        if kind == "Data+Metadata":
            u["mixed"] = True
            for k in ("data", "meta"):
                u[k + "_size"] += size
                u[k + "_used"] += used
        else:
            k = "data" if kind == "Data" else "meta"
            u[k + "_size"] += size
            u[k + "_used"] += used
    if not ({"Data", "Metadata"} <= seen or "Data+Metadata" in seen) or u["data_ratio"] <= 0 or u["meta_ratio"] <= 0:
        return None
    return u


def luks_of(devs, root_dev):
    if root_dev.get("type") != "crypt":
        return None
    by = {d["name"]: d for d in devs}
    by.update({d["kname"]: d for d in devs})
    parent = by.get(root_dev.get("pkname"))
    return {"device": parent["name"] if parent else None, "uuid": parent.get("uuid") if parent else None,
            "mapper": root_dev["name"]}


def collect_live():
    """Facts about the running bootc system. Mounts the btrfs top level and the ESPs read-only, privately."""
    mounts = Mounts()
    try:
        cmdline = read("/proc/cmdline", "")
        devs = lsblk()
        sysroot = "/sysroot" if os.path.ismount("/sysroot") else "/"
        r = run(["findmnt", "-n", "-J", "-o", "SOURCE,FSTYPE,UUID,FSROOT", "--target", sysroot])
        fm = json.loads(r.stdout)["filesystems"][0]
        src = re.sub(r"\[.*\]$", "", fm["source"])
        real = os.path.realpath(src)
        rdev = next((d for d in devs if d["name"] == src or os.path.realpath(d["name"]) == real), None)
        if rdev is None:
            raise Failed(f"cannot find the root block device {src} in lsblk")
        top = mounts.ro(rdev["name"], fm["fstype"], "subvolid=5" if fm["fstype"] == "btrfs" else "")
        if top is None:
            raise Failed(f"cannot mount {rdev['name']} read-only")
        facts = {"mode": "live", "cmdline": cmdline.strip()}
        facts["root"] = root_facts_from(top, rdev, devs, fm.get("fsroot") or "/")
        facts["root"]["luks"] = luks_of(devs, rdev)
        facts["root"]["chain"] = root_chain(devs, rdev)
        facts["root"]["btrfs_devices"] = btrfs_devices(devs, rdev)
        facts["ostree"] = ostree_facts(top, booted=os.path.exists("/run/ostree-booted"),
                                       composefs_native="composefs=" in cmdline)
        b = json.loads(run(["findmnt", "-n", "-J", "-o", "SOURCE,FSTYPE,UUID,FSROOT", "--target", "/boot"]).stdout)
        bf = b["filesystems"][0]
        same = (bf.get("uuid") or "").lower() == (rdev.get("uuid") or "").lower()
        facts["boot"] = boot_facts("/boot", "top-level-dir" if same else "partition",
                                   (bf.get("uuid") or "").lower(), bf.get("fstype"))
        facts["boot"]["device"] = re.sub(r"\[.*\]$", "", bf.get("source") or "")
        v = json.loads(run(["findmnt", "-n", "-J", "-o", "FSROOT", "--target", "/var"]).stdout)["filesystems"][0]
        facts["var_fsroot"] = v["fsroot"]
        facts["home"] = dict(du_tree("/var/home"), path="/var/home")
        facts["flatpak"] = du_tree(os.path.join("/var", FLATPAK_REL))
        facts["var_carry"] = {rel: du_tree(os.path.join("/var", rel)) for rel, _ in VAR_CARRY}
        facts["migration"] = migration_facts("/var", top)
        facts["signer"] = signer_facts(["/"])
        facts["keymap"] = keymap_of("/etc")
        facts["esps"] = esps(devs, mounts)
        facts["nvram"] = nvram_facts()
        with open("/proc/self/mountinfo") as f:
            mountinfo = f.read()
        units = {}
        for d in ("/etc/systemd/system", "/run/systemd/system"):
            for n in (sorted(os.listdir(d)) if os.path.isdir(d) else []):
                if n.endswith((".mount", ".automount")):
                    units[os.path.join(d, n)] = read(os.path.join(d, n), "")
        facts["carried_mounts"] = carried_mounts(mountinfo, read("/etc/fstab", ""), units,
                                                 {rdev["name"], real, os.path.realpath(rdev["name"])},
                                                 facts["var_fsroot"])
        facts["power"] = power_facts()
        return facts
    finally:
        mounts.close()


def collect_disks(disks):
    """Facts about unbooted disks (the --disk mode): everything mounted read-only, nothing written."""
    mounts = Mounts()
    try:
        devs = lsblk(disks)
        facts = {"mode": "disk", "disks": list(disks), "cmdline": ""}
        top = rdev = bootp = None
        for d in devs:
            if d.get("fstype") in ("btrfs", "ext4", "xfs") and d["parttype"] != ESP_TYPE:
                t = mounts.ro(d["name"], d["fstype"], "subvolid=5" if d["fstype"] == "btrfs" else "")
                if not t:
                    continue
                if top is None and (os.path.isdir(os.path.join(t, "ostree"))
                                    or os.path.isdir(os.path.join(t, "composefs"))):
                    top, rdev = t, d
                elif bootp is None and is_boot_partition(t):
                    bootp = (t, d)
        if top is None:
            luks = [d for d in devs if d.get("fstype") == "crypto_LUKS"
                    and not any(x.get("pkname") == d["name"] for x in devs)]
            facts["root"] = {"fstype": "crypto_LUKS" if luks else None, "device": luks[0]["name"] if luks else None,
                             "disk": disk_of(devs, luks[0]["name"]) if luks else None, "free_bytes": 0,
                             "luks": {"device": luks[0]["name"], "uuid": luks[0].get("uuid")} if luks else None,
                             "locked": bool(luks)}
            facts["ostree"] = {"deployments": [], "store_bytes": 0, "booted": False, "composefs_native": False}
            facts["boot"] = boot_part_facts(bootp) if bootp else {"kind": "unknown"}
            facts["migration"] = {"phase": None, "files": [], "composefs_leftover": False}
            facts["signer"] = {"renamed_known": False, "evidence": "root not readable"}
            facts["home"] = {"bytes": 0}
        else:
            facts["root"] = root_facts_from(top, rdev, devs)
            facts["root"]["luks"] = luks_of(devs, rdev)
            facts["root"]["chain"] = root_chain(devs, rdev)
            facts["root"]["btrfs_devices"] = btrfs_devices(devs, rdev)
            facts["ostree"] = ostree_facts(top, booted=False, composefs_native=False)
            sr = sorted(os.listdir(os.path.join(top, "ostree/deploy"))) if os.path.isdir(
                os.path.join(top, "ostree/deploy")) else []
            var = os.path.join(top, "ostree/deploy", sr[0], "var") if sr else os.path.join(top, "state/os/default/var")
            facts["var_fsroot"] = "/" + os.path.relpath(var, top)
            facts["home"] = dict(du_tree(os.path.join(var, "home")), path=facts["var_fsroot"] + "/home")
            facts["flatpak"] = du_tree(os.path.join(var, FLATPAK_REL))
            facts["var_carry"] = {rel: du_tree(os.path.join(var, rel)) for rel, _ in VAR_CARRY}
            if rdev.get("fstype") == "btrfs":
                facts["home"].update(home_layout(top, facts["var_fsroot"]))
            facts["migration"] = migration_facts(var, top)
            deps = deployment_dirs(top)
            facts["signer"] = signer_facts(deps[:1] or [top])
            facts["keymap"] = keymap_of(os.path.join(deps[0], "etc")) if deps else "us"
            bdir = os.path.join(top, "boot")
            if bootp and disk_of(devs, bootp[1]["name"]) == facts["root"]["disk"] and not is_boot_partition(bdir):
                # The installer's LUKS layout: /boot on its own partition beside the (opened) LUKS root.
                facts["boot"] = boot_part_facts(bootp)
            else:
                facts["boot"] = boot_facts(bdir, "top-level-dir", (rdev.get("uuid") or "").lower(),
                                           rdev.get("fstype"))
            if facts["migration"]["phase"] == "confirmed" or facts["migration"]["composefs_leftover"]:
                facts["ostree"]["composefs_native"] = facts["migration"]["phase"] == "confirmed"
        facts["esps"] = esps(devs, mounts, named=True)
        facts["nvram"] = {"available": False}
        return facts
    finally:
        mounts.close()


def ostree_facts(top, booted, composefs_native):
    deps = deployment_dirs(top)
    repo = os.path.join(top, "ostree/repo")
    return {"booted": booted, "composefs_native": composefs_native,
            "deployments": [os.path.relpath(d, top) for d in deps],
            "store_bytes": du_bytes(repo) if os.path.isdir(repo) else 0}


def boot_facts(bdir, kind, fs_uuid, fstype):
    g = os.path.join(bdir, "grub2/grub.cfg")
    text = read(g, None, 1 << 18)
    loader = os.path.join(bdir, "loader")
    return {"kind": kind, "uuid": fs_uuid, "fstype": fstype, "grub_cfg_present": text is not None,
            "sources_custom_cfg": bool(text and re.search(r"custom\.cfg", text)),
            "loader_link": os.readlink(loader) if os.path.islink(loader) else None,
            "custom_cfg_present": os.path.isfile(os.path.join(bdir, "grub2/custom.cfg"))}


def is_boot_partition(path):
    """An ostree /boot: GRUB's config and ostree's loader link (or entries) at its top."""
    return os.path.isfile(os.path.join(path, "grub2/grub.cfg")) and (
        os.path.islink(os.path.join(path, "loader")) or os.path.isdir(os.path.join(path, "loader/entries")))


def boot_part_facts(bootp):
    path, d = bootp
    f = boot_facts(path, "partition", (d.get("uuid") or "").lower(), d.get("fstype"))
    f["device"] = d["name"]
    return f


def keymap_of(etc):
    m = re.search(r'^KEYMAP="?([^"\n]+)"?', read(os.path.join(etc, "vconsole.conf"), "") or "", re.M)
    return m.group(1) if m else "us"


def on_loop(devs, d):
    """True when D sits on a loop device (an image file attached with losetup: a lab disk, an installer image), never
    one of this machine's own disks: such an ESP is never a candidate and never compared (M8)."""
    by = {x["name"]: x for x in devs}
    by.update({x["kname"]: x for x in devs if x.get("kname")})
    seen = 0
    while d is not None and seen < 8:
        if d.get("type") == "loop" or os.path.basename(d.get("kname") or d.get("name") or "").startswith("loop"):
            return True
        d = by.get(d.get("pkname")) if d.get("pkname") else None
        seen += 1
    return False


def machine_esps(devs, named=False):
    """The ESPs among DEVS. NAMED: the --disk mode, where the disks were named on the command line (an image file
    attached to a loop device is the disk being checked, not a stranger's)."""
    return [d for d in devs if d["parttype"] == ESP_TYPE and d.get("fstype") == "vfat"
            and (named or not on_loop(devs, d))]


def esps(devs, mounts, named=False):
    out = []
    for d in machine_esps(devs, named):
        p = mounts.ro(d["name"], "vfat")
        out.append(esp_facts(d, p, disk_of(devs, d["name"])))
    return out


def root_chain(devs, rdev):
    """The block devices from the root filesystem's device down to its disk: [{"name", "type"}], at most 8."""
    by = {x["name"]: x for x in devs}
    by.update({x["kname"]: x for x in devs})
    out, d = [], rdev
    while d is not None and len(out) < 8:
        out.append({"name": d["name"], "type": d.get("type")})
        d = by.get(d.get("pkname")) if d.get("pkname") else None
    return out


def btrfs_devices(devs, rdev):
    """How many block devices hold the root btrfs (one, unless it spans several)."""
    if rdev.get("fstype") != "btrfs" or not rdev.get("uuid"):
        return 1
    return len({x["kname"] for x in devs if x.get("fstype") == "btrfs" and x.get("uuid") == rdev["uuid"]})


def under_carried(path):
    """CARRIED_PATHS that PATH is, is inside, or holds (a mount over /var/lib hides /var/lib/containers)."""
    p = "/" + "/".join(x for x in path.split("/") if x not in ("", "."))
    return [c for c in CARRIED_PATHS if p == c or p.startswith(c + "/") or (p != "/" and c.startswith(p + "/"))]


def mount_unescape(s):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), s)


# Filesystems that hold no data of their own on any disk: a mount of one under a carried path hides nothing the copy
# would miss. overlay is a running container's root (/var/lib/containers/storage/overlay/<id>/merged), a view of
# layers that are on the root btrfs themselves; tmpfs and the kernel's own are gone at every restart anyway.
NO_DATA_FS = ("tmpfs", "ramfs", "proc", "sysfs", "devtmpfs", "devpts", "mqueue", "rpc_pipefs", "nsfs", "cgroup",
              "cgroup2", "binfmt_misc", "securityfs", "debugfs", "tracefs", "configfs", "fusectl", "efivarfs", "pstore",
              "bpf", "hugetlbfs", "overlay", "fuse.fuse-overlayfs")


def carried_mounts(mountinfo, fstab, units, root_devs, var_fsroot):
    """Every mount, fstab line and mount unit at, inside or over a CARRIED_PATH, except ostree's own /var and any
    other bind of the root btrfs at its own place under it (VAR_FSROOT + the same path), and filesystems that hold no
    data (NO_DATA_FS): [{"where", "source", "fstype", "how"}]. Such a filesystem is not on the root btrfs, so the
    move's copy never reads it and NixOS would not mount it (H4)."""
    out = []
    for ln in mountinfo.splitlines():
        f = ln.split()
        if not f:
            continue
        sep = f.index("-") if "-" in f else -1
        if sep < 6 or len(f) < sep + 3:
            # a line not read is not a mount ruled out (fail closed)
            raise Failed(f"/proc/self/mountinfo: a line this program does not understand: {ln[:200]!r}")
        where, fsroot = mount_unescape(f[4]), mount_unescape(f[3])
        fstype, source = f[sep + 1], f[sep + 2]
        if not under_carried(where):
            continue
        if fstype in NO_DATA_FS:
            continue
        if (fstype == "btrfs" and source in root_devs and (where == "/var" or where.startswith("/var/"))
                and fsroot.rstrip("/") == var_fsroot.rstrip("/") + where[len("/var"):].rstrip("/")):
            continue    # the root btrfs's own /var tree where it belongs (ostree's /var, podman's self-bind)
        out.append({"where": where, "source": source, "fstype": fstype, "how": "mounted"})
    for ln in fstab.splitlines():
        f = ln.split()
        if len(f) < 3 or f[0].startswith("#"):
            continue
        where = mount_unescape(f[1])
        if f[2] in NO_DATA_FS:
            continue
        if under_carried(where):
            out.append({"where": where, "source": f[0], "fstype": f[2], "how": "/etc/fstab"})
    for path, text in sorted(units.items()):
        m = re.search(r"^\s*Where\s*=\s*(\S+)", text, re.M)
        if m and under_carried(m.group(1)):
            what = re.search(r"^\s*What\s*=\s*(\S+)", text, re.M)
            out.append({"where": m.group(1), "source": what.group(1) if what else "", "fstype": "",
                        "how": os.path.basename(path)})
    return out


def power_facts(base=None):
    """{"battery", "ac", "capacity"}: a system battery present, a mains/USB/wireless supply online, and the lowest
    capacity of the system batteries in percent (None when none says)."""
    base = base or POWER_SUPPLY
    out = {"battery": False, "ac": False, "capacity": None}
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for n in names:
        d = os.path.join(base, n)
        kind = (read(os.path.join(d, "type"), "") or "").strip()
        if kind == "Battery" and (read(os.path.join(d, "scope"), "") or "").strip() != "Device":
            out["battery"] = True
            cap = (read(os.path.join(d, "capacity"), "") or "").strip()
            if cap.isdigit():
                out["capacity"] = int(cap) if out["capacity"] is None else min(out["capacity"], int(cap))
        elif kind in ("Mains", "USB", "USB_C", "USB_PD", "Wireless") and (
                read(os.path.join(d, "online"), "") or "").strip() == "1":
            out["ac"] = True
    return out


def layout_refusals(facts):
    """M8 and H4: a root on anything but a btrfs partition (LUKS2 or not) on one disk, an ESP another operating system
    shares or that the boot loader does not name unambiguously, a separate filesystem where the move carries data
    from, and a battery that could run out half way. Every one before any write."""
    out = []
    root = facts.get("root") or {}
    chain = root.get("chain")
    if chain is not None:
        types = tuple(c.get("type") for c in chain)
        if facts.get("mode") == "disk" and types and types[-1] == "loop":
            types = types[:-1] + ("disk",)    # --disk /dev/loopN: the image file named is the disk being checked
        if types not in ROOT_CHAINS:
            shown_chain = " on ".join(f"{c['name']} ({c.get('type')})" for c in chain)
            kinds = set(types)
            name = ("root-lvm" if "lvm" in kinds else "root-md-raid" if any(str(k).startswith("raid") or k == "md"
                                                                            for k in kinds)
                    else "root-bcache" if any(os.path.basename(c["name"]).startswith("bcache") for c in chain)
                    else "root-loop" if "loop" in kinds else "root-layout-untested")
            out.append((name, f"the root filesystem is on {shown_chain}: the move is tested on a btrfs partition, or "
                        "LUKS2 on one, only; nothing was changed"))
    if int(root.get("btrfs_devices") or 1) > 1:
        out.append(("root-multi-device", f"the root btrfs spans {root['btrfs_devices']} devices: the move is tested on "
                    "one only; nothing was changed"))
    le = facts.get("loader_esp")
    if le is not None and le.get("partuuid"):
        same = [e for e in facts.get("esps", []) if e.get("partuuid") == le["partuuid"]]
        if len(same) > 1:
            out.append(("esp-ambiguous", f"{len(same)} ESPs carry the PARTUUID the boot loader names "
                        f"({le['partuuid']}): the move cannot tell which one this system started from"))
        elif len(same) == 1 and not is_windows_esp(same[0]):
            own = ESP_OWN_DIRS + (("systemd", "linux") if classify(facts)["topology"] == "E" else ())
            other = [n for n in same[0].get("os_loaders", []) if n.lower() not in own]
            if other:
                out.append(("esp-shared", f"the boot loader's ESP {same[0]['device']} also holds "
                            + ", ".join(f"EFI/{n}" for n in other) + " (another operating system's): the move is "
                            "tested on an ESP of Rime's own only; nothing was changed"))
    for m in facts.get("carried_mounts") or []:
        how = "is mounted" if m["how"] == "mounted" else f"is mounted by {m['how']}"
        out.append(("separate-filesystem", f"{m['where']} {how} from {m['source'] or 'another filesystem'}"
                    + (f" ({m['fstype']})" if m.get("fstype") else "") + ": the move takes "
                    + ", ".join(under_carried(m["where"])) + " from the root filesystem only, so these files would "
                    "not come with it. Nothing was changed. Copy them onto the root filesystem first, or back them up "
                    "and install Rime OS fresh"))
    pw = facts.get("power")
    if pw and pw.get("battery"):
        if not pw.get("ac"):
            out.append(("on-battery", "the computer is running on battery: plug it in, the move must not stop half "
                        "way"))
        elif pw.get("capacity") is not None and pw["capacity"] < BATTERY_FLOOR:
            out.append(("battery-low", f"the battery is at {pw['capacity']}% (the move waits for {BATTERY_FLOOR}%), "
                        "so a charger pulled half way cannot end it"))
    return out


# ── classification (pure: facts in, verdict out) ─────────────────────────────────────────────────────────────


def is_windows_esp(e):
    return any(n.lower() == "microsoft" for n in e.get("dirs", []))


def has_dir(e, name):
    return any(n.lower() == name.lower() for n in e.get("dirs", []))


def booted_loader(facts):
    """(esp, path) of the loader the firmware started, from NVRAM BootCurrent; (None, None) when unknown."""
    nv = facts.get("nvram") or {}
    if not nv.get("available") or not nv.get("boot_current"):
        return None, None
    ent = nv.get("entries", {}).get(nv["boot_current"])
    if not ent:
        return None, None
    esp = next((e for e in facts.get("esps", []) if ent.get("partuuid") and e.get("partuuid") == ent["partuuid"]),
               None)
    path = ent.get("path")
    if esp is None and path is None:
        # A firmware boot option with no file (the removable-media path): only certain when one ESP has \EFI\BOOT.
        cand = [e for e in facts.get("esps", []) if has_dir(e, "BOOT")]
        if len(cand) == 1:
            return cand[0], "\\EFI\\BOOT\\BOOTX64.EFI"
    if esp is not None and path is None:
        path = "\\EFI\\BOOT\\BOOTX64.EFI"
    return esp, path


def loader_dir(path):
    parts = [p for p in (path or "").replace("/", "\\").split("\\") if p]
    return parts[1].lower() if len(parts) >= 3 and parts[0].lower() == "efi" else None


def base_topology(facts):
    """The loader topology without the failed-trial overlay: A, B, C, D or unknown, plus why."""
    esps_ = facts.get("esps", [])
    root_disk = (facts.get("root") or {}).get("disk")
    esp, path = booted_loader(facts)
    if esp is not None:
        d = loader_dir(path)
        why = f"firmware booted {path} on {esp['device']} (BootCurrent {facts['nvram']['boot_current']})"
        if d == "rimeinst" or has_dir(esp, "rimeinst"):
            return "C", why
        if d == "apex":
            return "D", why
        if d in ("fedora", "boot"):
            return ("B", why + ", a Windows ESP") if is_windows_esp(esp) else ("A", why + ", Rime's own ESP")
        return "unknown", why + ": not a loader Rime installs"
    # No NVRAM answer: decide from what the ESPs hold, most specific first.
    if any(has_dir(e, "rimeinst") for e in esps_):
        return "C", "an ESP holds \\EFI\\rimeinst\\ (NVRAM not read)"
    if any(has_dir(e, "APEX") for e in esps_):
        return "D", "an ESP holds the legacy \\EFI\\APEX\\ loader (NVRAM not read)"
    own = [e for e in esps_ if has_dir(e, "fedora") and not is_windows_esp(e)]
    if own:
        same = [e for e in own if e.get("disk") == root_disk]
        return "A", f"Rime's own ESP {(same or own)[0]['device']} holds \\EFI\\fedora\\ (NVRAM not read)"
    if any(has_dir(e, "fedora") and is_windows_esp(e) for e in esps_):
        return "B", "\\EFI\\fedora\\ is only in a Windows ESP (NVRAM not read)"
    return "unknown", "no ESP holds a Rime loader"


def trial_leftovers(facts):
    """The boot-v2 trial's files on Rime's own ESPs (never a Windows ESP) and its NVRAM entries."""
    files = []
    for e in facts.get("esps", []):
        if is_windows_esp(e):
            continue
        for rel in TRIAL_LEFTOVERS:
            top = rel.split("/")[0]
            if rel.startswith("EFI/") and has_dir(e, rel.split("/")[1]):
                files.append({"esp": e["device"], "path": rel})
            elif rel == "loader" and any(n.lower() == top for n in e.get("top", [])):
                # \loader\credentials\ is Rime's own (the splash accent; the unlock keymap on an encrypted install),
                # written again at every boot: what else is in \loader\ is the trial's.
                if "loader" not in e:
                    files.append({"esp": e["device"], "path": rel})
                files += [{"esp": e["device"], "path": f"{rel}/{n}"} for n in e.get("loader", [])
                          if n.lower() != "credentials"]
    nv = facts.get("nvram") or {}
    entries = [k for k, v in (nv.get("entries") or {}).items()
               if (v.get("path") or "").lower().replace("/", "\\").startswith("\\efi\\systemd\\")]
    return {"files": files, "nvram": sorted(entries), "top": list((facts.get("migration") or {}).get("trial_top", []))}


def classify(facts):
    """{topology, base, why}: E wins over its base, F over everything (it has no ostree GRUB to return to)."""
    mig = facts.get("migration") or {}
    ost = facts.get("ostree") or {}
    if ost.get("composefs_native") or mig.get("phase") == "confirmed":
        return {"topology": "F", "base": None, "why": "booted from composefs" if ost.get("composefs_native")
                else "boot-v2 phase=confirmed"}
    base, why = base_topology(facts)
    if mig.get("phase") == "failed":
        return {"topology": "E", "base": base, "why": f"boot-v2 phase=failed in {mig.get('state_dir')}; base {base}: {why}"}
    lo = trial_leftovers(facts)
    if lo["files"] and (mig.get("state_dir") or mig.get("composefs_leftover")):
        return {"topology": "E", "base": base, "why": f"boot-v2 leftovers without a phase file; base {base}: {why}"}
    return {"topology": base, "base": base, "why": why}


UUID_RX = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
# The EFI-side grub.cfg shapes Rime knows, by the directives that make each one hand over to /boot/grub2/grub.cfg.
#   bootupd-static  bootupd's grub-static-efi.cfg (every A install): sources bootuuid.cfg beside it, searches the
#                   filesystem BOOT_UUID names, configfile <that fs>/grub2/grub.cfg (or /boot/grub2/grub.cfg)
#   grub2-stub      the stub GRUB's own installer and grub2-mkconfig write: searches a literal fs UUID, configfile
GRUB_SHAPES = {
    "bootupd-static": (("source bootuuid.cfg", r"^\s*source\s+\S*bootuuid\.cfg"),
                       ("search --fs-uuid ${BOOT_UUID}", r"^\s*search\b[^\n]*--fs-uuid\s+\"?\$\{?BOOT_UUID\}?"),
                       ("configfile .../grub.cfg", r"^\s*configfile\s+\S*grub\.cfg")),
    "grub2-stub": (("search --fs-uuid <UUID>", r"^\s*search\b[^\n]*--fs-uuid\b[^\n]*\b" + UUID_RX),
                   ("configfile .../grub.cfg", r"^\s*configfile\s+\S*grub\.cfg")),
}


def grub_shape(text):
    """(shape, target_uuid or None, {shape: [missing directive, ...]}, [GRUB commands in order of first use]).
    The target of a bootupd-static config is BOOT_UUID from bootuuid.cfg (the caller has it)."""
    text = text or ""
    missing = {name: [label for label, rx in need if not re.search(rx, text, re.M)]
               for name, need in GRUB_SHAPES.items()}
    cmds = []
    for c in re.findall(r"^\s*([A-Za-z_][\w-]*)", text, re.M):
        if c not in cmds:
            cmds.append(c)
    if not missing["bootupd-static"]:
        return "bootupd-static", None, missing, cmds
    if not missing["grub2-stub"]:
        line = next(ln for ln in text.splitlines() if re.search(GRUB_SHAPES["grub2-stub"][0][1], ln))
        return "grub2-stub", re.search(UUID_RX, line).group(0).lower(), missing, cmds
    return "unknown", None, missing, cmds


def chain_read(facts):
    """What check reads of the boot chain, so --explain can say exactly that: the ESP and EFI directory the firmware
    starts, the grub.cfg there and its shape, the filesystem it hands over to. {ok, why, esp, dir, shape, ...}"""
    boot = facts.get("boot") or {}
    out = {"ok": False, "esp": None, "dir": None, "shape": None, "target": None, "boot_uuid": boot.get("uuid")}
    esp, path = booted_loader(facts)
    if esp is None:
        cands = [e for e in facts.get("esps", []) if not is_windows_esp(e) and "fedora" in e.get("grub", {})]
        if facts.get("mode") == "live" or not cands:
            out["why"] = "the booted loader is not known (no NVRAM BootCurrent naming an ESP Rime can read)"
            return out
        esp, d = cands[0], "fedora"
        out["how"] = "no NVRAM: the only Rime ESP with \\EFI\\fedora\\grub.cfg"
    else:
        d = loader_dir(path) or "boot"
        out["how"] = f"NVRAM Boot{facts['nvram']['boot_current']} -> {path}"
    g = esp.get("grub", {}).get(d)
    if not g and d == "boot" and has_dir(esp, "fedora") and esp.get("fallback_csv"):
        # The removable path \EFI\BOOT\BOOTX64.EFI is shim with its fallback (fbx64.efi) and no GRUB beside it:
        # fallback reads \EFI\fedora\BOOTX64.CSV and starts \EFI\fedora\shimx64.efi, whose GRUB reads
        # \EFI\fedora\grub.cfg. That is how a fresh install boots before the firmware has a "Fedora" entry.
        d = "fedora"
        g = esp.get("grub", {}).get(d)
        out["how"] += " (shim fallback -> \\EFI\\fedora\\)"
    out.update(esp=esp["device"], dir=d)
    where = f"{esp['device']} \\EFI\\{d}\\grub.cfg"
    if not g:
        out["why"] = f"{esp['device']} \\EFI\\{d}\\ has no grub.cfg Rime can read"
        return out
    text = g.get("grub_cfg", "")
    shape, target, missing, cmds = grub_shape(text)
    if shape == "bootupd-static":
        target = g.get("boot_uuid")
    out.update(shape=shape, target=target, commands=cmds, sha256=hashlib.sha256(text.encode()).hexdigest(),
               lines=len(text.splitlines()))
    if shape == "unknown":
        head = " | ".join(ln.strip() for ln in text.splitlines() if ln.strip())[:240]
        out["why"] = (f"{where} ({out['lines']} lines, sha256 {out['sha256'][:16]}) has a shape Rime does not know, so it "
                      "cannot tell which filesystem GRUB reads next: commands " + (", ".join(cmds) or "none") + "; "
                      + "; ".join(f"{n} needs " + ", ".join(dict(GRUB_SHAPES[n]).keys()) + f" (missing: {', '.join(m)})"
                                  for n, m in missing.items()) + f"; it begins: {head}")
        return out
    if target != (boot.get("uuid") or "").lower():
        src = "bootuuid.cfg BOOT_UUID" if shape == "bootupd-static" else "its search line"
        out["why"] = f"{where} ({shape}) hands over to fs {target} ({src}), not /boot's filesystem {boot.get('uuid')}"
        return out
    if not boot.get("sources_custom_cfg"):
        out["why"] = "/boot/grub2/grub.cfg does not source custom.cfg"
        return out
    out["ok"] = True
    out["why"] = f"{where} ({shape}) -> fs {target} /grub2/grub.cfg -> custom.cfg"
    return out


def chain_ok(facts):
    """Does the loader that boots this machine read /boot's grub2/grub.cfg (where custom.cfg is sourced)?
    Returns (ok, why); chain_read has the detail."""
    c = chain_read(facts)
    return c["ok"], c["why"]


def boot_table(facts):
    """host.toml [boot] keys the bridge writes: the boot hook's layout, and where /boot comes from when it is its
    own partition (rime.rootfs's generator mounts it; without it NixOS would bind the btrfs top level's empty /boot)."""
    t = {"layout": "custom-cfg"}
    b = facts.get("boot") or {}
    if b.get("kind") == "partition":
        t["device"] = f"UUID={b['uuid']}"
        t["fstype"] = b.get("fstype")
    return t


def toml_str(v):
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'


def merge_boot_table(text, table):
    """TEXT (a host.toml carry wrote) with TABLE's keys set in its ONE [boot] table: replaced where carry wrote them,
    added after the header otherwise, a new [boot] at the end when there is none. Never a second [boot]."""
    lines = text.splitlines()
    hdr = next((i for i, ln in enumerate(lines) if re.fullmatch(r"\s*\[boot\]\s*(#.*)?", ln)), None)
    mine = [f"{k} = {toml_str(v)}" for k, v in table.items()]
    if hdr is None:
        return (text.rstrip("\n") + "\n\n" if text.strip() else "") + "[boot]\n" + "\n".join(mine) + "\n"
    end = next((i for i in range(hdr + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
    keep = [ln for ln in lines[hdr + 1:end]
            if not re.match(r"\s*(" + "|".join(map(re.escape, table)) + r")\s*=", ln)]
    return "\n".join(lines[:hdr + 1] + mine + keep + lines[end:]) + "\n"


def write_boot_table(path, table):
    """Merge TABLE into the [boot] of the host.toml at PATH (the one carry just wrote) and replace the file. The text
    is read BEFORE anything is opened for writing: opening it with "w" first truncates what carry wrote, and the
    machine loses its rd.luks.* arguments (no unlock), timezone, locale, keyboard, mounts and [[luks]] (the bridge
    OVMF lab's first encrypted run). Returns the text written."""
    text = merge_boot_table(read(path, "") or "", table)
    tmp = path + ".rime-bridge.tmp"
    with open(tmp, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    return text


DIVERGENCE = (
    "  divergence: @home shares every data block with the old system's home and @pre-nixos shares everything, so "
    "start costs them no data space. After the move, each file changed or added on NixOS takes new space while the "
    "old side keeps its old blocks: the data free above shrinks as home diverges, gradually. The space comes back "
    "with `rime migrate finish`, run on NixOS once it has booted well three times: it removes the old side "
    "(@pre-nixos, ostree/ and the old var/home) and the GRUB menu's ostree entries, and `rime migrate finish "
    "--dry-run` first says what it would delete and the space it should free. Until then those entries still boot "
    "the old system, with home as it was at the move.")


def space_plan(facts):
    """H9: what `start` consumes on the root btrfs, data and metadata apart, against what the filesystem has for each.
    None when the root is not btrfs; {"unmeasured": True} when `btrfs filesystem usage` could not be read.

    DATA. start installs the closure into @nix and must leave room for one mass rebuild (FLOOR_BYTES), and the old
    ostree store is counted again in case it is ever rewritten (a compaction or an update unsharing its extents from
    @pre-nixos; start masks both). Home is NOT charged: `cp -a --reflink=always` makes @home share every data extent
    with the old var/home, and the read-only @pre-nixos snapshot shares everything, so neither costs data when it is
    made. What costs data later is DIVERGENCE: every file changed or added on NixOS takes new space while the old side
    keeps the old blocks, gradually, and it comes back when the old side is removed. Charging the whole home (the
    first H9) refused every machine whose home fills more than about half its disk. Available: unused space in data
    chunks + unallocated / data ratio (= statfs free on a single-profile filesystem).

    METADATA. The reflink copies (home, and /var/lib/flatpak with it: an ostree repository of many small files, so
    counted the same way) are not free in metadata: every name in home gets a new inode, directory entries and
    file extent items in @home, every shared extent one more back-reference, and a file under one sector keeps its
    data inline in the metadata tree, so it is copied there. Metadata ENOSPC is btrfs's real failure mode (a full
    metadata space with free data). Home's metadata is estimated two ways, the larger kept:
      share     metadata used x min(1, home bytes / data used): home's part of all metadata by its size. Capped at 1:
                du counts uncompressed bytes and Used on-disk ones, and home's metadata cannot exceed all of it.
      per name  names x ENTRY_META_BYTES + bytes of files under 4 KiB: a home of many small files on a disk whose
                data is mostly large files, where the share is too small.
    Need = that x META_MARGIN, times the metadata ratio on the device (DUP writes every block twice). Available on
    the device = (unused in metadata chunks - the global reserve, which the kernel keeps for itself) x ratio + the
    unallocated space DATA did not take (metadata chunks are allocated from it). Mixed block groups (tiny
    filesystems): one pool, the per-name estimate only (the pool's Used is data and metadata together)."""
    root = facts.get("root") or {}
    if root.get("fstype") != "btrfs":
        return None
    u = root.get("usage")
    if not u:
        return {"unmeasured": True}
    home = facts.get("home") or {}
    fp = facts.get("flatpak") or {}
    trees = [home, fp] + list((facts.get("var_carry") or {}).values())
    hbytes = sum(int(t.get("bytes", 0)) for t in trees)
    entries = sum(int(t.get("entries", 0)) for t in trees)
    small = sum(int(t.get("small_bytes", 0)) for t in trees)
    store = int((facts.get("ostree") or {}).get("store_bytes", 0))
    data_ratio = float(u["data_ratio"])
    meta_ratio = float(u["meta_ratio"])
    reserve = int(u["global_reserve"])
    unalloc = int(u["unallocated"])
    p = {"floor": FLOOR_BYTES, "store": store, "home": hbytes, "entries": entries, "small_bytes": small,
         "data_ratio": data_ratio, "meta_ratio": meta_ratio, "reserve": reserve, "unallocated": unalloc,
         "mixed": bool(u.get("mixed")), "margin": META_MARGIN}
    data_need = FLOOR_BYTES + store
    per_name = entries * ENTRY_META_BYTES + small
    if p["mixed"]:
        pool_free = max(0, u["data_size"] - u["data_used"] - reserve)
        p.update(share=0, per_name=per_name, home_meta=per_name, data_need=data_need,
                 data_free=pool_free, data_avail=pool_free + unalloc / data_ratio)
        p["meta_need"] = int(per_name * META_MARGIN)
        p["meta_avail"] = max(0, p["data_avail"] - data_need)
        p["meta_need_raw"], p["meta_avail_raw"] = p["meta_need"] * data_ratio, p["meta_avail"] * data_ratio
        p["data_ok"] = data_need <= p["data_avail"]
        p["meta_ok"] = p["meta_need"] <= p["meta_avail"]
        return p
    data_free = max(0, u["data_size"] - u["data_used"])
    data_avail = data_free + unalloc / data_ratio
    data_draw_raw = max(0, data_need - data_free) * data_ratio
    used = int(u["data_used"])
    share = int(u["meta_used"] * (min(1.0, hbytes / used) if used else (1.0 if hbytes else 0.0)))
    home_meta = max(share, per_name)
    meta_need = int(home_meta * META_MARGIN)
    meta_unused = max(0, u["meta_size"] - u["meta_used"])
    meta_free = max(0, meta_unused - reserve)
    meta_need_raw = meta_need * meta_ratio
    meta_avail_raw = meta_free * meta_ratio + max(0, unalloc - data_draw_raw)
    p.update(data_need=data_need, data_free=data_free, data_avail=data_avail, data_draw_raw=data_draw_raw,
             share=share, per_name=per_name, home_meta=home_meta, meta_need=meta_need, meta_unused=meta_unused,
             meta_free=meta_free, meta_need_raw=meta_need_raw, meta_avail_raw=meta_avail_raw)
    p["data_ok"] = not data_need > data_avail
    p["meta_ok"] = not meta_need_raw > meta_avail_raw
    return p


def space_lines(p):
    """H9's two figures as check prints them and the refusals repeat them: (data, metadata), each None when there is
    no figure (the root is not btrfs, or its usage could not be read)."""
    if p is None or p.get("unmeasured"):
        return None, None
    d = (f"{p['data_avail'] / GB:.1f} GB free, {p['data_need'] / GB:.1f} GB needed: floor {p['floor'] / GB:.1f} + "
         f"old store {p['store'] / GB:.1f} (home is a reflink copy: no data at start)")
    est = (f"home's and the Flatpak apps' metadata {p['home_meta'] / GB:.2f} GB (share {p['share'] / GB:.2f}, per name "
           f"{p['per_name'] / GB:.2f}: {p['entries']} names) x margin {p['margin']:g}")
    if p["mixed"]:
        m = (f"{p['meta_avail'] / GB:.2f} GB left in the mixed data+metadata pool after data, "
             f"{p['meta_need'] / GB:.2f} GB needed: {est}")
    else:
        m = (f"{p['meta_avail_raw'] / GB:.2f} GB on the device, {p['meta_need_raw'] / GB:.2f} GB needed: {est} x ratio "
             f"{p['meta_ratio']:g}; on the device = (unused in metadata chunks {p['meta_unused'] / GB:.2f} - global "
             f"reserve {p['reserve'] / GB:.2f}) x {p['meta_ratio']:g} + unallocated {p['unallocated'] / GB:.2f} "
             f"less {p['data_draw_raw'] / GB:.2f} data takes")
    return d, m


def evaluate(facts, backup=None):
    """The verdict: (classification, refusals [(name, text)], notes [text]). Nothing here writes."""
    c = classify(facts)
    t = c["topology"]
    refusals, notes = [], []
    if t not in ACCEPTED:
        refusals.append((f"topology-{t}", f"topology {t} ({TOPOLOGY_TEXT[t]}) is not bridged in v1 (PLAN.md A10): "
                         "back up and reinstall"))
    if t == "E":
        # In check too, not only in start: rime-nixos-move downloads the payload once check passes, and a refusal in
        # start is recorded as a failed attempt that is not tried again.
        lo = trial_leftovers(facts)
        if lo["files"] or lo["nvram"] or lo["top"]:
            refusals.append(("e-repair-pending", "run `rime migrate repair-e --confirm` first (D3)"))
    root = facts.get("root") or {}
    if root.get("locked"):
        refusals.append(("root-locked", "the root is inside LUKS and was not opened (--disk mode)"))
    elif root.get("fstype") != "btrfs":
        refusals.append(("root-not-btrfs", f"the root filesystem is {root.get('fstype')}, not btrfs (D2)"))
    if root.get("luks") and facts.get("keymap", "us") != "us":
        refusals.append(("luks-keymap", f"LUKS with the console keymap {facts.get('keymap')}: not proven to unlock "
                         "under NixOS yet (D2)"))
    nv = facts.get("nvram") or {}
    if nv.get("secure_boot_error"):
        refusals.append(("secureboot-unreadable", f"whether Secure Boot is on cannot be read ({nv['secure_boot_error']}),"
                         " so whether this computer would start Rime OS on NixOS's kernel cannot be checked; nothing was "
                         "changed. Check `mokutil --sb-state`, then check again"))
    if nv.get("secure_boot") is True and nv.get("rime_key") != "enrolled":
        why = ("this computer's MokListRT and db were read, and the key is in neither" if nv.get("rime_key") == "absent"
               else "this computer's MokListRT and db could not be read (no list, or a list that does not parse), so "
               "the key cannot be found in them")
        refusals.append(("secureboot-key-not-enrolled", "Secure Boot is on and the Rime OS signing key "
                         f"({MOK_CERT}) is not known to be trusted by this computer: {why} "
                         f"(rime_key: {nv.get('rime_key')}). Its firmware would refuse to start Rime OS on NixOS. Enrol "
                         f"the key yourself (`sudo mokutil --import {MOK_CERT}`, restart and confirm it in the blue MOK "
                         "screen) or turn Secure Boot off, then check again"))
    if not (facts.get("signer") or {}).get("renamed_known"):
        refusals.append(("renamed-signer", "this system never took the release that knows the renamed signer "
                         f"{RENAMED_SIGNER} ({(facts.get('signer') or {}).get('evidence')}); update bootc first"))
    if t in ACCEPTED:
        ok, why = chain_ok(facts)
        (notes if ok else refusals).append(why if ok else ("boot-chain-unverified", why))
        le = facts.get("loader_esp")  # live mode only: the ESP the automatic fallback is armed on (B1)
        if le is not None:
            esp = next((e for e in facts.get("esps", []) if le.get("partuuid") and e.get("partuuid") == le["partuuid"]),
                       None)
            if esp is None:
                refusals.append(("fallback-unavailable", "the boot loader did not say which ESP it started from (no "
                                 "LoaderDevicePartUUID, or no ESP with that PARTUUID), so the automatic fallback to "
                                 "this system cannot be armed: update bootc first, or reinstall"))
            elif is_windows_esp(esp):
                refusals.append(("fallback-windows-esp", f"the boot loader starts from {esp['device']}, which holds "
                                 "Windows Boot Manager; Rime never writes Windows' ESP, so the automatic fallback to "
                                 "this system cannot be armed: reinstall Rime OS with its own ESP"))
        b = facts.get("boot") or {}
        if b.get("kind") == "partition":
            # The installer's LUKS layout (installer/rime-install): /boot is ext4 on its own partition. start records
            # it in host.toml [boot] device/fstype and rime.rootfs's generator mounts it at /boot on NixOS.
            if b.get("fstype") not in BOOT_PART_FSTYPES or not b.get("uuid"):
                refusals.append(("boot-partition-fstype", f"/boot is a {b.get('fstype')} partition (uuid "
                                 f"{b.get('uuid')}): the bridge hands only {'/'.join(BOOT_PART_FSTYPES)} with a "
                                 "UUID to NixOS"))
            else:
                notes.append(f"/boot is its own {b['fstype']} partition UUID={b['uuid']}: host.toml [boot] device "
                             "records it and NixOS mounts it at /boot (rime.rootfs)")
        elif b.get("kind") != "top-level-dir":
            refusals.append(("boot-unknown", "/boot is neither a directory of the root btrfs nor a partition"))
    plan = space_plan(facts)
    data_line, meta_line = space_lines(plan)
    if plan is not None and plan.get("unmeasured"):
        refusals.append(("space-unmeasured", "`btrfs filesystem usage -b` of the root could not be read, so the data "
                         "and metadata the move needs cannot be checked (H9)"))
    elif plan is not None:
        if not plan["data_ok"]:
            refusals.append(("free-space", f"data: {data_line} (H9)"))
        if not plan["meta_ok"]:
            refusals.append(("metadata-space", f"metadata: {meta_line} (H9)"))
    refusals += layout_refusals(facts)
    for s in facts.get("existing_subvols", []):
        refusals.append(("already-started", f"subvolume {s} already exists (left by a move that was taken back: "
                         "`sudo rime migrate cleanup` shows what is in it and deletes it)"))
    if backup is not None:
        b = backup
        if not b.get("exists"):
            refusals.append(("backup-missing", f"backup destination {b['path']} is not a directory"))
        elif b.get("disk") and b.get("disk") == root.get("disk"):
            refusals.append(("backup-same-disk", f"backup destination {b['path']} is on {b['disk']}, the disk "
                             "being migrated"))
        elif int(b.get("free_bytes", 0)) < int((facts.get("home") or {}).get("bytes", 0)) + GB:
            refusals.append(("backup-too-small", f"backup destination has {b['free_bytes'] / GB:.1f} GB free, home "
                             f"is {facts['home']['bytes'] / GB:.1f} GB"))
    home = facts.get("home") or {}
    if home.get("nested_subvolumes"):
        refusals.append(("home-nested-subvolume", "home holds btrfs subvolumes of its own ("
                         + ", ".join(shown(p) for p in home["nested_subvolumes"]) + "): neither the copy of home nor "
                         "a backup crosses into them, so their files would be left behind: move their files into "
                         "ordinary directories (or delete them) first"))
    if backup is None and home.get("in_top_level") is False:
        refusals.append(("home-subvolume-needs-backup", "home is its own btrfs subvolume, so the @pre-nixos snapshot "
                         "(the restore point when there is no --backup) would not hold it: give --backup DIR off "
                         "this disk"))
    elif backup is None and root.get("fstype") == "btrfs" and "home" in facts and (
            home.get("in_top_level") is None or home.get("nested_subvolumes") is None):
        notes.append("could not read how home sits in the btrfs subvolumes: start checks it again and its restore "
                     "test refuses a home the @pre-nixos snapshot does not hold")
    if t == "E":
        lo = trial_leftovers(facts)
        if lo["files"] or lo["nvram"] or lo["top"]:
            notes.append("topology E repair pending: " + ", ".join(
                [f"{x['esp']}:{x['path']}" for x in lo["files"]] + [f"Boot{n}" for n in lo["nvram"]]
                + [f"/{n} (btrfs top level)" for n in lo["top"]]))
    return c, refusals, notes


def backup_facts(path, devs=None):
    b = {"path": path, "exists": os.path.isdir(path)}
    if not b["exists"]:
        return b
    st = os.statvfs(path)
    b["free_bytes"] = st.f_bavail * st.f_frsize
    r = run(["findmnt", "-n", "-J", "-o", "SOURCE,FSTYPE", "--target", path], check=False)
    if r.returncode == 0:
        src = re.sub(r"\[.*\]$", "", json.loads(r.stdout)["filesystems"][0]["source"])
        devs = devs if devs is not None else lsblk()
        real = os.path.realpath(src)
        d = next((x for x in devs if x["name"] == src or os.path.realpath(x["name"]) == real), None)
        b["device"] = d["name"] if d else src
        b["disk"] = disk_of(devs, d["name"]) if d else None
    return b


def report(facts, c, refusals, notes, explain):
    lines = [f"topology: {c['topology']}" + (f" (on {c['base']})" if c["topology"] == "E" else "")
             + f" - {TOPOLOGY_TEXT[c['topology']]}"]
    if explain:
        lines.append(f"  why: {c['why']}")
        r = facts.get("root") or {}
        lines.append(f"  root: {r.get('device')} {r.get('fstype')} label={r.get('label')} uuid={r.get('uuid')}"
                     + (f" in LUKS {r['luks'].get('device')}" if r.get("luks") else ""))
        b = facts.get("boot") or {}
        lines.append(f"  /boot: {b.get('kind')}" + (f" {b.get('device')} {b.get('fstype')}" if b.get("kind") == "partition"
                                                     else "") + f" uuid={b.get('uuid')} loader->{b.get('loader_link')} "
                     f"custom.cfg sourced={b.get('sources_custom_cfg')}")
        ch = chain_read(facts)
        lines.append(f"  boot chain: {ch.get('how', 'not read')}; reads {ch.get('esp')} \\EFI\\{ch.get('dir')}\\grub.cfg"
                     f" shape={ch.get('shape')} -> fs {ch.get('target')}; /boot fs {ch.get('boot_uuid')}: "
                     + ("verified" if ch["ok"] else "boot-chain-unverified"))
        for e in facts.get("esps", []):
            for d, g in sorted(e.get("grub", {}).items()):
                sh, tg, _, cm = grub_shape(g.get("grub_cfg"))
                lines.append(f"    {e['device']} \\EFI\\{d}\\grub.cfg: {sh}, target "
                             f"{g.get('boot_uuid') if sh == 'bootupd-static' else tg}, commands {','.join(cm) or 'none'}")
        for e in facts.get("esps", []):
            lines.append(f"  ESP {e['device']} on {e['disk']}: EFI/{{{','.join(e['dirs'])}}}"
                         + (" (Windows ESP)" if is_windows_esp(e) else ""))
        nv = facts.get("nvram") or {}
        if nv.get("available"):
            lines.append(f"  NVRAM: BootCurrent {nv.get('boot_current')} BootOrder {','.join(nv.get('boot_order'))} "
                         f"SecureBoot {nv.get('secure_boot')}")
            for k, v in sorted(nv.get("entries", {}).items()):
                lines.append(f"    Boot{k} {v.get('label')!r} {v.get('path')} part {v.get('partuuid')}")
        m = facts.get("migration") or {}
        lines.append(f"  boot-v2: phase={m.get('phase')} state={m.get('state_dir')} composefs/={m.get('composefs_leftover')}")
        lines.append(f"  signer: renamed signer known={facts.get('signer', {}).get('renamed_known')} "
                     f"({facts.get('signer', {}).get('evidence')})")
    plan = space_plan(facts)
    data_line, meta_line = space_lines(plan)
    if plan is None:
        lines.append("space: the root is not btrfs (no figure)")
    elif plan.get("unmeasured"):
        lines.append("space: `btrfs filesystem usage -b` could not be read (no figure)")
    else:
        lines.append(f"space: data {data_line}")
        lines.append(f"space: metadata {meta_line}")
    if explain and plan is not None and not plan.get("unmeasured"):
        lines.append(DIVERGENCE)
    # With --backup, start's first step copies all of home off the disk: its destination is checked against this.
    lines.append(f"home: {facts.get('home', {}).get('bytes', 0) / GB:.2f} GB")
    if facts.get("backup"):
        b = facts["backup"]
        lines.append(f"backup: {b['path']} on {b.get('disk')}, {b.get('free_bytes', 0) / GB:.1f} GB free")
    else:
        lines.append(f"backup: none (optional: --backup DIR, off this disk). {RESTORE_POINT}")
    for n in notes:
        lines.append(f"note: {n}")
    for name, text in refusals:
        lines.append(f"REFUSED [{name}] {text}")
    lines.append("verdict: " + ("REFUSED " + " ".join(f"[{n}]" for n, _ in refusals) if refusals else
                                f"topology {c['topology']} can be bridged (sudo rime migrate start)"))
    return "\n".join(lines) + "\n"


# ── private mount namespace ─────────────────────────────────────────────────────────────────────────────────────


def in_private_namespace(argv):
    """Re-run this command in a private mount namespace: every mount it makes goes away when it exits."""
    if os.environ.get("RIME_MIGRATE_NS") == "1":
        return
    env = dict(os.environ, RIME_MIGRATE_NS="1")
    os.execvpe("unshare", ["unshare", "--mount", "--propagation", "private", "--",
                           sys.executable, "-I", os.path.abspath(__file__), *argv], env)


RESTORE_POINT = ("The restore point is the read-only @pre-nixos snapshot start takes of the old system and home, on "
                 "this disk, restore-tested after it is taken. It costs no space at the move, it does not survive "
                 "the disk failing, and `rime migrate finish` deletes it.")


def gather(a):
    facts = collect_disks(a.disk) if a.disk else collect_live()
    if facts.get("root", {}).get("fstype") == "btrfs" and not a.disk:
        facts["existing_subvols"] = existing_subvols(facts["root"]["device"])
        if facts.get("var_fsroot") and isinstance(facts.get("home"), dict):
            facts["home"].update(home_in_top_level(facts["root"]["device"], facts["var_fsroot"]))
    if not a.disk:
        facts["loader_esp"] = {"partuuid": loader_partuuid()}
    if getattr(a, "backup", None):
        facts["backup"] = backup_facts(a.backup)
    return facts


def existing_subvols(dev):
    m = Mounts()
    try:
        top = m.ro(dev, "btrfs", "subvolid=5")
        return [s for s in SUBVOLS + ("@pre-nixos",) if top and os.path.exists(os.path.join(top, s))]
    finally:
        m.close()


def home_in_top_level(dev, var_fsroot):
    """home_layout of the live system: its btrfs top level mounted read-only for the look."""
    m = Mounts()
    try:
        top = m.ro(dev, "btrfs", "subvolid=5")
        return home_layout(top, var_fsroot) if top else {"in_top_level": None, "nested_subvolumes": None}
    finally:
        m.close()


def home_layout(top, var_fsroot):
    """How home sits in the btrfs subvolumes under TOP (the top level, mounted): in_top_level is True when home is in
    the top level's own subvolume (so a snapshot of the top level holds it), False when it, /var or anything between
    is a subvolume of its own; nested_subvolumes lists the subvolumes inside home (a snapshot holds an empty
    placeholder for each, and `cp --one-file-system` does not enter them). None when it cannot be read."""
    home_rel = var_fsroot.strip("/") + "/home"
    in_top = same_subvolume(top, os.path.join(top, home_rel))
    paths = subvolume_paths(top)
    if paths is None:
        return {"in_top_level": in_top, "nested_subvolumes": None}
    if any(home_rel == p or home_rel.startswith(p + "/") for p in paths):
        in_top = False
    return {"in_top_level": in_top, "nested_subvolumes": sorted("/" + p for p in paths if p.startswith(home_rel + "/"))}


def subvolume_paths(top):
    """Every subvolume's path relative to the top level TOP (`btrfs subvolume list`), None when it cannot be listed."""
    r = run(["btrfs", "subvolume", "list", top], check=False)
    if r.returncode:
        return None
    return [p for p in (ln.partition(" path ")[2] for ln in r.stdout.splitlines()) if p]


# The empty directory a btrfs snapshot holds in place of a nested subvolume is inode 2 (no other file or directory
# is). Measured on 7.2: its st_dev is not the snapshot's either, but the inode is what btrfs defines.
BTRFS_EMPTY_SUBVOL_INO = 2


def same_subvolume(top, path):
    """PATH is in TOP's btrfs subvolume: the same st_dev (every subvolume has its own) and PATH is not the placeholder
    a snapshot leaves for a nested subvolume. None when either cannot be read."""
    try:
        a, b = os.stat(top), os.stat(path)
    except OSError:
        return None
    return a.st_dev == b.st_dev and b.st_ino != BTRFS_EMPTY_SUBVOL_INO


def shown(path):
    """PATH for a message: control and other unprintable characters escaped, so a file name cannot write to the
    terminal of whoever runs this."""
    return "".join(c if c.isprintable() else (f"\\x{ord(c):02x}" if ord(c) < 0x100 else f"\\u{ord(c):04x}")
                   for c in str(path))


def spread(items, k):
    """Up to K of ITEMS spread evenly over all of them, the first and the last included."""
    n = len(items)
    if n <= k:
        return list(items)
    if k == 1:
        return [items[0]]
    return [items[i * (n - 1) // (k - 1)] for i in range(k)]


def start_record():
    """The record a start leaves (STATE/state.json): None when there is none, {"unreadable": why} when it cannot be
    read as JSON."""
    p = os.path.join(STATE, "state.json")
    try:
        with open(p) as f:
            rec = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        return {"unreadable": str(e)}
    return rec if isinstance(rec, dict) else {"unreadable": "not a JSON object"}


def record_refusal(rec):
    """The refusal a start record means, or None. The same rule, read the same way, as the bootc side's `rime` for its
    own verbs (rimed/rime/src/nixos_bridge.rs `classify`) and rime-update-check (readiness release): `done` set (not
    null) is a finished move; otherwise a start that undid itself (`failed` PRESENT, whatever its text, and the last
    step "rolled back") allows another; any other record, and an unreadable one, refuses by name. (`failed` is the
    exception's text, which is "" for a Ctrl-C: reading it as a truth value refused a start that had rolled back.)"""
    p = os.path.join(STATE, "state.json")
    if rec is None:
        return None
    if "unreadable" in rec:
        return ("start-record-unreadable", f"{p} cannot be read ({rec['unreadable']}); look at it before anything else")
    steps = rec.get("steps")
    steps = steps if isinstance(steps, list) else []
    last = steps[-1] if steps else "none"
    if rec.get("done") is not None:
        return ("already-moved", f"{p}: this machine was moved to NixOS on {rec['done']}; boot the Rime (NixOS) entry")
    if "failed" in rec and last == "rolled back":
        return None
    return ("start-unfinished", f"{p}: a start reached step {last!r} and neither finished nor rolled itself back; "
            "nothing new is started over it")


def cmd_check(a):
    facts = gather(a)
    c, refusals, notes = evaluate(facts, facts.get("backup"))
    rec = start_record()
    if record_refusal(rec):
        refusals.append(record_refusal(rec))
    preview = None
    if getattr(a, "payload", None):
        try:
            # --json is read by programs (rime-nixos-move): stdout carries the report and nothing else, so the
            # payload's own "signed by" line goes to stderr there.
            with Payload(a.payload) as pf:
                with contextlib.redirect_stdout(sys.stderr if a.json else sys.stdout):
                    man = verify_payload(pf)
                if a.explain and not a.disk:
                    rc, text = carry_preview(pf, man)
                    preview = {"rc": rc, "text": text}
                    if rc:
                        refusals.append(("carry-refused", f"rime-hostlayer carry --plan exited {rc} (its report "
                                         "below)"))
        except Refused as e:
            refusals.append((e.name, str(e)))
    if a.json:
        print(json.dumps({"facts": facts, "classification": c, "space": space_plan(facts), "refusals": [{"name": n, "text": t} for n, t in refusals],
                          "notes": notes, "chain": chain_read(facts), "carry_preview": preview,
                          "start_record": rec}, indent=1, sort_keys=True))
    else:
        sys.stdout.write(report(facts, c, refusals, notes, a.explain))
        if preview is not None:
            sys.stdout.write("\nthe /etc carry start would run (rime-hostlayer carry --plan; nothing written). "
                             "LEFT BEHIND is what does not come over:\n"
                             + "".join(f"  | {ln}\n" for ln in preview["text"].splitlines()))
    return EXIT_REFUSED if refusals else EXIT_OK


# ── repair-e (X1) ────────────────────────────────────────────────────────────────────────────────────────────────

FS_IOC_GETFLAGS, FS_IOC_SETFLAGS, FS_IMMUTABLE_FL = 0x80086601, 0x40086602, 0x10


def efivar_delete(name):
    p = os.path.join(EFIVARS, f"{name}-{EFI_GLOBAL}")
    fd = os.open(p, os.O_RDONLY)
    try:
        buf = bytearray(struct.pack("i", 0))
        fcntl.ioctl(fd, FS_IOC_GETFLAGS, buf)
        flags = struct.unpack("i", buf)[0] & ~FS_IMMUTABLE_FL
        fcntl.ioctl(fd, FS_IOC_SETFLAGS, struct.pack("i", flags))
    except OSError:
        pass
    finally:
        os.close(fd)
    os.unlink(p)


def is_subvolume(path):
    """A btrfs subvolume's root directory has inode 256."""
    try:
        return os.lstat(path).st_ino == 256 and stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def archive_trial_top(top, arch_rel):
    """repair-e: MOVE the trial's /composefs and /state out of the btrfs top level TOP into TOP/ARCH_REL (the archive
    directory under /var/lib/rime/boot-migrate). Decided: archive, never delete (docs/nixos/bridge.md): the trial's
    /state holds the /etc and /var it ran with, which may hold what the user wrote while it ran, and a rename in the
    same btrfs costs no space and no time. Across a subvolume boundary (EXDEV) the tree is reflink-copied, compared
    and only then removed. Returns [{name, to, how}]."""
    moved = []
    for name in TRIAL_TOP:
        src = os.path.join(top, name)
        if not os.path.lexists(src):
            continue
        dst = os.path.join(top, arch_rel, name)
        os.makedirs(os.path.dirname(dst), mode=0o700, exist_ok=True)
        if os.path.lexists(dst):
            raise Failed(f"{dst} already exists")
        try:
            os.rename(src, dst)
            how = "renamed"
        except OSError as e:
            if e.errno != errno.EXDEV:
                raise
            run(["cp", "-a", "--reflink=auto", src, dst])
            if tree_sums(src) != tree_sums(dst):
                raise Failed(f"the archive copy of /{name} does not match the original; the original is kept")
            if is_subvolume(src):
                run(["btrfs", "subvolume", "delete", src])
            else:
                shutil.rmtree(src)
            how = "copied (reflink), compared, original removed"
        moved.append({"name": name, "to": "/" + os.path.join(arch_rel, name), "how": how})
    return moved


def mount_top_rw(facts):
    """The root btrfs top level (subvolid=5), read-write, in this process's private mount namespace."""
    root = facts["root"]
    dev = root["luks"]["mapper"] if root.get("luks") else root["device"]
    top = "/run/rime-migrate/top"
    os.makedirs(top, exist_ok=True)
    if not os.path.ismount(top):
        mount("-o", "subvolid=5", dev, top)
    return top


def cmd_repair_e(a):
    facts = collect_live()
    c = classify(facts)
    if c["topology"] != "E":
        raise Refused("not-topology-E", f"this machine is topology {c['topology']}; repair-e is for topology E only")
    lo = trial_leftovers(facts)
    nv = facts["nvram"]
    protected = set(nv.get("boot_order", [])) | {nv.get("boot_current")}
    for n in lo["nvram"]:
        if n in protected:
            raise Refused("trial-entry-in-use", f"Boot{n} (the trial's systemd-boot) is in BootOrder or booted this "
                          "machine; refusing to delete it")
    phase_before = facts["migration"]
    print(f"topology E (on {c['base']}); the failed trial left:")
    for x in lo["files"]:
        print(f"  {x['esp']}: \\{x['path'].replace('/', chr(92))}\\")
    for n in lo["nvram"]:
        e = nv["entries"][n]
        print(f"  NVRAM Boot{n} {e['label']!r} {e['path']} (not in BootOrder)")
    for n in lo["top"]:
        print(f"  /{n} in the btrfs top level (moved into the archive, not deleted)")
    if not lo["files"] and not lo["nvram"] and not lo["top"]:
        print("  nothing: the repair has already run")
        return EXIT_OK
    if not a.confirm:
        print("nothing written; run again with --confirm to archive these (the ESP files and the NVRAM entry are then "
              "deleted, /composefs and /state are moved into the archive)")
        return EXIT_OK
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    arch = os.path.join("/var/lib/rime/boot-migrate", f"archive-{ts}")
    os.makedirs(arch, mode=0o700)
    manifest = {"at": ts, "topology": c, "files": [], "nvram": {}, "phase": phase_before.get("phase"), "top": []}
    for n in lo["nvram"]:
        with open(os.path.join(EFIVARS, f"Boot{n}-{EFI_GLOBAL}"), "rb") as f:
            raw = f.read()
        with open(os.path.join(arch, f"Boot{n}.efivar"), "wb") as f:
            f.write(raw)
        manifest["nvram"][n] = nv["entries"][n] | {"sha256": hashlib.sha256(raw).hexdigest()}
    devs = {e["device"]: e for e in facts["esps"]}
    for dev in sorted({x["esp"] for x in lo["files"]}):
        if is_windows_esp(devs[dev]):
            raise Refused("windows-esp", f"{dev} is a Windows ESP")
        mnt = tempfile.mkdtemp(prefix="rime-migrate-esp-")
        run(["mount", "-t", "vfat", "-o", "rw,umask=0077", dev, mnt])
        try:
            for x in [x for x in lo["files"] if x["esp"] == dev]:
                src = find_ci(mnt, x["path"])
                dst = os.path.join(arch, "esp", os.path.basename(dev), x["path"])
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copytree(src, dst) if os.path.isdir(src) else shutil.copy2(src, dst)
                for d, _, fs in os.walk(dst):
                    for fn in fs:
                        p = os.path.join(d, fn)
                        manifest["files"].append({"path": os.path.relpath(p, arch), "sha256": sha256_file(p)})
            for x in [x for x in lo["files"] if x["esp"] == dev]:
                # The archive is read back before the ESP copy goes.
                src = find_ci(mnt, x["path"])
                for d, _, fs in os.walk(src):
                    for fn in fs:
                        rel = os.path.relpath(os.path.join(d, fn), mnt)
                        arc = os.path.join(arch, "esp", os.path.basename(dev), x["path"],
                                           os.path.relpath(os.path.join(d, fn), src))
                        if sha256_file(arc) != sha256_file(os.path.join(mnt, rel)):
                            raise Failed(f"archive of {rel} does not match the ESP")
                shutil.rmtree(src) if os.path.isdir(src) else os.unlink(src)
            os.sync()
        finally:
            run(["umount", mnt], check=False)
            os.rmdir(mnt)
    if lo["top"]:
        top = mount_top_rw(facts)
        var_rel = facts["var_fsroot"].strip("/")
        manifest["top"] = archive_trial_top(top, os.path.join(var_rel, os.path.relpath(os.path.realpath(arch), "/var")))
        for m in manifest["top"]:
            print(f"moved /{m['name']} -> {m['to']} ({m['how']})")
        os.sync()
    with open(os.path.join(arch, "manifest.json"), "w") as f:
        json.dump(manifest, f, indent=1, sort_keys=True)
    for n in lo["nvram"]:
        efivar_delete(f"Boot{n}")
        print(f"deleted NVRAM Boot{n}")
    after = migration_facts("/var", None)
    if after.get("phase") != phase_before.get("phase"):
        raise Failed(f"phase changed from {phase_before.get('phase')} to {after.get('phase')}")
    print(f"archived to {arch}; phase={after.get('phase')} kept")
    return EXIT_OK


# ── key-export (D2 backup rule: the LUKS header and the backup keys leave the disk) ───────────────────────────────

KEYS_NOT_EXPORTED = (
    "the LUKS recovery key: the installer showed it once and never stored it (installer/rime-install shreds its "
    "copy), so no program can export it; it is wherever it was written down",
    "a TPM2 enrolment: it is bound to this machine's TPM and cannot leave it (the LUKS header above holds the "
    "keyslot, the TPM holds the secret)",
)


def export_keys(dest, facts):
    """key-export into DEST (created, 0700): the LUKS2 header (luksHeaderBackup, then luksDump of the BACKUP FILE,
    which must name the volume's UUID) and rime backup's keys/ and recipients/. Returns the manifest it writes."""
    os.makedirs(dest, mode=0o700)
    man = {"luks": None, "backup_keys": {}, "not_exported": list(KEYS_NOT_EXPORTED)}
    luks = (facts.get("root") or {}).get("luks")
    if luks and luks.get("device"):
        hdr = os.path.join(dest, "luks-header.img")
        run(["cryptsetup", "luksHeaderBackup", luks["device"], "--header-backup-file", hdr])
        dump = run(["cryptsetup", "luksDump", hdr]).stdout
        if luks.get("uuid") and luks["uuid"].lower() not in dump.lower():
            raise Failed(f"the LUKS header backup does not name the volume's UUID {luks['uuid']}")
        with open(os.path.join(dest, "luks-dump.txt"), "w") as f:
            f.write(dump)
        man["luks"] = {"device": luks["device"], "uuid": luks.get("uuid"), "file": "luks-header.img",
                       "sha256": sha256_file(hdr)}
        print(f"keys: LUKS header of {luks['device']} written and read back (luksDump)", flush=True)
    for sub in ("keys", "recipients"):
        src = os.path.join(BACKUP_KEYS_ROOT, sub)
        if os.path.isdir(src):
            dst = os.path.join(dest, "rime-backup", sub)
            shutil.copytree(src, dst, symlinks=True)
            man["backup_keys"].update(tree_sums(os.path.join(dest, "rime-backup"), [sub]))
    print(f"keys: rime backup {len(man['backup_keys'])} key file(s) copied", flush=True)
    with open(os.path.join(dest, "keys.json"), "w") as f:
        json.dump(man, f, indent=1, sort_keys=True)
    with open(os.path.join(dest, "README.txt"), "w") as f:
        f.write("Rime OS keys, exported by rime migrate key-export.\n\n"
                "luks-header.img  restore with: cryptsetup luksHeaderRestore <device> --header-backup-file luks-header.img\n"
                "rime-backup/     copy back to /var/lib/rime-backup/ (root, 0700) to read backups made on this machine\n\n"
                "NOT in this directory:\n" + "".join(f"  - {t}\n" for t in KEYS_NOT_EXPORTED))
    os.sync()
    return man


def cmd_key_export(a):
    facts = collect_live()
    b = backup_facts(a.to)
    if not b.get("exists"):
        raise Refused("backup-missing", f"{a.to} is not a directory")
    if b.get("disk") and b["disk"] == (facts.get("root") or {}).get("disk"):
        raise Refused("backup-same-disk", f"{a.to} is on {b['disk']}, the disk whose keys these are")
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = os.path.join(a.to, f"rime-keys-{ts}")
    man = export_keys(dest, facts)
    print(f"exported to {dest}: LUKS header {'yes' if man['luks'] else 'no (the root is not in LUKS)'}, "
          f"{len(man['backup_keys'])} backup key file(s); not exportable: the recovery key, a TPM2 binding")
    return EXIT_OK


# ── start ─────────────────────────────────────────────────────────────────────────────────────────────────────────


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def tree_sums(base, rels=None):
    """sha256 of every regular file and the target of every link under BASE (or of the RELS within it)."""
    out = {}
    roots = [os.path.join(base, r) for r in rels] if rels else [base]
    for r in roots:
        if os.path.islink(r):
            out[os.path.relpath(r, base)] = "->" + os.readlink(r)
            continue
        if os.path.isfile(r):
            out[os.path.relpath(r, base)] = sha256_file(r)
            continue
        for d, dirs, fs in os.walk(r):
            for n in fs + [x for x in dirs if os.path.islink(os.path.join(d, x))]:
                p = os.path.join(d, n)
                out[os.path.relpath(p, base)] = "->" + os.readlink(p) if os.path.islink(p) else sha256_file(p)
    return out


def custom_outside_block(text):
    """sha256 of custom.cfg without the boot hook's own block and the fallback's two blocks: everything else in it
    belongs to the user."""
    text = re.sub(r"### BEGIN rime-boot.*?### END rime-boot ###\n?", "", text, flags=re.S)
    text = re.sub(r"### BEGIN rime-migrate-fallback(-apply)? ###.*?### END rime-migrate-fallback(-apply)? ###\n?", "",
                  text, flags=re.S)
    return hashlib.sha256(text.encode()).hexdigest()


def containment_diff(before, after):
    """H8: what changed between two containment snapshots ({} = nothing it must not touch)."""
    diff = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    return {k: sorted(x for x in set(before.get(k) or {}) ^ set(after.get(k) or {}) | {
        x for x in set(before.get(k) or {}) & set(after.get(k) or {}) if before[k][x] != after[k][x]})[:5]
            if isinstance(before.get(k), dict) or isinstance(after.get(k), dict)
            else [before.get(k), after.get(k)] for k in diff}


def containment_snapshot(top, facts):
    """H8: what the bridge must leave byte for byte: ostree's /boot (loader, entries, kernels, grub.cfg and
    bootuuid.cfg) and every file on every ESP. custom.cfg is compared outside the Rime block only."""
    boot = os.path.join(top, "boot") if facts["boot"]["kind"] == "top-level-dir" else "/boot"
    snap = {"boot": {k: v for k, v in tree_sums(boot).items()
                     if not k.startswith(("rime/", "grub2/rime-nixos.cfg", "grub2/custom.cfg", "lost+found"))}}
    snap["custom_outside_block"] = custom_outside_block(read(os.path.join(boot, "grub2/custom.cfg"), ""))
    snap["deployments"] = deployment_dirs(top)
    m = Mounts()
    try:
        devs = lsblk()
        for d in machine_esps(devs):
            # read where it is already mounted (a second, read-only mount of an ESP held read-write is refused:
            # "would change RO state"), else through a read-only mount of its own
            held = [q for q in (d.get("mountpoints") or []) if q and os.path.isdir(q)]
            p = held[0] if held else m.ro(d["name"], "vfat")
            if not p:
                # an ESP that cannot be read is not an ESP unchanged: never compared as None on both sides
                raise Refused("esp-unreadable", f"the ESP {d['name']} cannot be read ({m.error}), so the "
                              "containment check cannot show the move leaves it unchanged; nothing was kept")
            # EFI/rime/boot.env is the one file the move writes on an ESP (the fallback's count); GRUB and
            # rime-boot write it at every start from then on
            snap["esp:" + d["name"]] = {k: v for k, v in tree_sums(p).items() if k.lower() != "efi/rime/boot.env"}
    finally:
        m.close()
    return snap


def fsck_gate(top, facts, stage):
    """H8: ostree fsck clean, btrfs device stats zero and a read-only scrub clean. Raises Failed on any error."""
    out = {}
    r = run(["ostree", "fsck", "--repo", "/sysroot/ostree/repo" if os.path.isdir("/sysroot/ostree/repo")
             else os.path.join(top, "ostree/repo")], check=False)
    out["ostree_fsck"] = {"rc": r.returncode, "tail": (r.stdout + r.stderr).strip().splitlines()[-3:]}
    r2 = run(["btrfs", "device", "stats", "-c", top], check=False)
    out["device_stats"] = {"rc": r2.returncode, "nonzero": [ln for ln in r2.stdout.splitlines()
                                                             if not ln.rstrip().endswith(" 0")]}
    r3 = run(["btrfs", "scrub", "start", "-B", "-r", top], check=False)
    out["scrub"] = {"rc": r3.returncode, "tail": (r3.stdout + r3.stderr).strip().splitlines()[-4:]}
    print(f"fsck gate ({stage}): ostree fsck rc={r.returncode}, device stats rc={r2.returncode}, "
          f"scrub rc={r3.returncode}", flush=True)
    if r.returncode or r2.returncode or r3.returncode:
        raise Failed(f"fsck containment gate failed {stage}: {json.dumps(out)}")
    return out


def do_backup(dest, facts, var_home):
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    d = os.path.join(dest, f"rime-migrate-backup-{ts}")
    os.makedirs(d, mode=0o700)
    print(f"backup: home -> {d}/home", flush=True)
    run(["cp", "-a", "--one-file-system", var_home + "/.", os.path.join(d, "home")], capture=False)
    os.makedirs(os.path.join(d, "system"), mode=0o700)
    run(["tar", "-C", "/", "-cf", os.path.join(d, "system/etc.tar"), "etc"], check=False)
    with open(os.path.join(d, "system/facts.json"), "w") as f:
        json.dump(facts, f, indent=1, sort_keys=True)
    # The restore test: a sample of files read back from the destination, compared with the source.
    files = []
    for root, _, fs in os.walk(var_home):
        for n in fs:
            p = os.path.join(root, n)
            if os.path.isfile(p) and not os.path.islink(p):
                files.append(p)
    files.sort()
    sample = spread(files, 64)
    bad = [p for p in sample if sha256_file(p) != sha256_file(os.path.join(d, "home", os.path.relpath(p, var_home)))]
    if bad:
        raise Failed(f"backup restore test failed for {len(bad)} of {len(sample)} files: "
                     + ", ".join(shown(p) for p in bad[:3]))
    print(f"backup: restore test {len(sample)} of {len(files)} files read back equal", flush=True)
    export_keys(os.path.join(d, "keys"), facts)
    with open(os.path.join(d, "RESTORE-TESTED"), "w") as f:
        f.write(f"{len(sample)} of {len(files)} files compared equal at {ts}\n")
    os.sync()
    return d


def test_restore_point(snap, var_fsroot, live_home, sample=64):
    """The restore test when there is no off-disk backup: home in the read-only snapshot SNAP is real (in the
    snapshot's own subvolume, not an empty placeholder left by a nested subvolume) and reads back equal to the live
    home. The live home keeps changing while start runs (the machine is in use), so a sampled file is compared only
    when its size and mtime are still the snapshot's, before and after it is read; others count as changed since,
    not as failures. At least one file must compare equal when home has any, and an empty home in the snapshot
    passes only when the live home is empty too. A subvolume nested in home (an empty placeholder in the snapshot)
    fails it: the snapshot does not hold that part of home."""
    snap_home = os.path.join(snap, var_fsroot.lstrip("/"), "home")
    if not os.path.isdir(snap_home) or not same_subvolume(snap, snap_home):
        raise Failed(f"the restore point {snap} does not hold home ({snap_home})")
    files, nested = [], []
    for root, dirs, fs in os.walk(snap_home):
        # os.walk lists a link to a directory with the directories (and does not enter it). The link is a name in
        # the snapshot's own subvolume, never a placeholder; followed, it lands wherever it points (an absolute
        # link in a container layer, etc/ssl/certs -> /etc/pki/tls/certs, reaches the running system's /etc).
        for d in [d for d in dirs if not os.path.islink(os.path.join(root, d))
                  and not same_subvolume(snap, os.path.join(root, d))]:
            dirs.remove(d)
            nested.append(os.path.join(root, d))
        for n in fs:
            p = os.path.join(root, n)
            if stat.S_ISREG(os.lstat(p).st_mode):
                files.append(p)
    if nested:
        raise Failed(f"the restore point {snap} does not hold all of home: {len(nested)} subvolume(s) nested in it "
                     "are empty placeholders there: " + ", ".join(shown(p) for p in nested[:3]))
    files.sort()
    picked = spread(files, sample)
    equal, changed, bad = 0, 0, []
    for p in picked:
        live = os.path.join(live_home, os.path.relpath(p, snap_home))
        a = os.lstat(p)
        try:
            b = os.lstat(live)
        except FileNotFoundError:
            changed += 1
            continue
        if not stat.S_ISREG(b.st_mode) or (a.st_size, a.st_mtime_ns) != (b.st_size, b.st_mtime_ns):
            changed += 1
            continue
        same = sha256_file(p) == sha256_file(live)
        try:
            c = os.lstat(live)
        except FileNotFoundError:
            c = None
        if c is None or (c.st_size, c.st_mtime_ns, c.st_ino) != (b.st_size, b.st_mtime_ns, b.st_ino):
            changed += 1  # written (or replaced) while it was read: not a verdict on the snapshot
        elif same:
            equal += 1
        else:
            bad.append(p)
    if bad:
        raise Failed(f"restore test of {snap}: {len(bad)} of {len(picked)} files differ from home: "
                     + ", ".join(shown(p) for p in bad[:3]))
    if files and not equal:
        raise Failed(f"restore test of {snap}: none of {len(picked)} sampled files could be compared")
    if not files and has_regular_file(live_home):
        raise Failed(f"the restore point {snap} holds an empty home, and home is not empty")
    print(f"restore point: {snap} holds home; {equal} of {len(picked)} sampled files ({len(files)} in all) read back "
          f"equal, {changed} changed since the snapshot", flush=True)
    return {"path": snap, "files": len(files), "sampled": len(picked), "equal": equal, "changed_since": changed}


def has_regular_file(top):
    """TOP holds at least one regular file (it stops at the first)."""
    for root, _, fs in os.walk(top):
        for n in fs:
            try:
                if stat.S_ISREG(os.lstat(os.path.join(root, n)).st_mode):
                    return True
            except OSError:
                continue
    return False


def mask_old_side(state, save=lambda: None):
    # Recorded BEFORE each change and saved (SAVE writes the start record): a failure half way through, or a power
    # loss, leaves a record that names every timer stopped and every mask made, and unmask_old_side undoes exactly
    # those. The timers stop FIRST: masking the service a running timer triggers fails that timer ("Unit to trigger
    # vanished", result 'resources'), and after a rollback a failed unit holds the next update (the first real move
    # left both timers failed until a reboot). The ones that were running are recorded, so a rollback starts them.
    # A unit already failed before start is recorded too: a rollback leaves that failure for the health gate to see.
    # A timer that is still active after its stop is not masked under (Failed = the rollback). The postcondition is
    # checked, not stop's exit code: stop exits 5 for a timer this image does not have, which is already stopped.
    masked = state.setdefault("masked", [])
    running = state.setdefault("timers_running", [])
    failed = state.setdefault("failed_before", [])
    for u in MASK_UNITS:
        if u not in failed and run(["systemctl", "is-failed", "--quiet", u], check=False).returncode == 0:
            failed.append(u)
    for u in OLD_SIDE_TIMERS:
        if u not in running and run(["systemctl", "is-active", "--quiet", u], check=False).returncode == 0:
            running.append(u)
        save()
        r = run(["systemctl", "stop", u], check=False)
        if run(["systemctl", "is-active", "--quiet", u], check=False).returncode == 0:
            raise Failed(f"{u} is still active after `systemctl stop` (exit {r.returncode}); nothing is masked under it")
    for u in MASK_UNITS:
        p = os.path.join(SYSTEMD_ETC, u)
        if os.path.lexists(p):
            continue
        masked.append(u)
        save()
        os.symlink("/dev/null", p)
    run(["systemctl", "daemon-reload"])
    print(f"old side: masked {', '.join(masked) or 'nothing new'}", flush=True)


def unmask_old_side(state, start_timers=True):
    """Undo mask_old_side from what STATE records. It runs inside the rollback, so it never stops half way: every
    step is tried, and a systemctl that fails is recorded in STATE['old_side_left'] and named on the output (the
    rollback of the disk is still complete; the health gate and `rime doctor` show the unit). Undo passes
    start_timers=False and starts them itself, once its record no longer says moved."""
    left = state.setdefault("old_side_left", [])

    def must(cmd):
        r = run(cmd, check=False)
        if r.returncode != 0:
            left.append(f"{' '.join(cmd)} exited {r.returncode}")
            log(f"old side not fully restored: `{' '.join(cmd)}` exited {r.returncode}; run it again by hand")

    for u in state.get("masked", []):
        p = os.path.join(SYSTEMD_ETC, u)
        if os.path.islink(p) and os.readlink(p) == "/dev/null":
            os.unlink(p)
    must(["systemctl", "daemon-reload"])
    # Leave the old system as start found it: nothing failed that was not failed before, and the timers that were
    # running, running again.
    reset = [u for u in state.get("masked", []) if u not in state.get("failed_before", [])]
    if reset:
        must(["systemctl", "reset-failed", *reset])
    if start_timers:
        start_old_timers(state)


def start_old_timers(state, block=True):
    """Start the timers STATE says were running; a failure is recorded like unmask_old_side's. Returns the failures.
    block=False queues the start (--no-block): recover runs inside rime-migrate-recover.service, which is ordered
    Before= rime-update-check.timer, so a waiting start of that timer would wait for recover itself until the unit's
    timeout (measured in a KVM guest, 2026-12-14: the unit still activating after its record said rolled back)."""
    failed = []
    for u in state.get("timers_running", []):
        r = run(["systemctl", "start", *([] if block else ["--no-block"]), u], check=False)
        if r.returncode != 0:
            failed.append(u)
            state.setdefault("old_side_left", []).append(f"systemctl start {u} exited {r.returncode}")
            log(f"old side not fully restored: `systemctl start {u}` exited {r.returncode}; run it again by hand")
    return failed


def unit_busy(show):
    """True while a unit's job is still running (`systemctl show -p ActiveState` text). Both WAIT_UNITS are oneshot,
    rime-migrate-from-apex.service with RemainAfterExit=yes: "active" there means it FINISHED, not that it runs."""
    props = dict(line.split("=", 1) for line in show.splitlines() if "=" in line)
    return props.get("ActiveState") in ("activating", "deactivating", "reloading")


def wait_units(timeout=3600, poll=5):
    for u in WAIT_UNITS:
        deadline = time.monotonic() + timeout
        said = False
        while unit_busy(run(["systemctl", "show", "-p", "ActiveState", u], check=False).stdout):
            if not said:
                print(f"waiting for {u} to finish", flush=True)
                said = True
            if time.monotonic() > deadline:
                raise Refused("old-side-busy", f"{u} still running after {timeout} s; start again once it has finished")
            time.sleep(poll)


# Who may own a payload file: root only. A file another user owns can be rewritten in place after it was hashed,
# through any descriptor that user holds; one only root can write cannot. (Tests set the uid that runs them.)
PAYLOAD_OWNER = 0


class Payload:
    """The payload's files, each opened ONCE (O_NOFOLLOW: never through a link) and read only through that descriptor
    from then on: verify_payload hashes it, start extracts and loads from it (rewound), and nothing re-reads a payload
    file by its path. A file swapped or renamed in the directory after it was verified changes nothing that is
    installed (H1, 2026-12-16). Each file must be a regular file owned by PAYLOAD_OWNER and writable by nobody else."""

    def __init__(self, path):
        self.path = path
        self.fds = {}

    def fd(self, name):
        """The descriptor of NAME (a file name in the payload directory, never a path), rewound to its start."""
        if os.path.basename(name) != name or name in ("", ".", ".."):
            raise Refused("payload-corrupt", f"{name!r} is not a file name in {self.path}")
        if name not in self.fds:
            p = os.path.join(self.path, name)
            try:
                fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
            except OSError as e:
                raise Refused("payload-missing" if e.errno == errno.ENOENT else "payload-corrupt",
                              f"{p}: {e.strerror}" + (" (a link: payload files are opened only as themselves)"
                                                      if e.errno == errno.ELOOP else ""))
            st = os.fstat(fd)
            why = None
            if not stat.S_ISREG(st.st_mode):
                why = "is not a regular file"
            elif st.st_uid != PAYLOAD_OWNER or st.st_mode & 0o022:
                why = (f"is owned by uid {st.st_uid} with mode {stat.S_IMODE(st.st_mode):o}: a payload file must be "
                       "root's and writable by nobody else (`sudo chown -R root: DIR; sudo chmod -R go-w DIR`)")
            if why:
                os.close(fd)
                raise Refused("payload-not-root-owned" if "uid" in why else "payload-corrupt", f"{p} {why}")
            os.set_blocking(fd, True)
            self.fds[name] = fd
        os.lseek(self.fds[name], 0, os.SEEK_SET)
        return self.fds[name]

    def read(self, name, limit=1 << 20):
        fd, out = self.fd(name), b""
        while len(out) <= limit:
            b = os.read(fd, 1 << 16)
            if not b:
                return out
            out += b
        raise Refused("payload-corrupt", f"{os.path.join(self.path, name)} is larger than {limit} bytes")

    def sha256(self, name):
        fd, h = self.fd(name), hashlib.sha256()
        for b in iter(lambda: os.read(fd, 1 << 20), b""):
            h.update(b)
        return h.hexdigest()

    def fileobj(self, name):
        """A file object over a duplicate of NAME's descriptor, at its start (close it when done)."""
        return os.fdopen(os.dup(self.fd(name)), "rb")

    def close(self):
        for fd in self.fds.values():
            os.close(fd)
        self.fds.clear()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def verify_payload(payload, trusted=None):
    """The payload: manifest.json signed (PAYLOAD_SIG, by a key payload_keys() trusts), then every file it names by
    sha256. PAYLOAD is a Payload (its descriptors are what start then installs from) or a directory (opened here and
    closed again: check only). Refused by name: payload-key-missing, payload-key-bad, payload-missing,
    payload-unsigned, payload-key-untrusted, payload-signature-bad, payload-corrupt, payload-not-root-owned."""
    if not isinstance(payload, Payload):
        with Payload(payload) as pf:
            return verify_payload(pf, trusted)
    trusted = payload_keys() if trusted is None else trusted
    raw = payload.read("manifest.json")
    try:
        sig = payload.read(PAYLOAD_SIG).decode("utf-8", "replace")
    except Refused as e:
        if e.name != "payload-missing":
            raise
        sig = None
    signer = verify_manifest_signature(raw, sig, trusted)
    man = json.loads(raw)
    for key in ("store", "registration", "preview"):
        if key not in man:
            if key == "preview":
                continue
            raise Refused("payload-corrupt", f"the manifest names no {key}")
        name = man[key]["file"]
        if not isinstance(name, str) or os.path.basename(name) != name:
            raise Refused("payload-corrupt", f"{key} file {name!r} is not a file in {payload.path}")
        got = payload.sha256(name)
        if got != man[key]["sha256"]:
            raise Refused("payload-corrupt", f"{os.path.join(payload.path, name)}: sha256 {got}, manifest says "
                          f"{man[key]['sha256']}")
    if not re.fullmatch(r"/nix/store/[0-9a-z]{32}-[^/]+", man["toplevel"]) or not re.fullmatch(
            r"/nix/store/[0-9a-z]{32}-[^/]+", man["nix"]):
        raise Refused("payload-corrupt", "manifest toplevel/nix are not store paths")
    man["signed_by"] = signer
    print(f"payload: manifest signed by {signer}; store, registration" + (", preview" if "preview" in man else "")
          + " match their sha256", flush=True)
    return man


def preview_extract(tar, dest):
    """Extract preview.tar into DEST with tarfile's "data" filter, except for what a NixOS etc/ really holds and that
    filter refuses: a unit MASK (a link to /dev/null, or the /dev/null character device a dereferencing tar writes for
    one) is made again as a link to /dev/null AFTER everything else, as a leaf whose directory lies inside DEST, so no
    other member can be written through it. Any other device, fifo or absolute link is left out and counted.
    Returns (masks, skipped)."""
    masks, skipped = [], []

    def keep(m, path):
        if (m.ischr() and (m.devmajor, m.devminor) == (1, 3)) or (m.issym() and m.linkname == "/dev/null"):
            masks.append(m.name)
            return None
        if m.isdev() or m.isfifo():
            skipped.append(m.name)
            return None
        try:
            return tarfile.data_filter(m, path)
        except tarfile.FilterError:
            skipped.append(m.name)
            return None

    with (tarfile.open(fileobj=tar) if hasattr(tar, "read") else tarfile.open(tar)) as tf:
        tf.extractall(dest, filter=keep)
    real = os.path.realpath(dest)
    for name in masks:
        target = os.path.join(dest, name)
        parent = os.path.realpath(os.path.dirname(target))
        if os.path.commonpath([parent, real]) != real or os.path.lexists(target):
            skipped.append(name)
            continue
        os.makedirs(parent, exist_ok=True)
        os.symlink("/dev/null", target)
    return masks, skipped


def fstab_mounts_boot(text):
    """The source of the first line of fstab TEXT that mounts /boot, or None. The mount point is read the way mount
    reads it: \\040-style escapes decoded and the path normalised (`/boot/`, `//boot` and `/./boot` are /boot)."""
    for ln in text.splitlines():
        f = ln.split()
        if not f or f[0].startswith("#") or len(f) < 2:
            continue
        where = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), f[1])
        if "/" + "/".join(p for p in where.split("/") if p not in ("", ".")) == "/boot":
            return f[0]
    return None


def boot_refused(source):
    return Refused("payload-boot-from-build",
                   f"this payload's system mounts /boot from {source} (its /etc/fstab). That is a fresh install's "
                   "/boot, which this machine does not have: its first boot would stop waiting for it. Use the "
                   "payload of a newer release (one that reads /boot from host.toml at boot)")


def boot_from_build(system):
    """Refuse a payload whose system mounts /boot from its own etc/fstab (SYSTEM: the preview's copy of the new
    system's /etc parent). That is a fresh install's toplevel: its /boot is Rime's ESP (label RIME-ESP), which a moved
    machine does not have, so its first boot stops in emergency mode waiting for it (the payload of 2026.11.10.x did
    exactly this). A system start may install takes /boot from host.toml at boot (rime.rootfs's generator). start
    reads the INSTALLED system's fstab again (installed_boot_from_build): the preview is not the bytes it installs."""
    try:
        with open(os.path.join(system, "etc", "fstab"), errors="replace") as f:
            text = f.read()
    except FileNotFoundError:
        return
    src = fstab_mounts_boot(text)
    if src is not None:
        raise boot_refused(src)


# H2/H3 run on the new system: a payload built before them moves a machine with no resync before the first login, a
# blessing at multi-user.target instead of at a login, and no `rime migrate back`. Its preview's etc/ must have them.
# What NixOS (rime-migrate-first-login) writes in its state directory when a person logs in: at the greeter, and by
# any means. Either keeps @home at a take-back.
NIXOS_LOGIN_MARKERS = ("first-login.json", "any-login.json")
MOVE_UNITS = ("rime-migrate-good-boot.service", "rime-migrate-resync.service", "rime-migrate-first-login.service")


def move_units_present(system):
    """Refuse a payload whose system (SYSTEM: the preview's copy of the new system's /etc parent) lacks a unit the move
    depends on after the restart (MOVE_UNITS), naming each: payload-without-move-units."""
    missing = [u for u in MOVE_UNITS if not os.path.isfile(os.path.join(system, "etc/systemd/system", u))]
    if missing:
        raise Refused("payload-without-move-units", "the payload's NixOS system has no " + ", ".join(missing)
                      + ": it was built before the move could carry late changes, wait for a login and go back; "
                      "name a payload built since")


def installed_boot_from_build(t, toplevel):
    """boot_from_build on what start installed into the target T (inside the rollback): the toplevel's etc/fstab read
    through the target's own cat, since its etc is a link into T's /nix/store. A toplevel with no fstab mounts nothing."""
    r = chroot(t, f"{toplevel}/sw/bin/sh", "-c", f'test ! -e {toplevel}/etc/fstab || exec {toplevel}/sw/bin/cat '
               f'{toplevel}/etc/fstab', quiet=True)
    src = fstab_mounts_boot(r.stdout)
    if src is not None:
        raise boot_refused(src)


def carry_preview(payload, man, src="/", cmdline="/proc/cmdline"):
    """The left-behind report BEFORE start: the payload's own rime-hostlayer (preview.tar: the program, the NixOS
    system's etc/ and sw/bin names, the greeter's shipped config) run as `carry --plan` by this system's python,
    against an empty root, as start will run it. Writes nothing outside a temporary directory. Returns (rc, text)."""
    if "preview" not in man:
        raise Refused("payload-no-preview", "this payload carries no preview.tar, so the carry cannot be shown first")
    tmp = tempfile.mkdtemp(prefix="rime-migrate-preview-")
    try:
        if isinstance(payload, Payload):
            with payload.fileobj(man["preview"]["file"]) as tar:
                masks, skipped = preview_extract(tar, tmp)
        else:
            masks, skipped = preview_extract(os.path.join(payload, man["preview"]["file"]), tmp)
        boot_from_build(os.path.join(tmp, "system"))
        move_units_present(os.path.join(tmp, "system"))
        note = (f"preview: {len(masks)} unit mask(s) kept as links to /dev/null"
                + (f", {len(skipped)} special file(s) left out: {', '.join(skipped[:5])}" if skipped else "") + "\n")
        root = os.path.join(tmp, "root")
        os.makedirs(root)
        env = {"PATH": "/usr/bin:/usr/sbin", "LANG": "C.UTF-8",
               "RIME_GREETD_DEFAULT": os.path.join(tmp, "greetd-config.toml")}
        r = run([sys.executable, "-I", "-B", os.path.join(tmp, "rime-hostlayer"), "carry", "--from", src, "--root",
                 root, "--system", os.path.join(tmp, "system"), "--cmdline", cmdline, "--plan"], check=False, env=env)
        return r.returncode, note + (r.stdout or "") + (r.stderr or "")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def chroot(t, *cmd, env=None, stdin=None, check=True, quiet=False):
    e = {"PATH": "/run/current-system/sw/bin:/nix/var/nix/profiles/system/sw/bin", "HOME": "/root", "LANG": "C.UTF-8"}
    e.update(env or {})
    # The host's chroot by absolute path: with env= given, the child's PATH (the target's) is what exec searches.
    r = subprocess.run([shutil.which("chroot") or "/usr/sbin/chroot", t, *cmd], env=e, stdin=stdin, text=True, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT)
    if not quiet:
        sys.stdout.write("".join(f"  | {ln}\n" for ln in r.stdout.splitlines()[-40:]))
    if r.returncode and check:
        raise Failed(f"chroot {' '.join(cmd)} exited {r.returncode}")
    return r


# NixOS activation writes knobs of the RUNNING kernel (nixpkgs modprobe.nix: /proc/sys/kernel/modprobe; udev.nix:
# /sys/module/firmware_class/parameters/path). In start's chroot the running kernel is the bootc machine's, so its
# module autoload would exec a /nix/store path that machine does not have until it reboots (found on a host whose
# kernel.modprobe had been left pointing into a store). Each knob gets a scratch file bound over it inside the target
# for the activation, and the host's values are read again afterwards.
HOST_KNOBS = ("proc/sys/kernel/modprobe", "sys/module/firmware_class/parameters/path")


def first_activation(t, toplevel, root="/"):
    before = {k: read(os.path.join(root, k)) for k in HOST_KNOBS}
    shields = []
    try:
        for k in HOST_KNOBS:
            dst = os.path.join(t, k)
            if before[k] is None or not os.path.exists(dst):
                continue
            src = os.path.join(t, "run", "rime-knob-" + k.replace("/", "-"))
            with open(src, "w") as f:
                f.write(before[k])
            mount("--bind", src, dst)
            shields.append(dst)
        # As nixos-enter does: activation in a chroot may fail parts that need the running system (it runs again
        # at the first boot); its rc is recorded, not fatal.
        r = chroot(t, f"{toplevel}/activate", check=False,
                   env={"IN_NIXOS_ENTER": "1", "LOCALE_ARCHIVE": f"{toplevel}/sw/lib/locale/locale-archive"})
    finally:
        for dst in reversed(shields):
            run(["umount", dst], check=False)
    changed = []
    for k in HOST_KNOBS:
        p = os.path.join(root, k)
        if before[k] is not None and read(p) != before[k]:
            changed.append("/" + k)
            try:
                with open(p, "w") as f:
                    f.write(before[k] if before[k].strip() else "\n")
            except OSError as e:
                log(f"could not put {p} back: {e}")
    if changed:
        raise Failed(f"the first activation changed the running kernel's {', '.join(changed)} (put back)")
    return r


# FS_IOC_GETFLAGS / FS_IOC_SETFLAGS and FS_NOCOW_FL (linux/fs.h); the kernel reads and writes an int.
FS_IOC_GETFLAGS, FS_IOC_SETFLAGS, FS_NOCOW_FL = 0x80086601, 0x40086602, 0x00800000


def fs_flags(path):
    """The inode flags of PATH (a directory or regular file, never followed), 0 when they cannot be read."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC)
    except OSError:
        return 0
    try:
        return struct.unpack("i", fcntl.ioctl(fd, FS_IOC_GETFLAGS, struct.pack("i", 0)))[0]
    except OSError:
        return 0
    finally:
        os.close(fd)


def set_nocow(path, on):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC)
    try:
        cur = struct.unpack("i", fcntl.ioctl(fd, FS_IOC_GETFLAGS, struct.pack("i", 0)))[0]
        new = cur | FS_NOCOW_FL if on else cur & ~FS_NOCOW_FL
        if new != cur:
            fcntl.ioctl(fd, FS_IOC_SETFLAGS, struct.pack("i", new))
    finally:
        os.close(fd)


def prepare_nocow(src, dst, flags=fs_flags, setflag=set_nocow):
    """Make `cp -a --reflink=always --one-file-system SRC/. DST` work when SRC holds No_COW (chattr +C) entries.

    btrfs clones only between files whose No_COW flags match (EINVAL otherwise), and cp neither copies the flag nor
    sets it: a new file takes its directory's flag when it is created, a new directory its parent's. Steam libraries
    and VM images are No_COW, so a plain copy of such a home fails. Here every directory and regular file whose flag
    differs from what it would inherit in DST is created first, empty, with SRC's flag (only an empty file takes the
    flag); cp then copies into it, owner, mode and times included. A second hard link is left to cp, which links it.
    Returns how many entries were made."""
    made, seen = 0, set()
    try:
        dev = os.lstat(src).st_dev
    except OSError:
        return 0
    inherit = {src: bool(flags(dst) & FS_NOCOW_FL)}   # what a new entry in each directory gets in DST
    for d, dirs, files in os.walk(src):
        here = inherit.pop(d, False)
        rel = os.path.relpath(d, src)
        keep = []
        for n in dirs:
            q = os.path.join(d, n)
            try:
                st = os.lstat(q)
            except OSError:
                continue
            if not stat.S_ISDIR(st.st_mode) or st.st_dev != dev:
                continue
            want = bool(flags(q) & FS_NOCOW_FL)
            if want != here:
                t = os.path.normpath(os.path.join(dst, rel, n))
                os.makedirs(t, exist_ok=True)
                setflag(t, want)
                made += 1
            inherit[q] = want
            keep.append(n)
        dirs[:] = keep
        for n in files:
            q = os.path.join(d, n)
            try:
                st = os.lstat(q)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            if st.st_nlink > 1:
                if (st.st_dev, st.st_ino) in seen:
                    continue
                seen.add((st.st_dev, st.st_ino))
            want = bool(flags(q) & FS_NOCOW_FL)
            if want != here:
                t = os.path.normpath(os.path.join(dst, rel, n))
                os.makedirs(os.path.dirname(t), exist_ok=True)
                os.close(os.open(t, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600))
                setflag(t, want)
                made += 1
    return made


def carry_flatpak(src, dst):
    """Reflink-copy the old system's Flatpak installation (apps, runtimes, the Flathub remote, the exported launchers)
    into the new system, and say what happened. A copy that fails is removed and the move goes on: a half-copied
    repository is worse than none, and the apps can be installed again, but a move rolled back over them cannot be
    redone the same night. --reflink=always: a full copy would be data space_plan never charged."""
    if not os.path.isdir(src):
        return "none on the old system"
    if os.path.lexists(dst) and (not os.path.isdir(dst) or os.listdir(dst)):
        return f"not carried: {dst} already exists on the new system"
    os.makedirs(dst, mode=0o755, exist_ok=True)
    try:
        prepare_nocow(src, dst)
        run(["cp", "-a", "--reflink=always", "--one-file-system", src + "/.", dst])
    except (Failed, OSError) as e:
        log(f"the Flatpak apps were not carried: {e}")
        shutil.rmtree(dst, ignore_errors=True)
        return f"not carried: {e}"
    return "carried"


def nested_mounts(path):
    """Directories under PATH on another filesystem or btrfs subvolume (a different st_dev): `cp --one-file-system`
    would leave them out without a word."""
    try:
        dev = os.lstat(path).st_dev
    except OSError:
        return []
    out = []
    for d, dirs, _ in os.walk(path):
        keep = []
        for n in dirs:
            q = os.path.join(d, n)
            try:
                st = os.lstat(q)
            except OSError:
                continue
            if stat.S_ISDIR(st.st_mode) and st.st_dev != dev:
                out.append(q)
            else:
                keep.append(n)
        dirs[:] = keep
    return out


def carry_var(old_var, new_var):
    """D1/D3: reflink-copy each VAR_CARRY tree of the old /var into the new one, and account for every other entry of
    the old /var/lib. Returns {"carried": {rel: result}, "old_system": [...], "left_behind": [...], "packages":
    [...]}. A tree that cannot be copied whole is not copied at all and says why; the move goes on (its data stays on
    the old side until `finish`)."""
    out = {"carried": {}, "old_system": [], "left_behind": [], "packages": []}
    for rel, _ in VAR_CARRY:
        src, dst = os.path.join(old_var, rel), os.path.join(new_var, rel)
        if not os.path.isdir(src) or not os.listdir(src):
            out["carried"][rel] = "none on the old system"
            continue
        nested = nested_mounts(src)
        if nested:
            out["carried"][rel] = ("not carried: it holds other btrfs subvolumes or filesystems (" +
                                   ", ".join(shown(n) for n in nested[:5]) + ("..." if len(nested) > 5 else "") +
                                   "), which a copy would leave out")
            continue
        if os.path.lexists(dst) and (not os.path.isdir(dst) or os.listdir(dst)):
            out["carried"][rel] = f"not carried: {dst} already exists on the new system"
            continue
        if os.path.isdir(dst):
            os.rmdir(dst)   # empty (above): `cp -a SRC DST` then makes DST itself, with SRC's owner and mode
        os.makedirs(os.path.dirname(dst), mode=0o755, exist_ok=True)
        try:
            run(["cp", "-a", "--reflink=always", "--one-file-system", src, dst])
        except (Failed, OSError, subprocess.CalledProcessError) as e:
            log(f"/var/{rel} was not carried: {e}")
            shutil.rmtree(dst, ignore_errors=True)
            out["carried"][rel] = f"not carried: {e}"
            continue
        out["carried"][rel] = "carried"
    carried = {rel.split("/", 1)[1] for rel, _ in VAR_CARRY}
    lib = os.path.join(old_var, "lib")
    for n in sorted(os.listdir(lib)) if os.path.isdir(lib) else []:
        if n in carried or n in VAR_CARRIED_ELSEWHERE:
            continue
        p = os.path.join(lib, n)
        if os.path.isdir(p) and not os.path.islink(p) and not os.listdir(p):
            continue
        if n == "rime":
            out["left_behind"] += ["/var/lib/rime/" + m for m in sorted(os.listdir(p)) if m not in RIME_VAR_OWN]
            continue
        (out["old_system"] if n in VAR_OLD_SYSTEM else out["left_behind"]).append("/var/lib/" + n)
    # D2: what `rime install` put on the old system is RPM names, which mean nothing to NixOS: named, never copied
    # (NixOS reads its own /var/lib/rime/pkg/requested)
    req = read(os.path.join(lib, "rime/pkg/requested"), "")
    out["packages"] = [ln.strip() for ln in req.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    return out


def package_plan(packages, catalogue):
    """What each old `rime install` name (an RPM name) is on NixOS, from the new system's catalogue
    (/etc/rime/catalogue.json): a prebuilt system feature to switch on (steam -> gaming), a name `rime install` takes
    on NixOS (a Flatpak or a catalogue app), or nothing (with the catalogue's reason)."""
    plan = {"features": {}, "install": [], "none": []}
    entries = catalogue.get("entries") or {}
    features = catalogue.get("features") or {}
    for name in packages:
        resolved = (catalogue.get("aliases") or {}).get(name, name)
        e = entries.get(resolved)
        if not isinstance(e, dict):
            plan["none"].append(f"{name}: not in Rime's catalogue")
            continue
        kind = e.get("kind")
        f = features.get(e.get("feature")) if kind == "toggle" else None
        if isinstance(f, dict) and f.get("offered") and f.get("switch"):
            plan["features"].setdefault(e["feature"], {"switch": f["switch"], "names": []})["names"].append(name)
        elif kind in ("flatpak", "nix"):
            if resolved not in plan["install"]:
                plan["install"].append(resolved)
        else:
            plan["none"].append(f"{name}: {e.get('reason') or 'not installable on NixOS'}")
    return plan


def switch_features(t, plan):
    """Write the switch of every feature PLAN names into the target T: the first `rime update` on NixOS then
    installs the system that carries it, as `rime install steam` would have asked for."""
    for name, f in sorted(plan["features"].items()):
        p = in_root(t, f["switch"])
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p + ".tmp", "w") as fh:
            fh.write(f"{datetime.datetime.now(datetime.timezone.utc).isoformat()} carried from rime install: {' '.join(f['names'])}\n")
        os.chmod(p + ".tmp", 0o644)
        os.replace(p + ".tmp", p)


def var_report(r):
    """The carry report's /var half, the text start prints and leaves on the new system (0644: names only)."""
    lines = ["Rime OS on NixOS: what came over from the old system's /var", ""]
    for rel, what in VAR_CARRY:
        lines.append(f"  /var/{rel} ({what}): {r['carried'].get(rel, 'not looked at')}")
    for n, how in VAR_CARRIED_ELSEWHERE.items():
        lines.append(f"  /var/lib/{n}: {how}")
    lines.append("")
    plan = r.get("package_plan")
    if r["packages"] and plan:
        lines.append("Installed with `rime install` on the old system (RPM packages), on NixOS:")
        for name, f in sorted(plan["features"].items()):
            lines.append(f"  switched on: the {name} system ({', '.join(f['names'])}); the first `sudo rime update` "
                         "installs it")
        if plan["install"]:
            # The moved system has no release manifest yet (it came from the payload, not an update), so `rime install`
            # does not know where the builds are until the first update writes /var/lib/rime/nix/catalogue-outs.json.
            lines.append(f"  install them again: sudo rime update && sudo rime install {' '.join(plan['install'])}")
        lines += [f"  not available: {n}" for n in plan["none"]]
        lines.append("")
    elif r["packages"]:
        lines.append("NOT carried, installed with `rime install` on the old system (RPM packages; install the NixOS "
                     "ones with `rime install`):")
        lines += [f"  {n}" for n in r["packages"]]
        lines.append("")
    if r["left_behind"]:
        lines.append("NOT carried, left on the old system (deleted by `rime migrate finish`; copy what you need from "
                     "the old system before then):")
        lines += [f"  {n}" for n in r["left_behind"]]
        lines.append("")
    if r["old_system"]:
        lines.append("Not carried, the old system's own bookkeeping (NixOS keeps its own): " +
                     ", ".join(n.rsplit("/", 1)[1] for n in r["old_system"]))
    return "\n".join(lines).rstrip() + "\n"


def mount(*args):
    run(["mount", *args])


def read_only(path):
    """Is the mount PATH is on read-only, by its own flag or its filesystem's (the kernel's answer covers both)."""
    return bool(os.statvfs(path).f_flag & os.ST_RDONLY)


class WritableBoot:
    """BDIR writable while this is open. On the installer's encrypted layout /boot is its own partition and bootc's
    fstab line mounts it `ro` (v3.2.2 installs, 2026-12-30), so it is remounted read-write in this process's private
    mount namespace. The mount flag is private; the filesystem's own read-only flag is shared with every namespace, so
    close() puts it back (as rime-secureboot-key does). A /boot that is writable already is never touched."""

    def __init__(self, bdir):
        self.bdir, self.remounted = bdir, False

    def open(self):
        """Idempotent: called again before a later write, it also notices a /boot someone made read-only meanwhile."""
        if read_only(self.bdir):
            r = run(["mount", "-o", "remount,rw", self.bdir], check=False)
            if r.returncode or read_only(self.bdir):
                raise Failed(f"{self.bdir} is mounted read-only and could not be remounted read-write"
                             + (f": {r.stderr.strip()}" if r.stderr and r.stderr.strip() else ""))
            self.remounted = True
        return self

    def close(self):
        if not self.remounted:
            return
        self.remounted = False
        os.sync()
        if run(["mount", "-o", "remount,ro", self.bdir], check=False).returncode:
            log(f"{self.bdir} could not be put back to read-only; the next start of this system does")

    __enter__ = open

    def __exit__(self, *exc):
        self.close()
        return False


def boot_had(bdir):
    """What of the boot hook's own files /boot held before start (a rollback removes only what start made)."""
    return {"rime": os.path.lexists(os.path.join(bdir, "rime")),
            "rime-nixos.cfg": os.path.lexists(os.path.join(bdir, "grub2/rime-nixos.cfg"))}


def undo_boot(bdir, old_custom, had):
    """Rollback of the boot side: custom.cfg back as it was, and the hook's menu file and kernel directory gone when
    start made them (they are outside every subvolume the rollback deletes)."""
    p = os.path.join(bdir, "grub2/custom.cfg")
    if old_custom is not None and read(p) == old_custom:
        pass   # the start never wrote it: a rollback that changes nothing needs no writable /boot
    elif old_custom is not None:
        # atomic and durable: a power cut in the rollback leaves the old custom.cfg or the new one, never half of one
        with open(p + ".rime-rollback", "w") as f:
            f.write(old_custom)
            f.flush()
            os.fsync(f.fileno())
        os.replace(p + ".rime-rollback", p)
    elif os.path.exists(p):
        os.unlink(p)
    menu = os.path.join(bdir, "grub2/rime-nixos.cfg")
    if not had.get("rime-nixos.cfg") and os.path.lexists(menu):
        os.unlink(menu)
    kdir = os.path.join(bdir, "rime")
    if not had.get("rime") and os.path.isdir(kdir) and not os.path.islink(kdir):
        shutil.rmtree(kdir)
    if os.path.isdir(os.path.join(bdir, "grub2")):
        dfd = os.open(os.path.join(bdir, "grub2"), os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    os.sync()


def start_lock():
    """One start at a time, from before the record is read until it finishes or rolls back: a second start that read
    no record yet would take the first one's masks for someone else's, and the first one's rollback would then unmask
    and start the timers under it. The lock is on /run (gone at a reboot) and is released when the returned file is
    closed, at the latest when the process ends."""
    os.makedirs(RUN_DIR, exist_ok=True)
    lock = open(os.path.join(RUN_DIR, "start.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        raise Refused("start-running", "another `rime migrate start` is running on this machine; nothing was done")
    return lock


def cmd_start(a):
    out, err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = Unbreakable(out), Unbreakable(err)
    try:
        with StopSignals() as sig:
            try:
                return start(a, sig)
            finally:
                if sig.boot is not None:
                    sig.boot.close()
                release_inhibitor(sig.inhibitor)
    finally:
        sys.stdout, sys.stderr = out, err


def start(a, sig):
    if not a.yes:
        raise Refused("not-confirmed", "start needs --yes (read `rime migrate check --explain` first)")
    _lock = start_lock()  # held (open) until cmd_start returns
    facts = gather(a)
    c, refusals, notes = evaluate(facts, facts.get("backup"))
    if facts.get("mode") != "live":
        raise Refused("not-live", "start runs on the booted bootc system only")
    if record_refusal(start_record()):
        refusals.append(record_refusal(start_record()))
    if refusals:
        sys.stdout.write(report(facts, c, refusals, notes, True))
        return EXIT_REFUSED
    # Every payload file is opened once here and installed from that descriptor (Payload): closed with the process.
    pf = Payload(a.payload)
    man = verify_payload(pf)
    # The left-behind report comes first, always (D2): a payload with no preview.tar is refused by name
    # (payload-no-preview, raised by carry_preview) instead of starting without showing what stays behind.
    rc, text = carry_preview(pf, man)
    sys.stdout.write("the /etc carry (preview; the real one runs below):\n"
                     + "".join(f"  | {ln}\n" for ln in text.splitlines()))
    if rc:
        raise Refused("carry-refused", f"rime-hostlayer carry --plan exited {rc}; nothing was written")
    root = facts["root"]
    dev = root["luks"]["mapper"] if root.get("luks") else root["device"]
    # M7: held until this process ends; a machine that will not take it is refused before anything is written
    sig.inhibitor = take_inhibitor()
    state = {"started": datetime.datetime.now(datetime.timezone.utc).isoformat(), "topology": c, "steps": []}
    os.makedirs(STATE, mode=0o700, exist_ok=True)

    def save():
        write_record(state)

    def step(s):
        state["steps"].append(s)
        save()
        print(f"== {s}", flush=True)

    top = os.path.join(RUN_DIR, "top")
    os.makedirs(top, exist_ok=True)
    mount("-o", "subvolid=5", dev, top)
    # rime-migrate-from-apex (and a store compaction) must have finished before anything is copied (D2).
    wait_units()
    made = []
    bdir = os.path.join(top, "boot") if facts["boot"]["kind"] == "top-level-dir" else "/boot"
    old_custom = read(os.path.join(bdir, "grub2/custom.cfg"))
    had = boot_had(bdir)
    sig.boot = WritableBoot(bdir)   # closed by cmd_start, after the rollback when there is one
    # Every step after the record exists is inside the rollback (wave 3): a failure in the backup, while masking the
    # old side or at the first fsck gate used to leave a record with neither `failed` nor `rolled back`, units masked,
    # and the bootc verbs refused for good. Now it unmasks what it masked and records `rolled back` like any other.
    try:
        # Before the long steps, and before /boot is bound into the new system (a bind copies the mount's flags): a
        # /boot that cannot be written stops the start here, not after the closure is installed.
        sig.boot.open()
        if a.backup:
            step("backup")
            state["backup"] = do_backup(a.backup, facts, os.path.join(top, facts["var_fsroot"].lstrip("/"), "home"))
        else:
            state["backup"] = None
        step("old side")
        wait_units()
        mask_old_side(state, save)
        step("fsck gate before")
        state["fsck_before"] = fsck_gate(top, facts, "before")
        before = containment_snapshot(top, facts)
        step("snapshot @pre-nixos")
        run(["btrfs", "subvolume", "snapshot", "-r", top, os.path.join(top, "@pre-nixos")])
        made.append("@pre-nixos")
        if not a.backup:
            # No copy off the disk: the snapshot is the restore point, so it is tested like a backup would be.
            state["restore_point"] = test_restore_point(os.path.join(top, "@pre-nixos"), facts["var_fsroot"],
                                                        os.path.join(top, facts["var_fsroot"].lstrip("/"), "home"))
            if (root.get("luks") or os.path.isdir(BACKUP_KEYS_ROOT)):
                print("keys: no --backup, so nothing left this disk; `sudo rime migrate key-export --to DIR` "
                      "(a few MB, e.g. a USB stick) copies the LUKS header and rime backup's keys off it at any time",
                      flush=True)
        for s in SUBVOLS:
            run(["btrfs", "subvolume", "create", os.path.join(top, s)])
            made.append(s)
        if root.get("label") != ROOT_LABEL:
            if any(d.get("label") == ROOT_LABEL for d in lsblk()):
                raise Refused("label-taken", f"another filesystem is already labelled {ROOT_LABEL}")
            run(["btrfs", "filesystem", "label", top, ROOT_LABEL])
            state["relabelled_from"] = root.get("label")
        step("home (reflink copy)")
        src_home = os.path.join(top, facts["var_fsroot"].lstrip("/"), "home")
        n = prepare_nocow(src_home, os.path.join(top, "@home"))
        if n:
            print(f"home: {n} No_COW (chattr +C) entries made first, so they can be cloned", flush=True)
        run(["cp", "-a", "--reflink=always", "--one-file-system", src_home + "/.", os.path.join(top, "@home")])
        step("install closure")
        t = os.path.join(RUN_DIR, "target")
        os.makedirs(t, exist_ok=True)
        mount("-o", "subvol=@nixos,compress-force=zstd:3", dev, t)
        for sub, where in (("@nix", "nix"), ("@home", "var/home")):
            os.makedirs(os.path.join(t, where), exist_ok=True)
            mount("-o", f"subvol={sub},compress-force=zstd:3", dev, os.path.join(t, where))
        os.makedirs(os.path.join(t, "boot"), exist_ok=True)
        mount("--bind", os.path.join(top, "boot") if facts["boot"]["kind"] == "top-level-dir" else "/boot",
              os.path.join(t, "boot"))
        # from the descriptor verify_payload hashed, never the path again (H1)
        run(["tar", "--zstd", "-xpf", "-", "-C", t], capture=False, stdin=pf.fd(man["store"]["file"]))
        for d in ("dev", "proc", "sys", "run", "etc", "tmp", "var/lib/rime", "run/rime-src"):
            os.makedirs(os.path.join(t, d), exist_ok=True)
        os.chmod(os.path.join(t, "tmp"), 0o1777)
        if not os.path.lexists(os.path.join(t, "home")):
            os.symlink("var/home", os.path.join(t, "home"))
        mount("--rbind", "/dev", os.path.join(t, "dev"))
        mount("-t", "proc", "proc", os.path.join(t, "proc"))
        mount("--rbind", "/sys", os.path.join(t, "sys"))
        mount("-t", "tmpfs", "-o", "mode=0755", "tmpfs", os.path.join(t, "run"))
        nix = man["nix"]
        chroot(t, f"{nix}/bin/nix-store", "--load-db", stdin=pf.fd(man["registration"]["file"]))
        chroot(t, f"{nix}/bin/nix-store", "--verify", "--check-contents")
        chroot(t, f"{nix}/bin/nix-env", "-p", "/nix/var/nix/profiles/system", "--set", man["toplevel"])
        installed_boot_from_build(t, man["toplevel"])
        # B5: the kernel this system will start, before anything is written to /boot
        state["kernel_signature"] = verify_secureboot(in_root(t, man["toplevel"] + "/kernel"))
        save()
        print(f"Secure Boot: the payload kernel is signed by the Rime MOK (sha256 {state['kernel_signature']['sha256']})",
              flush=True)
        step("carry /etc (rime-hostlayer)")
        os.makedirs(os.path.join(t, "run/rime-src"), exist_ok=True)
        for d in ("etc", "usr", "var"):
            p = os.path.join(t, "run/rime-src", d)
            os.makedirs(p, exist_ok=True)
            mount("--bind", "/" + d, p)
            mount("-o", "remount,bind,ro", p)
        # The old kernel command line goes with it: rd.luks.*, the console keymap and resume become host.toml
        # [boot] kernel_params (a LUKS root does not unlock without them).
        with open("/proc/cmdline") as src, open(os.path.join(t, "run/rime-cmdline"), "w") as dst:
            dst.write(src.read())
        chroot(t, f"{man['toplevel']}/sw/bin/rime-hostlayer", "carry", "--from", "/run/rime-src", "--root", "/",
               "--system", man["toplevel"], "--cmdline", "/run/rime-cmdline")
        # The boot-v2 record (phase=failed on topology E, and repair-e's archive) carries over as it is: the
        # NixOS side must never re-run that migration or forget it failed (D1, D3).
        bm = os.path.realpath("/var/lib/rime/boot-migrate")
        if os.path.isdir(bm):
            # reflink: repair-e's archive (the trial's /composefs and /state) can be large; same btrfs, no copy
            run(["cp", "-a", "--reflink=auto", bm + "/.", os.path.join(t, "var/lib/rime/boot-migrate")])
            state["boot_migrate_carried"] = sorted(os.listdir(bm))
        state["flatpak_carried"] = carry_flatpak(os.path.join(top, facts["var_fsroot"].lstrip("/"), FLATPAK_REL),
                                                 os.path.join(t, "var", FLATPAK_REL))
        print(f"flatpak: {state['flatpak_carried']}", flush=True)
        state["var_carried"] = carry_var(os.path.join(top, facts["var_fsroot"].lstrip("/")), os.path.join(t, "var"))
        if state["var_carried"]["packages"]:
            r = chroot(t, f"{man['toplevel']}/sw/bin/sh", "-c", f"exec {man['toplevel']}/sw/bin/cat "
                       f"{man['toplevel']}/etc/rime/catalogue.json", quiet=True, check=False)
            try:
                catalogue = json.loads(r.stdout) if r.returncode == 0 else {}
            except ValueError:
                catalogue = {}
            plan = package_plan(state["var_carried"]["packages"], catalogue if isinstance(catalogue, dict) else {})
            switch_features(t, plan)
            state["var_carried"]["package_plan"] = plan
        text = var_report(state["var_carried"])
        rp = os.path.join(t, "var", VAR_REPORT_REL)
        os.makedirs(os.path.dirname(rp), exist_ok=True)
        with open(rp + ".tmp", "w") as f:
            f.write(text)
        os.chmod(rp + ".tmp", 0o644)
        os.replace(rp + ".tmp", rp)
        save()
        print(text + f"(this list is /var/{VAR_REPORT_REL} on the new system)", flush=True)
        ht = os.path.join(t, "var/lib/rime/host.toml")
        state["boot_table"] = boot_table(facts)
        write_boot_table(ht, state["boot_table"])
        chroot(t, f"{man['toplevel']}/sw/bin/rime-hostlayer", "host", "validate", "--file", "/var/lib/rime/host.toml")
        step("arm the fallback")
        sig.boot.open()   # still writable, minutes later
        # Before the commit point (rime-nixos.cfg): every state in which GRUB can boot NixOS has the fallback armed.
        esp = loader_esp()
        if esp is None:
            raise Failed("the boot loader did not say which ESP it started from (no LoaderDevicePartUUID, or no ESP "
                         "with that PARTUUID): the automatic fallback cannot be armed")
        state["fallback_esp"] = {"device": esp["name"], "partuuid": esp["partuuid"]}
        boot_env_set(esp, {MOVE_VAR: "armed", "rime_boot_ok": "0"})
        state["fallback"] = "armed"
        save()
        cpath = os.path.join(bdir, "grub2/custom.cfg")
        new_custom = custom_with_fallback(old_custom)
        with open(cpath + ".rime-start", "w") as f:
            f.write(new_custom)
            f.flush()
            os.fsync(f.fileno())
        os.replace(cpath + ".rime-start", cpath)
        dfd = os.open(os.path.dirname(cpath), os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
        print(f"fallback armed: {esp['name']} EFI/rime/boot.env {MOVE_VAR}=armed; custom.cfg has the fallback blocks",
              flush=True)
        step("first activation and boot entry")
        open(os.path.join(t, "etc/NIXOS"), "a").close()
        if os.path.lexists(os.path.join(t, "etc/mtab")):
            os.unlink(os.path.join(t, "etc/mtab"))
        os.symlink("/proc/mounts", os.path.join(t, "etc/mtab"))
        # switch-to-configuration boot below is fatal; the activation's rc is not (first_activation).
        r = first_activation(t, man["toplevel"])
        state["activate_rc"] = r.returncode
        print(f"first activation rc={r.returncode}", flush=True)
        # M2: the commit point is the menu file switch-to-configuration writes. Everything the new system needs (the
        # closure, host.toml, /etc and the carried /var, home, the first activation's writes) is on disk before it,
        # on every filesystem (layout L: ext4 /boot beside the btrfs root), so a power cut right after the commit
        # boots a NixOS whose files are all there. rime-boot then fsyncs the kernels before it renames the menu file.
        os.sync()
        run(["btrfs", "filesystem", "sync", top])
        print("synced: everything the new system needs is on disk before its boot entry", flush=True)
        # M7: from here a stop signal is noted and the start finishes (a failure below still rolls back, as before)
        sig.phase = "committing"
        chroot(t, "/nix/var/nix/profiles/system/bin/switch-to-configuration", "boot",
               env={"NIXOS_INSTALL_BOOTLOADER": "1"})
        # B5, again on what GRUB will load: every kernel the menu file names (a failure rolls the entry back)
        state["boot_kernels"] = [verify_secureboot(k) for k in menu_kernels(bdir)]
        save()
        print(f"Secure Boot: the {len(state['boot_kernels'])} kernel(s) in the menu file are signed by the Rime MOK",
              flush=True)
        for p in reversed(("run/rime-src/etc", "run/rime-src/usr", "run/rime-src/var")):
            run(["umount", os.path.join(t, p)], check=False)
        run(["umount", "-R", os.path.join(t, "run")], check=False)
        os.sync()
        step("fsck gate after")
        state["fsck_after"] = fsck_gate(top, facts, "after")
        after = containment_snapshot(top, facts)
        detail = containment_diff(before, after)
        if detail:
            raise Failed(f"fsck containment: the bridge changed what it must not: {json.dumps(detail)}")
        print("containment: ostree /boot, custom.cfg outside the Rime block, deployments and every ESP unchanged",
              flush=True)
    except BaseException as e:
        sig.phase = "rolling back"   # M7: a second signal must not stop the rollback halfway
        log(f"failed: {e}; removing what the bridge made")
        run(["umount", "-R", os.path.join(RUN_DIR, "target")], check=False)
        try:
            sig.boot.open()   # another program may have put it back to read-only since: that can be why this failed
        except Failed as why:
            log(f"{why}")   # undo_boot fails by itself when it has something to write there
        undo_boot(bdir, old_custom, had)
        for s in reversed(made):
            run(["btrfs", "subvolume", "delete", "--commit-after", os.path.join(top, s)], check=False)
        if "relabelled_from" in state:  # None: the filesystem had no label, and gets none back
            run(["btrfs", "filesystem", "label", top, state["relabelled_from"] or ""], check=False)
            run(["btrfs", "filesystem", "sync", top], check=False)
        unmask_old_side(state)
        state["failed"] = str(e) or type(e).__name__   # a Ctrl-C's text is "": the record names it
        # M4: "rolled back" only when every subvolume the start made is gone. One left (a delete the kernel refused,
        # a name in use) leaves the record unfinished, so rime-migrate-recover.service deletes it at the next start
        # (and refuses by name, its unit failed, if it cannot): never a record that says rolled back over leftovers.
        left = [s for s in made if os.path.lexists(os.path.join(top, s))]
        if left:
            state["rollback_left"] = left
            step("rollback incomplete")
            raise Failed(f"{e or type(e).__name__}; the rollback could not delete {', '.join(left)}: "
                         "rime-migrate-recover.service tries again at the next start") from e
        step("rolled back")
        raise
    state["done"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    if sig.deferred:
        state["signals_after_commit"] = sig.deferred
    step("done")
    report_path = os.path.join(RUN_DIR, "target", "var/lib/rime/carry/report.txt")
    print(f"done: NixOS {man['toplevel']} is in the GRUB menu; the ostree entries stay. Left-behind report: "
          f"/var/lib/rime/carry/report.txt on the new system ({'present' if os.path.exists(report_path) else 'missing'})")
    return EXIT_OK


UNDO_SUBVOLS = SUBVOLS + ("@pre-nixos",)  # the restore point goes last: until then the move is still recoverable
HOOK_BEGIN = "### BEGIN rime-boot"   # rime-boot.py BLOCK_BEGIN starts with this
HOOK_END = "### END rime-boot ###"  # rime-boot.py BLOCK_END
UNDONE = "undone by `rime migrate undo`"
BACK_KEPT = ("taken back by `rime migrate back`; NixOS's subvolumes were kept with everything written in them "
             "(`rime migrate cleanup` deletes them)")
BACK_REQUEST = "back-request.json"   # written by `rime migrate back` on NixOS into this system's STATE


def back_request_path():
    return os.path.join(STATE, BACK_REQUEST)
FELL_BACK_KEPT = ("taken back after the boot loader's fallback; NixOS's subvolumes were kept because something may "
                  "have written them")
# What a take-back after GRUB's fallback does not refuse over: each of these only protects or enables the deletion of
# NixOS's subvolumes, so the fallback takes the move back and keeps them instead (cmd_undo, B1).
KEEP_ON_FALLBACK = ("nixos-used", "home-changed-since-move", "home-unreadable", "subvolume-in-use", "mounts-unreadable",
                    "subvolumes-unlisted")

# ── The automatic fallback (B1) ────────────────────────────────────────────────────────────────────────────────────
# Until Rime OS on NixOS has started well once, GRUB counts its starts and, after FALLBACK_TRIES that did not get
# there, boots the system this machine ran before the move again; `recover` (rime-migrate-recover.service, at that
# boot) then takes the move back, so the machine keeps updating with nobody doing anything.
#
# "Started well" is rime-boot's own flag: `rime-boot mark-good` (rime-boot-good.service, once NixOS reached
# multi-user.target and the greeter) sets rime_boot_ok=1 in EFI/rime/boot.env on the ESP GRUB was loaded from. That
# is a GRUB environment block, which GRUB can write on FAT (not on btrfs). The count lives beside it (rime_move):
#   armed -> tried1 -> tried2 -> fellback   (a start of either system counts: the block runs before the menu)
#   any of armed/tried1/tried2 with rime_boot_ok=1 -> blessed (final: the block does nothing from then on)
# Two corrections come from this system's side, at the start that runs it (recover, REFUND and nixos_good_boots):
#   tried1/tried2 here means the old system was chosen from the menu, so that start is given back (one step down);
#   fellback with a good start in @nixos's good-boots.json means NixOS started but could not record it (mark-good
#   could not write the ESP, or did not run): the count is set to blessed and nothing is taken back.
# A start abandoned at NixOS's LUKS passphrase prompt (the power cut there) is counted like any other NixOS start:
# nothing runs on a start that never got past the prompt, so nothing can give it back.
# `start` arms it before its commit point and writes custom.cfg as FALLBACK_BLOCK, rime-boot's include block (inert
# until rime-nixos.cfg exists), FALLBACK_APPLY_BLOCK: rime-boot replaces its block in place and keeps the rest byte for
# byte, so the order holds for every later `switch-to-configuration`. A missing or unreadable boot.env, or one that
# GRUB cannot write, leaves NixOS the default (the behaviour before this existed); no state but `fellback` ever puts
# the old system back.
LOADER_GUID = "4a67b082-0a4c-41cf-b6c7-440b29bb8c4f"  # the Boot Loader Interface's vendor GUID (rime-boot.py's)
BOOT_ENV_REL = ("EFI", "rime", "boot.env")           # rime-boot.py GOOD_ENV_REL
ENVBLK_HEADER = "# GRUB Environment Block\n"
ENVBLK_SIZE = 1024
MOVE_VAR = "rime_move"
FALLBACK_TRIES = 2
INCLUDE_BLOCK = (  # rime-boot.py INCLUDE_BLOCK, byte for byte (tests/rime-migrate/test_bridge_d2.py compares them)
    "### BEGIN rime-boot (written by rime-boot; do not edit inside this block) ###\n"
    "if [ -f ${prefix}/rime-nixos.cfg ]; then\n"
    "  source ${prefix}/rime-nixos.cfg\n"
    "fi\n"
    "### END rime-boot ###\n"
)
FB_BEGIN = "### BEGIN rime-migrate-fallback ###"
FB_END = "### END rime-migrate-fallback ###"
FB_APPLY_BEGIN = "### BEGIN rime-migrate-fallback-apply ###"
FB_APPLY_END = "### END rime-migrate-fallback-apply ###"
FALLBACK_BLOCK = FB_BEGIN + r"""
# Rime OS: written by `rime migrate start` (the move to Rime OS on NixOS); do not edit inside this block.
# Until Rime OS on NixOS has started well once, each start is counted in EFI/rime/boot.env on this ESP; after two
# that did not get there, the system from before the move is the default again (the block after rime-boot's), and
# `rime migrate recover` takes the move back at that start.
set rime_move_back=
set rime_move_default="${default}"
set rime_move_esp=
regexp --set=1:rime_move_esp '^(\([^)]+\))/' "${cmdpath}"
if [ -z "${rime_move_esp}" ]; then
  regexp --set=1:rime_move_esp '^(\([^)]+\))/' "${fw_path}"
fi
if [ -n "${rime_move_esp}" ]; then
  if [ -f ${rime_move_esp}/EFI/rime/boot.env ]; then
    set rime_move=
    set rime_boot_ok=
    load_env --file ${rime_move_esp}/EFI/rime/boot.env rime_move rime_boot_ok
    set rime_move_next=
    if [ "${rime_move}" = "armed" ]; then
      set rime_move_next=tried1
    elif [ "${rime_move}" = "tried1" ]; then
      set rime_move_next=tried2
    elif [ "${rime_move}" = "tried2" ]; then
      set rime_move_next=fellback
    elif [ "${rime_move}" = "fellback" ]; then
      set rime_move_back=1
    fi
    if [ -n "${rime_move_next}" ]; then
      if [ "${rime_boot_ok}" = "1" ]; then
        set rime_move_next=blessed
      fi
      set rime_move="${rime_move_next}"
      if save_env --file ${rime_move_esp}/EFI/rime/boot.env rime_move; then
        if [ "${rime_move}" = "fellback" ]; then
          set rime_move_back=1
        fi
      fi
    fi
  fi
fi
""" + FB_END + "\n"
FALLBACK_APPLY_BLOCK = FB_APPLY_BEGIN + r"""
# Rime OS: the rime-migrate-fallback block above decided; this puts the old system back as the default.
if [ "${rime_move_back}" = "1" ]; then
  if [ -n "${rime_move_default}" ]; then
    set default="${rime_move_default}"
  else
    set default=0
  fi
  set timeout_style=menu
  set timeout=5
fi
""" + FB_APPLY_END + "\n"


def envblock(values):
    """A GRUB environment block (grub-editenv's format; rime-boot.py's envblock): header, name=value lines, '#' to
    1024 bytes."""
    body = ENVBLK_HEADER + "".join(f"{k}={v}\n" for k, v in values.items())
    if len(body) > ENVBLK_SIZE:
        raise Failed("GRUB environment block too large")
    return (body + "#" * (ENVBLK_SIZE - len(body))).encode()


def parse_envblock(data):
    """{name: value} of a GRUB environment block, or None when DATA is not one (rime-boot.py's parse_envblock)."""
    if data is None or len(data) != ENVBLK_SIZE or not data.startswith(ENVBLK_HEADER.encode()):
        return None
    out = {}
    for line in data[len(ENVBLK_HEADER):].decode("utf-8", "replace").split("\n"):
        if line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k] = v
    return out


# ── The boot object's Secure Boot signature (B5) ──────────────────────────────────────────────────────────────
# Under Secure Boot shim makes GRUB's `linux` refuse a kernel the Rime MOK did not sign, so an unsigned or wrongly signed
# payload kernel is a machine that cannot start NixOS. start checks it twice and refuses either way: the kernel of the
# installed toplevel before anything is written to /boot, and every kernel the menu file names after
# switch-to-configuration, before the start is done (its rollback still takes the boot entry out). The check is
# Authenticode as shim does it: the PE image hash (sha256) computed here, compared with the digest the signature
# carries, and the PKCS#7 signature over that digest verified by openssl against the Rime MOK certificate alone.
MOK_CERT = "/usr/share/rime-os/secureboot/rime-mok.der"
OID_SPC_INDIRECT = bytes.fromhex("2b060104018237020104")   # 1.3.6.1.4.1.311.2.1.4
OID_SHA256 = bytes.fromhex("608648016503040201")           # 2.16.840.1.101.3.4.2.1


def der_tlv(b, i):
    """(tag, value start, value end) of the DER element at B[i]."""
    if i + 2 > len(b):
        raise ValueError("DER: truncated")
    tag, n = b[i], b[i + 1]
    i += 2
    if n & 0x80:
        k = n & 0x7F
        if k == 0 or k > 4 or i + k > len(b):
            raise ValueError("DER: bad length")
        n = int.from_bytes(b[i:i + k], "big")
        i += k
    if i + n > len(b):
        raise ValueError("DER: element runs past its container")
    return tag, i, i + n


def der_children(b, start, end):
    out, i = [], start
    while i < end:
        tag, vs, ve = der_tlv(b, i)
        out.append((tag, i, vs, ve))
        i = ve
    return out


def authenticode_parts(data):
    """(sha256 Authenticode image hash, [PKCS#7 SignedData DER, ...]) of the PE image DATA. ValueError when DATA is not
    a PE image the hash is defined for."""
    if data[:2] != b"MZ" or len(data) < 0x40:
        raise ValueError("not a PE image (no MZ header)")
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        raise ValueError("not a PE image (no PE signature)")
    nsec, optsize = struct.unpack_from("<H", data, pe + 6)[0], struct.unpack_from("<H", data, pe + 20)[0]
    opt = pe + 24
    magic = struct.unpack_from("<H", data, opt)[0]
    if magic not in (0x10B, 0x20B):
        raise ValueError(f"PE optional header magic {magic:#x}")
    csum = opt + 64
    nrva_off = opt + (92 if magic == 0x10B else 108)
    if struct.unpack_from("<I", data, nrva_off)[0] < 5:
        raise ValueError("PE image without a certificate table entry")
    cdir = nrva_off + 4 + 4 * 8
    cert_off, cert_size = struct.unpack_from("<II", data, cdir)
    hdr_size = struct.unpack_from("<I", data, opt + 60)[0]
    h = hashlib.sha256()
    h.update(data[:csum])
    h.update(data[csum + 4:cdir])
    h.update(data[cdir + 8:hdr_size])
    done = hdr_size
    secs = []
    for k in range(nsec):
        off = opt + optsize + 40 * k
        size, ptr = struct.unpack_from("<II", data, off + 16)
        if size:
            secs.append((ptr, size))
    for ptr, size in sorted(secs):
        if ptr + size > len(data):
            raise ValueError("a PE section runs past the end of the file")
        h.update(data[ptr:ptr + size])
        done += size
    end = cert_off if cert_size else len(data)
    if cert_size and cert_off + cert_size > len(data):
        raise ValueError("the certificate table runs past the end of the file")
    if end > done:
        h.update(data[done:end])
    sigs, i = [], cert_off
    while cert_size and i + 8 <= cert_off + cert_size:
        length, rev, typ = struct.unpack_from("<IHH", data, i)
        if length < 8 or i + length > cert_off + cert_size:
            raise ValueError("a malformed WIN_CERTIFICATE")
        if typ == 0x0002:
            sigs.append(data[i + 8:i + length])
        i += (length + 7) & ~7
    return h.digest(), sigs


def spc_indirect(sig):
    """(SpcIndirectDataContent as signed (its value bytes, as sbverify hands them to PKCS7_verify), the sha256 image
    digest it names) of an Authenticode PKCS#7 SignedData."""
    _, vs, ve = der_tlv(sig, 0)
    ci = der_children(sig, vs, ve)                 # ContentInfo: OID signedData, [0] SignedData
    _, sds, sde = der_tlv(sig, ci[1][2])
    sd = der_children(sig, sds, sde)               # version, digestAlgorithms, contentInfo, ...
    inner = der_children(sig, sd[2][2], sd[2][3])  # contentType, [0] content
    if sig[inner[0][2]:inner[0][3]] != OID_SPC_INDIRECT:
        raise ValueError("the signature's content is not SpcIndirectDataContent")
    _, idc, _, idce = der_children(sig, inner[1][2], inner[1][3])[0]
    _, ivs, ive = der_tlv(sig, idc)
    parts = der_children(sig, ivs, ive)            # data, messageDigest (DigestInfo)
    di = der_children(sig, parts[1][2], parts[1][3])
    alg = der_children(sig, di[0][2], di[0][3])
    if sig[alg[0][2]:alg[0][3]] != OID_SHA256:
        raise ValueError("the signature's image digest is not sha256")
    return sig[ivs:ive], sig[di[1][2]:di[1][3]]


def verify_secureboot(path, cert=None):
    """Raise Refused("payload-kernel-signature") unless PATH is a PE image signed (Authenticode) by the Rime MOK and
    its image hash matches the signature. Returns what it verified."""
    cert = cert or MOK_CERT
    shown_path = shown(path)
    try:
        with open(cert, "rb") as f:
            der = f.read()
    except OSError as e:
        raise Refused("payload-kernel-signature", f"the Rime MOK certificate {cert} cannot be read ({e}): the payload "
                      "kernel's Secure Boot signature cannot be checked")
    b64 = base64.b64encode(der).decode()
    pem = ("-----BEGIN CERTIFICATE-----\n" + "\n".join(b64[i:i + 64] for i in range(0, len(b64), 64))
           + "\n-----END CERTIFICATE-----\n")
    try:
        with open(path, "rb") as f:
            digest, sigs = authenticode_parts(f.read())
    except (OSError, ValueError, struct.error) as e:
        raise Refused("payload-kernel-signature", f"{shown_path}: {e}")
    if not sigs:
        raise Refused("payload-kernel-signature", f"{shown_path} carries no Secure Boot signature: under Secure Boot it "
                      "would not start")
    why = []
    work = tempfile.mkdtemp(prefix="rime-sbverify-")
    try:
        ca = os.path.join(work, "mok.pem")
        with open(ca, "w") as f:
            f.write(pem)
        for k, sig in enumerate(sigs):
            try:
                content, signed = spc_indirect(sig)
            except (ValueError, IndexError) as e:
                why.append(f"signature {k}: {e}")
                continue
            if signed != digest:
                why.append(f"signature {k}: it signs another image (sha256 {signed.hex()[:16]}..., this image "
                           f"{digest.hex()[:16]}...)")
                continue
            sp, cp = os.path.join(work, f"sig{k}.der"), os.path.join(work, f"idc{k}.bin")
            with open(sp, "wb") as f:
                f.write(sig)
            with open(cp, "wb") as f:
                f.write(content)
            r = run(["openssl", "smime", "-verify", "-inform", "DER", "-in", sp, "-content", cp, "-binary",
                     "-CAfile", ca, "-partial_chain", "-no_check_time", "-purpose", "any", "-out", os.devnull],
                    check=False)
            if r.returncode == 0:
                return {"path": path, "sha256": digest.hex(), "signature": k}
            why.append(f"signature {k}: not by the Rime MOK ({(r.stderr or r.stdout).strip().splitlines()[-1:]})")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    raise Refused("payload-kernel-signature", f"{shown_path} is not signed by the Rime MOK: " + "; ".join(why))


def in_root(root, path):
    """PATH inside ROOT with every symbolic link resolved there (an absolute target is ROOT's, not this system's)."""
    parts, cur, hops = [p for p in path.split("/") if p], "/", 0
    while parts:
        p = parts.pop(0)
        if p == "..":
            cur = os.path.dirname(cur.rstrip("/")) or "/"
            continue
        if p == ".":
            continue
        nxt = os.path.join(cur, p)
        full = os.path.join(root, nxt.lstrip("/"))
        if os.path.islink(full):
            hops += 1
            if hops > 40:
                raise Failed(f"{path}: too many symbolic links in {root}")
            target = os.readlink(full)
            parts = [x for x in target.split("/") if x] + parts
            if target.startswith("/"):
                cur = "/"
            continue
        cur = nxt
    return os.path.join(root, cur.lstrip("/"))


def menu_kernels(bdir):
    """Every kernel the menu file rime-boot wrote names (`linux` lines), as files under BDIR/rime/nixos."""
    text = read(os.path.join(bdir, "grub2/rime-nixos.cfg"), "")
    out = []
    for path in re.findall(r"^\s*linux\s+(\S+)", text, re.M):
        name = os.path.basename(path)
        if not path.endswith("/rime/nixos/" + name):
            raise Refused("payload-kernel-signature", f"the menu file starts a kernel outside rime/nixos: {path}")
        out.append(os.path.join(bdir, "rime/nixos", name))
    if not out:
        raise Refused("payload-kernel-signature", "the menu file names no kernel")
    return out


def loader_partuuid():
    """LoaderDevicePartUUID (lower case), the partition GRUB was started from, or None when the loader did not set
    it."""
    try:
        with open(os.path.join(EFIVARS, f"LoaderDevicePartUUID-{LOADER_GUID}"), "rb") as f:
            raw = f.read()
    except OSError:
        return None
    uuid = raw[4:].decode("utf-16-le", "replace").rstrip("\0").strip().lower()
    return uuid if re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", uuid) else None


def loader_esp():
    """The ESP GRUB was started from (LoaderDevicePartUUID, which Fedora's GRUB sets; the same partition as GRUB's
    $cmdpath/$fw_path), as an lsblk device, or None when the loader did not say or no ESP has that PARTUUID."""
    uuid = loader_partuuid()
    if uuid is None:
        return None
    for d in machine_esps(lsblk()):   # never an ESP inside an attached image file, whatever its PARTUUID
        if d.get("partuuid") == uuid:
            return d
    return None


# A read-only mount of the ESP fails while another mount holds it read-write ("would change RO state"), and a
# read-only read was all this did: at boot recover read nothing at four starts in KVM guests (2026-12-15, with no
# mount of the ESP in lsblk at the time; bootloader-update.service mounts the ESP at boot, and rime-secureboot-key
# met the same error beside it), and a machine with two ESPs has Rime's mounted read-write at /boot/efi for good
# (installer/rime-install), where it could never have read at all. So: an ESP already mounted is read where it is;
# one held read-write out of sight is mounted read-write too (the same superblock; only read); tries again for a while.
ESP_MOUNT_TRIES, ESP_MOUNT_WAIT = 10, 1.0


def boot_env_read(dev):
    """{name: value} of DEV's EFI/rime/boot.env, read where DEV is already mounted, else through a read-only mount,
    else through a read-write one (see above); None when there is none, it is not a GRUB environment block, or the
    ESP could not be mounted in ESP_MOUNT_TRIES tries."""
    held = [p for p in (dev.get("mountpoints") or []) if p and os.path.isdir(p)]
    m = Mounts()
    try:
        p = held[0] if held else None
        for i in range(0 if p else ESP_MOUNT_TRIES):
            p = m.ro(dev["name"], "vfat")
            if p:
                break
            why = m.error
            p = m.mount(dev["name"], "vfat", "rw,nodev,nosuid,noexec")
            print(f"boot.env: {dev['name']} could not be mounted read-only ({why}); read-write: "
                  + ("mounted, only read" if p else f"also not ({m.error})"), flush=True)
            if p:
                break
            if i + 1 < ESP_MOUNT_TRIES:
                time.sleep(ESP_MOUNT_WAIT)
        if not p:
            return None
        q = find_ci(p, "/".join(BOOT_ENV_REL))
        if not q:
            return None
        with open(q, "rb") as f:
            return parse_envblock(f.read())
    finally:
        m.close()


def boot_env_set(dev, values):
    """Set VALUES in DEV's EFI/rime/boot.env, keeping its other names: an existing block is rewritten in place (as
    GRUB's save_env does, so GRUB and rime-boot keep finding the same 1024 bytes), a missing or damaged one is made
    whole; fsynced and read back. Never writes an ESP that holds Windows Boot Manager. Returns the block's values."""
    where = os.path.join(RUN_DIR, "esp")
    os.makedirs(where, exist_ok=True)
    run(["mount", "-t", "vfat", "-o", "rw,nodev,nosuid,noexec", dev["name"], where])
    try:
        if find_ci(where, "EFI/Microsoft/Boot/bootmgfw.efi"):
            raise Failed(f"{dev['name']} holds Windows Boot Manager: Rime never writes Windows' ESP, so the automatic "
                         "fallback cannot be armed")
        d = os.path.join(where, *BOOT_ENV_REL[:-1])
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, BOOT_ENV_REL[-1])
        try:
            with open(path, "rb") as f:
                old = parse_envblock(f.read())
        except FileNotFoundError:
            old = None
        new_values = {**(old or {}), **values}
        new = envblock(new_values)
        if old is not None:
            with open(path, "r+b") as f:
                f.write(new)
                f.flush()
                os.fsync(f.fileno())
        else:
            with open(path + ".tmp", "wb") as f:
                f.write(new)
                f.flush()
                os.fsync(f.fileno())
            os.replace(path + ".tmp", path)
        dfd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
        with open(path, "rb") as f:
            if f.read() != new:
                raise Failed(f"{dev['name']} EFI/rime/boot.env: read back, it is not what was written")
        return new_values
    finally:
        run(["umount", where], check=False)


def block_spans(text, begin, end):
    """[(start, end)] of every whole-line block from a BEGIN line through its END line in TEXT. A BEGIN with no END,
    an END with no BEGIN or a nested marker raises Refused: nothing is taken out of a file that cannot be read
    exactly."""
    spans, pos, cur = [], 0, None
    for ln in text.splitlines(keepends=True):
        bare = ln.rstrip("\n")
        if bare == begin:
            if cur is not None:
                raise Refused("fallback-block-unclear", f"custom.cfg: two {begin!r} lines with no END between them")
            cur = pos
        elif bare == end:
            if cur is None:
                raise Refused("fallback-block-unclear", f"custom.cfg: {end!r} with no BEGIN")
            spans.append((cur, pos + len(ln)))
            cur = None
        pos += len(ln)
    if cur is not None:
        raise Refused("fallback-block-unclear", f"custom.cfg: {begin!r} with no END")
    return spans


def without_fallback_blocks(text):
    """TEXT without the fallback's two blocks (everything else byte for byte)."""
    spans = sorted(block_spans(text, FB_BEGIN, FB_END) + block_spans(text, FB_APPLY_BEGIN, FB_APPLY_END))
    out, last = [], 0
    for a, b in spans:
        out.append(text[last:a])
        last = b
    out.append(text[last:])
    return "".join(out)


def custom_with_fallback(old):
    """custom.cfg for start, before its commit point: the old file (any earlier fallback blocks out) then the
    fallback block, rime-boot's include block and the apply block. Refused when it already has a rime-boot block."""
    base = without_fallback_blocks(old or "")
    if hook_block_span(base) is not None:
        raise Refused("boot-hook-present", "custom.cfg already has a rime-boot block: a NixOS entry is already there")
    sep = "" if base == "" or base.endswith("\n") else "\n"
    return base + sep + FALLBACK_BLOCK + INCLUDE_BLOCK + FALLBACK_APPLY_BLOCK


def fallback_state():
    """rime_move in the boot loader's ESP's boot.env ("fellback" = GRUB put the old system back), or None when it
    cannot be read."""
    dev = loader_esp()
    if dev is None:
        return None
    values = boot_env_read(dev)
    return (values or {}).get(MOVE_VAR)


def set_fallback_state(value):
    """Set rime_move in the boot loader's ESP's boot.env (boot_env_set); raises Failed when that ESP is unknown."""
    dev = loader_esp()
    if dev is None:
        raise Failed("the boot loader did not say which ESP it started from (no LoaderDevicePartUUID)")
    boot_env_set(dev, {MOVE_VAR: value})


# GRUB's block counts every start before its menu, whichever entry is then chosen. NixOS is the default, so this
# system runs while the count is still going only when someone chose it from the menu: that start was counted as a
# NixOS start that failed, and recover gives it back (one step down). A start whose count GRUB could not write is
# given back all the same; the fallback then needs one more failed NixOS start, never one fewer.
REFUND = {"tried1": "armed", "tried2": "tried1"}


def refund_start(state):
    back = REFUND[state]
    set_fallback_state(back)
    print(f"recover: this system was chosen from the boot menu while Rime OS on NixOS had not started well yet; GRUB "
          f"counted the start as a NixOS start ({state}), so the count goes back to {back}", flush=True)
    return EXIT_OK


def nixos_good_boots():
    """The boots NixOS recorded in @nixos's good-boots.json (rime-migrate-good-boot.service: each start that reached
    multi-user.target), read through a read-only mount of the btrfs top level. [] when there are none or the file
    cannot be read: only a readable record of a good start counts as one. [] as well until a person has logged in
    there (first-login.json, H3): a NixOS that reaches multi-user.target with a greeter nobody can get past is not a
    good start, and blessing it here would leave the machine on it with no fallback left."""
    facts = undo_facts()
    if facts.get("mode") != "live":
        return []
    root = facts["root"]
    dev = root["luks"]["mapper"] if root.get("luks") else root["device"]
    top = os.path.join(RUN_DIR, "top")
    os.makedirs(top, exist_ok=True)
    mount("-o", "ro,subvolid=5", dev, top)
    try:
        nb = os.path.join(top, "@nixos", "var/lib/rime/nixos-bridge")
        if not os.path.isfile(os.path.join(nb, "first-login.json")):
            return []
        with open(os.path.join(nb, "good-boots.json")) as f:
            boots = json.load(f).get("boots")
        return boots if isinstance(boots, list) else []
    except (OSError, ValueError, AttributeError):
        return []
    finally:
        run(["umount", top], check=False)


def write_record(rec):
    """Write STATE/state.json atomically and durably: a power cut mid-save leaves the old record or the new one, never
    half of one (an unreadable record is refused by every verb, recover included, and strands the machine), and a
    saved step is on disk before the work it names begins (measured in a KVM guest, 2026-12-14: start's in-place
    writes left the record two steps behind the step the power took)."""
    p = os.path.join(STATE, "state.json")
    with open(p + ".tmp", "w") as f:
        json.dump(rec, f, indent=1, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(p + ".tmp", p)
    dfd = os.open(STATE, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def undo_record_refusal(rec):
    """The refusal undo's record check means, or None. Undo is for a FINISHED move (`done` set), or an undo that
    stopped half way (its last step "undo": the record still says done until the very end, so re-running it
    continues). Anything else is not a move undo can take back."""
    p = os.path.join(STATE, "state.json")
    if rec is None:
        return ("nothing-to-undo", f"{p} does not exist: this machine was never moved")
    if "unreadable" in rec:
        return ("start-record-unreadable", f"{p} cannot be read ({rec['unreadable']}); look at it before anything else")
    if rec.get("done") is None:
        why = record_refusal(rec)
        if why is None:
            return ("nothing-to-undo", f"{p}: the last start rolled itself back; there is no move to undo")
        return ("start-unfinished", f"{p}: the start never finished (last step "
                f"{(rec.get('steps') or ['none'])[-1]!r}); undo only takes back a finished move")
    return None


class Unreadable(Exception):
    """A safety check could not read what it must read: the caller refuses, never assumes "nothing there"."""


def newest_change(root, after):
    """The first path under ROOT (ROOT included) whose ctime is later than AFTER (epoch seconds), or None. The kernel
    sets ctime on every write, create, delete, rename, chmod and chown (a directory's on every entry added or removed
    in it), and nothing in userspace can set it back: a later ctime anywhere means the tree was written after AFTER.
    A directory or name it cannot read raises Unreadable: a tree not read whole is not a tree unchanged."""
    try:
        if os.lstat(root).st_ctime > after:
            return root
    except FileNotFoundError:
        return None
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            it = os.scandir(d)
        except OSError as e:
            raise Unreadable(f"{shown(d)}: {e.strerror or e}") from e
        with it:
            for e in it:
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError as err:
                    raise Unreadable(f"{shown(e.path)}: {err.strerror or err}") from err
                if st.st_ctime > after:
                    return e.path
                if stat.S_ISDIR(st.st_mode):
                    stack.append(e.path)
    return None


def mounted_subvols(dev_paths, names, mountinfo="/proc/self/mountinfo"):
    """Mount points of NAMES (top-level subvolumes, or anything inside them) on the btrfs DEV_PATHS, from mountinfo:
    [(name, mount point)]. Raises Unreadable when mountinfo cannot be read: no answer is not "nothing mounted"."""
    found = []
    try:
        with open(mountinfo) as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise Unreadable(f"{mountinfo}: {e.strerror or e}") from e
    for ln in lines:
        fields = ln.split()
        if "-" not in fields:
            continue
        sep = fields.index("-")
        if len(fields) < sep + 3 or fields[sep + 1] != "btrfs" or fields[sep + 2] not in dev_paths:
            continue
        fsroot = fields[3].replace("\\040", " ")
        for n in names:
            if fsroot == "/" + n or fsroot.startswith("/" + n + "/"):
                found.append((n, fields[4]))
    return found


def hook_block_span(text):
    """(start, end) of the boot hook's include block in custom.cfg TEXT, or None when it has none. The block is whole
    lines: one line starting HOOK_BEGIN, through the HOOK_END line after it, with no other `### BEGIN`/`### END`
    marker line between them. One empty line after it goes too when the block starts the file or follows an empty
    line: the Secure Boot block's writer puts one empty line before itself, and without the hook's block it would be
    a stray second one (2026-11-12: the first real undo left custom.cfg one empty line longer than before the move).
    Anything else (two blocks, a BEGIN with no END, an END with no BEGIN, another block's marker inside) raises
    Refused: undo takes nothing out of a file it cannot read exactly."""
    lines = text.splitlines(keepends=True)
    begins = [i for i, ln in enumerate(lines) if ln.startswith(HOOK_BEGIN)]
    ends = [i for i, ln in enumerate(lines) if ln.rstrip("\n") == HOOK_END]
    if not begins and not ends:
        return None
    unclear = None
    if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
        unclear = f"{len(begins)} BEGIN and {len(ends)} END line(s) of the rime-boot block"
    else:
        inner = [ln for ln in lines[begins[0] + 1:ends[0]] if ln.startswith(("### BEGIN", "### END"))]
        if inner:
            unclear = f"another block's marker inside the rime-boot block: {inner[0].strip()!r}"
    if unclear:
        raise Refused("boot-hook-block-unclear", f"custom.cfg: {unclear}; nothing was changed. Take the rime-boot "
                      "block out by hand (keep a copy first), then run undo again")
    b, e = begins[0], ends[0]
    start = sum(len(ln) for ln in lines[:b])
    end = start + sum(len(ln) for ln in lines[b:e + 1])
    if e + 1 < len(lines) and lines[e + 1] == "\n" and (b == 0 or lines[b - 1] == "\n"):
        end += 1
    return start, end


def read_whole(p):
    """The whole of text file P (read() stops at 1 MiB), or None when it does not exist."""
    try:
        with open(p, "rb") as f:
            return f.read().decode()
    except FileNotFoundError:
        return None


def undo_boot_hook(bdir):
    """The boot hook's entry out of GRUB: its include block out of custom.cfg (hook_block_span; everything else in it
    kept byte for byte, checked by reading the whole file back; the old file kept beside it as custom.cfg.pre-undo),
    its menu file and its kernel directory (<boot>/rime/nixos; <boot>/rime only if then empty). Returns what it
    removed. Idempotent."""
    custom = read_whole(os.path.join(bdir, "grub2/custom.cfg"))
    if (not any(os.path.lexists(os.path.join(bdir, n)) for n in ("rime", "grub2/rime-nixos.cfg"))
            and (custom is None or not hook_block_span(custom) and without_fallback_blocks(custom) == custom)):
        return []   # nothing of the hook's is there: a /boot that cannot be written must not stop the rest
    with WritableBoot(bdir):
        return undo_boot_hook_writable(bdir)


def undo_boot_hook_writable(bdir):
    removed = []
    p = os.path.join(bdir, "grub2/custom.cfg")
    old = read_whole(p)
    span = hook_block_span(old) if old is not None else None
    fb = old is not None and without_fallback_blocks(old) != old
    if span or fb:
        new = old[:span[0]] + old[span[1]:] if span else old
        new = without_fallback_blocks(new)
        for path, text in ((p + ".pre-undo", old), (p + ".rime-undo", new)):
            with open(path, "w") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
        os.replace(p + ".rime-undo", p)
        if read_whole(p) != new:
            raise Failed(f"{p}: read back, it is not the old file without the rime-boot block "
                         f"(the old file is {p}.pre-undo)")
        removed.append("custom.cfg rime-boot block" + (" and the fallback blocks" if fb else ""))
    menu = os.path.join(bdir, "grub2/rime-nixos.cfg")
    if os.path.lexists(menu):
        os.unlink(menu)
        removed.append("grub2/rime-nixos.cfg")
    kdir = os.path.join(bdir, "rime", "nixos")
    if os.path.isdir(kdir) and not os.path.islink(kdir):
        shutil.rmtree(kdir)
        removed.append("rime/nixos")
    try:
        os.rmdir(os.path.join(bdir, "rime"))
    except OSError:
        pass
    os.sync()
    return removed


def undo_targets(top):
    """Every subvolume undo deletes, deepest first within each of UNDO_SUBVOLS (a NixOS boot makes nested ones, e.g.
    @nixos/var/lib/machines), in UNDO_SUBVOLS order. None when the subvolumes cannot be listed."""
    paths = subvolume_paths(top)
    if paths is None:
        return None
    out = []
    for n in UNDO_SUBVOLS:
        mine = [p for p in paths if p == n or p.startswith(n + "/")]
        out += sorted(mine, key=lambda p: (-p.count("/"), p))
    return out


def undo_facts():
    """What undo needs of the running system, and no more (collect_live reads the whole home): booted from ostree,
    the root btrfs device (its LUKS mapping when it has one), its label, and whether /boot is the top level's
    directory or a partition, and whether /boot is mounted at all (ostree mounts it in both layouts: a /boot that is
    not a mount point is a boot partition missing, and findmnt would then answer for the root)."""
    if not os.path.exists("/run/ostree-booted"):
        return {"mode": "not-ostree"}
    devs = lsblk()
    sysroot = "/sysroot" if os.path.ismount("/sysroot") else "/"
    fm = json.loads(run(["findmnt", "-n", "-J", "-o", "SOURCE,FSTYPE,UUID", "--target", sysroot]).stdout)
    fm = fm["filesystems"][0]
    src = re.sub(r"\[.*\]$", "", fm["source"])
    rdev = next((d for d in devs if d["name"] == src or os.path.realpath(d["name"]) == os.path.realpath(src)), None)
    if rdev is None or fm["fstype"] != "btrfs":
        raise Failed(f"the root {src} is not a btrfs block device lsblk knows")
    bf = json.loads(run(["findmnt", "-n", "-J", "-o", "UUID", "--target", "/boot"]).stdout)["filesystems"][0]
    same = (bf.get("uuid") or "").lower() == (fm.get("uuid") or "").lower()
    return {"mode": "live", "root": {"device": rdev["name"], "label": rdev.get("label"), "luks": luks_of(devs, rdev)},
            "boot": {"kind": "top-level-dir" if same else "partition", "mounted": os.path.ismount("/boot")}}


def cmd_undo(a):
    _lock = start_lock()  # no start (or second undo) while this runs
    rec = start_record()
    why = undo_record_refusal(rec)
    if why:
        raise Refused(*why)
    fallback = getattr(a, "fallback", False)  # recover, at the boot GRUB's fallback started (B1)
    back = getattr(a, "back", False)          # `rime migrate back`, or recover over NixOS's back request (H3)
    facts = undo_facts()
    if facts.get("mode") != "live":
        raise Refused("not-live", "undo runs on the booted bootc system only")
    root = facts["root"]
    dev = root["luks"]["mapper"] if root.get("luks") else root["device"]
    top = os.path.join(RUN_DIR, "top")
    os.makedirs(top, exist_ok=True)
    # A plan (no --yes) mounts the top level read-only: it changes nothing, not even an atime.
    mount("-o", "subvolid=5" if a.yes else "ro,subvolid=5", dev, top)
    try:
        refusals = []
        nb = os.path.join(top, "@nixos", "var/lib/rime/nixos-bridge")
        if os.path.exists(os.path.join(nb, "finish.json")):
            refusals.append(("finished", "`rime migrate finish` ran on NixOS: the old system is gone, nothing to undo"))
        try:
            with open(os.path.join(nb, "good-boots.json")) as f:
                boots = json.load(f).get("boots") or []
        except FileNotFoundError:
            boots = []
        except (OSError, ValueError, AttributeError) as e:
            boots = [f"unreadable: {e}"]
        if boots:
            refusals.append(("nixos-used", f"NixOS reached multi-user.target {len(boots)} time(s) since the move "
                             f"({nb}/good-boots.json): its home may hold work the old one does not have"))
        done = datetime.datetime.fromisoformat(rec["done"]).timestamp()
        if fallback or back:
            # At boot (recover) and for the way back nothing is walked (M5: a home of millions of names would hold the
            # boot for minutes): a person logged in on NixOS is what can have written @home, and either way these keep
            # the subvolumes rather than delete them. first-login.json is a login at the greeter; any-login.json is a
            # login by any means (a text console, ssh), which NixOS records before its start may have been counted.
            for marker in NIXOS_LOGIN_MARKERS:
                login = os.path.join(nb, marker)
                if os.path.lexists(login):
                    refusals.append(("home-changed-since-move", f"someone logged in on Rime OS on NixOS ({login}): "
                                     "its home may hold work the old one does not have"))
                    break
        else:
            print("reading @home for anything written after the move (one stat per name; minutes for millions)",
                  flush=True)
            try:
                changed = newest_change(os.path.join(top, "@home"), done)
                if changed:
                    refusals.append(("home-changed-since-move", f"{shown(changed)} changed after the move finished "
                                     f"({rec['done']}): something wrote NixOS's home; undo would delete it"))
            except Unreadable as e:
                refusals.append(("home-unreadable", f"{e}: @home was not read whole, so undo cannot say nothing "
                                 "wrote it"))
        try:
            busy = mounted_subvols({root["device"], dev, os.path.realpath(dev)}, UNDO_SUBVOLS)
            if busy:
                refusals.append(("subvolume-in-use", "mounted: " + ", ".join(f"{n} at {shown(m)}" for n, m in busy)))
        except Unreadable as e:
            refusals.append(("mounts-unreadable", f"{e}: undo cannot tell whether a subvolume it deletes is mounted"))
        targets = undo_targets(top)
        if targets is None:
            refusals.append(("subvolumes-unlisted", f"`btrfs subvolume list {top}` failed"))
        bdir = os.path.join(top, "boot") if facts["boot"]["kind"] == "top-level-dir" else "/boot"
        if not facts["boot"].get("mounted"):
            refusals.append(("boot-unmounted", "/boot is not mounted: the NixOS entry is on the boot filesystem, "
                             "and undo would leave it there. Mount /boot (`sudo mount /boot`) and run undo again"))
        else:
            try:
                hook_block_span(read_whole(os.path.join(bdir, "grub2/custom.cfg")) or "")
            except Refused as e:
                refusals.append((e.name, str(e)))
        kept, kept_why = [], []
        if back:
            # The way back keeps every subvolume, whatever NixOS wrote in them: nothing is deleted on the person's
            # request to go back; `rime migrate cleanup` deletes them later, when they say so.
            kept_why = [(n, t) for n, t in refusals if n in KEEP_ON_FALLBACK] or [
                ("back", "the way back keeps them: `sudo rime migrate cleanup` deletes them once nothing in them is "
                 "needed")]
            refusals = [(n, t) for n, t in refusals if n not in KEEP_ON_FALLBACK]
            kept = targets if targets is not None else [s for s in UNDO_SUBVOLS if "/" not in s]
            targets = []
        elif fallback:
            # Rime OS on NixOS did not start well twice and the boot loader put this system back. Undo's data
            # refusals protect what NixOS may have written; here they decide only whether its subvolumes are deleted:
            # the move is taken back either way (the old system is what runs, so it must update), and anything NixOS
            # wrote stays where it is.
            kept_why = [(n, t) for n, t in refusals if n in KEEP_ON_FALLBACK]
            if kept_why:
                refusals = [(n, t) for n, t in refusals if n not in KEEP_ON_FALLBACK]
                kept = targets if targets is not None else [s for s in UNDO_SUBVOLS if "/" not in s]
                targets = []
        if refusals:
            for name, text in refusals:
                print(f"REFUSED [{name}] {text}")
            return EXIT_REFUSED
        # `relabelled_from` present = start relabelled; its value None = there was no label (put back: none)
        label_back = (rec["relabelled_from"] or "") if ("relabelled_from" in rec
                                                         and root.get("label") == ROOT_LABEL) else None
        print(f"undo of the move finished {rec['done']}:")
        print(f"  boot: the NixOS entry out of {bdir}/grub2 (custom.cfg's rime-boot block, rime-nixos.cfg) and "
              f"{bdir}/rime/nixos; the ostree entries and custom.cfg's other blocks stay")
        if kept:
            print("  keep: " + ", ".join(kept) + " (in the btrfs top level; delete them with `btrfs subvolume "
                  "delete` once nothing in them is needed): " + "; ".join(f"[{n}] {t}" for n, t in kept_why))
        else:
            print("  delete: " + (", ".join(targets) or "nothing (already gone)"))
        label_text = "unchanged" if label_back is None else f"{ROOT_LABEL} -> {label_back or '(none)'}"
        print(f"  label: {label_text}")
        print(f"  old side: unmask {', '.join(rec.get('masked', [])) or 'nothing'}; start its update timers")
        print("  the old system and its home are not touched; @pre-nixos (the restore point) goes last")
        if not a.yes:
            print("nothing was changed; run again with --yes to undo the move")
            return EXIT_OK

        def save():
            write_record(rec)   # atomic: an undo the power took must be able to continue

        def step(s):
            rec["steps"].append(s)
            save()
            print(f"== {s}", flush=True)

        rec.setdefault("steps", [])
        rec.setdefault("undo_started", datetime.datetime.now(datetime.timezone.utc).isoformat())
        if fallback:
            rec["fallback"] = "fellback"
        if back:
            rec["back"] = rec.get("back") or datetime.datetime.now(datetime.timezone.utc).isoformat()
        if kept:
            rec["fallback_kept"] = {"subvolumes": kept, "why": [[n, t] for n, t in kept_why]}
        # The record keeps `done` until the very end: an undo that stops half way still reads as moved (every bootc
        # verb refused) and `undo` continues it; each step below is idempotent.
        step("undo")
        try:
            rec["undo_boot"] = undo_boot_hook(bdir)
            save()
            for p in targets:
                # committed before the record says so: a delete still in btrfs's open transaction is lost to a
                # power cut while the fsynced record survives it (measured in a KVM guest, 2026-12-15)
                run(["btrfs", "subvolume", "delete", "--commit-after", os.path.join(top, p)])
            rec["undo_deleted"] = targets
            save()
            if label_back is not None:
                run(["btrfs", "filesystem", "label", top, label_back])
                run(["btrfs", "filesystem", "sync", top])
            left = len(rec.get("old_side_left", []))
            unmask_old_side(rec, start_timers=False)
            if len(rec["old_side_left"]) > left:
                save()
                raise Failed("the old side's units were not all restored: " + "; ".join(rec["old_side_left"][left:]))
            if "timers_running" not in rec:
                # Records from before 2026-11-11 (#164) do not say which timers ran: start the ones enabled. Asked only
                # once the masks are gone: systemd answers `masked`, never `enabled`, for a masked unit.
                rec["timers_running"] = [u for u in OLD_SIDE_TIMERS if run(
                    ["systemctl", "is-enabled", "--quiet", u], check=False).returncode == 0]
        except BaseException as e:
            raise Failed(f"undo stopped ({e or type(e).__name__}); the record still says moved: run "
                         "`rime migrate undo --yes` again to continue") from e
        rec["undone"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        rec["done_before_undo"] = rec["done"]
        rec["done"] = None
        rec["failed"] = BACK_KEPT if back else FELL_BACK_KEPT if kept else UNDONE
        step("rolled back")
        req = back_request_path()
        if os.path.lexists(req):
            os.unlink(req)   # answered: a later start of this system must not take anything back again
        # The timers start only now: one that fires at once (rime-update-check's OnBootSec passed long ago) must read
        # a record that no longer says moved, or its check is refused and the unit left failed. From recover
        # (rime-migrate-recover.service, ordered before rime-update-check.timer) the start is queued, never waited for.
        bad = start_old_timers(rec, block=not getattr(a, "from_recover", False))
        if bad:
            save()
            print(f"{PROG}: undone, but {', '.join(bad)} did not start: run `sudo systemctl start {' '.join(bad)}` "
                  "(they are enabled, so the next boot starts them too)", file=sys.stderr)
            return EXIT_FAILED
        if back:
            print("taken back: this system is as it was before the move and `rime update` works again. Everything "
                  f"written on Rime OS on NixOS is still there: {', '.join(kept)} in the btrfs top level (your files "
                  "from there: `sudo mount -o subvol=@home <the root device> /mnt`, then /mnt/<your name>). "
                  "`sudo rime migrate cleanup` deletes them once nothing in them is needed")
        elif kept:
            print("taken back: the old system is as it was before the move and `rime update` works again; "
                  f"{', '.join(kept)} stay in the btrfs top level with whatever NixOS wrote in them")
        else:
            print("undone: the old system is as it was before the move; `rime update` works again. The disk space "
                  "comes back over the next minutes (btrfs frees deleted subvolumes in the background)")
        return EXIT_OK
    finally:
        run(["umount", top], check=False)


def cmd_cleanup(a):
    """M4: delete the subvolumes a move left after it was taken back (the fallback and `rime migrate back` keep them,
    and a rollback the kernel refused a delete in leaves them), so a later move is not refused `already-started` for
    good. Only when no move is in progress or done; a plan without --yes. Every delete is checked: the record says
    cleaned only when they are all gone."""
    _lock = start_lock()
    rec = start_record()
    if rec is not None:
        if "unreadable" in rec:
            raise Refused("start-record-unreadable", f"{os.path.join(STATE, 'state.json')} cannot be read "
                          f"({rec['unreadable']}); nothing was changed")
        why = record_refusal(rec)
        if why is not None:
            raise Refused("move-not-taken-back", f"{why[1]}: cleanup deletes only what a move that was taken back "
                          "left behind")
    facts = undo_facts()
    if facts.get("mode") != "live":
        raise Refused("not-live", "cleanup runs on the booted bootc system only")
    root = facts["root"]
    dev = root["luks"]["mapper"] if root.get("luks") else root["device"]
    top = os.path.join(RUN_DIR, "top")
    os.makedirs(top, exist_ok=True)
    mount("-o", "subvolid=5" if a.yes else "ro,subvolid=5", dev, top)
    try:
        targets = undo_targets(top)
        if targets is None:
            raise Refused("subvolumes-unlisted", f"`btrfs subvolume list {top}` failed; nothing was changed")
        if not targets:
            print("cleanup: no subvolume of a move is left; nothing to do")
            return EXIT_OK
        busy = mounted_subvols({root["device"], dev, os.path.realpath(dev)}, UNDO_SUBVOLS)
        if busy:
            raise Refused("subvolume-in-use", "mounted: " + ", ".join(f"{n} at {shown(m)}" for n, m in busy))
        print("cleanup: these subvolumes of a move that was taken back are still in the btrfs top level:")
        for t in targets:
            print(f"  {t}")
        nb = os.path.join(top, "@nixos", "var/lib/rime/nixos-bridge")
        if any(os.path.lexists(os.path.join(nb, m)) for m in NIXOS_LOGIN_MARKERS):
            print("  someone logged in on Rime OS on NixOS: @home may hold files this system's home does not have. "
                  f"Look first: sudo mount -o ro,subvol=@home {dev} /mnt")
        if not a.yes:
            print("nothing was changed; run again with --yes to delete them")
            return EXIT_OK
        for t in targets:
            # each delete checked by what is left, below: one the kernel refuses does not stop the others
            run(["btrfs", "subvolume", "delete", "--commit-after", os.path.join(top, t)], check=False)
        left = [t for t in targets if os.path.lexists(os.path.join(top, t))]
        if left:
            raise Failed("still there after the delete: " + ", ".join(left))
        if rec is not None:
            rec["cleaned"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
            rec["cleaned_subvolumes"] = targets
            write_record(rec)
        print("cleanup: deleted; the disk space comes back over the next minutes, and a move can start again")
        return EXIT_OK
    finally:
        run(["umount", top], check=False)


RECOVERED = "stopped without finishing (power lost or killed); rolled back by `rime migrate recover`"
COMPLETED = object()   # recover_unfinished completed a record cut past its commit point (M3)


def menu_gone():
    """True when the boot loader's NixOS menu file is not there (`rime migrate back` renamed it away)."""
    facts = undo_facts()
    if facts.get("mode") != "live" or not facts["boot"].get("mounted"):
        return False
    if facts["boot"]["kind"] != "top-level-dir":
        return not os.path.lexists("/boot/grub2/rime-nixos.cfg")
    root = facts["root"]
    dev = root["luks"]["mapper"] if root.get("luks") else root["device"]
    top = os.path.join(RUN_DIR, "top")
    os.makedirs(top, exist_ok=True)
    mount("-o", "ro,subvolid=5", dev, top)
    try:
        return not os.path.lexists(os.path.join(top, "boot/grub2/rime-nixos.cfg"))
    finally:
        run(["umount", top], check=False)


def cmd_recover(a):
    rec = start_record()
    if rec is None:
        print("recover: no start record; nothing to recover")
        return EXIT_OK
    if "unreadable" in rec:
        raise Refused("start-record-unreadable", f"{os.path.join(STATE, 'state.json')} cannot be read "
                      f"({rec['unreadable']}); nothing was changed")
    steps = rec.get("steps") if isinstance(rec.get("steps"), list) else []
    if "failed" in rec and steps and steps[-1] == "rolled back":
        print("recover: the last start rolled itself back; nothing to recover")
        return EXIT_OK
    # GRUB's fallback (B1): only a start that armed it is asked, and only `fellback` (two starts of NixOS that never
    # got to rime-boot mark-good, then GRUB put this system back) takes anything back.
    fstate = fallback_state() if rec.get("fallback") is not None else None
    fell = fstate == "fellback"
    if rec.get("done") is not None:
        if rec.get("fallback") is not None and fstate is None:
            # Never "nothing to recover" on a count it could not read: that is a fallback start whose take-back, or a
            # start picked from the menu whose give-back, silently did not happen
            raise Failed("the automatic fallback is armed, but its count (EFI/rime/boot.env on the ESP the boot loader "
                         "started from) cannot be read; nothing was changed, and rime-migrate-recover.service tries "
                         "again at the next start")
        if os.path.lexists(back_request_path()):
            # H3: `rime migrate back` on NixOS asked for this, and took the NixOS menu out (its commit). Before the
            # count: this start was not a pick from the menu, it is the only system GRUB offers.
            if menu_gone():
                print("recover: Rime OS on NixOS asked to go back (`rime migrate back`); taking the move back and "
                      "keeping everything written there", flush=True)
                return cmd_undo(argparse.Namespace(yes=True, back=True, from_recover=True))
            print("recover: a request to go back is here, but the NixOS menu is still in the boot loader (the way "
                  "back stopped before its commit): nothing is taken back; run `rime migrate back` again on NixOS, "
                  "or `sudo rime migrate back --yes` here", flush=True)
        if fstate in REFUND:
            return refund_start(fstate)
        if not fell:
            print("recover: the last start finished; nothing to recover")
            return EXIT_OK
        boots = nixos_good_boots()
        if boots:
            try:
                set_fallback_state("blessed")
            except (Failed, OSError) as e:
                print(f"recover: NixOS reached multi-user.target {len(boots)} time(s), but the boot loader's count could "
                      f"not be set to blessed ({e}): taking the move back as a fallback does", flush=True)
            else:
                print(f"recover: Rime OS on NixOS started well {len(boots)} time(s) since the move (its good-boots.json) "
                      "but could not record it for the boot loader, which therefore started this system again. Nothing "
                      "is taken back: the boot loader's count now says blessed, and the next start is Rime OS on NixOS",
                      flush=True)
                return EXIT_OK
        print(f"recover: Rime OS on NixOS did not start well in {FALLBACK_TRIES} starts, so the boot loader started "
              "this system again; taking the move back (`rime migrate undo`)", flush=True)
        return cmd_undo(argparse.Namespace(yes=True, fallback=True, from_recover=True))
    lock = start_lock()  # a start that is RUNNING holds it: never roll back under a live start
    try:
        r = recover_unfinished(rec, steps, fell)
    finally:
        lock.close()
    if r is COMPLETED:
        return cmd_recover(a)   # now a finished move: the count (a pick from the menu is given back) as for any
    return r


def recover_unfinished(rec, steps, fell=False):
    facts = undo_facts()
    if facts.get("mode") != "live":
        raise Refused("not-live", "recover runs on the booted bootc system only")
    root = facts["root"]
    dev = root["luks"]["mapper"] if root.get("luks") else root["device"]
    top = os.path.join(RUN_DIR, "top")
    os.makedirs(top, exist_ok=True)
    mount("-o", "subvolid=5", dev, top)
    try:
        bdir = os.path.join(top, "boot") if facts["boot"]["kind"] == "top-level-dir" else "/boot"
        if not facts["boot"].get("mounted"):
            raise Refused("boot-unmounted", "/boot is not mounted: recover cannot tell whether the start wrote its "
                          "boot entry; nothing was changed")
        custom = read_whole(os.path.join(bdir, "grub2/custom.cfg"))
        block = hook_block_span(custom or "")
        # The commit point is the menu file. A start that armed the fallback writes rime-boot's include block itself
        # before it (inert without the menu file); an older start's block came with the menu file, so it counts.
        committed = os.path.lexists(os.path.join(bdir, "grub2/rime-nixos.cfg")) or (block and "fallback" not in rec)
        if committed and fell:
            print("recover: the start wrote the NixOS boot entry, but Rime OS on NixOS did not start well in "
                  f"{FALLBACK_TRIES} starts and the boot loader started this system again: rolling the start back",
                  flush=True)
            rec["fallback"] = "fellback"
        elif committed:
            # M3: past the commit point the move stands. The record is completed here (the checks after the commit
            # point did not run, and it says so), so this start is a pick from the menu like any other, refunded
            # below, and NixOS's own first good boot has nothing left to complete. Never a unit failed at every start.
            rec["done"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
            rec["completed_after_cut"] = ("the start stopped past its commit point (last step "
                                          f"{steps[-1] if steps else 'none'!r}); completed by recover on the old "
                                          "system. The fsck gate and the containment check after the commit point "
                                          "did not run")
            rec.setdefault("steps", []).append("done")
            write_record(rec)
            print("recover: the start wrote the NixOS boot entry before it stopped, so the move stands: its record "
                  "is completed; the next start is Rime OS on NixOS", flush=True)
            return COMPLETED
        busy = mounted_subvols({root["device"], dev, os.path.realpath(dev)}, UNDO_SUBVOLS)
        if busy:
            raise Refused("subvolume-in-use", "mounted: " + ", ".join(f"{n} at {shown(m)}" for n, m in busy))
        targets = undo_targets(top)
        if targets is None:
            raise Refused("subvolumes-unlisted", f"`btrfs subvolume list {top}` failed; nothing was changed")
        label_back = (rec["relabelled_from"] or "") if ("relabelled_from" in rec
                                                         and root.get("label") == ROOT_LABEL) else None

        def save():
            write_record(rec)

        def step(s):
            rec.setdefault("steps", []).append(s)
            save()
            print(f"== {s}", flush=True)

        print(f"recover: the start of {rec.get('started', 'unknown')} stopped at step "
              f"{steps[-1] if steps else 'none'!r} before its boot entry; removing what it made: "
              + (", ".join(targets) or "no subvolumes"), flush=True)
        rec.setdefault("recover_started", datetime.datetime.now(datetime.timezone.utc).isoformat())
        # Each step is idempotent: a recover the power also took runs again at the next boot and continues.
        step("recover")
        rec["recover_boot"] = undo_boot_hook(bdir)
        save()
        for p in targets:
            run(["btrfs", "subvolume", "delete", "--commit-after", os.path.join(top, p)])   # as in cmd_undo
        rec["recover_deleted"] = targets
        save()
        if label_back is not None:
            run(["btrfs", "filesystem", "label", top, label_back])
            run(["btrfs", "filesystem", "sync", top])
        left = len(rec.get("old_side_left", []))
        unmask_old_side(rec, start_timers=False)
        if len(rec["old_side_left"]) > left:
            save()
            raise Failed("the old side's units were not all restored: " + "; ".join(rec["old_side_left"][left:]))
        rec["failed"] = RECOVERED
        step("rolled back")
        bad = start_old_timers(rec, block=False)
        if bad:
            save()
            print(f"{PROG}: recovered, but {', '.join(bad)} did not start (the next boot starts them)",
                  file=sys.stderr)
        print("recover: the old system is as it was before the start; `rime update` works again")
        return EXIT_OK
    finally:
        run(["umount", top], check=False)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(prog=PROG, description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--explain", action="store_true")
    c.add_argument("--json", action="store_true")
    c.add_argument("--backup")
    c.add_argument("--disk", action="append", default=[])
    c.add_argument("--payload")
    r = sub.add_parser("repair-e")
    r.add_argument("--confirm", action="store_true")
    k = sub.add_parser("key-export")
    k.add_argument("--to", required=True)
    s = sub.add_parser("start")
    s.add_argument("--backup")
    s.add_argument("--payload", required=True)
    s.add_argument("--yes", action="store_true")
    s.set_defaults(disk=[])
    u = sub.add_parser("undo")
    u.add_argument("--yes", action="store_true")
    u.set_defaults(disk=[], backup=None, payload=None)
    v = sub.add_parser("recover")
    v.set_defaults(disk=[], backup=None, payload=None)
    bk = sub.add_parser("back")
    bk.add_argument("--yes", action="store_true")
    bk.set_defaults(disk=[], backup=None, payload=None, back=True)
    cl = sub.add_parser("cleanup")
    cl.add_argument("--yes", action="store_true")
    cl.set_defaults(disk=[], backup=None, payload=None)
    a = ap.parse_args(argv)
    if os.geteuid() != 0:
        print(f"{PROG}: needs root (sudo rime migrate {a.cmd})", file=sys.stderr)
        return EXIT_USAGE
    in_private_namespace(argv)
    try:
        return {"check": cmd_check, "repair-e": cmd_repair_e, "key-export": cmd_key_export,
                "start": cmd_start, "undo": cmd_undo, "recover": cmd_recover, "back": cmd_undo,
                "cleanup": cmd_cleanup}[a.cmd](a)
    except Refused as e:
        print(f"REFUSED [{e.name}] {e}")
        return EXIT_REFUSED
    except Failed as e:
        print(f"{PROG}: FAILED: {e}", file=sys.stderr)
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
