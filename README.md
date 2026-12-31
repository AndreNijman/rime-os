# Rime OS

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="files/branding/ridge/png/lockups/rime-lockup-horizontal-dark@2x.png">
  <img alt="rime" src="files/branding/ridge/png/lockups/rime-lockup-horizontal-light@2x.png" height="96">
</picture>

Rime OS is a Linux distribution for laptops and desktop PCs, built on **NixOS**.
Every release is one signed system: an update puts it beside the one you are
running, and you can go back. The desktop is
[Rime Shell](https://github.com/AndreNijman/apex-shell) on Hyprland, and <!-- rime-rename: keep: GitHub redirects the old repository name -->
**rimed**, a system daemon, manages power, fans and hardware profiles.

One download covers every PC. The NVIDIA driver and the Xbox controller drivers
come with the system, signed for Secure Boot. Gaming is a choice, while
installing or later:

```sh
sudo rime install steam     # Steam, Gaming Mode, gamescope and gamemode
sudo rime update            # installs the system that has them
```

## The desktop

You log in to Hyprland running Rime Shell. The login screen also offers
**niri**, **labwc** and **Rime Safe Graphics**; **Rime Gaming Mode** appears
once you install gaming. `sudo rime install gnome`, `kde` or `cosmic` adds
another desktop. Each is listed under its own name with its logo beside it.

- **Rime Shell** is the redesigned shell from rime-shell's `main` branch. Its
  panels open and close on springs, and the Reduce Motion setting removes the
  movement. Settings grows out of the notch at the top centre of the screen,
  and the Dashboard's last tab opens it. Volume and brightness changes show
  inside that notch. The workspace indicator shows only the workspaces in use,
  each with its number.
- **Lock screen.** Locking pours the notch down over a picture of your desktop,
  and unlocking runs the same motion backwards. Each character you type in the
  password field appears as a shape, so the screen shows how many characters
  you have typed and never which ones.
- **Login screen.** The password field draws the lock screen's shapes, moving
  with the last user's motion settings (speed, scale and Reduce Motion). If the
  shapes cannot load, it falls back to plain dots.
- **Windows.** Hyprland opens, moves and switches workspaces on springs, and a
  closing window shrinks away over 200 ms. SUPER + left-drag moves a window and
  SUPER + right-drag resizes it. The settings live in
  `files/desktop/hypr/rime/appearance.lua`.
- **Boot splash.** On a black screen the Drift mark's bottom plate fades in,
  the top plate slides into place along the cut and the `rime` wordmark
  follows; a slow wave then dims the two plates in turn while the system
  starts, in your accent colour. On an encrypted disk the passphrase prompt
  appears on the splash, with a dot for each character you type and the
  keyboard layout in use.

The shell, the login screen and the splash belong to the release: they update
together with `sudo rime update` and go back together with `sudo rime rollback`.
The logo is described in [docs/branding.md](docs/branding.md).

## Installing

You need a USB stick of **8 GB or more** (it will be erased) and a 64-bit PC
that starts in **UEFI** mode with at least **17 GB** of disk, or **19 GB** with
gaming. Everything is on the stick, so the PC needs **no internet** while
installing. Those sizes are the least the installer accepts: they hold Rime OS
and one update beside it, and your own files need more on top.

---

### Step 1: Download

Download the ISO of release 2026.12.31.3 (about 5.5 GB) and its checksum:

- <https://downloads.rimeos.com/2026.12.31.3/rime-os-x86_64.iso>
- <https://downloads.rimeos.com/2026.12.31.3/rime-os-x86_64.iso.sha256>

There is one ISO, with and without gaming: you choose while installing. The
installed system follows the normal update channel, so the first
`sudo rime update` brings it current once it is online.

The older `rime-os-netinstall-x86_64.iso` files on the Releases page install
the previous edition and download it while installing.

Check that the download is intact. A truncated ISO fails much later, in ways
that look like hardware problems.

**Linux / macOS**

```sh
sha256sum -c rime-os-x86_64.iso.sha256     # macOS: shasum -a 256 -c
```

**Windows** (PowerShell): compare the output to the contents of the `.sha256`
file.

```powershell
Get-FileHash .\rime-os-x86_64.iso -Algorithm SHA256
```

The checksum proves the file is whole, not who made it. GitHub Actions builds the
ISO, and GitHub signs a record of the workflow, commit and run that produced it.
With the GitHub CLI:

```sh
gh attestation verify rime-os-x86_64.iso -R AndreNijman/rime-os
```

The installer checks its own copy of Rime OS too: before it erases anything, it
verifies that the copy is complete and signed by the project.

---

### Step 2: Write it to the USB stick

> **This erases the whole stick.** On Linux, naming the wrong device erases that
> device instead, with no confirmation and no undo. Check twice.

**Windows: use [Rufus](https://rufus.ie/)** (portable, no install):

1. Plug in the stick and open Rufus.
2. **Device**: select your stick. Confirm the size looks right.
3. **Boot selection** → SELECT → choose the `.iso`.
4. Leave everything else alone and click **START**.
5. If asked *ISOHybrid image detected*, choose **Write in DD Image mode**.
6. Confirm the erase warning and wait.

[balenaEtcher](https://etcher.balena.io/) also works and asks fewer questions:
select image, select drive, Flash.

**Linux**

```sh
lsblk                       # find the stick by its SIZE, not only its name
sudo dd if=rime-os-x86_64.iso of=/dev/sdX bs=4M oflag=direct status=progress
sync
```

Use the **whole disk** (`/dev/sdX`), never a partition (`/dev/sdX1`).

**macOS**

```sh
diskutil list                          # find the disk, e.g. /dev/disk4
diskutil unmountDisk /dev/diskN
sudo dd if=rime-os-x86_64.iso of=/dev/rdiskN bs=4m
```

---

### Step 3: Only if you are keeping Windows on the same machine

Skip this if Rime is taking the whole disk.

The installer can install into an existing partition, but it will **not** shrink
Windows for you. Beside Windows, Rime OS needs two partitions of its own: one
for the system of at least **15 GB** (**17 GB** with gaming), and a small EFI
partition of at least **1 GB**. It does not use Windows' EFI partition, which is
too small for it. Make both from Windows first:

1. **Suspend BitLocker**: Control Panel → BitLocker → *Suspend protection*.
   If you change the boot configuration with BitLocker active, Windows demands a
   48-digit recovery key on the next boot.
2. **Turn off Fast Startup**: Control Panel → Power Options → *Choose what the
   power buttons do* → uncheck **Turn on fast startup**. Fast Startup leaves the
   Windows partition in a half-hibernated state that is unsafe to resize.
3. **Shrink C:**: right-click Start → Disk Management → right-click `C:` →
   *Shrink Volume*. Free at least 17 GB (19 GB with gaming) for both partitions
   together, and more for your own files.
4. **Create the EFI partition**: Disk Management cannot make one, so open
   *Terminal (Admin)*, run `diskpart` and type these lines. Take the disk number
   from the list; it is the disk you just shrank.

   ```text
   list disk
   select disk N
   create partition efi size=2048
   format quick fs=fat32
   exit
   ```

   `create` only uses free space. If it reports an error, stop there and do not
   type the `format` line.
5. **Create the system partition**: back in Disk Management, right-click the
   remaining unallocated space → *New Simple Volume* → accept the defaults. The
   installer needs a real partition to select; unallocated space will not appear.
6. Reboot into Windows once, cleanly, before installing.

---

### Step 4: Boot the stick

Restart and open the **one-time boot menu**: usually <kbd>F12</kbd>, sometimes
<kbd>F9</kbd>, <kbd>F10</kbd> or <kbd>Esc</kbd> (ThinkPad F12, Dell F12, HP F9,
Acer F12, MSI F11, ASUS Esc). Pick the USB entry.

If the stick is not listed, go into firmware setup and disable **Fast Boot**. If
it is listed twice, pick the one that starts with **UEFI**. Rime OS needs UEFI:
started in legacy BIOS mode, the installer says so, explains what to change and
goes no further.

At the Rime menu:

| Entry | Use it when |
|-------|-------------|
| **Install Rime OS** | Always start here |
| **Safe graphics** | The screen goes black after the menu |
| **Troubleshoot** | The stick is not found (drops to a debug shell) |

The graphical installer appears after about 30-60 seconds.

**"Verification failed: Security Violation"** instead of the menu, or **"The
installer could not be read correctly"** after it, means the PC did not read the
stick correctly. Try another USB port on the PC itself (not a hub), then write
the ISO to the stick again and let the writing tool verify it, then try another
stick. Leave Secure Boot on: it has just caught a damaged file.

---

### Step 5: Work through the installer

The installer has seven numbered steps. Three of them have an extra page that
appears only when it applies: picking a partition, disk encryption and Secure
Boot.

**1 · Welcome**: read and continue.

**2 · Keyboard and time zone**: pick your layout (and variant) and your time
zone. Type into the test field and check the characters that come out. The
disk passphrase prompt uses this layout at every boot, long before anything
configurable has loaded.

**3 · Network** *(optional)*: nothing is downloaded, so you can skip this page.
If you choose your Wi-Fi and enter its password here, the installed system is
online at first login. Enterprise networks (school, university, work) also ask
for a username. For a network that does not broadcast its name, type it in the
*hidden network* field.

**4 · Disk**: choose the target. The installer never offers the stick you booted
from. An empty list usually means the drive is in RAID/RST mode in firmware:
switch it to **AHCI** and rescan. Tick **Include gaming (Steam)** here if you want
it; `sudo rime install steam` and `sudo rime update` add it later just as well.

**5 · Use**: the whole disk, or the system partition you prepared in Step 3. The
installer finds the EFI partition beside it by itself.

**6 · Account**: the username must be **lowercase**, start with a letter or
underscore, and contain no spaces. Set a password and a computer name.

**6 · Encrypt this disk** *(whole-disk installs only)*: LUKS2 over the whole
root, **ticked by default**, and a plain "no" if you do not want it. The
passphrase field has an eye icon; use it, because you type this passphrase again
at a boot prompt with one keyboard layout and no way back. The page names the
layout you chose on page 2 for the same reason. An install into an existing
partition cannot be encrypted: the engine refuses that combination rather than
inventing somewhere to put an unencrypted `/boot`.

**6 · Secure Boot** *(UEFI machines)*: choose a one-time password to enrol the
Rime signing key, or skip. Enrol even if Secure Boot is off now, so you can
switch it on later without reinstalling.

**7 · Confirm**: the page lists every partition as **ERASED**, **KEPT** or
**SHARED**. The installer has written nothing up to this point. Type `ERASE`
and start the install. You confirm the disk itself, not its name: the installer
records each device's serial, size and partition IDs on this page and checks
them again immediately before the first write, so it cannot erase a drive
swapped in meanwhile in place of the one you confirmed.

If you encrypted the disk, the final screen prints a **recovery key** and will
not let you reboot until you tick that you have written it down. The key opens
the disk when the passphrase will not, including when the keyboard produces the
wrong characters, and its letters sit in the same place on nearly every layout.
The last page also offers to save a copy on **another** USB stick. Keep that stick
away from the computer.

---

### Step 6: First boot

How long the installation takes depends mostly on how fast the stick is. When it
finishes, remove the stick and reboot.

If you set a Secure Boot password, a blue **MOK management** screen appears
first. The firmware uses it to confirm a person is physically present, and it
appears only once:

> **Enroll MOK → Continue → Yes →** type that password **→ Reboot**

Then log in with the account you created. The first login needs no network.

---

### If something goes wrong

The installer never leaves you at a blank screen: it prints what failed and
drops to a root shell. Photograph the screen; that is usually enough to
diagnose the failure.

- <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>F2</kbd> gives a login: `root` / `rime`
- Logs: `/var/log/rime-install.log` and `/var/log/rime-installer-launch.log`
- The installer writes nothing to any disk until you type `ERASE`, so a failure
  before that point has changed nothing

Please open an issue with the photograph or the log.

### Known limitations

- **USB Wi-Fi adapters needing out-of-tree drivers** (RTL8812AU / 88x2bu /
  8188eu) do not work in the installer. Installing does not need them.
- **Captive-portal Wi-Fi** (hotel/airport sign-in pages) cannot be completed:
  the installer has no browser. Connect after installing.
- **Tablets with no physical keyboard** cannot complete the account step; the
  installer has no on-screen keyboard yet.

### Building the ISOs yourself

One command makes the ISO from a published release. It verifies the release's
signatures, writes the ISO with its checksum and publishes nothing. Name the
newest release, or give any release's manifest digest (`sha256:...`):

```sh
installer/build-offline-iso.sh 2026.12.31.3
```

It needs about 40 GB free; the top of the script lists the tools. [docs/nixos/installer.md](docs/nixos/installer.md)
describes the ISO, and `.github/workflows/build-offline-iso.yml` builds the
published one: it starts the finished file three ways without a network, and
GitHub then signs where it was built.

The ISOs of the image-based edition still come from `installer/build-live-iso.sh`
and `.github/workflows/build-installer-iso.yml`; see
[docs/image-edition.md](docs/image-edition.md#building-its-isos).

## Updating

```sh
rime update --check       # is there a newer release? installs nothing
sudo rime update          # the newest release, then your apps and firmware
sudo systemctl reboot     # when the update says a restart is needed
sudo rime rollback        # go back to the previous system at the next start
```

An update downloads only the parts that changed and checks every one against the
signed release. What can safely switch over does so at once; the rest, such as a
new kernel or graphics driver, waits for the restart. `rime live status` shows
which is which. You can also pick an older system from the boot menu.

Rime keeps the newest three systems and the one you started, and removes older
ones. `sudo rime pin` keeps the one you are running. To stay on one release, use
`sudo rime update --pin RELEASE`, and `sudo rime update --unpin` to follow new
releases again.

There is one update channel today, **edge**: every release, as soon as it is
published.

### If your Rime is older

Before this, Rime was an image built on Fedora. To see which one you have:

```sh
grep ^ID= /etc/os-release     # ID=nixos is the current one
```

Anything else is the image-based edition. It keeps getting updates through
`sudo rime update`; an end date will be announced at least 30 days before.
[Moving an older install](https://rimeos.com/docs/nixos)
explains how such a computer moves to the current one, and
[docs/image-edition.md](docs/image-edition.md) covers its updates, packages and
ISOs. You can also back up your files and install from the ISO above.

## Installing software

```sh
rime search wireshark              # Rime's catalogue and Flathub
sudo rime install htop             # a name from the catalogue
sudo rime install org.gimp.GIMP    # an application ID installs the Flatpak
sudo rime remove htop
rime resolve obs-studio            # where a name would come from, and why
rime pkg list                      # what you installed
sudo rime pkg rollback             # the previous set of apps
```

`rime install` looks in Rime's catalogue first, then on Flathub. The catalogue
holds command-line tools (`neovim`, `android-tools`), apps (`wine`, `helium`,
`gimp`, `discord`), the extra desktops, and parts of the system (`steam`,
`podman`, `qemu`). A part of the system arrives with the next `sudo rime update`,
so run that straight after. The catalogue's own apps are signed by Rime, others
come from Flathub, and Claude Code comes from npm.

It takes no `.rpm`, `.deb` or AppImage files. An AppImage runs as it is: make it
executable and start it. For software that is on neither list, use a capsule, a
container that sees your home folder:

```sh
sudo rime install podman           # once
sudo rime update                   # brings podman
rime env create fedora
rime install --source capsule NAME
```

## Coding agents as an OS workload

`claude`, `opencode`, `codex`, `gemini` and anything else you already run keep
working as they do. Rime adds what sits underneath: the terminal they run on,
the confinement they run inside, and the project state around them. It is off
until you turn it on.

```sh
rime agent enable                   # once per user
rime agent run                      # start an agent here
rime agent run "fix the failing tests"
rime agent list                     # what is running
rime agent attach                   # back to a session
rime agent diff                     # what it changed
```

In the fish shell, `a`, `al`, `aa` and `ad` are short for the last five.

Rime creates the PTY and then execs the ordinary agent binary inside it, so the
agent needs no changes. A daemon owns the terminal instead of your shell, so
closing the window does not kill the work. Detach with **ctrl-]** and reattach
from anywhere, including from the phone app.

Two daemons, split on purpose: `rime-agentd` is per-user and unprivileged and
handles untrusted model output; `rime-secretd` is the only root piece, holds
credentials, and has no verb that returns one. Sessions run in a bubblewrap
sandbox with `/` read-only and the home masked; the working directory is
writable. [docs/agent-runtime.md](docs/agent-runtime.md) is the reference.

## The AI desktop apps

ChatGPT, Claude Desktop and Claude Code are one command away:

```sh
sudo rime install chatgpt
sudo rime install claude-desktop
sudo rime install claude-code       # installed for your own user
```

## Closing the lid without stopping the work

A laptop with live work in it keeps going when you shut the lid, VPN and all. A
laptop with nothing running suspends as it always did. You do not pick between
those; the machine measures which case it is in. Three things still take it
down with the lid shut (heat, a battery floor, or you), and each says which one
fired; the first two checkpoint first.

```sh
rime lid status     # what the policy sees, and what it would do now
rime lid explain    # the same decision with every input that produced it
rime lid report     # what the last closed period actually did
rime lid pin on     # keep working on a close, whatever is running
rime lid pin auto   # hand the decision back to the measurement
```

[docs/lid.md](docs/lid.md) has the full verb list and the guard thresholds.

## The phone app

Rime Remote pairs a phone with one of your machines, over your network or
through a relay when you are away from it, and lets you watch and drive what is
running on it: agent sessions, approvals, and a real terminal. It talks only to
machines you have paired by scanning a QR code off their screen. There is no
account and no server of ours in the middle.

The APK goes to the same
[Releases page](https://github.com/AndreNijman/apex-os/releases) as the ISO, <!-- rime-rename: keep: GitHub redirects the old repository name -->
under its own `android-v<version>` tags, with a `.sha256` beside it. Each release
explains, for somebody who has never sideloaded an app, what Android will ask
and how to answer it.

One certificate signs every Rime Remote APK, and this is its SHA-256
fingerprint:

<!-- fingerprint:begin -->
9b2418f3cd37ba2ae83cdaeec5068280e02dc64135fdb1bb9fcb247326a66c67
<!-- fingerprint:end -->

`apksigner verify --print-certs rime-remote-<version>.apk` prints the
certificate that signed your download; it must be that value. (`UNSET` in that
block would mean no signing key exists and no release can be cut.) From then on
Android enforces the same thing: it will not install an update signed by any
other key over it.

Once installed, the app keeps itself current: it checks the Releases page and
offers the update, and Android still shows its own install prompt before it
replaces anything. On the machine, `rime remote status` says whether the
service is running and which protocol version it speaks. Pairing is
`rime remote pair`.

[docs/android-app.md](docs/android-app.md) covers how the release is built, how
the version is derived, and what happens when the app and the machine are
different ages. [docs/android-signing.md](docs/android-signing.md) covers the
signing key: who holds it, why GitHub is not its backup, and how to rotate it.
[docs/remote.md](docs/remote.md) covers the app itself.

## Repository layout

| Path | Contents |
|------|----------|
| `flake.nix`, `nix/` | The system: packages, modules, tests, the release and the installer's Nix side |
| `installer/` | The ISO build, the install engine and its window |
| `windows-installer/` | An installer app for Windows |
| `rimed/` | The Rust workspace: rimed, the `rime` CLI, and the agent, secret, backup and remote daemons |
| `files/` | Desktop, branding and system files, used by both editions |
| `config/sysprofiles/` | Hardware tuning profiles |
| `android/` | Rime Remote, the Android client |
| `relay/` | The Cloudflare Worker Rime Remote uses when you are away from your network |
| `tests/` | Tests that are not part of the flake |
| `tools/` | Developer tools: `check.sh` runs the checks your change needs |
| `docs/` | Documentation; `docs/nixos/` for the current system |
| `Containerfile.*`, `kernel/`, `signing/` | The image-based edition ([docs/image-edition.md](docs/image-edition.md)) |
| `.github/workflows/` | CI: checks, releases, ISOs |

## Status

Releases are published as they pass their checks, and
[rimeos.com/updates](https://rimeos.com/updates) lists them with what changed.

**rimed.** The `rimed/` cargo workspace ships `rimed-core` (fingerprint, layered
profile selection, tier engine, `SysWriter`), the `rimed` daemon (frozen
`org.rimeos.Rimed1` D-Bus API, AC/battery auto-switch, gated RyzenAdj EC-defeat
loop, Prometheus metrics on 127.0.0.1:9723), the `rime` control CLI, and the
agent, secret, backup and remote daemons beside them. The six system profiles
live in `config/sysprofiles/`. The frozen D-Bus contract is in
[docs/rimed-dbus.md](docs/rimed-dbus.md).

The development notes for each milestone record what happened then; they do
not describe the tree today:
[m0](docs/m0-results.md) (spikes) ·
[m1](docs/m1-notes.md) (first production image; its per-edition tables predate
the one-image merge) ·
[m3](docs/m3-notes.md) (rimed v1) ·
[m6](docs/m6-notes.md) (real fan control, game orchestration) ·
[p1](docs/p1-progress.md) · [p2](docs/p2-progress.md) ·
[p3](docs/p3-progress.md) · [p4](docs/p4-progress.md) (three editions become
one) · [experiments](docs/experiments.md).
