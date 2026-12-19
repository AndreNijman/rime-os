#!/usr/bin/env python3
"""rime-boot: Rime's boot.loader.external hook (PLAN.md D3 v1 chain, D9, decision A8).

The chain is Fedora's Microsoft-signed shim -> Fedora-signed GRUB -> a MOK-signed NixOS kernel. GRUB and shim are
installed by the installer (fresh machines) or are bootc's (migrated machines); this hook never installs, updates or
registers a boot loader. It never runs bootctl, grub-install, grub2-* or efibootmgr and never writes NVRAM.

What it does, on every `switch-to-configuration boot|switch` (NixOS calls it with the new toplevel as $1) and on
`rime-boot install` (rime gc / rime rollback, D6 section 8.7):

  1. reads the system profile's generations (/nix/var/nix/profiles/system-<N>-link), keeps the newest
     `configurationLimit` plus the profile's current generation, the booted one and every pinned one;
  2. copies each kept generation's kernel (realpath of <toplevel>/kernel, so a MOK-signed image that the kernel
     module links there is what boots), the early-microcode cpios its bootspec names (org.rimeos.microcode.v1,
     only the vendor(s) host.toml [boot] microcode asks for) and its initrd into <boot>/rime/nixos/ under
     content-addressed names (<sha256>-<store name>): a microcode file is stored ONCE for every generation that
     shares it, and each entry lists it as its own initrd before the generation's initrd;
     when the files do not fit above the floor, the oldest generations that are not current, booted or pinned
     are left out of the menu until they do (making room first, see "Space"); it refuses, writing nothing, only
     when the current, booted and pinned generations alone do not fit;
  3. writes the menu for the machine's layout:
       bls         fresh installs (the FAT ESP is /boot): one BLS entry per generation in <boot>/loader/entries,
                   read by Fedora GRUB's blscfg, plus <boot>/grub2/rime-nixos.cfg (default + timeout);
       custom-cfg  migrated bootc machines: every menu entry in <boot>/grub2/rime-nixos.cfg, sourced from GRUB's
                   custom.cfg. ostree's /boot/loader, loader.N and /boot/ostree are never touched;
     the profile's current generation is the default, the others are listed as "Rime (generation N, <date>)";
     a specialisation that asks for an entry (<toplevel>/specialisation/<name>/rime-boot-entry, its title) is
     listed after its generation, for the current and the booted generation only, as "Rime (generation N, <title>,
     <date>)" with the id rime-generation-N-<name>;
  4. garbage-collects files in <boot>/rime/nixos/ that no entry names, and stale rime-generation-*.conf entries.

Order (a power cut at any point leaves a bootable menu): kernel/initrd written to a temporary name, fsynced,
renamed, directory fsynced; then entries; then the menu file (tmp + fsync + rename); only then is anything removed.

Space: when the new files fit only after the files of generations no longer listed are removed, the hook first
writes a menu of the kept generations whose files are already on disk (bootable as it stands), removes what that
menu does not name, and only then copies; a power cut in between boots one of those generations.

Recovery in v1 is manual (D3, D9): every kept generation is listed, so a user whose new generation does not boot
picks an older one. The menu is shown (timeout_style=menu, `timeout` seconds) unless the previous start went well
(`hideMenu`, the default): then GRUB waits 1 s with the menu hidden, Esc shows it. "Went well" is a flag on the ESP
GRUB was loaded from (EFI/rime/boot.env, a GRUB environment block: GRUB can write one on FAT, not on btrfs). GRUB
clears it on every start before booting; `rime-boot mark-good` (rime-boot-good.service, once the system reached
multi-user.target and the greeter) sets it again. A start that never gets there leaves it cleared, so the next
start shows the menu. Every failure (no flag file, GRUB cannot write it, no ESP found, an entry for another system
in custom.cfg) ends in the menu being shown. This hook counts no starts between NixOS generations: bootupd's static
GRUB config has no counting scripts. The one count is the bridge's, for a machine moved from bootc: blocks of its own
around this hook's include block in custom.cfg, kept byte for byte by custom_cfg(), read this flag to decide whether
NixOS ever started well (files/system/libexec/rime-migrate, "The automatic fallback"). See
nix/pkgs/rime-boot/README.md.

`rime-boot mark-good` finds the ESP by the LoaderDevicePartUUID EFI variable (the Boot Loader Interface; Fedora's
GRUB sets it to the partition it was loaded from, the same device as GRUB's $cmdpath), mounts it in the unit's
private mount namespace when it is not mounted already, and writes only EFI/rime/boot.env there. It never writes
an ESP that holds Windows Boot Manager.

`rime-boot oneshot <name>` makes the NEXT start boot the current generation's specialisation <name> once: it sets
rime_oneshot=<name> in the same EFI/rime/boot.env, and the menu's one-shot block clears it BEFORE honouring it, so a
start that does not come up is followed by the default entry with nobody doing anything. The block also sets GRUB's
`fallback` to the default entry, so an entry whose kernel shim refuses at that start boots the default entry
instead of waiting at "Press any key" (measured: nix/probe/ovmf/anticheat-nixos, README). A pending one-shot the
written menu cannot honour (its entry left out) is cleared by the hook (`install`, when the ESP is mounted) and by
mark-good, so it never starts later when a menu lists the entry again. No NVRAM write, no boot loader change.
`rime-boot oneshot --clear` withdraws it.

A specialisation whose toplevel carries rime-boot-entry-keys is listed only when it can start: Secure Boot off, or
one of the certificates it names in the MOK list (MokListRT) or db.

`rime-boot check` is read-only: it prints (JSON) which generation the menu boots by default and whether that is the
profile's current generation with every file in place (exit 0), or not (exit 1). Exit 2 = error, 3 = refused.
"""

import argparse
import errno
import hashlib
import json
import os
import re
import stat
import struct
import sys
import time

try:
    import tomllib
except ImportError:  # pragma: no cover - python < 3.11 is not shipped
    tomllib = None

EXIT_STALE = 1
EXIT_ERROR = 2
EXIT_REFUSED = 3

ENTRY_PREFIX = "rime-generation-"
MENU_FILE = "rime-nixos.cfg"
TMP_PREFIX = ".rime-boot-tmp-"
BLOCK_BEGIN = "### BEGIN rime-boot (written by rime-boot; do not edit inside this block) ###"
BLOCK_END = "### END rime-boot ###"
INCLUDE_BLOCK = (
    BLOCK_BEGIN + "\n"
    "if [ -f ${prefix}/" + MENU_FILE + " ]; then\n"
    "  source ${prefix}/" + MENU_FILE + "\n"
    "fi\n" + BLOCK_END + "\n"
)
LAYOUTS = ("bls", "custom-cfg")
# Hiding the menu after a good start (hideMenu; see the module docstring and README "Hiding the menu").
GOOD_ENV_REL = ("EFI", "rime", "boot.env")
GOOD_VAR = "rime_boot_ok"
ENVBLK_HEADER = "# GRUB Environment Block\n"
ENVBLK_SIZE = 1024
LOADER_GUID = "4a67b082-0a4c-41cf-b6c7-440b29bb8c4f"  # the Boot Loader Interface's vendor GUID (LoaderInfo, ...)
PARTUUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
# After `set default=` (custom-cfg: after every entry). GRUB's own device is the "(hdX,gptY)" part of $cmdpath
# (upstream GRUB) or of $fw_path (Fedora's GRUB, where $cmdpath is empty: measured in OVMF); every command is guarded,
# so a missing or unwritable flag file leaves the menu shown and prints nothing. The flag is cleared BEFORE the menu
# is hidden: if GRUB cannot write it, the menu stays.
ESP_SEARCH = r"""set rime_boot_esp=
regexp --set=1:rime_boot_esp '^(\([^)]+\))/' "${cmdpath}"
if [ -z "${rime_boot_esp}" ]; then
  regexp --set=1:rime_boot_esp '^(\([^)]+\))/' "${fw_path}"
fi
"""
HIDE_TEST = r"""    if [ "${rime_boot_ok}" = "1" ]; then
      set rime_boot_ok=0
      if save_env --file ${rime_boot_esp}/EFI/rime/boot.env rime_boot_ok; then
        set timeout_style=hidden
        set timeout=1
      fi
    fi
"""
HIDE_BLOCK = (
    "# The last start went well (rime-boot mark-good set the flag): wait 1 s with the menu hidden; Esc shows it.\n"
    + ESP_SEARCH
    + """if [ -n "${rime_boot_esp}" ]; then
  if [ -f ${rime_boot_esp}/EFI/rime/boot.env ]; then
    set rime_boot_ok=
    load_env --file ${rime_boot_esp}/EFI/rime/boot.env rime_boot_ok
"""
    + HIDE_TEST
    + "  fi\nfi\n"
)
# `rime-boot oneshot <name>`: boot the default generation's specialisation <name> at the next start only. The variable
# is cleared (save_env) BEFORE `default` is changed, and only when the clear was written: a start that fails cannot
# repeat itself, and an ESP GRUB cannot write boots the default entry. One `if` per listed specialisation of the
# default generation (no `set default="${...}"` from the file: only an entry this menu lists can be chosen). Each also
# sets `fallback` to the default generation's own entry: when the chosen entry fails to load (shim refuses its kernel:
# a key removed, a dbx or SBAT revocation), GRUB boots the default entry instead of stopping at "Press any key".
# The block shares HIDE_BLOCK's ESP search and load_env (one each, not two: every GRUB command is measured into
# PCR 8); a menu without one-shot entries carries HIDE_BLOCK alone, byte for byte as before.
ONESHOT_HEAD = (
    "# A one-shot start of another entry of the default generation (rime-boot oneshot): cleared before it is honoured.\n"
    + ESP_SEARCH
    + """if [ -n "${rime_boot_esp}" ]; then
  if [ -f ${rime_boot_esp}/EFI/rime/boot.env ]; then
    set rime_oneshot=
"""
)
ONESHOT_LOAD = "    load_env --file ${rime_boot_esp}/EFI/rime/boot.env rime_oneshot"
ONESHOT_TEST = """    if [ -n "${rime_oneshot}" ]; then
      set rime_boot_next="${rime_oneshot}"
      set rime_oneshot=
      if save_env --file ${rime_boot_esp}/EFI/rime/boot.env rime_oneshot; then
"""
ONESHOT_TEST_END = """      fi
    fi
"""
ONESHOT_VAR = "rime_oneshot"
# Beside it, the boot id of the start that wrote it (`oneshot`; GRUB never reads it). GRUB clears rime_oneshot before
# it honours it and honours it only when that clear was written, so one still set at a later start was loaded but
# could not be cleared (save_env failed): the default entry started instead. mark-good clears such a one-shot at the
# next good start, so it does not wait for a start at which GRUB can write the file again and start the entry unasked.
# A start that never reaches mark-good leaves it in place.
ONESHOT_BOOT_VAR = "rime_oneshot_boot"
# A specialisation is listed only when its toplevel carries this file (its menu title); Rime's own tests define
# specialisations that are switched to, never booted, and must not cost ESP space.
VARIANT_MARK = "rime-boot-entry"
# ... and, when it carries this one, only when it can start: Secure Boot is off, or one of the certificates it names
# ("x509-sha256 <hex>" per line, the SHA-256 of the DER) is in the MOK list shim hands on (MokListRT) or in db. The
# rule of a desktop entry's TryExec, for a boot entry: one shim would refuse is not offered.
VARIANT_KEYS = "rime-boot-entry-keys"
EFI_GLOBAL = "8be4df61-93ca-11d2-aa0d-00e098032b8c"
SHIM_GUID = "605dab50-e046-4300-abb6-3dd810dd8b23"
DB_GUID = "d719b2cb-3d3a-4596-a3bc-dad00e67656f"  # EFI_IMAGE_SECURITY_DATABASE_GUID
X509_GUID = bytes.fromhex("a159c0a5e494a74a87b5ab155c2bf072")  # EFI_CERT_X509_GUID, on-disk byte order
VARIANT_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
VARIANT_TITLE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ,.+-]{0,59}$")


