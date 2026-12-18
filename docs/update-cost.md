# Why `rime update` used to download the whole OS, and what changed

## The measurement

On the author's L16, running the published `:daily` image, against the registry:

```
$ sudo rime update --check
rime: running: bootc upgrade --check
Update available for: docker://ghcr.io/andrenijman/rime-os:daily
  Version: daily
  Digest: sha256:2bc521664ed5b673392317d4ee01bcab54b16a6999d808bfadc683378a36776d
Total new layers: 153   Size: 5.3 GB
Removed layers:   152   Size: 5.4 GB
Added layers:     153   Size: 5.3 GB
```

**153 of 153 layers, 5.3 GB, on every update.** A one-line edit to a shell
script cost the same download as the first update after a big change.

## Why

`bootc` (via ostree-ext) fetches container layers whole, and skips a layer only
when it already holds a blob with that *exact digest*. Three things combined to
guarantee it never held one:

1. **Everything lived in one image.** `Containerfile.base` carried the CachyOS
   kernel, the firmware set, the whole desktop stack, codecs, the baked
   applications, the font stack, the dev toolchain, and also the branding
   files, the rimed binaries and the vendored shell.

2. **Its rebuild trigger was almost every commit.** The base job's path filter
   covered `files/**`, `rimed/**` and `config/**`, the directories that change
   most.

3. **A rebuild produces new digests even for identical content.** CI builds with
   no layer cache (an earlier attempt at a registry cache was removed as
   unreliable). Every `dnf` transaction rewrites the ~200 MB sqlite rpmdb into
   its layer, and rpm records install timestamps, so "install the same packages
   again" does not reproduce the same bytes.

Editing one line of QML therefore re-issued ~90 layers, and the fleet
re-downloaded the operating system.

## The fix: a third tier

The image is now built in four tiers. `core` is the one this fix added; the
kernel tier came later and has its own section below:

