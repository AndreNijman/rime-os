# The image-based edition

Until the end of 2026 Rime OS was a container image built on Fedora bootc. New
installs are built on NixOS, and the main [README](../README.md) describes those.
This page keeps what a computer on the image-based edition still needs, and how
its image and ISOs are built.

To see which edition a computer runs:

```sh
grep ^ID= /etc/os-release     # ID=nixos: the NixOS edition; anything else: this one
```

[Moving an older install](https://rimeos.com/docs/nixos) says how such a computer
moves to the NixOS edition, and [nixos-move.md](nixos-move.md) describes the
program that does it.

## One image, every laptop

Rime OS used to ship three editions (Daily, Gaming Mesa and Gaming NVIDIA), and
you had to pick one at install time without the information to pick well.
Someone with a gaming laptop who played a game now and then picked Daily and
found their GPU had no driver.

Now there is one image. CI builds the NVIDIA driver and the Xbox controller
modules (xone, xpadneo) into it and signs them with the Rime Machine Owner Key.
The gaming userspace stays out of the image and installs when you want it:

```sh
sudo rime install steam gamescope mangohud gamemode
```

The line between the two is technical. A kernel module has to be signed by a
key that only CI holds, so nobody can add one to a running machine under Secure
Boot; userspace has no such limit. Every kernel module ships in the image, and
everything else is a package.

`ghcr.io/andrenijman/rime-os:rime` is the image. `:apex`, `:daily`, `:gaming-mesa` <!-- rime-rename: keep -->
and `:gaming-nvidia` resolve to the same digest, so machines installed before the
merge keep updating and their owners have nothing to do. Every build is also
published under the pre-rebrand name, `ghcr.io/andrenijman/apex-os`, with the <!-- rime-rename: keep -->
same tags, for machines that have not moved to the new name yet.

## Updating

Rime OS is image-based, so an update replaces the whole OS atomically and you
can roll it back:

```sh
sudo rime update          # pull the newest image, then check firmware
sudo rime update --check  # report what is available, download nothing
sudo systemctl reboot     # boot into it
sudo rime rollback        # go back to the previous image if anything broke
```

`rime update`, `rime rollback` and `rime pin` change the booted system and
refuse to run without root. Each prints the exact `sudo` line to use instead of
failing somewhere inside `bootc`. Everything else (`rime status`, `tier`,
`battery`, `fan`, `doctor`) stays usable as your normal user, because the
desktop drives those.

Updates are incremental. CI builds the image in four tiers (kernel, core, base,
image) so that a typical release moves only the thin top ones.
[docs/update-cost.md](update-cost.md) explains how that works and why it
matters: every update used to cost 5.3 GB.

There are four channels: `edge`, `beta`, `candidate` and `stable`. `:rime` (and
its three aliases) moves on every successful build of `main`, so a machine you
have never moved is on **edge**:

```sh
rime channel status          # which one this machine follows, and how the last update went
rime channel list            # what the four mean
sudo rime channel set beta   # from the next update onwards
```

CI enforces each promotion: it refuses a digest that is not already on the
channel above, and one that this repository's workflow on `main` has not
cosign-signed. Moving *toward* `stable` usually deploys an older image, so that
direction pins the current deployment first and says what your persistent state
will and will not roll back with it. See
[docs/update-channels.md](update-channels.md).

The images are public, at `ghcr.io/andrenijman/rime-os`.

## Installing software

```sh
sudo rime install android-tools   # any Fedora package
sudo rime install org.gimp.GIMP   # a reverse-DNS id installs the Flatpak
sudo rime install ~/app.rpm       # a path installs that RPM file
sudo rime remove  android-tools
rime search wireshark
rime resolve obs-studio           # which source Rime would use, and why
rime pkg list
```

A bare name can be an RPM, a Flatpak or something that belongs inside a
container, so Rime ranks the sources. `rime resolve` shows the ranking, what
vouches for each source, and the exact command for the alternatives; it is
read-only and needs no root. `--source rpm|flatpak|capsule` overrides the
ranking for one install. `sudo rime repo enable-copr OWNER/PROJECT` adds a COPR
to search, install and upgrades.

Rime builds packages into a systemd system extension overlaid on `/usr`; it does
**not** layer them with `rpm-ostree`. A single `rpm-ostree` layer puts the deployment
into "local modifications" state, and `bootc upgrade` refuses to run from then
on, so installing one CLI tool used to stop the machine updating without a
word. Extensions leave the deployment untouched, so software installs and OS
updates no longer exclude each other, and programs still land in the real
`/usr/bin` with working `.desktop` files, units and udev rules.

A local `.rpm` file goes through the same pipeline, so it lands in the launcher
with its icons and MIME types like any other application. Rime copies the file
into `/var/lib/rime/pkg/local` and every later rebuild uses that copy, so
`rime update` and the rebuild after an OS upgrade keep working once the original
file is gone; its dependencies still come from the repositories. Rime refuses
any RPM it cannot verify against a trusted key. To accept one anyway you pass an
explicit `--allow-unsigned` for that file, and `rime pkg list` says so
afterwards. Rime does not run `%post` scriptlets.

Already have layered packages? `sudo rime pkg adopt` converts them and restores
updates. See [docs/packages.md](packages.md).

## Desktop AI apps

```sh
sudo rime install chatgpt
sudo rime install claude-desktop
rime install claude-code          # per user, and it keeps itself up to date
```

The two desktop apps come from their vendors' own repositories and are checked
against signing-key fingerprints pinned in this repository.

## How the image is built

**The image and CI.** `Containerfile.kernel` → `Containerfile.core` →
`Containerfile.base` → `Containerfile.rime`. Rime compiles its own CachyOS-based
kernel in the first tier from the inputs pinned in `kernel/kernel.pin`. Core
installs it, signs it with the Rime MOK, builds the NVIDIA and controller akmods
against that exact kernel, and carries the desktop and greeter stack, scx (with
`scx_lavd` patched for an upstream stall while COPR ships 1.1.3) and Bazaar.
`.github/workflows/build-image.yml` builds, cosign-signs (keyless), pushes, and
verifies that `:rime`, `:daily`, `:gaming-mesa` and `:gaming-nvidia` all resolve
to the one digest.

## Building its ISOs

You need podman, about 90 GB free and about 40 minutes (the netinstall needs
far less space, because it embeds no OS image).

```sh
cd installer

# small ISO that downloads the OS during the install; the published one
NETINSTALL=1 EDITION=rime WORK=/var/tmp/rime-iso \
  OUT=/var/tmp/rime-iso/rime-os-netinstall-x86_64.iso sudo -E bash build-live-iso.sh

# fat ISO with the whole OS embedded: installs with no network at all
sudo skopeo copy containers-storage:localhost/rime-os:rime \
  oci-archive:/var/tmp/rime-iso/rime.oci:rime-os-rime
EDITION=rime WORK=/var/tmp/rime-iso \
  OUT=/var/tmp/rime-iso/rime-os-x86_64.iso sudo -E bash build-live-iso.sh
```

`EDITION` names the tag the installed machine records as its update origin, so
it has to match a published tag. `daily`, `gaming-mesa` and `gaming-nvidia`
still work and resolve to the same image, but a production build
(`PRODUCTION=1`, the default) refuses anything but `rime`.

The netinstall build resolves `:rime` to a digest once, refuses it unless
`build-image.yml` on `main` signed it (cosign), and stamps it into the ISO. Pass
`RELEASE_DIGEST=sha256:…` to pin a specific build instead. Use the digest the
boot-tested build printed, so the ISO you publish downloads the image you
tested.

Before you publish a netinstall ISO, pin that digest. The digest loses its tag
when `:rime` moves on, and a registry cleanup removes untagged versions, so
every copy of the ISO would fail at its first download:

```sh
gh workflow run pin-netinstall-image.yml -f digest=sha256:… -f release=v3.0.0
```

The workflow checks the digest's signature and gives it a write-once
`netinstall-<release>` tag. The build prints the exact command at the end.

## Releasing its ISOs

Published ISOs are built by `.github/workflows/build-installer-iso.yml`, not on
a developer machine. It runs `build-live-iso.sh` unchanged on a GitHub runner
and then boots the ISO it built, the file that gets published, in qemu with
`installer/iso-qualify.py`: from a USB stick with Secure Boot on, from a USB
stick on legacy BIOS, and from a CD on UEFI. Each boot must reach the
installer's first page, read by OCR, naming Rime and never APEX.

CI does not install from the ISO. Before publishing, install from it by hand in
a VM with the defaults (whole disk, encrypted, Secure Boot key enrolled), boot
it, and check `rime trust --gate` there; the release notes say what was tried.
`iso-qualify.py firstboot` reads the booted image, its digest and the trust gate
off a disk whose kernel line has `console=ttyS0`. The same driver runs on a
developer machine inside a container with `--device /dev/kvm`; it needs no root.
To release:

```sh
gh workflow run pin-netinstall-image.yml -f digest=sha256:… -f release=v3.0.0
gh workflow run build-installer-iso.yml -f release=v3.0.0 -f digest=sha256:… -f draft_release=true
```

On `main`, with `draft_release`, a green run attests the ISO's build provenance
and creates a **draft** release carrying it and a `.sha256` that names the file
as it is downloaded. The draft is refused unless the digest is already pinned.
Publishing it stays a person's decision; keep the sentence that says which
image it installs (`installs image \`sha256:…\`, pinned as \`netinstall-…\``),
because the website's download manifest reads it.

To build the OS images with a signed kernel, use `./build-local.sh`. It passes
the Secure Boot signing key and refuses to produce an unsigned image by
accident. `./build-local.sh kernel` builds the kernel tier on its own (about 45
minutes); `core`, `base` and `rime` build the tiers above it.