def oneshot_line(number, name):
    """The lines of the one-shot block that choose generation `number`'s entry `name` (what `oneshot` looks for)."""
    return (f'        if [ "${{rime_boot_next}}" = "{name}" ]; then\n'
            f'          set default={ENTRY_PREFIX}{number}-{name}\n'
            f'          set fallback={ENTRY_PREFIX}{number}\n')


def oneshot_names(menu):
    """The names a written menu's one-shot block can start (for its default generation), as a set."""
    m = re.search(r"^set default=" + re.escape(ENTRY_PREFIX) + r"([0-9]+)$", menu, re.M)
    if not m:
        return set()
    n = m.group(1)
    return set(re.findall(r'^        if \[ "\$\{rime_boot_next\}" = "([a-z0-9-]+)" \]; then\n'
                          r"          set default=" + re.escape(ENTRY_PREFIX) + n + r"-\1\n"
                          r"          set fallback=" + re.escape(ENTRY_PREFIX) + n + r"\n", menu, re.M))


def boot_blocks(default, gens, hide):
    """What follows `set default=`: the one-shot block (with the hide test inside it) when the default generation has
    listed specialisations, otherwise HIDE_BLOCK alone (when hiding) or nothing."""
    variants = [g for g in gens if g.variant and g.number == default.number]
    if not variants:
        return HIDE_BLOCK if hide else ""
    body = "".join(oneshot_line(default.number, g.variant) + "        fi\n" for g in variants)
    if hide:
        return (ONESHOT_HEAD + "    set rime_boot_ok=\n" + ONESHOT_LOAD + " rime_boot_ok\n" + ONESHOT_TEST
                + body + ONESHOT_TEST_END + HIDE_TEST + "  fi\nfi\n")
    return ONESHOT_HEAD + ONESHOT_LOAD + "\n" + ONESHOT_TEST + body + ONESHOT_TEST_END + "  fi\nfi\n"


# The Secure Boot key entry (README "The way back when Secure Boot refuses the kernel"). These markers and this text
# are the bootc helper's (rime-os files/system/libexec/rime-secureboot-key, `block`), byte for byte: a machine that
# moved from bootc keeps exactly one block whichever of the two wrote it last. boot-hook-unit pins its sha256.
SB_BEGIN = "### BEGIN rime-secureboot-key ###"
SB_END = "### END rime-secureboot-key ###"
SB_BLOCK = r"""### BEGIN rime-secureboot-key ###
# Rime OS: enrol Rime's Secure Boot key from this menu when Rime OS does not
# start ("bad shim signature"). Written by Rime OS (rime-secureboot-key),
# which replaces this block as a whole: edits inside it are lost.
if [ "$grub_platform" = "efi" ]; then
  if [ "$shim_lock" = "y" ]; then
    menuentry 'Enrol the Rime OS Secure Boot key (if Rime OS does not start)' --id rime-enrol-key {
      insmod part_gpt
      insmod fat
      insmod chain
      if search --no-floppy --file --set=rime_esp /EFI/rime/rime-mok.der; then
        echo "Enrol the Rime OS Secure Boot key"
        echo ""
        echo "Rime OS starts with Secure Boot on once its key is enrolled."
        echo "A blue key manager opens next. On it:"
        echo "  1. When it says \"Press any key\", press a key within 10 seconds."
        echo "  2. Choose \"Enroll key from disk\"."
        echo "  3. Choose the EFI partition (EFI-SYSTEM, RIME-ESP or RIMEESP; on an"
        echo "     older install it can have another name), then EFI, rime,"
        echo "     rime-mok.der."
        echo "  4. Choose \"Continue\", then \"Yes\"."
        echo "  5. Choose \"Reboot\". Rime OS then starts."
        echo "If you miss a step you come back to this menu. Choose this again."
        echo ""
        echo "Opening in 20 seconds. Press Esc to go back to the menu."
        if sleep --verbose --interruptible 20; then
          chainloader ($rime_esp)/EFI/fedora/mmx64.efi
        fi
      else
        echo "The Rime OS key file is not on this machine's EFI partition."
        echo "Turn Secure Boot off in the firmware settings to start Rime OS,"
        echo "then run: sudo systemctl start rime-secureboot-key.service"
        sleep --interruptible 30
      fi
    }
  fi
fi
### END rime-secureboot-key ###
"""
# Where the entry and MokManager look for the certificate, and the MokManager the entry chainloads: Fedora's, put on
# the ESP by the installer (nixos_esp) or by bootupd. Its presence is what says "this is the ESP shim boots from".
SB_CERT_REL = ("EFI", "rime", "rime-mok.der")
SB_MOKMANAGER_REL = ("EFI", "fedora", "mmx64.efi")
# host.toml [boot] microcode: which vendors' early-microcode cpios every entry carries. "both" (the default) is what
# a generic install needs; the installer writes the CPU's own vendor.
MICROCODE = {"both": ("intel", "amd"), "intel": ("intel",), "amd": ("amd",), "none": ()}
MICROCODE_EXT = "org.rimeos.microcode.v1"
# Kernel parameters are written into GRUB script (custom-cfg) and BLS `options` lines that blscfg expands like GRUB
# script. Anything that GRUB would expand, quote or split is refused by name instead of escaped: that includes `*` and
# `?` (GRUB's wildcard translator globs them against devices and files) and `#` (a word starting with it is a comment).
SAFE_PARAM = re.compile(r"^[A-Za-z0-9_./:=,+@%~^\-\[\]!]+$")


class Refusal(Exception):
    """A named refusal: nothing was written."""


class HookError(Exception):
    pass


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def log(msg):
    print(f"rime-boot: {msg}", file=sys.stderr)


# ── configuration ──────────────────────────────────────────────────────────────

DEFAULTS = {
    "layout": "auto",
    "bootDir": "/boot",
    "profileDir": "/nix/var/nix/profiles",
    "profile": "system",
    "hostToml": "/var/lib/rime/host.toml",
    "pinDir": "/nix/var/nix/gcroots/rime",
    "bootedSystem": "/run/booted-system",
    "configurationLimit": 10,
    "timeout": 5,
    "reserveMiB": 32,
    "grubPath": None,
    "mountinfo": "/proc/self/mountinfo",
    # The bootc helper's record of what it last placed (rime-os files/system/libexec/rime-secureboot-key, stamp_value:
    # the sha256 of the certificate, then the sha256 of the block, as hex). /var is kept when a machine moves to NixOS.
    "sbStamp": "/var/lib/rime/secureboot-key/stamp",
    # The DER certificate the kernel is signed with (nix/modules/boot.nix, rime.boot.mokCertificate), or None: no
    # Rime-signed kernel, nothing to enrol, custom.cfg's Secure Boot block left as it is.
    "mokCert": None,
    # Hide the menu after a good start (see the module docstring). efivars/devDir/espMountDir: where mark-good looks.
    "hideMenu": True,
    "efivars": "/sys/firmware/efi/efivars",
    # Where the kernel shows the MOK list shim handed on (MokListRT), read for VARIANT_KEYS.
    "mokVariables": "/sys/firmware/efi/mok-variables",
    "devDir": "/dev/disk/by-partuuid",
    "espMountDir": "/run/rime-boot/esp",
    # This start's id (the kernel makes a new one at every start): what `oneshot` writes beside the one-shot.
    "bootId": "/proc/sys/kernel/random/boot_id",
}


def load_config(path):
    cfg = dict(DEFAULTS)
    if path:
        with open(path, encoding="utf-8") as f:
            cfg.update(json.load(f))
    if cfg["layout"] not in ("auto",) + LAYOUTS:
        raise HookError(f"layout {cfg['layout']!r} is not one of auto, bls, custom-cfg")
    if int(cfg["configurationLimit"]) < 1:
        raise HookError("configurationLimit must be at least 1")
    return cfg


