# Updates and release on NixOS (design)

Status: **design; the release side is built** (§18 lists where the code differs, and why). This is the D6 design document the NixOS pivot plan asks for before any code: the
release manifest, the binary cache, the `rime update` client, channels, batching, failure messages and the tests that
prove each part. It is written to be implemented in Rust inside the existing `rimed/` workspace, reusing the bootc
client's trust code wherever the wire format allows. A review step critiques it before the first PR.

Facts marked **(checked)** were read in this repository at `c18800d15` or measured with Nix 2.35.4 while writing.
Facts marked **(not verified)** were not, and each one has a test or a handover item below.

Contents:

1. [What this rests on](#1-what-this-rests-on)
2. [Objects and where they live](#2-objects-and-where-they-live)
3. [The release manifest](#3-the-release-manifest)
4. [The channel document](#4-the-channel-document)
5. [Signing and what `rime trust --gate` verifies](#5-signing-and-what-rime-trust---gate-verifies)
6. [The binary cache](#6-the-binary-cache)
7. [The release workflow](#7-the-release-workflow-nix-releaseyml)
8. [The client: `rime update` on NixOS](#8-the-client-rime-update-on-nixos)
9. [Boot or switch](#9-boot-or-switch)
10. [Live updates: the NixOS equivalent of the sysext engine](#10-live-updates-the-nixos-equivalent-of-the-sysext-engine)
11. [Rollback, pin, garbage collection, disk headroom](#11-rollback-pin-garbage-collection-disk-headroom)
12. [Channels and pinning](#12-channels-and-pinning)
13. [Mass rebuilds and security backports](#13-mass-rebuilds-and-security-backports)
14. [Failure modes and what the user reads](#14-failure-modes-and-what-the-user-reads)
15. [Tests](#15-tests)
16. [Code layout in `rimed/`](#16-code-layout-in-rimed)
17. [Handover and open items](#17-handover-and-open-items)
18. [As built: the release side](#18-as-built-the-release-side-d6-release)

---

## 1. What this rests on

These are the decisions this document implements. They are restated here so the document stands on its own.

- **Two pipelines, one ID sequence.** bootc keeps shipping from `build-image.yml` until its sunset. NixOS releases come
  from a separate `nix-release.yml` on `main`, with its own tags, concurrency group, path filter and signer identity.
  Sharing `build-image.yml` would collide: it pushes `daily-<sha>` for the same commit, has one global concurrency
  group, and its path filter (`files/**`, `rimed/**`, `.github/**`) would turn Nix-only work into bootc releases.
  Both pipelines use `files/scripts/next-release-id`, so release IDs stay one `YYYY.MM.DD[.N]` sequence.
- **A signed release manifest.** Published as an OCI artifact in GHCR, signed with cosign keyless under the
  `nix-release.yml@refs/heads/main` identity, verified on the machine by the existing `verify.rs` path (skopeo and
  openssl against the pinned Fulcio root, no transparency log, as today). It lists every closure path with its
  narHash, and it carries the class 2 package catalogue and the rime-shell commit.
- **Rime's cache holds only what Rime builds; cache.nixos.org serves the rest (decision of 2026-11-01, §18).** The
  production cache is `https://cache.rimeos.com`: signed narinfos on GitHub Pages of `AndreNijman/rime-cache`, NARs as
  release assets of the same repository. Clients use two substituters, Rime's and cache.nixos.org, and trust exactly
  the keys the verified manifest announces for each. The narinfo signing key and the `rime-cache` write token live
  only in GitHub-hosted job secrets; the self-hosted build host builds, and never holds a key or a write credential.
  *Superseded design:* an R2 bucket holding the full closure as the only source clients use. The release workflow
  no longer offers it (2026-12-14: no R2 bucket, secret or `RIME_NIX_CACHE_BACKEND` variable was ever configured, and
  the per-variant matrix stages for the GitHub backend only). Where the sections below say "R2", read §18 for what
  the GitHub backend does instead.
- **The rime-shell input moves automatically.** The release job resolves rime-shell `main` at build time and records
  the commit in the manifest, as `build-image.yml` does for the bootc image.
- **Mass rebuilds are batched; security fixes are not.** A whole-system rebuild (a `stdenv` change, about 4 GB to
  download) ships at most once every 4 weeks unless it carries a security fix. Security fixes ship as backport
  overrides within the response times (critical within 72 hours, high within 7 days). When no backport is possible,
  the mass rebuild ships early.
- **The boot/switch rule.** `boot` whenever the kernel, a kernel module, NVIDIA userspace or the initrd changes (a live
  switch of NVIDIA userspace under a loaded module reproduces the `NVRM: API mismatch` crash fixed for bootc in
  rime-os #113). `switch` otherwise, and never in a way that restarts greetd or the user's session.
- **v1 boot chain.** Fedora's shim, Fedora's GRUB, a MOK-signed kernel. Menu entries are written by a Rime
  `boot.loader.external` hook that never runs `bootctl`, `grub-install` or `efibootmgr`. There is no automatic
  rollback in v1: the user picks an older generation in the GRUB menu.
- **Update gates for dogfooding (P4):**
  - bytes per machine over a rolling 30 days are at most the bootc figure at the same cadence;
  - security fixes ship within the response times, whatever the batch schedule;
  - a shell-only update downloads 50 MB or less;
  - a median update takes no longer, wall-clock, than the bootc update of the same class on the same link (download
    plus apply, to "ready to restart" or "applied live");
  - a shell-only release applies without a restart, with the session-aware lock and the Gaming Mode rules from
    rime-os #109 intact.
- **The end-to-end gates for D6:** a VM update refuses a tampered narHash, an unsigned manifest and a wrong identity;
  rollback works after a refused update; the live shell update above.

Measured numbers this design has to live with (Rime-like closure on nixos-unstable `1c89083`): whole closure 1,606
paths, 4.60 GB download; an update with no toolchain rebuild 0.80 GB; a whole-system rebuild 4.02 GB; a one-line
rime-shell change 12 paths, 0.012 GB.

---

## 2. Objects and where they live

| Object | Where | Mutable? | Signed by | Read by |
|---|---|---|---|---|
| Release manifest | GHCR `ghcr.io/andrenijman/rime-os:nix-<os-sha>-<shell-sha>` | never moved once pushed | `nix-release.yml@refs/heads/main` | the client, the installer, the bridge, rimeos.com |
| Channel document | GHCR `ghcr.io/andrenijman/rime-os:nix-channels` | yes, every release, promotion, halt and daily refresh | `nix-release.yml@refs/heads/main` | the client |
| Narinfos (Rime-built paths) | `AndreNijman/rime-cache` branch `main`, GitHub Pages at `https://cache.rimeos.com` | append-only, never force-pushed | narinfo key `rime-cache-1` | Nix on the client |
| NARs (Rime-built paths) | release assets of `AndreNijman/rime-cache`, one release per Rime release ID | append-only | (bound by the narinfo's signed NarHash) | Nix on the client, via the narinfo's absolute `URL:` |
| Every other store path | `https://cache.nixos.org` | not Rime's | `cache.nixos.org-1` | Nix on the client |
| Closure SBOM attestation | GHCR `.att` for the manifest digest | no | `nix-release.yml` | the client (`provenance=warn`) |

**Tag namespace.** Every Nix object's tag starts with `nix-`. bootc never writes a `nix-` tag and the Nix pipeline never
writes anything else. `build-image.yml`'s tag promotion moves a fixed list of tags (`FLAVORS`, the `platform-*` tags,
`rechunk-plan`, `edge`), so the two cannot collide. Both live in the existing `rime-os` package, so no new package
permissions are needed and rimeos.com's sync reads one repository.

**Why `nix-<os-sha>-<shell-sha>` and not `nix-<sha>`.** The plan names the namespace `nix-<sha>`. Because the release
job moves the rime-shell input itself (A15), the rime-os commit alone does not determine a toplevel: the same rime-os
commit with a newer rime-shell is a different release. The nixpkgs pin is in rime-os's `flake.lock`, so the pair
(rime-os commit, rime-shell commit) determines the toplevel, provided every other build input is in rime-os too. The
one candidate that might not be is the kernel's detached MOK signature (D7): it must be committed to rime-os, as
`kernel/kernel.pin` is, and not fed to the build as a workflow artifact, or the pair stops identifying a release.
Both are full 40-character hashes; the tag is 85
characters, under the registry's 128. A tag that already exists is never overwritten: if the pair was released before,
the job publishes nothing new (the channel document may still be refreshed). This is the Nix form of
`next-release-id`'s "the same OS revision and the same Shell revision is not a new release" rule.

**Release IDs.** `next-release-id` keeps its rules and arguments. Its `published-*` inputs become the newest of two
candidates: bootc's `:daily` labels and the release named by the Nix channel document's `edge` entry. The publish job
reads both again immediately before it pushes, and bumps `.N` if bootc published the same ID in the meantime. The two
pipelines do not share a concurrency group, so this re-read is the only guard; the rimeos.com chain test catches a
duplicate if it slips through (residual risk, §17).
A reissue (this source is the newest candidate's) is still counted on past the OTHER candidate when that one holds
the same ID or a newer one: bootc names its release from its own `:daily` only, so after a Nix-only release X the
next bootc release is also X, and the Nix release of that source becomes X.2 instead of being refused as "not newer"
(runs 42907767160, 43794108179, 44216463487). On such a day bootc and Nix name the same source differently.

---

## 3. The release manifest

### 3.1 Format

One JSON document, UTF-8, keys sorted, no insignificant whitespace, so a rebuild of the same inputs produces the same
bytes. Media type `application/vnd.rimeos.nix-release.v1+json`.

```json
{
  "schema": 1,
  "kind": "rime-nixos-release",
  "release": "2026.12.03",
  "issued": 1796260000,
  "previous": "2026.11.26",
  "system": "x86_64-linux",
  "store_dir": "/nix/store",
  "source": {
    "rime_os": "<40 hex>",
    "rime_shell": "<40 hex>",
    "nixpkgs": "<40 hex>"
  },
  "cache": {
    "url_hint": "https://cache.rimeos.com",
    "keys": ["rime-cache-1:<base64 ed25519 public key>"]
  },
  "variants": {
    "plain": {
      "toplevel": 812,
      "boot": { "kernel": 640, "initrd": 641, "kernel_modules": 642, "kernel_params": ["…"] },
      "components": { "kernel": [640, 642], "nvidia": [700, 701], "shell": [903], "rime-daemon": [904] }
    },
    "luks": { "toplevel": 813, "boot": { "…": "…" }, "components": { "…": "…" } }
  },
  "catalogue": [
    { "name": "helium", "version": "0.9.1", "out": 455, "class": 2 }
  ],
  "paths": [
    { "path": "/nix/store/<hash>-<name>", "nar_hash": "sha256-<base64>", "nar_size": 279592,
      "file_size": 76019, "references": [12, 40] }
  ],
  "batch": { "mass_rebuild": false, "nixpkgs_moved": true, "security": ["CVE-2026-0000"] },
  "delta": { "from": "2026.11.26", "variant": "plain", "paths": 112, "file_size": 860000000 }
}
```

- **`paths`** is one table for every variant and the catalogue, sorted by path. Every other field names a path by its
  index into this table (`toplevel`, `boot.*`, `components.*`, `catalogue[].out`, `references`). Indices keep the
  document small (about 1,700 entries at roughly 150 bytes each, a few hundred KB) and make closure checks plain
  integer work.
- **`nar_hash`** is the SRI form Nix 2.35 prints (`sha256-<base64>`, **(checked)**: `nix path-info --json --json-format 1
  --store https://cache.nixos.org` prints exactly this). The client also accepts the older `sha256:<nix32>` form when
  it reads Nix's own output and normalises both before comparing.
- **`file_size`** is the compressed NAR size in the cache that serves the path (narinfo `FileSize`, `downloadSize` in Nix's JSON). It is what a
  machine downloads, so the client can say how big an update is from the manifest alone.
- **`variants`.** The installer ships two generic toplevels, `plain` and `luks`; everything per-machine comes from the
  host layer (`/var/lib/rime/host.toml`). The machine picks its variant from `host.toml`'s `variant` key. A variant
  missing from the manifest is a refusal, not a fallback to another variant.
  **As built (wave 3, 2026-11-02):** D9 made one generic toplevel for plain and LUKS, so the base is `plain`, and a
  release publishes one variant per set of offered features (`nix/release/variants.nix`): `plain`, `plain-gaming`,
  `plain-virtualization`, `plain-gaming-virtualization`, each the generic system with exactly those features forced
  on or off. The client picks among them from its switch files (§11.6). A missing BASE is still a refusal; a missing
  feature variant falls back to the largest built subset, said by name (§11.6).
- **`boot`** is copied by CI from the toplevel's bootspec (`boot.json`, `org.nixos.bootspec.v1`: kernel, initrd,
  kernelParams) plus the `kernel-modules` link. The client uses it for `--check` and `--plan`, and after realising the
  closure it re-reads the real `boot.json` and refuses if the two disagree.
- **`components`** maps the live engine's component slugs (`rimed_core::live::Component::slug()`: `shell`,
  `rime-tools`, `rime-daemon`, `rime-services`, `compositor`, `shell-runtime`, `systemd`, `libraries`, `nvidia`,
  `kernel`, `firmware-files`, `bootloader`, …) to the store paths that make up each one. CI computes it with the same
  Rust classifier the client links (`rimed-core`), so there is one rule set, not two.
- **`catalogue`** is the class 2 catalogue (leaf apps that `rime install` adds to the `rime-apps` profile). Class 1
  packages (steam, gamescope, gamemode, the virtualization set) are in the toplevel and are not listed here.
  **As built (wave 3):** `rime-release-plan` lists one build for every buildable `kind = "nix"` entry of
  `nix/catalogue/catalogue.nix`, from the plain system's package set (`system.build.rimeCatalogue`, 13 apps today);
  the release workflow builds `.#rime-release-catalogue` and passes each to `closure --catalogue-out`, so the apps'
  closures are signed and published with the release (`manifest` refuses a plan app missing from closure.json).
  `checks.release-plan` fails when a buildable entry has no build, or an unbuilt one gives no `pending` reason; this
  closes the latent defect where the plan emitted `catalogue = [ ]`. `rime update` saves the signed manifest per
  release and writes `catalogue-outs.json`; `rime install <app>` then fetches the app's closure from that saved
  manifest through the same bind-then-copy path as the OS (§8.5), never `nix-store --realise` from whatever
  substituters are configured.
- **`batch`** says what kind of release this is, for the user-facing size message (§8.4) and the release page.
- **`delta`** is the download a machine on `previous` makes, computed by CI for the `plain` variant. It feeds the
  release byte log (the P4 30-day gate) and the release page. It is informational; the client computes its own.
  On the GitHub backend it also carries the release's zstd deltas (docs/nixos/delta.md §7): `delta_size` (the bytes
  a machine on `from` downloads when every delta is used; 0 when the release gives `plain` no new path) and `files`, one entry per changed path: `path` (an index),
  `base` (the path in `from` it is rebuilt from) with `base_nar_hash`/`base_nar_size`, `file` (`<tag>/<nix32>.delta`
  under the client's own `rime.update.deltas.url`, never a URL from the manifest), `file_hash`, `file_size` and
  `window_log`. The manifest's signature covers every one, so a delta file, its base and the NAR it rebuilds are all
  bound before `rime update` downloads a byte; any mismatch fetches that path whole.
- **`notes`** (optional) is what this release and up to 29 before it changed, in the words of rimeos.com's release
  pages: `{ "schema": 1, "releases": [ { "id", "title", "date", "maintenance", "summary", "changes": [ { "area",
  "kind", "title", "summary" } ] } ] }`, newest first. `publish --notes-site` writes this release's entry from the
  `## Release note` of each pull request merged since the channel's release, and the earlier ones from the site or the
  previous manifest. The site's page for a release is built after the release, so the manifest is the first place its
  notes exist. A part that cannot be read is left out; notes never stop a release. Inside the signature, and nothing
  is decided by it. `rime update --check` as root (the checker) and `rime update` keep it at
  `/var/lib/rime/release-notes.json`, which Rime Shell's "What's in this update" reads, so it opens without a network.
- **`cache.url_hint`** is informational. The client reads its cache URL from its own configuration, never from the
  manifest (§8.1).
- **`cache.keys`** are the narinfo public keys valid for this release (§6.4).

### 3.2 Validation (before anything is downloaded)

`rimed_core::nixrel::Manifest::validate` is a pure function, tested on fixtures. A manifest is refused when any of these
fails:

- `schema` is 1 (a higher major is refused with "this release needs a newer `rime`"; unknown fields in schema 1 are
  ignored, so additions do not need a new major);
- `kind` is `rime-nixos-release`, `system` is the one the client was compiled for (every published release is `x86_64-linux`), `store_dir` is `/nix/store`;
- `release` parses as a release ID;
- every `path` is a syntactically valid store path under `/nix/store`, and no path appears twice;
- every index is in range;
- the closure of each variant's `toplevel`, walked through `references`, contains that variant's `boot` and
  `components` paths, and every reference is itself in the table (the table is closed). The same holds for every
  `catalogue[].out`, because the catalogue pass downloads through the same bind (§8.5);
- every `nar_hash` parses, every size is positive;
- `cache.keys` is not empty and every entry is `<name>:<base64 of 32 bytes>`. A verified manifest's keys are the only
  narinfo keys trusted for its download (§6.4), so an empty list would make every download fail late instead of here.

### 3.3 Publication

The release job assembles an OCI image manifest with one layer by hand, exactly as `promote-channel.yml` does for the
rollout document **(checked)**: an empty config (`application/vnd.oci.empty.v1+json`), `artifactType` and the layer
media type set to `application/vnd.rimeos.nix-release.v1+json`, written to a `dir:` layout and pushed with
`skopeo copy dir:… docker://…`. (As built, the config is `application/vnd.oci.image.config.v1+json`, not the empty
config: skopeo refuses to inspect the latter, §18.) The manifest also carries annotations rimeos.com's sync reads:
`org.rimeos.release.id`, `org.opencontainers.image.revision` (rime-os), `org.rimeos.rime-shell.ref` and
`org.rimeos.product=nixos`. Then `cosign sign --yes "$IMAGE@$digest"`.

Order is fixed: every store path is in its cache (Rime's or, GitHub backend, cache.nixos.org) and verified from the public URL (§7) **before** the manifest is pushed, and
the manifest is signed **before** the channel document names it. A machine can therefore never see a release whose
paths are not downloadable.

---

## 4. The channel document

The channel document says which release each channel offers, to what share of machines, and whether it is halted. It
is the existing rollout document, reused:

- same struct, `rimed_core::channel::RolloutDoc` (`schema`, `serial`, `issued`, `expires`, `repository`, `channels[]`),
  with one optional field added to `RolloutEntry`: `release` (the release ID, for display). serde's defaults keep it
  compatible.
- each entry's `digest` is the **release manifest's digest**, not an image digest;
- same decision function, `rimed_core::channel::decide_rollout`: FNV-1a bucket of `/etc/machine-id`, `percent`,
  `halt`, `expires`, `MAX_DOCUMENT_AGE` (30 days whatever the document says), `MAX_CLOCK_SKEW` (1 hour), and the
  replay rule (a lower `serial` than this machine has accepted is ignored);
- different tag (`nix-channels`), media type (`application/vnd.rimeos.nix-channels.v1+json`) and signer
  (`nix-release.yml`). A bootc rollout document served under the Nix tag is refused by media type and by signer.
- **its own accepted-serial file**, `/var/lib/rime/nix/channels.json` (same shape as `CachedRollout`), never bootc's
  `/var/lib/rime/channel/rollout.json`. The two documents have independent serials; sharing the file would make the
  first Nix document after a bridge look like a replay of a higher bootc serial. `rime channel status` and
  `rime channel rollout --offline` read this file on NixOS. Only a document that **verified** is ever written to it:
  a document read under `--allow-unverified` is used for that one run and not cached, because an unverified document
  with a huge `serial` would otherwise make every genuine document after it a "replay" (a permanent freeze).
- **`target_digest`.** On bootc, `decide_rollout` checks the entry's digest against the resolved channel tag, which
  is what catches a stale entry. On NixOS the entry's digest *is* the target, so the client passes that digest
  through and the check is trivially true. Staleness is covered by `expires`, `MAX_DOCUMENT_AGE` and the serial
  instead.

**Doing without a fallback.** On bootc the rollout document is advisory: when it cannot be read, the update still
follows the channel tag (`rollout_hold` takes the update on any failure to measure). On NixOS the document is the
**only** pointer to a release, so the reader fails closed: no verified, unexpired document means no OS step (F2-F6),
while the Flatpak, catalogue and firmware passes still run.

**Refresh and freeze.** The document is re-signed with `serial + 1` and a 14-day `expires` on every release, every
promotion or halt, and by a **daily** scheduled refresh even when nothing was released. Daily rather than weekly
because this repository has measured GitHub dropping scheduled runs for hours at a time: with a 14-day expiry, 13
consecutive missed refreshes still leave every machine updating. The cost is the freeze window: someone who controls
what GHCR serves can keep offering an old, still-valid document for up to 14 days (never past `MAX_DOCUMENT_AGE`).
That freeze is made **visible** instead of silent: when the document's `issued` is more than 3 days old, `rime update`,
`rime update --check` and `rime trust --gate` print `rime: the newest release information this machine can get is <n>
days old.` Every publish and refresh self-check (§5.6) also fails loudly when the live document has less than 7 days
left, so a broken refresh is noticed by people before machines see F5.

**Fix forward, never promote backward.** The client never installs a release older than the one installed (§8.2
step 6), so `promote` refuses to point a channel at a release older than the one the channel offers now (it checks
the release IDs of both manifests). A bad release is withdrawn by halting the channel and publishing a new release
that reverts the change; the halt stops machines that have not taken it yet, and the new release moves the rest. This
also matches what NixOS state migrations need: a generation that ran newer code may have changed state an older one
does not understand (the same reason bootc's channel move toward `stable` warns about `/etc` and `/var`).

This answers the plan's open question about where channel manifests live: in GHCR, next to the release manifests, on
the transport and verifier the client already has.

---

## 5. Signing and what `rime trust --gate` verifies

### 5.1 Identity

A new constant in `rimed/rime/src/trust.rs`:

```rust
const NIX_SIGNER: &str =
    "https://github.com/AndreNijman/rime-os/.github/workflows/nix-release.yml@refs/heads/main";
```

with an image-owned override file in the same style as `expected-signer` (one identity per line), set on NixOS from the
module option `rime.trust.nixSigners`. `EXPECTED_SIGNER` and `RENAMED_SIGNER` stay as they are and keep naming
`build-image.yml`. Nix objects are verified against `nix_expectations(roots)` (the `NIX_SIGNER` set and
`EXPECTED_ISSUER`); a manifest signed by `build-image.yml`, by `promote-channel.yml` or by a fork's workflow is refused.

The bootc readiness release (rime-os PR #137, draft) does **not** ship `NIX_SIGNER` or the `rime-cache-1` key. Nothing on
the bootc side verifies a Nix channel document or a closure through `rime trust`: the only Nix object a bootc machine
handles is the bridge payload, and the bridge checks that itself (`manifest.json.sig`, ed25519 over the exact bytes of
`manifest.json`) against the one key in the image's `/usr/share/rime-os/trust/nixos-bridge-payload.pub`, a dedicated
release key (`rime-bridge-payload-1`) made in the release environment. Until a bootc release ships that file, every
`rime migrate start` refuses `payload-key-missing` (see `docs/nixos/bridge.md`). `NIX_SIGNER` and `rime-cache-1` are
first read on the NixOS side, after the move.

### 5.2 Verification chain

For both objects, in this order and no other (the order `channel.rs::fetch_rollout` already uses):

1. resolve the tag to a digest (`verify::resolve`);
2. `verify::verify_signature_as(roots, repo, digest, &nix_expectations(roots))`: the `.sig` tag for that digest, the
   simple-signing payload bound to that digest and repository (`simple_signing_binds`), the certificate chained to the
   pinned Fulcio root, the SAN equal to an expected identity, the issuer equal to GitHub Actions'. The transparency
   log is not checked, as on bootc;
3. read the layer **by that digest** (`verify::artifact_layer_at`, which refuses if the tag moved between resolving and
   reading, and checks the blob against the layer digest);
4. parse, then validate (§3.2).

The release manifest is fetched by digest, because the channel document names it by digest. `verify::fetch` today
copies `docker://{repo}:{tag}`; it gains a by-digest form (`docker://{repo}@{digest}`), and `artifact_layer_at` is
reused unchanged on top of it.

### 5.3 Enforcement

The existing matrix applies unchanged: `signature=enforce`, `provenance=warn` by default, `/etc/rime/trust.conf`
overrides, `--allow-unverified` as the one-off escape, not shared with `--force`. On NixOS a manifest that does not
verify also means its narHashes are unverified. So with `--allow-unverified`, the client trusts only the narinfo keys
compiled into the system (§6.4), never keys the unverified manifest announces, and it never writes an unverified
channel document's serial (§4).

**What the signature does and does not give.** A cosign simple-signing signature carries no trustworthy time (the
transparency log is not checked, and verify.rs verifies at the leaf's own `notBefore`, its `-attime` rule). Every
release manifest Rime ever signed therefore verifies forever. Freshness comes only from the channel document's
`issued`, `expires` and `serial`, and protection from an old-but-valid manifest comes only from the channel document
naming it and from the downgrade check (§8.2 step 6). Any job in `nix-release.yml` on `main` that holds
`id-token: write` can produce a signature the client accepts; the Fulcio certificate does not name the job or the
environment. That is why every such job is treated as a signer in §7.

`verify::refusal` hardcodes "the image it would deploy" and "a cosign signature for every image". It takes the noun as a
parameter instead of being copied: "the release it would install" / "every release". The sentence "could not be
verified — which is not the same as failing to verify" stays.

### 5.4 Provenance

The `.att` attestation is an SPDX SBOM of the closure, attested with `cosign attest` over the manifest digest. SPDX is
chosen so `intoto_binds` (which requires an `spdx` predicate type) is reused unchanged. The generator (sbomnix or
another) is chosen in the SBOM PR before public release; until then `.att` is absent and the client prints the same
warning bootc machines print today ("provenance could not be established").

### 5.5 What `rime trust` says on NixOS

- `rime trust --gate` answers for **the release this machine would install next**: fetch the channel document, decide
  the target, fetch the manifest, verify both, print the same block bootc prints (signature verified, "the
  transparency log was not checked", provenance, enforcement), and answer `yes` or `no`. It does not download store
  paths, and like `rime update --check` it writes nothing (not even the accepted serial).
- `rime trust` (no gate) answers for **what is running**. At install time the client saves the manifest, the signed
  payload, the certificate and the signature under `/var/lib/rime/nix/releases/<release>/`. The report re-verifies that
  saved signature offline with openssl against the pinned root, and checks that `/run/current-system` and
  `/run/booted-system` are toplevels the saved manifest lists. No network is needed, so the readout works without a
  password and without a connection, like `rime channel status`.

### 5.6 cosign version

Plan open question 12 asks whether cosign v3's bundle format still writes the `.sig` tag `verify_signature_as` reads
(not verified). The workflow therefore pins cosign v2.5.2 through `sigstore/cosign-installer` (`cosign-release:`), and
every publish runs a **self-check** after signing: the `rime-nix-release verify` tool (§16), built from the same commit,
verifies the just-pushed object with the client's own code. If a cosign upgrade ever changes the format, the release
fails before any machine sees it, instead of every machine refusing it.

---

## 6. The binary cache

> **As built (2026-11-01): the production backend is GitHub (Pages + release assets), and it holds only Rime-built
> paths.** §18.1 is what the code does. §6.1 to §6.4 below describe the S3/R2 design it replaced. The release
> workflow cannot select it (2026-12-14); `rime-nix-release publish --backend s3` remains in the tool, exercised only
> by `checks.release-standin`.

### 6.1 Layout (S3, superseded)

A standard Nix HTTP binary cache in one R2 bucket:

- `nix-cache-info`: `StoreDir: /nix/store`, `WantMassQuery: 1`, `Priority: 30`;
- `<hash>.narinfo` for every path of every published release;
- `nar/<filehash>.nar.zst`, zstd-compressed (the compression level is chosen by measurement in the fill PR; the size
  probe used zstd -19).

Clients read it anonymously over HTTPS at `https://cache.rimeos.com`, a custom domain on the existing rimeos.com
Cloudflare zone (no DNS record exists today; handover). r2.dev URLs are not used. Writes go through R2's S3 API
(`s3://rime-cache?endpoint=<account>.r2.cloudflarestorage.com&region=auto`) from the hosted publish job only.

**Edge caching.** A custom domain puts the bucket behind Cloudflare's edge cache. `nar/*` objects are named by their
content hash and may be cached for as long as the edge likes. `*.narinfo` and `nix-cache-info` must **not** be edge
cached (a cache rule: bypass, or a TTL of at most 60 s): narinfos are rewritten when `nix store sign` adds a signature
and during key rotation, and a stale narinfo at the edge would both keep a dropped key's signatures in front of
clients and make the publish job's "verify from the public side" check (§6.3) read old data and pass. The rule is part
of the handover item, and `fill-and-publish` (§15.2) re-signs a narinfo and checks the next read sees it.

R2 holds **the full closure**: cache.nixos.org paths and Rime's own builds alike. Reasons: clients depend on one host
Rime controls; nothing depends on cache.nixos.org's retention; and a later delta transport (G2, §17) can cover every
path, not just Rime's.

### 6.2 What clients are allowed to do (GitHub backend: two substituters, §18)

The NixOS module sets, for the system Nix:

```nix
nix.settings = {
  # GitHub backend (§18): Rime's cache first (Priority 50 in its nix-cache-info), then cache.nixos.org (Priority 40,
  # so Nix asks cache.nixos.org first for paths both could serve; only Rime's own paths are on cache.rimeos.com).
  substituters = lib.mkForce [ "https://cache.rimeos.com" "https://cache.nixos.org" ];
  trusted-public-keys = lib.mkForce [
    "rime-cache-1:LXocssi9/mdVEgEUlO+thxyiumct4b+HfqW2nIFmX1k="
    "cache.nixos.org-1:6NCHdD59X431o0gWypbMrAURkbJ16ZPMQFGspcDShjY="
  ];
  require-sigs = true;
  fallback = false;          # a missing path is a refusal, never a local build
  max-jobs = 0;              # nothing is built on a user machine
  builders = "";
  trusted-users = [ "root" ];
  min-free = 0;              # no automatic GC in the middle of an update download (§8.5)
};
nix.gc.automatic = false;    # rime owns GC (§11)
nix.optimise.automatic = false;
```

`fallback = false`, `max-jobs = 0` and `builders = ""` together mean a path missing from the cache can never become a
45-minute kernel or NVIDIA build on a laptop. `rime update` passes these settings again on every Nix call it makes
(`--option …`), so a hand-edited `nix.conf` cannot change what the update path does. It runs as root against the
local store directly (`--store local`), not through `nix-daemon`, so the `--option` values are the ones enforced and
not the daemon's `nix.conf`.

### 6.3 How CI filled it (S3, superseded; the GitHub fill is in §18)

1. **Build (self-hosted, isolated, no secrets).** The build job builds both variant toplevels and the catalogue, runs
   the flake checks including the update VM tests (§15), and writes `closure.json`: every path with narHash and
   references. For each path it asks cache.nixos.org whether the path is there (`nix path-info --store
   https://cache.nixos.org`). Paths that are not (Rime's own builds: the kernel and modules, NVIDIA, steam-unwrapped,
   rimed, rime-shell, the Hyprland rebuild, about 0.71 GB compressed in the probe) are exported with `nix copy --to
   file://$out?compression=zstd` (as built: `nix-store --export` and a local import, §18) and handed to the publish job as a workflow artifact. The build job holds only
   `GITHUB_TOKEN` with `contents: read`; no `id-token`, no environment secrets.
   - **Substitute, never rebuild, what is already published.** The build host's substituters are cache.nixos.org and
     `https://cache.rimeos.com` (trusting `rime-cache-*`), set by the Nix install before anything builds. On the
     GitHub backend Rime's cache keeps its own priority (50, behind cache.nixos.org's 40), the order a machine uses: it
     is asked only about paths upstream lacks. Asked first, GitHub Pages answered about 5,500 of one build's narinfo
     lookups with HTTP 429, and a lookup that fails is a build. `fallback = false`, `download-attempts = 12` and a
     `curl` of `nix-cache-info` before the build keep an outage or a burst from becoming hours of rebuilding. The
     cache is append-only, so a path it already holds has one narHash forever; if the build host rebuilt it
     non-reproducibly instead, `closure.json` would carry a second narHash and the publish job refuses the release
     (`published already with another content`).
   - **Ask Pages only about what it holds** (`nix/release/cache_gate.py`). The build host's Nix trusts Rime's cache
     through a gate on `http://127.0.0.1:37515` (`RIME_CACHE_GATE`), not `https://cache.rimeos.com` directly. The gate
     lists the root of the rime-cache repository's `main` branch once (a blobless, shallow git clone of github.com,
     never a request to Pages), which is exactly what Pages serves. It answers a narinfo the cache does not hold with
     404 itself, and redirects everything else (a held narinfo, a NAR) to the cache, so Nix still reads every Rime
     narinfo from Pages and checks its signature. Why: on 2026-11-19 GitHub Pages answered HTTP 503 instead of 404
     for paths the cache does not hold (new outputs the build must make), for up to an hour per URL, and run
     44472232881 failed three times on it. Every one of the 55 narinfos that got a 503 was a path the cache does not
     hold, and every path the build took from the cache was in the index. The index decides "substitute or build",
     so it fails closed: a failed listing, or one with no `nix-cache-info` or no narinfo, stops the build.
     In 70 of the 72 jobs of runs 50376067131 and 50399926020 that started a gate, `cache_gate.py ensure` (which
     asks once a second) saw it answer 1.06 to 2.12 s after the step began. In the other two, one build leg each,
     `ensure` killed the gate at its 300 s deadline, still running and with an empty log: a git command of the
     listing's first try never returned (a failed try prints its retry), nothing bounded it, and that release failed.
     Every git command (all four of a try: the clone, `ls-tree`, the lazy `nix-cache-info` read and `rev-parse`) now
     has a 30 s limit, its whole process group killed on time-out (git's https helper included), git's own low-speed
     abort (under 1000 B/s for 15 s) and `GIT_TERMINAL_PROMPT=0`. A stall is a failed try that the listing's backoff
     asks again, and the listing as a whole (four tries at most) gives up within 240 s, inside `ensure`'s 300 s: a
     command is given at most what is left of the 240 s. The gate prints what it lists before listing and how long
     the listing took, and `ensure` copies what the gate printed into the job's log. A gate that exited before
     answering is started again, three starts at most, and only while 40 s of the 300 s remain; a repository that is
     not a binary cache (the gate's exit status 3) is not started again. A gate `ensure` stops (it did not answer in
     time, or something else answers) gets SIGTERM, kills the git groups it started and exits; SIGKILL follows after
     5 s. When `ensure` refuses, it says what became of each start (exit status, or stopped while still running), why
     no further start was made, and quotes the gate's log. Against a listener that accepts and never answers, each try
     ended at 15 s on the low-speed abort, each start gave up after 96 s with status 1, and `ensure` refused at 291 s
     after three starts with no git process left (before the 240 s budget and the 40 s floor). The 30 s kill is
     tested against real git with the limit lowered to 2 s (under the low-speed abort), and the stop of a gate's git
     groups against a real gate process whose git is a shell and its child.
   - **Ask again on a busy cache, never build instead.** Every `nix build` and `nix-store --realise` in a job whose Nix
     trusts the gate runs under `cache_gate.py retry --ensure --`. Before each try it makes sure the gate answers: Nix
     skips a substituter it cannot reach and BUILDS its paths, even with `fallback = false`. A command that failed only
     on a transient error of Rime's cache or cache.nixos.org (HTTP 429 or 5xx, a dropped connection, a 416 answering a
     download Nix was resuming, and Nix's own follow-on errors after one) runs again after 90 s, 180 s and 360 s
     (plus up to 50 %), four tries in all. A build failure, a refused signature or hash, a 404 or anything it does not
     recognise fails at once. `check_workflow.py` refuses a release job without the gate step, with Nix pointed at
     Pages directly, or with a Nix command outside the wrapper. The wrapper writes its own status only to stderr: the
     wrapped command's stdout is the command's alone (the base job captures `nix build --print-out-paths` from it, and
     the gate's "answering" line there became a root that Nix could not find, nix-release run 49304964566). `closure
     --roots-file` refuses any line of that file that is not a store path.
   - **Upstream paths with a different local narHash.** A path cache.nixos.org has, but which the build host built
     itself (upstream lacked it when the build ran, and the rebuild was non-reproducible), is treated as a Rime path:
     exported from the build host and uploaded, so `closure.json`, the cache and the manifest agree. A path both caches
     hold comes from upstream on the build host and on a machine alike, so `split` records it as upstream.
   - **The kernel's MOK signature** is not made here. D7 signs the kernel image in a separate hosted job holding the
     `APEX_SB_*` secrets (`sbsign` detached, `sbattach` inside a derivation); the build job consumes that detached
     signature as an input. Those secrets are not in the `nix-release` environment, and `nix-release.yml` never names
     them.
2. **Publish (GitHub-hosted, environment `nix-release`, `main` only).**
   - Import the artifact into a local file cache and check every Rime-built path's narHash against `closure.json`, so
     an artifact changed in transit is refused.
   - The publish job **executes nothing that came from the build host.** `rime-nix-release` (manifest and self-check,
     §16) is built in the publish job from the checked-out commit (`cargo build --locked`); the artifact is read only
     as data (NARs, narinfos, `closure.json`). Every third-party action in the job is pinned by commit SHA, and Nix is
     installed from a pinned, hash-checked installer.
   - Upstream paths: `nix store verify --store https://cache.nixos.org --no-contents --sigs-needed 1
     --trusted-public-keys cache.nixos.org-1:6NCHdD59X431o0gWypbMrAURkbJ16ZPMQFGspcDShjY= <paths>`, then `nix copy
     --from https://cache.nixos.org --to "$R2" --option require-sigs true --option trusted-public-keys
     cache.nixos.org-1:… <paths>`, so the copy enforces the same key itself and the separate verify is not a
     check-then-use gap. Nix streams store-to-store copies, so the 9 GB of upstream
     paths do not have to fit on the runner's disk **(not verified; the fill test in §15 runs with a disk quota)**.
     Paths already in R2 are skipped by `nix copy` itself.
   - Rime's paths: `nix copy --from file://… --to "$R2"`.
   - Sign: `nix store sign --store "$R2" --key-file "$KEY" --recursive <toplevels> <catalogue outs>`. Every path in
     the bucket then carries a `rime-cache-1` signature; upstream paths keep their `cache.nixos.org-1` signature too,
     for audit. Whether `nix store sign` writes narinfos on an S3 store is **not verified**; the fallback is to sign
     in the local file cache before upload, which needs the upstream paths on local disk.
   - **Verify from the public side**, through `https://cache.rimeos.com`, not the S3 API: `nix store verify --store
     https://cache.rimeos.com --no-contents --sigs-needed 1 --trusted-public-keys <rime keys>` over the whole closure,
     and `nix path-info --json` narHash and references compared with `closure.json`. Any difference stops the release.
   - Only then: build the manifest, push, sign, self-check (§5.6), update the channel document, sign, self-check,
     dispatch the rimeos.com deploy as `build-image.yml` does.
3. **Unfree paths (plan risk R14; decided 2026-11-03, built).** The public cache never carries OpenAI's or
   Anthropic's binaries: neither vendor's licence has been checked for redistribution, and bootc's image carrying them
   (2026-09-11 to 2026-10-04) is no reason to assume it is allowed. `nix/redistributable.nix` holds the reviewed list
   (`deviceBuilt`: chatgpt, claude-desktop, each with its reason and the vendor downloads that hold its bytes) and the
   rule for every other class 2 app: it is published only when every package behind it has a licence nixpkgs marks
   `redistributable` (compound `AND` needs every part, `OR` one, `WITH` an exception is its base licence; no licence
   = not redistributable).
   - A **device-built** app's catalogue entry names its derivation (`"build": "device"`, `out` = the `.drv`) instead
     of an output. The release publishes the recipe only: the pinned vendor URL and sha256, the vendor-key check and
     nixpkgs' packaging. The machine fetches the vendor file from the vendor itself (fixed-output, same hash) and
     builds the app; the vendor-key check runs there in the same build. Measured at this pin: the recipe closure is
     4,658 paths / 19.2 MB (chatgpt) and 4,374 / 18.2 MB (claude-desktop), almost all `.drv` files shared with every
     other recipe in nixpkgs.
   - `rime-nix-release manifest` and `publish` refuse a closure holding any store path in the plan's
     `non_redistributable` (each device-built app's outputs, its verified vendor tree, the vendor download), before
     anything is uploaded (`refuse_non_redistributable`). `manifest` also refuses a device entry that names an output
     and a cache entry that names a `.drv`.
   - `checks.release-plan` fails when an app whose licence does not allow redistribution is published, or is
     device-built without being listed with a reason (mutants `publish-vendor-apps`, `unlisted`);
     `checks.release-unit` holds the tool mutants ("a path that may not be redistributed is published (R14)", "a
     device build names an output").
   - **The system closures** (not catalogue apps): NVIDIA's driver and steam-unwrapped are `unfreeRedistributable` at
     the nixpkgs pin. No check walks every unfree derivation of a variant's closure; a new unfree package in a
     variant needs its licence read by hand (open, `docs/nixos/open-items.md`).

### 6.4 Keys

- **Narinfo key.** `nix key generate-secret --key-name rime-cache-1`. Generated once on a machine that is not a CI
  runner and stored as the secret `RIME_NIX_CACHE_KEY` in the GitHub environment `nix-release` (deployment branch:
  `main` only; set 2026-11-01). The public half is
  `rime-cache-1:LXocssi9/mdVEgEUlO+thxyiumct4b+HfqW2nIFmX1k=`, in `nix-release.yml` (`RIME_CACHE_PUBKEY`; the publish
  job refuses a secret whose public half differs) and compiled into the NixOS module (D7). It never reaches a self-hosted runner: the only job that names the environment runs on
  `ubuntu-24.04`, and a check in `tests/` refuses any workflow where a job with `runs-on: [self-hosted, …]` references
  the environment, the key or the R2 secrets.
- **Cache write token (GitHub backend).** `RIME_CACHE_TOKEN` in the same environment: a fine-grained token for the
  `rime-cache` repository only, Contents read/write (release assets and pushes to `main`). It is passed to git through
  `GIT_CONFIG_*` environment variables as an `http.extraheader`, never written to a remote URL or a config file.
- **Why a leaked narinfo key alone does little harm.** The client binds every path it downloads to the narHash in the
  cosign-signed manifest (§8.5 checks the narinfos before any NAR is fetched; §8.6 checks what was actually imported).
  A forged narinfo, even with a valid `rime-cache-1` signature, does not reach a generation unless it matches a
  manifest signed by the GitHub OIDC identity of `nix-release.yml` on `main`. The narinfo signature is defence in
  depth and what Nix itself requires (`require-sigs`). What a leaked key plus control of what `cache.rimeos.com`
  serves *can* do is plant a wrong-content path in a machine's store that §8.6 then refuses: a denial of service,
  which §8.6's repair step bounds.
- **Rotation without a pre-trusted update.** The plan lists narinfo key custody as a blocker: narinfo signatures have
  no expiry or revocation, and a key change normally needs an update that is itself trusted. The manifest's
  `cache.keys` field removes that. For an update from a **verified** manifest, the client trusts **exactly the keys
  that manifest announces** and passes only those as `--option trusted-public-keys`; the compiled-in keys are not
  added. That makes revocation take effect on the update path at once: a manifest that no longer lists `rime-cache-1`
  stops every client from accepting `rime-cache-1` signatures for that download. Rotation is: generate
  `rime-cache-2`, add `-2` signatures to every path in the bucket (`nix store sign` appends), publish a release whose
  manifest announces both, then drop `-1` from later manifests; the next release also compiles `-2` into the module.
  The compiled-in keys remain what the system `nix.conf` trusts for anything else (and what `--allow-unverified`
  uses, §5.3), so a revoked key stays in a machine's `nix.conf` until it runs a generation built without it.
- **What the keys do not protect.** The self-hosted build host is trusted for **content**. The publish job checks
  Rime-built paths against `closure.json`, but `closure.json` comes from the same host, so that check only catches an
  artifact changed in transit. A compromised build host can put any kernel, Shell or daemon into a release, and Rime's
  key and Rime's OIDC identity will then sign it. Keeping keys off that host limits what a *leak* can do (no signing
  outside a `main` release run, no bucket writes); it does nothing against a *compromised builder*. The mitigations
  are D8's runner isolation (ephemeral VM per job, no host credentials) and, as a later step, a second build on the
  hosted fallback whose narHashes must match before publishing (listed in §17).

### 6.5 Cost

About 140 GB a year at $0.015 per GB-month, egress free (arithmetic from the plan, not measured): about $2 a month. A
Cloudflare billing alert at $20 a month is a handover item, not a release gate.

### 6.6 Retention

No path is deleted before the public release (P5). After that, a monthly hosted job lists every release manifest still
in GHCR (they are never deleted), computes the union of their closures for the releases of the last 12 months plus
every release any channel names, and deletes narinfos (first) and then NARs outside it. Deleting a narinfo before its
NAR means no client ever sees a narinfo whose NAR is gone.

---

## 7. The release workflow (`nix-release.yml`)

| Job | Runner | Secrets | Does |
|---|---|---|---|
| `changes` | hosted | none | path filter: `nix/**`, `flake.nix`, `flake.lock`, `rimed/**`, `files/**`, `config/**`; resolves rime-shell `main` |
| `variants` | hosted | none | `nix eval --json` of `.#legacyPackages.x86_64-linux.rime-release.names` (the variant set of `nix/release/variants.nix`: non-empty, unique, each `plain(-feature)*`) and `.legs` (`nix/release/legs.nix`), emitted as the matrix: one entry per leg, refused unless the legs hold every variant exactly once and number no more than `maxLegs` |
| `base` | hosted, fork-PR guard | `GITHUB_TOKEN` read | evaluates every toplevel's derivation, asks `nix build --dry-run` what it would build, builds once what two or more variants need (`rime-nix-release shared`) and the catalogue, stages the Rime-built paths among them |
| `variant` (matrix, one job per leg, `fail-fast: false`) | hosted, fork-PR guard | `GITHUB_TOKEN` read | builds the leg's toplevels (a twin pair, or one variant) in one `nix build --keep-going`, each checked to be its variant's system, substituting the base job's stage (signed on the runner by a key made there, `rime-nix-release substituter`), stages only what the base did not (`stage --skip-staged`) |
| `checks-eval` (matrix, 8 shards, `fail-fast: false`) | hosted, fork-PR guard | `GITHUB_TOKEN` read | every flake output evaluated, one evaluator per attribute (`nix/ci/eval-each.sh --shard K/N`), beside `base` |
| `checks-release` | hosted, fork-PR guard | `GITHUB_TOKEN` read | `release-unit`, then `release-plan`, beside `base` |
| `checks-rimed` | hosted, fork-PR guard | `GITHUB_TOKEN` read | `rimed-cargo-test`, beside `base` |
| `checks` | hosted, fork-PR guard | `GITHUB_TOKEN` read | needs the three above: `eval-each.sh --merge` refuses unless every flake output was evaluated by exactly one shard, OK; off `main` a push's dry-run proof instead (the three above are skipped) |
| `assemble` | hosted | `GITHUB_TOKEN` read | needs every leg and every check job above, each `success` (`check_workflow.py` release_checks): `merge` (refuses one path built two ways, a variant twice, a Rime path nobody staged, one NAR name with two contents), `check-stage` (every variant of the plan and nothing else, as `publish` checks, and every variant within its published disk floor, closure.md §13; against the plan the `base` job evaluated; `publish` evaluates its own), deltas; uploads the one artifact `publish` takes |
| `publish` | `ubuntu-24.04`, environment `nix-release`, `if: github.ref == 'refs/heads/main'` | narinfo key, `RIME_CACHE_TOKEN`; `id-token: write`, `packages: write` | §18 GitHub fill, manifest, channel document, self-checks, site dispatch |
| `refresh` | hosted, daily (a scheduled run of its own), environment `nix-release`, `main` only | `id-token`, `packages` | re-signs the channel document (`serial + 1`, new `expires`); fails loudly when the live document has under 7 days left (§4) |
| `promote` | hosted, `workflow_dispatch` (channel, release, percent, halt, reason), environment `nix-release`, `main` only | `id-token`, `packages` | edits one channel entry, carries every other entry forward, refuses a release older than the one the channel offers (§4), re-signs |

- **When nixpkgs moves, run `checks.update-floors` before the release** (`nix build .#checks.x86_64-linux.update-floors`,
  about 55 minutes, on a machine with KVM; hosted CI does not run it). `check-stage` stops a release whose systems
  outgrew their published disk floors, but it multiplies closure sizes by the disk ratio recorded in `floors.nix`. A new
  nixpkgs can change that ratio, and nothing else notices: without this run the figure goes stale silently.
- **Every job with `id-token: write` is a signer** (§5.3): the client cannot tell `publish`, `refresh` and `promote`
  apart. So all three run only on `main`, in the `nix-release` environment, on hosted runners, with third-party
  actions pinned by SHA. `promote`'s inputs are validated before use (channel from the fixed four, release matching
  the release-ID pattern and naming a manifest that exists and verifies, percent an integer 0-100, halt a boolean) and
  reach shell steps only through `env:`, never as `${{ inputs.* }}` inside a `run:` script, so the free-text `reason`
  cannot become a command.
- **Concurrency.** Two layers, never shared with `build-image.yml`: the run, which on main and for a verify is in a
  group of its own run ID, and the jobs ("Who waits for whom" below).
- **Legs at once.** The `variant` matrix runs at most 32 legs at once (`max-parallel: 32`, `LEGS_AT_ONCE` in
  `check_workflow.py`, which refuses any other number). The account (GitHub Pro) runs 40 hosted jobs at once, shared
  with PR validation. The 48 variants (desktops.md D3, plus the 16 opt-in anti-cheat twins of the gaming sets,
  anticheat.md) are 24 legs, so they build in one wave and leave 16 slots for the run's own check jobs and the PRs;
  `maxLegs` (24) keeps any plan inside one wave. A release's wall time is about the base job plus one leg time plus
  assemble and publish. Until 2026-12-19 the cap was 16, taken from a 20-job account: two waves, and releases peaked
  at 16 to 17 concurrent jobs. The legs of release run 50470953377 (32, one per variant) waited up to 6 minutes for a
  slot (median 3) while the account ran 40 jobs. A leg queued for a slot is not running, and
  `timeout-minutes` counts only running time, so a queue does not time a leg out.
- **Legs: twin pairs.** A leg builds two variants that differ by one feature, chosen by `nix/release/legs.nix` from the
  variant names alone (no system is evaluated): for each feature of `packBy` in order (virtualization, GNOME, gaming,
  KDE, COSMIC, the anti-cheat game entry), every variant still alone is paired with its twin carrying that feature,
  if that twin is still alone and the pair fits. The smaller twin's closure is nearly all inside the larger one's:
  measured on release b109a41c6's 32 leg closures, a pair's union is at most 22 MB over the larger twin along
  virtualization and at most 92 MB along any feature. Every variant has a virtualization twin, so the 32 variants
  are 16 legs, and the 48 of the anti-cheat entry offered are 24, both all along virtualization; the rest of `packBy`
  pairs only what a future `requires` leaves without a virtualization twin. A leg's size is estimated as its largest
  variant's closure (`floors.nix`, `unpacked`: measured, or a measured base plus desktop deltas, which errs high) plus
  128 MB per other variant. A pair over `maxLegBytes` (40 GB; the largest variant's leg held 18.3 GB with 92 GB of
  the runner still free) is not made, and both variants build alone. A variant over it on its own fails the
  evaluation, because no grouping makes it fit. A plan of more than `maxLegs` (24) legs is refused by the `variants`
  job and by `checks.release-plan`, which also holds the 16, the 24, and a budget that splits only the largest pair.
  A leg's artifact, concurrency group and job name are keyed by its first variant (`matrix.leg`). A failed variant
  fails its leg. A rerun of that leg starts on a fresh runner: what its twin built is not in any cache until
  publish, so it is built again, and everything else is substituted from the caches and this run's base stage.
- **All or nothing.** A release carries every variant `nix/release/variants.nix` names. The matrix is generated from
  that file through the flake, never written in the workflow (`check_workflow.py` refuses a variant name there, a
  matrix other than `fromJSON(needs.variants.outputs.matrix)`, `fail-fast` not false, and a publish that does not wait
  for the job that merged every leg and ran `check-stage`). A leg that fails stops the release: `assemble` needs every
  leg's success, `check-stage` refuses a stage that lacks a variant of the plan, and `publish` refuses it again before
  it uploads anything (`refuse_incomplete`). Before the matrix, `build_manifest` only refused a variant the plan
  lacked, so a stage with four of the sixteen planned variants published (release 2026.12.14.5 lists four).
- **One build per path.** A path two variants need is built in the base job and substituted by the legs (downloads,
  fixed-output derivations, are left to the legs: a fixed hash cannot differ, and a build-time download must not
  become part of the base job's artifact, which `closure --plan` also checks against R14). The base job also stages
  the featureless variant, so what Rime's cache serves unchanged is staged once, not once per leg. A leg that
  built a base path again with another content is refused by `stage --skip-staged` and by `merge`, because the cache holds
  one narHash per path. The leg trusts the base stage only through a key it generates itself: without that key Nix
  ignores the unsigned stage and builds the path again (measured: two fresh stores, `nix build` without the key
  rebuilt both base paths, with it copied them from the stage).
- **One NAR file, several narinfos.** A stage names its NARs by the hash of their compressed bytes
  (`nar/<FileHash>.nar.zst`), so two paths with the same content share one file, inside one stage and across stages.
  `merge` places each name once and accepts it again only as the same file or the same bytes, which must also be the
  FileHash/FileSize that narinfo states; the same name with other bytes is refused, naming both stages. Dry run
  49315656345 died on the first case (two narinfos of the base stage, one NAR: the hard link failed, and so did the
  copy fallback, onto itself). `publish` already uploads a shared NAR once (release assets are keyed by name).
- **Deltas come from the stage and the caches.** The assemble job never builds or substitutes the release's own
  paths, nor the bases. `deltas` reads each new Rime path's NAR from the merged stage (decompressed, checked against
  closure.json's narHash and size), and fetches each base, and each new upstream path, from Rime's cache or
  cache.nixos.org by its narinfo (zstd, xz or none), checked against the narHash and size the cosign-verified
  previous manifest (or closure.json) names. It skips a path whose NAR it cannot get instead of failing every delta.
  It used to `nix-store --realise` the bases first; on the runner that gave none (run 49666778804: 615 of 621 new
  paths `no-base`, and every release from 2026.12.15.7 shipped 0 to 2 deltas), and the step hid why. A narinfo's
  URL is followed only relative to its cache or as https (Rime's narinfos name their github.com asset absolutely),
  never `file:` or another scheme. A fetched NAR is never written past the NarSize the signed manifest names: the
  download stops there (plus a compressed frame's overhead), and so does its decompression, so a zstd or xz bomb gives
  that path no base instead of filling the runner's disk. Publish binds each delta on its own (`bind_deltas`): its path new against what
  edge offers when publish starts, its base one of that release's paths with the NAR hash and size it was made
  against (a client checks exactly that, delta.rs). So when an older run published while this one assembled, only
  the deltas whose base that release rebuilt are dropped, not all of them; measured on releases 2026.12.16.3 to .6,
  630 of 630 were kept in one case and 71 to 136 of 615 (about 4 of 524 MB of NAR) in the other, where the release
  in between rebuilt the same packages. They are not made again in publish: that job can sign as the release
  identity, and zstd -19 there would hold the writers' group for about 10 minutes (35 for a mass rebuild). Before this,
  every new path failed `nix-store --dump` on that runner, and the step's fallback would have shipped each matrix
  release without deltas. Measured on a rig of the whole assemble path in a fresh store (base stage with two paths
  sharing a NAR, two legs sharing a NAR name, a previous release as a signed cache): merge, `check-stage`, deltas
  (7 of 7 paths, 691 B instead of 3.0 MB) and publish's sign-and-verify-with-contents all passed; the tool before the
  fix died in merge with run 49315656345's error and in deltas on `nix-store --dump`.
- **Why a path has no delta, and when that fails the job.** `deltas.json` gives every skipped path a `reason`. Two
  are expected: `no-earlier-version` (nothing in the previous release to pair with) and `over-ratio` (the delta would
  be over 80 % of the whole download). Five are failures: `no-download-size`, `store-nar` (a new upstream path this
  host could not get), `no-base` (no base could be dumped or fetched), `local-nar` (this host could not unpack a
  staged NAR whose source tests sound with `zstd -t`, such as a full `--tmp`) and `stage-nar` (a staged NAR that is
  missing, not valid zstd, or not the bytes closure.json names). The log prints the count per reason and one line per failed path; any failure adds a
  `::warning::` annotation to the job, so a systematic failure does not pass as a low count. A `stage-nar` failure,
  even one, exits 3 and fails the assemble job: it means the merged stage is broken, and `publish` verifies every
  staged NAR's contents and would refuse the release later anyway. Every other `deltas` failure still ships the
  release without deltas, with a warning. Dry run 3 (head 7e11f0e11) printed "63 of 962 new paths against
  2026.12.15, 52.5 MB instead of 156 MB; 899 without", with no split by reason.
- **A dry run of the whole release.** `gh workflow run nix-release.yml --ref <branch> -f action=verify` runs every job
  up to and including `assemble` on any ref, with no secret: publish and payload need `main` and `action=release`.
  Its jobs are in groups of action `verify`, never a release's, on main too.
- **Who waits for whom.** The pushes to main and the daily pickup share one run-level group, never cancelled: a release that
  has started runs to its end, payload included, and of the runs that arrive meanwhile only the newest waits (GitHub's
  default queue: a newer one takes the waiting one's place, which then shows as cancelled without having had a runner).
  When it starts, Rime's cache holds what the finished release published, so it builds only the rest; a failed release
  leaves nothing to reuse. Until 2026-12-30 every run had a group of its own and a newer push's jobs cancelled an older
  run's, which threw away a base job 1 h 46 min into its build. A dispatch on main and a verify are in groups of their
  own run ID and start at once. Every job that builds or checks (base, the legs, the checks, `unchanged`, `assemble`,
  kernel-sign) is in a group of its action, ref, job and matrix key too. A push's or the pickup's job on main waits
  there; a dispatch's cancels what it finds, so a release dispatched while one runs still cancels that one's jobs, by
  arrival. Those jobs use `!cancelled()`, not `always()`, in their if: GitHub does not cancel a running job whose if:
  is `always()`. The jobs that write (publish, refresh, promote) share ONE group, `nix-release-publish`, never cancelled,
  with `queue: max`: one at a time, and none replaces another while it waits. GitHub does not guarantee the order in
  which queued jobs start, and nothing here depends on it: the older-source guard refuses a release whose commits do not
  descend from what edge offers, and the ordering guard (below) re-reads the channel just before offering. The bridge
  payload has a group of its own the same way. Off main, a push is a dry-run proof in a group of its ref, and the next
  push there cancels it. `check_workflow.py` evaluates both layers for
  every trigger, ref, action and matrix key, and plays pushes against a running release (`release_kept_problems`).
- **Before a manual release, look for one that is running.** A dispatch with `action=release` on main starts at once and
  cancels the build jobs of the release that runs there, whatever commit it is on: hours of work can be lost. Look first:
  `gh run list -w nix-release.yml -b main -L 10`. A run titled "nix-release release" that is `in_progress` is a release
  under way. Let it finish, unless the new one is urgent. (A publish that has started is never cancelled.) The
  dispatch does not wait by itself because GitHub keeps one waiting run per group: the next push would replace it, and
  a `rollback` or `force` would be lost with it.
- **Two daily runs.** The refresh of the channel document and the rime-shell pickup are two crons, told apart by
  `github.event.schedule`. The refresh (02:23 UTC, titled "nix-release refresh") is in a group of its own run: it waits
  for no release, only its one job for a writer at work, and it builds and supersedes nothing. The pickup (02:53 UTC) is a
  release like a push's. While a release runs, it waits without a runner, then reads the rime-shell head: a pair that
  was released meanwhile stops after the variants job, a newer rime-shell head is built, and so is the same pair when the
  release it waited for failed or was cancelled. That is why it waits instead of stopping with "being built by run N": such a run
  would leave a failed release unbuilt until the next push or the next day. A push that arrives while it waits takes
  its place and builds the same rime-shell head or a newer one. A release that fails when nothing waits is picked up by the
  next push, the next pickup or a re-run. On 2026-12-30, with one cron and jobs that cancelled by arrival, the daily run
  threw away 2 h 44 min of a release of the same commit (run 52698321508).
- **Superseded runs.** A release that has not started building makes way for a newer one that waits behind it, and of two
  verifies the older stops. The variants job's last step, `rime-nix-release superseded`
  (run from the checkout with the runner's python3, no Nix build), lists this workflow's runs and stops this run when
  a NEWER one (a higher run ID; a re-run keeps its ID) that is not finished, of the same branch, and that builds for
  the same action is on this commit or one that descends from it (the compare API). For a release, that is a push or
  the daily pickup, never the daily refresh or a dispatch. For a verify, it is a dispatch titled exactly "nix-release verify": the runs listing
  does not show a dispatch's inputs, so the workflow's `run-name` gives every run the title "nix-release <action>",
  with " (force)" or " (rollback)" when those are set, and a promote, refresh, release dispatch or untitled run never
  supersedes a verify. A dispatch with `force` or `rollback` is never superseded at all: no newer run carries that
  intent (a push after it would find nothing to release, or refuse the rollback). Every build job
  needs the variants job and carries `needs.variants.outputs.superseded != 'true'`, so a superseded run's build
  jobs never enter a group: the run ends green with a "Superseded by run N" summary and a notice, and the newer run
  builds. It fails open: an API error, or a check that takes over 2 minutes (`timeout 120`), is a warning and the run
  builds. A newer run created only after an older run's check is not seen: the older run builds to its end and the newer
  one waits. If the newer run
  fails, the older commit is not released by the superseded run; the next push or the schedule
  releases. Re-running only the failed jobs of a run keeps its variants job's answer from the first attempt.
  `check_workflow.superseded_gate` and `run_name_problems` hold the step, every job's term and the titles; the
  decision is unit-tested.
- **An older run never offers after a newer one.** The writer group runs publishes one at a time, but an older run
  can still reach publish after a newer one (its legs finished first). publish decides the release ID, `previous`
  and the deltas' binding against the channel document it reads when it starts; `offer` reads and verifies the live document
  again just before the push and refuses when the channel no longer offers what it offered then (another writer
  moved it) or when the live document is an older serial. A change to another channel (a promote) is carried
  forward: the new document is the live one's serial + 1. The older-source guard (`refuse_older_source`) still
  refuses a commit that does not descend from what the channel offers.
- **Nothing to release.** `rime-nix-release unchanged` compares the plan with the manifest edge offers (read and
  verified with cosign): the same variant set, each variant's toplevel, the components in its closure, and the
  catalogue; and what no closure shows: the manifest's schema, its `cache` block (the workflow's `CACHE_URL`,
  `RIME_CACHE_PUBKEY` and the upstream cache and key), and the annotation `org.rimeos.release.inputs` that publish
  writes on the manifest's OCI object (covered by its signature; clients ignore annotations): a digest of the release
  tool's store path (rime_nix_release.py, the delta tool and every program they run, so the manifest's format) and
  of `.#rime-bridge-payload`'s (nix/pkgs/rime-bridge/payload.nix and the scripts it wraps). A release published
  before that annotation existed has none, so the first run after it releases. When every one matches, the release
  would differ from edge's only in its commit IDs (release 2026.12.16.4 carried 0 new paths), so on a release run the
  base job, the checks and the legs stop and assemble, publish and the payload are skipped, with a "Nothing to release" summary. They stop ONLY
  when the job succeeded and answered `true`: any difference and any error is `unchanged=false`, and a failed,
  cancelled or skipped job (the Nix install, a build, its 12-minute limit) releases too. An older run of this workflow
  on main that has not finished is such a difference, since it may still publish; a refresh is not, since it cannot
  (`check_workflow.unchanged_gate` evaluates the legs' if: for every result, answer and action). The dispatch input
  `force` releases whatever the check finds, to repair a broken publish, and the summary says so; it needs a new
  commit, since the same rime-os + rime-shell pair is resumed by publish (`resume_existing`), not published again. A
  change to the workflow's own publish or payload steps is not compared: release it with `force`. Every job that builds
  or checks waits for the answer, so such a push builds nothing at all. That costs a real release, and a verify, the 7 to
  9 minutes the job takes (four runs, 2026-12-29/30); before, the base job and the checks ran beside it and used about 165
  runner-minutes whatever the answer was. A verify builds every leg and prints the decision.
- **A re-run finishes or refuses.** When the manifest tag of the commit pair exists, `publish` does not report
  "released" on its face: it verifies the manifest's signature, checks it names this pair and carries every variant
  of the plan, and offers it on the channel if the channel offers an older release and is not halted (a run that
  stopped after the push). A tag that does not verify, or lacks a variant of the plan, is refused; a tag is never
  overwritten. The manifest and the
  channel document are pushed under `pending-<tag>` first, signed by digest, and only then is the live tag moved,
  so a failed signature leaves the live tag where it was (the pending tags stay: deleting a tag on GHCR deletes the
  manifest under every tag naming it). Every HTTP request of the public checks is asked again on a timeout, a
  refused connection, 429 or 5xx (five tries, 5 s doubling), never on another answer. The GitHub API calls of the
  fill already retried 5xx and connection failures (four tries); `skopeo` and `cosign` calls and the rime-cache push
  (retried only when main moved) are not retried by the tool.
- **A channel never moves back by accident.** Re-running an OLD failed run on main after a newer release would get a
  new date-based release ID from `next-release-id` and offer older source. So `publish`, before it names a release or
  uploads anything (and again before a resumed manifest is offered), requires this release's rime-os commit to be the
  one the channel's verified manifest names, or to descend from it (`git merge-base --is-ancestor`), and the same for
  the rime-shell commit. The rime-shell check closes the case of two runs of one rime-os commit with different shell
  heads: a "re-run failed jobs" keeps the older run's shell SHA. The publish job checks out rime-os with full history
  (`fetch-depth: 0`, blobless) and clones rime-shell anonymously (commits only). Both are promisor clones, whose git
  would fetch a missing object from the remote on demand, so every git command of the check runs with
  `GIT_NO_LAZY_FETCH=1`: only what the clone already holds counts. A shallow clone, a commit not in the
  clone, or any git answer other than "is an ancestor" is a refusal: the run exits non-zero, nothing is uploaded and
  the channel is left as it is. A deliberate rollback is a dispatch with `action=release` and `rollback=true`, which
  passes `--allow-older-source`; a push or the schedule never can. It holds on the run's first attempt only: a
  re-run keeps the dispatch's inputs, so re-running a rollback after a newer release would move edge back again.
  The publish job refuses `rollback=true` when `github.run_attempt` is not 1, and a rollback that failed is
  dispatched again. `check_workflow.py` requires the histories, the full checkout, the override only from that
  input, and the first-attempt refusal before it. The test harnesses with made-up commit SHAs (the stand-ins,
  update-e2e, update-delta) pass the override; release-github uses real commits and checks the refusal.
- **GitHub's rate limits at 16 variants.** The GitHub API and asset-upload calls also wait out a rate limit: a 403 or
  429 with `retry-after` (waited as given), with `x-ratelimit-remaining: 0` (waited until `x-ratelimit-reset`), or
  whose message names the secondary rate limit (60 s, doubled), and every other 429 too (60 s, doubled), because 429
  is Too Many Requests whatever its body says. One wait is at most 15 minutes and one request waits
  at most an hour in all; a 403 that says none of these is a refusal and is returned at once. A rate limit refuses
  the request before it is processed, so an upload is asked again with the same bytes. The public check's requests,
  counted for dry run 3's 1990 Rime-built paths of 8017: 1990 narinfo GETs at Pages, one HEAD per distinct NAR URL at
  github.com (at most 1990; paths with the same contents share one), and 6027 narinfo GETs at cache.nixos.org. Pages
  answered a burst with 429 before (runs 44028935235, 44046948160), so its narinfos are queried 8 connections at a
  time instead of Nix's 25. While the push is not served yet, each later pass asks for one missing narinfo and asks
  for the rest only once that one is served, so a deploy that takes the whole wait costs one request per pass, not
  1990. Passes wait 20 s, doubled up to 120 s; a narinfo once served as closure.json says is not asked for again. NAR
  URLs are asked one at a time, as before, once per URL. The wait stays 30 minutes: GitHub stops a Pages deployment after 10, so a longer wait
  would only delay the refusal of a deploy that failed.
- **Disk for publish.** The publish job downloads every variant's stage: about 1.23 GB (dry run 2's 1.15 GB base
  stage, about 24 MB of legs, dry run 3's 52.5 MB of deltas). It frees the same preinstalled toolchains as the other
  jobs, prints the free space before and after the download, and fails with an error before downloading when
  `$RUNNER_TEMP` has under 8 GB free, or after it when under 4 GB remain for the tool build and the narinfo clone.
- **The daily pickup stops early only for a released pair.** On the schedule, the `variants` job runs
  `rime-nix-release released`: when the pair's manifest verifies, names this pair, carries every variant the flake
  lists and is what `edge` offers, `base` and `checks` are skipped and so is everything after them (the refresh is
  a run of its own). Any other state, a registry read error included, builds the whole matrix, and publish finishes the
  release or refuses it. A push or a dispatch never stops early.
- **Fork PRs never reach a self-hosted runner.** The `base`, `variant` and `checks` jobs carry the guard today's self-hosted jobs use:
  `if: github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository`,
  and never `pull_request_target`.
- **Before the pivot reaches `main`.** On `feat/nixos` the workflow builds and tests but the `publish` job does not
  run. The day `nix-release.yml` lands on `main`, the same PR adds `!nix/**` and `!.github/workflows/nix-*.yml` to
  `build-image.yml`'s path filter, so adding the Nix pipeline does not itself publish a bootc release.
- **rimeos.com.** The publish job dispatches rime-website's `deploy.yml` with `RIMEOS_SITE_DISPATCH_TOKEN` and waits
  for the page, as `build-image.yml:2601-2651` does (the step "Publish the release page on rimeos.com", `continue-on-error`, so a
  site failure never fails a release). sync-releases reads `nix-*` manifests by their annotations and
  writes a `product` field (rime-website change, out of scope here). A PR touching only Nix code puts its release
  note on NixOS release pages only.

---

## 8. The client: `rime update` on NixOS

### 8.1 Which backend

`rime update` keeps one binary and one CLI. `ops::update` asks `platform::detect()` once: NixOS when `/etc/NIXOS`
exists and `/run/current-system` is a symlink into `/nix/store`, bootc when `bootc status` answers; neither is a named
error. Every path the NixOS backend runs (`nix`, `nix-env`, `nix-store`, `skopeo`, `openssl`, `fwupdmgr`, `flatpak`)
is a fixed store path from the build-time path module (plan PR 8), never a PATH lookup. The cache URL, variant and
channel come from local configuration (`/etc/rime/update.toml` from the module, `/var/lib/rime/host.toml`,
`/var/lib/rime/nix/channel`), never from the manifest.

### 8.2 The order

It mirrors `ops.rs::update` (gate → download → verify → apply) so the two backends read alike:

1. **Root and lock.** `require_root("update")`. Take `/var/lib/rime/live/lock`, the lock the live engine already uses,
   so `update`, `live apply`, `live rollback`, `rollback` and `gc` never overlap. Run the live engine's `recover()` on
   any transaction left from an interrupted run. On NixOS `recover()` has one more case: a transaction that reached
   `nix-env --set` (step 12) but not `staged` means the profile may name a generation the boot menu does not. It
   re-runs `switch-to-configuration boot` for the profile's current generation (or, if that generation fails §8.6's
   check, switches the profile back and deletes it, as §8.7 does on a hook failure). A transaction still in
   `verified` (download started, profile untouched) is **not** closed by `recover()`: it stays open as resumable, so
   `rime gc` keeps protecting its finished paths (§11.3), and the next `rime update` for the same target manifest
   adopts it instead of opening a second one. A different target closes it.
2. **Health stop.** `channel::halt_reason()`, unchanged except that the update record (`LastUpdate`) gains `toplevel`
   and `kind` (`boot` or `switch`) fields and `rebooted_into_new` compares toplevels (§11.4). `--force` skips it, as
   today.
3. **Channel document.** Fetch and verify `nix-channels` (§5.2). Run `decide_rollout`. Expired or missing: fetch once
   more before refusing (the plan's rule). Halted, or outside the ramp: print the hold, skip the OS step, and still run
   the Flatpak, catalogue and firmware passes, exactly as `rollout_hold` does today. `--force` skips the ramp and the
   halt, never the signature.
4. **Manifest.** Fetch by the digest the channel names, verify, validate (§3.2). This is the **trust gate**: a refusal
   prints `verify::refusal`'s text and exits 1 before anything is written.
5. **Up to date?** If the variant's toplevel is the system profile's current generation **and** the boot hook reports
   that generation as the menu default (the hook's `--check` mode, D3), print `rime: the OS is up to date (<release>)`
   (or `… is installed and applies at the next restart` when it is not yet booted) and go to the passes. A profile
   that names the toplevel while the menu does not (an interrupted step 12) is not up to date: step 12 runs again.
6. **Downgrade check.** If the manifest's release sorts before the **newest release this machine has installed**
   (the highest release in `applied.json`, not only the current generation's, so a `rime rollback` does not lower the
   bar), print F11 and skip the OS step. Release IDs compare field by field as integers (`2026.12.03.10` is newer than
   `2026.12.03.9`). The one exception is a move to a slower channel: `rime channel set` records a one-shot consent
   (`/var/lib/rime/nix/channel-move.json`: the target channel and the release it was offered) after its own warning,
   as `channel::direction` does today, and the next update consumes it only for that channel. Installing under that
   consent **resets the high-water mark** to the release it installs, so a machine that moved from `edge` to `stable`
   then takes stable's next releases instead of refusing each one until stable overtakes edge.
7. **Live transaction.** The live transaction is created (`discovered → verified`). The health record is **not**
   written here (see step 12).
8. **Plan** (§8.4): which paths are missing, how many bytes, whether this is `boot` or `switch`, what activates live.
   `--plan` stops here with nothing downloaded beyond the two documents and nothing written except the transaction,
   which it closes. (On bootc `--plan` downloads; on NixOS the manifest has the facts, so it does not need to.)
9. **Headroom** (§11.5). Not enough space is a named refusal before downloading.
10. **Bind, then download** (§8.5).
11. **Verify what arrived** (§8.6).
12. **Install for the next boot.** First `record_update` writes the health record (from = the running toplevel, as
    bootc's `from_digest` is the booted digest; plus the new `toplevel` and `kind`). On bootc it is written before the
    pull because the pull path itself can leave a machine that boots the new image; on NixOS nothing before this step
    can change what boots, so writing it here means a refusal in steps 8-11 never leaves a record of an update that
    did not happen. Then `nix-env -p /nix/var/nix/profiles/system --set <toplevel>`, then
    `<toplevel>/bin/switch-to-configuration boot`, which runs the external boot hook (§8.7). Live transaction:
    `staged`. This is the bootc equivalent of queueing the staged deployment: from here the update applies at the next
    restart whatever happens after.
13. **Live activation** (§10), when the plan allows it: `switch-to-configuration test` on the new toplevel, then the
    per-session activators. `--no-live` skips it; `--live-only` does step 13 without step 12.
14. **Save the release record** under `/var/lib/rime/nix/releases/<release>/` (manifest, signature, certificate) and
    `/var/lib/rime/nix/applied.json` (release ↔ generation ↔ toplevel).
15. **The passes** (`finish_update`, unchanged in order): catalogue (replaces the rime-pkg packages pass), Flatpak,
    firmware. None is fatal to the OS update.

### 8.3 Flags

| Flag | bootc meaning | NixOS meaning |
|---|---|---|
| `--check` | `bootc upgrade --check` | steps 3-5 and the size from the manifest; nothing downloaded beyond two small documents. Writes nothing: no root needed, and the accepted serial is not updated (a later `rime update` does that). As root it leaves the checker's state file and the release's `notes` (§3.1) |
| `--plan` | stage, verify, print the plan | steps 1-8; prints the plan, downloads no store paths, writes no health record |
| `--live-only` | activate live, do not queue | `test` without `nix-env --set`/`boot`; the next restart runs the old generation. On a `boot`-class update it installs nothing and says which rule (§9) needs the restart |
| `--no-live` | queue only | `boot` only |
| `--force` | skip the health stop and rollout hold | same |
| `--allow-unverified` | deploy despite the trust gate | same, and announced narinfo keys are ignored (§5.3) |
| `--keep-fsync` | keep ostree's per-object fsync | `--option fsync-store-paths true` for the download (Nix 2.35's default is `false` **(checked)**) |
| `--skip-firmware`, `--firmware-only`, `--skip-flatpak` | unchanged | unchanged |
| `--skip-packages` | skip `rime-pkg upgrade` | skip the catalogue pass |

The CLI help texts that name bootc or ostree are made backend-neutral ("Update the OS and firmware").

### 8.4 The plan and the size message

- Missing paths: the variant's closure (and the installed catalogue outs) minus what is already valid:
  `nix-store --check-validity --print-invalid <paths>`.
- Bytes: the sum of the missing paths' `file_size`; unpacked: the sum of `nar_size`.
- Live plan: the manifest's `components` compared with the components of the running toplevel (§10.2).

Printed, in the bootc client's style:

```
rime: 2026.11.26 → 2026.12.03
rime: 112 new store paths, 0.80 GB to download (2.21 GB unpacked)
  Rime Shell             can be activated now
  Kernel                 needs the new kernel (restart)
rime: this update installs for the next restart; Rime Shell is updated now.
```

A mass rebuild adds one line before the download: `rime: this release rebuilds the whole system (<reason>), so most of
it is downloaded again.` A release with security fixes adds `rime: includes security fixes: CVE-…`.

### 8.5 Bind before import, then download

*GitHub backend (§18):* the client reads each path's narinfo from the substituter the manifest's `paths[].origin`
names (`rime` → `cache.rimeos.com`, `upstream` → cache.nixos.org), binds it exactly as below, and copies each group
from its own cache (upstream first: an upstream path never refers to a Rime one) with exactly `cache.keys` (Rime's
keys and `cache.nixos.org-1`). Both URLs come from the client's configuration (`rime.update.cacheUrl`,
`upstreamCacheUrl`), never from the manifest: `cache.upstream.url_hint`, like `cache.url_hint` (§3.1), is
informational. A
Rime narinfo's `URL:` is an absolute `https://github.com/AndreNijman/rime-cache/releases/download/<tag>/<nar>`, which
Nix follows (it redirects to `objects.githubusercontent.com`); the URL is not covered by the narinfo signature, which
is why the bind and §8.6 hold the guarantee and not the URL (§18).

1. For the missing paths, `nix path-info --store <cache> --json --json-format 1 <paths>` reads the narinfos over HTTP
   **(checked: for a binary cache this JSON carries `narHash`, `narSize`, `references`, `signatures`, `downloadSize`,
   `compression` and `url`, keyed by path)**.
2. Each narinfo is compared with the manifest: same `narHash`, `narSize`, `FileSize` (`downloadSize`) and
   `references`. Any difference refuses the update before a byte of any NAR is fetched. `FileSize` is bound too, so a
   hostile cache cannot serve a multi-gigabyte compressed blob that only fails its hash after it has been downloaded
   and unpacked. A path the cache does not have refuses it too ("the release is not fully published yet").
3. `nix copy --from <cache> --to local --no-recursive --stdin` with exactly the missing set, and `--option
   require-sigs true --option trusted-public-keys "<the verified manifest's keys>"` (the compiled-in keys only under
   `--allow-unverified`, §6.4) `--option narinfo-cache-negative-ttl 0 --option fallback false --option min-free 0`.
   Nix checks each downloaded NAR against its narinfo's hash and signature. `--no-recursive` with an explicit set means
   nothing outside the bound set enters the store. Nix sorts the set itself (`--stdin`/`--no-recursive`
   **(checked)** exist in 2.35.4).
4. Speed: Nix's own parallelism (`max-substitution-jobs` 16, `http-connections` 25 by default **(checked)**) is kept;
   the P4 wall-clock gate decides whether it needs raising.
5. A temporary GC root `/nix/var/nix/gcroots/rime/pending` is added (`nix-store --add-root … --realise <toplevel>` after
   the copy, a no-op realise) so the paths survive until the profile owns them. It is removed in step 12 or on any
   refusal.

**What the bind does and does not prove.** Step 2 reads the narinfos once and `nix copy` reads them again, so a
hostile server can answer the two reads differently. Step 2 is therefore a fast refusal for an honest mismatch, not
the guarantee; the guarantee is §8.6, which compares what was actually imported (Nix records the hash of the NAR it
unpacked) with the manifest before anything from the new closure runs. Nothing executes between the copy and §8.6.

**Interrupted downloads.** A download that is killed leaves the paths that finished, valid but not rooted (the pending
root is added only after a complete copy, and the lock dies with the process). The daily `rime gc` must not throw them
away: while `txn.json` names a transaction between `verified` and `staged`, `gc_plan` treats that transaction's target
closure (from its saved manifest) as live and keeps every path of it that is already valid (§11.3). The next
`rime update` fetches only the rest. Nothing changes the profile until step 12.

### 8.6 Verify what arrived

`nix path-info --json --json-format 1 --recursive <toplevel>` on the local store must return **exactly** the manifest's
closure for that variant: the same set and the same narHash for every path. This catches a path that was already valid
locally with different contents, and a narinfo that changed between §8.5's bind and the copy. Then the real
`boot.json` is compared with the manifest's `boot`. Any difference: refuse, remove the pending root, leave the profile
alone.

**Repair, once.** A refusal here would otherwise repeat forever: the wrong path stays valid, so the next run does not
download it again. So, after refusing, the client deletes every mismatching path that no root other than the pending
one holds (`nix-store --delete`, together with the downloaded, unrooted paths that refer to it, since Nix will not
delete a path whose referrers are valid; a path in a live generation is left alone and named in the message) and
records that it did. The next `rime update` downloads those paths again through the full bind. A second mismatch on
the same path is not repaired again: it is reported as F17 with "the update server keeps serving a different copy",
which is the security event worth a person's attention.

### 8.7 The boot hook

`switch-to-configuration boot` calls `system.build.installBootLoader`, which `boot.loader.external.installHook` sets
**(checked in nixpkgs `nixos/modules/system/boot/loader/external/external.nix`)**. Rime's hook (designed in D3, owned
by its own PR) regenerates the menu from the system profile's generations: BLS entries on the ESP for fresh installs,
a Rime-owned file sourced from GRUB's `custom.cfg` for migrated machines; kernels and initrds copied once per distinct
store path; entries for deleted generations pruned. It never runs `bootctl`, `grub-install` or `efibootmgr`.

The update client's contract with the hook:

- the hook is idempotent and rebuilds every entry from the profile, so `rime gc` and `rime rollback` can call it again
  (§11);
- it has a read-only `--check` mode that prints which generation the menu boots by default, so `rime update` can tell
  an installed update from an interrupted one (§8.2 step 5). This is a new requirement on D3's hook;
- it exits non-zero, writing nothing, when the ESP would fall below its floor;
- it writes in an order a power cut cannot break: a kernel or initrd file is written under a temporary name, synced
  and renamed before any menu entry names it, and the menu file itself is replaced the same way (write, sync, rename)
  only after every file it names is in place. An entry never points at a half-written kernel;
- when it fails, `switch-to-configuration boot` fails, and the client puts the profile back to the generation it was on
  (`nix-env -p … --switch-generation <previous>`), **deletes the failed generation** (`nix-env -p …
  --delete-generations <n>`), runs the hook again, and reports the failure. Deleting it matters: the hook rebuilds
  every entry from the profile's generations, so a failed generation left in the list would make every later hook run
  (the next update, `rime gc`, `rime rollback`) try to copy the same kernel and hit the same floor. GRUB then still
  shows exactly the entries it showed before the update. The downloaded paths stay in the store, rooted by nothing,
  until the next update reuses them or `rime gc` removes them.

---

## 9. Boot or switch

A pure function, `rimed_core::nixrel::activation(current, booted, target, machine) -> Activation`, table-tested.
Inputs: the running generation's components and boot facts (`/run/current-system`), the booted generation's boot facts
(`/run/booted-system`), the target's (from the manifest, confirmed against `boot.json` after download), the
dry-activation report, and `MachineState` (the live engine's existing struct: busy, sessions, NVIDIA present).

The update is `boot` (installs for the next restart, nothing is activated now) when **any** of these hold:

1. the kernel, `kernel_modules`, initrd or `kernel_params` of the target differ from the **booted** generation's.
   Compared with `booted`, not `current`, so that after one boot-class update a later shell-only update is also
   boot-class until the machine restarts: a live switch would otherwise put userspace for kernel B on kernel A;
2. any `nvidia` component path differs from the booted generation's (the #113 crash);
3. the dry activation (`<target>/bin/switch-to-configuration dry-activate`, run after §8.6 so only verified code runs)
   reports `would restart systemd`, or would stop, restart or reload any unit outside the live-restart allowlist. The
   allowlist starts as `RESTART_SAFE_UNITS` (`rimed.service`, `rime-remoted.service`) and grows one unit at a time,
   each with a VM test. Units that would only be **started** (new units) are allowed. Output the parser does not
   recognise is treated as a unit outside the allowlist **(checked: nixpkgs `switch-to-configuration-ng` prints
   `would stop/reload/restart/start the following units: …` and `would restart systemd`; re-check at the pinned
   revision)**;
4. the closure changes `glibc` or `linux-pam`. A switch rewrites `/etc/pam.d` to new module paths, and a long-running
   process (the Shell's lock screen) built against the old glibc would then `dlopen` PAM modules linked against the new
   one, and could fail to unlock. Restarting the Shell right away closes that window only when every session can be
   restarted, so these changes always wait for a restart;
5. `MachineState.busy` is not `Some(None)`: a game is running, Gaming Mode is held, or it could not be told. Rule from
   #109: unknown is never permission;
6. any graphical session is locked, or its lock state could not be read, **and** the switch would restart the Shell or
   change Hyprland configuration. (A switch that changes only `rime-tools` may proceed with a locked screen, as it
   does on bootc.)

When rules 5 or 6 make an otherwise live update `boot`, the components are recorded as **Deferred** with the same
reasons the bootc engine records (`busy`, `locked`), and `sudo rime live apply` activates them later (§10.3).
Everything else is `switch`.

What to expect from these rules: almost every nixpkgs move changes some unit's store paths (dbus, NetworkManager,
systemd itself), so rule 3 makes nearly every release that moves nixpkgs `boot`-class. In practice `switch` is for
Rime-only releases (the Shell, Rime's tools and daemons), which is the same split the bootc live engine has today.
Rule 1 compares the manifest's generic `kernel_params`; per-machine arguments from the host layer (LUKS, resume) are
not in the manifest, so a host-layer change is the hook's and the host-layer PR's to classify, not D6's.

Every unit that holds user state and is not on the allowlist (greetd, `rime-agentd`, `rime-lid`, the display manager)
is declared with `restartIfChanged = false` in the Rime modules, so even a hand-run `nixos-rebuild switch` does not
restart it. nixpkgs' greetd module already sets `restartIfChanged = false` ("Don't kill a user session when using
nixos-rebuild") **(checked at nixpkgs d357a2b; re-check at the pinned revision)**; the VM test in §15 proves it.

---

## 10. Live updates: the NixOS equivalent of the sysext engine

### 10.1 What carries over

The bootc engine (rime-os #109) stages, verifies, classifies the diff, builds a sysext layer of changed files under
`/run/extensions/rime-live`, then runs activators. On NixOS the store is immutable and every generation is complete, so
the layer goes away: a running process keeps its own store paths until it is restarted, and a restarted process
starts from the new generation's. What stays:

- `rimed_core::live::{plan, txn}` and `MachineState`/`SessionState`: the busy and lock rules, `DEPENDS`, the
  transaction state machine and its recovery table;
- the status document `/run/rime-live/status.json`, schema 1, with these changes: `booted.digest`, `from.digest` and
  `target.digest` carry the **release manifest digest** of that generation (from `applied.json`), and new fields
  `product: "nixos"`, `booted.toplevel`, `target.toplevel` and `generations` (current, booted, previous, pinned) are
  added. Rime Shell's `liveupdate.js` keeps working; its Recovery page reads `generations` instead of running
  `rpm-ostree status --json`;
- `history.jsonl`, `txn.json`, and the verbs `rime live status|apply|rollback|doctor|explain|logs`;
- the session helper `rime-live-session shell|hypr <revision> <session>`, run as the user through `systemd-run --user
  --machine=<user>@.host`, exit 0 done, 3 locked (deferred), 4 not running.

What changes:

- **Measurement.** `rimed_core::live::diff` (ostree diff, composefs dump, `rpm -qa`) is replaced by comparing the
  manifest's `components` with the running generation's (the running generation's manifest is in
  `/var/lib/rime/nix/releases/`). A generation with no saved manifest (made by hand) is "could not be measured": the
  update installs for the next restart and nothing is activated live, which is what the bootc engine does when it
  cannot measure.
- **Classification.** By store path, not by `/usr` prefix, and done by CI (§3.1).
- **Activation.** `switch-to-configuration test` activates the system side (units restart only inside the allowlist,
  §9). The activators shrink to the per-session ones: the Shell and the Hyprland configuration.
- **`MUST_BE_UNCHANGED (Shell, ShellRuntime)` is dropped on NixOS.** On bootc the live layer could not swap Qt or
  Quickshell under a new Shell. On NixOS a restarted Shell runs the new Quickshell and Qt from the new closure, so a
  ShellRuntime change no longer blocks the Shell. `(HyprlandConfig, Compositor)` stays: the running Hyprland is still
  the old one. Both are table tests.
- **Soft reboot.** `rime live soft-reboot` refuses on NixOS in v1 ("not supported on this system yet"): whether a
  NixOS generation comes up correctly through `systemctl soft-reboot` without the initrd is not verified.

### 10.2 The shell-only release

The case the P4 gate names. The manifest's `components` differ only in `shell` (and the toplevel and `system-path`
derivations that contain it): about 12 paths, 0.012 GB measured for a one-line change. The plan is `switch`. Steps:

1. `nix-env --set` and `switch-to-configuration boot` (the update is already safe for the next restart);
2. `switch-to-configuration test`; the dry run predicted no unit restarts outside the allowlist, so nothing restarts;
3. for each unlocked graphical session (one per user, gamescope sessions excluded, as `graphical()` does today),
   `rime-live-session shell <rime-shell commit>`; the helper restarts the Shell from
   `/run/current-system/sw/share/rime-shell` and confirms the new commit answers its `shell` IPC target;
4. a session that locks between planning and acting: the helper exits 3, and the engine undoes the activation
   (`switch-to-configuration test` on the generation that was running before) and records Deferred(locked), exactly
   as `activate()` does today;
5. any other failure: the same undo, recorded FailedRolledBack; the update still applies at the next restart. An
   exit 4 that names only services already waiting in auto-restart before the switch, which did not run during it
   and which it did not act on, is not a failure (docs/nixos/update-client.md, step 11).

The undo is a forward activation of the old generation, not a transaction rollback: what the new generation's
activation already did outside the store (users and groups created, tmpfiles, activation-script state) stays. That is
acceptable for the shell-only class this path is for, and one more reason rule 3 sends anything that touches system
units to `boot`.

### 10.3 Deferred, apply, rollback

- `sudo rime live apply [--only …]` re-plans against the machine as it is now and runs `test` plus the activators for
  what is allowed. Same verb, same text as bootc.
- `sudo rime live rollback` runs `/run/booted-system/bin/switch-to-configuration test` and the activators: the machine
  runs the booted generation again, and the newer generation stays the boot default, so it still applies at the next
  restart. This is what removing the sysext layer means on bootc.

---

## 11. Rollback, pin, garbage collection, disk headroom

### 11.1 `rime rollback`

Same description as today: "Roll back to the previous deployment" for the next boot.

1. pick the target by number: the newest generation **older than the booted one** (`/run/booted-system`), not
   `nix-env --rollback`'s "one before the profile's current". With an update pending for the next restart, the
   profile's current generation is that pending one, and `--rollback` would only cancel it and land on what is
   already running;
2. `nix-env -p /nix/var/nix/profiles/system --switch-generation <n>`;
3. `/nix/var/nix/profiles/system/bin/switch-to-configuration boot` (the hook makes generation `<n>` the default);
4. print `rime: the next restart boots <release> (generation <n>). Restart when you are ready.`

One difference from bootc is stated in the help text: `bootc rollback` swaps two deployments, so running it twice
returns to where it started; on NixOS running it again after restarting goes one generation further back. The
downgrade check (§8.2 step 6) compares with the newest release ever installed, so a rollback does not stop the next
`rime update` from moving forward again, exactly as on bootc.

`rime rollback --now` is not added in v1. A user who needs the old generation now restarts and picks it; that is also
v1's recovery path when the new generation does not boot: pick an older entry in the GRUB menu (the hook keeps the menu
visible long enough to do that, D3).

A refused update (any refusal in §14) leaves the profile untouched, so `rime rollback` after it goes to the generation
before the last **successful** update. That is a D6 gate.

### 11.2 `rime pin`

Today `rime pin` runs `ostree admin pin 0` (keeps the booted deployment). On NixOS it keeps the **booted** generation:
a GC root `/nix/var/nix/gcroots/rime/pin-<generation>` and an entry in `/var/lib/rime/nix/pins.json`. GC never removes
a pinned generation and the hook keeps its menu entry. `rime pin --remove <generation>` is the one addition.

### 11.3 What GC keeps

`rime gc` (also run by a daily timer and before an update that would not fit) decides with a pure function,
`rimed_core::nixrel::gc_plan`, and keeps:

- the current generation (the profile's) and the booted one;
- the generation before the current one (the rollback target);
- every pinned generation;
- the current and previous generation of the `rime-apps` profile;
- every path rooted elsewhere (users' own profiles, `result` links);
- while `txn.json` names a transaction between `verified` and `staged`, the already-valid paths of that
  transaction's target closure (§8.5, interrupted downloads). `gc_plan` adds them as temporary roots for the length
  of the `nix-store --gc` run.

It deletes older generations by explicit number (`nix-env -p … --delete-generations <n> <m> …`), never with `-d` or
`old`. Then it runs the hook so their menu entries go away, then `nix-store --gc`. It never runs while an update holds
the lock, and it never deletes the previous generation until the health record shows that the machine **booted into**
the current one (for boot-class updates) or ran it for one health check (for switch-class): otherwise a bad release
could take its own rollback target with it.

### 11.4 Health record

`LastUpdate` keeps its fields with the same meaning (`from_digest` is what ran before: on NixOS the running toplevel,
as on bootc it is the booted digest) and gains `toplevel` (the target) and `kind`. It is written at step 12, just
before the profile changes (§8.2), so it only ever describes an update that was installed. `rebooted_into_new`
becomes: for `boot`, `/run/booted-system` resolves to `toplevel`; for `switch`, `/run/current-system` does. A machine
that is still on `from` (not restarted yet, or rolled back) is the permissive state `halt_reason` already treats as
"not taken yet". `channel::verdict` and its regression rows are unchanged.

### 11.5 Disk headroom

Before downloading: free space on the filesystem holding `/nix/store` must be at least the missing paths' unpacked size
(`nar_size`, an over-estimate on `compress-force=zstd:3`) plus a reserve of 1 GB. If it is not, `rime gc` runs first
with the rules above; if that is still not enough, the update is refused by name, with the numbers.

**As built (wave 3, 2026-11-02): on-disk bytes.** The need is `ceil(unpacked × on_disk_ratio)` + 1 GB, where
`on_disk_ratio` (`/etc/rime/update.toml`, from `nix/release/floors.nix`) is **0.55**, the larger measured ratio (0.524
for `plain`, closure.md §10-§11) plus a margin. The ratio applies only when the filesystem holding `/nix/store` (the
longest mount in `/proc/self/mounts`) is btrfs mounted with `compress-force=zstd`; anything else counts unpacked bytes
(ratio 1.0), and with the 1 GB reserve a machine on ext4 is not told an update fits when it does not (see below:
the ratio alone does not hold that). The same gate runs before
`rime install <class 2 app>` downloads. The disk floors follow: **17 GB plain, 19 GB gaming** (with virtual machines 18 and
20 GB, closure.md §13), with the NixOS installer's 2 GiB ESP counted; a root partition alone needs **15 GB plain,
17 GB gaming**. Every floor is held to a VM install of the
real variant by `checks.update-floors` (closure.md §12). How it is proven: the compressed branch (btrfs
`compress-force=zstd` → 0.55) by rimed unit tests and killed mutants (`variant.rs`), and end to end by
`checks.update-variants` (§11.6): with the client's whole /nix on btrfs mounted `compress-force=zstd:3`, a release
of the four real variants whose missing paths are U = 6.45 GB of NAR is refused by name at 0.6 GB below
`ceil(0.55 × U)` + 1 GB ("… about 3.55 GB on this compressed disk, plus 1 GB to spare) … Nothing was changed."), and
installs at a free space between that and U + 1 GB, a figure the 1.0 branch refuses; the download then took
3,319,480,320 B on disk (3,319,099,392 B in the re-run at d12fd309c), a ratio of 0.515 against the gate's 0.55. Its
mutants `ratio-one` (update.toml 1.0) and `compress-not-forced` (the store mounted `compress=zstd:3`, which rimed must
count at 1.0) fail. Both still refuse at that free space, but on the unpacked figure ("needs 7.45 GB free on /nix (6.45
GB of new store paths, plus 1 GB to spare)", with no compressed estimate), so the refusal-by-name assertion is what
kills them (`artifacts/verify-updates2/update-variants-mutant-{ratio-one,compress-not-forced}-d12fd309c.log`). On ext4 the NAR size is not an upper bound: a closure takes 3.6-4.5 % more (about
0.48 GB per variant, closure.md §12); the 1 GB reserve is what keeps the 1.0 branch's promise, and
`checks.update-floors` fails if a closure ever outgrows NAR + reserve. `rime update` applies no
floor of its own; `rime install` of a feature package refuses by name below the floor of the system it would select. For fresh installs
where `/boot` is the ESP, the hook's own floor (D3) covers the ESP: a boot-class update whose kernel and initrd do not
fit is refused by the hook, and the client says so (§14).

---

### 11.6 Which variant a machine installs (wave 3, 2026-11-02)

The variant is `<base>` (update.toml `variant`, `plain`) plus every feature whose switch file
(`/var/lib/rime/switch/rime-feature@<feature>.target.on`, written by `rime install steam` / `rime install qemu`) names
at least one package, sorted and joined with `-`: `plain-gaming`, `plain-gaming-virtualization`
(`rimed/rime/src/nixos/variant.rs`). Decisions, taken without asking (Andre: "figure it out yourself"):

- **The switch files are the only input.** A machine running a system that carries gaming with no gaming switch moves
  to `plain` on its next update. The installer and the bridge must therefore write the switch when they install a
  feature system (handed to installer2 and the bridge owner).
- **A missing feature variant falls back.** When the release has no variant for the exact set, the client installs the
  largest built subset that still has the base and says which features wait ("virtualization is switched on for this
  machine, and release R builds no plain-gaming-virtualization system yet; it stays selected for a later release").
  A missing base is refused as before.
- **The same release can install twice.** "Up to date" compares the CHOSEN variant's toplevel with the profile, so
  switching a feature on and running `sudo rime update` installs that release's other variant, live when only
  switch-class paths differ.
- **`rime trust --gate`** passes when the running system is ANY variant of a verified release, and names it.

**What is proven (wave 4 "updates2", 2026-11-03): selection with the REAL published variants.**
`checks.update-variants` (`nix/tests/update-variants.nix`, two VMs) publishes one release naming the four toplevels of
`.#rime-release-toplevels` built from the same commit (cache, manifest and signature as `checks.update-client`, THROWAWAY
keys; the variants table by `nix/tests/update-variants-publish.py`). A client whose base is `plain` takes it (the
real `plain`), then the switch files move it, one `sudo rime update --no-live` each: `plain` → `plain-gaming`
(gaming on: "installing the plain-gaming system (switched on for this machine: gaming)", `steam` in the system) →
`plain` (gaming off) → `plain-virtualization` (`qemu-system-x86_64` in the system) → `plain` → `plain-gaming-virtualization`
(both on) → `plain`. Each step ends with the system profile on exactly that variant's published toplevel and that
variant's own boot hook (nix/pkgs/rime-boot) having written the BLS entry of the generation the update created
(`rime-generation-<N>.conf`, N read from the profile link) with `init=<toplevel>/init`. Mutant
`swapped-variants` (the release names plain-gaming with plain-virtualization's toplevel and back) fails. The
adversarial verification of wave 4 found the first version of that entry assertion vacuous on the three returns to
`plain`: it accepted ANY entry naming plain's init, and the hook keeps one entry per generation, so the first
update's entry satisfied it whether or not the hook ran again. It now reads the new generation's own entry; mutant
`stale-entry` (that entry removed after each return to `plain`, older ones left) fails.
Found on the way: a system without `/etc/rime/catalogue.json` reads no switch file at all (`variant::switched_on`),
so the client enables `rime.catalogue` as every published variant does.

What is still not proven: none of the four is BOOTED or activated live in a VM. They mount Rime's installed layout by
label and boot through Fedora's shim and GRUB, which the test VM does not have (`checks.installer-nixos` and the OVMF
installer lab boot that chain), so the test installs each for the next boot (`--no-live`). The live path for a
variant switch is proven with the stand-in below.

**Decision (wave 4 "updates2"): the update checks do not boot the real variants (DECIDED-NOT-TO here).** Booting one
needs Rime's installed disk layout (ESP with shim and GRUB, the labelled btrfs subvolumes), which only the installer
creates; a second copy of that layout inside an update test would be a second installer that could drift from the
real one. The boot of a published variant belongs to the installer's proof: the installer is to install the release's
`plain` / `plain-gaming` toplevel (open-items, installer row) and its OVMF lab boots what it installed. What the update
checks own is proven here: the switch files select the real variant, its exact published toplevel becomes the system
profile, and its own boot hook writes the entry that boots it. The live activation path is the same code for every
variant (`switch-to-configuration` of the selected toplevel) and is proven live by `update-e2e` with the stand-in.

The checks whose recorded passes had drifted (wave 3 "deltas" ran `update-e2e` and `release-github` at an earlier
commit; `release-standin` was first built at the wave-3 merge) were built at the wave-4 "updates2" head, where the measured floors move the
catalogue and with it every Rime system: `update-e2e` (`vm-test-run-rime-update-e2e` `5ar4a10a…`, its whole level-19
run, `artifacts/updates2/update-e2e-head.log`), `release-standin` (`0yfvcj2v…`) and `release-github` (`3n812xv2…`),
the last two unchanged by this branch and valid at its head (`artifacts/updates2/check-validity-head.txt`).
That file predates the `stale-entry` fix (d12fd309c), which changed `update-variants` alone: at d12fd309c its drv is
`b6falvd6…` → `ak78cja6…`, built and valid (`artifacts/verify-updates2/update-variants-fixed.log`,
`head-validity-d12fd309c.txt`), and all four of its mutants (`ratio-one`, `compress-not-forced`, `swapped-variants`,
`stale-entry`) and all four `update-floors` mutants were built at that head's drvs and fail on their own assertions
(`artifacts/verify-updates2/*-d12fd309c.log`, `update-variants-mutant-stale-entry.log`,
`update-variants-mutant-swapped-variants-head.log`). The test creates `/boot/grub2` on the client's ESP so the real
variant's boot hook does not refuse a GRUB-less ESP; the hook's refusal path is therefore not exercised here.

**Earlier proof (adversarial verification, 2026-11-03).** The selection is proven in `update-e2e`
with a STAND-IN `plain-gaming` (release C's own test system with a different Shell build, not the real gaming
closure): the switch file picks it, it installs live, `rime trust --gate` passes on it. The four real variant
toplevels of `.#rime-release-toplevels` were BUILT at this branch's HEAD (not only evaluated), and each carries
exactly its features (`plain`: no steam, no qemu; `plain-gaming`: steam; `plain-virtualization`: qemu-system-x86_64,
libvirtd.service, swtpm; `plain-gaming-virtualization`: all of them); `checks.release-plan` asserts the options. No VM
has activated or booted a real `plain-gaming` or any virtualization variant, so "a feature reaches a real machine" is
proven up to the published build, not on a running system. Two consequences for the other pieces, NOT done here:
the installer installs `nixosConfigurations.rime` itself (`docs/nixos/installer.md`), which is none of the published
variants (they force the features and set `system.name`), so a fresh install fails `rime trust --gate` until its first
`rime update`; the installer should install the release's `plain` (or `plain-gaming`) toplevel instead. And because
the switch files are the only input, a machine installed or bridged with gaming chosen keeps it only if the installer
or the bridge writes `rime-feature@gaming.target.on` (a system without the switch already runs with the feature's
target off, `ConditionPathExists`, so moving it to `plain` removes nothing that was switched on).
The installer side is done (nix/installer3, `docs/nixos/installer.md` "Plain or gaming"): it installs the release's
`plain` or `plain-gaming` toplevel, writes the gaming switch with `steam` when gaming is chosen, and the installed
system passes `rime trust --gate` before any update (`checks.installer-nixos`, both variants).

## 12. Channels and pinning

- **Channels.** `edge`, `beta`, `candidate`, `stable`, as on bootc, now entries in the channel document. Only `edge` is
  published at first; another channel with no entry gets `rime: nothing is published on <channel> yet`. `rime channel
  set <channel>` writes `/var/lib/rime/nix/channel` (root-written, mode 0644 so `--check` and `rime channel status`
  read it without root; no `bootc switch`), and keeps its consent rule for a
  move to a slower channel. `rime channel status|list|report|rollout` read the same document.
- **Staged rollout.** `percent` and `halt` per channel, as specified for bootc but never used there. `promote` in
  `nix-release.yml` is the only writer.
- **The nixpkgs pin** is the new "core tier". It lives in rime-os's `flake.lock` and moves only on Rime's schedule
  (§13). Every override (kernel, msi-ec, scx, NVIDIA, security backports, single-package holds such as a regressing
  Hyprland) is a file under `nix/overrides/` with an owner and an expiry date; a flake check fails when an override is
  past its expiry.
- **A user holding a release** is `rime pin` plus `--no-live`/not updating; there is no per-machine "stay on release
  X" in v1.

---

## 13. Mass rebuilds and security backports

### 13.1 How a nixpkgs move is classified

A weekly hosted job (`nix-bump.yml`) proposes moving the nixpkgs input to the newest `nixos-unstable` that the Rime
closure builds against. The PR body states:

- whether `stdenv` changed (the mass-rebuild signal used by the size probe);
- the download a machine on the current release would make (from the R2 and cache.nixos.org narinfos, the same method
  as the probe);
- the CVEs the weekly scan (vulnix or the nixpkgs tracker, D8) reports as fixed by the move.

### 13.2 The batching rule

- A move is a **mass rebuild** when `stdenv` changed **or** the measured download for a machine on the current
  release is 1.5 GB or more. `stdenv` alone is not enough: the probe window had a systemd+mesa+Qt rebuild on 10-24
  without a `stdenv` change. The 1.5 GB line keeps every unbatched update under bootc's 1.74 GB core-rebuild update
  (#123), so an ordinary week is never worse than the bootc update it replaces.
- A move that is not a mass rebuild merges as an ordinary PR.
- A mass rebuild waits for the batch window: at most one per 4 weeks. The file `nix/batch-window.toml` records the
  last mass rebuild's release ID and date; a check refuses an early mass rebuild unless the PR carries the label
  `security` and names the CVE.
- Expect the pin to move about monthly in practice. The 45 days measured had 2 `stdenv` changes plus one large
  non-`stdenv` rebuild, so roughly every other week brings a mass rebuild; and once one is held back, every newer
  nixpkgs commit contains it, so no bump can merge until the window opens. Everything that matters for security
  between batches therefore travels as a backport (§13.3).
- Release manifests mark `batch.mass_rebuild` and `batch.security`, the release page says why the update is large, and
  the client's size message says so (§8.4).

### 13.3 Security backports

- Response times: critical within 72 hours, high within 7 days, others with the next batch.
- A fix ships as an override under `nix/overrides/security/<cve>.nix` (owner, expiry, upstream reference). An
  override rebuilds everything that depends on the package, and those paths become Rime builds (built on the build
  host, uploaded to R2, not on cache.nixos.org). The size depends on how low the package sits:
  - a leaf or near-leaf package (Firefox, a single app, a daemon) is small and is backported;
  - a mid-level library (openssl, curl, libxml2) rebuilds a large part of the closure: often over 1 GB of download
    and hours of build time. It is backported when the measured download stays under the 1.5 GB line; otherwise it is
    treated like the next item;
  - **glibc, or anything in `stdenv`'s bootstrap closure, cannot be backported small.** Every path depends on it, so
    an override *is* a mass rebuild, built entirely by Rime (the whole closure, including the toolchain, on the build
    host). In v1 such a CVE ships as an **early mass rebuild**: the nixpkgs move that carries the fix, with the batch
    window restarting from it. NixOS's graft mechanism (`system.replaceDependencies`) avoids the compile but not the
    download: every path that refers to the old glibc is rewritten and gets a new hash, so the download is still about
    the whole closure (~4 GB). Only the G2 delta transport (§17) would make it small.
- The 30-day byte budget (P4) must therefore count each glibc-level security fix as one full download. A month with a
  scheduled mass rebuild and a glibc CVE is two full downloads (~8 GB), and that month will fail the bootc comparison.
  K4 measures two consecutive windows for this reason; a single such month is not a kill.
- When no backport is possible within the response time, the pending mass rebuild ships early, and the batch window
  restarts from it.
- Every override is reviewed weekly and removed when nixpkgs carries the fix.
- The release byte log (from `delta` in every manifest) is the artefact for the P4 30-day gate and kill criterion K4.

---

## 14. Failure modes and what the user reads

Every message starts with `rime:` and keeps the bootc client's wording where the situation is the same. Exit code 1
unless stated. "Nothing was changed" is only printed when the profile and the boot menu are untouched.

| # | Condition | Where caught | Message (first line; later lines name the detail) | After |
|---|---|---|---|---|
| F1 | No network / registry unreachable | §8.2 step 3 | `rime: could not reach the release server (<reason>); nothing was changed.` | passes still run; exit 1 |
| F2 | Channel document not signed | step 3 | `rime: ghcr.io/…:nix-channels is not signed (<why>), so it was not read` | as bootc's rollout reader |
| F3 | Channel document or manifest signed by another identity | steps 3-4 | `rime: this update is being held. The release it would install does not verify.` + `verify::refusal` body | `--allow-unverified` |
| F4 | Signature check could not run (skopeo/openssl failed) | steps 3-4 | `… could not be verified — which is not the same as failing to verify.` | as F3 |
| F5 | Channel document expired, still expired after a re-fetch | step 3 | `rime: the newest channel document this machine can find expired on <date>. Rime may be unable to publish, or something is holding updates back. The OS was not updated.` | passes run |
| F6 | Replay (serial lower than accepted) | step 3 | `rime: the channel document is serial <n> and this machine has already accepted <m>; an older document served again is a replay, so it was ignored` (existing text) | as F5 |
| F7 | Channel halted / outside the ramp | step 3 | existing `rollout_hold` text | exit 0, passes run |
| F8 | Manifest invalid (schema, system, closure not closed, bad path) | step 4 | `rime: the release manifest for <release> is not usable: <reason>. Nothing was changed.` | |
| F9 | Manifest needs a newer client (schema > 1) | step 4 | `rime: release <release> needs a newer rime than this one. Nothing was changed.` | |
| F10 | Variant missing | step 4 | `rime: release <release> has no <variant> system; this machine was installed as <variant>. Nothing was changed.` | |
| F11 | Downgrade | step 6 | `rime: the channel offers <older>, which is older than the installed <newer>; this machine stays on <newer>.` | exit 0 |
| F12 | Not enough disk | step 9 | `rime: this update needs <x> GB free on /nix and <y> GB is free after removing old generations. Nothing was changed.` | |
| F13 | Cache does not have a path | §8.5 | `rime: the update server does not hold all of release <release> yet (<path>). Try again later; nothing was changed.` | no build ever |
| F14 | Narinfo differs from the manifest | §8.5 | `rime: the update server's copy of <path> does not match the signed release. Nothing was downloaded or changed.` | security event, logged |
| F15 | NAR hash or narinfo signature wrong during download | `nix copy` | `rime: a download did not match its signature (<nix error>). The partly downloaded paths are not used; nothing was changed.` | |
| F25 | The cache answers HTTP 429 or 5xx, or the connection fails, for every download attempt of three tries (15 s and 60 s apart) | §8.5 `nix path-info`, `nix copy` | `rime: the Rime download server is busy; nothing was changed; try again later.` | |
| F16 | Interrupted download (power, kill) | next run | none needed: `rime update` resumes; finished paths are kept (also through a `rime gc` in between, §11.3) | |
| F17 | Local closure differs from the manifest after download | §8.6 | `rime: the installed copy of <path> differs from the signed release. It was removed and will be downloaded again; nothing else was changed.` A second time for the same path: `… the update server keeps serving a different copy of <path>; \`rime doctor\` explains.` | security event, logged |
| F24 | Channel document valid but more than 3 days old | step 3 | `rime: the newest release information this machine can get is <n> days old.` (a warning line; the update continues) | exit unchanged |
| F18 | `boot.json` differs from the manifest | §8.6 | `rime: release <release> describes its kernel differently from what it contains. Nothing was changed.` | |
| F19 | Boot hook failed (ESP full, write error) | §8.7 | `rime: the boot menu could not be updated (<reason>). This machine still boots <current release>; nothing else changed.` | profile put back |
| F20 | Live activation failed | §10.2 | `rime: live activation failed: <err>; undoing it` then `rime: undone; the update applies at the next restart` (existing text) | exit 1, still installed for boot |
| F21 | Session locked / Gaming Mode / game | §9 | existing deferral lines: `deferred until the session is known to be unlocked: …`, `deferred while the machine is busy: …` | exit 0 |
| F22 | Health stop | step 2 | existing `halt_reason` text | `--force` |
| F23 | Flatpak, catalogue or firmware pass failed | step 15 | existing pass lines | never fatal |

`rime doctor` gains an `update` section that re-runs the offline parts (saved signature, applied closure check, keys,
cache URL reachability) and names the first failure.

---

## 15. Tests

### 15.1 Unit tests (`cargo test`, fixtures, no network)

In `rimed-core` (pure logic):

- manifest parse and validate: a good manifest; each refusal in §3.2; unknown fields ignored; schema 2 refused; both
  narHash spellings;
- channel document: the existing `decide_rollout` tests run against a Nix-tagged document, plus the `release` field;
- `activation()`: one row per rule in §9, including "pending boot-class update, then a shell-only update stays
  `boot`", "NVIDIA changed on a machine without NVIDIA", "dry-run output not understood → `boot`", "locked plus
  rime-tools only → `switch`", "locked plus shell → `boot`, deferred";
- the NixOS plan rules (§10.1), including the dropped `(Shell, ShellRuntime)` rule and the kept
  `(HyprlandConfig, Compositor)` rule;
- `gc_plan`: keeps current, booted, previous, pinned and the `rime-apps` pair; never keeps nothing; never deletes the
  previous generation before the health record says so;
- size and plan from a manifest and a validity set;
- the narinfo-vs-manifest comparison (`nix path-info --json` from a fixture of real 2.35 output).

In `rime` (the CLI), with `RIME_TRUST_ROOT` fixtures and stub `nix`/`skopeo` programs, following `tests/test-rime-live.sh`
(`unshare -Urm`, stubs bind-mounted): every message in §14 is produced by its condition. Under a fixture root the
client still refuses to deploy ("this program will not deploy on fixture facts"), so these tests stop before step 12.
Whether `unshare -Urm` works inside the Nix build sandbox is not verified (plan open question 6); if not, these run as
a separate CI step, not inside `nix flake check`.

Mutants for each security check: removing the narinfo comparison (including `FileSize`), the post-download closure
comparison, the signer check, the replay check, the "cache only verified documents" rule, the "only the verified
manifest's keys" rule, the downgrade high-water mark, or the `booted` comparison in rule 1 must each fail at least one
test.

### 15.2 VM tests (`runNixOSTest`, `nix/tests/update-*.nix`)

Cosign keyless cannot run inside a VM (no Fulcio, no GitHub OIDC), and the fixture root refuses to deploy. So the VM's
client is built with **test trust anchors through the production code path**: the NixOS options
`rime.trust.fulcioRoot`, `rime.trust.nixSigners` and the narinfo key point at a throwaway CA, a throwaway identity and
a throwaway `rime-test-cache-1` key generated inside the test. A test helper (`nix/tests/lib/fake-sigstore.py`) issues
a leaf certificate with the GitHub OIDC issuer extension and the identity as SAN, signs the simple-signing payload, and
pushes `.sig` the way cosign does. verify.rs checks chain, SAN, issuer and payload with openssl, so the same code
verifies it. No real Rime key is ever used.

Nodes:

- `registry`: an OCI registry (the NixOS `docker-registry` service) standing in for GHCR;
- `cache`: **minio** (as built: versitygw, §18) with a bucket `rime-cache`, anonymous read, standing in for R2. Clients read it over plain HTTP
  (`http://cache:9000/rime-cache`); the test driver writes it through the S3 API (`s3://rime-cache?endpoint=http://cache:9000&region=auto`),
  which also exercises the fill path;
- `client`: a Rime NixOS system at generation A, with releases B (shell-only change), C (kernel change), D (glibc
  change) built by the test and published to `registry` and `cache` by the same publish script CI runs.

The test network has no route to the internet, so passing tests also prove the client never needs cache.nixos.org.

| Test | Proves |
|---|---|
| `update-shell-live` | A→B: `/run/current-system` is B without a reboot; the Shell process in an unlocked session restarted onto B's store path; the downloaded bytes (minio access log) are ≤ 50 MB; status.json `active` |
| `update-kernel-boot` | A→C: current stays A, profile is C, the hook's menu file names C as default; after reboot `/run/booted-system` is C |
| `update-pending-boot-then-shell` | A→C without reboot, then C→C' (shell-only) is still `boot` |
| `update-glibc-boot` | A→D is `boot` (rule 4) |
| `refuse-tampered-narhash` | a manifest whose narHash for one path differs: refused before any NAR request (minio log), no new valid path, F14 text |
| `refuse-unsigned` / `refuse-wrong-identity` | manifest unsigned; signed by an identity naming `build-image.yml` or a fork: refused, F2/F3 text, profile unchanged |
| `refuse-expired` / `refuse-replay` | expired channel document re-fetched once, then refused; a lower serial ignored; a document read under `--allow-unverified` with a huge serial does not block the next genuine one |
| `refuse-downgrade` | the channel names an older (validly signed) release: F11, profile unchanged; after `rime channel set` to a slower channel the older release installs once |
| `refuse-oversized-nar` | a narinfo whose `FileSize` differs from the manifest: refused before any NAR request |
| `narinfo-swap` | the cache serves a good narinfo to the bind and a different validly signed one to `nix copy`: §8.6 refuses, deletes the path, the next run re-downloads it; a second swap is F17's second message |
| `revoked-key` | a manifest that drops `rime-test-cache-1` and announces only `-2`: a path signed only with `-1` is refused even though the client's `nix.conf` still lists `-1` |
| `interrupted-then-gc` | `nix copy` killed mid-way, then `rime gc`, then `rime update`: the finished paths are not downloaded twice (minio log) |
| `hook-crash-mid-step-12` | power cut after `nix-env --set`, before the hook finished: the next `rime update` re-runs the hook instead of reporting "up to date" |
| `refuse-cache-miss` | a path deleted from minio: F13, and no build was attempted (`max-jobs = 0`) |
| `refuse-untrusted-narinfo-key` | narinfos signed by a key the client does not trust: F15 |
| `rollback-after-refusal` | after any refusal, `rime rollback` then reboot boots the generation before the last successful update |
| `deferred-locked` | B with the session locked: installed for boot, Shell deferred; after unlock `rime live apply` activates it |
| `deferred-gaming` | B with a gamescope session or Gaming Mode held: deferred busy |
| `greetd-survives-switch` | the greetd PID is the same before and after a switch that changes greetd's unit |
| `live-rollback` | `rime live rollback` runs the booted generation; the newer one is still the boot default |
| `gc-keeps` | five updates and a pin: current, booted, previous and pinned remain with menu entries; the rest are gone |
| `headroom` | a small `/nix` disk: F12 before any download |
| `hook-failure` | a hook made to fail: F19, profile and menu as before, the failed generation deleted; the next update (hook fixed) succeeds |
| `interrupted-download` | `nix copy` killed mid-way, then `rime update` completes; profile unchanged in between |
| `fill-and-publish` | the publish script against minio with a fake upstream cache (signed with a fake upstream key): upstream signatures kept, Rime key added, verification from the public URL catches a deleted NAR, the manifest is not pushed when any path is missing; a re-signed narinfo is seen by the next public read; runs with a disk quota smaller than the closure |
| `trust-offline` | `rime trust` with networking off re-verifies the saved signature and the running toplevel |

**As built in `checks.update-e2e` (wave 3, 2026-11-02),** on top of the A/B/rollback/C sequence of §18: every release
names the catalogue's htop build; after A, `catalogue-outs.json` names it and `rime install htop` fetches it from Rime's
cache and runs it; `rime install steam` is refused by name on the 12 GiB disk ("needs a disk of at least 18 GB"), no
switch written. Release C publishes `plain` and `plain-gaming`; with the gaming switch written, the same release installs
`plain-gaming` live. After a reboot into it, release D is published and refused four ways, each with exit != 0, the
profile and `/run/current-system` unchanged: **D's Shell NAR changed inside on the asset store** (narinfo and its
signature untouched; `update-e2e-tamper nar`; "a download did not match its signature", the path not valid
afterwards; the NAR is then put back); a manifest changed after signing; **an unsigned manifest under a validly signed
channel document** (`update-e2e-tamper unsigned --from` D's signed manifest, so its closure would install; no `.sig`
in the registry; "is not signed"); a channel document changed after signing.
Then **`rime rollback` after those refusals** boots the generation before the booted one (C) and its Shell runs.
`checks.catalogue` proves the combined floor lookup with lab floors (steam selected, then `rime install qemu` refused
by name because `plain-gaming-virtualization` does not fit). `checks.release-plan` (eval + Python) proves the plan's
catalogue, variants and floors (§3.1, §11.5).
Mutants that fail these checks (`/var/lab/rime-nix/artifacts/updates/mutants.log`): the tamper tool writing the NAR
back unchanged (the NAR subtest: "rime update exited 0"); rimed reading an absent signature as verified (the unsigned
subtest: with D's NAR put back and the unsigned copy taken from D's signed manifest, the mutant installs it, "rime
update exited 0", verified 2026-11-03); `rime rollback` taking the oldest older generation (only the rollback-after-refusals subtest, since the
first rollback has one older generation); `rime install` looking up the floor without the feature it adds
(`checks.catalogue`); the plan dropping a catalogue app, a published floor or partition floor off by one, a variant
named with "+", a published variant with a password account, the gate ratio not rendered (`checks.release-plan`);
the workflow building no catalogue or passing none to `closure` (`checks.release-unit`).

### 15.3 Workflow checks

- `actionlint` on `nix-release.yml`, `nix-bump.yml`;
- a repo test that every self-hosted job carries the fork-PR guard and none references the `nix-release` environment,
  `RIME_NIX_CACHE_KEY`, `RIME_CACHE_TOKEN` or the R2 secrets;
- a repo test that every job in `nix-release.yml` with `id-token: write` runs on a hosted runner, only on `main`, in
  the `nix-release` environment, that every `uses:` is pinned by a 40-character SHA, and that no `run:` step contains
  `${{ inputs.` or `${{ github.event.`;
- the publish self-checks (§5.6) on every release.

### 15.4 The P4 update gates, measured

| Gate | Measured by |
|---|---|
| 30-day bytes ≤ bootc at the same cadence | release byte log (`delta` per manifest) plus the client's `history.jsonl`, which records bytes downloaded per update; compared with plan PR 4's bootc figure |
| security response times | the `security` label timestamps on backport PRs against the CVE publication dates in the scan report |
| shell-only ≤ 50 MB | the `update-shell-live` VM test, and `delta` on every shell-only release |
| wall-clock | `history.jsonl` records download and apply durations; a VM harness with a shaped link (`tc`) for both backends |
| live shell update with the lock and Gaming Mode rules | `update-shell-live`, `deferred-locked`, `deferred-gaming` |

---

## 16. Code layout in `rimed/`

New, pure (`rimed-core/src/nixrel/`):

- `manifest.rs`: `Manifest`, `Variant`, `PathEntry`, `validate()`, closure walk, narHash normalisation;
- `activation.rs`: `activation()`, the dry-run output parser, the live-restart allowlist;
- `gc.rs`: `gc_plan()`;
- `classify.rs`: store path → `Component` (shared by CI and the client);
- `mod.rs`: media types and tag names (`NIX_CHANNELS_TAG`, `NIX_RELEASE_MEDIA_TYPE`, `NIX_CHANNELS_MEDIA_TYPE`).

New, side effects (`rime/src/nixos/`):

- `update.rs`: §8.2's steps, called from `ops::update` when `platform::detect()` says NixOS;
- `fetch.rs`: channel document and manifest through `verify::{resolve, verify_signature_as, artifact_layer_at}` and
  the new by-digest `fetch`;
- `store.rs`: the `nix`, `nix-env`, `nix-store` calls with the fixed `--option` set, JSON parsing for `--json-format 1`;
- `activate.rs`: `switch-to-configuration boot|test|dry-activate`, the per-session activators (reusing
  `live.rs`'s `sessions()`, `machine_state()`, `session_helper()`), undo;
- `gc.rs`, `pin.rs`, `rollback.rs`.

New binary: `rime-nix-release` (as built: Python in `nix/release/`, until D7's Rust types exist, §18): `manifest` (build the manifest from
`closure.json` and the toplevels, with the shared classifier), `verify` (the publish self-check, using `verify.rs`).

Changed: `trust.rs` (`NIX_SIGNER`, `nix_expectations`), `verify.rs` (by-digest fetch, refusal noun),
`channel.rs` (`LastUpdate.toplevel`/`kind`, the Nix channel reader), `ops.rs` (backend dispatch; `pin`, `rollback`,
`changelog`, `flatpak_pass` without rime-pkg: `flatpak update --system -y --noninteractive` and, for `SUDO_USER` with a
user remote, the same `--user` under `runuser`, as rime-pkg does today), `live.rs` (the NixOS measure/activate path
behind the backend switch), `main.rs` (help texts).

Unchanged and reused: `verify.rs`'s Fulcio, certificate, payload and enforcement code; `rimed_core::channel`;
`rimed_core::live::{plan, txn}` and the status schema; `firmware_pass`.

Thrown away on NixOS only (kept for bootc until its sunset): `parse_bootc_status`, `build_layer`, sysext refresh,
`swap_in`, `FsyncGuard`, `migrate_boot_path`, the apex→rime `bootc switch` block, `rimed_core::live::diff`.

Also outside rimed: `rime-update-check` (runs `bootc upgrade --check`) becomes `rime update --check --json` writing
`/run/rime-update/available.json` for `rime-update-notice`; `/etc/rime/release.json` (an `environment.etc` entry of
each generation, so it changes when the generation activates) replaces `/usr/share/rime/release.json` for Rime Shell's
`release.js` and the what's-new page.

---

## 17. Handover and open items

- **TODO(handover): bootstrap the real `AndreNijman/rime-cache`.** Public repository; `main` holds `nix-cache-info`
  (`StoreDir: /nix/store`, `WantMassQuery: 1`, `Priority: 50`), `CNAME` (`cache.rimeos.com`), `.nojekyll` and a
  README; GitHub Pages from `main` / root with the custom domain and "Enforce HTTPS"; the DNS record for
  `cache.rimeos.com` on the rimeos.com zone (CNAME to `andrenijman.github.io`, DNS only, not proxied, or Pages cannot
  issue its certificate). Branch protection on `main` must allow the token's pushes and forbid force pushes. The
  publish job writes `nix-cache-info` itself when it is missing, but never the rest.
- **Secrets (set by Andre 2026-11-01, not verified from here):** `RIME_NIX_CACHE_KEY` and `RIME_CACHE_TOKEN` in the
  environment `nix-release`. The first real publish proves them.
- **TODO(handover): someone receives the refresh alarm.** The daily `refresh` fails loudly when the live channel
  document has under 7 days left (§4); a failed scheduled run must reach a person (GitHub's failed-workflow email to
  the repository owner is the minimum).
- **Build-host trust (§6.4).** The self-hosted builder is trusted for content. A later step: the hosted fallback
  rebuilds the Rime-built paths (not the kernel, which is too slow there) and the publish job requires matching
  narHashes. Not designed here; needs reproducibility work on rimed and rime-shell first.
- **Kernel signing as a signing oracle.** D7's hosted signing job signs the kernel image the build host hands it. The
  same build-host trust applies; D7 owns the answer.
- **TODO(handover): the narinfo key.** Generate `rime-cache-1` on a machine that is not a CI runner, set
  `RIME_NIX_CACHE_KEY`, commit the public key, delete the local copy.
- cosign v2.5.2 pin and the publish self-check (§5.6); move to v3 only when the self-check passes with it.
- `nix store sign --store s3://…` writing narinfos in place: verified in `release-standin` against versitygw (§18).
- Streaming of `nix copy` between two remote stores without local disk: not used as built (the publish job imports
  the closure locally, §18); the hosted runner's disk against the real closure: the fetched set and the free disk are
  measured and fit with a wide margin; the built outputs and a full release's own `df` are not yet seen (§18, "Hosted
  runner disk").
- `switch-to-configuration-ng`'s dry-run output and greetd's `restartIfChanged` were read at nixpkgs `d357a2b`
  (26.11pre); re-check at the pinned revision when the flake lands.
- Release-ID race between the two pipelines on the same day: re-read before push (§2); residual risk caught by the
  rimeos.com chain test.
- Soft reboot into a NixOS generation: not supported in v1 (§10.1).
- G2 delta transport (`zstd --patch-from` against the previous release's NARs): measured (delta.md §1-§6) and
  adopted (delta.md §7, rimed `src/nixos/delta.rs`, `rime-nix-release deltas`). It is a step between §8.5's binding
  and the import: fetch the delta, rebuild the NAR, check its size and narHash against the manifest while streaming it,
  and import it with `nix copy` from a one-path file cache whose narinfo is the signed one (not `nix-store --import`,
  which would skip the narinfo signature). Any refusal fetches that path whole.
- fwupd UEFI capsules with Secure Boot on (plan open question 17): the firmware pass runs as today; the capsule path's
  signing is decided with the boot chain, not here.
- Licences of unfree paths in the variants' system closures (§6.3 step 3 covers catalogue apps; plan R14).

---

## 18. As built: the release side (D6 release)

The release side (manifest, signing, cache fill, `nix-release.yml`, the local stand-ins) is built in `nix/release/`
and `.github/workflows/nix-release.yml`, tested by `checks.release-unit`, `checks.release-github` (the production
GitHub backend, §18.1) and `checks.release-standin` (the tool's S3 backend, which the workflow no longer selects). Where it differs
from the sections above, this list is what the code does, and why. The sections above keep the design as reviewed;
read them with this list.

- **The tool is Python, not a Rust binary (§5.6, §6.3, §16).** `rime-nix-release` is
  `nix/release/rime_nix_release.py` (standard library only), packaged by `nix/release/default.nix` with openssl,
  skopeo and the pinned cosign on its `PATH`. Reason: the D7 client (`rime/src/nixos/`, `rimed-core/src/nixrel/`)
  does not exist yet, so there is no shared Rust manifest type to build on, and the release side must not wait for
  it. The self-check is a port of `verify.rs`'s chain (`.sig` tag, simple-signing payload digest, `docker-manifest-
  digest`, repository, signature, chain at the leaf's `notBefore`, SAN, issuer from `.1.8` or raw `.1.1`). To keep
  the port honest, `crosscheck-rime-trust` runs the **real** `rime trust --gate` (verify.rs) against the same
  published object, and `release-standin` requires both to accept the good release and both to refuse a release
  signed by `build-image.yml`. TODO(handover): when D7 lands `rimed-core::nixrel`, the manifest validation and the
  self-check move to Rust and the Python port is deleted; the canonical-JSON and schema rules
  (`nix/release/schema/*.schema.json`) are the contract both sides test against.
- **Components come from the NixOS configuration, not the Rust classifier (§3.1).** `nix/release/components.nix`
  maps each live-engine slug to the store paths the configuration selects (the Shell package, Hyprland's package,
  `systemd.package`, the kernel, NVIDIA, the firmware environment, `/etc`). The classifier works on `/usr` paths and
  has no NixOS form yet. `manifest` drops component paths that are not in the variant's closure. TODO(handover): D7
  replaces this with the shared classifier.
- **OCI config media type (§3.3).** The manifest and the channel document are pushed with the config
  `application/vnd.oci.image.config.v1+json` (a minimal `{"architecture":"amd64","os":"linux","rootfs":…}`), not
  the empty config. Reason (measured with skopeo 1.24.1 in the stand-in): `skopeo inspect --format '{{.Digest}}'` and
  plain `skopeo inspect` refuse an object whose config is `application/vnd.oci.empty.v1+json`, and `verify.rs` and
  `crosscheck-rime-trust` resolve tags that way. `artifactType` and the layer media type are as designed. The same
  latent problem is in today's `promote-channel.yml` rollout document (TODO(handover): check the bootc reader there).
- **S3 backend only (not used by the workflow): the Rime-built paths travel as `nix-store --export`, not a `file://` cache (§6.3).** (The
  GitHub backend stages a `file://` cache instead, §18.1.) The build job writes
  `rime.export` (Rime's paths in reference order) plus `closure.json` and `split.json`; the publish job imports it
  into its own store and binds every path's narHash, narSize and references to `closure.json` before anything is
  uploaded. Reasons: a binary cache refuses a path whose references it does not hold, so Rime's paths cannot be
  pushed on their own before the upstream paths they reference (measured: `nix copy --no-recursive` to an S3 store
  fails), and one local store makes the upload a single recursive `nix copy --to "$R2"` from the roots, which skips
  every path the bucket already has. `nix-store --import` runs as root (trusted-users in the hosted job), which
  `require-sigs` does not apply to. The upstream paths are verified (`nix store verify --sigs-needed 1` against the
  named key) and then copied **into the local store** with `require-sigs` and only that key, not streamed
  store-to-store. The disk-quota part of `fill-and-publish` is therefore not tested: the runner needs the closure on
  local disk. **Hosted runner disk (measured 2026-11-03, nix/ci2).** The release's off-main dry run (run
  41534111012, job "build the variants and export Rime's paths", runner image ubuntu-24.04 20261025.353.1) printed
  `these 2422 paths will be fetched (5.8 GiB download, 17.1 GiB unpacked)` for the four variant toplevels and the
  catalogue; the Nix workflow's check job on the same image (run 41450212626) printed `available on /: 86 GB (want
  40 GB)` before any cleanup (the release job's "Free disk for the closure" step removes more, and prints `df`, on a
  full build). So what the release fetches (17.1 GiB = 18.4 GB unpacked, build inputs included) fits with more than
  60 GB to spare. Not sized (verification, 11-03): the outputs of the 762 derivations the same dry run said it would
  build (`these 762 derivations will be built`); no figure for them was printed, so "fits" rests on that margin;
  the stage and the delta NARs (fetched one path at a time into `$RUNNER_TEMP`; skipped below 10 GB free there)
  come out of that margin. Measured 2026-12-14 (run
  49252810996, the single build job on `main`): **114 GB available** on `/` after "Free disk for the closure"; that
  job built 586 derivations and fetched 2,186 paths (4.9 GiB download, 14.2 GiB unpacked); release 2026.12.14.5's
  manifest lists 1,636 Rime paths (0.91 GB of zstd files). Since the matrix (§7) each hosted job holds one variant's
  closure, the largest measured is 15.06 GB (desktops.md §3.3).
- **Signing on S3 is done and verified (§6.3, §17).** `nix store sign --store s3://…` rewrites narinfos in place on
  the S3 stand-in, keeps the upstream signature, and the next public read sees the new one (`release-standin`
  subtests "published" and "an unsigned narinfo"). Every path is signed on every fill, including paths uploaded by an
  earlier release. Every Nix call against a binary cache passes `narinfo-cache-positive-ttl 0` and
  `narinfo-cache-negative-ttl 0`, or Nix's own narinfo disk cache answers the public-side check from the previous
  read.
- **`nix-cache-info` is written by the fill, not by Nix (§6.1).** Nix creates the file only when the bucket has none,
  and then with `StoreDir` alone: the `want-mass-query`/`priority` store parameters do not reach it (measured in
  `release-standin`). The fill writes `StoreDir: /nix/store`, `WantMassQuery: 1`, `Priority: 30` itself, through
  the S3 API (a SigV4-signed PUT with the same `AWS_*` credentials Nix uses), before the first `nix copy`, and the
  public-side check requires exactly that content.
- **The public-side check also fetches every NAR's headers (§6.3).** `check-public` compares narHash, narSize and
  references with `closure.json`, verifies the Rime signature, and sends a HEAD request for each `URL:` the narinfos
  name, so a narinfo whose NAR is gone stops the release (the "deleted NAR" subtest). The manifest's `file_size`
  values are the public narinfos' `FileSize`.
- **The S3 stand-in is versitygw, not minio (§1, §15.2, §17).** nixpkgs at the pinned `1c89083` no longer ships a
  minio server, and `minio-client` is marked insecure. versitygw (posix backend, `--region auto`, a bucket policy for
  anonymous `GetObject`) serves the S3 API and anonymous reads; `awscli2` writes the bucket policy. R2's own S3
  compatibility with Nix is still not verified (handover, §17).
- **Kernel signing (§6.3 step 1).** `nix-release.yml` calls `./.github/workflows/nix-kernel-sign.yml` (D7's workflow)
  by path as a reusable workflow, only when the repository variable `RIME_NIX_KERNEL_HOST` names a host, and passes
  no secrets: that workflow's own job holds the `kernel-signing` environment. The build job refuses to continue
  unless it reports `status=committed`, so the MOK signature is in rime-os and the (rime-os, rime-shell) pair still
  identifies the toplevel (§2). Until `nix-kernel-sign.yml` is merged, actionlint is told to ignore only "could not
  read reusable workflow file".
- **Nix installer.** The hosted jobs install Nix 2.35.3 from `releases.nixos.org` with the tarball's sha256 checked
  (`6ce3ce37…`) and `trusted-users = root runner`, so no step uses `sudo` with a secret in its environment. cosign is
  installed by `sigstore/cosign-installer` pinned by SHA with `cosign-release: v2.5.2`.
- **rime-shell branch (A15).** The build resolves the head of rime-shell `main` on `main`, and of `feat/nixos` on any
  other branch while the pivot is unmerged, and builds with `--override-input rime-shell
  github:AndreNijman/rime-shell/<sha>`. `flake.lock` is not rewritten by the release job; the manifest's
  `source.rime_shell` and the tag record the commit. The daily pickup (nix-release.yml's second cron) finds it: a new rime-shell head is a new
  release, an unchanged pair publishes nothing.
- **Release IDs (§2).** The bootc `:daily` labels are read in the publish job before the fill, not re-read
  immediately before the push. The residual race with a bootc release published during the fill stays with the
  rimeos.com chain test (§17).
- **Variants.** Until D9's installer configurations exist, the only variant is `rime-vm` as `plain`, marked
  `publishable = false` (it carries the test account), so `publish` refuses the real pipeline by design; only the
  stand-in passes `--allow-test-variants`.
- **S3 stand-in anomaly (not resolved).** Run directly in the `rime-nix` container (not in a VM), the S3 stand-in
  failed at the bind step after importing the upstream paths ("path … libidn2-2.3.8 is not valid") while `fill` run by
  hand on the same artifact passed; `checks.release-standin` (VMs) passes. Suspected environmental (the shared
  container store); the S3 path is the fallback only.
- **Not built here (TODO(handover)).** The closure SBOM attestation (§2, `.att`); a licence walk of the variants'
  whole system closures (§6.3 step 3; catalogue apps are covered by `nix/redistributable.nix`); the VM tests in the build job (§7, they need the D8 runners'
  KVM); `nix-bump.yml` (§13.1); the `rime-cache` repository bootstrap and Pages (§17); NARs of 2 GiB or more
  (split or host elsewhere); a narinfo re-sign command for key rotation (§18.1).

### 18.1 The GitHub cache backend (production, decision of 2026-11-01)

Andre's decision: no R2. `https://cache.rimeos.com` is GitHub Pages of the public repository `AndreNijman/rime-cache`,
and it serves **only the paths Rime builds**; every other path comes from cache.nixos.org. `rime-nix-release publish
--backend github` (the default) is the implementation; `--backend s3` keeps everything in §6 and above.

- **Layout.** `rime-cache` branch `main`, root: `nix-cache-info` (`StoreDir: /nix/store`, `WantMassQuery: 1`,
  `Priority: 50`), `CNAME`, `.nojekyll`, `README`, and one `<hash>.narinfo` per published Rime path, signed with
  `rime-cache-1`. The NARs are **release assets** of the same repository: one GitHub release per Rime release ID (tag
  = the release ID), each NAR an asset named by its file hash (`<filehash>.nar.zst`). Each narinfo's `URL:` is the
  absolute asset URL, `https://github.com/AndreNijman/rime-cache/releases/download/<release id>/<filehash>.nar.zst`,
  which GitHub answers with a redirect to `objects.githubusercontent.com`.
- **Why an absolute URL in a signed narinfo is sound.** The narinfo signature does not cover `URL:`. Nix's
  fingerprint is `1;<store path>;<narHash>;<narSize>;<references>` (Nix 2.35.3 `src/libstore/path-info.cc:49-56`,
  `ValidPathInfo::fingerprint`); `URL`, `Compression`, `FileHash` and `FileSize` are not in it, so rewriting `URL:` after
  signing keeps the signature valid, and a substituter fetches an absolute URL as given
  (`src/libstore/http-binary-cache-store.cc:228-240`, `makeRequest` resolves the URL with `parseURLRelative` against the
  cache's base, which leaves an absolute URL unchanged). The content guarantee is the signed narHash: Nix hashes the
  unpacked NAR against it, and the client binds narHash, narSize, references and FileSize to the cosign-signed
  manifest (§8.5, §8.6). Whoever controls the asset can only make a download fail.
- **The build job stages, it does not export.** `rime-nix-release stage` writes an unsigned `file://` binary cache
  holding only the Rime-built paths (zstd). A binary cache refuses a path whose references it does not hold
  (`binary-cache-store.cc`, `addToStoreCommon`: "cannot add … because the reference … is not valid") and counts a path
  as held when its `.narinfo` file exists (`isValidPathUncached`, `binary-cache-store.cc:532-538`). So `stage` writes
  placeholder narinfos for the upstream references from `closure.json`, copies the Rime paths `--no-recursive` in
  reference order, then deletes the placeholders and checks that exactly the Rime paths remain. No upstream path is
  compressed, uploaded or held on the publish runner, which retires the S3 route's "the whole closure on the hosted
  runner's disk" item for this backend: the artifact is Rime's paths only (about 0.71 GB compressed in the probe).
- **The publish job's order** (`gh_fill`, then `check-public-github`, then the manifest; nothing is tagged before the
  public check passes):
  1. bind every staged narinfo to `closure.json` (a foreign or changed narinfo is refused before anything leaves the
     runner), sign them in place with `rime-cache-1`, and `nix store verify` the stage **with contents** against the
     derived public key: every staged NAR is unpacked and hashed;
  2. shallow-clone `rime-cache` `main`. A path whose narinfo is already there is published already; if that narinfo
     names another narHash the release is refused (the build host must substitute published paths, never rebuild them);
  3. **NARs first**: upload the missing ones as assets of the release `<release id>` (created if missing). An asset
     already there with state `uploaded` and the same size is not sent again; a broken one (failed upload, wrong size)
     is deleted and uploaded again. A release holds at most 1,000 assets; beyond that the tool opens `<release
     id>-part2`, `-part3`, … A NAR of 2 GiB or more is refused (TODO(handover) below);
  4. **then the narinfos**: write each with the rewritten absolute `URL:`, write `nix-cache-info` if it is missing or
     differs, and commit as `github-actions[bot]`. The commit may only **add** narinfos (and add or fix
     `nix-cache-info`); any other change is refused. Push without force; when the push is refused because `main`
     moved, fetch it, plan again and retry (6 attempts). Nothing is ever deleted or rewritten on `main`;
  5. **public check, without credentials**: poll `https://cache.rimeos.com` (every 20 s, `--public-wait 1800` in the
     workflow) until `nix-cache-info` is exactly the content above and every Rime narinfo is served and matches
     `closure.json`; then `nix store verify --no-contents` with the Rime keys; every `URL:` must be absolute, on
     another origin than Pages, and answer (HEAD, else a one-byte ranged GET); every upstream path must still be on
     cache.nixos.org with the narHash `closure.json` names and verify with `cache.nixos.org-1`. FileSize comes from
     each path's own cache.
- **The manifest records where each path comes from.** `cache.upstream = {url_hint: "https://cache.nixos.org", keys:
  ["cache.nixos.org-1:…"]}`; `cache.keys` = Rime's keys plus the upstream keys; each `paths[]` entry carries `origin`
  (`rime` or `upstream`). `validate` and the schema (`nix-release.v1.schema.json`) check both. The tool's S3 backend
  writes no `cache.upstream` and no `origin` (one cache holds everything). D7's client must use two substituters and trust
  exactly `cache.keys` (§6.2, §8.5).
- **Secrets.** `RIME_NIX_CACHE_KEY` and `RIME_CACHE_TOKEN` in the environment `nix-release`. The token reaches git
  only as an `http.<remote>.extraheader` through `GIT_CONFIG_COUNT`/`GIT_CONFIG_KEY_0`/`GIT_CONFIG_VALUE_0` (never in a
  URL or a file) and the REST calls as `Authorization: Bearer`. The workflow refuses to start the fill when the secret
  key's public half is not `rime-cache-1:LXocssi9/mdVEgEUlO+thxyiumct4b+HfqW2nIFmX1k=`. `check_workflow.py` refuses a
  self-hosted job that names `RIME_CACHE_TOKEN`, as it does for the key and the R2 secrets.
- **What GitHub Pages changes, and what stays a risk.**
  - *Deploy lag and caching.* A push to `main` reaches Pages after a build (usually under a minute, sometimes
    several); Pages' CDN sends `Cache-Control: max-age=600`, and there is no cache rule to bypass it as §6.1 wanted for
    R2. This is safe because narinfos are append-only here: a narinfo is written once and never rewritten, so the only
    staleness is "not there yet" (a cached 404 for up to 10 minutes), which the publish job waits out before it tags
    anything, and which a client never sees for a path of a published manifest.
  - *Key rotation* (§6.4) needs a new kind of commit: adding `rime-cache-2` signatures rewrites published narinfos,
    which `gh_fill` refuses by design. TODO(handover): a separate, reviewed `re-sign` command when rotation is needed;
    clients would see the new signatures up to 10 minutes late.
  - *Upstream retention.* Rime no longer copies cache.nixos.org's paths. If cache.nixos.org ever drops a path an old
    release needs, that release stops installing (the publish-time check only covers the release being published).
    Accepted with the decision; the tool's S3 backend (a whole-closure cache, which the workflow no longer selects)
    is the starting point if it happens.
  - *GitHub limits:* 1,000 assets per release (handled with `-partN`), under 2 GiB per asset (refused), Pages sites
    should stay under 1 GB (narinfos are about 1 KB each: about a million paths) and 10 builds an hour (one push per
    release), release assets have no documented total cap. Not measured against the real repository.
- **Tests.** `checks.release-github` (three VMs: builder, server, client) runs the whole pipeline with throwaway
  keys against a bare git repository whose `post-receive` hook deploys `main` to a Pages-like HTTP origin, a TEST
  fake of GitHub's REST/upload API with a download origin that redirects to a separate objects origin
  (`nix/release/fake_github.py`, writes need the token), and a TEST upstream cache signed by `upstream-test-1`. It
  checks: an artifact changed in transit is refused with nothing uploaded, committed or tagged; NARs are release
  assets and narinfos on `main` carry absolute URLs on the other origin; the same pair publishes nothing again and a
  new shell pair uploads only what changed; a deleted asset is caught from the public side; a second publisher's
  concurrent commit is kept (push refused, refetched, nothing forced); the client cannot complete the closure from
  Rime's cache alone and completes it with both caches and exactly the manifest's keys. `checks.release-unit` covers
  narinfo parsing, URL rewriting and binding, the asset idempotence and part logic against the fake in-process, and
  mutants of each.

### 18.2 The local stand-in, and how to consume what it publishes

`nix run path:.#rime-release-standin -- WORKDIR` (as root, inside the `rime-nix` container) runs the whole publish
pipeline on one machine with throwaway keys and writes `WORKDIR/published.json`. The default is the GitHub backend:

| | Value |
|---|---|
| Narinfo origin (Pages stand-in) | `http://127.0.0.1:18090`, deployed from `WORKDIR/rime-cache.git` `main` by a `post-receive` hook |
| NAR origin (github.com stand-in) | `http://127.0.0.1:18082/AndreNijman/rime-cache/releases/download/<release id>/<nar>`, 302 to the objects origin `http://127.0.0.1:18083` |
| REST + uploads (api/uploads.github.com stand-in) | `http://127.0.0.1:18081`, token `rime-test-cache-token` (TEST) |
| Upstream cache | the real `https://cache.nixos.org`, key `cache.nixos.org-1:6NCHdD59X431o0gWypbMrAURkbJ16ZPMQFGspcDShjY=` |
| Registry, manifest, channel document, signing trust | as in the S3 table below |

Consume it with `rime-nix-release consume --repo 127.0.0.1:15000/andrenijman/rime-os --plain-http --fulcio-root
WORKDIR/signing/fulcio-root.pem --cache http://127.0.0.1:18090 --cache https://cache.nixos.org` (the exact line is
`published.json`'s `consume`). `--backend s3` runs the fallback instead:

| | Value |
|---|---|
| S3 endpoint (writes) | `s3://rime-cache?endpoint=http://127.0.0.1:19000&region=auto&compression=zstd`, access key `rimetestaccess`, secret `rimetestsecretkey` |
| Bucket, public URL (reads) | `rime-cache`, `http://127.0.0.1:19000/rime-cache` (anonymous) |
| Registry | `127.0.0.1:15000/andrenijman/rime-os` over plain HTTP |
| Manifest ref | `nix-<rime-os sha>-<rime-shell sha>` (defaults `1111…`/`2222…`), digest in `published.json` |
| Channel document | `nix-channels`, `edge` names the release |
| Narinfo public key | `rime-test-cache-1:<base64>`, in `published.json` (secret in `WORKDIR/keys`) |
| Signing trust | Fulcio root `WORKDIR/signing/fulcio-root.pem` (TEST CA), signer `https://github.com/AndreNijman/rime-os/.github/workflows/nix-release.yml@refs/heads/main`, issuer `https://token.actions.githubusercontent.com` |

A client consumes it with `rime-nix-release consume --repo 127.0.0.1:15000/andrenijman/rime-os --plain-http
--fulcio-root WORKDIR/signing/fulcio-root.pem --cache http://127.0.0.1:19000/rime-cache [--store DIR]`: it verifies
the channel document and the manifest, downloads the variant's toplevel with exactly the keys the manifest announces
(`require-sigs`, no other substituter, `max-jobs 0`), and compares every path's narHash with the manifest.
`checks.release-standin` does the same across three VMs (builder, server, client) and writes the equivalent
`published.json` into its output.
