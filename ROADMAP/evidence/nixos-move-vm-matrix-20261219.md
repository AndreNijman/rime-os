# The bootc → NixOS move: VM matrix, 2026-12-19

Every row below ran in a KVM guest (OVMF, swtpm, virtio disks backed by image files) driven by
`nix/probe/ovmf/bridge/sunset.sh` and `sunset-drive.py`, or by `mirror.sh` and `mirror-drive.py`. No row ran a
migration, a bridge command or `rime migrate` on a real machine, and none touched a real machine's disks, ESP or
NVRAM. The gate shipped in the tree stayed off; each lab image carries its own gate in a lab-only layer.

## Where the rows ran

- **Build host.** Every guest ran under `tests/lab/nvram-guard`. Its verdict was "verified" on every row: the host's
  `efibootmgr -v` output and the digest of its efivarfs `Boot*` variables were the same before and after.
- **Second lab machine.** The lab directory was copied there. Each row ran in its own bubblewrap root, built from the
  machine's top-level directories with /boot, /efi and /proc left out, a fresh /proc, and its own PID namespace that
  died with the row. Each row had user-mode networking with no port forwards (pasta). `nvram-guard` did not run
  there. The guests' firmware variables are pflash files in each row's work directory, and no command on that
  machine read or wrote its boot state.

## The disks

- **A**: the installer's default plain layout. GPT with a BIOS boot partition, an ESP and a btrfs root; shim and
  GRUB.
- **T**: the installer's LUKS layout (ESP, ext4 /boot, LUKS2 root), with the root bound to the guest's TPM (PCR 7) by
  `rime-luks-enroll` at the first start. Every later start opens it with no passphrase.
- **L**: the same LUKS disk with no TPM binding. The TEST passphrase is typed at the prompt on every start.

## Final matrix on one build of 71512ab5e: 54 rows

48 rows passed and all 6 VM mutants were killed.