def read_host(cfg):
    """The parsed /var/lib/rime/host.toml (D2 host layer), or {} when there is none."""
    p = cfg["hostToml"]
    if not p or not os.path.exists(p):
        return {}
    if tomllib is None:
        raise HookError("python has no tomllib; cannot read " + p)
    with open(p, "rb") as f:
        try:
            return tomllib.load(f)
        except tomllib.TOMLDecodeError as e:
            raise Refusal(f"{p} is not valid TOML ({e}); fix it or remove it") from e


def read_host_boot(cfg, host=None):
    """The [boot] table of host.toml, or {} when there is none."""
    boot = (read_host(cfg) if host is None else host).get("boot", {})
    if not isinstance(boot, dict):
        raise Refusal(f"{cfg['hostToml']}: [boot] must be a table")
    return boot


# ── console keymap (PLAN.md D2 keymap gate, R19, Q16) ──────────────────────────
#
# The initrd is shared by every machine and keeps KEYMAP=us. A machine whose host.toml [keyboard] console names
# another keymap gets rd.vconsole.keymap=<it> on every entry: the initrd's systemd-vconsole-setup loads it from the
# initrd's /etc/kbd/keymaps before the LUKS passphrase is asked for (checks.keymap-luks proves gb and ch). The
# initrd's keymap tree is the generation's /etc/kbd/keymaps (nixos/modules/config/console.nix: both are consoleEnv),
# so <toplevel>/etc/kbd/keymaps says whether the name will load. When it will not and the machine unlocks a LUKS
# volume at boot, the hook refuses by name: the passphrase would be read with the us layout (R19 lockout).
KEYMAP_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]*$")
KEYMAP_SUFFIXES = (".map", ".map.gz", ".map.bz2", ".map.xz", ".map.zst")


def keymap_in_tree(root, name):
    """True when loadkeys would find NAME (as NAME.map[.gz|...]) anywhere under ROOT."""
    if not os.path.isdir(root):
        return False
    want = {name + suf for suf in KEYMAP_SUFFIXES}
    for _d, _dirs, files in os.walk(root, followlinks=True):
        if want.intersection(files):
            return True
    return False


def uses_luks(host, params):
    return bool(host.get("luks")) or any(p.startswith(("rd.luks.", "luks.")) for p in params)


def keymap_params(cfg, host, host_params, default):
    """[] or ["rd.vconsole.keymap=<host.toml [keyboard] console>"], appended to every entry."""
    kb = host.get("keyboard", {})
    name = kb.get("console") if isinstance(kb, dict) else None
    if not name or name == "us":
        return []
    if any(p.startswith("rd.vconsole.keymap=") for p in host_params):
        return []  # [boot] kernel_params names one itself: it wins
    if not isinstance(name, str) or not KEYMAP_NAME.match(name):
        raise Refusal(f"{cfg['hostToml']}: [keyboard] console = {name!r} is not a keymap name")
    tree = os.path.join(default.toplevel, "etc", "kbd", "keymaps")
    if keymap_in_tree(tree, name):
        return [f"rd.vconsole.keymap={name}"]
    if uses_luks(host, host_params + default.params):
        raise Refusal(
            f"{cfg['hostToml']}: [keyboard] console = {name!r} is not a keymap of generation {default.number} "
            f"({tree}), and this machine unlocks LUKS at boot: its passphrase prompt would read the us layout. "
            "Pick a keymap that generation ships (localectl list-keymaps), or set it to \"us\""
        )
    log(f"warning: [keyboard] console = {name!r} is not a keymap of generation {default.number}; "
        "the boot console stays on us")
    return []


def is_ostree_boot(boot_dir):
    """bootc/ostree owns this /boot: /boot/loader is ostree's symlink to loader.0|1, or /boot/ostree exists."""
    loader = os.path.join(boot_dir, "loader")
    return os.path.islink(loader) or os.path.isdir(os.path.join(boot_dir, "ostree"))


def resolve_layout(cfg, host_boot):
    boot_dir = cfg["bootDir"]
    layout, why = None, None
    if "layout" in host_boot:
        layout, why = host_boot["layout"], cfg["hostToml"]
        if layout not in LAYOUTS:
            raise Refusal(f"{cfg['hostToml']}: [boot] layout = {layout!r} is not one of bls, custom-cfg")
    elif cfg["layout"] != "auto":
        layout, why = cfg["layout"], "rime.boot.layout"
    elif is_ostree_boot(boot_dir):
        layout, why = "custom-cfg", f"{boot_dir}/loader or {boot_dir}/ostree is ostree's"
    else:
        layout, why = "bls", "no ostree loader in " + boot_dir
    if layout == "bls" and os.path.islink(os.path.join(boot_dir, "loader")):
        # D3: NixOS entries never go into ostree's loader directory (it is swapped on every bootc deploy, and
        # pruning there could delete ostree's own entries).
        raise Refusal(
            f"{boot_dir}/loader is a symlink (ostree's loader.N); refusing to write BLS entries there. "
            "This is a migrated bootc machine: use layout custom-cfg"
        )
    return layout, why


# ── generations ────────────────────────────────────────────────────────────────

class Generation:
    def __init__(self, number, link, toplevel, variant=None, label=None):
        self.number = number
        self.link = link
        self.toplevel = toplevel
        # A specialisation of generation `number` (VARIANT_MARK): its name and menu title.
        self.variant = variant
        self.label = label
        self.date = time.strftime("%Y-%m-%d %H:%M", time.localtime(os.lstat(link).st_mtime))
        spec_path = os.path.join(toplevel, "boot.json")
        doc = {}
        if os.path.exists(spec_path):
            with open(spec_path, encoding="utf-8") as f:
                doc = json.load(f)
        spec = doc.get("org.nixos.bootspec.v1", {})
        self.spec = spec
        # nix/modules/boot.nix: {"intel": <cpio>, "amd": <cpio>}. A generation built before the split (or with the
        # extension off) has none: its initrd may carry microcode itself (boot.initrd.prepend) and is used as is.
        ucode = doc.get(MICROCODE_EXT) or {}
        self.microcode = {k: os.path.realpath(v) for k, v in ucode.items() if k in ("intel", "amd") and v}
        self.mandatory = False
        # The toplevel's own kernel link, not bootspec's `kernel`: bootspec names ${kernelPackages.kernel}/bzImage
        # (unsigned), while nix/modules/kernel.nix relinks <toplevel>/kernel to the MOK-signed image when the hosted
        # signing job's signature is set. Whatever <toplevel>/kernel is, is what boots.
        k = os.path.join(toplevel, "kernel")
        i = os.path.join(toplevel, "initrd")
        self.kernel = os.path.realpath(k) if os.path.exists(k) else spec.get("kernel")
        self.initrd = os.path.realpath(i) if os.path.exists(i) else spec.get("initrd")
        self.init = spec.get("init") or os.path.join(toplevel, "init")
        params = spec.get("kernelParams")
        if params is None:
            kp = os.path.join(toplevel, "kernel-params")
            params = read_text(kp).split() if os.path.exists(kp) else []
        self.params = list(params)
        if not self.kernel or not os.path.isfile(self.kernel):
            raise HookError(f"generation {number} ({toplevel}) has no kernel")
        if not self.initrd or not os.path.isfile(self.initrd):
            raise HookError(f"generation {number} ({toplevel}) has no initrd")

    def initrds(self, vendors):
        """The files this generation's entry loads as initrds, in order: the microcode cpios, then the initrd."""
        out = []
        for v in vendors:
            p = self.microcode.get(v)
            if p is None:
                continue
            if not os.path.isfile(p):
                raise HookError(f"generation {self.number}: its {v} microcode {p} does not exist")
            out.append(p)
        return out + [self.initrd]

    @property
    def entry_id(self):
        return f"{ENTRY_PREFIX}{self.number}" + (f"-{self.variant}" if self.variant else "")

    def title(self):
        if self.variant:
            return f"Rime (generation {self.number}, {self.label}, {self.date})"
        return f"Rime (generation {self.number}, {self.date})"


def efivar(cfg, name, guid):
    """The data of an EFI variable (efivarfs puts 4 bytes of attributes first), or None."""
    try:
        with open(os.path.join(cfg["efivars"], f"{name}-{guid}"), "rb") as f:
            return f.read()[4:]
    except OSError:
        return None


def secure_boot_on(cfg):
    """True when the firmware enforces Secure Boot (SecureBoot=1, not in setup mode). No variable: not UEFI, off."""
    sb, setup = efivar(cfg, "SecureBoot", EFI_GLOBAL), efivar(cfg, "SetupMode", EFI_GLOBAL) or b"\0"
    return sb is not None and sb[:1] == b"\x01" and setup[:1] != b"\x01"


def esl_x509_sha256(data):
    """The SHA-256 (hex) of every X.509 certificate in an EFI_SIGNATURE_LIST sequence."""
    out, i = set(), 0
    while i + 28 <= len(data):
        stype = data[i:i + 16]
        list_size, header_size, sig_size = struct.unpack_from("<III", data, i + 16)
        if list_size < 28 or i + list_size > len(data):
            raise ValueError("damaged EFI signature list")
        j = i + 28 + header_size
        while sig_size > 16 and j + sig_size <= i + list_size:
            if stype == X509_GUID:
                out.add(hashlib.sha256(data[j + 16:j + sig_size]).hexdigest())
            j += sig_size
        i += list_size
    return out


def enrolled_x509(cfg):
    """SHA-256s of the certificates in MokListRT and db, or None when neither can be read (read once per run: the
    result is kept in this run's cfg)."""
    if "_enrolled" in cfg:
        return cfg["_enrolled"]
    lists = []
    try:
        with open(os.path.join(cfg["mokVariables"], "MokListRT"), "rb") as f:
            lists.append(f.read())
    except OSError:
        mok = efivar(cfg, "MokListRT", SHIM_GUID)
        if mok is not None:
            lists.append(mok)
    db = efivar(cfg, "db", DB_GUID)
    if db is not None:
        lists.append(db)
    out = None
    if lists:
        out = set()
        for data in lists:
            try:
                out |= esl_x509_sha256(data)
            except (ValueError, struct.error):
                pass
    cfg["_enrolled"] = out
    return out