| Tier | File | Contents | Rebuilds when |
|------|------|----------|---------------|
| **kernel** | `Containerfile.kernel` | the kernel itself, compiled from pinned source with a pinned `dwarves` | `kernel/**` changes, i.e. `kernel/kernel.pin` moves |
| **core** | `Containerfile.core` | kernel *install* + MOK signing, firmware, desktop/greeter stack, scx, Bazaar, codecs, baked apps, printing, input methods, fonts, node/gcc for Rime's own tools, zsh/starship, awww/matugen/yazi, OS branding & locale | `Containerfile.core` or `kernel/**` differ from the revision the published `core` was built from · `force_core` · the weekly cron finds a **new** `fedora-bootc` digest |
| **base** | `Containerfile.base` | rimed + rime CLI, sysprofiles, D-Bus/polkit/units, every `files/**` COPY, the vendored Rime Shell (the rime-shell commit the run's "Pin rime-shell" step resolved: `main` on a `main` build) | every run: the path filter still computes a `base` output, but no job reads it |
| **image** | `Containerfile.rime` | edition stamp, gaming-session files, Plymouth theme, final initramfs | every run |

The GPU stack, the Mesa leg and `power-profiles-daemon` used to sit in the
flavor tier. They are in `core` now, and the move changed the download: measured
on the published `:daily` manifest, its flavor tier was
342 MiB over six layers, of which **67 MiB was two `dnf` transactions**
(`power-profiles-daemon`, and the Terra Mesa `distro-sync`) whose only real
content was a rewritten ~200 MB sqlite rpmdb. Every push shipped those to every
machine. In `core` they are inside a digest-pinned parent nobody re-downloads,
so collapsing three images into one, while *adding* the NVIDIA driver to every
machine, made the per-update download smaller.

The base is built `FROM ghcr.io/andrenijman/rime-os:core@sha256:…`. **A digest-pinned `FROM` reuses
the parent's layer descriptors verbatim**: the derived manifest lists the same
digests, so `bootc` recognises blobs it already has and downloads none of them.

That is the whole mechanism. It needs no build cache and no registry cache, and
it cannot silently stop working: if the core digest moves, the layers move; if
it does not, they do not.

### The rows that rebuild every run (corrected 2026-11-01)

The `image` row above rebuilds on every run, and CI builds it `--layers=false`:
one squashed layer for the whole of `Containerfile.rime`. Its digest therefore
moves every build and every machine re-downloads all of it on every update.
Measured in 2026-09 with `skopeo inspect --raw` across the 14 `rime-<sha>` tags
of the time (manifests only, nothing pulled):

| rime-tier layer, compressed | |
|---|---|
| the 13 builds up to 2026-09-21 | **358.1 – 359.5 MiB** |
| `rime-44c9a5cb`, first with the slim initramfs | **84.5 MiB** |

That took ~275 MiB off every `bootc upgrade`, as a side effect of
`initramfs-slim`.

**Correction (2026-11-01, from the backtest below).** The 84.5 MiB was never
the whole per-update floor, and it no longer describes what an update costs:

* **`base` rebuilds every run too**, and is one squashed layer as well. A
  release with no core rebuild therefore changed **two** layers, not one:
  measured on all 33 such releases from 2026-09-29 to 2026-10-19, **0.151 –
  0.162 GB** per update (2026.10.16 → 2026.10.19: base layer 57.9 MiB, image
  layer 96.3 MiB; the image layer grew from 84.5 MiB since 2026-09).
* **Since release 2026.11.01 the image is rechunked** (one layer per group of
  packages, `rechunk/`), so neither squashed layer exists any more. A release
  with no core rebuild now changes **5 of 129 layers, 0.255 GB**, measured on
  the only such pair the registry holds (two `perf/update-rechunk` builds on
  the same core). That is **more** than the 0.161 GB it cost before
  rechunking. Rechunking pays off only on core rebuilds (4.8 GB → 1.3-1.7 GB).
* `rime-<sha>` tags are not a list of what machines received: a rebuild of the
  same commit (the weekly cron's reissue) moves the tag. The backtest reads the
  signature tags instead, which name every signed image.

Two things that measurement also settled, both in
`ROADMAP/evidence/initramfs-slim2-20260922.md`:

* **The initramfs itself is bit-reproducible:** two `podman build --no-cache`
  runs from the same parent produce the same 88,934,458 bytes, `cmp` clean. So
  bootc's `find_vmlinuz_initrd_duplicate`, which digests content, *can* make a
  second deployment cost zero extra ESP.
* **It has never had the chance.** Every one of the 14 published images sits on
  its own `base-<same sha>`; no two Rime image builds have ever shared a
  parent. The lever for both the ESP cost and this download is *"do not
  rebuild `base` when nothing in it changed"*, and dracut has nothing to do
  with it.

### The fourth tier: the kernel

Rime builds its own kernel (`ROADMAP/evidence/kernel-build-20260920.md` says
why: every kernel it shipped before was unable to load a sched-ext scheduler).
That compile is ~45 minutes, and the obvious place for it is `core`, because
the rule below says anything that compiles a third-party program goes there.

It is not in `core`, and this document is the place to record why: **`core` is
built with no layer cache.** There is no `--cache-from` any more, and scheduled
and forced runs pass `--no-cache` outright. A kernel compile inside `core` would
be paid in full on every `core` rebuild, and the "Rebuilds when" column above
says `core` rebuilds for a `Containerfile.core` edit, a `force_core`, or a new
`fedora-bootc` digest. None of those are kernel changes.

The 45 minutes are the smaller cost. Each of those rebuilds would produce a
**different kernel binary**: new `vmlinuz`, new modules, new BTF, akmods rebuilt
against it and re-signed, all as a side effect of an edit that had nothing to do
with the kernel, with nothing tying the kernel to its own inputs.
`kernel/kernel.pin` exists so that the kernel moves when the kernel's inputs move
and at no other time.

The kernel therefore uses the same mechanism `base` uses to consume `core`: a
separately published image, pinned by digest. `Containerfile.core` keeps the
`dnf` transaction that *installs* the RPMs (which is what the rule below is
about) and gets them from the kernel image:

```dockerfile
ARG RIME_KERNEL_IMAGE=localhost/rime-kernel:local
FROM ${RIME_KERNEL_IMAGE} AS kernel-rpms
…
COPY --from=kernel-rpms /rpms     /tmp/rime-kernel-rpms
COPY --from=kernel-rpms /manifest /tmp/rime-kernel-manifest
```

**The fleet download cost is unchanged.** `core` moving is a full multi-gigabyte
download either way; the kernel image itself is never pulled by a user, only by
the `core` build. The change is that `core` stops moving for kernel reasons
and the kernel stops moving for `core` reasons.

Two things cross this new tier boundary and must survive any future edit, in the
same way `/usr/lib/rime-kver` crosses core → image: the manifest's `btf_scx`
verdict, which `core` refuses to install without, and its `kver`, which `core`
checks against the kernel that landed in the rpmdb. Both are copied to
`/usr/share/rime-os/kernel/` so a running machine can answer what it is booting
and what built its BTF.

#### What owning the kernel obliges us to, permanently

This is the half of the decision that is not a build cost, and it is the half
that outlives whoever took it.

Before, security updates arrived by themselves: CachyOS tagged a release, the
COPR rebuilt `kernel-cachyos`, and Rime picked it up on the next `force_core`.
Nobody had to do anything. Now `KERNEL_TAG` and `KERNEL_SRC_SHA256` in
`kernel/kernel.pin` decide which kernel Rime ships, and they move when a person
moves them.

The failure mode is quiet. **An unbumped pin is a kernel that stops receiving
security fixes while every gate in this repository stays green.** The sha256
still verifies, against the old tarball. The BTF gate still passes, because the
old kernel's BTF is still fine. CI is all ticks. Green here means "this is the
kernel you pinned"; it has never meant "this kernel is current", and no other
check in the repository can tell the difference.

Two pieces of CI carry the obligation, so nobody has to remember to bump the
kernel:

* **`tests/check-kernel-drift.sh`** asks whether each pinned input is still
  current: is there a newer stable `cachyos-7.2.x` tag (the security-update
  question), has the pinned `dwarves` moved in or out of Fedora, do all five
  pinned URLs still resolve. It has **three** outcomes: `0` no drift, `1` drift,
  and `2` a lookup could not be performed, which counts as neither a pass nor
  drift, and fails.
* **`.github/workflows/kernel-drift.yml`** runs it weekly, on every change to
  the pin, and on demand; it keeps a single issue open until the pin is current
  again. It compiles nothing.

Do not rely on that check for two things. It does not tell you a CVE exists; it
tells you CachyOS has tagged something you are not on. And it cannot tell you a
kernel you already pinned has become unsafe; only a newer tag can do that.

Bumping the pin costs a ~45-minute kernel-tier rebuild and then a `core`
rebuild, which is the usual ~5 GB to the fleet. That is the real recurring
price of owning the kernel, and it is per security update, not per year.

#### The CI question this tier cannot answer for itself

**When this section was written, nothing built the kernel image in CI, and
that needed a decision rather than an implementation.** The plan was a `kernel`
job in `.github/workflows/build-image.yml` that ran before `core` and passed its
digest as `--build-arg RIME_KERNEL_IMAGE=…@sha256:…`. Writing that job is an
afternoon. Running it was the problem:

> **The build tree is ~100 GB**, measured: `/var` on the development machine
> went 552 GB free to 453 GB during the compile. **A hosted GitHub runner has
> 14 GB.**

A hosted runner could not run the compile at all, before the CPU argument
starts. The two realistic options, with what each costs:

| option | what it costs | what it changes about the product |
|---|---|---|
| **Self-hosted runner on katana** | 20 cores and podman are already there, so the compile is roughly what it is locally. Needs ≥120 GB free on katana's `/var`, which is *tight*; check before committing. Adds a machine the release path depends on being up, and a self-hosted runner executing untrusted PR code is its own security decision. | Nothing. Same kernel, same config. |
| **Restructure the spec to build far fewer modules** (`_build_minimal 1` plus a `modprobed.db`) | Brings the tree within a hosted runner's disk. | **Changes what hardware the kernel supports**, because the module set is built from one machine's `modprobed.db`. That is a product decision about which machines Rime boots on, not a CI optimisation. |

##### ANSWERED 2026-09-20: the self-hosted runner, and the disk objection went away

Andre chose the first option and made room for it. The objection in that row
(*"needs ≥120 GB free on katana's `/var`, which is tight"*) was **false**:
katana's `/var` had **51 GB** free, so the build could not have run there at
all. The build no longer uses `/var`.

Katana's second drive was repartitioned: the `games` filesystem shrank from
1362 GiB to 862 GiB (it was 5 % used) and the freed 500 GiB became a partition
mounted at **`/var/lab`**, which is where the runner's work directory and its
container storage live. 484 GB free. The Windows, ESP and recovery partitions
on that disk were not touched; `ROADMAP/evidence/katana-runner-20260920.md`
has the before/after tables, the GPT backup location, and the integrity proof.

The standing costs of this choice:

* **GitHub Actions minutes for this tier: zero.** The compile runs on hardware
  Andre already owns, at `-j$(nproc)` = 20 rather than the 12 the tier was
  measured at.
* **A release now depends on katana being up**, the cost this table exists to
  make visible. The dependency moved from "somebody's laptop, by hand" to "a
  named machine, automatically", which is better and still a cost.
* **The security decision that row flagged was taken.** `rime-os`
  is public, so fork pull requests are untrusted code. They never reach the
  runner: the repository requires approval for **all** external contributors,
  and every self-hosted job additionally refuses a PR whose head is a fork.
  Fork PRs keep getting full CI on `ubuntu-24.04`. The runner is ephemeral and
  runs as an unprivileged user that cannot read Andre's home or reach his LAN,
  and a probe workflow (`katana-probe.yml`) asserts all of that on every change.
  Details, including what is *not* covered, are in the evidence file.

`.github/workflows/kernel-build.yml` is what runs there, and it is now the
producer. It builds `localhost/rime-kernel:ci`, pushes it once to an immutable
tag (`kernel-<kver>-<sha7>`), moves the floating `:kernel` tag on `main` and
`roadmap/**`, and prints the `ARG RIME_KERNEL_IMAGE=…` line for that digest in
its run summary. The job holds `packages: write` for its own length only; the
runner stays unprivileged and ephemeral, and no credential outlives the job.
`Containerfile.core` pins the digest (`ARG RIME_KERNEL_IMAGE=ghcr.io/andrenijman/rime-os@sha256:…`,
from run 35557283953), and `build-image.yml`'s core job reads that line and
fails unless it names a digest. Moving the kernel therefore takes two steps: a
kernel-build run, then a commit that pastes its `ARG` line into
`Containerfile.core`.

### The rule for new content

> If it runs `dnf`, downloads, or compiles a third-party program, it belongs in
> `Containerfile.core`. The base may only COPY repo content, compile rimed, and
> assert against those.

Split a `RUN` that needs both **across the two files**; do not move it
wholesale. Four in the original file straddled the line and are now pairs:

- the zsh/starship verification (packages in core, templates in base)
- the Windows-boot helper (`efibootmgr` in core, helper + sudoers in base)
- the icon-cache and `dconf` rebuilds (they must follow the COPYs, so: base)
- the Hyprland template guards (base)

Two contracts cross the tier boundary and must survive any future edit:
`/usr/lib/rime-kver` (core → `Containerfile.rime`'s initramfs rebuild, the image
job's `sbverify` and `Containerfile.release`) and
`/usr/share/rime-os/secureboot/kernel-signed` (core → the core, base and image
jobs' verification, `Containerfile.release` and the installer). Both are plain
files under `/usr`, and CI asserts both.

### What the AI apps cost, and why they left

From 2026-09-11 to 2026-10-04 the two desktop AI apps (`docs/packages.md`)
shipped in `core`, as third-party downloads must by the rule above, and were the
largest single addition the tier ever took. Measured in a scratch
`fedora-bootc:43` container: **1.3 GB for `/usr/lib/chatgpt` and 548 MB for
`/usr/lib/claude-desktop`**, ~1.9 GB of payload before compression, plus the
Claude Code CLI beside them.

That made every machine carry and download them whether or not anyone used
them, and tied their versions to core rebuilds, the most expensive update the
fleet takes. Moving them up a tier was never an option: a `dnf` transaction
above `core` puts an rpmdb-sized layer into every user's next update. So they
left the image instead. `rime install chatgpt` and `rime install
claude-desktop` fetch them from their vendors, verified against the same pinned
fingerprints, into the user's system extension, which `sudo rime update`
refreshes on the vendors' own cadence; `rime install claude-code` puts the CLI
in the user's `~/.local`, where it updates itself. The machines that use them
pay for them, once.

### What the systemd-boot pivot added

The smallest thing `core` has taken, recorded because the pivot sounds
expensive and the packages are not what makes it so. Measured with
`dnf5 install --assumeno` inside `ghcr.io/andrenijman/rime-os:daily`:

```
Installing:  systemd-boot-unsigned  248.9 KiB
             systemd-ukify           99.9 KiB
Installing dependencies: python3-cffi, python3-cryptography, python3-pefile,
             python3-ply, python3-pycparser, python3-zstandard
Total size of inbound packages is 3 MiB. … 12 MiB extra will be used.
```

`checkpolicy`, `policycoreutils` and `python3-setools` were **already
installed**. The transaction names them only to make the dependency explicit,
the way it names `efibootmgr`, so a future change that drops them fails the
build instead of turning the boot blessing into a silent rollback loop.

The `rime_sdboot` SELinux module is the other half. `semodule -N -i` grows
`/etc/selinux` by **466 bytes**, but rewrites `policy.35`, which is **3.8 MB**,
and an OCI layer carries a changed file whole. That is why `core` compiles the
module and the files tier does not: 4 MB once, instead of 4 MB in every
thin-tier update.

`systemd-boot-unsigned` has to be in the shipped image and cannot be a
build-only tool like `sbsigntools`: `bootc install --bootloader systemd` copies
the loader **out of the image being installed**. With the package absent, bootc
printed "Installing bootloader via systemd-boot", exited 0, and produced an ESP
with an empty `/EFI/systemd/` and no loader binary anywhere: an unbootable disk
from a successful install.

### What the screen reader added

The other end of the same scale, recorded next to the AI apps because it is
the opposite case. P2-003's acceptance line names a screen reader, and until
`Containerfile.core`'s `5a-a11y` stanza there was none in the image. Measured
the same way (`dnf5 install --assumeno orca` inside
`ghcr.io/andrenijman/rime-os:daily`):

    Installing:            orca              21.3 MiB
    Installing dependencies:
                           brlapi            594.9 KiB
                           python3-brlapi    324.7 KiB
                           python3-louis      43.4 KiB
                           python3-pyatspi   414.5 KiB
    Total download 4 MiB · 23 MiB installed

**23 MiB against the AI apps' 1.9 GB**, in the same tier, for the component
without which a blind user cannot use the machine at all. Nothing in that
transaction pulls `speech-dispatcher` or `espeak-ng`, which is the image's own
rpmdb confirming they were already present as transitive dependencies of gtk4
and Qt, so the delta is the reader alone.

The rule this illustrates: the tier argument is about DOWNLOAD SIZE PER UPDATE,
and it says nothing about whether a thing is worth shipping. A 23 MiB addition
to core costs the fleet nothing measurable; a 1.3 GB one is why the AI apps
left it.

### The weekly rebuild

The cron used to rebuild unconditionally. That would now be the dominant cost:
six days of ~50 MiB updates and one Monday of 5 GB, most weeks for nothing.

Core therefore stamps the digest of the `fedora-bootc` image it was built from
as `org.rimeos.fedora-bootc.digest`, and the scheduled run compares that label
against the live upstream digest. Same digest → no rebuild. Security updates
still arrive: a Fedora base respin *changes* the digest, which is the trigger.
The weekly run does not pick up COPR or RPMFusion moving without a Fedora respin
until the next core-relevant change; run the workflow with `force_core=true` to
take those immediately.

### What must NOT be in the core path filter

`build-image.yml` itself. It was at first, and the next CI-only commit (a retry
around `podman push`) rebuilt core and reissued the whole ~5 GB image to every
machine, for a change that could not alter core's content by one byte.
Rebuilding core is the most expensive thing this workflow can do, so only core's
real inputs (`Containerfile.core`, `kernel/**`) drive it.

A workflow change that alters *how* core is built (a new `--build-arg`, a
different base tag) therefore does not rebuild it on its own. That is what
`force_core=true` is for: an explicit action for the rare case instead of a
multi-gigabyte download for the common one.

### Measuring it

Every image build writes an update-cost table into the GitHub Actions run
summary (the "Report update cost" step): total layers, how many are inherited
from core, and how many are new. If a future change pushes content back down
into core, that number climbs, and the regression shows the week it happens
instead of the month someone next runs `rime update` on a hotel connection.

### The update-size gate

A machine reuses a layer only when it already holds that exact compressed blob.
Recompressing the same content does not reliably give the same bytes. On
2026-12-18 one 4 KB core layer came out 13 bytes shorter with the same podman
and the same input (main run 50345257571: the zstd:chunked tar-split lost its
final padding segment). So `files/scripts/push-image` does not depend on it:
given the image the push is measured against (core for base, the published
`:rime` for the image), it puts every layer whose diff_id and media type that
image already published under the published blob, and never uploads that
layer's fresh compression. Until 2026-12-16 nothing checked any of this. Since
then `build-image.yml` reads the pushed images back out of the registry, runs
`files/scripts/check-layer-reuse`, and refuses to sign or promote in two cases:

- **base over core** (`--require-prefix`): core's layers must be the first
  layers of base, in order (the tiers build that way: base is `FROM core@digest`
  plus its own layers; measured on the published `:base`, whose first 125 of 126
  layers are core's 125 in order), each under core's own blob.
- **the image over the published `:rime`**: any layer whose uncompressed content
  (diff_id) is already published must keep a blob published for it.

On consecutive main releases this holds for 120-122 of 129 layers.

The gate fails closed. Because the push keeps every published blob, a change of
compressor that keeps the media type (a new podman, containers/image or zstd on
the runner) no longer reaches the gate: content that is already published keeps
its blob, and only new content gets the new compressor's bytes. A change of media
type (gzip to zstd, say) is not swapped, and the gate refuses it with exit 10.

The one way past the gate is the dispatch input `allow_layer_digest_change`. It
defaults to false and is false on every push and schedule. When it is on, the
push does not swap: every layer goes up as this run compressed it. The gate then
lets through exactly one exit code of `check-layer-reuse`, 10, the right content
under a new blob. The verdict is decided by content first. If every core layer
is in base's prefix, in order, the result is 10 however many blobs changed. A
core layer absent from that prefix, or out of order, is exit 3 and is never
overridable: that base is not built on the core it names. Exit 2 (unusable
input, or any failure of the checker itself) is never overridable either. The
checker turns every uncaught error into 2, and 10 is a code Python never exits
with on its own, so a crash cannot pass for a recompressed layer. The script's
docstring is where the codes are defined. The run prints the override as a
warning and writes it into the run summary, with the account that dispatched
the run and the one that started the attempt. A re-run keeps the original
dispatch's inputs, so a re-run with the override still on is flagged on its own
line.

The input acts on both pushes at once. There is no way to replace only a
`:rime` blob: with it on, base also goes up under this run's own compression of
every core layer.

**When it is legitimate:** a published blob has to be replaced on purpose, for
example a blob found to be defective, or a new media type. None is known to be
defective. The layer-80 blob from 2026-12-18 that lost the end of its tar-split
was this run's recompression (`f886df18…`), which the gate refused and which was
never published. The published blob (`2f769040…`, 4348 bytes) is intact. A
read-only scan of the published `:core` and `:rime` that day found 0 of 254
layers with a truncated tar-split. The gate cannot tell a deliberate change from
a mistake. The change has to be paid for once, and the override says it was
meant.

**What it costs, and how long it lasts:** every layer the gate named is a new
blob, and every machine downloads it on its next `rime update`. For base over
core that is up to the whole ~5 GB core.

How long the new blobs last depends on which image the next push compares
against:

- **Core's layers: one build.** The base push always compares against core by
  digest, so the next normal build swaps them back to core's own published
  blobs. The gate then passes without a word, and machines download the old
  blobs again. Replacing a core layer's blob durably needs a core rebuild
  (`force_core`), which publishes a new core.
- **The image's layers** (the rechunked layers published in `:rime`): they
  stay, because the next image push compares against the new `:rime` and
  reuses its blobs.

Do not use the override to get a build out when the cause is unknown: find out
why the bytes changed first.

## What an update really costs: the backtest (2026-11-01)

The figures above are per build. What a machine pays depends on how often
releases come and how many of them rebuild core, so this section replays the
published history from the registry, release by release.

### Method

`bootc` skips a layer only when it holds a blob with the same digest, so a
machine on release A downloads, to reach B, the compressed size of every layer
in B's manifest whose digest is not in A's. That is what `bootc upgrade --check`
prints as "Total new layers", and what `tools/update-cost-backtest.py` sums.
It is an upper bound only if bootc ever starts using the zstd:chunked
annotations the rechunked layers carry; today it fetches layers whole.

* **Which images.** Every image build-image publishes is signed, and the
  signature is the registry tag `sha256-<digest>.sig`, so those tags list every
  signed image, including the weekly cron's reissues of an existing release
  (which the release records on rimeos.com do not list). An OS image is matched
  to the build-image run of the same commit whose `image` job was running when
  the image was written; it counts as **published** when that run was on `main`
  and its `image` job succeeded. Every successful `main` run since 2026-09-29
  matched exactly one image (`fetch` fails when a run matches none or more
  than one).
* **Core rebuilds** come from each run's jobs, not from byte sizes: `core`
  succeeded = rebuilt; `core` skipped = the previous core was reused.
* **The window** starts 2026-09-29, the first day with release IDs under the
  `rime-os` name; 2026-09-28 was the rename, and its first build has no
  signature tag under the `rime-os` name, so it cannot be listed this way.
* **The data is committed** (`docs/update-cost/ledger.tsv`, one row per signed
  OS image; `docs/update-cost/layers.tsv`, every layer), so `report` and
  `tests/test-update-cost-backtest.sh` need no network.

```
python3 -I tools/update-cost-backtest.py fetch --data docs/update-cost --since 2026-09-29 --gh <path to gh>
python3 -I tools/update-cost-backtest.py report --data docs/update-cost
./tests/test-update-cost-backtest.sh      # in CI: the report still prints the figures below
```

### Results, 2026-09-29 → 2026-11-01

44 images published, so 43 updates in 33 days (39.0 per 30 days), **10 of them rebuilt core**
(9.1 per 30 days): 8 from merges that changed core's inputs (two kernels, the
Fedora 45 move, the app removal, msi-ec, the SELinux label, …) and 2 from the
weekly cron, which reissued 2026.10.11.2 and 2026.10.19 as new digests when
`fedora-bootc` moved. The full per-transition table is the first thing `report`
prints.

**Per update, tiered layout (before rechunking):**

| kind | updates | median | range |
|---|---|---|---|
| core rebuild | 9 | **4.78 GB** | 4.04 – 5.99 GB |
| no core rebuild | 33 | **0.161 GB** | 0.151 – 0.162 GB |

Excluded, once per machine: the switch to the rechunked layout,
2026.10.19 → 2026.11.01, **128 of 129 layers, 4.22 GB**.

**Per update, rechunked layout (2026.11.01 onward).** Only one rechunked
release exists, so the layout is measured on the registry's rechunked pairs:

| pair | rebuilt | new layers | download |
|---|---|---|---|
| `9d1c9ca57499` → `1e11040aee63` (two `perf/update-rechunk` builds) | base + image, same core | 5 of 129 | **0.255 GB** |
| `39a376d65646` → `5ae90c64ba81` (integration build → release 2026.11.01) | core + base + image | 50 of 129 | **1.27 GB** |

The core pair rebuilt core twice from the same core inputs a few hours apart
(between the two commits only base, image-tier scripts, tests and docs changed:
review fixes to `Containerfile.base`, `rime-pkg`, `rime-secrets-start`), so
1.27 GB is the floor of a core rebuild. PR #123 measured **1.74 GB** for a core
rebuild with real package changes (`e5ff68d1 → b61d46c1`, rechunked locally;
those images were never pushed). Both are shown below. The non-core pair's
first image comes from a run whose `image` job failed after it pushed and
signed the image; the image itself is complete.

**What a machine really downloaded** (tiered history, 27.4 days, rechunk switch
excluded), and the same updates replayed in the rechunked layout:

| updates | count | downloaded | per 30 days | same updates, rechunked |
|---|---|---|---|---|
| every release | 42 | 48.7 GB | **53.3 GB** | 21.7 GB |
| once a day | 15 | 40.5 GB | **44.3 GB** | 13.1 GB |
| once a week | 4 | 19.8 GB | **21.7 GB** | 5.6 GB |

**30 days at a cadence**, for a machine that installs every release:

| cadence | releases / 30 d | core / 30 d | tiered | rechunked (1.27 GB core) | rechunked (1.74 GB core) |
|---|---|---|---|---|---|
| today (whole window) | 39.0 | 9.1 | 48.2 GB | **19.2 GB** | 23.4 GB |
| today (last 30 days) | 36 | 9 | 47.4 GB | **18.3 GB** | 22.5 GB |
| monthly core, same releases | 39.0 | 1 | 10.9 GB | **11.0 GB** | 11.4 GB |
| monthly core, last 30 days' releases | 36 | 1 | 10.4 GB | **10.2 GB** | 10.7 GB |

What this says:

* **Core rebuilds were ~90 % of the bytes** (9 × 4.8 GB against 33 × 0.16 GB).
  Rechunking cuts each of them by 64-74 %, which is the whole of its gain.
* **A release without a core rebuild got more expensive**, 0.161 → 0.255 GB.
  At a monthly core cadence the two layouts cost the same; the release count,
  not core, then decides the bill (35 non-core releases × 0.255 GB = 8.9 GB).
* **A monthly core cadence** at today's release count is ~10-11 GB per 30 days
  in either layout; at today's core cadence the rechunked layout is 18-23 GB.

### Why a release without a core rebuild costs 0.255 GB

The five layers that differ between the two non-core builds, pulled and opened
(each rechunked layer is a slice of an ostree repository, so a changed path
shows as a different object checksum). Between those builds the Shell, rimed
and every package were the same; this is the floor of every non-core release:

| layer | size | what changed inside it |
|---|---|---|
| 0 | 15.6 MiB | ostree's commit and directory metadata (changes whenever any file does) |
| 7 | 39.3 MiB | `usr/share/rpm/rpmdb.sqlite`, rewritten by base's `dnf` transactions |
| 85 | 44.6 MiB | `var/cache/ldconfig/aux-cache`; the rest of the layer is qemu-user-static, glibc locales and headers, unchanged |
| 103 | 23.7 MiB | `usr/lib/sysimage/libdnf5/transaction_history.sqlite` (+ `-wal`, `-shm`) |
| 127 | 119.6 MiB | `usr/share/rime/release.json`, two `__pycache__` files, `var/log/dnf5.log*`, and zellij session files under `tmp/` left by base's zellij check. The 100 MB initramfs in this layer did **not** change |

So ~240 MB of the 255 MB is unchanged content re-sent because one small,
volatile file shares its layer. Not changed by this document, and the obvious
next step for rechunk tuning: give the volatile files (rpmdb, dnf history and
logs, ldconfig cache, `release.json`, bytecode caches) a layer of their own or
stop writing them, and keep `/tmp` out of the image. Estimated, not measured:
a non-core release would then cost the metadata layer plus a few MB, and a
monthly-core month ~2-3 GB instead of ~10.

### Time on the wire

Measured 2026-11-01 09:35-10:08 UTC from the development machine's home link,
with `skopeo` 1.24.1 instead of `bootc`, so nothing on the machine changed: copy
the old image into an OCI layout, then the new image into the **same** layout.
skopeo reuses every blob the layout already holds, as bootc reuses layers it
already has, so the second copy fetches exactly the delta. Its bytes on disk
matched the manifests to within the new manifest and config (~97 KB).

```
echo '{"default":[{"type":"insecureAcceptAnything"}]}' > policy.json   # reading only; signatures are not the question
skopeo --policy policy.json copy -q docker://ghcr.io/andrenijman/rime-os@<old> oci:<dir>:old
time skopeo --policy policy.json copy -q docker://ghcr.io/andrenijman/rime-os@<new> oci:<dir>:new
# link reference: one 125 MB blob, one stream
curl -H "Authorization: Bearer $(curl -s 'https://ghcr.io/token?scope=repository:andrenijman/rime-os:pull' | jq -r .token)" \
  -o /dev/null -w '%{speed_download}\n' https://ghcr.io/v2/andrenijman/rime-os/blobs/<digest>
```

| what | bytes | time | rate |
|---|---|---|---|
| link reference: one 125 MB layer, single `curl` stream (3 runs) | 125.5 MB | 18.0 / 11.1 / 11.1 s | 7.0 / 11.3 / 11.3 MB/s |
| fresh download, full rechunked image (`9d1c9ca57499`) | 4.20 GB | 846 s (14.1 min) | 5.0 MB/s |
| **non-core update**, 5 layers (`→ 1e11040aee63`) | 0.255 GB | **79 s** | 3.2 MB/s |
| fresh download, full rechunked image (`39a376d65646`) | 4.22 GB | 853 s (14.2 min) | 4.9 MB/s |
| **core update**, 50 layers (`→ 5ae90c64ba81`, release 2026.11.01) | 1.27 GB | **127 s** | 10.0 MB/s |

On this ~90 Mbit/s link a non-core update downloads in about 80 s and a core
update in about two minutes. At the last 30 days' release count that is ~48 min
of downloading a month at a monthly core cadence (1 × 127 s + 35 × 79 s) and
~55 min at today's (9 × 127 s + 27 × 79 s): the small updates dominate, because
they are many and fetched more slowly per byte. The rate
varied between runs (7-11 MB/s for the same blob), and the full copies ran while
the backtest's own registry reads were in flight, so read the times as
±30 %. Only the **download** is timed. Applying an update (ostree import of the
layers, deployment, the initramfs and bootloader steps) was not measured: doing
that needs a VM, and this measurement was deliberately kept off the machine it
ran on.

## Also changed: the firmware half of `rime update`

`rime update` ran, unconditionally, on every invocation:

```sh
fwupdmgr refresh --force     # re-download the entire LVFS metadata index
fwupdmgr update -y           # full device enumeration + update pass
```

`--force` means "ignore the cache age". fwupd considers its metadata stale after
24 hours, so forcing it re-downloaded tens of MB of signed XML every run. The
update pass then enumerated every device on a machine that, nine runs in ten,
had nothing to install.

Now:

- `fwupdmgr refresh` **without** `--force`, honouring fwupd's own cache window;
- `fwupdmgr get-updates` first, and the update pass only if it reports something;
- `rime update` reads fwupd's exit codes correctly. `fwupdmgr` returns **2** for
  "nothing to do" and **3** for "nothing found", and both are the *normal*
  outcome on a current laptop. The old code took the maximum of every exit code,
  so dropping `--force` alone would have made `rime update` report failure on
  its most common path.

New flags: `rime update --check` (report only, download nothing),
`--skip-firmware`, `--firmware-only`.

## Also changed: `rime update` requires root

`update`, `rollback`, `pin` and `fan restore --local` now refuse to run
unprivileged, before any hardware probe or subprocess:

```
$ rime update --check
rime: 'update' changes the booted system and must run as root.
       try:  sudo rime update --check
       (being in the wheel group is not enough — bootc writes to /ostree and /boot,
        so the command itself has to run with privileges.)
```

Previously they reached `bootc`/`ostree` and failed there with a bare permission
error that never mentioned sudo, and `rime update` then ran its firmware half
anyway, printing a wall of output and possibly exiting 0 having updated
nothing.

The rule covers those verbs and no others. `rime tier`, `status`, `battery`,
`fan`, `game` and `doctor` stay usable unprivileged: Rime Shell's power tab
shells out to `rime tier` as the session user, and mutations go through rimed's
polkit-authorised D-Bus API, which is how an unprivileged desktop is supposed to
change power state. Gating those would break the desktop's power controls to
improve an error message.

## Also changed: the one update that migrates the boot path

`rime update` on a machine still booting GRUB runs the in-place move to
composefs + systemd-boot **instead of** `bootc upgrade` (docs/boot-v2.md,
"Migrating a machine that already exists"). Two facts about its cost, written
down here so that nobody finds them out on a full disk:

* **It downloads nothing.** The migration deploys the digest the machine is
  already running, and the install has to run as a container of that image, so
  the engine copies the image out of bootc's own storage with `bootc image
  copy-to-storage`: local, with no registry round trip. It deletes that copy as
  soon as the install succeeds.
* **It roughly doubles the image's footprint on disk, and leaves it that way.**
  The ostree repo and deployment stay, because they are the recovery path, and
  `/composefs` is a second copy of the same content. The migration never deletes
  the old copy: a machine that can still boot GRUB cannot be bricked by this
  change. Reclaiming the space is a later, separate decision, and until somebody
  takes it a migrated Rime machine carries about 15 GB it did not carry before.

That is a disk cost, so it does not move the download numbers above; on katana,
whose `/var` is tight, it is the number that matters.

## CI build time: what was measured, and what helped

Profiled rather than guessed (run 30775672845):

| step | base | daily |
|------|------|-------|
| build | 21.9 min | 5.1 min |
| **push** | **12.9 min** | **14.3 min** |
| disk cleanup | 2.1 min | 1.6 min |

Pushes dominate, and they are bandwidth-bound (~14 MB/s to GHCR), not CPU-bound.
Counting blob operations found the waste: every image was uploaded **twice**,
once as `:<tier>-<sha>` and again as the friendly tag, 166 blobs and then 166
more, with zero reused.

**What helped**

- *Push once, then tag with a registry-to-registry copy.* A `docker://` →
  `docker://` copy knows its blob digests up front, so it skips every layer and
  writes only a manifest. Measured: base push 12.9 → **6.2 min**.
- *Stop pre-emptively cleaning the runner disk.* The step was written when
  runners had ~14 GB free. They now have 145 GB with **88 GB free before
  cleaning**, so it was reclaiming 31 GB nobody needed at 4.2 min × 7 jobs. It
  now only sweeps below a threshold.

**What did not help, and why (recorded so nobody retries it)**

Consolidating the tiers into one repository, in the hope the registry would skip
inherited layers. It does not, and no client-side flag changes that:

    push core (zstd:chunked) ............. 99 blobs copied,  0 skipped
    push base into the SAME repo ........ 159 blobs copied,  0 skipped
    push the IDENTICAL core ref again .... 99 blobs copied,  0 skipped
    skopeo instead of podman ............. 159 blobs copied,  0 skipped
    no --compression-format at all ....... 159 blobs copied,  0 skipped

Compressing out of `containers-storage` only produces the blob digest *after*
compression, so there is nothing to ask the registry about first.

**Since 2026-12-16 that is done in two steps** (`files/scripts/push-image`).
podman compresses into a local OCI layout, with the same binary and the same
`zstd:chunked`. skopeo then copies the layout with `--preserve-digests`, so it
knows every digest before sending, and it skips the blobs the registry already
holds. Measured on run 49681996061:

| | compress | upload |
|---|---:|---:|
| base | 254 s | 22 s (core's 125 layers skipped) |
| the image | 215 s | 99 s (7 new layers) |

Before, the base push took 5.0-21.0 min. The compression is the part that
remains: the runner's podman (4.9) still compresses every layer before it knows
the layer's digest.

When there were three editions, building the flavors inside the base job was
also considered (it would have removed one 5 GB upload and three downloads) and
rejected: each flavor would have built its own base, so the three editions could
no longer be proven to sit on one identical, verified base image. That guarantee
was worth more than the minutes.
