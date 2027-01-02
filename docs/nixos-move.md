# The move to Rime OS on NixOS: what this image does about it

This release moves a bootc machine to Rime OS on NixOS at its next
`sudo rime update` (the automatic move, below). `sudo rime migrate start` does
the same by hand.

## `rime migrate`

`/usr/libexec/rime-migrate` is the bridge program (Python, standard library only,
run with `python3 -I`). `rime migrate ARGS…` execs it with every argument passed
through unchanged, so its own `--help` is the reference:

| command | what it does |
|---|---|
| `sudo rime migrate check [--explain] [--payload DIR]` | read-only: can this machine move, and if not, what blocks it; with `--payload`, also what will not come across |
| `sudo rime migrate repair-e --confirm` | topology E only: moves an earlier boot trial's leftovers that block a start aside (archived, never deleted) |
| `sudo rime migrate key-export --to DIR` | copies the LUKS header backup and the backup tool's keys to DIR |
| `sudo rime migrate start --payload DIR [--backup DIR]` | takes a read-only snapshot of the old system as its restore point, installs the NixOS closure beside bootc, adds the GRUB entry; on any failure it removes what it made and records `rolled back`. `--backup DIR` (optional) also copies home off the disk first |
| `sudo rime migrate undo [--yes]` | on the old system, after a start that finished but whose NixOS was never used: takes the move back (the NixOS GRUB entry, `@nixos`, `@nix`, `@home`, `@pre-nixos`, the masks), so `rime update` works again. Without `--yes` it only prints what it would do |

The copy here is taken byte for byte from the NixOS side's `rime-bridge.py`
(first line changed to `#!/usr/bin/python3 -I`), at the NixOS branch's bridge
branch feat/migrate-without-drive (sha256 of the file without its first line:
`c380f9c8399a46e7ba3a43b6bc7cf1663b7c6617fee462b6aab57b2665f8eb2c`). Its tests
(`test_bridge.py`, `test_bridge_d2.py`) are in `tests/rime-migrate/` and run
from `tests/test-rime-migrate.sh`. The fixture uses a synthetic root UUID
(`0b0b0b0b-…`), never a real machine's. Compare again, by that hash, before
this release ships. Since the previous copy it changed one thing: the move
needs no drive (below).

On a system older than this release `rime migrate` does not exist; on one where
the program is missing, `rime migrate` says so and points at `sudo rime update`.

## The move needs no drive

`start` needs no space beyond the disk being moved, and no external drive.
Its restore point is the read-only `@pre-nixos` snapshot it takes of the old
system with home: it costs no space when made, and `start` restore-tests it
(a sample of home's files must read back equal from the snapshot; a file
written after the snapshot, because the machine is in use, counts as changed,
not as a failure). The old system also stays bootable from the GRUB menu until
`rime migrate finish`.

What it does not cover: the disk itself failing, and the time after `finish`,
which deletes `@pre-nixos` and the old system (its dry run then says `@home` is
the only copy of home). `--backup DIR` on another disk adds a copy off the disk
(home, restore-tested, and the keys); `sudo rime migrate key-export --to DIR`
copies just the LUKS header and `rime backup`'s keys (a few MB) at any time.