def entry_keys(top):
    """The certificate SHA-256s a specialisation names in VARIANT_KEYS, or None when it names none (no file)."""
    p = os.path.join(top, VARIANT_KEYS)
    if not os.path.isfile(p):
        return None
    keys = set()
    for line in read_text(p).splitlines():
        if not line.strip():
            continue
        m = re.match(r"^x509-sha256 ([0-9a-f]{64})$", line.strip())
        if not m:
            raise Refusal(f"{p}: {line!r} is not 'x509-sha256 <64 hex digits>'")
        keys.add(m.group(1))
    return keys


def cannot_start(cfg, top):
    """Why shim would refuse this specialisation's kernel (a sentence), or None when it can start."""
    keys = entry_keys(top)
    if not keys or not secure_boot_on(cfg):
        return None
    have = enrolled_x509(cfg)
    if have is None:
        return "Secure Boot is on and neither the MOK list nor db can be read"
    if keys & have:
        return None
    return "Secure Boot is on and the certificate its kernel is signed with is in neither the MOK list nor db"


def variants_of(g, cfg=None, skipped=None):
    """The specialisations of generation g that ask for a menu entry (VARIANT_MARK) and can start (VARIANT_KEYS), by
    name. A name or title GRUB could misread is refused by name, like an unsafe kernel parameter. One that cannot
    start is left out and, with `skipped`, named there as (name, why)."""
    d = os.path.join(g.toplevel, "specialisation")
    out = []
    if not os.path.isdir(d):
        return out
    for name in sorted(os.listdir(d)):
        top = os.path.realpath(os.path.join(d, name))
        mark = os.path.join(top, VARIANT_MARK)
        if not os.path.isfile(mark):
            continue
        label = read_text(mark).strip()
        if not VARIANT_NAME.match(name) or not VARIANT_TITLE.match(label):
            raise Refusal(f"generation {g.number}: specialisation {name!r} (title {label!r}) has a name or title the "
                          "menu cannot carry (name: a-z, 0-9, -; title: letters, digits, space , . + -)")
        why = cannot_start(cfg or DEFAULTS, top)
        if why:
            if skipped is not None:
                skipped.append((name, why))
            log(f"generation {g.number}: {name!r} left out of the menu: {why}")
            continue
        v = Generation(g.number, g.link, top, variant=name, label=label)
        out.append(v)
    return out


LINK_RE = re.compile(r"^(?P<profile>.+)-(?P<n>[0-9]+)-link$")


def list_generations(cfg):
    pdir, profile = cfg["profileDir"], cfg["profile"]
    gens = {}
    try:
        names = os.listdir(pdir)
    except FileNotFoundError:
        names = []
    for name in names:
        m = LINK_RE.match(name)
        if not m or m.group("profile") != profile:
            continue
        link = os.path.join(pdir, name)
        top = os.path.realpath(link)
        if not os.path.isdir(top):
            continue
        gens[int(m.group("n"))] = (link, top)
    return gens


def current_generation_number(cfg):
    p = os.path.join(cfg["profileDir"], cfg["profile"])
    try:
        target = os.readlink(p)
    except OSError:
        return None
    m = LINK_RE.match(os.path.basename(target))
    return int(m.group("n")) if m else None


def pinned_numbers(cfg):
    out = set()
    d = cfg["pinDir"]
    if d and os.path.isdir(d):
        for name in os.listdir(d):
            m = re.match(r"^pin-([0-9]+)$", name)
            if m:
                out.add(int(m.group(1)))
    return out


def plan_generations(cfg, toplevel_arg):
    """Returns (kept generations newest first, default generation)."""
    raw = list_generations(cfg)
    current = current_generation_number(cfg)
    if not raw:
        raise HookError(f"no generations of profile {cfg['profile']} in {cfg['profileDir']}")
    if current is None or current not in raw:
        current = max(raw)
        log(f"profile link {cfg['profile']} names no generation; defaulting to the newest, {current}")
    if toplevel_arg:
        top = os.path.realpath(toplevel_arg)
        if raw[current][1] != top:
            log(f"note: {top} is not the profile's current generation {current}; the menu defaults to generation {current}")
    must = {current} | {n for n in pinned_numbers(cfg) if n in raw}
    booted = cfg.get("bootedSystem")
    # The generations whose specialisations are listed: the current one, and the one running now (also when what
    # runs is one of its specialisations).
    with_variants = {current}
    if booted and os.path.exists(booted):
        b = os.path.realpath(booted)
        mine = {n for n, (_, t) in raw.items() if t == b}
        if not mine:
            for n, (_, t) in raw.items():
                d = os.path.join(t, "specialisation")
                if os.path.isdir(d) and any(os.path.realpath(os.path.join(d, x)) == b for x in os.listdir(d)):
                    mine.add(n)
        must |= mine
        with_variants |= mine
    keep = set(sorted(raw, reverse=True)[: int(cfg["configurationLimit"])]) | must
    gens = []
    for n in sorted(keep, reverse=True):
        g = Generation(n, *raw[n])
        g.mandatory = n in must
        gens.append(g)
        if n in with_variants:
            # Never mandatory: an ESP too small for a game entry leaves the entry out, it does not refuse the update.
            gens += variants_of(g, cfg)
    default = next(g for g in gens if g.number == current and not g.variant)
    return gens, default


# ── files ──────────────────────────────────────────────────────────────────────

def sha256_file(path, _cache={}):
    if path in _cache:
        return _cache[path]
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    _cache[path] = h.hexdigest()
    return _cache[path]


def store_name(path):
    """`/nix/store/<hash>-linux-7.3/bzImage` -> `linux-7.3-bzImage` (for humans; the sha256 prefix is the identity)."""
    parts = path.split("/")
    if len(parts) > 3 and parts[1] == "nix" and parts[2] == "store":
        pkg = parts[3].split("-", 1)[1] if "-" in parts[3] else parts[3]
        rest = "-".join(parts[4:])
        name = f"{pkg}-{rest}" if rest else pkg
    else:
        name = os.path.basename(path)
    name = re.sub(r"[^A-Za-z0-9._+-]", "_", name)
    return name[:96]


def boot_file_name(path, kind):
    suffix = ".efi" if kind == "kernel" else ".img"
    name = store_name(path)
    return f"{sha256_file(path)[:32]}-{name}{'' if name.endswith(suffix) else suffix}"


def pe_signed(path):
    """True when the PE image carries an Authenticode certificate table (sbsign/sbattach). Not enforced here:
    shim decides; this only reports."""
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
        if head[:2] != b"MZ":
            return False
        off = int.from_bytes(head[0x3C:0x40], "little")
        if head[off:off + 4] != b"PE\0\0":
            return False
        opt = off + 24
        magic = int.from_bytes(head[opt:opt + 2], "little")
        dd = opt + (112 if magic == 0x20B else 96)
        size = int.from_bytes(head[dd + 4 * 8 + 4: dd + 4 * 8 + 8], "little")
        return size > 0
    except OSError:
        return False


def fsync_dir(d):
    try:
        fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError as e:  # vfat may refuse fsync on a directory; the file fsync + rename still hold
        if e.errno not in (errno.EINVAL, errno.EROFS, errno.ENOTSUP):
            raise
    finally:
        os.close(fd)


def atomic_write(path, data, mode=0o644):
    """Write tmp, fsync, rename over `path`, fsync the directory. Skips the write if `path` already holds `data`
    (idempotent: a second run changes nothing)."""
    if isinstance(data, str):
        data = data.encode()
    try:
        with open(path, "rb") as f:
            if f.read() == data:
                return False
    except FileNotFoundError:
        pass
    d = os.path.dirname(path)
    tmp = os.path.join(d, TMP_PREFIX + os.path.basename(path))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.rename(tmp, path)
    fsync_dir(d)
    return True


def atomic_copy(src, dst):
    d = os.path.dirname(dst)
    tmp = os.path.join(d, TMP_PREFIX + os.path.basename(dst))
    with open(src, "rb") as fi, open(tmp, "wb") as fo:
        while True:
            b = fi.read(1 << 20)
            if not b:
                break
            fo.write(b)
        fo.flush()
        os.fsync(fo.fileno())
    os.rename(tmp, dst)
    fsync_dir(d)


# ── GRUB paths ─────────────────────────────────────────────────────────────────

def _unescape_mountinfo(s):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), s)


def grub_path_of(cfg):
    """The path GRUB sees for bootDir, relative to the root of the filesystem that holds it: "" when /boot is the
    ESP (vfat mounted at /boot), "/boot" when /boot is a directory at the top of bootc's btrfs (topology E).
    From /proc/self/mountinfo: the mount's root within its filesystem (field 4; for btrfs, relative to subvolid 5,
    which is what GRUB reads) plus the path of bootDir under the mount point."""
    if cfg.get("grubPath") is not None:
        return cfg["grubPath"].rstrip("/")
    boot = os.path.realpath(cfg["bootDir"])
    best = None
    with open(cfg["mountinfo"], encoding="utf-8") as f:
        for line in f:
            fields = line.split()
            root, mnt = _unescape_mountinfo(fields[3]), _unescape_mountinfo(fields[4])
            if boot == mnt or boot.startswith(mnt.rstrip("/") + "/"):
                if best is None or len(mnt) >= len(best[1]):
                    best = (root, mnt)
    if best is None:
        raise HookError(f"no mount holds {boot}")
    root, mnt = best
    rel = os.path.relpath(boot, mnt)
    p = os.path.normpath(os.path.join(root, rel if rel != "." else ""))
    return "" if p == "/" else p.rstrip("/")


# ── menu text ──────────────────────────────────────────────────────────────────