| Row | A | T | L |
|---|---|---|---|
| `move` | PASS (build host) | PASS | PASS |
| `back-nixos` | PASS (build host) | PASS (build host) | PASS |
| `no-login` | PASS (build host) | PASS | PASS |
| `no-greeter` | PASS (build host) | | |
| `separate-fs` | PASS (build host) | | |
| `big-home` | PASS (build host) | | |
| `machines` | PASS (build host) | PASS | PASS |
| `first-boot-fails` | PASS (build host) | PASS | PASS |
| `blessing-fails` | PASS (build host) | PASS | PASS |
| `refused` | PASS (build host) | PASS | PASS |
| `wrong-signer` | PASS (build host) | PASS | PASS |
| `cut-early` | PASS (build host) | PASS | PASS |
| `cut-synced` | PASS (build host) | PASS | PASS |
| `cut-mid` | PASS (build host) | PASS | PASS |
| `cut-committed` | PASS | PASS | PASS |
| `cut-late` | PASS | PASS | PASS |
| `sb-off` | PASS | PASS | PASS |
| `sb-off-after` | PASS | PASS | PASS |
| mutant `no-apply` (the fallback blocks never written) | killed | killed | killed |
| mutant `no-commit` (the take-back's deletes not committed) | killed | killed | killed |

A cell without "(build host)" ran on the second lab machine. Of the 54 rows, 15 ran on the build host and 39 on
the second lab machine.

The mutants failed where they had to:

- `no-apply`: "the third start is not the old system", on A, T and L.
- `no-commit`: "subvolumes left behind without fallback_kept", on A, T and L.

### Notes on the run

- **Rows that ran twice.** The second lab machine first ran rows with no outbound network. Rows that reach NixOS's
  `rime update` failed there ("could not reach the release server"). Every row that had not yet passed was rerun
  with network and a PID namespace per row. The ten that had passed without network were rerun on the build host,
  and all ten passed again. Those ten reruns are the build-host results in the table.
- **One row stopped on purpose.** `first-boot-fails` on A was stopped on the build host when the owner needed the
  machine. It was rerun from the start and passed.
- **The power cut is a SIGKILL of qemu.** The `cut-*` rows cut `start` at five points. `first-boot-fails` and the
  `no-commit` mutant cut the power from the recover unit's `ExecStopPost`. That cut lands after recover has
  finished, before anything else syncs the disk. It proves that the take-back's writes are on disk when recover
  exits. No row cuts the power in the middle of a take-back.

## Round 5 rows on the then HEAD (012621b8c), disk A, build host

This layer added the `secureboot-key-not-enrolled` refusal. The payload was seeded from the main lab, not rebuilt.

| Row | Result |
|---|---|
| `move` (Secure Boot on, Rime key enrolled) | PASS |
| `machines` | PASS |
| `sb-off` | PASS |
| `sb-off-after` | PASS |
| `key-absent` (Secure Boot on, MokList holds only an ephemeral third-party key) | PASS: `rime update` refused `secureboot-key-not-enrolled` |
| `mirror` (disk M: the measured machine's shape) | PASS: `rime update` refused `origin-not-published` |

`key-absent` and `mirror` failed at their first attempt on defects in the lab driver, not in the product:

- the landmark marker was preceded by an escape sequence;
- `bootc status` could not take the sysroot lock;
- the pinned deployment was matched on the wrong wording.

Both passed after the driver fixes.

## Round 6: the key refusal on every disk, at 299ef57b4, build host

The image layer was rebuilt from 299ef57b4, after the round 5 review's fixes:

- the `gate-is-off` check;
- `secureboot-unreadable`;
- the reworded key refusal;
- the fixed read paths.

The disks were rebuilt from it. The kernel was re-signed with the ephemeral third-party key. The varstore's MokList
holds only that key, so the Rime key is in neither MokList nor db. Every step ran confined to four efficiency cores
(containers `--cpuset-cpus 16-19 --cpus 3 --memory=12g`, the rest pinned with `taskset` at nice 19 and idle I/O),
one at a time, under `nvram-guard`. Each verdict was "verified".

| Row | Disk | Result |
|---|---|---|
| `key-absent` | A | PASS: `rime update` and `check` refuse `secureboot-key-not-enrolled`, saying the lists were read and the key is absent; landmarks the same (382 lines); boots again |
| `key-absent-L` | L, passphrase typed at each start | PASS: the same refusal and wording; landmarks the same (382 lines, /boot hashed from its ext4 partition); boots again |
| `key-absent-T` | L bound to the TPM (PCR 7) at the first start | PASS: the root opened with no passphrase; the same refusal and wording; landmarks the same (382 lines); boots again with no passphrase |
| `mirror` | M | PASS: `rime update` refuses `origin-not-published`; `check` names `secureboot-key-not-enrolled` and `separate-filesystem` four times; landmarks the same (389 lines); the second start's mounts, runner, extensions, TPM and pinned deployment asserted |

Every row here ran with the new subvolume guard: the listing exited 0 and listed `lab-landmark`, before and after.

The NixOS-side sed mutants in `nix/tests/bridge.nix` that target the bridge package were run against the same tree:
212 mutants, none stale, none survived.

## `move` at the round 6 review's head (89a3b9236), build host

After the matrix, the move path changed in two commits:

- 518621c41 added the `secureboot-key-not-enrolled` refusal;
- 7b6a78d97 read the `SecureBoot` variable with a named refusal, made `esl_x509` refuse a signature size of 16 or
  less, reworded the key refusal and fixed the read paths.

The round 5 rows above cover the first. For the second, `move` was rerun on disk A from a layer built at 89a3b9236
(every review fix included) over the same base image, with Secure Boot on and only the Rime MOK enrolled. It
**passed**. The disk build and the guest both ran under `nvram-guard`, and both verdicts were "verified". The payload
is the main lab's, seeded rather than rebuilt; the bridge changes are on the bootc side.

## What "the landmarks are the same" compares (key-absent, mirror)

These are read in the guest before `rime update` and after `check`, and diffed line by line:

- the btrfs top level's subvolume list. It must exit 0 and list the row's own `lab-landmark` subvolume (since commit
  7c5069036). The 54-row matrix (71512ab5e) and the round 5 rows (012621b8c) ran before that commit. Their guard accepted an empty list, and disk A's top level
  holds no subvolume, so for them this line compared nothing.
- the sha256 of every file under /boot and on the ESP;
- `efibootmgr -v` inside the guest;
- `ostree admin status`;
- the sha256 of /etc/fstab;
- a listing of the bridge's state directory.

**Not compared:**

- the root filesystem's contents;
- /etc beyond fstab;
- the data partitions' contents;
- the GPT;
- MokList and db. These are read at each start, not diffed.

## What this does not show

- **No hardware.** Nothing was tested on a real disk with its own write cache, on hybrid graphics, or on a
  third-party-signed kernel that the lab did not re-sign itself.
- **The trust inputs are the lab's.** The lab rows use a TEST payload key, a lab registry with a lab CA, and a
  lab-only gate.