When home is a btrfs subvolume of its own, a snapshot of the top level does not
hold it, so `start` without `--backup` is refused as
`home-subvolume-needs-backup`. A Rime install never makes one. A btrfs
subvolume inside home (containers' btrfs storage, for one) is refused as
`home-nested-subvolume`, with or without `--backup`, naming each: neither the
copy of home nor a backup enters it, so its files would be left behind.

The move reads home, the system Flatpaks and the carried `/var/lib` trees from
the root btrfs only. A separate filesystem mounted at, inside or over any of
them (an ext4 `/var/home`, a disk at `/var/lib`, a network share inside a home
folder), or named for one of them in `/etc/fstab` or a `.mount`/`.automount`
unit, would not come with it, and NixOS would not mount it: `check` refuses it
as `separate-filesystem`, naming the path and the source, before anything is
written. It is not carried: nothing in the matrix tests a carried mount (for
one thing, an SELinux `context=` option in its fstab line means nothing on
NixOS).

The resync before the first login, the blessing at a login and `rime migrate
back` on NixOS are units of the NEW system (`rime-migrate-resync`,
`rime-migrate-first-login`, `rime-migrate-good-boot`). A payload whose NixOS
system was built without them would move a machine without any of the three,
so `check --payload` and `start` refuse it as `payload-without-move-units`,
naming each unit missing from the payload's `preview.tar`, before anything is
written.

With Secure Boot on, shim starts a kernel only when its signer is in MokList
(MokListRT at runtime) or in the firmware's db, and NixOS's kernel is signed by
the Rime key (`/usr/share/rime-os/secureboot/rime-mok.der`). `check` reads both
lists (shim's `mok-variables` table when the kernel has one, else `MokListRT`,
`MokListRT1`, ...; db from efivarfs) and refuses as
`secureboot-key-not-enrolled`, before any write, when the key is in neither or
a list cannot be read. A machine that boots Rime's own kernel under Secure Boot
already trusts the key; the refusal is for one running a kernel signed by
someone else (measured on 2026-12-19: MokListRT held Fedora's CA and a
third-party kernel key, db only Microsoft's). The fix is the user's own:
`sudo mokutil --import /usr/share/rime-os/secureboot/rime-mok.der`, restart and
confirm in the MOK screen, or Secure Boot off in the firmware. Nothing in Rime
enrols a key.

`check` also refuses, by name and before any write, every disk layout the
matrix does not cover: a root btrfs on LVM (`root-lvm`), md RAID
(`root-md-raid`), bcache (`root-bcache`), a loop device (`root-loop`) or any
chain other than a partition or LUKS2 on one (`root-layout-untested`); a root
btrfs over several devices (`root-multi-device`); two ESPs carrying the PARTUUID
the boot loader names (`esp-ambiguous`); another operating system's boot loader
(shim, GRUB, systemd-boot, rEFInd or Windows Boot Manager in a directory of
`EFI/` other than Rime's) on the boot loader's ESP (`esp-shared`; Windows is
refused already as topology B or `fallback-windows-esp`). A firmware vendor's
directory with no boot loader in it is not refused: the move writes one file on
the ESP (`EFI/rime/boot.env`) and the containment check compares every other.
An ESP inside an image file attached with `losetup` is never taken for one of
the machine's own (`check --disk` on an image file still reads that image's). On a laptop it waits for
mains power (`on-battery`) and for 30% charge (`battery-low`).

On the installer's encrypted layout `/boot` is a partition of its own, and the
fstab line `bootc install --boot-mount-spec` writes mounts it read-only. `start`,
`undo` and `recover` remount it read-write in their private mount namespace for
as long as they write it, and put it back. `start` does so before its first
step, so a `/boot` that cannot be written stops it before the closure is
installed. (Until 2027-01-02 nothing remounted it: a start on such a machine
stopped at `arm the fallback`, and so did its rollback. The next restart rolls
that start back by itself, `rime-migrate-recover.service`. The VM matrix had
`/boot` read-write in its encrypted disk's fstab, so it did not show this.)

## How much free space the move needs

`start` makes reflink copies of `/var/home` and of `/var/lib/flatpak` (the
system's Flatpak apps, which keep working on NixOS: their launchers' `Exec=/usr/bin/flatpak`
is linked there) and a read-only snapshot of the old system. They share their data blocks with what is already on the disk, so they
cost no data space when made; the copies do duplicate the files' btrfs
metadata. `check` therefore asks two things, each refused by its own name:

| refusal | needed | counted against |
|---|---|---|
| `free-space` (data) | 19 GB (the NixOS system plus room for one full rebuild) + the size of the old ostree store | unused space in data chunks + unallocated space |
| `metadata-space` | home's and the Flatpak apps' metadata x 1.25 x the metadata profile's copies (2 on DUP) | (unused metadata space - the kernel's global reserve) x copies + the unallocated space data does not take |

Their metadata is the larger of its share of all metadata used (by their
size against all data used, at most all of it) and 1 KiB per file or directory
plus the bytes of files under 4 KiB. A btrfs root whose usage cannot be read is
refused `space-unmeasured`. Earlier copies charged home's full size as data,
which refused a 1.3 TB home on a disk with 377 GB free.

The space the copy shares is not free forever: each file changed or added on
NixOS takes new space while the old system keeps its blocks. `check --explain`
says so in a `divergence:` line. The space comes back with `rime migrate
finish`, run on Rime OS on NixOS once it has started well three times: it removes
the old side (@pre-nixos, ostree/ and the old var/home) and the GRUB menu's
ostree entries. `sudo rime migrate finish --dry-run` (also what it does without
`--yes`) first lists what it would delete and what stops working, then measures
the space it should free. On a big home that measurement can take hours; Ctrl+C
stops it safely, and `--yes` does not measure. Until then those entries still
start the old system, with home as it was at the move.

## After a start, the bootc verbs refuse

The bridge writes `/var/lib/rime/nixos-bridge/state.json` (directory 0700) at its
first step and after every step. Once that record exists, `rime` refuses these
verbs by name, before it asks for root:

`update` (every form, `--check` too), `rollback`, `pin`, `channel set`,
`boot migrate`, `live apply`, `live rollback`, `live soft-reboot`.

The refusal is `REFUSED [nixos-migration-started]`, exit 3, and it names the
NixOS GRUB entry, "Rime (generation …)". `boot status`,
`channel status` and `migrate` itself are not held (the bridge keeps its own record).

| record | answer |
|---|---|
| absent | allowed |
| `failed` set and the last step is `rolled back` | allowed (the start undid itself) |
| `done` set | refused: the move finished, boot the NixOS entry |
| any other readable record | refused: a start neither finished nor rolled itself back; the refusal names the last step the record reached and the record's path |
| unreadable as root, or not JSON | refused (fails closed) |
| permission denied as a normal user | left to the root check, which runs next |

**A start that fails at any step undoes itself.** The bridge writes the record
at its first step (`backup` with `--backup`, `old side` without), and every step after that is inside its
rollback: a start that fails in the backup, while masking the old side's units
(each one is recorded as it is masked), at an fsck gate or later unmasks what it
masked, removes what it made and records `failed` with `rolled back`, which
allows these verbs again. (Until the NixOS side's wave 3 the rollback began only
at the snapshot step, so such a failure left the verbs refused for good.)
`rime migrate check` and `start` read the record with the same rule as the
table above and refuse by name: `already-moved`, `start-unfinished` (naming the
last step), `start-record-unreadable`. A record that is still refused after
this, for example a start killed by a power cut, names its path and last step.

`rime-update-check` (the timer that looks for updates) reads the same record
with the same rule: while it refuses, it never asks the registry and reports
`state=none`, so Settings → Updates does not offer a bootc update the machine
would then refuse. The start also masks that timer; this covers a machine where
something unmasked it.

**A finished start can be taken back while NixOS was never used.**
`sudo rime migrate undo` runs on the old system (booted from its ostree entry).
It refuses by name, before it writes anything, when the move cannot be undone
safely: `finished` (`rime migrate finish` ran), `nixos-used` (NixOS reached
multi-user.target at least once), `home-changed-since-move` (something wrote the
new home after the move; it names the file), `home-unreadable` (a name in the
new home could not be read, so "nothing wrote it" cannot be said),
`subvolume-in-use`, `mounts-unreadable`, `boot-unmounted` (/boot is not
mounted, so the NixOS entry could not be removed), `boot-hook-block-unclear`
(custom.cfg's `rime-boot` block is not exactly one BEGIN line through one END
line with no other block's marker between them), and `start-unfinished` or
`start-record-unreadable` as above. Otherwise it removes the NixOS GRUB entry
(only the `rime-boot` block in custom.cfg; other blocks, such as the Secure Boot
key entry, stay, and the old file is kept beside it as `custom.cfg.pre-undo`),
deletes `@nixos`, `@nix` and `@home` (with the subvolumes a NixOS boot made
inside them) and `@pre-nixos` last, puts the old filesystem label back (none,
when it had none), and unmasks the old side. The record then reads `failed` with
`rolled back` (`done` is kept as `done_before_undo`), so the verbs above are
allowed again and a new `start` may run; only then are the update timers
started, so one that fires at once never sees the move. An undo that stops half
way keeps the record as moved; running it again continues. A timer that does
not start is named, with the command to start it; the undo itself is complete.

A machine moved by a release from before `undo` existed has no `undo` in its
`rime migrate`, and cannot take an update while it is moved. Run a newer
release's bridge from a copy: `sudo podman run --rm --entrypoint cat
ghcr.io/andrenijman/rime-os:daily /usr/libexec/rime-migrate >
/var/tmp/rime-migrate`, then `sudo python3 -I /var/tmp/rime-migrate undo` (the
plan) and `… undo --yes`. The record format is the same; a record from before
2026-11-11 that does not say which timers ran gets the enabled ones started.
That is how the first moved machine was taken back (2026-11-12).

Not wrapped: `bootc upgrade` typed directly. The bridge masks the update timers
and `bootc-fetch-apply-updates` is already masked in the image, so nothing on
the old side runs it by itself.

### A start the power took

`start` rolls itself back on any error, but not when the power goes or the
process is killed: the record then says neither done nor rolled back, and every
verb above stays refused. `rime-migrate-recover.service` runs
`rime-migrate recover` at every boot of the bootc system, before the update
check. When the start never wrote the NixOS boot entry (custom.cfg's rime-boot
block, `rime-nixos.cfg`), it deletes what the start made (`@nixos`, `@nix`,
`@home`, then `@pre-nixos`), puts the label back, unmasks the old side, records
the start rolled back and starts the update timers. A start that did write the
entry is past its commit point: GRUB boots NixOS by default and the move
stands. `recover` removes nothing and completes the record (`done`, with
`completed_after_cut` saying the fsck gate and the containment check after the
commit point did not run); NixOS's first good boot does the same when it comes
first (`rime-migrate-good-boot.service`). Either way `finish` and `undo` see a
finished move, and no unit fails at every start. Without such a record it
changes nothing.

A rollback says `rolled back` only when every subvolume the start made is
gone. One the kernel would not delete leaves the record unfinished
(`rollback incomplete`, the names in `rollback_left`), and recover deletes it at
the next start. Subvolumes a move left on purpose (the fallback and
`rime migrate back` keep them) make the next move refuse as `already-started`
until `sudo rime migrate cleanup` deletes them: without `--yes` it lists them
and says whether anyone logged in on NixOS; it refuses while a move is done or
under way, and records `cleaned` only when every delete took.

`start` holds a logind block inhibitor against sleep, shutdown, idle and the
lid and power keys for as long as it runs (a `systemd-inhibit ... cat` child
reading a pipe only `start` holds, so the lock goes when `start` goes, however
it goes), and refuses (`no-inhibitor`) before writing anything when logind does
not list the lock. A stop signal (SIGTERM, SIGHUP, SIGINT) before the commit
point rolls the start back like any failure; from `switch-to-configuration` on
it is noted in the record (`signals_after_commit`) and the start finishes; a
second signal during a rollback does not stop it. A terminal that goes away
costs the output, not the start. The automatic move runs `start` as its own
system unit (`systemd-run --unit=rime-nixos-move-start --wait --pipe`,
`KillMode=mixed` so only `start` gets the stop signal, `TimeoutStopSec=15min`),
so closing the terminal or logging out does not stop it. Not covered: a root
`systemctl poweroff --check-inhibitors=no`, or the 15 minutes running out, ends
it like a power cut (and recover handles it as one).

The automatic move records its attempt as `starting` before it runs `start`.
A start the power took is therefore counted: the next `sudo rime update`
tries it once more (the download survives the cut and resumes), and when the
second one also stops without finishing, the attempt is recorded as
`start-interrupted` and the move is not tried again on its own. A deferral in
between (on battery, offline) carries the count. The count is unit-tested; the
rollback itself was measured in a KVM guest under Secure Boot (2026-12-14):
power cut 20 s into the closure install, the next boot rolled the start back
by itself, and `rime update` was allowed again.

## The payload signature

The bridge checks the payload itself, at the point it reads it
(`verify_payload`), before `check --payload` reports on it and before `start`
writes anything:

- `DIR/manifest.json.sig` is one line `<key name>:<base64 ed25519 signature>`
  over the exact bytes of `DIR/manifest.json`, the format the NixOS side's
  producer (`nix/pkgs/rime-bridge/payload-sign.sh`) writes; the manifest names
  every other payload file by sha256;
- the only trusted key is the one line in this image's
  `/usr/share/rime-os/trust/nixos-bridge-payload.pub`
  (`<key name>:<base64 of the 32-byte public key>`), and the names must agree.
  Nothing is compiled in (`TRUSTED_PAYLOAD_KEYS` is `None` in the product; only
  the NixOS side's OVMF lab build sets it);
- refusals, each by name: `payload-missing`, `payload-key-missing`,
  `payload-key-bad`, `payload-unsigned`, `payload-key-untrusted`,
  `payload-signature-bad`, `payload-corrupt`. No option or environment variable
  skips the check.

**The key** is a dedicated ed25519 key, `rime-bridge-payload-1` (not the
NixOS update path's `rime-cache-1`). Its public line is
`files/system/trust/nixos-bridge-payload.pub`, which `Containerfile.base`
installs and checks. The secret half was generated in a pipe straight into the
`RIME_BRIDGE_PAYLOAD_KEY` secret of the `nix-release` GitHub environment
(deployment branch `main`): it was never written to a disk or shown.
`tests/test-rime-migrate.sh` checks the file is one valid key line and that the
image installs it. A machine on an image released before this key shipped
refuses every `start` with `payload-key-missing`.

`rime migrate` puts no check of its own in front: it passes every argument to
the program unchanged.

**Decided 2026-11-02: one verifier, in the bridge.** An earlier draft of this
release had `rime` verify `manifest.json.sig` against the key file before
running the bridge. The bridge has its own check (above). Two verifiers of one
format can only disagree, and when they do the outer one blocks a move the
bridge would accept; the outer one also checked the directory before the
bridge read it again, which is why it needed refusals for argument spellings
the bridge's parser reads differently. Checking where the payload is read
closes both.

**Decided 2026-11-02 (later the same day): the format is the key file's, not a
compiled-in key.** For a few hours the two sides crossed: this release copied a
bridge that trusted the compiled-in `rime-cache-1` narinfo key over a
domain-prefixed `manifest.sig`, while the NixOS side, at the same minute, moved
its bridge and its producer to `manifest.json.sig` checked against the image's
key file. A payload from that producer was refused `payload-unsigned` by the
bridge this release then shipped (reproduced: the producer's output, signed
with a throwaway key, was refused by that copy and accepted by this one). This
release follows the NixOS side, which owns the program and the producer: a
dedicated key, kept apart from the narinfo key, and the image as the one place
the trust root lives. Neither side changes the format again without the other:
`tests/test-rime-migrate.sh` pins `PAYLOAD_KEY_FILE`, `PAYLOAD_SIG` and
`TRUSTED_PAYLOAD_KEYS = None`.

**Decided 2026-11-02: no `NIX_SIGNER` in this image.** The NixOS release design
(`docs/nixos/updates-and-release.md` on the NixOS branch) once planned for this
release to carry the Nix release workflow's Sigstore identity as well. Nothing on
the bootc side verifies a Nix channel document or closure through `rime trust`;
the only Nix object it ever installs is the bridge payload, and that is checked
by the key above. The identity belongs to the NixOS system's own `rime`.

## Getting the payload

Each Nix release publishes its payload as an OCI artifact:
`ghcr.io/andrenijman/rime-os-nixos-payload:<release ID>`, and `:edge` for the
newest. Each file of the payload is one layer named by its file name, so podman
writes the files back as they were signed:

```
sudo podman artifact pull ghcr.io/andrenijman/rime-os-nixos-payload:edge
sudo mkdir -p /var/tmp/rime-payload
sudo podman artifact extract ghcr.io/andrenijman/rime-os-nixos-payload:edge /var/tmp/rime-payload
sudo rime migrate check --explain --payload /var/tmp/rime-payload
```

The registry is not trusted: the bridge checks `manifest.json.sig` and every
file's sha256 in `/var/tmp/rime-payload` before it reports on or installs
anything (above). Podman keeps its own copy of the artifact until
`sudo podman artifact rm ghcr.io/andrenijman/rime-os-nixos-payload:edge`.
The payload is the release's `plain` system: a moved machine starts with no
feature switched on. The release workflow's `payload` job
(`.github/workflows/nix-release.yml`) publishes it; the first published payload
the bridge accepted was release 2026.12.14.5 (4.4 GB `store.tar.zst`).

## The automatic move

`sudo rime update` runs `/usr/libexec/rime-nixos-move run` before the bootc
update. One file in the image decides whether it does anything,
`/usr/share/rime-os/nixos-move.json`, and this image ships it as

```
{
  "automatic": true,
  "payload": "ghcr.io/andrenijman/rime-os-nixos-payload@sha256:735d3ab855433db4820d63f0b2f6f84deb8569ffe32acd0ab87c7c4f9a591e29",
  "bootc_until": "2027-02-01",
  "serial": 4
}
```

On since 2027-01-02, with the payload of release 2027.01.02.3.
`Containerfile.base` and `tests/test-rime-migrate.sh` both fail when it says
anything else, so turning the move on or off is one reviewed change to that file and to
those two assertions. No option, environment variable or file under `/etc` can
turn it on, and a missing or malformed file reads as off.

A pull request that changes that file runs `.github/workflows/nixos-move.yml`:
the published image and the payload the gate names, both by digest, move a VM
with a plain disk, one with an encrypted disk, and one whose disk a TPM
unlocks. A plain and an encrypted one whose NixOS never starts go back by
themselves.

With `"automatic": true`, `"payload"` must name the payload by digest
(`ghcr.io/andrenijman/rime-os-nixos-payload@sha256:…`), never a tag, so every
machine installs the payload that was tested. `"bootc_until"` must name the
last day bootc security releases are published (`YYYY-MM-DD`). Without either
one the gate reads as off; the exception is a gate that names its machines
(below), which needs no end date. An on gate also carries `"serial": N`, a
positive integer the owner raises at every gate published. The program keeps
the highest serial the machine has read in
`/var/lib/rime/nixos-move/gate-serial.json` (written by `run`, whatever the
gate says, and by `rime-nixos-move-serial.service` at every boot of a bootc
image), and a gate with a lower serial reads as off. That is what stops an
older image (a rollback, an old deployment picked in the boot menu) from turning
on again a move a newer gate turned off, once the newer image has booted or run
`rime update` once: publish the off gate as
`{"automatic": false, "payload": "", "serial": N+1}`, never by reverting the
commit that turned it on. A revert ships the off gate with no serial (read as
0), which leaves every machine's floor at N, so a machine that rolls back to
the on image reads it as on again. The build (`rime-nixos-move gate-is-off`)
accepts an off gate with a serial, so the N+1 gate needs no other edit. An on
gate without a
serial, and a serial record that cannot be read, read as off. The program then,
in order:

1. leaves a machine whose move has already started to the verb guard above, and
   does not retry, on its own, a start that failed or a move that was undone for
   the same payload;
2. refuses a machine whose bootc origin is not a published channel
   (`origin-not-published`: a local image, a `localhost` registry, or an image
   pinned by digest, none of which ever sees a newer gate); defers while bootc
   has an update staged or a newer image published (the machine takes that
   image first, so a release with the gate off again stops the move), while
   bootc cannot answer (`bootc-unanswered`: `bootc upgrade --check` failed or
   `bootc status --json` does not describe the booted image; not knowing of a
   newer image is not knowing there is none), and on battery power (a laptop
   with no charger online);
3. runs `rime-migrate check` and stops at the first refusal, by name, before
   anything is downloaded;
4. counts the download on top of the space `start` needs;
5. downloads the five payload files from the registry anonymously into a btrfs
   subvolume of its own (`/var/lib/rime/nixos-move/download`), resuming an
   interrupted download at the next `rime update`, and checks every file
   against the digest the manifest names and the manifest against the gate's
   digest. The subvolume and the directory it is in must be real directories
   only root can enter, or the move is refused (`download-unsafe`) and the
   directory left for a person to look at; every file in it is opened without
   following a link, and a new one is created exclusively. (Until 2026-12-16 it
   was `/var/tmp/rime-nixos-move`, in a directory every user can write: another
   user could make it first and plant a link that root then wrote through.);
6. runs `rime-migrate check --payload …` again (the signature, and any refusal
   the download itself caused), then `rime-migrate start --payload … --yes`,
   and deletes the download. The bridge opens each payload file once, without
   following a link, refuses one that anyone but root can write
   (`payload-not-root-owned`), and installs the store and the registration from
   the same descriptor it hashed, so a file swapped after the check changes
   nothing that is installed.

The move runs only from an update a person typed. `rime update` leaves it
out, and runs the ordinary bootc update, when it runs on an agent's privilege
request approved with `rime request approve` (which marks the verb it runs
with `RIME_REQUEST_ID`), or inside an agent session (`RIME_AGENT_SESSION`):
what was approved there is "update the OS image and firmware", not a move to
another operating system. Forging either variable can only keep the move from
running.

`rime update` runs it after the §26 stop, the §27 signature gate and the
rollout ramp, and not while the machine is being renamed from APEX, so a
published halt stops the move and the ramp paces it. An offline machine gets a
named deferral (`payload-unreachable`), not an error.

A start that completed stops the bootc update, and so does a start record the
program leaves behind whatever its exit code says (done, unfinished or
unreadable: a run that failed after `start` succeeded must not be followed by
`bootc upgrade`). Every other outcome (off, refused, deferred, failed and
rolled back) prints why and what to do, and the ordinary bootc update runs as
it always did, so a machine that cannot move keeps receiving updates.
`rime update --check` prints the program's one-line answer, except while the
move is off for this machine (the program's exit 10): then it prints nothing
about the move. No timer
or unit runs it: the move happens inside an update the owner started, and takes
effect at the next restart.

### One machine before the fleet

The gate can turn the move on for named machines only:

```
{"automatic": true, "payload": "…@sha256:…", "machines": ["<id>"], "serial": 1}
```

With `"machines"` present, a machine whose id is in the list reads the gate as
on. Every other machine reads it as off, says "not on for this computer", and
calls neither the bridge nor the registry. A machine finds its id with
`/usr/libexec/rime-nixos-move machine-id`, which prints
`systemd-id128 machine-id --app-specific=18021e28aa674a6c856dd735a667274a`.
That is a keyed hash of `/etc/machine-id`, so the gate never names the machine
id itself. The list fails closed:

- an empty list, or an entry that is not 32 lowercase hex digits, reads as off,
  and the reason names the list;
- a machine id that is missing, malformed or all zeros reads as off.

The list is in the one reviewed gate file, so a machine cannot add itself. In
this form `bootc_until` is optional: no date has been set while the fleet has
not been switched on, so a refused machine listed here is told that bootc
security updates go on. A date that is present must still be valid. Turning on
the fleet means dropping `"machines"` and adding `bootc_until`.

### Before the move: the update notice

`rime-update-check` runs on its timer. It writes the answer of
`rime-nixos-move status --json` into `/run/rime-update/state` as `move_*`
lines, and it does so even when the registry cannot be reached. The user's
update notice then shows it once per answer:

- While the move is pending, the notice says that the next
  `sudo rime update` first checks the computer, then, if it can move, moves it
  to Rime OS on NixOS: it downloads about 4.5 GB and then asks for a restart.
  This notice comes before the move runs. It does not promise the move: the
  check runs only inside `rime update`. Until a machine has been refused once,
  the notice cannot know that it will be.
- After a refusal or a failure, it gives the reason, what to do, and the last
  day of security updates.

### Machines that cannot move (the owner's policy)

The owner turns the automatic move on and writes `bootc_until` in the gate:
the day 30 days after that day. Until that date, bootc security releases keep
being published for every machine that has not moved. A machine that is
refused, or whose move failed, is told three things at each refusal and in
the update notice:

- why it cannot move (the refusal by name and in words);
- what to do (free space, plug in, or back up with `rime backup` and install
  Rime OS again);
- the date.

The date never decides anything on a machine, and nothing there stops it
updating. Ending bootc releases is the owner's act on the release side: after
`bootc_until`, no bootc image is published. A refused machine is still told
when that day has passed. Its next notice, and every `rime update`, say that
its security updates ended on that date, so it does not just stop hearing
about updates with no explanation.

### Which channel a moved machine follows

A moved machine follows the `edge` channel: `/etc/rime/update.toml` on the
new system says `channel = "edge"`. That is the owner's decision, and the VM
matrix checks it on every moved machine.

## What comes over from /var

`/etc` is carried by `rime-hostlayer` (its left-behind report is printed
before `start` writes anything). From the old `/var`, `start` makes reflink
copies, so the copies use no data space, of:

- `/var/lib/flatpak`: the system Flatpak apps.
- `/var/lib/containers`: rootful podman.
- `/var/lib/libvirt`: virtual machines and their disk images.
- `/var/lib/rime-secretd`: stored credentials.
- `/var/lib/fprint`: fingerprints.
- `/var/lib/rime-backup`: `rime backup` keys.

Bluetooth pairings come over with `rime-hostlayer`. A tree that contains
another btrfs subvolume, or that already exists on the new system, is not
copied at all, and the report says why. The space check counts these trees'
metadata the same way it counts home's.

Everything else in the old `/var/lib` is named in the report:

- as the old system's bookkeeping (`dnf`, `rpm`, `systemd` and similar), or
- as left behind, together with what `rime install` had installed. Those are
  RPM names, which mean nothing to NixOS.

A left-behind item stays on the old system until `rime migrate finish` deletes
it. The report is printed in the move's own output and stays on the new system
as `/var/lib/rime/carry/var-report.txt`, readable by every user.

Using the carried podman and libvirt data on NixOS needs the virtualization
feature on. A moved machine lands on the plain variant, so that feature is
off. That data is copied, not shown to be usable.

## When Rime OS on NixOS does not start

`start` arms an automatic fallback before it writes the NixOS boot entry, and
nothing has to be done at the machine for it to work:

- It writes `EFI/rime/boot.env` on the ESP the boot loader started from (the
  `LoaderDevicePartUUID` EFI variable), a GRUB environment block holding
  `rime_move=armed` next to rime-boot's `rime_boot_ok`. It never writes an ESP
  that holds Windows Boot Manager. `check` refuses a machine where this cannot
  be done (`fallback-unavailable`, `fallback-windows-esp`), before anything is
  downloaded.
- It puts two blocks of its own in `/boot/grub2/custom.cfg`, one before
  rime-boot's include block and one after it. Every GRUB start counts once:
  `armed`, `tried1`, `tried2`, `fellback`. `rime-boot mark-good` runs once
  a person has logged in at the greeter after the move: on a moved machine
  `rime-boot-good.service` is skipped at boot until
  `/var/lib/rime/nixos-bridge/first-login.json` exists, and
  `rime-migrate-first-login.service` writes it when logind shows a local
  session of class `user`, uid 1000 or above, opened by the greeter's PAM
  service (`greetd`), then starts the blessing. A greeter that never comes up,
  or a login that never succeeds, is therefore a start that did not go well;
  a text-console or ssh login does not count. The next start then reads
  `blessed` and stops counting for good. NixOS gets two starts (the bound).
  At the third, GRUB makes the bootc system the default again and shows the
  menu for 5 seconds.
- GRUB counts before its menu, so it also counts a start of the old system
  picked from the menu. `rime-migrate-recover.service` gives that start back
  when the old system comes up: `tried1` goes back to `armed`, `tried2` to
  `tried1`. If the power goes before that service runs, the start stays
  counted.
- recover reads the count where the ESP is already mounted, else through a
  read-only mount, else through a read-write one that it only reads. A
  read-only mount fails while anything holds the ESP read-write ("would change
  RO state"), and in the VM lab that happened to recover at boot at four
  starts out of about ten, so a start picked from the menu was not given back.
  recover now runs after `bootloader-update.service` and
  `rime-secureboot-key.service`, and tries for 10 seconds. When the fallback is
  armed and the count still cannot be read, recover changes nothing and fails,
  and the unit runs again at the next start. A count that is missing fails it
  the same way: nothing removes `EFI/rime/boot.env`, but `rime-boot mark-good`
  replaces a damaged block whole, without `rime_move`, and then recover fails at
  every start of the old system (and GRUB cannot count either). A start the power cut after it
  wrote the NixOS boot entry is rolled back only on a count that says
  `fellback`; an unreadable count reads as not fallen back, so recover refuses
  it and changes nothing.
- At the fallback boot `rime-migrate-recover.service` first reads
  `@nixos/var/lib/rime/nixos-bridge/good-boots.json`. A boot listed there,
  with `first-login.json` beside it, means a person logged in on NixOS but the
  start could not be recorded on the ESP (`rime-boot mark-good` could not write
  it, or did not run). Then nothing is taken back: recover sets the count to
  `blessed`, so the next start is NixOS again. Without `first-login.json` the
  boots listed there are not good ones (H3): NixOS reached `multi-user.target`
  and nobody got past the greeter, and the move is taken back.
- Otherwise, or when the count cannot be written, recover takes the move back
  with `rime migrate undo`. If NixOS reached `multi-user.target` or anything
  wrote its home, undo by hand refuses. The fallback goes ahead anyway: it
  removes the boot entry and the masks but keeps `@nixos`, `@nix`, `@home` and
  `@pre-nixos`, records them in the start record (`fallback_kept`) and says
  so. Either way the record reads rolled back, so `rime update` updates the
  bootc system again. The automatic move does not retry that payload, and it
  says why. A take-back that the power interrupts continues at the next boot.
  The record says rolled back only after the subvolume deletes and the old
  label are committed to disk (`btrfs subvolume delete --commit-after`, then
  `btrfs filesystem sync`). Without that, a VM whose power was cut the moment
  the take-back finished came back with the record saying rolled back and all
  four subvolumes still there.
- A start abandoned at NixOS's LUKS passphrase prompt counts as a failed NixOS
  start. The prompt waits for as long as it takes, so only switching the
  machine off ends such a start, and nothing runs on it that could give the
  start back. Two such starts in a row, before NixOS has once started well,
  make the third start the bootc system, which takes the move back.

A power cut at any point before the commit point leaves the NixOS menu file
unwritten, and recover rolls the start back as it always did. A cut after it
is a start like any other, and it counts. Everything the new system needs is
synced to disk (`os.sync` and `btrfs filesystem sync`) after the first
activation and before `switch-to-configuration` writes the menu file.

At boot the take-back reads no home: whether anyone logged in on NixOS is
`first-login.json` (at the greeter) or `any-login.json` (by any means, a text
console or ssh), which only NixOS writes, as root, within two seconds of the
login. With either, the subvolumes are kept; without both, nobody can have
logged in to write `@home`, and the resync below copies only from the old
home. `rime migrate undo` run by hand still
reads all of `@home`.

### Files saved between the start and the restart

`start` copies home (a reflink copy) while the old system is in use, and the
restart may come hours later. Until someone logs in on NixOS, the old home is
the one that counts: `rime-migrate-resync.service` runs at every NixOS start
before the greeter and before any session can begin, and copies over every
name in the old home (and in each carried `/var` tree) that is missing on the
NixOS side or differs in type, size or modification time. Each copy goes to a
temporary name and is renamed into place, so a power cut leaves the old file or
the new one; it runs again at the next start and copies what is still
different. It deletes nothing on either side: a file deleted on the old side
after `start` is still on NixOS. It records `resync.json` only when every name
was copied. After the first login it does not run again, and a login by any
other means (a text console when the greeter does not come up, ssh) stops it
too: `rime-migrate-first-login` records that as `any-login.json`, and from the
next start on the home here is not overwritten. Only the greeter's login
blesses the start.

`rime migrate finish` refuses to delete the old home while it holds anything
this one lacks: no `resync.json` (`resync-missing`), a file whose ctime is
after the last resync (`old-home-changed`: the old system wrote it since), or a
file `@home` does not have (`old-home-not-carried`: deleted here, or never
copied). Each lists up to ten paths. `--discard-unsynced` goes on anyway, once
the person has looked. Not covered: changes to `/etc` after `start` (the carry
of `/etc` runs once, inside `start`).

### Going back

`sudo rime migrate back` on Rime OS on NixOS (without `--yes` it says what it
would do) writes a request into the old system's `/var/lib/rime/nixos-bridge`
first, then renames `rime-nixos.cfg` to `rime-nixos.cfg.back`: that one rename
is the commit, in reverse, and GRUB then offers only the old system. At its
next start `recover` reads the request and, only if the menu file is gone,
takes the move back keeping `@nixos`, `@nix`, `@home` and `@pre-nixos`, and
says how to reach the files written on NixOS (`@home`). A request whose rename
never happened takes nothing back. From the old system picked in the boot
menu, `sudo rime migrate back --yes` does the same directly. Either way
`rime update` updates the bootc system again, and `rime migrate cleanup`
deletes the kept subvolumes when the person says so. A NixOS update between
`back` and the restart writes the menu file again (rime-boot), and the old
system then takes nothing back: run `back` again. Nothing copies the files
written on NixOS into the old home; they stay in `@home` until cleanup.

### An encrypted machine that has only a passphrase

These results come from the VM lab (2026-12-15), not from hardware.

Payload 2026.12.14.5 could not ask for the passphrase: its initrd had no
password agent that Plymouth could use, and the root device timed out after
90 s. Main fixed that in two changes: Plymouth's agent, and the root device
waiting for as long as the prompt does. The lab now builds its payload from this
tree, which contains both, and on that payload:
- Plymouth asks for the passphrase, and the passphrase typed on the VM's
  keyboard opens the volume and starts the greeter. `sunset.sh run move
  --kind=L` does this at every NixOS start of the move.
- With `console=ttyS0` on the command line, in either order against
  `console=tty0`, Plymouth asks in its text view: one line of text on a black
  screen. The keyboard answered it both times (`console-probe --kind=L`), so
  the serial console was never what kept the keyboard from the prompt.
  `plymouth.ignore-serial-consoles`, as `nix/tests/seamless-boot.nix` uses,
  gives the splash with the prompt under the mark, which is what a laptop
  with no serial port shows. The lab adds it on the passphrase disk.
- The 90 s timeout is gone: the prompt waits.

A start nobody answers waits at the prompt until the machine is switched off,
and that start counts against NixOS (see above).

A machine whose LUKS slot is bound to the TPM (`rime-luks-enroll`) is not asked
for anything and starts normally.

## Disk encryption docs

`rime-luks-enroll --replace-recovery` is a NixOS-side change and does not ship
in this image, so `docs/disk-encryption.md` and `docs/boot-v2.md` still describe
this image's behaviour and are unchanged here.