def check_params(params, where):
    for p in params:
        if not SAFE_PARAM.match(p):
            raise Refusal(
                f"kernel parameter {p!r} from {where} has a character GRUB would expand, quote or split "
                "($, quotes, backslash, ;, braces, |, &, <, >, *, ?, #, whitespace); refusing to write it"
            )


def options_of(g, host_params):
    return " ".join([f"init={g.init}"] + g.params + host_params)


def bls_entry(g, files, grub_path, host_params, vendors):
    # One `initrd` line per file: Fedora GRUB's blscfg loads them in order and the kernel gets one concatenated
    # image, microcode first (nix/probe/ovmf/mok, boots U1/U2).
    return (
        f"title {g.title()}\n"
        f"version {g.number}\n"
        f"linux {grub_path}/rime/nixos/{files[g.kernel]}\n"
        + "".join(f"initrd {grub_path}/rime/nixos/{files[i]}\n" for i in g.initrds(vendors))
        + f"options {options_of(g, host_params)}\n"
    )


def menu_file(layout, gens, default, files, grub_path, host_params, timeout, vendors, hide=False):
    lines = [
        "# Rime boot menu, written by rime-boot (boot.loader.external). Do not edit: every",
        "# switch-to-configuration boot rewrites it. Sourced from custom.cfg (bootupd's 41_custom.cfg).",
        f"# layout {layout}; default generation {default.number} ({default.toplevel})",
        "set timeout_style=menu",
        f"set timeout={int(timeout)}",
    ]
    if layout == "custom-cfg":
        # The default first, then the others newest first, so "down" from the default reaches the previous one.
        order = [default] + [g for g in gens if g is not default]
        for g in order:
            lines += [
                f"menuentry '{g.title()}' --id {g.entry_id} {{",
                f"  linux {grub_path}/rime/nixos/{files[g.kernel]} {options_of(g, host_params)}",
                "  initrd " + " ".join(f"{grub_path}/rime/nixos/{files[i]}" for i in g.initrds(vendors)),
                "}",
            ]
    lines.append(f"set default={default.entry_id}")
    return "\n".join(lines) + "\n" + boot_blocks(default, gens, hide)


def other_entries(custom):
    """True when custom.cfg has a menu entry that is not Rime's (outside the rime-boot and Secure Boot key blocks),
    e.g. the bootc installer's Windows entry: then the menu is a choice between systems and is never hidden."""
    if not custom:
        return False
    rest = re.sub(re.escape(BLOCK_BEGIN) + r".*?" + re.escape(BLOCK_END), "", custom, flags=re.S)
    rest = re.sub(re.escape(SB_BEGIN) + r".*?(" + re.escape(SB_END) + r"|\Z)", "", rest, flags=re.S)
    return re.search(r"^\s*(menuentry|submenu)\b", rest, re.M) is not None


def with_include_block(old):
    """custom.cfg with exactly one rime-boot block; everything else (e.g. the bootc installer's Windows entry) kept
    byte for byte."""
    if old is None:
        return INCLUDE_BLOCK
    pat = re.compile(re.escape(BLOCK_BEGIN) + r".*?" + re.escape(BLOCK_END) + r"\n?", re.S)
    if pat.search(old):
        return pat.sub(lambda _m: INCLUDE_BLOCK, old, count=1)
    sep = "" if old.endswith("\n") or old == "" else "\n"
    return old + sep + INCLUDE_BLOCK


def with_secureboot_block(old):
    """custom.cfg with exactly one Secure Boot key block, at the end: the bootc helper's custom_cfg_with_block, line
    for line. Every line from a BEGIN marker line through the next END marker line goes (an unterminated BEGIN takes
    the rest of the file), then trailing empty lines, then one empty line and the block are added. Everything else
    is kept as it is. The result is a fixed point of both this and the helper."""
    lines = []
    if old:
        recs = old.split("\n")
        if recs[-1] == "":
            recs.pop()
        skip = False
        for line in recs:
            if line == SB_BEGIN:
                skip = True
            elif line == SB_END:
                skip = False
            elif not skip:
                lines.append(line)
        while lines and lines[-1] == "":
            lines.pop()
    head = "".join(line + "\n" for line in lines) + ("\n" if lines else "")
    return head + SB_BLOCK


def custom_cfg(old, secureboot):
    """The new custom.cfg: the include block in place (or appended), and with `secureboot` the Secure Boot block
    moved to the end. The include block is put back once more afterwards: a BEGIN marker with no END (a damaged file)
    makes the bootc rule drop everything after it, and the menu must never lose the line that sources it."""
    new = with_include_block(old)
    if secureboot:
        new = with_include_block(with_secureboot_block(new))
    return new


def mounted_fstype(cfg, path):
    """The filesystem type mounted exactly at `path` (from mountinfo), or None when `path` is not a mount point."""
    want = os.path.realpath(path)
    found = None
    try:
        with open(cfg["mountinfo"], encoding="utf-8") as f:
            for line in f:
                fields = line.split()
                if "-" not in fields:
                    continue
                sep = fields.index("-")
                if _unescape_mountinfo(fields[4]) == want and sep + 1 < len(fields):
                    found = fields[sep + 1]  # the last mount at a path is the one that shows
    except OSError:
        return None
    return found


def secureboot_esp(cfg, boot, layout):
    """(the ESP to put the certificate on, None) or (None, why not). As careful as the bootc helper: the ESP the hook
    already writes (bls: /boot IS Rime's own ESP; the hook has refused a Windows ESP there before getting here), or
    for custom-cfg only a FAT filesystem mounted at <boot>/efi that is not Windows' ESP. Never a guess between
    several. Either way it must hold Fedora's MokManager, which the entry chainloads from the same partition."""
    if layout == "bls":
        esp = boot
    else:
        esp = os.path.join(boot, "efi")
        fstype = mounted_fstype(cfg, esp)
        if fstype != "vfat":
            return None, (f"{esp} is not a mounted FAT filesystem ({fstype or 'not mounted'}), and on a {layout} "
                          "machine that is the only ESP this hook will write")
        if windows_boot_manager(esp):
            return None, f"{esp} holds Windows Boot Manager: Rime never writes Windows' ESP"
    if not os.path.isfile(os.path.join(esp, *SB_MOKMANAGER_REL)):
        return None, f"{esp} has no {'/'.join(SB_MOKMANAGER_REL)}: not the ESP this machine boots shim from"
    return esp, None


def secureboot_entry_state(grub2):
    """(present, current): custom.cfg holds a Secure Boot key block (this hook's, or the one bootc's helper left), and
    that block is exactly the one this hook writes."""
    try:
        text = read_text(os.path.join(grub2, "custom.cfg"))
    except (FileNotFoundError, UnicodeDecodeError):
        return False, False
    return SB_BEGIN in text.splitlines(), SB_BLOCK in text


def bootc_placed_this(cfg, cert):
    """The bootc helper recorded placing exactly this certificate and this block (its stamp, cfg["sbStamp"]): the ESP
    this hook cannot reach already holds what it would write."""
    try:
        with open(cfg["sbStamp"], encoding="utf-8") as f:
            stamp = f.read().strip()
    except (OSError, UnicodeDecodeError):
        return False
    want = hashlib.sha256(cert).hexdigest() + hashlib.sha256(SB_BLOCK.encode()).hexdigest()
    return stamp == want


def secureboot_entry_note(present):
    """What happens to the "Enrol the Rime OS Secure Boot key" entry when this run writes none: it is only that one
    entry; the rest of the menu (the generations) is written either way."""
    if present:
        return "the Secure Boot key entry already in the menu is kept as it is"
    return "the menu has no Secure Boot key entry (the rest of the menu is written)"


def place_secureboot_key(cfg, boot, layout, present=False, current=False):
    """Put the Rime certificate on the ESP at EFI/rime/rime-mok.der (tmp + fsync + rename, read back; nothing written
    when an identical file is there). True = the menu entry may be written; False = the Secure Boot block in
    custom.cfg is left exactly as it is, and the log says why. Never raises: a machine without the entry is what
    every machine was before it existed, so this never fails a switch. `present`, `current`: custom.cfg already holds
    a block, and exactly this hook's (secureboot_entry_state); they change only what the log says."""
    src = cfg.get("mokCert")
    if not src:
        log("secure boot key: the kernel is not signed with a Rime key (rime.boot.mokCertificate unset): "
            f"nothing to enrol; {secureboot_entry_note(present)}")
        return False
    try:
        with open(src, "rb") as f:
            cert = f.read()
    except OSError as e:
        log(f"secure boot key: cannot read the certificate {src}: {e}; {secureboot_entry_note(present)}")
        return False
    if not cert.startswith(b"\x30"):
        log(f"secure boot key: {src} is not a DER certificate; {secureboot_entry_note(present)}")
        return False
    esp, why = secureboot_esp(cfg, boot, layout)
    if esp is None:
        # A moved machine's ESP is mounted nowhere (nix/modules/rootfs.nix), and the entry bootc's helper left in
        # custom.cfg is kept. Nothing is said only when nothing would change: the block is this hook's, byte for
        # byte, and the helper recorded placing this very certificate. A certificate this run could not refresh (a
        # new key, or no record) is said, as is every other reason.
        moved = layout == "custom-cfg" and mounted_fstype(cfg, os.path.join(boot, "efi")) is None
        if not (moved and present and current and bootc_placed_this(cfg, cert)):
            stale = (" (the certificate on the ESP is not known to be this one: nothing recorded placing it)"
                     if moved and present else "")
            log(f"secure boot key: {why}; the certificate is not placed{stale}, and {secureboot_entry_note(present)}")
        return False
    dst = os.path.join(esp, *SB_CERT_REL)
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if atomic_write(dst, cert):
            log(f"secure boot key: certificate written to {dst}")
        with open(dst, "rb") as f:
            if f.read() != cert:
                log(f"secure boot key: {dst} does not match {src} after writing it; {secureboot_entry_note(present)}")
                return False
    except OSError as e:
        log(f"secure boot key: could not place {dst}: {e}; {secureboot_entry_note(present)}")
        return False
    return True


