# rime-boot: the boot hook of Rime on NixOS

PLAN.md D3 (v1 chain), D9 (fresh installs), D2 (migrated machines), decision A8. Program: `rime-boot.py`. Module:
`nix/modules/boot.nix` (`rime.boot.*`). Tests: `nix/tests/boot.nix` (`boot-hook-unit`, `boot-hook-vm`). End-to-end
proof in OVMF with Fedora's signed shim and GRUB: `nix/probe/ovmf/boothook/`.

## The chain

Fedora's Microsoft-signed shim -> Fedora-signed GRUB with bootupd's static config -> the MOK-signed NixOS kernel and
its NixOS initrd. shim and GRUB are put on the disk by the installer (fresh machines) or are bootc's own (migrated
machines). NixOS's GRUB and systemd-boot modules are not used: both install loader binaries (PLAN 4.1).
`boot.loader.external.installHook` is `rime-boot install`, which **runs no program at all** (the package's install
check fails if it names `subprocess`, `exec`, `spawn`, `popen` or `system`): no `bootctl`, `grub-install`,
`grub2-*`, `efibootmgr` or `mokutil`, no NVRAM write, no loader binary written. (It does write one data file on the
ESP, Rime's MOK certificate: see "The way back when Secure Boot refuses the kernel".)

## Layouts

The layout is chosen at run time, because the toplevels are generic (D9) and the layout is a per-machine fact (D2):
`/var/lib/rime/host.toml` `[boot] layout` wins, then `rime.boot.layout`, then `auto` (ostree's `/boot/loader`
symlink or `/boot/ostree` present = `custom-cfg`, else `bls`). `bls` is refused when `/boot/loader` is a symlink:
NixOS entries never go into ostree's `loader.N` (it is swapped on every bootc deploy).

| | `bls` (fresh install; the FAT ESP is `/boot`) | `custom-cfg` (migrated bootc machine; `/boot` is bootc's) |
|---|---|---|
| menu entries | `/boot/loader/entries/rime-generation-<N>.conf`, read by Fedora GRUB's `blscfg` | `menuentry … --id rime-generation-<N>` in `/boot/grub2/rime-nixos.cfg` |
| default, timeout | `/boot/grub2/rime-nixos.cfg` | the same file |
| sourced by | a marked block in `/boot/grub2/custom.cfg` (bootupd's `41_custom.cfg` sources it) | the same |
| kernel, initrd | `/boot/rime/nixos/<sha256[:32]>-<store name>.{efi,img}` | the same |
| never touched | anything not named `rime-generation-*.conf` | `/boot/loader`, `loader.N`, `/boot/ostree`, every byte of custom.cfg outside the block (the bootc installer's Windows entry) |

The path GRUB sees (`/rime/nixos/…` on an ESP, `/boot/rime/nixos/…` on bootc's btrfs) is read from
`/proc/self/mountinfo` (the mount's root within its filesystem, which for btrfs is relative to subvolid 5, as GRUB
reads it), or set with `rime.boot.grubPath`.

## What one run does

1. Generations: every `/nix/var/nix/profiles/system-<N>-link`. Kept: the newest `configurationLimit` (10), the
   profile's **current** generation (the default; `rime rollback` = `nix-env --switch-generation` + the hook), the
   booted one, and every pinned one (`/nix/var/nix/gcroots/rime/pin-<N>`, D6 11.2).
2. Kernel = `realpath(<toplevel>/kernel)`, not bootspec's `kernel`. bootspec names `${kernelPackages.kernel}/bzImage`,
   which is unsigned; `nix/modules/kernel.nix` relinks `<toplevel>/kernel` to the MOK-signed image once the hosted
   signing job's detached signature is set. The hook does not sign and does not require a signature (shim decides);
   it logs `(signed)` / `(no signature)` per generation from the PE certificate table.
3. Floor: the bytes of every kernel/initrd not already on `/boot`, plus `rime.boot.reserveMiB` (32), must be free, or
   the hook exits 3 with `REFUSED: not enough space on /boot: … Nothing was written` before its first write.
4. Writes, in an order a power cut cannot break (D6 8.7): each new file to a temporary name, fsync, rename, fsync the
   directory; then the BLS entries; then `rime-nixos.cfg`; then `custom.cfg` (each tmp + fsync + rename, and only
   if its content changed, so a second run changes nothing); only then removes stale `rime-generation-*.conf` and
   unreferenced files in `/boot/rime/nixos/`.

Kernel parameters with characters GRUB would expand or split (`$`, quotes, `\`, `;`, braces, `|`, `&`, `<`, `>`,
whitespace, the wildcards `*` and `?`, a `#`) are refused by name, not escaped. `host.toml` `kernel_params` must be
a list of strings.

`rime-boot check` (read-only, D6 8.2 step 5) prints JSON: `default_generation`, `default_toplevel`,
`profile_generation`, `missing`, `up_to_date`. Exit 0 = the menu boots the profile's current generation and every file
it names is there; 1 = not (an interrupted update); 2 = error; 3 = refused.

## Recovery from a bad generation (v1): manual, through the menu

The menu (`timeout_style=menu`, `rime.boot.timeout` = 5 s; bootupd's static config shows it for 1 s) is shown at
every start that follows one that did not go well, and always when `rime.boot.hideMenu` is off; after a good start it
waits 1 s hidden and Esc shows it (see "Hiding the menu" below). It lists every kept generation as `Rime (generation N, <date>)`: in `custom-cfg` the default first, then newest
first; in `bls` in blscfg's order (by the entry's `version`, which is the generation number: newest first), with
the default chosen by its id (`set default=rime-generation-N`), so after a rollback it is not the first line. A user
whose new generation does
not boot restarts and picks the previous one; `rime rollback` (or `nix-env --switch-generation` + `rime-boot install`)
then makes it the default. Proven in OVMF for both layouts, Secure Boot on and off (`nix/probe/ovmf/boothook/`).

This hook does no automatic fallback between NixOS generations (boot counting) in v1, as D3 and D9 say. bootupd's
static config ships none of Fedora's `grub.d` counting scripts. D3's later step (MOK-signed systemd-boot + UKI, `+N`
boot counting written by this hook) is where that belongs.

A machine moved from bootc has one fallback, and it is the bridge's, not this hook's: `rime migrate start` puts two
blocks of its own around the include block in `custom.cfg` (this hook replaces its own block in place and keeps
everything else byte for byte) and counts starts in `EFI/rime/boot.env` next to `rime_boot_ok`. Two starts that never
reached `mark-good` and GRUB starts the bootc system again, where `rime migrate recover` takes the move back. Once
`mark-good` has run, the count stops for good (`files/system/libexec/rime-migrate`, "The automatic fallback").

## Hiding the menu (`rime.boot.hideMenu`, default on)

Fedora's `menu_auto_hide`, adapted to Rime's layouts: the menu stays out of the way while starts go well, and is
there the first time one does not.

- **The flag** is `EFI/rime/boot.env` on the ESP GRUB was loaded from: a GRUB environment block (1024 bytes,
  `grub-editenv`'s format) holding `rime_boot_ok`. It is on the ESP because GRUB can write an environment block on
  FAT but not on btrfs, where a migrated machine's `/boot/grub2` lives; so the same file works for both layouts.
- **GRUB** (the block at the end of `rime-nixos.cfg`, after `set default=`): takes its own device from `$cmdpath`, or
  from `$fw_path` in Fedora's GRUB, where `$cmdpath` is empty (`regexp`, built into Fedora's signed GRUB), and if
  `rime_boot_ok=1` there, writes `rime_boot_ok=0` back with `save_env` and only if that worked sets
  `timeout_style=hidden`, `timeout=1`. Esc (or F4, or a held Shift) during
  that second shows the menu, with no countdown. Every command is guarded: a missing file, a failed write or no
  device leaves the 5 s menu, and prints nothing. One press is enough: the menu is drawn inside bootupd's
  `configfile`, so Esc AT the menu returns to the ESP's own `grub.cfg`, whose `boot` then fails and leaves the
  `grub>` prompt (true of every bootc-layout menu, hidden or not). A restart gets out of it: the flag was cleared
  when the menu was hidden, so that start shows the 5 s menu.
- **`rime-boot mark-good`** (`rime-boot-good.service`, after `multi-user.target` and the greeter, wanted by
  `multi-user.target` and required by nothing, so it never holds up a start) sets `rime_boot_ok=1`. It finds the ESP
  by the `LoaderDevicePartUUID` EFI variable (the Boot Loader Interface; Fedora's GRUB sets it to the partition it
  was loaded from, the device `$fw_path` names), uses a read-write vfat mount of it if there is one and otherwise
  mounts it in a mount namespace of its own (a moved machine's ESP is mounted nowhere). The unit runs
  `rime-boot-good`, which is `mark-good` plus that `mount(2)` (through ctypes), made after `unshare(CLONE_NEWNS)` and
  with every mount private, so it is never seen outside the process also when `rime anticheat boot-once` runs it
  from a user's sudo; the unmount's result is checked and a failure logged: the hook program `rime-boot` itself
  must not be able to run a program, so it imports no ctypes (boot-loader-scan) and alone never mounts. A
  block GRUB wrote is rewritten in place, keeping any other variable; nothing is written when it already says 1. It
  never writes an ESP that holds Windows Boot Manager, and every failure exits 0 with a log line: the next start
  then shows the menu.
- **Never hidden** when `custom.cfg` holds a menu entry that is not Rime's (the bootc installer's Windows entry):
  the menu is then a choice between systems, not only recovery.
- **A start that never reached the greeter** (a bad generation, a kernel panic, a power cut) left the flag at 0, so
  the next start shows the menu for 5 s, the way it always did. Proven in OVMF with Fedora's shim and GRUB, both
  layouts, Secure Boot on and off (`nix/probe/ovmf/boothook/`): shown at the first start, hidden after a good one,
  shown after the bad generation, F4 shows the hidden menu (and one Esc does, in the GRUB rig).

## The way back when Secure Boot refuses the kernel

shim refuses a kernel signed by Rime's MOK until that key is enrolled ("bad shim signature"). The installer imports
the key (`mokutil --import` + `mokutil --timeout -1`), but a user who misses shim's prompt on the first boot would be
stuck. So every run of the hook also writes the bootc images' recovery entry, the same bytes as rime-os's
`rime-secureboot-key` helper (between `### BEGIN rime-secureboot-key ###` and `### END rime-secureboot-key ###` in
`custom.cfg`, after this hook's own include block):

- `rime.boot.mokCertificate` (default: `rime.kernel.signing.certificate` when the kernel is signed) is converted to DER
  at build time (openssl in a derivation) and placed at `<ESP>/EFI/rime/rime-mok.der` (written atomically, skipped when
  the same bytes are there).
- The ESP is `/boot` in `bls`; in `custom-cfg` only a mounted FAT `/boot/efi` that is not a Windows ESP (the bootc
  helper's rule). The ESP must hold `EFI/fedora/mmx64.efi` (MokManager), or no entry is written and the log says why.
- The entry `Enrol the Rime OS Secure Boot key (if Rime OS does not start)` (`--id rime-enrol-key`) shows only when
  GRUB's `$shim_lock` is `y` (Secure Boot on), explains the MokManager steps, and after 20 s (Esc goes back)
  chainloads `mmx64.efi`, where "Enroll key from disk" -> the ESP -> EFI -> rime -> rime-mok.der enrols the key.
- An existing block is replaced as a whole (never duplicated), an unterminated one is repaired, every other byte of
  `custom.cfg` is kept (the Windows entry, this hook's include block). If the certificate or MokManager is missing
  the existing block is left as it is.
- No machine-specific value (UUID, hostname) is in the block: GRUB finds the ESP with `search --file`.
- `systemctl start rime-secureboot-key.service` runs the hook again (the block's own advice when the file is gone).

In `bls`, `custom.cfg` is the ESP's `grub2/custom.cfg`, and bootupd's static `grub2/grub.cfg` sources it through
`41_custom.cfg` (`source $prefix/custom.cfg`, `$prefix` = the ESP's `/grub2`). Proven in OVMF (Secure Boot on, key
not enrolled: entry -> MokManager -> enrol -> generation boots; Secure Boot off: no entry):
`nix/probe/ovmf/boothook/run.sh sbrecovery`.

## LUKS / TPM / keymap (wave 2)

Nothing here assumes a plain root. The initrd is NixOS's systemd initrd copied as is (systemd-cryptsetup works in it);
per-machine arguments come from `host.toml` `[boot] kernel_params = ["rd.luks.uuid=…", "rd.luks.options=…",
"rd.vconsole.keymap=…"]` (D2) and are appended to every entry. `boot.loader.external` sets
`supportsInitrdSecrets = false`, so `boot.initrd.secrets` (key files baked into the initrd) is not available; TPM2 and
passphrase unlock do not need it.

The console keymap of the passphrase prompt (PLAN.md D2 keymap gate, R19): when `host.toml` `[keyboard] console`
names a keymap other than `us`, the hook appends `rd.vconsole.keymap=<it>` to every entry (unless `[boot]
kernel_params` already names one). The shared initrd keeps `KEYMAP=us`; its systemd-vconsole-setup loads the named
map from the initrd's keymap tree, which is the generation's `/etc/kbd/keymaps` (nix/modules/keymap.nix adds the XKB
names bootc's installer writes, e.g. `gb`, `ch`). The hook looks the name up in `<default toplevel>/etc/kbd/keymaps`:
missing on a machine that unlocks LUKS at boot (`[[luks]]` in host.toml or an `rd.luks.*`/`luks.*` parameter) is a
refusal by name, since the passphrase would be read with the us layout; missing without LUKS is a warning and no
parameter. checks.keymap-luks is the VM proof (gb and ch passphrases typed as key codes at the initrd prompt).

## Specialisation entries and the one-shot start

A specialisation is listed only when its toplevel carries `rime-boot-entry` (one line: its menu title). Rime's one
such specialisation is the anti-cheat game kernel (nix/modules/anticheat.nix, docs/nixos/anticheat.md). It is listed
for the profile's current generation and for the generation running now (also when what runs is the specialisation),
after that generation, with the id `rime-generation-N-<name>`. It is never the default, and never mandatory: when the
ESP cannot hold its files it is left out before any generation is. Specialisations without the file (the ones Rime's
tests switch to) are not listed and cost no ESP space.

A specialisation whose toplevel also carries `rime-boot-entry-keys` (lines of `x509-sha256 <hex>`) is listed only
when it can start: Secure Boot is off, or one of those certificates is in the MOK list shim hands on (`MokListRT`) or
in db. The game kernel names Universal Blue's certificate, so under Secure Boot without it the menu has no game
entry, the way a desktop entry with `TryExec` is hidden when its program is missing. The hook reads the lists from
efivarfs and `/sys/firmware/efi/mok-variables`; `rime anticheat boot-once` re-runs the hook first, so an entry that
became startable after an enrolment is listed before the one-shot is set.

`rime-boot oneshot <name>` (run by `rime anticheat boot-once` through `rime-boot-good`, which can mount an ESP that is
mounted nowhere) sets `rime_oneshot=<name>` in `EFI/rime/boot.env` on the ESP GRUB was loaded from. It refuses,
writing nothing, when the menu it wrote has no one-shot line for that entry (left out for space, or because it cannot
start), so a successful `boot-once` is never followed by a silent start of the default entry. The menu reads it
after `set default=`, clears it with `save_env`, and only when that write succeeded sets `default` to the listed entry
of that name and `fallback` to its generation's default entry; a name the menu does not list changes nothing. A start
that fails is therefore followed by the default entry, and a kernel shim refuses at that start falls back to the
default entry without a key press (measured: nix/probe/ovmf/anticheat-nixos, README "Fallback and the stale
one-shot"). `rime-boot oneshot --clear` withdraws it. Nothing writes NVRAM, and GRUB's own `next_entry` is not used:
it lives in the grubenv next to `grub.cfg`, which on a migrated machine is on btrfs, where GRUB cannot write.

A pending one-shot the written menu cannot honour (its entry left out, or the feature switched off) is cleared: by
`install` when the ESP is mounted, and otherwise by `mark-good` at the next good start, which mounts the ESP itself
when it is not mounted where it can write it (read-write at once when a write is certain, with hideMenu on and for
`oneshot`; otherwise read-only, remounted read-write only to write, because a read-write vfat mount sets the dirty bit
even when nothing is written; a read-only mount the kernel refuses because the partition is mounted read-write
elsewhere, EBUSY, as systemd-gpt-auto-generator's `/efi` automount does once triggered, is retried read-write) and
compares it with the menu in `bootDir`, or, when `bootDir` is that ESP and so is not
mounted either, with the menu on the ESP it mounted (with neither readable it leaves the one-shot and says so) and clears the variable whether or not `hideMenu` is on (`rime-boot-good.service` is in
every system with `rime.boot` on, hideMenu or not; `checks.boot-hook-unit` asserts it for hideMenu off with no
specialisation). It never waits for a later menu that lists the entry
again.

`oneshot` also writes `rime_oneshot_boot`, the boot id of the start that set it (GRUB does not read it). When GRUB
can load the file but not write it, the `save_env` fails, the default entry starts, and `rime_oneshot` stays set
although the menu still lists its entry. `mark-good` therefore clears a one-shot whose boot id is not this start's,
whatever the menu says, and keeps one set during this start (it is the next start's) (`checks.boot-hook-unit`, mutant
`keeps-unconsumed-oneshot`). It is cleared at the next start that runs `mark-good`: a start that never gets there
(or, on a machine moved from bootc, a start before the first login, when `rime-boot-good.service` is skipped) leaves
it, and a later start at which GRUB can write the file would still honour it.

With an entry listed, the one-shot block and the hidden-menu block share one search for the ESP and one `load_env`
(GRUB measures every command into PCR 8). A menu with no such entry ends with the hidden-menu block exactly as before
(boot-hook-unit compares it with main's by SHA-256).

## Not done here (handover)

- Updating Fedora's signed `shimx64.efi`/`grubx64.efi` on the ESP (SBAT revocations; PLAN 4.1 "shim and GRUB
  updates", D9 "Firmware updates"). This hook writes menus only.
- Kernel signing (worker kernsign): the hook boots whatever `<toplevel>/kernel` is.
- Which `grub.cfg` katana's `\EFI\APEX\grubx64.efi` loads, and whether it sources `custom.cfg`, is still unverified
  (needs root on katana, D3).
- `host.toml` itself (format and writer) belongs to the host-layer PR; this hook reads only `[boot] layout`,
  `[boot] kernel_params`, `[keyboard] console` and whether `[[luks]]` is present. TODO(handover, host layer):
  rime-hostlayer's `validate_host` does not know `[boot]` yet, so a host.toml carrying it is refused there.