# ── install ────────────────────────────────────────────────────────────────────

def windows_boot_manager(boot):
    """The path of Windows Boot Manager under boot (EFI/Microsoft/Boot/bootmgfw.efi, any case: FAT), or None."""
    d = boot
    for part in ("efi", "microsoft", "boot", "bootmgfw.efi"):
        try:
            names = os.listdir(d)
        except (NotADirectoryError, FileNotFoundError):
            return None
        match = [n for n in names if n.lower() == part]
        if not match:
            return None
        d = os.path.join(d, match[0])
    return d if os.path.isfile(d) else None


def free_bytes(path):
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize


def install(cfg, toplevel_arg):
    boot = cfg["bootDir"]
    if not os.path.isdir(boot):
        raise Refusal(f"{boot} does not exist or is not a directory (is the ESP / boot filesystem mounted?)")
    grub2 = os.path.join(boot, "grub2")
    if not os.path.isdir(grub2):
        raise Refusal(
            f"{grub2} does not exist: Fedora's GRUB (bootupd's static config) is not installed on this boot "
            "filesystem, so nothing would read the menu. rime-boot never installs GRUB"
        )
    windows = windows_boot_manager(boot)
    if windows:
        # D3 ESP rules (R20): Rime writes only its own ESP or bootc's /boot, never Windows' ESP (a shared disk,
        # topologies B and D; katana's nvme0n1p1). A fresh install mounts Rime's own ESP at /boot.
        raise Refusal(
            f"{boot} holds Windows Boot Manager ({windows}): this is a Windows EFI system partition, and Rime "
            "writes its menu and kernels only to its own ESP. Nothing was written; mount Rime's ESP at "
            f"{boot} and run the hook again"
        )
    host = read_host(cfg)
    host_boot = read_host_boot(cfg, host)
    layout, why = resolve_layout(cfg, host_boot)
    host_params = host_boot.get("kernel_params", [])
    if not isinstance(host_params, list) or not all(isinstance(p, str) for p in host_params):
        # A bare string would otherwise be split into one "parameter" per character.
        raise Refusal(f"{cfg['hostToml']}: [boot] kernel_params must be a list of strings, "
                      f"e.g. [\"rd.luks.uuid=...\"], not {host_params!r}")
    check_params(host_params, cfg["hostToml"])
    gens, default = plan_generations(cfg, toplevel_arg)
    for g in gens:
        check_params(g.params, f"generation {g.number}")
    host_params = host_params + keymap_params(cfg, host, host_params, default)
    grub_path = grub_path_of(cfg)

    vendors = microcode_vendors(cfg, host_boot)
    rdir = os.path.join(boot, "rime", "nixos")
    reserve = int(cfg["reserveMiB"]) * 1024 * 1024
    mib = lambda b: f"{b / 1048576:.1f} MiB"  # noqa: E731
    on_disk = files_on_disk(rdir)
    avail = free_bytes(boot if not os.path.isdir(rdir) else rdir)

    # (e) the floor, before the first write: leave out the oldest optional generations until the files fit, in
    # free space as it is or once the files no kept generation names are removed.
    kept, dropped = list(gens), []
    while True:
        files, to_copy, need, reclaim = space_plan(kept, vendors, rdir, on_disk)
        if not to_copy or avail >= need + reserve:
            room = "free"
            break
        if avail + reclaim >= need + reserve:
            room = "reclaim"
            break
        optional = [g for g in kept if not g.mandatory]
        if not optional:
            raise Refusal(
                f"not enough space on {boot}: {mib(avail)} free ({mib(reclaim)} more once unlisted files are "
                f"removed), the new kernel, microcode and initrd files of the current, booted and pinned "
                f"generation(s) {', '.join(str(g.number) for g in kept)} need {mib(need)} plus the {mib(reserve)} "
                "floor (rime.boot.reserveMiB). Nothing was written; unpin a generation or make the boot "
                "filesystem bigger, and run the hook again"
            )
        # A specialisation entry goes before the oldest generation: it is the extra, not the way back.
        oldest = min(optional, key=lambda g: (not g.variant, g.number))
        kept.remove(oldest)
        dropped.append(f"generation {oldest.number}" + (f" ({oldest.variant})" if oldest.variant else ""))
    for n in dropped:
        log(f"{n} left out of the menu: {boot} cannot hold its files as well (free {mib(avail)}, "
            f"floor {mib(reserve)}); it stays in the profile")

    log(f"layout {layout} ({why}); GRUB path of {boot}: {grub_path or '/'}; microcode {'+'.join(vendors) or 'none'}")
    os.makedirs(rdir, exist_ok=True)
    for name in os.listdir(rdir):
        if name.startswith(TMP_PREFIX):
            os.unlink(os.path.join(rdir, name))

    # Decided once per run (write_menus runs twice when making room): the certificate first, then the entry.
    secureboot = None
    if room == "reclaim":
        # Make room without ever leaving a menu that names a missing file: list only kept generations whose files
        # are all on disk, remove everything else, then copy.
        present = [g for g in kept if all(on_disk.get(files[p]) == os.path.getsize(p)
                                          for p in [g.kernel] + g.initrds(vendors))]
        if not present:
            raise Refusal(
                f"not enough space on {boot}: {mib(avail)} free and no kept generation's files are on it yet, "
                "so making room would leave nothing to boot. Nothing was written; free space on the boot "
                "filesystem and run the hook again"
            )
        interim = default if default in present else present[0]
        log(f"making room: menu of generation(s) {', '.join(str(g.number) for g in present)} "
            f"(default {interim.number}) while the unlisted files are removed")
        secureboot = place_secureboot_key(cfg, boot, layout, *secureboot_entry_state(grub2))
        write_menus(cfg, boot, grub2, layout, present, interim, files, grub_path, host_params, vendors, secureboot)
        # Keep every file a KEPT generation names (some may be on disk for a generation not yet complete): exactly
        # the `reclaim` bytes space_plan counted go.
        collect_garbage(boot, rdir, layout, present, set(files.values()))
        avail = free_bytes(rdir)
        if avail < need + reserve:
            raise Refusal(
                f"not enough space on {boot} after removing unlisted files: {mib(avail)} free, the new files need "
                f"{mib(need)} plus the {mib(reserve)} floor. The menu lists generation(s) "
                f"{', '.join(str(g.number) for g in present)}, all bootable; nothing new was copied"
            )

    for src, dst in to_copy:
        log(f"copy {src} -> {dst}")
        atomic_copy(src, dst)
    for g in kept:
        log(
            f"generation {g.number}{f' ({g.variant})' if g.variant else ''}{' (default)' if g is default else ''}: "
            f"kernel {files[g.kernel]}"
            f"{' (signed)' if pe_signed(g.kernel) else ' (no signature)'}, initrd "
            + " + ".join(files[i] for i in g.initrds(vendors))
        )
    if secureboot is None:
        secureboot = place_secureboot_key(cfg, boot, layout, *secureboot_entry_state(grub2))
    write_menus(cfg, boot, grub2, layout, kept, default, files, grub_path, host_params, vendors, secureboot)
    clear_stale_oneshot(cfg, read_text(os.path.join(grub2, MENU_FILE)), mount=False)
    # Only now remove what nothing names any more.
    collect_garbage(boot, rdir, layout, kept, {files[p] for g in kept for p in [g.kernel] + g.initrds(vendors)})
    try:
        fd = os.open(boot, os.O_RDONLY | os.O_DIRECTORY)
        os.syncfs(fd) if hasattr(os, "syncfs") else os.sync()
        os.close(fd)
    except OSError:
        os.sync()
    log(f"menu: {len(kept)} generation(s), default generation {default.number}")
    return 0


def microcode_vendors(cfg, host_boot):
    v = host_boot.get("microcode", "both")
    if v not in MICROCODE:
        raise Refusal(f"{cfg['hostToml']}: [boot] microcode must be one of {', '.join(MICROCODE)}, not {v!r}")
    return MICROCODE[v]


def files_on_disk(rdir):
    """{name: size} of the regular files rime-boot keeps in rdir (temporary files excluded)."""
    out = {}
    if os.path.isdir(rdir):
        for name in os.listdir(rdir):
            p = os.path.join(rdir, name)
            st = os.lstat(p)
            if stat.S_ISREG(st.st_mode) and not name.startswith(TMP_PREFIX):
                out[name] = st.st_size
    return out


def space_plan(gens, vendors, rdir, on_disk):
    """(files {src: name}, to_copy [(src, dst)], bytes to copy, bytes freed by removing what gens do not name)."""
    files = {}
    for g in gens:
        for p in [g.kernel] + g.initrds(vendors):
            files.setdefault(p, boot_file_name(p, "kernel" if p == g.kernel else "initrd"))
    need, to_copy, seen = 0, [], set()
    for src, name in sorted(files.items(), key=lambda kv: kv[1]):
        if name in seen or on_disk.get(name) == os.path.getsize(src):
            continue
        seen.add(name)
        to_copy.append((src, os.path.join(rdir, name)))
        need += os.path.getsize(src)
    referenced = set(files.values())
    reclaim = sum(size for name, size in on_disk.items() if name not in referenced)
    return files, to_copy, need, reclaim


def write_menus(cfg, boot, grub2, layout, gens, default, files, grub_path, host_params, vendors, secureboot):
    """Entries (bls), the menu file and custom.cfg's include block, each written atomically. `secureboot`: also put
    the Secure Boot key block at the end of custom.cfg (place_secureboot_key placed the certificate); otherwise any
    block already there is kept as it is."""
    if layout == "bls":
        edir = os.path.join(boot, "loader", "entries")
        os.makedirs(edir, exist_ok=True)
        for name in os.listdir(edir):
            if name.startswith(TMP_PREFIX):
                os.unlink(os.path.join(edir, name))
        for g in gens:
            atomic_write(os.path.join(edir, g.entry_id + ".conf"), bls_entry(g, files, grub_path, host_params, vendors))
    custom = os.path.join(grub2, "custom.cfg")
    try:
        old = read_text(custom)
    except FileNotFoundError:
        old = None
    hide = bool(cfg.get("hideMenu"))
    if hide and other_entries(old):
        log("custom.cfg has an entry for another system: the menu is always shown")
        hide = False
    atomic_write(
        os.path.join(grub2, MENU_FILE),
        menu_file(layout, gens, default, files, grub_path, host_params, cfg["timeout"], vendors, hide),
    )
    atomic_write(custom, custom_cfg(old, secureboot))


def collect_garbage(boot, rdir, layout, gens, referenced):
    """Remove the BLS entries of generations not in gens and the files of rdir not in referenced (call it only
    after the menu that names gens is written)."""
    if layout == "bls":
        edir = os.path.join(boot, "loader", "entries")
        wanted = {g.entry_id + ".conf" for g in gens}
        for name in os.listdir(edir):
            if name.startswith(ENTRY_PREFIX) and name.endswith(".conf") and name not in wanted:
                log(f"remove entry {name}")
                os.unlink(os.path.join(edir, name))
        fsync_dir(edir)
    if os.path.isdir(rdir):
        for name in os.listdir(rdir):
            p = os.path.join(rdir, name)
            if name not in referenced and stat.S_ISREG(os.lstat(p).st_mode):
                log(f"remove unreferenced {p}")
                os.unlink(p)
        fsync_dir(rdir)


# ── mark-good: this start went well, hide the menu at the next one ─────────────

def envblock(values):
    """A GRUB environment block (grub-editenv's format): the header, name=value lines, '#' up to 1024 bytes."""
    body = ENVBLK_HEADER + "".join(f"{k}={v}\n" for k, v in values.items())
    if len(body) > ENVBLK_SIZE:
        raise HookError("environment block too large")
    return (body + "#" * (ENVBLK_SIZE - len(body))).encode()


def parse_envblock(data):
    """{name: value} of a GRUB environment block, or None when `data` is not one."""
    if len(data) != ENVBLK_SIZE or not data.startswith(ENVBLK_HEADER.encode()):
        return None
    out = {}
    for line in data[len(ENVBLK_HEADER):].decode("utf-8", "replace").split("\n"):
        if line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k] = v
    return out


def loader_partuuid(cfg):
    """The partition GRUB was loaded from (LoaderDevicePartUUID, UTF-16), lower case, or None."""
    p = os.path.join(cfg["efivars"], f"LoaderDevicePartUUID-{LOADER_GUID}")
    try:
        with open(p, "rb") as f:
            raw = f.read()
    except OSError:
        return None
    s = raw[4:].decode("utf-16-le", "replace").rstrip("\0").strip().lower()
    return s if PARTUUID_RE.match(s) else None


def mount_of_device(cfg, dev):
    """A read-write vfat mount of block device `dev` (from mountinfo), or None."""
    want = os.path.realpath(dev)
    try:
        with open(cfg["mountinfo"], encoding="utf-8") as f:
            for line in f:
                fields = line.split()
                if "-" not in fields:
                    continue
                sep = fields.index("-")
                if len(fields) < sep + 3 or fields[sep + 1] != "vfat":
                    continue
                if os.path.realpath(_unescape_mountinfo(fields[sep + 2])) != want:
                    continue
                if "rw" in fields[5].split(",") and os.path.isdir(_unescape_mountinfo(fields[4])):
                    return _unescape_mountinfo(fields[4])
    except OSError:
        return None
    return None


# How mark-good mounts an ESP that is mounted nowhere (a moved machine). None here: this program is the boot hook and
# must not be able to run a program, so it never imports ctypes (nix/tests/boot-loader-scan.py refuses it). The
# service's own program, rime-boot-good (rime-boot-good.py), sets it to a mount(2) call before calling main().
# MOUNT_FAT(dev, where, write) mounts `dev` (vfat) at `where` and returns the unmount; raises OSError. write=True (a
# write is certain: the hidden-menu flag, a boot-once) mounts it read-write at once. write=False mounts it READ-ONLY,
# because a read-write vfat mount marks the filesystem dirty whether or not anything is written, and the unmount's
# `.writable()` remounts it read-write only if something turns out to need writing (raises OSError). A read-only mount
# of a partition the kernel already has mounted read-write elsewhere (systemd-gpt-auto-generator's /efi automount,
# triggered) is refused (EBUSY): MOUNT_FAT then mounts it read-write, sharing that filesystem. The unmount's `.how`
# says which of these happened, for the log.
MOUNT_FAT = None


def make_writable(unmount):
    """Before a write: remount read-write what MOUNT_FAT mounted read-only. An ESP the system mounted read-write
    (unmount None) needs nothing. Raises OSError."""
    writable = getattr(unmount, "writable", None)
    if writable is not None:
        writable()


def boot_env_esp(cfg, mount, write=False):
    """(ESP GRUB was loaded from, unmount or None, why-not or None). `mount`: mount it when it is not mounted where this
    process can write it (rime-boot-good only: MOUNT_FAT). `write`: a write follows for certain (MOUNT_FAT)."""
    uuid = loader_partuuid(cfg)
    if uuid is None:
        return None, None, "the boot loader did not say which partition it started from (no LoaderDevicePartUUID)"
    dev = os.path.join(cfg["devDir"], uuid)
    if not os.path.exists(dev):
        return None, None, f"{dev} does not exist"
    esp = mount_of_device(cfg, dev)
    # A read-write mount this process cannot write (outside rime-boot-good's ReadWritePaths) is passed over for one of
    # its own, so the write does not fail on it.
    if esp is not None and os.access(esp, os.W_OK):
        return esp, None, None
    if not mount:
        return None, None, f"the ESP {dev} is not mounted read-write"
    if MOUNT_FAT is None:
        return None, None, (f"the ESP {dev} is not mounted read-write and `rime-boot` does not mount "
                            "(rime-boot-good does)")
    try:
        unmount = MOUNT_FAT(dev, cfg["espMountDir"], write)
    except OSError as e:
        return None, None, f"could not mount the ESP {dev}: {e}"
    log(f"mounted the ESP {dev} at {cfg['espMountDir']} {getattr(unmount, 'how', '')}".rstrip())
    return cfg["espMountDir"], unmount, None


def release(unmount, what):
    """Unmount what MOUNT_FAT mounted; a failure is logged, not raised (the mount is in this process's own mount
    namespace and goes with it: rime-boot-good)."""
    if unmount is None:
        return
    try:
        unmount()
    except OSError as e:
        log(f"{what}: could not unmount the ESP ({e}); it was mounted in this process's own namespace only")


def clear_stale_oneshot(cfg, menu, mount, at=None):
    """Clear rime_oneshot on the ESP when the written menu has no line that would honour it. A one-shot whose entry
    was left out (no space, Secure Boot cannot start it, the feature switched off) must not wait in the file until a
    later menu lists the entry again and start it unasked. Returns what happened, for the log, or None. `at`: an ESP
    the caller already found, (esp, unmount), which this leaves mounted."""
    esp, unmount, why = boot_env_esp(cfg, mount) if at is None else (*at, None)
    if esp is None:
        return None
    try:
        if windows_boot_manager(esp):
            return None
        try:
            with open(os.path.join(esp, *GOOD_ENV_REL), "rb") as f:
                values = parse_envblock(f.read())
        except OSError:
            return None
        name = (values or {}).get(ONESHOT_VAR, "")
        if not name or name in oneshot_names(menu):
            return None
        try:
            make_writable(unmount)
            write_env(esp, {ONESHOT_VAR: ""})
        except (OSError, HookError) as e:
            log(f"a pending one-shot start of {name!r} could not be cleared: {e}")
            return None
        log(f"cleared the pending one-shot start of {name!r}: the menu does not list it, so it must not start later "
            "when a menu does")
        return name
    finally:
        if at is None:
            release(unmount, "oneshot")


def this_boot(cfg):
    """This start's boot id, or "" when it cannot be read."""
    try:
        return read_text(cfg["bootId"]).strip()
    except OSError:
        return ""


def clear_unconsumed_oneshot(cfg, esp, unmount):
    """At a good start: clear a one-shot written at an EARLIER start (ONESHOT_BOOT_VAR is not this start's id). GRUB
    clears the variable before it honours it, and honours it only when it could write that clear, so one still set
    now was loaded at this start's GRUB and not honoured: the default entry started. Left, it would start the entry at
    a later start, unasked. One written during this start is the next start's and is kept. Returns the name cleared,
    or None."""
    if windows_boot_manager(esp):
        return None
    try:
        with open(os.path.join(esp, *GOOD_ENV_REL), "rb") as f:
            values = parse_envblock(f.read())
    except OSError:
        return None
    name = (values or {}).get(ONESHOT_VAR, "")
    now = this_boot(cfg)
    if not name or (now and values.get(ONESHOT_BOOT_VAR, "") == now):
        return None
    make_writable(unmount)
    write_env(esp, {ONESHOT_VAR: ""})
    log(f"mark-good: cleared the one-shot start of {name!r} set before this start: GRUB did not start it (it could "
        "not clear the variable first), and it must not start at a later one")
    return name


def write_flag(esp):
    """Set GOOD_VAR=1 in the ESP's EFI/rime/boot.env. An existing block is rewritten in place (GRUB's save_env writes
    the same 1024 bytes in place), keeping its other variables; a missing or damaged one is replaced whole.
    Returns what happened, for the log."""
    path = os.path.join(esp, *GOOD_ENV_REL)
    try:
        with open(path, "rb") as f:
            old = f.read()
    except FileNotFoundError:
        old = None
    values = parse_envblock(old) if old is not None else None
    if values is not None and values.get(GOOD_VAR) == "1":
        return "already set"
    new = envblock({**(values or {}), GOOD_VAR: "1"})
    if values is not None:
        with open(path, "r+b") as f:
            f.write(new)
            f.flush()
            os.fsync(f.fileno())
    else:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        atomic_write(path, new)
    with open(path, "rb") as f:
        if f.read() != new:
            raise OSError(errno.EIO, "read back differs", path)
    return "set"


def written_menu(cfg, esp):
    """The menu the hook last wrote: in bootDir, or, when bootDir is the ESP and that is mounted nowhere (rime-boot-good
    has just mounted it at `esp`), on the ESP. None when neither can be read."""
    for d in (cfg["bootDir"], esp):
        try:
            return read_text(os.path.join(d, "grub2", MENU_FILE))
        except OSError:
            pass
    return None


def mark_good(cfg):
    """rime-boot-good.service: this start went well. Never fails the unit over a missing piece (exit 0 and a log
    line saying why the menu will be shown); every way out leaves the menu shown at the next start. First, whether or
    not the menu is hidden, a one-shot start the written menu does not list is cleared: the hook cannot mount, so on
    a machine whose ESP is mounted nowhere this is where it goes."""
    hide = bool(cfg.get("hideMenu"))
    # With the menu hidden the flag is written at every good start (GRUB resets it to 0 at each start it hides the
    # menu), so the ESP is mounted read-write at once; read-only first only where nothing may be written.
    esp, unmount, why = boot_env_esp(cfg, mount=True, write=hide)
    if esp is None:
        log(f"mark-good: {why}" + (": the menu stays shown" if hide else ""))
        return 0
    try:
        menu = written_menu(cfg, esp)
        try:
            clear_unconsumed_oneshot(cfg, esp, unmount)
        except (OSError, HookError) as e:
            log(f"mark-good: could not clear a one-shot set before this start on {esp}: {e}")
        if menu is None:
            log(f"mark-good: no written menu to check a pending one-shot against ({cfg['bootDir']}/grub2/{MENU_FILE} "
                "and the ESP's grub2/ cannot be read); it is left as it is")
        else:
            try:
                clear_stale_oneshot(cfg, menu, mount=False, at=(esp, unmount))
            except (OSError, HookError) as e:
                log(f"mark-good: could not clear a stale one-shot on {esp}: {e}")
        if not hide:
            log("mark-good: hideMenu is off; the menu is not hidden")
            return 0
        if windows_boot_manager(esp):
            log(f"mark-good: the ESP {esp} holds Windows Boot Manager; Rime never writes Windows' ESP: the menu "
                "stays shown")
            return 0
        try:
            make_writable(unmount)
            what = write_flag(esp)
        except (OSError, HookError) as e:
            log(f"mark-good: could not write {'/'.join(GOOD_ENV_REL)} on {esp}: {e}: the menu stays shown")
            return 0
        log(f"mark-good: {'/'.join(GOOD_ENV_REL)} on {esp}: {GOOD_VAR}=1 ({what}); the next start hides the menu")
        return 0
    finally:
        release(unmount, "mark-good")


# ── oneshot: the next start boots a specialisation of the default generation, once ──

def oneshot(cfg, name):
    """Set (name) or clear (None) rime_oneshot in EFI/rime/boot.env on the ESP GRUB was loaded from. Refuses, writing
    nothing, when the menu does not list that specialisation for the default generation, or when the ESP cannot be
    found or written: unlike mark-good, a person asked for this and must hear why it did not happen."""
    if name is not None:
        raw = list_generations(cfg)
        current = current_generation_number(cfg)
        if current not in raw:
            raise Refusal(f"the system profile names no generation; nothing was written")
        skipped = []
        names = [v.variant for v in variants_of(Generation(current, *raw[current]), cfg, skipped)]
        if name not in names:
            why = dict(skipped).get(name)
            if why:
                raise Refusal(f"generation {current}'s {name!r} entry cannot start: {why}; nothing was written")
            raise Refusal(f"generation {current} has no boot entry {name!r} (it has: {', '.join(names) or 'none'}); "
                          "nothing was written")
        # The menu GRUB reads, not the toplevel, decides: an entry left out for space has no line in the one-shot
        # block, and writing the variable would only make the next start the default entry without a word.
        try:
            menu = open(os.path.join(cfg["bootDir"], "grub2", MENU_FILE), encoding="utf-8").read()
        except OSError as e:
            raise Refusal(f"the boot menu could not be read ({e}); nothing was written")
        if oneshot_line(current, name) not in menu:
            raise Refusal(f"the boot menu does not list generation {current}'s {name!r} entry (left out for space in "
                          f"{cfg['bootDir']}, or written before it could start; `rime-boot install` rewrites it); "
                          "nothing was written")
    esp, unmount, why = boot_env_esp(cfg, mount=True, write=True)
    if esp is None:
        raise Refusal(f"{why}, so the ESP GRUB reads cannot be written; nothing was written. Choose the entry in the "
                      "boot menu instead")
    try:
        if windows_boot_manager(esp):
            raise Refusal(f"the ESP {esp} holds Windows Boot Manager; Rime never writes Windows' ESP")
        make_writable(unmount)
        write_env(esp, {ONESHOT_VAR: name, ONESHOT_BOOT_VAR: this_boot(cfg)} if name else {ONESHOT_VAR: ""})
    finally:
        release(unmount, "oneshot")
    if name is None:
        log(f"oneshot: cleared; the next start boots the default entry")
    else:
        log(f"oneshot: the next start boots generation {current}'s {name!r} entry, once; the one after it the default")
    return 0


def write_env(esp, changes):
    """Set each name=value of `changes` in the ESP's EFI/rime/boot.env, keeping its other variables, and read it
    back."""
    path = os.path.join(esp, *GOOD_ENV_REL)
    try:
        with open(path, "rb") as f:
            old = f.read()
    except FileNotFoundError:
        old = None
    values = parse_envblock(old) if old is not None else None
    new = envblock({**(values or {}), **changes})
    if values is not None:
        with open(path, "r+b") as f:
            f.write(new)
            f.flush()
            os.fsync(f.fileno())
    else:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        atomic_write(path, new)
    with open(path, "rb") as f:
        if f.read() != new:
            raise OSError(errno.EIO, "read back differs", path)


# ── check (read-only) ──────────────────────────────────────────────────────────

def boot_refs(text):
    """Every file a menu entry loads: the kernel (first word of `linux`) and every path on every `initrd` line."""
    refs = []
    for kind, rest in re.findall(r"^\s*(linux|initrd) (.+?)\s*$", text, re.M):
        words = rest.split()
        refs += words[:1] if kind == "linux" else words
    return refs


def check(cfg):
    boot = cfg["bootDir"]
    host_boot = read_host_boot(cfg)
    layout, _ = resolve_layout(cfg, host_boot)
    menu = os.path.join(boot, "grub2", MENU_FILE)
    out = {"layout": layout, "menu": menu, "default_generation": None, "default_toplevel": None,
           "profile_generation": current_generation_number(cfg), "missing": [], "up_to_date": False}
    try:
        text = read_text(menu)
    except FileNotFoundError:
        out["missing"].append(menu)
        print(json.dumps(out, indent=2))
        return EXIT_STALE
    m = re.search(r"^set default=" + re.escape(ENTRY_PREFIX) + r"([0-9]+)$", text, re.M)
    if m:
        n = int(m.group(1))
        out["default_generation"] = n
        gens = list_generations(cfg)
        if n in gens:
            out["default_toplevel"] = gens[n][1]
        if layout == "bls":
            entry = os.path.join(boot, "loader", "entries", f"{ENTRY_PREFIX}{n}.conf")
            try:
                body = read_text(entry)
            except FileNotFoundError:
                out["missing"].append(entry)
                body = ""
            refs = boot_refs(body)
        else:
            blk = re.search(r"--id " + re.escape(f"{ENTRY_PREFIX}{n}") + r" \{\n(.*?)\n\}", text, re.S)
            refs = boot_refs(blk.group(1)) if blk else []
            if not blk:
                out["missing"].append(f"menuentry {ENTRY_PREFIX}{n}")
        for r in refs:
            local = os.path.join(boot, "rime", "nixos", os.path.basename(r))
            if not os.path.isfile(local):
                out["missing"].append(local)
        if not refs and not out["missing"]:
            out["missing"].append(f"kernel/initrd lines of {ENTRY_PREFIX}{n}")
    out["up_to_date"] = (out["default_generation"] is not None
                         and out["default_generation"] == out["profile_generation"] and not out["missing"])
    print(json.dumps(out, indent=2))
    return 0 if out["up_to_date"] else EXIT_STALE


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rime-boot", description=__doc__.split("\n")[0])
    ap.add_argument("--config", help="JSON written by nix/modules/boot.nix")
    sub = ap.add_subparsers(dest="cmd")
    pi = sub.add_parser("install", help="write the boot menu (what switch-to-configuration runs)")
    pi.add_argument("toplevel", nargs="?")
    sub.add_parser("check", help="read-only: which generation the menu boots by default")
    sub.add_parser("mark-good", help="this start went well: hide the menu at the next one (rime-boot-good.service)")
    po = sub.add_parser("oneshot", help="boot the default generation's specialisation NAME at the next start, once")
    g = po.add_mutually_exclusive_group(required=True)
    g.add_argument("name", nargs="?")
    g.add_argument("--clear", action="store_true", help="withdraw a pending one-shot")
    args = ap.parse_args(argv)
    try:
        cfg = load_config(args.config)
        if args.cmd == "check":
            return check(cfg)
        if args.cmd == "mark-good":
            return mark_good(cfg)
        if args.cmd == "oneshot":
            return oneshot(cfg, None if args.clear else args.name)
        if args.cmd in (None, "install"):
            return install(cfg, getattr(args, "toplevel", None))
    except Refusal as e:
        log(f"REFUSED: {e}")
        return EXIT_REFUSED
    except (HookError, OSError, ValueError, KeyError) as e:
        log(f"ERROR: {e}")
        return EXIT_ERROR
    return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
