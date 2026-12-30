# Other desktops, Rime Settings, quick toggles and power profiles on NixOS (design)

Status: **piece 1 (desktops) built on `nix/desktops`; as built in §12. Piece 2 (Rime Settings, quick toggles) not
started.** Andre (2026-11-03): *"with the rime nix release there should also be first party
support for other desktop environments, gnome, kde etc, if a user installs them they can instantly use them. and make
the rime settings an actual app for them to control when theyre not running an environment that has rime shell"*;
*"gaming mode and those important things will show up in like gnome quick access too. all power profiles in desktops
should use the rime power profiles"*; *"dont ask me any questions figure it out yourself"*. Every choice below was
made here and carries its reason. Two build pieces follow from it (§10).

Facts marked **(checked)** were read in rime-os `df8a25051` (`feat/nixos`), rime-shell `90f4d49a` (`feat/nixos`), the
pinned nixpkgs `1c89083` (source `/nix/store/cm5m4hjjh37s6z82rwa0vhkbcga3m8bq-source`), or measured on 2026-11-03 in
the `rime-nix` container (Nix, `--max-jobs 2 --option cores 4`, substitutes from cache.nixos.org, no local compiles).
The measurement inputs and outputs are in `/var/lab/rime-nix/artifacts/desktops/` (`measure.nix`, `measure-sizes.txt`,
`dry-*.log`, `unit-diff.txt`, `unit-content-diff.txt`, `opts.json.txt`, `toplevels.txt`). Facts marked
**(not verified)** were not, and each has a test in §8.

Contents:

1. [Decisions in one table](#1-decisions-in-one-table)
2. [Which desktops, and the one-entry mechanism](#2-which-desktops-and-the-one-entry-mechanism)
3. [How a desktop reaches a machine](#3-how-a-desktop-reaches-a-machine)
4. [Coexistence rules](#4-coexistence-rules)
5. [Rime Settings, the app](#5-rime-settings-the-app)
6. [Quick toggles in GNOME, KDE and COSMIC](#6-quick-toggles-in-gnome-kde-and-cosmic)
7. [Power profiles: rimed serves the power-profiles-daemon API](#7-power-profiles-rimed-serves-the-power-profiles-daemon-api)
8. [Tests and mutants](#8-tests-and-mutants)
9. [Disk floors and the installer](#9-disk-floors-and-the-installer)
10. [Work split, order and shared files](#10-work-split-order-and-shared-files)
11. [What is not proven here](#11-what-is-not-proven-here)
12. [As built (piece 1, desktops)](#12-as-built-piece-1-desktops-branch-nixdesktops)

---

## 1. Decisions in one table

| # | Decision | Reason (details in the section named) |
|---|---|---|
| D1 | GNOME 50.4, KDE Plasma 6.8.2 and COSMIC 1.11.0, from nixpkgs' own modules. Xfce is the worked example of "one more entry", not shipped. | §2: the three are the desktops people ask for by name and nixpkgs maintains their modules; Xfce's Wayland session is experimental. |
| D2 | A desktop is a **catalogue feature** (class 1, like `gaming`), turned on by a switch file. The release prebuilds every variant. No local build, ever. | §3.1: the variant machinery, the signed manifest and the cache already exist and are tested (`checks.update-e2e` installs `plain-gaming` live from the same release). |
| D3 | ~~One other desktop at a time (16 variants).~~ **Superseded 2026-12-14: any combination.** GNOME, KDE Plasma and COSMIC may all be installed together, beside Rime's own sessions; the release builds every subset of the offered features, 2^5 = **32** variants. | §3.2: two desktops on one machine is what people did (install GNOME, then try KDE) and the refusal left them stuck; measured in §12.13, the 32-variant release fits hosted CI once every reader of all variants evaluates one system at a time. |
| D4 | `rime install gnome` installs the **same release's** GNOME variant from the saved, re-verified manifest, live, without a reboot; it never moves the channel. `rime remove gnome` does the reverse. | §3.4: adding a desktop must not slip in a kernel update. |
| D5 | The activation classifier learns: `systemd-udevd.service` and `geoclue.service` are restart-safe (one VM test each), and a unit present in only one of the two systems may start or stop. | §3.5: measured: those are the only restarts a desktop install causes; without this every install degrades to "at next restart". |
| D6 | power-profiles-daemon is **not run**. rimed owns `org.freedesktop.UPower.PowerProfiles` and `net.hadess.PowerProfiles` and maps them 1:1 to its tiers. system76-power is forced off. | §7: GNOME, KDE, COSMIC and Quickshell all read that API; rimed already writes platform_profile/EPP itself, so PPD today is a second writer of the same files. |
| D7 | Rime's session-only environment (`QT_QPA_PLATFORMTHEME=qt6ct`, `ELECTRON_OZONE_PLATFORM_HINT`) moves out of `environment.sessionVariables` into Rime's own sessions. | §4: measured: COSMIC does not even evaluate with it global, and it would theme Plasma with qt6ct. |
| D8 | The greeter stays the display manager for every desktop; it passes `XDG_SESSION_TYPE`, `XDG_CURRENT_DESKTOP` and `XDG_SESSION_DESKTOP` from the session file. GDM and SDDM stay off. | §4.1. |
| D9 | Rime Settings is a second Quickshell config in the rime-shell tree (`settings.qml` beside `shell.qml`), a `FloatingWindow` (xdg_toplevel) with app id `org.rimeos.Settings`, single instance, reusing the Shell's pages that do not need Hyprland. Inside a Rime session its launcher opens the Shell's Nexus instead. | §5: GNOME has no layer-shell; the pages import relatively, so the entry must live in the same tree. |
| D10 | Quick toggles: Gaming (Daily/Gaming), Update (available/apply/restart) and an "Open Rime Settings" entry, in a GNOME Shell Quick Settings extension, a Plasma 6 system-tray plasmoid and a COSMIC panel applet. Power profiles are NOT duplicated there: each desktop's native power UI drives rimed (D6). | §6. |
| D11 | rimed gains two additive D-Bus surfaces the toggles need: `Mode.Set(s)` + `Mode.Active`, and an `org.rimeos.Rimed1.Updates` interface. Every property the toggles read emits `PropertiesChanged`. | §6.2: no CLI polling; one implementation of "set the mode" instead of three copies of `rime mode set`'s composition. |
| D12 | gnome-keyring stays the one Secret Service in every desktop; KWallet's Secret Service API is turned off. | §4.4: two owners of `org.freedesktop.secrets` was the bootc keyring lesson. |
| D13 | The installer does **not** offer a desktop. It says in one line that GNOME, KDE Plasma and COSMIC can be added later. | §9: smallest install, no new installer matrix, and adding one later is live anyway. |
| D14 | Floors per desktop variant = measured base + measured desktop delta (the model `floors.nix` already uses for virtualization), published per variant; no published variant may fall back to `floor_for`'s "largest contained floor". | §9: that fallback is a lower bound. |
| D15 | GNOME's remote desktop, rygel, user share, initial setup, Software, Tour and Web are off; Plasma's Discover is excluded. | §4: network sharing surfaces stay off on a machine with rime-firewall; Rime is the app store (`rime install`, Flatpak). |

---

## 2. Which desktops, and the one-entry mechanism

**In scope (checked versions at the pin):** GNOME (gnome-shell 50.4, `services.desktopManager.gnome`), KDE Plasma 6.8.2
(`services.desktopManager.plasma6`), COSMIC 1.11.0 (`services.desktopManager.cosmic`). nixpkgs maintains these modules
and their sessions; Rime adds policy, never a fork of the module.

**The mechanism.** A new file `nix/desktops/default.nix` is a table, one entry per desktop:

```nix
gnome = {
  title = "GNOME";
  summary = "GNOME 50 desktop (GNOME Shell, Files, Settings)";
  aliases = [ ];                       # catalogue names that also mean this desktop
  sessions = pkgs: [ pkgs.gnome-session.sessions ];   # what rime.desktop.extraSessions gets
  sessionIds = [ "gnome" ];            # must equal the packages' passthru.providedSessions (checked by eval)
  desktopNames = [ "GNOME" ];          # XDG_CURRENT_DESKTOP; must match the session file's DesktopNames
  config = { pkgs, lib, ... }: {       # applied under mkIf rime.desktops.gnome.enable
    services.desktopManager.gnome.enable = true;
    services.gnome.gnome-initial-setup.enable = false;
    services.gnome.gnome-remote-desktop.enable = false;
    services.gnome.rygel.enable = false;
    services.gnome.gnome-user-share.enable = false;
    environment.gnome.excludePackages = with pkgs; [ gnome-tour epiphany gnome-software ];
  };
};
kde = { title = "KDE Plasma"; aliases = [ "plasma" ]; sessions = pkgs: [ pkgs.kdePackages.plasma-workspace.sessions ];
        sessionIds = [ "plasma" ]; desktopNames = [ "KDE" ];
        config = { pkgs, ... }: { services.desktopManager.plasma6.enable = true;
                                  environment.plasma6.excludePackages = [ pkgs.kdePackages.discover ]; }; };
cosmic = { title = "COSMIC"; sessions = pkgs: [ pkgs.cosmic-session ]; sessionIds = [ "cosmic" ]; desktopNames = [ "COSMIC" ];
           config = { lib, ... }: { services.desktopManager.cosmic.enable = true;
                                    services.system76-scheduler.enable = lib.mkForce false; }; };
```

`nix/modules/desktops.nix` turns the table into options `rime.desktops.<id>.enable`, applies each entry's `config`
under `mkIf`, appends `sessions` to `rime.desktop.extraSessions`, and applies the shared rules of §4 when any entry is
on. `nix/catalogue/catalogue.nix` reads the same table: each entry becomes a feature (`option = [ "rime" "desktops"
<id> "enable" ]`, `offered = true`, `group = "desktop"`) and a class 1 toggle `<id> = { kind = "toggle"; feature =
<id>; }` plus one toggle per alias. `nix/release/variants.nix` and `floors.nix` read it too (§3.2, §9).

**Why sessions go through `rime.desktop.extraSessions`:** `desktop.nix` sets `services.displayManager.sessionPackages =
lib.mkForce ([ rimeSessions ] ++ cfg.extraSessions)` **(checked, desktop.nix:405)**, so a desktop module's own
`sessionPackages` never reaches the greeter. Measured: with the entry's `sessions` in `extraSessions`, the session
names are `hyprland niri rime-labwc rime-safe-graphics gnome` (resp. `plasma`, `cosmic`) **(checked, opts.json.txt)**.

In `nix/desktops/default.nix` the three entries' `sessions` are small wrappers around the packages above, not the
packages themselves. Each adds the logo the login screen draws beside the name: it copies GNOME's foot (Adwaita),
Plasma's symbolic mark (Breeze Dark) or COSMIC's start-here icon (cosmic-icons; COSMIC ships no logo), made white,
into the wrapper and points `Icon=` at the copy, so a machine without the desktop carries none of them.
`plasmaSession` also names the entry "KDE Plasma" (Plasma ships "Plasma (Wayland)"), and `cosmicSession` wraps
COSMIC's `Exec`. `checks.greeter-sessions-desktops` reads every name and logo off the greeter in a VM with all three installed.

**Adding a desktop is one entry plus one measured number** (its closure delta, §9; `checks.release-plan` refuses an
offered desktop without one). Xfce, as the worked example:

```nix
xfce = { title = "Xfce"; sessions = pkgs: [ (pkgs.writeTextDir "share/wayland-sessions/xfce-wayland.desktop" ''
           [Desktop Entry]
           Name=Xfce (Wayland)
           Exec=startxfce4 --wayland
           DesktopNames=XFCE
         '' // { providedSessions = [ "xfce-wayland" ]; }) ];
         sessionIds = [ "xfce-wayland" ]; desktopNames = [ "XFCE" ];
         config = { ... }: { services.xserver.desktopManager.xfce = { enable = true; enableWaylandSession = true; }; }; };
```

nixpkgs has `enableWaylandSession` ("the experimental Xfce Wayland session", labwc) **(checked, xfce.nix:85)**. The
greeter only lists `wayland-sessions` (§4.1), which is why the example uses that session; an X11-only desktop would
also need an X11 launch path in the greeter, which this design does not add. Xfce is not shipped because upstream
calls its Wayland session experimental.

---

## 3. How a desktop reaches a machine

### 3.1 Features, switch files and variants (what exists)

`rime install steam` writes `/var/lib/rime/switch/rime-feature@gaming.target.on`; the switch files are the only input
for which variant a machine installs; `variant::choose` takes the largest subset of the switched-on features the
release builds and reports the rest as waiting; `checks.update-e2e` proves a machine switching gaming on and the
**same release** installing `plain-gaming` live **(checked, update-e2e.nix "the switch files pick the variant")**. A
desktop uses exactly this. No local evaluation or build happens on the machine: the release manifest names the
variant's toplevel and every path's narHash, the client substitutes them, binds each narHash, sets the profile and
activates.

Feature ids are one word (`gnome`, `kde`, `cosmic`) so variant names stay readable: `plain-gaming-gnome`,
`plain-gnome-virtualization`. Names are the sorted features joined by `-` on both sides (variants.nix `name`,
variant.rs `name`) **(checked)**; nothing parses a name back into features.

### 3.2 Combinatorics (honest)

Features offered after this work: gaming, virtualization, gnome, kde, cosmic.

| Rule | Variants | Growth |
|---|---|---|
| **any combination (chosen 2026-12-14; D3 superseded)** | 2^5 = **32** | doubles per offered feature |
| one other desktop at a time (2026-11 to 2026-12-14) | 4 x 4 = 16 | +4 per desktop |

`variants.nix` builds every subset of the offered features. `rime install kde` on a machine with GNOME installed (or
only switched on, waiting for a release that carries it) installs KDE Plasma beside it; `rime remove gnome` removes
GNOME and keeps KDE Plasma. Nothing refuses a second or third desktop, and no desktop is ever removed implicitly.

**The cost of doubling, and where it stops.** Each offered feature doubles the release: a sixth feature is 64 legs.
At 32 the release is one wave of 32 hosted legs (`max-parallel: 32`, updates-and-release.md §7); the anti-cheat
entry's 16 gaming twins (a feature that `requires` gaming, anticheat.md) make it 48 and two waves. The variant set is
not the limit any more for evaluation (each reader evaluates one system at a time, §12.13) but for build minutes and
cache assets: a next feature should be weighed against making desktops runtime-gated in one system instead.

**`choose()` priority.** With full coverage no release lacks a combination, but a later release can drop a desktop.
Today's tie-break is size, then lexical order, so a machine with gaming + virtualization + gnome on a release without
`plain-gaming-gnome-virtualization` would get `plain-gaming-gnome` and park virtualization (its VMs gone because a
desktop was added). New rule: among the largest subsets, prefer the one that keeps every switched-on non-`desktop`
feature; a desktop is the thing that waits. Unit test: exactly that triple, release has `plain-gaming-gnome` and
`plain-gaming-virtualization` → picks `plain-gaming-virtualization`, `gnome` waiting.

### 3.3 Measured size and CI cost

Closures (NAR bytes, from the store DB, `measure-sizes.txt`) **(checked)**:

| Toplevel | Paths | Closure | Delta vs its base |
|---|---|---|---|
| plain | 1,863 | 10.43 GB | |
| plain + GNOME | 1,985 | 11.54 GB | +166 / -44 paths, **+1.111 GB** |
| plain + KDE Plasma | 2,206 | 12.86 GB | +378 / -35 paths, **+2.424 GB** |
| plain + COSMIC | 1,919 | 12.95 GB | +85 / -29 paths, **+2.520 GB** |
| plain + all three (plain-cosmic-gnome-kde) | 2,359 | 16.26 GB | +5.829 GB |
| plain-gaming | 2,164 | 12.63 GB | |
| plain-gaming + GNOME | 2,285 | 13.74 GB | +1.111 GB (same as on plain) |
| plain-gaming + KDE | 2,507 | 15.06 GB | +2.424 GB (same as on plain) |

The desktop delta is the same on plain and on gaming (to 0.07 MB), so floors can add it (§9). The three desktops share
almost nothing new (GNOME/KDE: 15 paths, 0.20 GB).

Download on a machine that has plain (dry run against the local store, which holds plain): GNOME 111 paths, **264.6
MiB download / 881 MiB unpacked**; KDE 329 paths, **880.6 MiB / 2.2 GiB**; COSMIC 52 paths, **902.3 MiB / 2.3 GiB**
**(checked, dry-*.log; an upper bound for the store paths not already present locally, so treat as approximate)**.

**What Rime must build and publish per desktop variant** (outputs of the derivations the dry run would build that are
in the closure): GNOME 49 paths 51.4 MB, KDE 40 paths 60.2 MB, COSMIC 31 paths 33.4 MB, gaming+GNOME 55 paths 80.5 MB
**(checked)**. They are NixOS glue (system-path, X11-fonts, hwdb.bin, fontconfig, units, etc). Every desktop package
comes from cache.nixos.org: the GitHub cache backend serves only Rime-built paths and the manifest binds narHash for
all of them (updates-and-release.md §18) **(checked)**. A full release adds 12 variants x 30-80 MB of glue, about
0.7 GB unpacked, and roughly 600 narinfos/assets; the publish tool already rolls over at GitHub's 1,000 assets per
release (§18) **(checked)**.

**Build time:** each variant evaluates in 5-6 s; building a toplevel whose inputs are cached took 39 s (GNOME), 89 s
(KDE) and 158 s (COSMIC) on katana including the downloads, 14-16 s for a second variant of the same desktop
**(checked, build-all.txt)**. Estimate for the release `build` job: +15 min for 12 variants.

**Disk on the build runner:** the union of plain, plain-gaming, the three desktops, gaming+GNOME, gaming+KDE and all
three is **2,913 paths, 18.80 GB** **(checked)**; with virtualization (+0.65 GB) and COSMIC on gaming, about 19.5 GB.
The release no longer builds that union on one runner. `nix-release.yml` builds one variant per hosted job (a matrix
generated from `nix/release/variants.nix`, updates-and-release.md §7), so a job holds one closure (the largest
measured here is 15.06 GB) next to the base job's stage. A hosted `ubuntu-24.04` runner had **114 GB available** after
the workflow's "Free disk for the closure" step (run 49252810996, 2026-12-14); the "about 14 GB free" this section
used to cite was never measured. Every variant is in every release or the release is not published (`check-stage` in
the assemble job, `refuse_incomplete` in `publish`): there is no hosted-fallback release that leaves the desktop
variants out.

### 3.4 `rime install <desktop>` and `rime remove <desktop>`

`rime install gnome` (root; refuses without, like `rime update`):

1. Catalogue lookup: `gnome` (or alias) → feature `gnome`, group `desktop`.
2. ~~Another desktop switched on → refuse by name (§3.2).~~ Superseded 2026-12-14 (D3): any number of desktops may
   be on, and nothing refuses a second one (`check_install`, desktop.rs).
3. Floor: the exact floor of the variant it would select (§9), against the filesystem holding `/nix`; refuse below it.
4. Write `rime-feature@gnome.target.on` (`gnome` on one line, as the existing toggles do).
5. **Same-release install.** Read the running release from `/var/lib/rime/releases/<id>/` (`save_release` writes
   `manifest.json`, `digest`, `verified` there, update.rs:632 **(checked)**). If that manifest names the target
   variant: run `os_step` with `Pointer::Take { digest: <saved>, release: <running> }` instead of `fetch::channel`.
   The manifest is fetched again **by that digest** and verified again (`fetch::manifest`, the trust gate), so a
   tampered local file proves nothing; the channel is never read, so no newer release slips in. Then the usual plan →
   headroom → fetch → bind → profile → boot entry → classify → live switch.
6. If the running release builds no such variant (a release from before the matrix, §3.3): keep the switch
   and print the existing message: selected; `sudo rime update` installs it when a release carries it.
7. Success says: "GNOME is installed. Log out and choose GNOME at the login screen." The greeter reads
   `/etc/rime/wayland-sessions/*.desktop` when it starts **(checked, GreetContext.qml)**; the next logout starts it
   again, so the session is there with no reboot.

`rime remove gnome`: delete the switch file, then the same-release install of the variant without it. If a session of
that desktop is live (`loginctl` sessions whose `Desktop` is one of the entry's `sessionIds`), the new system is
installed **for the next boot only** and the message says so ("you are logged in to GNOME; it is removed when you
restart"). Otherwise it is live. User files (`~/.config`, `~/.local/share`) are left alone and the message says that
too. Store space returns when the old generation is pruned by Rime's existing generation policy, not at once.

**Any desktop's session holds both back (2026-12-15).** Since several desktops can be installed together, `rime
install` and `rime remove` of a desktop install for the next boot only while a session of ANY desktop in the catalogue
is open (GNOME, Plasma, COSMIC: `waits_for_restart`, desktop.rs), and also when the sessions cannot be read. Rime's
own sessions (Hyprland, niri) do not hold them back. Switching the system under another desktop's session is not
proven to leave that session working: the classifier lets units only one system has start and stop (§3.5) and rule 6
does not ask other desktops' sessions, so nothing else would stop it. `checks.desktops-together-install` logs in to
Plasma and asserts that `rime remove gnome` and then `rime install gnome` change neither the running system nor
kwin_wayland's and plasmashell's processes, and that the session stays active.

**The update that follows keeps the rule.** After such a remove, the profile holds the system without that desktop and
the running system still has it. A plain `sudo rime update` (or the Update button, which runs `rime-update.service`)
then found the profile's system installed and not running and switched to it live, under the session. The update path
now compares the desktops the running system carries with the target's (each system's own catalogue, `in_system`) and,
when they differ while a GNOME, Plasma or COSMIC session is open or the sessions cannot be read, installs for the next
restart and says why (`desktops_hold_back`, update.rs; `update_waits`, desktop.rs). An update that keeps the desktops
is not held back. Removing a desktop and installing it again before the restart leaves the running system the one
installed: the update says nothing waits for a restart, and status.json says `remaining` `nothing`.
`checks.desktops-together-install` asserts both while logged in to Plasma.

`rime remove` of a desktop that is the remembered greeter session: the greeter already ignores a remembered session
that is no longer installed **(checked, GreetContext.qml "A remembered session wins — WHILE IT IS STILL INSTALLED")**.
`checks.desktops-together-install` restarts with `last-session` naming GNOME after GNOME was removed: the greeter
preselects Hyprland, its named default, and the typed login starts Hyprland.

### 3.5 Live, not "at next restart": the classifier

`switch-to-configuration test` runs only when the classifier says Switch. Rule 3 forces Boot for any restart outside
`RESTART_SAFE_UNITS = [rimed.service, rime-remoted.service, polkit.service]` or reload outside `[dbus-broker.service]`
**(checked, activation.rs:19-24, 228-242)**. Measured unit diffs between plain and each desktop (content, not store
path, `unit-content-diff.txt`) **(checked)**:

| | system units whose content changes | added | user units |
|---|---|---|---|
| GNOME | dbus-broker (reload, safe), polkit (safe), **systemd-udevd**, **geoclue** | accounts-daemon, colord, gnome-remote-desktop (off by D15), configure-printer@ | dbus-broker; 72 added (gnome-session, gsd-*) |
| KDE | dbus-broker, polkit, **systemd-udevd** | accounts-daemon, drkonqi-coredump-processor@, configure-printer@ | dbus-broker, nixos-activation (changed), nixos-rebuild-sycoca (added) |
| COSMIC | dbus-broker, polkit | accounts-daemon | dbus-broker; cosmic-session.target, cosmic portal |

udevd restarts because its restart trigger is the rules directory (`udev.nix:535`, `stopIfChanged = false`)
**(checked)**; geoclue because its trigger names its config. Kernel, initrd, modules and kernel parameters are
identical across all variants **(checked, artifacts boot-facts.txt)**, so rule 1 never fires.

Changes (desktops piece):

- `RESTART_SAFE_UNITS` += `systemd-udevd.service` (a udevd restart keeps every device; it re-reads rules) and
  `geoclue.service` (a location daemon; clients reconnect). One unit, one VM test each, as the file's own rule says.
- **Units present in only one of the two systems** may start (install) or stop (remove) without forcing Boot.
  `update.rs` lists `etc/systemd/{system,user}` of both toplevels and passes the symmetric difference to `Inputs`;
  rule 3 ignores stops of those. Without it, `rime remove gnome` stops accounts-daemon and is Boot-class.
- **Why only the first desktop added, or the last removed, goes live** (what Settings → Desktops tells the user).
  Every desktop enables accounts-daemon, and nixpkgs sets its unit's `XDG_DATA_DIRS` to
  `${config.system.path}/share` (`nixos/modules/services/desktops/accountsservice.nix`, line 50 at the pinned
  rev). `system.path` holds every installed package, so between two systems that both have a desktop the unit's
  content differs, `switch-to-configuration` restarts accounts-daemon, and rule 3 makes the change Boot-class. Only
  when one side has no desktop is accounts-daemon a one-sided unit (above), and only then can the change go live.
  This is read from the module and the classifier, not measured on a machine with two desktops: the VM test that
  adds a second desktop, `desktops-together`, is not in CI (§12.15). Separately, `rime install|remove` of a desktop
  never switches the running system while a GNOME, KDE Plasma or COSMIC session is open (`waits_for_restart`,
  desktop.rs).
- The KDE user unit `nixos-activation.service` change: measured by the VM test; if dry-activate restarts it, it joins
  the user-unit allowlist with its own test.
- **Rule 6 and non-Rime sessions.** Rule 6 defers when a session is locked or its lock state is unknown and the switch
  would restart the Shell. A GNOME session has no Rime Shell, so "unknown" there must not count: only sessions that
  run Rime Shell (the Shell IPC answers, or a quickshell process with the shell path) are asked. Without this every
  Shell update defers while anyone is logged in to GNOME.

---

## 4. Coexistence rules

| Area | Rule | Why / evidence |
|---|---|---|
| Several desktops (D3 superseded) | Any combination is one system. Three conflicts appear only together, and each is resolved where it arises: (1) COSMIC's module sets `qt.platformTheme = "qt5ct"` (mkDefault), which put `QT_QPA_PLATFORMTHEME=qt5ct` in `/etc/set-environment`, and every session rime-greet starts runs `sh -lc`, so Plasma and GNOME beside COSMIC were themed with qt5ct **(checked, eval of plain-cosmic-gnome-kde)**. Rime sets `qt.platformTheme = null` in COSMIC's entry and exports the Qt theme from a wrapper around COSMIC's own session file (`rime-session-cosmic`), so it reaches COSMIC only (qt5ct until §12.17, `xdgdesktopportal` since); an assertion refuses any global Qt theme. (2) GNOME (seahorse) and Plasma (ksshaskpass) both define `programs.ssh.askPassword` at mkDefault, so with both on the option has no value and reading it throws **(checked)**; with both on, GNOME's wins one priority step above mkDefault, beside gnome-keyring (D12). (3) An assertion that rime-greet stays the one display manager (no GDM, SDDM or cosmic-greeter) replaces the at-most-one-desktop assertion. | `checks.desktops-eval` reads all three on every variant; `checks.desktops-together-login` logs in to each desktop on one system with all three. |
| Display manager | greetd + rime-greet for every desktop; GDM/SDDM off. | One login path, one PAM stack, Rime's recovery watchdog. plasma6 configures SDDM but does not enable it; gdm/sddm are false in every variant **(checked, opts.json.txt)**. |
| Session env | rime-greet passes `XDG_SESSION_TYPE=wayland` always, and `XDG_CURRENT_DESKTOP` (DesktopNames, `;` → `:`) and `XDG_SESSION_DESKTOP` (session id) when the file has DesktopNames, through Quickshell's `Greetd.launch(command, environment)` (the overload with a `KEY=VALUE` list exists in quickshell 0.3.2 **(checked, Greetd qmltypes)**). | It launches `["sh","-lc",cmd]` with no environment today **(checked, GreetContext.qml launch())**; gnome-session and portal selection need them. The greeter files are shared with bootc, so the change is additive. Rime's own files: hyprland.desktop has no DesktopNames (gets `XDG_SESSION_TYPE` only); niri, labwc and gaming have `DesktopNames=niri`/`labwc`/`gamescope` **(checked)**, values those sessions already set themselves. The test asserts each Rime session's environment inside the session is the same with and without the change, apart from `XDG_SESSION_TYPE`. |
| Rime-only env | `QT_QPA_PLATFORMTHEME=qt6ct` and `ELECTRON_OZONE_PLATFORM_HINT=auto` move from `environment.sessionVariables` (desktop.nix:646) into Rime's sessions (the session wrappers Hyprland, niri and labwc start from). | COSMIC does not evaluate otherwise: `environment.variables.QT_QPA_PLATFORMTHEME has conflicting definition values: shells-environment.nix "qt6ct", qt.nix "qt5ct"` **(checked)**. KDE evaluates but would export qt6ct globally and theme Plasma with it **(checked, opts.json.txt)**. `sh -lc` sources /etc/profile, so anything global reaches every desktop. |
| GTK defaults | `/etc/xdg/gtk-{3,4}.0/settings.ini` and the dconf `prefer-dark`/Adwaita default stay. | Defaults only; GNOME's Appearance panel and KDE's GTK settings write user values that win. |
| Cursor | Nothing to move: no cursor theme or size is exported globally (no `XCURSOR_*` in `nix/modules/` **(checked)**); each desktop's own cursor settings apply. | |
| Power | PPD off, rimed serves its API (§7); `hardware.system76.power-daemon.enable = mkForce false`; COSMIC's system76-scheduler forced off. | COSMIC's module turns system76-power on when PPD and tuned are off and its applet prefers `com.system76.PowerDaemon` **(checked, cosmic module and applet)**; system76-scheduler would fight rimed's scx/cpuset policy. KDE powerdevil stays (it is the KDE power UI and reads the PPD API). |
| Portals | Upstream portal config per desktop (`configPackages`), Rime's `xdg.portal.config` only for hyprland/labwc/niri **(checked)**. GNOME → gnome+gtk, KDE → kde+gtk(+kwallet), COSMIC → cosmic+gtk, chosen by `XDG_CURRENT_DESKTOP`. | Needs the greeter env row above. |
| Polkit agent | Rime's mate-polkit is started only by Rime's session.lua and its autostart file is `OnlyShowIn=MATE` **(checked)**. GNOME Shell, polkit-kde-agent and cosmic-osd are the agents in theirs. | No duplicate prompts. |
| Secret Service | gnome-keyring (unlocked by greetd's PAM hook) is the one `org.freedesktop.secrets` everywhere. KDE: `/etc/xdg/kwalletrc` `[org.freedesktop.secrets] apiEnabled=false`; no `pam_kwallet` on greetd (plasma6 adds it to `login` only, not greetd **(checked)**; **wrong**: greetd's PAM substacks `login`, so it ran at every greetd login; as built, Rime turns it off in `login`, §12.1). KDE apps using the KWallet API get a wallet that asks once. kwallet-pam's `pam_kwallet_init.desktop` autostart has no ShowIn **(checked)** and will exist in every session once KDE is installed: ship an override with `OnlyShowIn=KDE;`, and the VM tests assert no kwalletd process and one secrets owner (gnome-keyring) in a Hyprland login on a KDE variant. | Two owners of the name was the bootc keyring failure (two daemons, one locked). |
| Network/Bluetooth applets | nm-applet is already `NotShowIn=KDE;GNOME;COSMIC` **(checked)**. blueman's autostart has no ShowIn **(checked)**: ship an override `/etc/xdg/autostart/blueman.desktop` with `NotShowIn=GNOME;KDE;COSMIC;`. | Each desktop has its own NM and Bluetooth UI; two Bluetooth agents fight over pairing. |
| Audio | PipeWire + WirePlumber as today; every desktop is a PipeWire client. | Nothing to change. |
| Input method | fcitx5 everywhere (Rime's `i18n.inputMethod` wins over GNOME's ibus default: `im = fcitx5` in every variant **(checked)**). GNOME: ship the kimpanel extension enabled; KDE: KWin's input method set to fcitx5 (`kwinrc [Wayland] InputMethod`). ibus-daemon must not run. | One input method, Rime's. |
| Screen lock / idle | Each desktop's own locker. Rime's hypridle and Rime lock screen start only from Rime sessions. | They are started by session.lua, not autostart. |
| Notifications / OSD | Rime Shell owns notifications in-process; no session D-Bus activation file for `org.freedesktop.Notifications` exists in the system profile **(checked: none in sw/share/dbus-1/services)**, so gnome-shell/plasmashell/cosmic-notifications own it in theirs. `rime-update-notice` and the GPU/storage notices use `notify-send` and work in any desktop. | |
| Rime Shell | Never autostarted outside Rime sessions: it is started by session.lua / labwc autostart / niri config only **(checked)**. `rime-shell-firstrun` (user, default.target) only seeds files and stays. | |
| Lid | rime-lid's `handle-lid-switch` block inhibitor stays. KDE powerdevil and GNOME settings-daemon may handle the lid themselves; the VM test records `systemd-inhibit --list` per desktop. If a desktop suspends anyway, "keep working with the lid closed" is a documented limit in that desktop, not silently broken. | **(not verified)** |
| Sharing surfaces | D15: GNOME remote desktop, rygel, user share off; Discover and GNOME Software out. | rime-firewall machines expose nothing by default; Rime installs apps. |

**What works inside GNOME/KDE/COSMIC:** `rime` CLI, updates (notices, quick toggle, Settings app), Daily/Gaming mode,
game mode and gamemoded, power tiers through the desktop's own power UI, battery charge limit (Settings app),
firewall, agents (`rime-agentd`), remote (`rime-remoted`), Flatpak, `rime install`, keyring, fcitx5. **What does not:**
the Shell's surfaces (bar, notch, launcher, Nexus, plugins), Hyprland keybinds and window rules, `rime-display-apply`
(Hyprland monitors), the Rime lock screen, live Shell swaps (nothing to swap). Gaming Mode the *session* stays its own
greeter entry.

---

## 5. Rime Settings, the app

**Shape.** `settings.qml` beside `shell.qml` in rime-shell, launched as `quickshell -p <shellDir>/settings.qml` with
`QS_APP_ID=org.rimeos.Settings` (quickshell 0.3.2 reads `QS_APP_ID` and has `-n/--no-duplicate` **(checked, binary
strings)**). Its root is a `FloatingWindow` (xdg_toplevel; the Shell already uses FloatingWindow in
`BatteryWarning.qml` **(checked)**) hosting `SettingsHost` with a page list. It must live in the same tree: the pages
import relatively (`"../../../"`), and the Shell's path contract hashes the config path string (rime-shell.nix
header) **(checked)**, so the app's path is `/run/current-system/sw/share/rime-shell/settings.qml`, a separate instance
from the Shell.

**Why not Nexus as is:** Nexus is a layer-shell `PanelWindow`; GNOME (Mutter) has no wlr-layer-shell, so it cannot
show there.

**Launcher:** `rime-settings [page]` (shipped by the rime-shell package):
- inside a Rime session (the Shell instance answers `qs -c <shellDir> ipc`): open the Shell's Nexus at `page`;
- else, if the app instance runs: `qs -p <settings.qml> ipc call settings open <page>` (raise + switch page);
- else start it. Single instance by `--no-duplicate` plus the IPC call.
`org.rimeos.Settings.desktop`: `Exec=rime-settings %u`, `Icon=org.rimeos.Settings`, `Categories=Settings;System;`,
`StartupWMClass=org.rimeos.Settings`, `X-GNOME-UsesNotifications=true`. GNOME's Settings app list and KDE's launcher
show it.

**Pages.** Kept: Updates, Gaming, Power (new: tiers, auto switch, battery charge limit, from `org.rimeos.Rimed1.Power`
and `.Battery`), Desktops (new, also in the Shell's Nexus: install/remove GNOME, KDE Plasma, COSMIC with size and
floor from `/etc/rime/catalogue.json`), Lid, Privacy, Firewall, Agents, Remote pairing, Remote devices, Data,
Recovery, Blueprint, About. Shell-only (listed by `PageRegistry` with a `shellOnly` flag, hidden in the app):
Appearance, Layout, Display, Input, Keybinds, Misc. The settings piece audits every kept page: a page that runs
`hyprctl` or reads Hyprland IPC is either guarded or moved to shell-only; the test proves no `hyprctl` call happens.

**Privileged actions** go through rimed over D-Bus where rimed has the method (polkit `allow_active=yes` for
power/battery/mode, no prompt), and through `pkexec rime <verb>` otherwise (install/remove desktop, apply update, firewall
changes), with a polkit action `org.rimeos.rime.system` (`auth_admin_keep`, `exec.path` = the system `rime`). The
desktop's own polkit agent shows the prompt.

**Packaging:** the rime-shell package already ships the tree; it gains `bin/rime-settings`, the `.desktop` file and an
icon. It installs from `feat/nixos`'s rime-shell input in every system (also Rime-only ones, where it opens Nexus).

**Shell power service.** `PowerProfileService.qml` polls `org.rimeos.Rimed1 Tier` with busctl every 4 s and sets via
`rime tier` **(checked)**. Once rimed serves the PPD API (§7), it uses Quickshell's own
`Quickshell.Services.UPower.PowerProfiles` (`profile`, `hasPerformanceProfile`, `degradationReason`, `holds`
**(checked, qmltypes)**): event-driven, no polling. It falls back to the busctl path when the bus name is not rimed's:
no owner (a machine on an older rimed) or another daemon's (bootc enables power-profiles-daemon beside rimed), so the
two pieces can land in either order and bootc keeps driving rimed (§12, verification).

---

## 6. Quick toggles in GNOME, KDE and COSMIC

### 6.1 What they show

- **Gaming**: on/off = `Mode.Set("gaming"|"daily")`; subtitle "Game running" while `GameMode.Active`.
- **Update**: hidden when up to date. "Update to <release>" → `Updates.Apply()` (admin prompt by the desktop's agent);
  while installing, progress text; after a boot-class install, "Restart to finish".
- **Open Rime Settings** (`gtk-launch org.rimeos.Settings` / `KIO::ApplicationLauncherJob` / COSMIC launch).
- **Not** a power profile toggle: each desktop's native power UI drives rimed (§7), so a second control would only
  disagree with it.

All three read and write rimed on the system bus only and follow `PropertiesChanged`; a change from the CLI, the
Shell or another desktop shows at once.

### 6.2 rimed D-Bus additions (desktops piece; contract fixed here so the settings piece can build against it)

On `org.rimeos.Rimed1`, `/org/rimeos/Rimed1`, all additive (the frozen interfaces keep every existing member):

- `org.rimeos.Rimed1.Mode`: + property `Active` (s, `daily`|`gaming`, derived as `rime mode status` derives it),
  + method `Set(s mode)` doing server-side exactly what `rime mode set` composes today (Hold first, then
  SetAutoSwitch/SetTier/GameMode.SetActive), polkit `org.rimeos.rimed.manage-power` (allow_active yes). `rime mode set`
  then calls `Set` (its `RIME_MODE_NO_APPLY` guard stays client-side and first). `Held` and `Active` emit
  `PropertiesChanged`.
- `org.rimeos.Rimed1.GameMode.Active` emits `PropertiesChanged` (the `ActiveChanged` signal stays).
- New `org.rimeos.Rimed1.Updates`: properties `State` (s: `up-to-date|available|downloading|installing|deferred|restart|failed|unknown`),
  `Available` (s, release id or ""), `Running` (s), `Message` (s); methods `Check()` (starts `rime-update-check.service`,
  allow_active yes) and `Apply()` (starts a new `rime-update.service` = `rime update`, polkit
  `org.rimeos.rimed.apply-update`, `auth_admin_keep`; off NixOS it fails with `NotSupported` before polkit is asked,
  because the unit exists only there). rimed fills it from `/run/rime-update/state` and
  `/run/rime-live/status.json` (the files `rime update` writes, mod.rs:36-38 **(checked)**) by inotify.

### 6.3 Where they live and how they are enabled (settings piece, rime-os `nix/integrations/`)

| Desktop | Form | Enabled by | Version guard |
|---|---|---|---|
| GNOME | Extension `rime@rimeos.org` (GJS ES module, `QuickSettings.SystemIndicator` + `QuickToggle`/`QuickMenuToggle`, `Gio.DBusProxy` on the system bus) in `share/gnome-shell/extensions/` | system dconf default `org/gnome/shell/enabled-extensions = ['rime@rimeos.org', 'kimpanel@kde.org']` in the GNOME entry | `metadata.json` `shell-version` = the major of `pkgs.gnome-shell.version` (50), asserted at eval: a nixpkgs bump to 51 fails the build until the extension is checked |
| KDE Plasma 6 | Plasmoid `org.rimeos.quicksettings` (pure QML, `org.kde.plasma.workspace.dbus` `SystemBus`/`Properties`/`SignalWatcher`/`asyncCall`, present in plasma-workspace 6.8.2 **(checked, dbusplugin.qmltypes)**) | `X-Plasma-NotificationArea=true`, `X-Plasma-NotificationAreaCategory=SystemServices`, `X-KDE-PluginInfo-EnabledByDefault=true`: shown in the default panel's system tray | `X-Plasma-API-Minimum-Version: 6.0` |
| COSMIC | Applet `cosmic-applet-rime` (Rust, libcosmic applet API, zbus) | a panel default listing it, placed earlier in `XDG_DATA_DIRS` than cosmic-panel's own default | built against the pinned libcosmic; the applet test runs on each bump |

---

## 7. Power profiles: rimed serves the power-profiles-daemon API

**Why.** Every desktop's power UI talks to PPD's API: gnome-shell's power-profiles menu reads
`org.freedesktop.UPower.PowerProfiles` (`ActiveProfile`, `Profiles` by key `Profile`, `g-properties-changed`; knows
performance/balanced/power-saver), KDE powerdevil does GetAll + PropertiesChanged on the same name and uses
HoldProfile/ReleaseProfile, COSMIC's battery applet uses it when `com.system76.PowerDaemon` is absent **(checked,
sources at the pin)**. Rime's tier ids are already exactly `performance`, `balanced`, `power-saver` **(checked,
tier.rs)**. rimed writes platform_profile and EPP itself (tier.rs, perf.rs, syswriter.rs) **(checked)** and does not
call PPD at all, while `desktop.nix:554` enables PPD "so rimed layers its policy on it": today two daemons write the
same sysfs files. Turning PPD off and serving its API from rimed removes the second writer and makes every desktop's
control a Rime control.

**API served (PPD 0.30, the pinned version; member list read from the binary)** **(checked)**:

`org.freedesktop.UPower.PowerProfiles` at `/org/freedesktop/UPower/PowerProfiles` and `net.hadess.PowerProfiles` at
`/net/hadess/PowerProfiles` (the legacy name without `SetActionEnabled`, `ActionsInfo`, `BatteryAware`):

| Member | rimed behaviour |
|---|---|
| `ActiveProfile` (s, rw) | read: the effective tier (a hold wins, below). write: polkit `org.freedesktop.UPower.PowerProfiles.switch-profile` (allow_active yes), then exactly `Power.SetTier` (same code path; auto-switch is left as it is, so unplugging still follows Rime's AC/battery rule, as `rime tier` does today; with auto-switch on the tier written is the user's pick for the power source the machine is on, kept across AC changes and restarts, `choice.rs`), and **releases every hold** with `ProfileReleased(cookie)` for each, as PPD does. Unknown id → InvalidArgs. |
| `Profiles` (aa{sv}) | one dict per tier the machine has (`Power.Tiers`): `Profile`, `Driver` = `rimed`, `PlatformDriver`, `CpuDriver` (what rimed writes: `platform_profile`, `intel_pstate`/`amd_pstate`). Never `Driver = placeholder` (KDE treats that as "no profiles"). |
| `PerformanceDegraded` (s) | "" or PPD's reasons (`high-operating-temperature`, `lap-detected`) when rimed's own thermal/lap state says performance is capped. |
| `PerformanceInhibited` (s) | "" (deprecated upstream; present for old clients). |
| `HoldProfile(s profile, s reason, s application_id) → u` | polkit `...hold-profile` (allow_active yes); only `performance` or `power-saver`. Holds are tied to the caller's unique bus name and dropped on `NameOwnerChanged`. Precedence as PPD: **any power-saver hold beats every performance hold**. While a hold is active the effective tier is the held one; when the last hold goes, the tier returns to the one chosen before. A release that leaves the holds asking for the same tier writes nothing; a hold never records a tier pick. |
| `ReleaseProfile(u)` | releases the caller's own cookie; `ProfileReleased(u)`. |
| `ActiveProfileHolds` (aa{sv}) | `ApplicationId`, `Profile`, `Reason` per hold. |
| `Actions`, `ActionsInfo`, `SetActionEnabled` | `[]`, `[]`, error NotSupported: rimed's own policy replaces PPD's actions. |
| `BatteryAware` (b, rw) | mapped to `Power.AutoSwitch` (polkit `...configure-battery-aware`). |
| `Version` (s) | `0.30`, so clients gating on version behave as with the pinned PPD. |
| `PropertiesChanged` | for every property above, from every path that changes the tier (CLI, Shell, AC change, gaming, holds). |

**Gaming Mode** takes an internal hold of `performance` (ApplicationId `org.rimeos.GameMode`, reason "Gaming Mode"),
visible in `ActiveProfileHolds`. A desktop writing `ActiveProfile` while it is active sets the tier the machine
returns to and re-emits `ActiveProfile = performance`; the game keeps its tier. Ending game mode drops the hold. This
is the one place rimed differs from PPD (PPD would drop every hold on a write); a game losing its tier because someone
clicked the panel is worse than a menu that snaps back.

A **`power-saver` hold beats Gaming Mode** as it beats every other `performance` hold (decided at the wave-5
integration, §12.8): while one stands, `ActiveProfile` and the machine are `power-saver`; every other game mode lever
(cpuset, IRQs, GPU locks, sched-ext, fans) stays, `ActiveProfileHolds` lists both holds, and `Mode.Active` stays
`gaming` (Gaming is still on; only its tier is overridden). When the hold goes the game's tier comes back; when game
mode ends first the hold still stands and the machine stays at `power-saver` until it goes. The usual holder is a
desktop's low-battery saver (gnome-settings-daemon takes one), and a battery running out mid-game is the case PPD's
rule exists for.

**Packaging.** rimed ships `share/dbus-1/system.d/org.freedesktop.UPower.PowerProfiles.conf` and
`net.hadess.PowerProfiles.conf` (own: root; send: everyone), `system-services/*.service` with
`SystemdService=rimed.service`, and `polkit-1/actions/org.freedesktop.UPower.PowerProfiles.policy` with the four
action ids. `services.power-profiles-daemon.enable = lib.mkForce false` and an eval assertion that no
power-profiles-daemon path is in `system.path` and no other package installs those bus names' system.d files.

---

## 8. Tests and mutants

Every VM test boots no more than two VMs at once on katana (L16 when katana load > 30) and deletes its disks.

### 8.1 Desktops piece (rime-os `nix/desktops`)

| Check | Proves | Mutants that must fail it |
|---|---|---|
| `checks.desktops-eval` (eval only, every published variant via `nix/ci/eval-each.sh`) | 48 variants evaluate (the 32 desktop/feature sets and the 16 anti-cheat twins of the gaming sets), one with every desktop; no PPD/system76-power path in any; `QT_QPA_PLATFORMTHEME` absent from `/etc/set-environment` in every variant; COSMIC's session is Rime's wrapper; `programs.ssh.askPassword` has a value; each desktop's sessionIds present in `sessionData`; kernel/initrd/params identical to plain; in every GNOME variant kimpanel is the build for its Shell and enabled, and dconf defaults to Rime's wallpaper; in every COSMIC variant cosmic-bg's default entry names it, parseably (§12.12, with any other desktops beside) | PPD left on; QT var left global (the assertion refuses it); `filter_by_theme: #true` (every COSMIC variant fails); kimpanel from `pkgs.gnomeExtensions` (94: every GNOME variant fails) |
| rimed unit tests (private system bus, zbus) for §7 | every row of the §7 table: write → SetTier path; write releases holds + `ProfileReleased`; power-saver beats performance; hold dies with its bus name; gaming hold survives a write; `Profiles` never placeholder; PropertiesChanged on AC change; legacy name answers the same | write not releasing holds; precedence swapped; no NameOwnerChanged cleanup; no PropertiesChanged from the AC path |
| `powerprofilesctl` (in the VM below) | `powerprofilesctl list/get/set`, `launch -p performance sleep 5` (hold seen, released) against rimed | — |
| variant.rs/pkg.rs/desktop.rs/update.rs unit tests | choose() keeps non-desktop features (the triple in §3.2); any combination of desktops is one variant; a second desktop installs beside a switched-on one (`check_install`); floor of exactly the system selected; `left_out` only when the chosen system lacks the desktop; any desktop's open session (or unreadable sessions) makes install/remove wait for the restart; `--check` prints the waiting line before "up to date"; a same-release install's outcome | lexical tie-break restored; the second-desktop refusal restored; `left_out` inverted; unreadable sessions go live; Plasma's session ignored; the waiting line dropped from `--check`; a chosen system already running not called live |
| activation.rs unit tests | udevd/geoclue restarts are Switch; stops of units only in the old system are Switch; a non-Rime session does not defer rule 6 | each allowlist entry removed |
| `checks.desktops-install-gnome` (VM, release stand-in from update-e2e: server + client) | client on plain runs `rime install gnome` against a release with `plain` and `plain-gnome`; a NEWER release is on the channel and must NOT be installed; installs live (`/run/booted-system` unchanged, `/run/current-system` = the gnome toplevel); log out; greeter lists GNOME (screenshot); log in through rime-greet as the test user (correct password only); gnome-shell runs, screenshot; no quickshell/rime-shell, mate-polkit, blueman-applet, hypridle, ibus-daemon, power-profiles-daemon, system76-power process; exactly one owner of `org.freedesktop.secrets` (gnome-keyring); `XDG_CURRENT_DESKTOP=GNOME`; GNOME's power-profiles property = rimed's tier after `rime tier performance`; `systemd-inhibit --list` recorded; `rime remove gnome` while logged in → next boot only; log out, `rime remove gnome` → live, session gone from `/etc/rime/wayland-sessions`, accounts-daemon stopped | same-release path reading the channel (installs the newer release); greeter env not passed (record what breaks; if nothing does, the test asserts the env var instead); udevd not allowlisted (install becomes "at next restart"); blueman override removed |
| `checks.desktops-install-kde`, `-cosmic` | the same sequence, smaller: install, greeter, login, screenshot, process/bus-owner assertions, powerdevil reads rimed's profile, remove. COSMIC: `com.system76.PowerDaemon` has no owner and the battery applet shows rimed's tier | system76-power left on; kwallet secrets API left on (two owners) |
| `checks.release-plan` (existing, extended) | every published variant has its own floor; desktop floors = base + measured delta; figures in §9 | a desktop variant without a floor |

### 8.2 Settings piece (rime-shell `nix/settings-app`, rime-os `nix/settings-pkg`)

| Check | Proves | Mutants |
|---|---|---|
| rime-shell `tests/run-settings-app-test.sh` (headless labwc like the existing launcher tests) | `rime-settings` maps one xdg_toplevel with app id `org.rimeos.Settings` (wlr-foreign-toplevel); a second launch maps no second window and switches page; Shell-only pages absent; a `hyprctl` stub on PATH is never called while every page is opened | `QS_APP_ID` dropped; `--no-duplicate`/IPC dropped; Display page left in |
| rime-shell `tests/run-power-profile-service-test.sh` (fake PPD on a private system bus) | the Shell's power control follows `PropertiesChanged`, sets via `ActiveProfile`, falls back to Rimed1 when the name is unowned | fallback removed; polling reintroduced (counted calls) |
| GNOME extension: `gjs` test against a fake rimed on a private bus | toggle state follows `Mode.Active` changes made elsewhere; click calls `Mode.Set`; Update item hidden/shown by `Updates.State` | PropertiesChanged ignored |
| plasmoid: `qmltestrunner` with the same fake rimed | same | same |
| COSMIC applet: Rust unit tests (zbus, fake rimed) | same | same |
| `checks.settings-app-gnome`, `-kde` (VM, desktop enabled directly in the test config; installing it is the desktops piece's test) | log in through rime-greet; `gtk-launch org.rimeos.Settings` → window, screenshot; change a real setting through the app's own handler (an IPC test hook that runs the same function the control runs): Power → performance → rimed `Tier` = performance, `powerprofilesctl get` = performance, the desktop's own power property agrees; extension ACTIVE (`gnome-extensions info`) / plasmoid in the tray config; `rime mode set gaming` from a shell → the toggle's state changes (read through the extension's/plasmoid's test hook) | app id wrong (`.desktop` match fails); extension `shell-version` wrong (not ACTIVE); KDE: tray not adopted, Apply checked without AllowUserInteraction (as built: §13, wave 6) |
| `checks.settings-app-cosmic` | applet process in cosmic-panel, screenshot, reflects `Mode.Set`; the first login's screen reader stays off (§12.9) | panel default not found; Initial Setup unpatched |

---

## 9. Disk floors and the installer

Computed with `floors.nix`'s own formula (store = on-disk + on-disk estimate of a whole second closure + 1 GB reserve
+ 1 GB home; ratio 0.55; ESP 2 GiB), the desktop's measured NAR delta added to the measured base exactly as
virtualization's is (`withVirtualization`). The script reproduces the published figures of the time it was run
(16/18/17/19 disk, 14/16/14/16 partition) before adding anything **(checked, measure-sizes.txt)**. Since then wave 4
("updates2", in this branch's base) MEASURED the two virtualization bases instead of estimating them (smaller on disk:
plain-virtualization 5,564,084,224 B against the 5,800,374,254 B estimate), so their published figures are now 16/18
disk, 14/16 partition. The table is what `floors.nix` publishes now (`published` / `publishedPartition`, which
`checks.release-plan` recomputes; read 2026-12-15, after later measurements raised several rows):

| Base | none | + GNOME | + KDE Plasma | + COSMIC |
|---|---|---|---|---|
| plain | 16 / 14 | **18 / 15** | **19 / 17** | **19 / 17** |
| plain-gaming | 19 / 16 | **20 / 18** | **21 / 19** | **21 / 19** |
| plain-virtualization | 17 / 15 | **18 / 16** | **20 / 17** | **20 / 18** |
| plain-gaming-virtualization | 19 / 17 | **20 / 18** | **22 / 20** | **22 / 20** |

(disk GB / partition GB). The deltas are `gnomeDelta = 1110685288`, `kdeDelta = 2424402376`, `cosmicDelta =
2519964376` bytes (NAR, measured 2026-11-03). They are estimates on disk (marked `estimated = true`, like
virtualization) until a VM measures one installed. `rime install gnome` compares with the exact floor of the variant
it selects; `floor_for`'s "largest contained floor" fallback stays only for variants a release does not publish.

**Installer: no desktop choice (D13).** It installs plain (or plain-gaming when gaming is chosen, as today) and shows
one line: "Other desktops (GNOME, KDE Plasma, COSMIC) can be added later in Rime Settings → Desktops." Reasons: Andre
wants the install as small as possible (2026-10-04 decision); adding one later is live and downloads 0.26-0.9 GB; and
the installer test matrix does not grow. The installer's disk check keeps reading the plain/gaming floors.

---

## 10. Work split, order and shared files

**Piece 1, desktops (rime-os, branch `nix/desktops`, worktree `/var/lab/rime-nix/wt-desktops`):** §2 table + module,
catalogue features/toggles, variants with exclusive groups, floors, `rime install/remove` for desktops (same-release
path), classifier changes, greeter env, Rime env moved into Rime sessions, PPD off + rimed PowerProfiles API (§7),
rimed `Mode.Set`/`Active` and `Updates` (§6.2), blueman override, kwalletrc, and the §8.1 tests.

**Piece 2, settings (rime-shell `nix/settings-app` from `feat/nixos` 90f4d49a in `/var/lab/rime-nix/wt-settings-app`;
rime-os `nix/settings-pkg` from `df8a25051` in `/var/lab/rime-nix/wt-settings-pkg`):** the app (§5), the Shell power
service migration, the Desktops page, and the three quick-toggle integrations in rime-os `nix/integrations/{gnome,kde,cosmic}`
(§6.3), with the §8.2 tests. Its VM tests need piece 1's rimed: merge `nix/desktops` into `nix/settings-pkg` once
piece 1's rimed D-Bus commit exists; until then its unit tests run against the fake rimed built from §6.2/§7.

**Shared files** (keep hunks minimal, rebase onto `feat/nixos` after the wave-4 branches land, before touching them):
`nix/modules/default.nix` (one import), `nix/modules/desktop.nix` (PPD line, sessionVariables move),
`nix/catalogue/catalogue.nix` (features read from the table), `nix/release/variants.nix`, `nix/release/floors.nix`,
`rimed/rime/src/nixos/{variant,pkg,update}.rs`, `rimed/rimed-core/src/nixrel/activation.rs`, `rimed/rimed/src/dbus.rs`,
`files/desktop/rime-greet/GreetContext.qml` (shared with bootc: additive only). Everything else goes in new files.

---

## 11. What is not proven here

Written with the design; what the build went on to prove, and what it still does not, is §12.

- Nothing was booted: GNOME, KDE and COSMIC under rime-greet, the greeter env, Quickshell as a plain xdg client under
  Mutter, the lid inhibitor under each desktop and every dry-activate prediction in §3.5 are for the VM tests.
- The dry-activate list is predicted from unit content diffs, not from `switch-to-configuration dry-activate` (not run
  here by rule: no activation inside the build container).
- Download sizes are against this container's store, which held more than plain; the per-variant "Rime-built" sizes
  are outputs of the derivations the dry run listed.
- Disk floors for desktop variants are estimates (NAR delta x 0.55), not an installed measurement.
- The hosted runner's free disk (14 GB) is the figure from updates-and-release.md §18, still not verified.

---

## 12. As built (piece 1, desktops; branch `nix/desktops`)

Built on `feat/nixos` c54c25060. Every design row of §2-§9 that belongs to piece 1 is built as written except where
this section says otherwise. Evidence (logs, screenshots) is in `/var/lab/rime-nix/artifacts/desktops/`
(`mutants/`, `vm/`).

### 12.1 What exists

| Area | Where | Notes |
|---|---|---|
| Desktop table, module | `nix/desktops/default.nix`, `nix/modules/desktops.nix` | `rime.desktops.<id>.enable`; one table drives the catalogue, variants, the greeter's session list and the eval check. |
| Variants and floors | `nix/release/variants.nix`, `nix/release/floors.nix` | 32 published variants since 2026-12-14 (16 before, at most one desktop each, §12.13), 48 with the opt-in anti-cheat entry's gaming twins (anticheat.md); names list their features sorted (`plain-gaming-gnome`, `plain-cosmic-gaming`). Floors = measured base + measured NAR delta x 0.55, marked `estimated`. Published (`floors.nix` `published` / `publishedPartition`, which checks.release-plan recomputes): plain 16, plain-gnome 18, plain-kde 19, plain-cosmic 19, plain-gaming 19, plain-gaming-gnome 20, plain-gaming-kde 21, plain-cosmic-gaming 21 (disk GB); plain-gnome-virtualization 18/16, plain-gaming-gnome-virtualization 20/18 (disk/partition GB); two and three desktops 20-26. The virtualization rows are computed on the wave-4 MEASURED virtualization bases, which are smaller than the estimates the first draft of §9 used. |
| Catalogue | `nix/catalogue/catalogue.nix`, `rime/src/nixos/pkg.rs` | features carry `group = "desktop"` and `session_ids`; `variant::choose` prefers, among the largest variants a release builds, one that keeps every non-desktop feature. |
| CI | `.github/workflows/nix-release.yml` | Every variant is a matrix leg on a hosted runner (the matrix is read from the flake, `legacyPackages.x86_64-linux.rime-release.names`); the base job builds once what two or more variants share; the assemble job merges the legs and refuses a stage without every variant of the plan (updates-and-release.md §7). `update-floors` installs only the variants `floors.nix` records as measured. |
| PPD off | `nix/modules/desktop.nix`, `nix/modules/desktops.nix` | `services.power-profiles-daemon.enable = mkForce false`, `hardware.system76.power-daemon.enable = mkForce false`, an assertion refusing either (and, until 2026-12-14, a second desktop: §12.13). |
| Rime-only env | `nix/modules/desktop.nix` | `QT_QPA_PLATFORMTHEME=qt6ct` and `ELECTRON_OZONE_PLATFORM_HINT=auto` are exported by a one-line wrapper each of Rime's four sessions (Hyprland, niri, labwc, Safe Graphics) runs as its whole Exec, not globally. The Exec stays one word because `rime-session-select` (the Gaming Mode switch back) refuses an Exec with `=` in it, and the build refuses an Exec with a space. `rime-gaming` and `extraSessions` do not get them (§12.4). |
| Greeter env and command | `files/desktop/rime-greet/GreetContext.qml` | as §4; Rime's own sessions are named in `ownSessions` (hyprland, niri, rime-labwc, rime-safe-graphics, rime-gaming) and get `XDG_SESSION_TYPE` only, so their environment is byte-for-byte what it was. A desktop is recognised by DesktopNames, not by an allowlist of other desktops. The command is single-quoted for greetd (§12.6): `launch()` hands greetd `["sh", "-lc", '<Exec>']`. |
| Autostart overrides | `nix/modules/desktops.nix` | blueman `NotShowIn=GNOME;KDE;COSMIC;`, `pam_kwallet_init` `OnlyShowIn=KDE;`, `/etc/xdg/kwalletrc` secrets API off. |
| pam_kwallet (D12) | `nix/desktops/default.nix` | `security.pam.services.login.kwallet.enable = mkForce false` on KDE systems. plasma6 puts pam_kwallet in `login`, and greetd's PAM is `auth substack login` / `session include login`, so it ran at every greetd login: the first KDE run (`kde-3.log`) shows `ksecretd --pam-login` (KWallet 6.31's daemon; its test looked for the old name, kwalletd) in a Hyprland login. Plasma's screen locker (`kde` PAM service) keeps it; KDE apps using the KWallet API get a wallet that asks once, as D12 says. |
| App stores (D15) | `nix/desktops/default.nix` | GNOME Software and Discover excluded as designed; the COSMIC Store too (the COSMIC module adds `cosmic-store` whenever Flatpak is on; it is not one of its core packages). Found in the first COSMIC run (its dock showed the store). `desktops-eval` refuses any of the three in any variant. |
| install/remove | `rime/src/nixos/desktop.rs`, `update.rs` (`install_running_release`) | as §3.4. `remove` deletes the whole switch file (every alias that put the desktop there). The same-release path calls `os_step` with the saved digest and `allow_unverified = false`; the manifest is fetched again by digest and verified again. Outcomes: Live, NextBoot (a session of the desktop is open, or the classifier says Boot), NotInRelease, NewerStaged (a newer release is already staged: it is not replaced). |
| Classifier | `rimed-core/src/nixrel/activation.rs` | as §3.5: `systemd-udevd.service` and `geoclue.service` restart-safe; one-sided units may start/stop; rule 6 asks only sessions that run Rime Shell (conservative: a session whose Shell state is unknown still defers if it runs the Shell). Added once the VM test ran: `systemd-tmpfiles-resetup.service` restart-safe (a oneshot every switch starts; the second switch of a boot restarts it, so `rime remove gnome` after `rime install gnome` was "next boot"); the account lines of `update-users-groups.pl` (`would remove group/user ‘X’`, `would revive group/user 'X' with …`) are recognised; removing the account of a user with an open session is Boot. `warning: would not apply …` stays unrecognised. |
| Up to date means running | `rime/src/nixos/update.rs` `os_step` | Only `running == target` is up to date. Before, `booted == target` also counted, so install (live) → remove while logged in (next boot = the booted system) → log out → `rime remove` said "up to date" and left the desktop running. Found while writing the VM test; fixed in 5fafdace5. |
| PPD API | `rimed/src/ppd.rs` | as §7. Properties are served through a custom `org.freedesktop.DBus.Properties` so `ActiveProfile` writes run polkit and SetTier; `Power.SetTier` (CLI, Shell) also releases holds, as a PPD write does; an AC change emits PropertiesChanged; `PerformanceDegraded` carries rimed's thermal/lap reasons. `ReleaseProfile` checks no owner, as PPD does not. The names are claimed on every system (`ReplaceExisting | DoNotQueue`, the result logged); `RIMED_POWER_PROFILES=0` opts out (the NixOS module sets `1`). On bootc this is rime-os #139's one-writer rule: the image masks `power-profiles-daemon.service` and `org.rimeos.Rimed1.conf` lets rimed own both names; the action ids come from the power-profiles-daemon package's own policy there, and Containerfile.base fails the build if it stops defining `switch-profile`, `hold-profile` or `configure-battery-aware`. Bus policy `org.rimeos.Rimed1.PowerProfiles.conf`, activation files for both names (`SystemdService=rimed.service`), policy `org.rimeos.rimed.power-profiles.policy` (a unit test checks the shipped policies name exactly the action ids rimed asks for). |
| Mode.Set / Active | `rimed/src/dbus.rs`, `hold.rs`, `rime/src/mode.rs` | as §6.2. `rime mode set` calls `Mode.Set`; an older rimed (UnknownMethod) gets the old client path. |
| Updates | `rimed/src/updates.rs`, `nix/modules/update.nix` | as §6.2. The checker's `/run/rime-update/state` now carries `state=`, `digest=`, `release=` (on offer) and `running=`; rimed reads it and `/run/rime-live/status.json` by inotify. `Apply` (polkit `apply-update`, interactive, `auth_admin_keep`) starts the new `rime-update.service` (`rime update`, oneshot, 6 h timeout). The unit has `restartIfChanged = false` and `X-StopOnRemoval = false` (added in verification, §12.7; nixpkgs' `nixos-upgrade.service` does the same): `rime update` runs `switch-to-configuration` inside it, its ExecStart names rimed's store path, and switch-to-configuration-ng at the pin restarts a changed unit that is activating, so without it an Apply whose release changes rimed would be classified `boot` (rule 3) and a live switch would stop its own unit. With it the dry run prints `would NOT stop the following changed units: rime-update.service`, which the parser reads as kept (as for greetd). Read from the source at the pin, not observed in a VM. |

### 12.2 Tests and mutants (every mutant listed was observed failing the check, except the one the KDE row says survives; logs in `artifacts/desktops/mutants/`, the VM checks' in `artifacts/desktops/vm/mut-<desktop>-<mutant>.log`)

| Check | Mutants killed |
|---|---|
| `checks.desktops-eval` | ppd-on, qt-global, two-desktops; mF-restart, mG-stoprm (verification, §12.7) |
| `checks.release-plan` | drop-floor |
| rimed private-bus tests (`bus_tests.rs`, inside `path:.#rimed`'s check) | ppd-write-keeps-holds, ppd-precedence-swapped, ppd-no-owner-cleanup, ppd-ac-no-props, ppd-write-not-polkit, mode-set-no-hold, updates-no-watch, updates-apply-not-interactive |
| variant/pkg/desktop/update unit tests (`rime`) | variant-lexical-tiebreak, desktop-refusal-removed, desktop-floor-without-feature, onesided-no-guard |
| activation unit tests (`rimed-core`) | act-no-udevd, act-no-geoclue, act-no-onesided, act-no-template, act-rule6-all, act-no-tmpfiles-resetup, act-accounts-unrecognised, act-removed-user-logged-in-ignored |
| greeter (`tests/test-rime-greet-sessions.sh` §8 env, §9 command) | §8: see the VM row greeter-env; §9: greet-argv-unquoted (the old `["sh","-lc",cmd]`: 4 of 5 Exec shapes lose their arguments, `env …` prints the environment) |
| `checks.desktops-eval` (rows added while building) | cosmic-store (the COSMIC Store exclusion removed: the four COSMIC variants fail), kwallet-pam-login-eval (pam_kwallet back in `login`: the four KDE variants fail), kwalletrc-api-on (`apiEnabled=true`: the four KDE variants fail) |
| `checks.desktop` (VM) | the multi-word Exec this branch first shipped (`desktop-head.log`: the session exited at once) |
| `checks.desktops-install-gnome` (VM) | same-release-channel (`rime install gnome` printed `2026.11.10 → 2026.11.11` and activated the newer release's plain-gnome; the test refuses the system), udevd-not-safe (`mut-gnome-udevd-not-safe-2.log`: "needs a restart: rule 3: it would stop or restart systemd-udevd.service", GNOME installed for the next restart, the test wants it live; the first run, `mut-gnome-udevd-not-safe.log`, never booted: its anchor was stale, fixed in 9312d695a), greeter-env (GNOME never started: the login timed out at 300 s waiting for gnome-shell; this is what the missing environment breaks), blueman-override ("blueman-applet runs in the GNOME session") |
| `checks.desktops-install-kde` (VM) | kwallet-pam-login (`mut-kde-kwallet-pam-login.log`: "ksecretd runs in a Rime session"). Its first mutant, kwallet-secrets (KWallet's Secret Service API on), was killed before the pam fix (`mut-kde-kwallet-secrets.log`: ksecretd, started by pam_kwallet, owned `org.freedesktop.secrets`) and SURVIVES at 29e3fc0a5 (`mut-kde-kwallet-secrets-3.log`; the `-2` run failed only at a logout wait that kde-4 passes): with pam_kwallet out of `login` nothing starts ksecretd before gnome-keyring holds the name. It is no longer a VM mutant; `checks.desktops-eval` guards the setting (kwalletrc-api-on). |
| `checks.desktops-install-cosmic` (VM) | system76-power ("system76-power runs") |

#### What the VM runs showed

Logs and screenshots: `/var/lab/rime-nix/artifacts/desktops/vm/` (`<run>.log`, `shots-<run>/`).

- **KDE** (`kde-4.log`, PASS, 459 s, at 29e3fc0a5; screenshots `shots-kde-4/`): `rime install kde` while the user was
  logged in to Hyprland was live (`2026.11.10 → 2026.11.10`): the user's `nixos-activation.service` was restarted by the
  switch (new InvocationID, NRestarts 0) and the Hyprland socket and session survived. In a Hyprland login on the KDE
  system neither `kwalletd` nor `ksecretd` ran and the one `org.freedesktop.secrets` was gnome-keyring. The run before
  the fix (`kde-3.log`, PASS, 544 s) passed only because it looked for `kwalletd`: its process list shows
  `ksecretd --pam-login` in the Hyprland login (§12.1, pam_kwallet). In Plasma (both runs): logind `Desktop=plasma Type=wayland Service=greetd`; plasmashell's `XDG_CONFIG_DIRS`
  starts with plasma-workspace's own `etc/xdg`; secrets owner gnome-keyring; powerdevil's `currentProfile` followed
  `rime tier performance` then `power-saver`, `profileChoices` = `performance balanced power-saver`. Inhibitors in
  Plasma: PowerDevil holds `handle-power-key:handle-suspend-key:handle-hibernate-key:handle-lid-switch` (block, "KDE
  handles power events"); kwin, ModemManager, NetworkManager, rtkit and UPower hold sleep delays. Remove while logged
  in: next boot; after logout: live, session file gone.
- **GNOME** (`gnome-7.log`, PASS, 341 s, at the final test; `gnome-6.log` the same run one commit earlier;
  screenshots `shots-gnome-9/`): `rime install gnome` printed
  `2026.11.10 → 2026.11.10` and installed `plain-gnome` live while 2026.11.11 was on the channel. Greeter lists GNOME;
  the login gives logind `Desktop=gnome Type=wayland Service=greetd`, gnome-shell's `XDG_CURRENT_DESKTOP=GNOME`,
  `XDG_SESSION_DESKTOP=gnome`, `XDG_SESSION_TYPE=wayland`; secrets owner gnome-keyring; none of Rime's session
  programs, no power-profiles-daemon or system76-power. `rime tier performance` is what GNOME reads over the system
  bus; `powerprofilesctl list/get/set` and `launch -p performance` (hold seen, released) work against rimed.
  Inhibitors in GNOME: gsd-power `handle-lid-switch` (block, "External monitor attached or configuration changed
  recently") and a sleep delay "GNOME needs to lock the screen"; gsd-media-keys the power/suspend/hibernate keys
  (block); gnome-shell, ModemManager, NetworkManager, rtkit and UPower sleep delays. GNOME shows "Screen Lock
  disabled: Screen Locking requires the GNOME display manager" at login (`gnome-session.png`; §12.4), and nothing owns
  `org.gnome.DisplayManager` (`busctl status` in the log). Fixed in wave 6: rime-gnome-unlock owns it (§12.10).
- **COSMIC** (`cosmic-3.log`, PASS, 509 s, with the COSMIC Store left out; `cosmic-2.log` the run before it;
  screenshots `shots-cosmic-3/`): installed live from the running release; logind `Desktop=cosmic Type=wayland
  Service=greetd`, `XDG_CURRENT_DESKTOP=COSMIC`; secrets owner gnome-keyring; `com.system76.PowerDaemon` has no
  owner and no system76-power process runs; rimed's `ActiveProfile` follows `rime tier power-saver`/`performance`.
  Inhibitors: cosmic-session holds the power key (block); cosmic-greeter, COSMIC's own locker, holds a sleep delay
  "COSMIC Greeter needs to display a lock screen"; COSMIC holds no lid inhibitor. The first login opens COSMIC
  Initial Setup with its screen reader on (orca runs as a child of cosmic-session; `cosmic-session.png`), in both
  runs: cause found and fixed in wave 6 (§12.9). `cosmic-2`'s dock showed the COSMIC Store; `cosmic-3`'s does not.
- **`checks.desktop`** (`desktop-head.log` FAIL at the pre-fix head, `desktop-fix2.log` PASS): the wrapper exports
  both variables into Hyprland's own environment (read from `/proc/<Hyprland>/environ`), and every Rime session file's
  Exec is one word.

### 12.3 How the VM tests stand in for a release

`nix/tests/desktops-install.nix` uses the fixture publisher (`fixture-publish.py`, the same cache/channel layout
`rime update` reads, signed with the test CA) plus a multi-variant manifest writer, not update-e2e's full release
pipeline: the pipeline would build and push every variant of two releases (four toplevels per desktop here) through
the real signing path, which update-e2e already proves; what this test needs is two releases, each with plain and
plain-<desktop>, and a newer one on the channel. Release 1 (2026.11.10) is installed first through `rime update`;
release 2 (2026.11.11, marked by `/etc/rime-test-release`) is on the channel before `rime install`, so installing it
would be visible. The greeter's session is preselected through `/var/lib/rime-greet/last-session` (rime-greet's own
memory) and greetd restarted, because the test cannot pick a session with the keyboard reliably.

### 12.4 Decided not to

| What | Why |
|---|---|
| **No GDM for GNOME's lock; a small `org.gnome.DisplayManager` instead** (wave 6, `nix/desktop-lock`; replaces the piece-1 row "No screen lock in GNOME under rime-greet"). gnome-shell 50.4 builds its screen shield only when `LoginManager.canLock()` gets an answer from `org.gnome.DisplayManager` **(checked, js/ui/main.js:237, js/misc/loginManager.js:38)**, and its unlock dialog checks the password through libgdm's reauthentication channel (`Gdm.Client` → `Manager.OpenReauthenticationChannel` → `UserVerifier`). Rime ships `rime-gnome-unlock` (`nix/pkgs/rime-gnome-unlock`, `nix/desktops/gnome-lock.nix`, on only while `rime.desktops.gnome.enable`): a root daemon that owns the name and does what gdm does for a session it did not start (gdm 50.2: gdm-manager.c:962 `open_temporary_reauthentication_channel`, the "unmanaged session" path; on success :930 `on_reauthentication_verification_complete` calls `session_unlock`, which is logind `UnlockSession`). The caller's uid and pid come from the bus; the session from logind (`GetSessionByPID`, else the user's `Display`), and it must be the caller's own local, active, wayland/x11 `user` session; a private peer socket, mode 0600 and owned by that uid (so no other local user can even start the handshake), whose server also admits that uid only and stops listening once its one client is in; `gdm-password` only; PAM `pam_authenticate` with `PAM_DISALLOW_NULL_AUTHTOK` through the `rime-gnome-unlock` service (`auth substack login`, every other stack `pam_deny`), `PAM_TTY` the session's terminal as gdm sets it (gdm-session-worker.c:1261-1264), `PAM_RHOST` unset as gdm leaves it for a local display (it sets it only for a remote one, :1220-1241; remote sessions are refused here); success only when PAM ends with the same user; then logind `UnlockSession`. Each PAM conversation runs in its own process (`--pam-worker`, fork+exec), so a module that crashes or hangs costs that one attempt, never the daemon or another user's channel; it is killed on cancel or after 60 s without a word from the stack. Bounds: two channels per uid (a third closes the oldest), a connected channel with no conversation closes after 60 s, a channel closes when logind reports its session removed, `LimitNOFILE=1024` and an exit-for-restart past 3/4 of it (glib 2.88.3's GDBusServer gives every incoming connection its own thread until the auth handshake ends, with no timeout: gdbusserver.c:1104 `g_threaded_socket_service_new (-1)`, :995 `on_run` → `g_dbus_connection_new_sync`; with the 0600 socket only the session's own uid can hold one open). The bus/passwd/logind lookups of `OpenReauthenticationChannel` run on a small thread pool, so `Version` (which gnome-shell reads once, synchronously, at start-up: `canLock`) never waits behind them; the unit restarts always, with no start limit, and is bus-activated, so a shell that starts while the daemon is down still gets its lock. Unit sandbox: bounding set `CAP_CHOWN CAP_DAC_READ_SEARCH CAP_SETUID CAP_SETGID CAP_AUDIT_WRITE`, `SystemCallFilter=@system-service`, `ProtectProc=invisible`, no_new_privs. No `pam_acct_mgmt`: GDM runs it for a reauthentication and then discards the result (gdm-session-worker.c 1389-1393 in gdm 50.2: "the user is already logged in after all"), so an account that expires after login unlocks its own screen under GDM too; cosmic-greeter does check it. When logind knows no session for the caller's pid, the daemon falls back to that user's graphical `Display` session, as gdm does (GNOME Shell itself runs as a user unit, outside any session). **The session's own uid is not a boundary**, under GDM or here: a process of that user can already end the lock itself with logind `UnlockSession` (`loginctl unlock-session`), and one started outside the session (`systemd-run --user`) gets past the "local session" check through the `Display` fallback (the VM check does exactly that to open a channel). Such a process, including a sandboxed app given system-bus access (a Flatpak with `--socket=system-bus`), can use a channel to test passwords for its own user; the rate limit is pam_unix's failure delay and pam_faillock where the login stack has it, as under GDM. Refusing sandboxed callers was considered and not done: GNOME Shell's own caller is outside any session too, a pid-based cgroup check races (the pid can be reused) and `ProtectProc=invisible` hides other processes' `/proc`, and bwrap/snap sandboxes carry no reliable marker; system-bus access is already the sandbox escape that matters (it reaches logind, NetworkManager, udisks). Refused: `OpenSession` (no greeter), another user's name, a remote/inactive/greeter session, other PAM services. "Switch User" is off (`org.gnome.desktop.lockdown disable-user-switching`): it asks the display manager for a second greeter, which greetd cannot give. | GDM cannot sit beside greetd: `gdm_manager_start` (gdm-manager.c:2357) always starts the local display factory (:2370), which puts a greeter on every graphical seat (gdm-local-display-factory.c:532), and no setting turns that off (gdm-settings-keys.h has none). Patching gnome-shell's check is a fork (D1); a second display manager breaks D8. The daemon is 935 lines of Python with 48 tests (private bus, GNOME's own libgdm client, real Linux-PAM `pam_succeed_if` for `PAM_TTY`), 14 unit mutants and three VM mutants (§12.10). It fails closed: the only path that unlocks is logind `UnlockSession` after `pam_authenticate` returned success for the session's own user; every error, timeout, cancel or unknown caller ends in a refusal (unit tests). If the daemon is off, GNOME is back to having no lock screen, and the check fails (VM mutant `no-shim`). |
| **Rime's session-only environment only in Rime's four wrapped sessions** (Hyprland, niri, labwc, Safe Graphics). `rime-gaming` and `extraSessions` do not get `QT_QPA_PLATFORMTHEME`/`ELECTRON_OZONE_PLATFORM_HINT`. | Gaming Mode is gamescope + Steam (no Qt theme to follow); an extra session is someone else's. Before this piece every session got them globally, so Gaming Mode loses two variables it did not use. |
| **No activation allowlist entry for the user `nixos-activation.service` restart.** | `switch-to-configuration` restarts it in every user manager on a real switch, but its dry-activate returns before that step (`do_user_switch`), so the classifier never sees it; the KDE run shows the restart is harmless to an open Hyprland session. |
| **COSMIC Initial Setup stays.** It opens at the first COSMIC login; since wave 6 it no longer turns the screen reader on (§12.9). | The COSMIC module lists `cosmic-initial-setup` among the packages without which COSMIC fails to start, and excluding a core package is unsupported upstream (it warns). GNOME's initial setup is off (D15) because GNOME's module makes that supported. |
| **Lid policy inside GNOME and KDE is theirs.** rime-lid's inhibitor is taken only for live work; in GNOME (gsd-power) and Plasma (PowerDevil) the desktop holds its own `handle-lid-switch` block inhibitor and applies its own lid setting. | §4's "documented limit": "keep working with the lid closed" in those desktops follows the desktop's setting. Not proven on hardware (§12.5). |

### 12.5 Not proven by this piece

- ~~Screen lock in KDE and COSMIC under rime-greet; GNOME has none.~~ Proven by `checks.desktop-lock-{gnome,kde,cosmic}` (§12.10).
- What a lid close does in each desktop: the VM tests record the inhibitors, a VM has no lid.
- A real suspend and resume while locked: the VM's devices stay awake (`pm_test`), so `checks.desktop-lock-gnome`
  proves only that the lock is set before the kernel starts to suspend (§12.10).
- `checks.polish` was not re-run: it boots three VMs at once, over this host's two-VM limit for this work.
- Real hardware: GNOME/KDE/COSMIC on katana's NVIDIA GPU and its panel.
- The COSMIC battery applet showing rimed's profile: the VM has no battery, Initial Setup covers the panel in the
  screenshots, and rimed's journal does not name its callers. What is proven is the API the applet reads (rimed's
  `ActiveProfile`) and that no System76 daemon answers instead.
- bootc's niri session (`Exec=niri --session`, Containerfile.base) under greetd: by §12.6 it starts `niri` without
  `--session`. The greeter fix in this branch fixes it once it ships to bootc; not booted there.
- A desktop WRITING a profile through rimed in KDE: proven in wave 6 (§13, `checks.settings-app-kde`) at the D-Bus
  call Plasma's battery applet makes (powerdevil `setProfile`); no test clicks the applet's slider itself.
- `rime-update.service`'s `restartIfChanged = false` (§12.1 Updates) is proven by evaluation only
  (`checks.desktops-eval`, mutant `mF-restart`) and from the switch-to-configuration-ng source: no VM runs an
  `Updates.Apply` whose release changes rimed, so neither the defect nor the fix was observed.

### 12.5a Behaviour that differs from §2-§9 or from bootc (found in verification)

- ~~**A power-saver hold during Gaming Mode does not win.**~~ Fixed at the wave-5 integration (§7, §12.8): a
  power-saver hold now beats Gaming Mode's tier, `Mode.Active` stays `gaming`; bus test
  `a_power_saver_hold_beats_game_mode_and_gaming_stays_on`.
- **The second-power-daemon assertion matches package names** (`power-profiles-daemon`, `system76-power` in
  systemPackages, dbus.packages and systemd.packages), not the closure. A module that ships either daemon under a
  wrapper or inside another package's output would pass it; the VM tests' process checks are the backstop.
- **One-sided units relax rule 3 for every update**, not only `rime install`: `one_sided_units` is computed in
  `os_step` for each switch, so a release that only adds or only removes a unit may start or stop it live.
- **The new D-Bus objects exist on bootc too.** `serve()` registers the Updates and PowerProfiles objects on every
  rimed, and since the wave-5 integration rimed owns the power-profiles names on bootc as well (rime-os #139 did that
  on main first). On bootc `Updates.Apply` would start `rime-update.service`, which the bootc image does not ship
  (handover).
- **The greeter change reaches bootc** (`GreetContext.qml` is shared): every bootc session now gets
  `XDG_SESSION_TYPE=wayland` through greetd's environment (logind `Type=wayland`), and multi-word Execs run whole
  (bootc's `niri --session` gets `--session`). `Greetd.launch(argv, env)` needs quickshell 0.3.2, which the bootc
  image has. Not booted on bootc.

### 12.6 Found while building: greetd re-splits the session command

greetd 0.10.3 runs a session as `/bin/sh -c "[ -f /etc/profile ] && . /etc/profile; exec " + cmd.join(" ")`
(`greetd/src/session/worker.rs`). rime-greet passed `["sh", "-lc", cmd]`, so a `cmd` with a space in it became
`exec sh -lc <first word> <rest>`: `sh -lc` ran only the first word and the rest became `$0`, `$1`, ... Every session
whose Exec has more than one word lost its arguments:

- Plasma's Exec is `plasma-dbus-run-session-if-needed …/startplasma-wayland`: the session exited at once (`kde-1`,
  `kde-2` FAIL).
- Hyprland's Exec in this branch's first version (`env QT_QPA_PLATFORMTHEME=… start-hyprland`) printed the environment
  and exited (`desktop-head.log`, bisected in `desktop-bis{A,B,C}.log`).
- bootc's niri entry (`niri --session`) has been starting `niri` without `--session` (§12.5).

Fixed twice, each enough on its own: the greeter single-quotes the command (`launch()` hands greetd
`["sh", "-lc", '<Exec>']`, `tests/test-rime-greet-sessions.sh` §9 lifts the shipped function and compares what greetd
runs with the Exec run directly; mutant `greet-argv-unquoted` fails it), and Rime's own session files carry a
one-word Exec (`desktop.nix` refuses a space at build time). The greeter file is shared with bootc.

### 12.7 Verification (adversarial pass, at f817a388a)

Evidence: `/var/lab/rime-nix/artifacts/verify-desktops/` (`<check>.log`, `mut-<id>.log`).

- Re-run at HEAD's drvPaths, all PASS: `activation` (VM), `update-client` (VM), `update-e2e` (VM), `security` (VM),
  `catalogue`, `catalogue-data`, `eval`, `ci`, `fedora-parity`, `unit-docs`, `libexec`, `release-unit`; the
  `desktops-eval`, `release-plan`, `desktop`, `desktops-install-{gnome,kde,cosmic}` and `rimed` outputs in the store
  match HEAD's drvPaths. Not run on this branch: `checks.polish` (three VMs), `update-floors` and `update-variants`
  (binary cache), and the rest of the 83 checks not named here.
- Own mutants, each observed failing: GNOME kernel parameter (`desktops-eval`), plain-kde published partition
  (`release-plan`), system76-power `mkForce` removed (module assertion), `hyprland` dropped from `ownSessions`
  (`tests/test-rime-greet-sessions.sh` §8), `restartIfChanged` removed from `rime-update.service` (`mF-restart`:
  `desktops-eval` fails every variant), its `X-StopOnRemoval = false` removed (`mG-stoprm`: 16 variants fail), the game-mode branch of `set_base_tier` removed (`mD-gamewrite`: the bus test
  `game_mode_is_a_performance_hold_and_a_write_sets_where_it_returns` fails).
- `tests/test-rime-greet-sessions.sh` has 3 failures at both this branch and its base c54c25060 (pre-existing).
- Fixed here: `rime-update.service` `restartIfChanged = false` and `X-StopOnRemoval = false` (§12.1), the §9
  virtualization rows and the §12.1 floors explanation. That fix changes the module, so the VM outputs above are for
  f817a388a. Re-run after it (`new-<check>.log`), PASS: `desktops-eval`, `release-plan`, `activation` (VM). NOT re-run
  after it: `desktop`, `desktops-install-{gnome,kde,cosmic}`, `update-client`, `update-e2e`, `security` (the change is
  two `[Unit]`/`X-` keys of one oneshot unit; the integrator re-runs them at the merge).

### 12.8 Integrated with rime-os main (wave 5): one power-profiles implementation

rime-os #139 (main) and this branch both served PPD's API from rimed. The integration keeps ONE implementation, this
branch's `ppd.rs` (custom `Properties` so writes run polkit, PPD 0.30 semantics, `Mode.Set`/`Mode.Active`, the AC
absorb), and carries #139's intents into it:

- names claimed by default with `ReplaceExisting | DoNotQueue` (above, §12.1); one subscribe-first peer watch
  (`main.rs`) releases a departed caller's UI boost and holds and forgets its uid before the names are public;
- an `ActiveProfile` write is a tier pick like `Power.SetTier` (`record_choice`); holds record nothing;
- a release that leaves the holds asking for the same tier writes nothing (`Holds::release`, and `set_base_tier`
  writes nothing when the machine is already on the tier it should be on);
- #139's model tests are ported to `Holds` (`the_last_release_puts_back_what_the_first_hold_found`,
  `a_release_that_changes_nothing_applies_nothing`, `a_caller_leaving_the_bus_releases_its_holds`,
  `a_user_choice_drops_every_hold_and_keeps_the_choice`), and the bus test
  `a_choice_drops_the_holds_and_is_kept_and_a_release_that_changes_nothing_writes_nothing` checks them end to end.

What #139 did that is NOT kept, and so changes on bootc: a write to `ActiveProfile` is authorised by polkit
(`switch-profile`) instead of refused; holds ask `hold-profile` instead of `org.rimeos.rimed.manage-power` and are
allowed during game mode instead of refused; a hold leaves auto-switch alone (an AC change while holds stand moves the
tier they return to) instead of turning it off until the last release; `Version` is `0.30` instead of `rimed <ver>`;
`BatteryAware` is auto-switch and writable instead of always true. `Profiles` is #139's order, lowest first as
power-profiles-daemon lists it (this branch had highest first; `powerprofilesctl list` and GNOME's menu reverse the
list to put `performance` on top, so highest first showed `power-saver` there). All four polkit
actions are `allow_active yes` in both policies, so an active session's user is not asked more than before.

Decision (§12.5a): a power-saver hold beats Gaming Mode's tier (§7). It does not conflict with Gaming Mode's
semantics, which are "game mode is an internal performance hold" (§7), as long as the mode stays identified as
Gaming; `Mode.Active` therefore reads the game's own tier while a power-saver hold overrides it. Tests: bus
`a_power_saver_hold_beats_game_mode_and_gaming_stays_on` (hold during, hold before, hold outliving game mode,
`Mode.Set daily` ending both), unit `a_power_saver_hold_beats_game_mode_and_a_performance_hold_does_not`. Mutants,
each observed failing: `live_in_game` always the game's tier (both tests), `Mode.Active` ignoring the override,
game enter ignoring a standing hold, and the `ActiveProfile` write recording no pick (the choice bus test).
`tests/test-rimed-ui-boost.sh` (real rimed, `powerprofilesctl`, power-profiles-daemon 0.30) now expects
`powerprofilesctl set` to be a tier pick for the session user and refused for anyone else. Under podman's default
mask of `/sys/firmware` (an empty read-only tmpfs) it used to skip the fake ACPI bind silently, so rimed saw no
`platform_profile` and four assertions failed later (also on pristine main; the workaround was
`--security-opt unmask=/sys/firmware`). Since nix/small-fixes it mounts its own tree over a masked `/sys/firmware` and
binds the fake `acpi` there, and its first assertion ("the fake sysfs ... is what rimed sees") now includes
`platform_profile`, so a missed bind stops the run before rimed starts. `RIME_TEST_MASK_FIRMWARE=1` masks
`/sys/firmware` the way podman does, inside the test's namespace, to prove that path.

The Shell side (rime-shell `feat/nixos` e6fb6f98, which merges main's #51-#54 and `nix/settings-app`):
PowerProfileService keeps `nix/settings-app`'s two backends (§13) and #54's "says why" (`error`, `errorDetail`,
`explain()`, the 8 s message, no read while a set runs) on the `rime tier` path. On the power-profiles path it
writes `ActiveProfile` with one `busctl --system set-property` per press (rime-shell f6a56a7b, 2026-11-04), not through
Quickshell, whose write keeps the value it set and only logs a refusal (`pushPropertyUpdate`, Quickshell 0.3.2). The
pick shows at once; when rimed refuses (polkit, which busctl prints as "Access denied"), the label goes back to the
profile in force and `error` says why, and Rime Settings' Power page shows it under the tier ("Not changed"). Reads
still come from Quickshell's PowerProfiles (PropertiesChanged; no polling), and rimed's API is unchanged, so GNOME,
KDE and COSMIC see a standard power-profiles daemon. `checks.settings-app-gnome` refuses one press through a test
polkit rule and reads the page. The Shell never reads the D-Bus `Profiles` list (its own list is high to low, `check-tier-parity`), so the
order change above does not reach it. The merge also drops a `busctl` read that was already on its way when a set
started (it carried the old tier back under the press, about one run in five of `run-power-profile-test.sh`).
rime-shell `nix/update-indicator`, `nix/settings-apply-bar` and `nix/smooth-motion` were the same changes as main's
#51, #52 and #53 and were not merged.

### 12.9 COSMIC's first login turned the screen reader on (wave 6, `nix/desktops-polish`)

Cause, read in the sources at the pin (not guessed): **COSMIC Initial Setup 1.11.0 turns it on.** Its accessibility
page subscribes to the a11y bus (the subscription is app-wide, in `main.rs` `subscription()`, so it runs whichever
page is shown) and answers the subscription's first message, `a11y_bus::Response::Init(enabled, tx)`, with
`Message::ScreenReaderEnabled(true)` whatever `enabled` says (`src/page/a11y.rs`). That message calls
`set_screen_reader_enabled(true)` on `org.a11y.Status` (cosmic-settings-accessibility-subscription 1.10.0,
`lib.rs:120`); at-spi-bus-launcher 2.60.6 stores the value in the user's dconf
(`org.gnome.desktop.a11y.applications screen-reader-enabled`, `handle_screen_reader_enabled_change(...,
notify_gsettings=TRUE)`), and cosmic-session, which watches `ScreenReaderEnabled` (`src/a11y.rs`), starts orca. So the
reader was on in the first login **and every later one**, Initial Setup or not, until the user turned it off.

Fix (the COSMIC entry in `nix/desktops/default.nix`): a nixpkgs overlay patches that one line to send
`ScreenReaderEnabled(enabled)`, the state Initial Setup found. Initial Setup stays (§12.4) and its page still shows
and toggles the screen reader; a user who had it on keeps it on. `--replace-fail` makes a nixpkgs bump that changes the
line fail the build instead of shipping the defect again. The overlay reaches the system because the COSMIC module
installs `pkgs.cosmic-initial-setup` from its core package list.

Proof: `checks.desktops-eval` asserts the installed Initial Setup is Rime's (`passthru.rimeScreenReaderPatch`; 353/0;
mutant `cosmic-setup-unpatched`, the overlay removed, 349/4 FAIL); `checks.settings-app-cosmic` logs in to COSMIC
through rime-greet with Initial Setup open and asserts no orca process, `ScreenReaderEnabled` false on the a11y bus and
the dconf key not true, with a positive control (setting `ScreenReaderEnabled` true starts orca, false stops it);
its mutant `screen-reader-unpatched` (nixpkgs' Initial Setup) FAILS it. Evidence `/var/lab/rime-nix/artifacts/polish6/`.

### 12.10 Screen lock under rime-greet (wave 6, branch `nix/desktop-lock`)

GNOME locks through `rime-gnome-unlock` (decision and why: §12.4); Plasma and COSMIC lock with their own lockers, now
proven. Evidence in `/var/lab/rime-nix/artifacts/lock/` (`vm-<desktop>-4.log`, screenshots `shots-<desktop>-4/`; after
the security review: `vm-gnome-9.log`, `shots-gnome-9/`, unit and VM mutant logs in `review/`; KDE and COSMIC
re-run at 8fba04cf6: `review/vm-kde-7.log`, `review/vm-cosmic-7.log`, both PASS; later changes touch only the GNOME branch).

| Check | What it proves | Mutants (each observed failing) |
|---|---|---|
| `checks.gnome-unlock` (the package; its installCheck runs 48 tests on a private dbus-daemon with a fake logind, pam_wrapper + pam_matrix, real Linux-PAM `pam_succeed_if`, and GNOME's own libgdm `Gdm.Client` as the caller) | right password unlocks (logind `UnlockSession`), wrong one refused with GNOME's message and no unlock; another uid on the bus or on the private socket turned away; another user's name, root, a remote, inactive, greeter or other-uid session refused; `OpenSession` refused; only `gdm-password`; PAM ending with another user refused; the daemon refuses to run as non-root; no `__pycache__` in `$out`. After the review: the socket is 0600 and owned by the session's uid, and gone once its client is in (a socket that cannot be given to that uid is never served); a third channel for a uid closes the oldest; a connected channel with no conversation closes after the idle timeout, never under a running conversation, and again after a failed one; logind's `SessionRemoved` closes that session's channels; `Version` answers in under 1.5 s while a lookup waits 3 s on logind; `PAM_TTY` is the session's terminal (a stack that requires `tty = /dev/tty7` passes only with it); the PAM worker: a crash or an end without a result is a refusal, a stack silent past the step timeout is killed, cancel kills it, the real worker runs PAM; a conversation that could not start is an error and is not kept, a started one is kept and then announced; the fd watchdog trips past 3/4 of the limit | `.mutants.<name>`, 14, each observed failing (failing tests): `any-peer` (1), `pam-user-unchecked` (2), `remote-allowed` (4), `other-user-channel` (1), `channel-cap` (1), `no-idle-timeout` (2), `session-removed-ignored` (1), `stored-before-start` (1), `socket-world-connectable` (6), `sync-lookup` (4), `no-pam-tty` (15), `unbounded-pam-step` (1), `worker-eof-passes` (2), `fd-watchdog-off` (1): `review/mutant-<name>.log` |
| `checks.desktop-lock-gnome` (VM, 210 s of test script, `vm-gnome-9.log`) | login through rime-greet with the daemon STOPPED first, so GNOME Shell's one start-up `canLock` question is answered by bus activation (new MainPID); `org.gnome.DisplayManager` owned by rime-gnome-unlock, no gdm process; GNOME Shell deletes the "Screen Lock disabled" marker (`gnome-session.png`: no notice); Quick Settings shows the lock button (`gnome-quick-settings.png`); the unit's sandbox in force in the running daemon (`CapBnd 00000000200000c5`, `Seccomp: 2`, `NoNewPrivs: 1`, nofile 1024/1024); a channel opened from `systemd-run --user` has a socket `rime 600`, `nobody` gets "Permission denied" connecting, the user gets an answer, the socket is gone after; locks from `loginctl lock-session`, Super+L, `org.gnome.ScreenSaver.Lock` and the idle timeout (10 s delay, locked within 10 s); wrong password refused (`pam_unix(rime-gnome-unlock:auth): authentication failure` with `tty=/dev/tty1`, `gdm-password refused (PAM 7)`, still locked, shield up), right one unlocks (`unlocked by gdm-password`, LockedHint no, shield down); the daemon killed (SIGKILL) while the lock prompt has a channel open: still locked, shield up (`gnome-locked-daemon-killed.png`), systemd restarts it, Escape and the password unlock through the new daemon; eight more kills in about 16 s (NRestarts 1 → 9), then Super+L, wrong password refused, right one unlocks; suspend: `SetLockedHint(true)` 0.07 s after the request and 0.35 s BEFORE `PM: suspend entry`, still locked afterwards; sessions and seats unchanged (also after suspend); no new error-priority line; no daemon warning but pam_gnome_keyring's; no socket left behind | `.mutants.pam-ignored` ("a wrong password unlocked the session", `review/vm-gnome-mutant-pam-ignored-2.log`), `.mutants.no-shim` (no owner of `org.gnome.DisplayManager`, `review/vm-gnome-mutant-no-shim-9.log`), `.mutants.start-limited` (systemd's default-style start limit, 60 s: `start-limit-hit` in the crash loop, `review/vm-gnome-mutant-start-limited-3.log`) |
| `checks.desktop-lock-kde` (VM, 105 s) | Plasma's kscreenlocker: `loginctl lock-session` and Meta+L lock; wrong password refused (`pam_unix(kde:auth)`), right one unlocks; sessions, seats, error journal unchanged. Each password is typed once the `kde` PAM worker has asked for it (kscreenlocker_greet's debug line, on in the test machine only): typed 3 s after the wake-up key, it was dropped on a loaded runner ("Worker not ready yet", then "no pending prompt was found"). The greeter asks only while its UI shows, so while no prompt has come Shift is pressed again every 10 s | none of its own: it tests Plasma's locker, which Rime does not change |
| `checks.desktop-lock-cosmic` (VM, 105 s) | cosmic-greeter's locker: `loginctl lock-session` and Super+Escape lock; wrong password refused (`pam_unix(cosmic-greeter:auth)`, "Incorrect password" on screen), right one unlocks; sessions, seats unchanged; the error journal gains only cosmic-greeter's own "no rectangle for surface Id(N)" (logged on every lock, src/common.rs:426: the lock surface opens before its rectangle is known; harmless) | as KDE |

Found while building:

- **cosmic-greeter 1.11 never sets logind's LockedHint**: it stays `no` while COSMIC is locked (both rounds in
  `vm-cosmic-4.log`). Its own record of the lock is `$XDG_RUNTIME_DIR/cosmic-greeter-<session>.lock` (src/locker.rs),
  which the check reads. Anything that asks logind whether a COSMIC session is locked gets the wrong answer; rule 6
  (§3.5) is not affected today because it asks only sessions that run Rime Shell (open-items).
- **Plasma's lock screen offers "Switch User"**, which needs a display manager that can start a second greeter;
  greetd cannot (`shots-kde-4/kde-wrong-password.png`; open-items, not changed here). GNOME's is turned off (§12.4).
- **The VM cannot finish a suspend**: its virtio devices refuse s2idle (-95) and the kernel aborts; once, in CI, the
  virtual GPU and the console never answered after that. The check now stops the kernel after it has frozen the
  processes (`pm_test` = `freezer`), so no device suspends. It proves the lock comes after logind's `PrepareForSleep`
  and before `PM: suspend entry`, not a real sleep and wake; that is hardware (§12.5).
- **Security review of 1ef5856cc (no bypass found; six hardening items), all done on this branch**: channels keyed by
  uid, two per uid, idle timeout, closed on `SessionRemoved`, `LimitNOFILE=1024` + fd watchdog, conversation started
  before the method returns (item 1); socket 0600 owned by the session uid, GLib's handshake checked in source
  (unbounded threads, no timeout; §12.4) (2); `Restart=always`, no start limit, lookups off the main loop (3);
  `PAM_TTY` set, `PAM_RHOST` deliberately unset as gdm leaves it for a local display (the review asked for
  `localhost`; gdm does not do that, and remote sessions are refused before PAM), one worker process per
  conversation (4); bounding set, `@system-service`, `ProtectProc=invisible` (5); §12.4 corrected and the same-uid and
  sandbox limits written down (6). The review placed `gdm_manager_stop` at gdm-manager.c 2357-2383; in gdm 50.2
  2357 is `gdm_manager_start` and `gdm_manager_stop` is at 2336.
- **GNOME's lock screen ignores Shift** (js/ui/unlockDialog.js:678): the prompt rises on the first other key. The
  check raises it with Ctrl before killing the daemon; the password rounds type their first character into it.
- **In this VM, a lock right after the aborted suspend hung GNOME Shell's main loop** (two runs: `GetActive`
  unanswered for 77 s, at-spi "Disabling unresponsive app" for gnome-shell, gsd-power and gnome-session timing
  out on Mutter; no call reached rime-gnome-unlock, which logged nothing). Not investigated further: the suspend
  round stays the last lock of the check, and a real suspend is P3 hardware (`review/vm-gnome-5.log`).
- pam_gnome_keyring (in `login`, which `rime-gnome-unlock`'s PAM service substacks, as GDM's `gdm-password` does) logs
  two warnings per right-password unlock inside the daemon's unit ("unable to locate daemon control file", "stashed
  password to try later in open session"): from a root daemon without the user's environment it does not find the
  user's keyring daemon, so the unlock password is not handed to gnome-keyring. Nothing depends on it: gnome-keyring
  is unlocked at login by greetd's PAM, and a screen lock does not lock it. The check allows only `gkr-pam:` lines.

CI: all four checks run in the hosted workflow (none listed in `nix/ci/checks-not-in-ci.txt`). Each VM is one
system on the stock kernel (closures 9.8 GB GNOME, 11.1 GB KDE, 11.2 GB COSMIC, measured with `nix path-info -S` of
the test machine's toplevel), the same shape as `settings-app-gnome`, which already runs there; a check leg starts
with at least 40 GB free (`free-disk-space` `required-gb: "40"`). `nix/ci/run-checks.sh plan` at this head: 92 checks, 80 run by CI, the
four new ones among them. Feasible on a hosted runner by size and shape; not yet observed there. The desktops-install checks stay out because they
hold four systems twice over.

Release note (for the PR that brings desktops): GNOME now locks the screen, from Super+L, Quick Settings, the idle
timeout and before suspend; switching users from GNOME's lock screen is not available.

### 12.11 Hyprland is configured in Lua only (wave 6, branch `nix/hypr-lua-only`)

Hyprland 0.57.0 (the pin) has no `.conf` parser: it reads `~/.config/hypr/hyprland.lua`, `hyprctl keyword` answers
"keyword can't work with non-legacy parsers. Use eval.", and `hyprctl dispatch X` evaluates `return hl.dispatch(X)`
(src/ipc/s1/Commands.cpp), so a hyprlang word such as `exit` is refused. Rime Shell (e5eb240d) and rime-os (60f7ea261,
6360cd8ad) now speak only Lua; rows and evidence in `open-items.md` "Lua-only Hyprland".

- **Every live write is `hyprctl eval`, every dispatch an `hl.dsp.*` expression.** A value from outside (an output,
  device or workspace name) goes in as a Lua string with `\`, `"` and every control byte (`\ddd`) escaped, by the same
  rule in the Shell's `_luaStr` and rime-os's `lua_str` (the two Python copies are byte-identical, tested).
- **The Shell asks Hyprland whether Rime's config loaded**, rather than looking for a file: `hyprctl eval` that raises
  unless `package.loaded["rime.keybindings"]` exists. `ok`, `no-config`, `not-lua`, `modules-missing` or `unknown`
  (hyprctl unreachable: retried, not a verdict: it changes neither the state nor the one-notice-per-problem guard,
  and "loaded again" is logged only when a problem clears; a check while the probe runs is queued, never a restart). Anything but `ok` is logged as "Hyprland config problem" and posted as
  a critical notice naming `rime-hypr-migrate`; asked 3 s after start (the Shell is the notification server) and on
  every `configreloaded`. Why Hyprland and not the file: firstrun seeds `hyprland.lua` and reloads Hyprland after the
  session starts, and a file that exists but fails to load is the same silent no-op the old default produced.
- **Wallpaper colours** are a Lua module: matugen writes `~/.config/hypr/rime/colors.lua`, `appearance.lua` requires it
  when present (missing = the static border), and the Shell pushes the accent live and again after every reload. The
  old `rime-shell-colors.conf` was sourced by nothing. hyprlock/hypridle keep their own hyprlang files (not Hyprland's).
- **Display apply** (`rime-display-apply`): eval only, a reply other than `ok` is a refusal. The model is validated
  (no NaN/Infinity, no bool as a number, integer positions within ±32767, `WIDTHxHEIGHT[@HZ]` modes, names without
  control characters). A mode the display does not list becomes its current mode with a note; an unclean scale is
  snapped exactly as Hyprland does (Monitor.cpp:939-985: float32 scale, `round(scale*120)`, search +i before -i, an
  integer logical size), so Hyprland never picks its own and never notifies. The catch-all `hl.monitor({ output = "" })`
  is right: MonitorRuleManager.cpp:94-105 uses the first empty-named rule for a display no rule names.
- **Input apply** (`rime-input-apply`): the keymap is compiled with `xkbcli compile-keymap` (libxkbcommon on the
  script's store PATH) before anything is written; a layout, variant, model or option xkbcommon does not know is
  refused and the last accepted layout is kept (recorded in a marker line of `rime/input.lua`). Without this a bad
  layout makes Hyprland fall back to `us`. `Hyprland --verify-config` still checks the generated file before it replaces
  the old one.
- **Finding Hyprland on NixOS**: `bin/Hyprland` is a wrapper that execs `.Hyprland-wrapped`, so `pgrep -x Hyprland`
  never matches. The tools and `rime-compositor-reload` / `rime-session-logout` decide by `XDG_CURRENT_DESKTOP`, then
  `HYPRLAND_INSTANCE_SIGNATURE`, then the process names (`.Hyprland-wrapp` included).
- **A home with only `hyprland.conf`** is refused by the Shell's installers, naming `rime-hypr-migrate`, which stays: it
  is what makes dropping `.conf` safe.

| Check | What it proves | Mutants (each observed failing; `artifacts/hypr-lua/mutants-os/`) |
|---|---|---|
| `checks.libexec` (in CI) | both `--self-test`s run with Hyprland 0.57 and xkbcli on PATH and the hardening cases are asserted to have run, not skipped (`libexec-run2.log`) | as the suites below |
| `tests/test-rime-display.sh` 93/0, `test-rime-input.sh` 123/0, `test-rime-firstrun.sh` 75/0, `test-rime-hypr-lua.sh` 27/0, `test-rime-session-helpers.sh` 9/0 (`os-suites/`) | escaping, validation, snap, mode fit, xkb refusal, no keyword ever invoked, detection, logout/reload commands, colours module | 18: `display-keyword-fallback`, `display-lua_str-no-control-escape`, `display-scale-down-before-up`, `display-fit-skips-mode-check`, `display-accepts-nan`, `input-lua_str-no-control-escape`, `input-main-skips-layout-check`, `input-ignores-unknown-option`, `input-no-model-check`, `firstrun-xkb-always-compiles`, `appearance-no-colors-module`, `display-no-signature-check`, `input-no-signature-check`, `input-pgrep-missing-traceback`, `reload-no-signature-check`, `reload-no-wrapped-name`, `logout-hyprlang-exit`, `input-reload-failure-swallowed` |
| rime-shell `tests/check-hypr-lua-only.sh` 51/0 (in ci.yml) | no conf dialect, no `hyprctl keyword` in `src/`, dispatch forms evaluated against a stub `hl.dsp`, installers Lua-only, colours output | its own self-test mutants, incl. hyprlang logout, hyprlang dpms, unknown dispatcher, hyprlang dpms action |
| `checks.hypr-lua` (VM, about 65 s of test script; not in CI, `nix/ci/checks-not-in-ci.txt`) | a real Hyprland + Rime Shell session: kept layout, rounding, accent (also after reload) and focus-mode gaps land through eval; 1.1 on 1280x800 → 1.0666667 in `hyprctl -j monitors`, no "Invalid scale" in Hyprland's log, `monitors.lua` carries it; layout `xx` refused with the note, `hyprctl -j devices` still `gb`; a `hyprland.lua` without Rime's modules opens the notice toast (`vm/probe-modules-missing.png`) and a restored one says "loaded again"; `configerrors` empty at start, after each subtest and at the end (`vm-run11-locked.log` + `vm-run12-locked.log` against the pushed flake.lock, `vm-run9.log` with the path override; `vm/`) | controls in the check itself: raw 1.1 by eval does log "Invalid scale"; `xx` written straight into `input.lua` moves the keyboard off `gb` |

Not proven here: a real login through rime-greet on hardware (VM only); bootc main (nothing of this is ported, see
the open-items row); `install-arch.sh` does not verify the `hyprland.lua` it appended to (open-items).

After the independent review (open-items "Independent review of `nix/hypr-lua-only`"): one eval chunk per layout with a
rollback from the live snapshot, an ICC refusal is not persisted and exits 1, only the closest refresh is current, the
scale snap is Hyprland-only, pgrep is per user, write failures are refusals, the self-tests detect a payload that runs,
the window helpers and rime-live-session speak `hl.dsp`, `session.lua` names the Adwaita cursor theme, and saved
keybind combos must be key names. 19 rime-os mutants, all FAIL (`artifacts/hypr-lua/review-fixes/os-mutants/`).

### 12.12 Typing and the default wallpaper in GNOME, Plasma and COSMIC (branch `fix/gnome-keyboard-and-wallpaper`)

Reported on release 2026.12.15.5: in GNOME "only a few keys work", and GNOME's wallpaper was not Rime's. The laptop
was not reachable; everything below was measured in VMs built from the shipped profile (`nix/hosts/profile.nix`)
with the variant's features, logged in through rime-greet with a typed password.

**What was found.**

- **fcitx5's panel was never drawn in GNOME.** GNOME Shell sends every key to fcitx5 (it owns `org.freedesktop.IBus`
  through its IBus frontend), and GNOME shows fcitx5's candidate and mode windows only through the kimpanel extension.
  Rime installed `pkgs.gnomeExtensions.kimpanel`, which is the newest build across GNOME 49-51: kimpanel 94, whose
  `shell-version` is 51 only. GNOME 50 refused it (`gnome-extensions info kimpanel@kde.org`: `State: OUT OF DATE`) and
  nothing owned `org.kde.impanel`, so with Pinyin on the letters went into a composition whose candidates were never
  shown. Hyprland is not affected: there fcitx5 draws its own panel. Fixed by taking kimpanel from the set built for
  the running shell's major version (`gnome50Extensions."kimpanel@kde.org"`, 92); evaluation fails if nixpkgs has
  none. With it, kimpanel is ACTIVE, GNOME Shell owns `org.kde.impanel`, and "nihao" then Space commits 你好 with the
  candidate window on screen. Typing the whole printable ASCII set with Pinyin on gives the same result with and
  without the fix (`bXc！“#$%&‘（）*+，-。/0123456789：<=>?@ABCDEFGHIJKLMNOPQRSTUVWXY`, 63 of 153 key presses reach
  the window, Enter does not): that is Pinyin composing the lowercase letters, not the panel.
- **With fcitx5's default group (keyboard-us) and the US layout, every key arrives** in GNOME, Plasma and COSMIC, on
  Wayland and through Xwayland, before and after the fix: the GTK 4 field holds exactly `bXc` plus all 95 printable
  characters and Enter activates it. `localectl`: layout `us`, model `pc104`, options `terminate:ctrl_alt_bksp`;
  `org.gnome.desktop.input-sources sources` `[('xkb', 'us')]`, `xkb-options` the GNOME default; every
  `org.gnome.desktop.a11y.keyboard` feature off; no remapper runs and no Hyprland-session program starts in GNOME;
  nothing in Rime seeds a per-user fcitx5 profile. So "only a few keys work" is **not reproduced**: the panel fix is a
  real defect found on the way, not a proven cause. Not covered: a real laptop keyboard, and a home directory that
  was used by a Hyprland session first.
- **GNOME's wallpaper** was nixpkgs': its GNOME module installs `zz-nixos-defaults.gschema.override`, which sets
  `picture-uri` to the NixOS "simple blue" artwork and `picture-uri-dark` and the screensaver's `picture-uri` to
  "simple dark gray". Rime's system dconf database now sets all three to
  `file:///run/current-system/sw/share/backgrounds/rime/default.jpg` (one image, so light and dark name the same
  file). It is a default, not a lock: the user's dconf database comes first, so a wallpaper set in Settings wins, and
  `gsettings reset` brings Rime's back (both asserted).
- **COSMIC's wallpaper** was the nebula compiled into cosmic-bg. cosmic-bg's own system default
  (`share/cosmic/com.system76.CosmicBackground/v1/all`) says `filter_by_theme: #true`, which cosmic-bg does not parse,
  so in cosmic-bg 1.11.0 its system default does not apply (measured: the same entry in the user's config with `true` shows Rime's
  wallpaper, with `#true` the nebula). Rime now ships that entry whole, naming Rime's wallpaper, ahead of cosmic-bg's.
  cosmic-bg 1.12 has one entry for each mode (`com.system76.CosmicBackground.{Dark,Light}`), and Rime ships both.
- **Plasma's wallpaper is not changed** (Plasma's own default image). Its default comes from the look-and-feel
  package (Breeze), so changing it means a Rime look-and-feel or a `plasma-org.kde.plasma.desktop-appletsrc` seeded
  per user; not done here. Since §12.17 it is Rime's, through Rime's global theme.
- **Not a keyboard fault, found on the way:** in GNOME Console in the VM, the terminal greeting's queries
  (`rime-term-graphics`: CSI 14 t and DA1) were answered after its 35 ms deadline, and the replies
  (`480;720t61;1;21;22;28c`) sat in the first prompt's input line, in front of whatever was typed first. Not fixed
  here; the test sends an empty Enter first.

**Why `desktops-install` did not catch it.** It logs in to each desktop and checks processes, the environment and
the secrets owner; nothing was ever typed into an application, and nothing switched fcitx5 to an engine that uses
its panel.

**Checks** (`nix/tests/desktops-typing.nix`): `desktops-typing-{gnome,gnome-gaming,kde,cosmic}` type
"abc", Left, Left, Backspace, Right, "X", End, every printable ASCII character and Enter into a GTK 4 field on Wayland
and through Xwayland, and a command into the desktop's terminal; the log names every character that did not arrive and
every key press the window saw. Each key goes to the field once the window has logged every earlier key released: sent
10 ms apart, a loaded runner delivered them to COSMIC in bursts and Shift landed on the wrong key ("Xc" for "bXc"). GNOME also asserts kimpanel and `rime@rimeos.org` ACTIVE and `org.kde.impanel` owned
by GNOME Shell, the Pinyin round, and the three wallpaper keys; GNOME and COSMIC compare a strip of the screenshot
with the wallpaper scaled to the screen. GNOME closes its overview with Escape first: at login the overview has the
keyboard and a window started from outside the shell does not take it.

| Mutant | Fails at |
|---|---|
| gnome `kimpanel-latest` (`pkgs.gnomeExtensions.kimpanel` again) | kimpanel `State: OUT OF DATE` |
| gnome `nixos-wallpaper` (nixpkgs' artwork ahead of Rime's database) | `picture-uri` is nix-wallpaper-simple-blue.png |
| gnome `slow-keys` (Slow Keys on in a database ahead of Rime's) | the first round, before typing: Escape no longer closes the overview |
| kde `slow-keys` (`/etc/xdg/kaccessrc` SlowKeys) | the GTK 4 field gets nothing (0 key presses) |
| cosmic `cosmic-wallpaper` (cosmic-bg's own default ahead of Rime's) | the screen shows the nebula |

### 12.13 Any combination of desktops (2026-12-14, branch `feat/multi-desktop`; D3 superseded)

Why: a machine had GNOME switched on, then `rime install kde` was refused ("GNOME is installed; Rime adds one other
desktop at a time"), even though GNOME was only switched on: the release it ran built no GNOME system, so neither
desktop could be installed. D3 is replaced by any combination.

**What the release builds.** Every subset of the offered features: 2^5 = 32 variants, one wave of 32 hosted legs
(updates-and-release.md §7); since the opt-in anti-cheat entry, 48 and two waves (anticheat.md). The cost per extra desktop on one machine is its closure delta, about the sum of the
single-desktop deltas (plain with all three: +5.829 GB measured against the sum's 6.055 GB, §3.3); the floors use the
sum, an upper bound (`floors.nix`, every combination published, largest plain-cosmic-gaming-gnome-kde-virtualization
26 / 24 GB).

**Evaluation, measured in the rime-nix container (Nix 2.35.4), peak RSS of one evaluator:**

| What | Before (each variant's `system` attribute, retained) | After (`withSystem`) |
|---|---|---|
| the 32 toplevel drvPaths (`rime-release.drvPaths`, what the base job evaluates) | 825.6 s, 20.8 GB | 118.8 s, 7.48 GB |
| `rime-release-plan` (32 variants) | 291 s, 21.1 GB | in `checks.release-plan` below |
| `checks.desktops-eval` (32 variants, build included) | not run (would hold 32 systems) | 130.9 s, 8.95 GB |
| `checks.release-plan` (32 variants, build included) | not run | 135.0 s, 6.49 GB |

At 16 variants the retaining readers already peaked at 11-12.5 GB (`nix/ci/eval-heavy.txt`); at 32 the two measured
above peaked at 20.8 and 21.1 GB, beyond a hosted runner's 16 GB. `withSystem f` (variants.nix) evaluates a variant's
system inside a function call and keeps only what `f` returns, so the evaluator frees each configuration once its result
is forced. The readers of all variants use it: the plan, the matrix's `toplevel`/`drvPaths`, `rime-release-toplevels`,
desktops-eval, release-plan, release-licences, bridge-published-boot, update-floors, update-variants, and
settings-integrations-eval. That last one was missed at first and still read `system`: it peaked at 13,591 MiB on a
15,983 MiB hosted runner (the PR's review); with `withSystem` its evaluation peaks at 7.2 GB (rime-nix container,
2026-12-15). Code that reads one or two variants keeps `system`.

**Coexistence found by evaluating plain-cosmic-gnome-kde** (§4, "Several desktops"): COSMIC's global qt5ct (moved into
COSMIC's session), `programs.ssh.askPassword` defined twice at mkDefault by GNOME and Plasma (GNOME's wins), and the
display-manager guard, which was only the at-most-one assertion.

**Found by the login test, and older than any combination.** KUnifiedPush's distributor (`kunifiedpush`, pulled in by
Plasma) is a systemd user unit `WantedBy=graphical-session.target`; its autostart entry is `X-systemd-skip=true`, so the
autostart overrides of §4 could not catch it. Once KDE Plasma was installed it ran in every graphical session: GNOME,
COSMIC and Rime's Hyprland (`checks.desktops-together-login`, first run). KDE's entry now gives the unit
`ConditionEnvironment=XDG_CURRENT_DESKTOP=KDE`; the test asserts it runs in Plasma and nowhere else, and `desktops-eval`
checks the condition on every KDE variant. No GNOME process (gnome-shell, gsd-*, evolution's services) and no COSMIC
process ran in another desktop's session (the process list of each login). GNOME's `gnome-mimeapps.list` is read only
under `XDG_CURRENT_DESKTOP=GNOME` (the desktop-specific list), so it does not change another desktop's defaults. Plasma
(`kde-mimeapps.list`, from plasma-desktop) and COSMIC (`cosmic-mimeapps.list`, from cosmic-session) ship theirs the same
way, and each names its own file manager for `inode/directory`. nixpkgs' GNOME module, though, also puts a plain
`mimeapps.list` naming Nautilus for `inode/directory` on every session's `XDG_DATA_DIRS`
(`environment.sessionVariables`), ahead of the system profile where the other two lists sit, and xdg-mime and GLib read
each data dir's lists in turn: with GNOME installed, folders in Plasma and COSMIC resolved to Nautilus (mutant
`desktop-lists`: xdg-mime and gio both answered `org.gnome.Nautilus.desktop` under `XDG_CURRENT_DESKTOP=KDE` and
`COSMIC`). KDE's and COSMIC's entries (`nix/desktops`) now repeat their folder default in `/etc/xdg/kde-mimeapps.list`
and `/etc/xdg/cosmic-mimeapps.list`; a config dir outranks every data dir. Rime's own sessions had no list at all, so
the first `mimeinfo.cache` on `XDG_DATA_DIRS` decided, and the Flatpak export dirs precede the system profile there
(nixpkgs' flatpak module adds them to `environment.profiles` at normal priority; the system profile is `mkAfter`): a
Flatpak Filelight opened every folder on a laptop. Without a Flatpak the session still did not choose: with GNOME
installed, GNOME's list above named Nautilus in Rime's sessions too, and COSMIC Files sorts ahead of Thunar in the
system's own cache. `nix/modules/desktop.nix` now writes `/etc/xdg/{hyprland,niri,labwc}-mimeapps.list` (folders in
Thunar, PDF in Evince, the common image types in qimgv, audio and video in mpv), read only in those sessions. Not
`/etc/xdg/mimeapps.list`: a config dir outranks a data dir, so a global entry opens folders in Thunar under GNOME too
(`checks.desktops-together-login`'s mutant `global-defaults`; Plasma and COSMIC keep theirs there only because their
`/etc/xdg` lists come before `/etc/xdg/mimeapps.list`). The user's `~/.config/mimeapps.list` still comes first
everywhere. The greeter is not themed by any of this: `rime-greet-session` is `#!/bin/sh` run by greetd and sources no
profile, so nothing in `/etc/set-environment` reaches it; no global theme setting is the cause of a greeter or
lock-screen border.

**Tests.** `checks.desktops-together-install` (the half-state, the waiting line, KDE beside GNOME, remove one keeps the
other) and `checks.desktops-together-login` (a login into GNOME, Plasma, COSMIC and Hyprland on one system with all
three: portal backend, one notification daemon, polkit agent, one Secret Service, no other session's processes, Rime's
environment absent, rimed's power profiles, folders in the session's own file manager with a Flatpak app claiming them).
Neither fits a hosted runner's disk (`checks-not-in-ci.txt`).

### 12.14 What a first login starts in the background (2026-12-16, branch `fix/plasma-background-services`)

Why: on a laptop with GNOME, KDE Plasma and COSMIC installed, the first Plasma login started Baloo and Akonadi.
Baloo indexed 809,481 files into a 548 MB index in four minutes, its two processes at 728 and 604 MB RSS. Akonadi
ran 17 processes at 1.36 GB RSS with MariaDB and produced most of the first minute's 641 journal warnings. The
product puts battery and no surprise background work first.

**How it was measured.** `checks.desktops-background-{gnome,kde,cosmic}` log in through rime-greet on the release's
plain-`<desktop>` system: 4 GB, 4 vCPUs, software rendering (pixman, llvmpipe), so CPU figures are inflated and
only comparable with each other. At 60 s and at 180 s after the login the check prints:
- the user's processes (`ps -u rime`) with RSS and CPU time;
- the user slice's `cpu.stat` usage and `memory.current`;
- the journal lines of uid 1000 at warning or worse in the first minute.

The VM's home folder is empty, so Baloo's work there is tiny: the laptop's figures above are the cost. The "before"
row is nixpkgs' defaults (Merkuro installed, no baloofilerc); the CPU-seconds move by a few seconds between runs of
the same system under software rendering.

| Desktop, at 180 s | Processes | Summed RSS | User slice CPU-s / memory | Journal warnings, first minute |
|---|---|---|---|---|
| KDE Plasma before | 65 | 2,956 MiB | 18.2 s / 1,277 MiB | 567 |
| KDE Plasma, Merkuro back (mutant) | 63 | 2,894 MiB | 20.1 s / 1,259 MiB | 551 |
| KDE Plasma after | 46 | 1,557 MiB | 16.4 s / 869 MiB | 309 |
| GNOME (unchanged) | 67 | 1,498 MiB | 8.6 s / 803 MiB | 184 |
| COSMIC (unchanged) | 64 | 2,089 MiB | 8.9 s / 1,445 MiB | 214 |

**KDE Plasma, what started and what was done.**
- **Baloo** (1 process, 32 MiB in the VM). `kde-baloo.service` starts only when
  `baloofilerc:Basic Settings:Indexing-Enabled` is true (`kde-systemd-start-condition`), and it is true when the key
  is missing. KDE's entry now ships `/etc/xdg/baloofilerc` with `Indexing-Enabled=false`. System Settings → Search
  → File Search writes the user's own `~/.config/baloofilerc`, which wins: the check writes `true` there and the
  indexer runs at the next login.
- **Akonadi** (17 processes, 1,304 MiB: akonadi_control, akonadiserver, MariaDB, 14 agents and resources). nixpkgs'
  `plasma6` sets `programs.kde-pim.enable = mkDefault true`, which installs Akonadi, KMail, Kontact and Merkuro. A
  `busctl --user monitor` in the VM showed plasmashell asking for `org.freedesktop.Akonadi.Control` just before
  systemd started `akonadi_control.service`. plasmashell had Merkuro's contact widget (`org.kde.merkuro.contact.applet`) and Akonadi's libraries
  mapped. The widget is a system tray item (`X-Plasma-NotificationArea`), so Plasma's tray loads it at every
  login, and it starts Akonadi. With `programs.kde-pim.merkuro = false` nothing started Akonadi in three minutes,
  and neither did a KRunner search. KMail, Kontact and Akonadi stay installed: the check runs `akonadictl start` and
  sees akonadiserver come up, so a PIM app still has it. This is narrower than turning `programs.kde-pim` off, which
  would also remove KMail and Kontact from machines that have them. Closure: two paths fewer (merkuro 13.2 MB,
  mimetreeparser 2.4 MB NAR), 15.6 MB; removing all of `programs.kde-pim` would have been about 0.60 GB. The KDE
  delta in this file (2.424 GB, 2026-11-03) stays: plain-kde over plain measures 2.398 GB at this branch
  (13,471,509,592 against 11,073,101,960 bytes), and the floors add it as an upper bound.
- **Absent, measured**: KDE Connect, Discover and its PackageKit notifier (Discover is excluded, D15),
  plasma-browser-integration's host, plasma-welcome and kalendarac ran in neither census.
- **Kept**: xembedsniproxy (29 MiB) draws the tray icons of X11 apps under XWayland, such as Steam's.
  DrKonqi's `drkonqi-coredump-processor --pickup` (17-19 MiB) is KDE's crash handler; its Sentry upload runs only
  when a report is waiting. Neither used measurable CPU.

**GNOME, nothing changed.**
- Evolution Data Server: 6 processes, 271 MiB, 0 s CPU. GNOME Shell's calendar reads it (nixpkgs' `gnome.nix` sets
  `services.gnome.evolution-data-server.enable = true`, not as a default). evolution-alarm-notify (83 MiB) is its
  reminder service.
- LocalSearch did not run: `localsearch-3.service` was skipped at the login on its own condition,
  `ConditionEnvironment=XDG_SESSION_CLASS=user`, which the user manager's environment did not yet carry. Whether
  a search in Files starts it later is not measured.
- GNOME Software is excluded (D15), and nixpkgs leaves PackageKit off.

**COSMIC, nothing changed.** No indexer, no address-book or calendar service, and no store or PackageKit ran. The
largest processes are the compositor, cosmic-initial-setup on a first login, the app library, the portal, the
launcher and the panel.

**Tests.** `checks.desktops-background-kde` asserts:
- no `baloo_file` and nothing of Akonadi at 60 s and at 180 s;
- the indexing default reads `false`;
- Akonadi starts on `akonadictl start`;
- a user's own `true` starts the indexer at the next login.

Its mutants `merkuro` (Merkuro back) and `baloo-on` (the file removed) each fail. `checks.desktops-eval` checks every
variant: the file and its value in KDE variants, its absence elsewhere, and Merkuro installed nowhere. The GNOME and
COSMIC checks print their census and assert only the login, like shell-kept's pacing table.

**Not verified here.** The laptop's own numbers after the change (the VM's home is empty). Kontact from Flathub
building Akonadi into its Flatpak was read from its manifest, not run.

### 12.15 What `rime install` and `rime remove` say (2026-12-16, same branch)

- A same-release install no longer prints the update's lines ("2026.12.15.10 → 2026.12.15.10", "this update
  installs for the next restart."). The desktop's own line comes last, because Settings → Desktops shows the line it
  recognises: "KDE Plasma is removed at the next restart; until then it stays at the login screen." The rime-shell
  page reads both the old wording and this one.
- On a machine running an older release than the newest it has installed (the high-water mark: a newer release
  waits for the restart, the machine was rolled back, or an older generation was started from the boot menu),
  `rime install|remove <desktop>` changes nothing and exits 1 (`newest_first`, desktop.rs, asked before the switch
  file is written). It says: "this machine is running R1, older than the newest release it has installed (R2).
  Desktops can only be added or removed on the newest installed release: restart into R2, or run `sudo rime update`
  (and restart if it asks), then run `sudo rime install gnome` again. Nothing was changed." The reason is the
  downgrade guard (update.rs `os_step_from`, step 6): it installs nothing older than the high-water mark, the running
  release included, so before this refusal `rime install gnome` on such a machine switched GNOME on, installed nothing,
  exited 0 and said "selected for this machine … `sudo rime update` installs the system that carries it", and a
  rolled-back machine could not change desktops at all. That is still true: the refusal only says so before writing
  anything. Lifting it needs a deliberate change to the downgrade guard (a same-release exemption), not an exception
  here. `checks.update-e2e` runs both verbs on its rolled-back client and checks exit 1, no switch file, the same
  profile and the same generations. The `rime` that runs is the running release's, so the refusal protects only
  machines whose running release already has it.
- An earlier version of this branch compared against the system profile instead (`newer_staged`), suggested
  `sudo rime update --pin <running release>` as a way to stay on an older release, and let the same-release install
  run on a rolled-back machine. Review found that the downgrade guard then refused it anyway, and that `--pin` added a
  hold (no OS updates, security fixes included) without making the change possible. Both were removed.
- Every line that ends a desktop install or removal is pinned, as printed and with its exit status, in
  `rimed/rime/tests/fixtures/desktop-outcomes.tsv` (`every_desktop_outcome_line_is_the_one_settings_parses`).
  rime-shell keeps the same file at `tests/fixtures/desktops/outcomes.tsv` and checks that Settings → Desktops shows
  the status in its first column for each line. A line the page does not recognise shows "Restart to finish" on the
  row, never "Installed".
- A root-only verb run without sudo on NixOS names what it changes there, not bootc's /ostree and /boot.
  `rime update --check` needs no root on NixOS (§8.3 of updates-and-release.md), and the CLI's root gate now lets it
  through; `checks.update-client` runs it as `nobody`.

### 12.16 Orca in every desktop after one GNOME login (branch `fix/screen-reader-leak`)

What a laptop showed: after its first GNOME login, `~/.config/systemd/user/orca.service` and
`graphical-session.target.wants/orca.service` were links to one Orca build in `/nix/store`, and Orca started at every
later login in every desktop. In COSMIC it ran beside COSMIC's own Orca, and COSMIC's switch did not stop it.

How, from the sources at the pin and measured in VMs:

- **GNOME enables orca.service for good.** gnome-settings-daemon 50.1 answers `screen-reader-enabled` true by
  starting orca.service and enabling it in the user's unit directory (`plugins/a11y-settings/`,
  `gnome_settings_systemd_manage_unit`: `EnableUnitFilesWithFlags`, flags 0). The enable follows nixpkgs'
  `[Install] WantedBy=graphical-session.target`, and its top-level link takes the place of
  `/etc/systemd/user/orca.service` with one store path. `checks.desktops-screen-reader-gnome` prints both links.
- **orca.service starts under every graphical session**: nothing in it names GNOME. In COSMIC, cosmic-session starts
  its own orca as well.
- **The start does not depend on the enable.** `gnome_settings_systemd_manage_unit` sends `StartUnit` and
  `EnableUnitFilesWithFlags` as two separate calls. Only the start's result is handled (a failed start spawns orca
  directly); a failed enable is logged as a warning. So after an Orca update, when the old `.wants` link makes the
  enable fail with "File exists", GNOME still starts the reader, and the old link pins the old build until the next
  garbage collection breaks it.
- **Who turned the key on is not known for that laptop.** No Rime code writes it. A fresh user's first login to
  Hyprland, GNOME, Plasma and COSMIC leaves it unset, and a bus monitor records no write of it (checks below). What
  can write it without the user asking: COSMIC Initial Setup before §12.9's patch sent `ScreenReaderEnabled` true.
  at-spi-bus-launcher stores that value through the dconf profile it was started with. Started in COSMIC, that is
  COSMIC's own database (`start-cosmic` sets `DCONF_PROFILE` to `user-db:cosmic` over `user-db:user`). Started in an
  earlier Hyprland session whose user manager is still running at the COSMIC login, it is the user's own database,
  the one GNOME reads (measured 2026-12-15: Hyprland, then COSMIC on the same user manager, then
  `ScreenReaderEnabled` true is written to `/ca/desrt/dconf/Writer/user`).
- **COSMIC's switch does not reach GNOME or Hyprland.** With the launcher started in COSMIC, turning the reader off
  writes COSMIC's database only, and the user's own database still says on (`checks.desktops-screen-reader-cosmic`).

Fix (`nix/modules/desktop.nix`, the two session scripts in `nix/modules/screen-reader-session.nix`):

- A drop-in gives orca.service an `ExecCondition=` (`rime-orca-condition`). The unit runs when
  `XDG_CURRENT_DESKTOP` names GNOME or Plasma, or when `RIME_SCREEN_READER` names a logind session that is active or online.
  A session that logind says is closing, or that it has no such session for (`org.freedesktop.login1.NoSuchSession`),
  skips it: inactive, `Result=exec-condition`, no restart. When logind gives no answer three times, the unit starts
  (gdbus is given 5 s per call; with logind stopped in the VM each unanswered look took 9 to 10 s, and the reader
  started 19 s after the first unanswered look was logged): a session that cannot be shown to have ended keeps the reader its user asked for, a crashed
  reader's restart included. GNOME's enable keeps working in GNOME. In Hyprland, niri and COSMIC a GNOME
  enable starts nothing, and COSMIC runs one Orca. Plasma 6.8's own switch and shortcut are the same enable and start
  of this unit, so there the two desktops share the setting: a reader turned on in GNOME is on in Plasma, where
  Plasma's switch shows it and turns it off. (Until December 2026 the unit was skipped in Plasma and its switch did
  nothing.)
- `rime-screen-reader on` sets `RIME_SCREEN_READER` to its session's id (`XDG_SESSION_ID`, else the user manager's
  `RIME_SESSION_ID`, else `none`). It then starts the unit and checks `is-active`, because a skipped start exits 0.
  With `none` the unit is skipped and the switch runs orca directly, outside the unit: a reader with no restart,
  which no session end stops. When the unit runs, the switch starts `rime-screen-reader-session.service`. That
  service sleeps on an inotify watch of `/run/systemd/sessions` (the directory `sd_login_monitor(3)` watches;
  logind moves a new file for the session into place at every state change, closing included, and deletes it when
  the session goes) and asks logind for the session's state only when that session's file changes. While the
  session lives it does not wake. Measured in the VM over 60 s with the reader on: 0 context switches and 0 µs of
  CPU for the watcher and its inotifywait. The 2 s poll it replaces: 90 context switches of its shell and 458 ms of
  CPU (`checks.desktops-screen-reader-gnome` and its `polling` mutant). When the session is closing or gone, it unsets
  the variable and stops orca.service, unless a newer session has asked since. A look logind does not answer is
  not an end: the reader stays, and the watcher looks again after 1, 2, 4 ... up to 60 s. If the watch itself cannot
  be set up, the watcher exits and the reader stays on unwatched; the condition still skips a restart once the
  session has ended. So a user manager that outlives the session (a second login of the user, logind's
  `UserStopDelaySec`) carries no reader into the next desktop. `off` unsets the variable. When the unit is
  `activating`, `reloading` or `auto-restart`, the switch does not start a second orca beside it.
- **One reader per user.** orca.service is a unit of the user's systemd manager, which all of that user's
  simultaneous sessions share. A reader Rime's switch started in one session is the reader of every session of that
  user, and it stops when the session that asked for it ends, even while another of the user's sessions goes on.
- `rime-screen-reader-links.service` (user, oneshot) runs when the user manager starts, which is at a login after
  the user had no session. It is not every login. It removes a symlink named `orca.service` from
  `~/.config/systemd/user` only when its target is `/nix/store/<hash>-orca-*/{share,lib}/systemd/user/orca.service`
  and one of these holds:
  - it is the top-level link that takes the place of the system's unit;
  - its target is gone;
  - it is a `.wants` link while `screen-reader-enabled` is not true in the user's own database;
  - it is a `.wants` link to another Orca build than the one `/etc/systemd/user/orca.service` resolves to, so
    GNOME's next enable links the current build.

  With Plasma installed the `.wants` link is Plasma's only record of the user's choice, so instead of the last three
  it is kept, and moved to the build the system runs.

  Each removal goes to the journal with its reason (`journalctl --user -t rime-screen-reader-links`). Nothing else
  is touched. It reads the user's own database (the
  one GNOME reads), not a `DCONF_PROFILE` a COSMIC session left in the user manager.

**A reader that starts by itself in Rime's own sessions has no supported way after this change.** Rime's switch
lasts for the session it was pressed in. The next login starts without a reader until the switch is pressed again
(Super+Alt+S, which runs `rime-screen-reader toggle`: Rime Shell binds it in Hyprland and niri, and labwc and the
greeter bind it in their own configuration). GNOME's own switch lasts across logins, in GNOME only. Running the switch from a session's autostart would ask in that session's name, but no check covers
it.

Not fixed: a home whose own database says `screen-reader-enabled` true keeps the reader in GNOME. Rime cannot tell
that apart from a user who switched it on, so the `.wants` link stays, and GNOME would recreate it anyway. To turn
it off, use GNOME's switch (Settings, Accessibility), or run this once as that user:

```
gsettings set org.gnome.desktop.a11y.applications screen-reader-enabled false
```

| Check | Proves | Mutant, which must fail it |
|---|---|---|
| `checks.desktops-screen-reader-gnome` | First logins to Hyprland and GNOME (fresh home, and after Hyprland): key unset, no orca, no links, no bus write turning it on. GNOME's switch: orca runs, both links appear. Next Hyprland login: no orca, unit skipped (`Result=exec-condition`), the top link removed and logged, the `.wants` link kept. After an Orca update (the `.wants` link names an older build): the next GNOME login removes it, GNOME starts orca and links the current build. Rime's switch in Hyprland, run with Hyprland's own environment (what Super+Alt+S gets): orca under orca.service, asked in the seat session's id. The watcher's wakeups over 60 s. logind frozen (SIGSTOP): orca killed comes back under the unit, the watcher keeps it, both log the unanswered look; after logind answers again the reader is still on. No session id (`none`): the unit is skipped and orca runs directly, outside it. The laptop's links with the reader off are removed with their reasons (one dangling, one live to the current build). Two decoys named `orca.service` stay: a user-written one, and one in a store path that is not Orca's. Every bus-write record has a positive control. | `no-condition` (unit runs anywhere), `no-repair` (no links unit), `polling` (the watcher as it was: `loginctl` every 2 s), `watcher-fails-closed` (an unanswered look taken for the end), `condition-fails-closed` (three unanswered looks taken for the end) |
| `checks.desktops-screen-reader-cosmic` | The laptop's state planted (key on, both links): COSMIC runs one orca, the same process 10 s later, orca.service skipped with no restarts. COSMIC's switch stops it, and the key is off in COSMIC's database and still on in the user's. Then a user manager that outlives the session (`UserStopDelaySec=10min`), with the key on and GNOME's wants link: Rime's switch in Hyprland, run with Hyprland's own environment, the session ends, and orca stops with it and the variable goes. The COSMIC login on the same manager runs one orca, COSMIC's own, with orca.service not running, and a start asked in the dead session's name is skipped (`Result=exec-condition`). | `no-condition`; `unbound` (the condition takes any value of the variable); `no-watcher` (no session watcher) |
| `checks.desktops-typing-{gnome,kde,cosmic}` | The first login has no screen reader: the key read through the session's profile, `ScreenReaderEnabled` false (COSMIC, the only one that has it since at-spi2-core 2.62), no orca, no links. | (the suite's own) |
| `checks.desktops-typing-gnome-screen-reader` | The laptop's state in GNOME: orca runs, and every printable key still reaches the app and the terminal. | none: a guard |

### 12.17 Rime's look in GNOME, Plasma and COSMIC (branch `feat/desktops-rime-look`)

Andre: *"all the desktops like gnome, kde, whatever should still have the stylised rime appearance as in, dark mode,
rime default accent colour etc"*. Each desktop now starts dark, with Rime Blue as its accent (or the nearest its
settings allow), Rime's wallpaper and Rime's cursor. Every value is a system default: a choice the user makes in the
desktop's own settings is written to their home and wins, and nothing here locks a key. One thing writes to a home:
Rime's own sessions clear a `qt6ct.conf` that keeps Qt apps light, in two exact cases (§12.20).

**One source.** `nix/desktops/look.nix` holds the values, each taken from what Rime's own sessions already use:
the accent is `rime_blue` read from `files/branding/ridge/src/palette.json` (`#91C2DC`), the light-theme accent
`rime_blue_deep` (`#3682AA`), the cursor the one Rime's Hyprland session exports (`Adwaita`, 24), the wallpaper Rime
Shell's. `checks.desktops-eval` fails unless that accent equals the greeter's Drift mark in the built greeter
(`rime-ridge-files`' `shell.qml`) and Rime Shell's (`RimeMark.qml` `brandAccent` in the locked rime-shell input), and
unless the cursor equals `session.lua`'s.

| Desktop | Set | Where |
|---|---|---|
| GNOME | `color-scheme` `prefer-dark`, `accent-color` `blue`, `cursor-theme` `Adwaita`, `cursor-size` 24, the wallpaper (§12.12) | Rime's system dconf database (`programs.dconf.profiles.user`), behind the user's own |
| Plasma | `[KDE] LookAndFeelPackage=org.rimeos.desktop`, `[General] AccentColor=145,194,220`, `accentColorFromWallpaper=false` | `/etc/xdg/kdeglobals` |
| Plasma | the global theme `org.rimeos.desktop` ("Rime"): Breeze Dark's own `contents/defaults` with `Image=Rime` and `cursorTheme=Adwaita`, its preview; everything else falls back to Breeze | `share/plasma/look-and-feel/org.rimeos.desktop` (`rime-plasma-look`) |
| Plasma | the wallpaper package `Rime`: one image, a link to Rime's wallpaper | `share/wallpapers/Rime` (same package) |
| COSMIC | the dark and light themes, built with Rime Blue (dark) and Rime Blue Deep (light) by libcosmic's own `ThemeBuilder`, and the builders' accent | `share/cosmic/com.system76.CosmicTheme.{Dark,Light}/v2/*`, `...{Dark,Light}.Builder/v2/accent` (`rime-cosmic-theme`, hiPrio over cosmic-settings') |
| COSMIC | `XCURSOR_THEME=Adwaita`, `XCURSOR_SIZE=24` unless already set | Rime's COSMIC session wrapper |

**Why each is done that way.**

- *GNOME's accent is `blue`.* GNOME 50 offers nine named accents, not a colour. libadwaita's own
  `adw_accent_color_nearest_from_rgba` (OKLCH) picks blue for Rime Blue: its hue is 231.7 degrees, just above the 230
  degree line between teal and blue. The same function maps the colour Plasma and COSMIC hand to libadwaita apps
  through the portal, so a libadwaita app shows blue in all three. Blue is also GNOME's schema default, so setting it
  in the shared database changes nothing in Rime's own sessions (the GTK portal Hyprland and labwc use does not
  forward an accent, and libadwaita there reads the same key).
- *Every GNOME key equals what the shared dconf profile already answered* (Rime's `prefer-dark` for every variant,
  GNOME's defaults for the rest). That is why they are safe to set: the same profile is read in Hyprland, niri and
  labwc. `checks.desktops-eval` fails if a variant without GNOME gets any of them.
- *Plasma needs a global theme, not only `/etc/xdg`.* At the first login startplasma applies the global theme named
  by `LookAndFeelPackage` into `~/.config/kdedefaults`, which comes before `/etc/xdg`. With Breeze's that writes
  `ColorScheme=BreezeLight`, Breeze's cursor and Breeze's wallpaper over anything `/etc/xdg` says. Rime's global theme
  is Breeze Dark's defaults file with two lines changed; the build fails if Breeze Dark's file stops containing the
  lines it replaces or if more than two lines differ. Plasma then reapplies the colour scheme with
  `AccentColor`, so the scheme's selection and focus colours are Rime Blue, written by Plasma itself.
- *Plasma's wallpaper* comes from the global theme's `[Wallpaper] Image=Rime`, which Plasma resolves to
  `share/wallpapers/Rime`. The lock screen uses the same image plugin and default.
- *COSMIC's theme is generated, not written by hand.* COSMIC apps read the built theme
  (`com.system76.CosmicTheme.Dark/v2`), not the builder, and nothing rebuilds it from a builder at login. So the
  package sets the accent on the builder cosmic-settings ships and runs libcosmic's `ThemeBuilder::build` on it
  (`nix/integrations/cosmic/theme`, with the libcosmic the Rime applet is pinned to, the one cosmic-settings 1.11.0 is
  built from): the same function and input COSMIC Settings uses when a person picks that accent, so the files are the
  ones COSMIC Settings would write for them. The accent reaches most keys (every component's focus and selected
  colours), so the whole theme is installed. The build fails if a key the shipped theme has is missing or if the
  accent or the mode is not the one asked for. Measured, and logged by the build: built from the unchanged builder,
  the theme already differs from the one cosmic-settings ships in `accent_button`, `primary` and the three
  `transparent_*` keys (and `background` in the light theme); in the shipped dark `transparent_primary`, for one, the
  colours have alpha 0xE6 where a fresh build has 0xFF. So with Rime's theme those keys are what anyone gets who has
  picked an accent in COSMIC Settings. COSMIC is
  dark by default already (`Mode/v1/is_dark`).
- *COSMIC's accent and the logout.* A first version of this branch shipped this theme, and
  `checks.desktops-together-login` then failed in 4 of 9 runs at the COSMIC logout, so the theme was taken out. The
  hang turned out to be on main as well, about one COSMIC logout in five, and Rime patches the daemon since (§12.19);
  the theme came back after that (§12.20).
- *GTK and Qt apps* (measured in the VM checks, first login, empty home). GTK 3 apps are dark in all three: Rime's
  `/etc/xdg/gtk-3.0/settings.ini` (`gtk-application-prefer-dark-theme=1`) in GNOME and COSMIC, and in Plasma the GTK
  settings kde-gtk-config writes from Breeze Dark. Qt apps were already dark in GNOME (Qt's GTK 3 theme takes the same
  setting) and are dark in Plasma (Breeze Dark).
- *Qt apps in COSMIC* were light (window `#efefef`), and not because of Rime's qt6ct file. COSMIC's session named the
  qt5ct platform theme (start-cosmic's fallback when CuteCosmic is missing; nixpkgs has none), which in a Qt 6 app
  is qt6ct. qt6ct reads only `~/.config/qt6ct/qt6ct.conf`, copying the system default there the first time if the file
  does not exist. At every login cosmic-settings-daemon resets its own Qt export (its "apply the theme to all apps"
  setting is off by default), and libcosmic's reset creates that file, empty, when it is missing (measured: 0-byte
  `qt5ct.conf` and `qt6ct.conf` at login; `cosmic-theme` `get_conf_path`). So qt6ct never saw a default. Measured in
  the COSMIC session with each platform theme: none, light; `gtk3`, dark; `xdgdesktopportal`, dark (`#323232`, Qt's
  Fusion in its dark scheme). Rime's COSMIC session wrapper now names `xdgdesktopportal`, which follows the portal's
  colour scheme, so Qt apps also turn light when the user picks light mode in COSMIC.
- *Rime's own sessions' Qt.* Rime's `/etc/xdg/qt6ct/qt6ct.conf` named its dark palette by the bootc path,
  `/usr/share/qt6ct/colors/darker.conf`, which NixOS does not have, so a Qt app in Hyprland, niri or labwc fell back to
  Qt's light palette. The palette is now installed at `/etc/xdg/qt6ct/colors/darker.conf` and the file names that
  path. Not a store path: qt6ct copies the file into the home at the first Qt app and reads only the copy, so a store
  path there would break when that generation is collected. Measured in the look checks: a Qt app in Hyprland after
  the desktop is dark (window `#222020`, darker.conf's).
- *Plasma's accent as apps see it.* Plasma applies `AccentColor` to the colour scheme the way System Settings does
  when a person picks it (plasma-workspace `colorsapplicator.cpp`): the focus colour is Rime Blue, the selection is
  Rime Blue mixed 70 % over the view's background (`107,142,161` on Breeze Dark), and that selection is what the
  portal hands apps as `accent-color`.

**Not matched exactly.**

- GNOME's accent is `blue` (GNOME's #3584e4), not Rime Blue: GNOME has no free accent colour.
- libadwaita apps show blue everywhere, for the same reason.
- No font is set. Rime has no named UI font (Rime Shell uses the generic `sans-serif`, its terminal the generic
  `monospace`), and the desktops' own defaults resolve through the same fontconfig.
- Icons stay each desktop's own (Adwaita in GNOME and COSMIC, Breeze Dark in Plasma); Rime has no icon theme of its own.
- Plasma's window decorations, splash, and Plasma style are Breeze's (Plasma's dark style follows the colour scheme).
- Plasma's light theme, when a user picks Breeze Light, keeps whatever accent the user picked; Rime Blue Deep is used
  only by COSMIC's light theme.
- Plasma's selection colour, and so the accent apps get through the portal, is Plasma's 70 % mix of Rime Blue over
  the background, not Rime Blue itself.
- No `XCURSOR_*` in Plasma's environment: Plasma keeps the cursor in `kcminputrc` (Adwaita, asserted).

**Not covered.**

- A user who picks light mode in GNOME or COSMIC gets light GTK 4 and libadwaita apps, but GTK 3 apps stay dark, and
  in GNOME Qt apps too (measured). GTK 3 has no colour-scheme setting, and Rime's `/etc/xdg/gtk-3.0/settings.ini` says
  dark for every desktop; Qt's GTK 3 theme in GNOME follows that. Before this change it was the same in GNOME.
  To make them light, a user sets `gtk-application-prefer-dark-theme=0` in `~/.config/gtk-3.0/settings.ini`. Why
  COSMIC's settings daemon does not change that: §12.20.
- Homes that already had `~/.config/qt6ct/qt6ct.conf` kept it: a copy made before this change still named the
  `/usr/share` palette, and in a home where COSMIC has run it was empty. In both Qt apps in Rime's own sessions stayed
  light. Rime's sessions repair both cases since §12.20.
- COSMIC's own Qt export ("apply the theme to all apps") writes qt5ct and qt6ct files, which the `xdgdesktopportal`
  theme does not read; a user who turns it on gets dark or light Qt apps from the portal, not COSMIC's palette.
- In COSMIC, GTK 3's own cursor setting is unset (`gtk-cursor-theme-name` none, as before); the session exports
  `XCURSOR_THEME`, which the compositor and Xwayland use.
- A real laptop: the screenshots and checks are from a 1920x1080 VM with software rendering.

**Checks** (`nix/tests/desktops-look.nix`, `checks.desktops-look-{gnome,kde,cosmic}`): a VM with one desktop, an
empty home, logged in through rime-greet. The first login reads the values the way apps read them: the portal's
`org.freedesktop.appearance` `color-scheme` and `accent-color` (`Settings.ReadOne`), a Qt 6 app's palette, a GTK 3
app's theme colours and cursor, a libadwaita app's `StyleManager` (dark, accent), and the desktop's own store
(`gsettings`; `kreadconfig6` on kdeglobals, kcminputrc and plasmarc plus Plasma's own scripting for the wallpaper;
COSMIC's files). It then opens the desktop's file manager and settings window for a screenshot and locks the session
for another. Then the user picks light mode and pink in the desktop's own way (`gsettings`; `kwriteconfig6` plus
`plasma-apply-colorscheme BreezeLight`; COSMIC's files in `~/.config/cosmic`), and the portal, libadwaita and Qt must
follow, after a re-login, and after an update (a specialisation of the same system with one more file, switched to
with `switch-to-configuration test`, greetd restarted). Every logout must end the session within 60 s of `loginctl
terminate-user`, or the check fails and prints what is left.

Mutants (`checks.desktops-look-<id>.mutants.<name>`). Each was run and failed; the column names the subtest that
failed and the checks in it that did not hold. Together they fail every check the test makes.

| Check | Mutant | What it changes | Failed at |
|---|---|---|---|
| gnome | `teal` | GNOME's accent default teal | first login: libadwaita's accent `teal`, gsettings `accent-color` teal, the portal's accent |
| gnome | `light` | the colour-scheme default dropped | first login: the portal's color-scheme 0, libadwaita light, gsettings `default` |
| gnome | `cursor` | another cursor default | first login: gsettings `cursor-theme` and GTK 3's cursor `breeze_cursors` |
| gnome | `wallpaper` | GNOME's own wallpaper for the desktop and the lock screen | first login: gsettings `picture-uri`, `picture-uri-dark` and the lock screen's `picture-uri` |
| gnome | `seeded` | a directory in the home before the first login | the empty-home precondition (`.config/gtk-3.0` exists) |
| kde | `breeze` | Plasma's own global theme (Breeze) | first login: the wallpaper, the portal's color-scheme 2, Qt, GTK 3 and libadwaita light, GTK 3's cursor, kdeglobals (global theme, scheme, accent, focus, selection), kcminputrc's cursor, the portal's accent |
| kde | `accent` | another `AccentColor` | first login: kdeglobals and the colour scheme carry it, libadwaita's accent orange |
| kde | `qt6ct` | qt6ct.conf as the repository has it (bootc palette path) | Hyprland afterwards: a Qt app is light |
| cosmic | `stock` | the theme package empty (COSMIC's own themes) | first login: the portal's accent and COSMIC's dark theme `#63D0DF` (COSMIC's teal), libadwaita's accent teal |
| cosmic | `light` | COSMIC's mode default light | first login: the portal's color-scheme 2, a Qt app light, libadwaita light |
| cosmic | `cursor` | another `XCURSOR_THEME` in the session | first login: `XCURSOR_THEME` `breeze_cursors` |
| cosmic | `cosmic-accent` | another accent (#E95420) in COSMIC's dark theme, from a package named `rime-*` | first login: the dark theme comes from that package, its accent is not cosmic-settings' #63D0DF, the portal's accent |
| each | `numlock` | the desktop's own default (`numlock-state` false, `NumLock=2`, `BootOff`) | GNOME, Plasma: keypad after the first login (light off, nothing typed, no unlock); COSMIC: Num Lock on at the greeter (light off after the login) |
| each | `numlock-forced` | Rime's default over the user's (GNOME: a dconf lock; Plasma, COSMIC: the user's file removed at each login) | the user's Num Lock off: the light on, the keypad typed digits |
| each | `reset-at-login` | the user's colour choice reset at each login | a re-login: the portal's color-scheme 1 and accent, libadwaita dark; Qt (Plasma, COSMIC) and GTK 3 (Plasma) dark |
| each | `reset-on-update` | the update's activation removes the user's colour files | the update: as `reset-at-login` |
| each | `logout-hang` | a user service that ignores SIGTERM and SIGHUP, with no stop timeout | the first logout: the session has not ended 60 s after `terminate-user` |

Size (each release variant's toplevel built before and after this change, its closure's NAR size from
`nix path-info -S`; what changed from `nix store diff-closures`):

| Variant | Before (B) | After (B) | Delta | What is new |
|---|---|---|---|---|
| plain | 11,073,176,288 | 11,073,177,576 | +1,288 B | qt6ct's dark palette under `/etc/xdg` |
| plain-gnome | 12,163,357,864 | 12,163,359,568 | +1,704 B | the palette; the dconf defaults |
| plain-kde | 13,471,583,832 | 13,471,721,280 | +134.2 KiB | the palette; the global theme package (130.7 KiB) |
| plain-cosmic | 13,551,623,304 | 13,551,626,368 | +3,064 B | the palette; `keyboard_config` (measured against main 0ae8becea, after COSMIC's themes were taken out) |

### 12.18 The keypad at the desktops' lock screens (same branch)

Reported: *"why don't the desktops' lock screens let me use the keypad"*, then: Num Lock was on (its light was lit)
and the keypad still did not work. Measured in the VM checks, one desktop at a time, with the keypad keys sent as
`kp_2` ... `kp_0` and Enter on the keypad. There are two causes, and which applies depends on the desktop.

**Plasma and GNOME: the light and the compositor disagree.** Each compositor starts with Num Lock off, whatever the
keyboard's light shows (KWin: `[Keyboard] NumLock` 2, "leave", which under Wayland is its own initial state, off;
mutter: `numlock-state` false). Measured in Plasma before the fix: the greeter leaves the light off and the session
starts off, so the keypad sends `KP_Down`, `KP_Begin`, `KP_Up`, `KP_Insert` for 2, 5, 8, 0, nothing is typed, and the
keypad password fails at the lock screen. Num Lock switched on at the greeter: the light stays on into the session
(`/sys/class/leds/input0::numlock/brightness` 1) while KWin's state is off, so the keypad still types nothing and the
unlock fails. That is the report. One press of Num Lock in the session makes them agree and from then on the keypad
types 2580 in an app and unlocks the lock screen, so neither lock screen filters keypad digits. GNOME with its own
default (the check's `numlock` mutant): after the first login the light is off, the keypad sends `KP_Down`,
`KP_Begin`, `KP_Up`, `KP_Insert`, and the keypad password fails at the lock screen.

Fix: each starts with Num Lock on, as a system default a user overrides in the desktop's own settings. GNOME:
`org.gnome.desktop.peripherals.keyboard numlock-state=true` in Rime's dconf database (mutter restores it at start
because `remember-numlock-state` defaults to true, and saves every change to the user's database). Plasma:
`/etc/xdg/kcminputrc` `[Keyboard] NumLock=0`. The lock screens run inside the same compositor (GNOME Shell's;
kscreenlocker under KWin), so they share the state. Measured after the fix in both: the light is on after the first
login and after a login with Num Lock switched on at the greeter, the keypad types 2580 in a GTK 4 field, and 2580
typed on the keypad unlocks the lock screen; a user who turns it off keeps it off after a re-login.

**COSMIC: not fixed here. The input method turns Num Lock off at the first key.** fcitx5, Rime's input method, runs
in COSMIC as its Wayland input method and receives every key first; keys it does not use it sends back through a
virtual keyboard. cosmic-comp 1.11.0 switches the seat's keymap each time keys alternate between the real keyboard
and that virtual keyboard (`update_virtual_keyboard_keymap`, `src/wayland/handlers/virtual_keyboard.rs`), and the
switch resets the keyboard state; unlike its handler for an `xkb_config` change, it does not press Num Lock again
afterwards. Measured: Num Lock on (light on), the keypad types `2` and then `KP_Begin`, `KP_Up`, `KP_Insert`, and the
light goes out; a letter typed first turns it off the same way; the keypad password fails at the lock screen with the
light on. With fcitx5 stopped, one Num Lock press and the keypad types 2580, the light stays on, and the keypad
password unlocks. Rime ships COSMIC's `keyboard_config` default `(numlock_state: BootOn)`
(`share/cosmic/com.system76.CosmicComp/v1/keyboard_config`), so Num Lock is on when COSMIC starts, but the first key
typed turns it off. At the first login the light also stays off while Num Lock is on (measured with the patch below:
light off, the keypad types 2580); from the second login the light is on.

A patch to cosmic-comp that puts the real modifiers' locked bits back after each keymap switch, as a modifier mask
rather than the Num Lock key press its `xkb_config` handler sends (with an input method, a key press goes to the input
method and comes back as a second press), was measured in the COSMIC check: the keypad typed 2580 in an app and a
keypad password unlocked the lock screen after the first login. It is not in this change because of what it costs:
cosmic-comp then builds from source instead of coming from cache.nixos.org, 13 min 55 s for the build and 12 min 27 s
for its checks on 4 cores of the build machine (i7-12700H), more on a hosted runner, in every CI run that does not
already have it cached. The other two ways, an fcitx5 change (global: it would change Rime's own sessions, and fcitx5
would still forward keys such as Enter and Backspace) and no Wayland input method in COSMIC (removes it there), are
not taken either. Until then, in COSMIC the keypad types one digit after each Num Lock press, so a password has to
be typed on the number row.

**Rime's own sessions and the greeter are not changed.** Nothing in Rime sets Num Lock: no `numlock_by_default` in
Hyprland's configuration, no `numlock` in niri's or labwc's, no `xkb_numlock` in the greeter's sway configuration.
Measured in the look checks, in Hyprland after Num Lock was switched on at the greeter: Hyprland starts with it off
and turns the light off (its `input:numlock_by_default` is false), so the light and the keypad agree, and the keypad
types nothing until Num Lock is pressed. After one press the keypad types 2580 and the light stays on: fcitx5 runs in
Hyprland too, and Hyprland keeps the lock across its virtual keyboard. Hyprland starting with Num Lock off is left as
it is here.

**Checks:** `checks.desktops-look-{gnome,kde,cosmic}` (§12.17). GNOME and Plasma: after the first login and after a
login with Num Lock switched on at the greeter, the light is on, the keypad types 2580 into a GTK 4 field, and 2580
typed on the keypad (Enter on the keypad) unlocks the lock screen; a user who turns Num Lock off the desktop's own way
(GNOME: the key, which mutter saves; Plasma: `NumLock=1` in their `kcminputrc`, what System Settings writes) has it
off after a re-login. COSMIC: the light is on after a later login, a user's `BootOff` keeps it off; the keypad result
is printed, not asserted (above). The `numlock` mutant in each restores the desktop's own default and must fail.
`checks.desktops-eval` asserts each file only where its desktop is. COSMIC's locker sets no logind `LockedHint`
(measured), so there "unlocked" is read as a letter reaching a window in the session.

### 12.19 COSMIC's logout (branch `fix/cosmic-logout-hang`)

About one COSMIC logout in five did not end. `cosmic-settings-daemon` outlived the session until systemd's stop
timeout killed it, 90 s after `loginctl terminate-user` (measured 90.3 to 91.5 s), and `user@.service` waited on it.
It was there on main and has nothing to do with Rime's look: measured in `checks.desktops-cosmic-logout` (ten logouts
a run) with nixpkgs' daemon, 6 of 30 logouts hung on main's COSMIC (three runs: 1, 3 and 2) and 5 of 29 with the
COSMIC accent theme §12.17 took out (1, 1 and 3). It showed up first in `checks.desktops-together-login` with that
theme (4 of 9 runs failed, each at its one COSMIC logout), which is why §12.17 blamed the theme. After #252 made
`desktops-look-cosmic` fail a session that has not ended 60 s after `terminate-user`, that check, which logs out of
COSMIC six times a run, failed more often than not on main-based branches, with `cosmic-settings-daemon` left in the
session scope.

The daemon restarts itself on SIGHUP (it re-executes itself, `src/main.rs`) and takes whichever of SIGINT, SIGTERM and
SIGHUP is ready first. A logout sends it SIGHUP (the session's terminal hangs up; strace shows `si_code` `SI_KERNEL`)
and SIGTERM from systemd, milliseconds apart in either order (strace, `desktops-cosmic-logout.diag`). That it
re-executed and so missed the SIGTERM is inferred: in two hung runs of `desktops-together-login` every thread of the
surviving daemon had been created after the logout began, and no strace caught a hung round. Sending it SIGHUP 50 ms
before `terminate-user` did not make it hang more often (1 of 5 rounds).

**The fix.** Rime patches the daemon (`nix/desktops/cosmic-settings-daemon-logout.patch`, through Rime's overlay in
`nix/desktops/default.nix`): SIGTERM and SIGINT win, and a SIGHUP restarts it only if neither follows within a second.
With the patch none of 65 logouts in seven runs hung (25 on main's COSMIC, 40 with that theme, on an Intel and an AMD
laptop); the slowest took 22.5 s (`systemd --user` waiting on the kernel's cgroup lock, on the AMD one).
`checks.desktops-eval` asserts that every release variant with COSMIC carries the patched build
(`passthru.rimeLogoutPatch`), and its mutant `unpatched-logout` (nixpkgs' daemon, on plain-cosmic) fails it: a VM check
alone is no proof, since an unpatched daemon passes ten rounds about one time in nine (0.8^10).
`passthru.unpatched` keeps nixpkgs' daemon for the mutants.

What it costs: cache.nixos.org does not have the patched daemon, and an uncached build takes 746 s on 4 cores of a
Ryzen laptop. In the flake checks, `nix/ci/prebuild.txt` builds it once per Nix run for every leg that boots COSMIC.
In a release, 16 of the 32 variants include COSMIC, so it is a derivation two or more toplevels need: the `base` job
builds it (`nix/release/rime_nix_release.py`, shared derivations; the job's timeout is 300 minutes), only on the first
release after a nixpkgs pin bump or a change to the patch, and later releases substitute it from Rime's cache. No
variant leg compiles it.

**The check.** `checks.desktops-cosmic-logout` (VM, `nix/tests/desktops-cosmic-logout.nix`): ten logins to COSMIC
through rime-greet, each session kept 50 s and ended with `terminate-user`, every round waited out and timed. It fails
if any session takes more than 60 s to end. A hang takes 90 s; a logout that ends took up to 22.5 s locally and 5.8 to
18.4 s on hosted runners (Nix runs 50385083007 and 50432468891), so 60 s fails every hang and leaves a slow runner
room. The 50 s are rime-session-watchdog's: a session shorter than its 45 s grace counts as a failed start, and after
three the greeter preselected Rime Safe Graphics, which broke the check's own logins at rounds 4, 6 and 10
(measured). `.diag` adds strace on the daemon and inotify on the home, printed per round, never asserted.

| Mutant | What it changes | Result |
|---|---|---|
| `unpatched` | nixpkgs' daemon (`passthru.unpatched`) | fails: each of its six runs had 1 to 3 hung rounds (90.4 to 91.5 s) |
| `hang` | a user service that ignores SIGTERM and SIGHUP, with no stop timeout | fails: the first round's session has not ended at 60 s |

**Not covered.** Every logout here is `loginctl terminate-user`; a logout from COSMIC's own menu was not tested. Why the
daemon re-executes into a missed SIGTERM is inferred, not observed; the patch removes the race whichever signal comes
first. A real laptop: every count here is from VMs.

### 12.20 Rime Blue in COSMIC, stale qt6ct.conf, existing Plasma users (branch `feat/cosmic-rime-blue`)

**Rime Blue in COSMIC again.** §12.17's COSMIC theme (Rime Blue dark, Rime Blue Deep light, built by libcosmic's own
`ThemeBuilder`) was taken out when COSMIC's logout hung with it. The hang was on main as well and is fixed (§12.19),
so the theme is back as §12.17 describes it. One question stays open: why `desktops-together-login`, which logs out of
COSMIC once a run, failed 4 of 9 runs with the theme and 0 of 18 without it, while `desktops-cosmic-logout` hung at
about the same rate with and without it (§12.19), was never found. With the patch and the theme back it passed
21 of 21 runs on this branch (15 on the L16, 6 on katana), after 12 of 12 on an earlier head. The theme's checks: `desktops-look-cosmic` asserts the system's dark theme
comes from Rime's package, its accent is Rime Blue, the portal's accent is Rime Blue and a libadwaita app's accent is
blue, and its `stock` mutant (the theme package emptied) fails it. `desktops-eval` asserts the theme package is in
every variant with COSMIC and in no other. The generator build is prebuilt once per CI run (`nix/ci/prebuild.txt`).

**GTK 3 in COSMIC's light mode: not done.** GTK 3 apps stay dark when a user picks light mode in COSMIC, as in GNOME
(§12.17, Not covered). Two things stand in the way, both read from the code COSMIC ships (cosmic-settings-daemon and
cosmic-session 1.11.0):

- cosmic-settings-daemon sets GNOME's `color-scheme` and `gtk-theme` (`adw-gtk3` or `adw-gtk3-dark`) only when the
  user has turned on COSMIC's "apply the theme to all apps" (`apply_theme_global`, off by default): every call to its
  `set_gnome_desktop_interface` in `src/theme.rs` is inside `if tk.apply_theme_global`. With the default, nothing
  switches GTK 3's theme with COSMIC's mode. Measured in the look check on a branch that installed adw-gtk3: at the
  first login GTK 3's theme was `Adwaita`, not `adw-gtk3-dark`.
- Rime's `/etc/xdg/gtk-3.0/settings.ini` asks every desktop for GTK 3's dark variant. A COSMIC-only config dir ahead of
  `/etc/xdg` in the session wrapper does not reach apps: `start-cosmic` re-executes itself through the user's login
  shell (`$SHELL -l`), whose profile sets `XDG_CONFIG_DIRS` again. Measured: GTK 3 still reported prefer-dark.

Making GTK 3 follow COSMIC's mode would need a watcher of Rime's own on COSMIC's `Mode` key, which this branch does
not add.

**Stale qt6ct.conf.** qt6ct reads only `~/.config/qt6ct/qt6ct.conf`, copying the system default there once. Two kinds
of file kept Qt apps light in Rime's own sessions (Hyprland, niri, labwc, Safe Graphics), where qt6ct themes them: a copy of the
file Rime shipped before §12.17, naming the palette at `/usr/share/qt6ct/colors/darker.conf`, which NixOS does not
have, and an empty file, which cosmic-settings-daemon leaves at every COSMIC login (it resets its Qt export,
§12.17). Each of Rime's sessions now runs `rime-qt6ct-repair` (`nix/desktops/qt6ct-repair.nix`) before its
compositor:

- a file byte-identical to either version of `files/system/qt6ct/qt6ct.conf` the repository ever had is moved to
  `qt6ct.conf.pre-rime`, or removed if that name is taken;
- an empty file is removed;
- anything else stays: one byte more, a file qt6ct or the user wrote, and the file whenever it, the `qt6ct` directory
  or the config directory is itself a symlink (a dotfiles checkout). Trailing slashes are stripped from
  `XDG_CONFIG_HOME` first, since `[ -L link/ ]` is false; one ending in `/.` or `/..`, or not absolute, makes the
  script do nothing, with one journal line saying why. Directories above the config directory are not examined, so a
  home under a symlinked parent (`/home` to `/var/home`) is repaired as any other.

It is not a one-time migration: it runs at every login of Rime's sessions, by design, because COSMIC writes the empty
file again at every COSMIC login. So an empty `qt6ct.conf` a user made on purpose is removed at each of those logins,
with no backup: it cannot be told from COSMIC's. qt6ct copies the current default at the next Qt app. The user is
told only through the journal (`journalctl -t rime-qt6ct-repair`, one line per action) and the release note. The
script always exits 0, so a failure there never keeps a session from starting. The matched bytes are pinned by
sha256: an edit of `files/system/qt6ct/qt6ct.conf` stops evaluation until the new version is added as a third matched
case or the pin is moved on purpose.

**Existing Plasma users.** §12.17 changes Plasma's defaults under people who already use it. What they get after the
update that brings it, measured in a VM with three users who logged in to Plasma before it
(`checks.desktops-plasma-upgrade`):

- Someone who never picked anything gets Rime's look at the next login: Rime's global theme, Breeze Dark, Rime Blue as
  the accent, the Adwaita cursor; Qt apps dark and the portal's `color-scheme` prefer-dark. startplasma rebuilds
  `~/.config/kdedefaults` for the new global theme (`package` moves from `org.kde.breeze.desktop` to
  `org.rimeos.desktop`).
- Someone who picked a colour scheme that was not the default (Breeze Classic in the check) keeps it: Plasma wrote
  `ColorScheme=BreezeClassic` to `~/.config/kdeglobals`.
- **Known limitation.** Someone who picked Breeze Light, which was Plasma's default then, gets Rime's dark look once.
  Plasma writes a setting to the home only when it differs from the default, so that pick left no `ColorScheme=` in
  `~/.config/kdeglobals`: the file held only `ColorSchemeHash`, the same bytes as the home of someone who never
  picked anything. Nothing tells the two apart, and Rime does not write to homes to guess. Picking Breeze Light again
  sticks: it now differs from the default, so Plasma writes `ColorScheme=BreezeLight`, and it is kept at the next
  login and through a later update (asserted).

**Checks.**

- `checks.desktops-qt6ct-repair` (a build, no VM): the script run twice in a scratch home for each case: both shipped
  versions (each checked against its pinned sha256) moved to `.pre-rime`, an empty file removed, an existing backup
  kept; left alone: Rime's file with one line more, a file naming the same palette that qt6ct wrote, a symlinked file,
  an empty file in a symlinked `qt6ct` directory, a stale copy under a symlinked `~/.config`, an empty file under a
  symlinked `~/.config` named as `XDG_CONFIG_HOME` with one or two trailing slashes, a final `/.` or a final `/..`, a
  relative `XDG_CONFIG_HOME`, and no file; repaired: a stale copy in a home under a symlinked parent directory;
  `XDG_CONFIG_HOME` honoured. Each mutant fails it: `loose` (any file naming the `/usr/share` palette), `filelink`,
  `dirlink` and `cfglink` (each symlink guard removed), `slash` (no stripping), `dot` and `relative` (those refusals
  removed), `anysize` (any file removed as if empty).
- `desktops-look-cosmic` now asserts that a Qt app in Hyprland after COSMIC is dark (§12.17 only printed it).
- `checks.desktops-plasma-upgrade` (VM): three users log in to Plasma's own look (no `/etc/xdg/kdeglobals`); one
  picks Breeze Light (then the default), one Breeze Classic. A specialisation brings Rime's `kdeglobals` back, the homes kept. Asserted with
  kreadconfig6, a Qt 6 app and the portal: the user who picked nothing has Rime's look; Breeze Classic is kept; the
  Breeze Light user, who gets Breeze Dark (printed with that user's own `[General]` and `[KDE]` groups, not
  asserted), picks Breeze Light again and keeps it at the next login and after a second update (another specialisation). Each user's
  state before the update is asserted too, so the check proves a change. Mutant `stale` (neither update brings
  `/etc/xdg/kdeglobals`) fails it. It logs in through rime-greet, which remembers the last user and puts the cursor
  in the password field: the check writes `/var/lib/rime-greet/last-user` and types only the password.

## 13. Settings piece: decisions taken while building

Andre asked for no questions; each call below was made while building rime-shell `nix/settings-app` (ab8ca519) and
rime-os `nix/settings-pkg`, with the reason.

**Rime Settings (rime-shell).**

- **About is app-only.** In the Shell, About lives in the bar's menu; in the app it is the only place that names the
  release, so the app lists it and the Shell's Nexus does not grow a second copy.
- **Desktop sizes on the Desktops page come from the catalogue's floors (`store_bytes`)**, the same figures `rime
  install <desktop>` compares, never a second estimate in QML.
- **Shell-only pages** (`PageRegistry` `shellOnly`): Appearance, Layout, Display, Input, Keybinds, Misc. Every kept page
  was read for `hyprctl` and Hyprland IPC; run-settings-app-test.sh puts a `hyprctl` stub on PATH and opens every page.
  The Display-left-in mutant is caught by the listing assertions only (opened under labwc, Display calls no stub);
  the stub assertion itself is shown to fail by the `hyprctl-page` mutant (a kept page running `hyprctl monitors -j`),
  added in verification.
- **`rime-settings` takes `rime-settings:<page>` URLs** as well as a bare page, so KDE's `Qt.openUrlExternally` and the
  `.desktop` file's `%u` reach the same code; an empty page opens the app's first page.
- **The `.desktop` file names one main category** (`Settings;DesktopSettings;`), not `Settings;System;`: two main
  categories put it in two menus (desktop-file-validate's hint, ab8ca519).
- **PowerProfileService** follows Quickshell's UPower `PowerProfiles` (the PPD API rimed serves, §7) and falls back to
  `Rimed1.Power.Tier` while that name is not rimed's: the two pieces land in either order. As first built the check
  was `NameHasOwner` ("no owner = older rimed"), which is wrong on bootc: `Containerfile.core` enables
  power-profiles-daemon, which owns the name beside rimed (katana: `NameHasOwner` = true, the unit active), so the
  Shell would have set PPD's profile and never reached rimed's tier. Fixed in verification (rime-shell 0d5aac66): ONE
  busctl call sent to the power-profiles name for rimed's own object (`Properties.Get org.rimeos.Rimed1.Power Tier` at
  `/org/rimeos/Rimed1`), which only rimed answers; on katana's bootc it fails ("Object does not exist at path
  /org/rimeos/Rimed1"), so bootc takes the fallback. Since the wave-5 integration (rime-os main #139, §12.8) bootc
  masks power-profiles-daemon and rimed owns the power-profiles name there too, so this check finds rimed on both
  systems; it stays as the guard for a system that runs the daemon on purpose (`RIMED_POWER_PROFILES=0`).

**Quick settings (rime-os `nix/integrations/`).**

- **Restart goes through each desktop's own dialog**: GNOME `org.gnome.SessionManager.Reboot` (its countdown dialog),
  Plasma `org.kde.LogoutPrompt.promptReboot`, COSMIC `cosmic-osd restart` (what cosmic-applet-power runs). A desktop's
  restart dialog knows about unsaved work; a direct `systemctl reboot` would not.
- **Update item titles differ by desktop, on purpose.** GNOME's quick toggle has a title and a subtitle, so it reads
  "Update" / "Rime 2026.11.04"; Plasma's popup and COSMIC's menu have one line ("Update to 2026.11.04" in Plasma,
  title and subtitle joined in COSMIC). The states shown are the same everywhere: available (clickable),
  downloading/installing (shown, not clickable), restart (clickable); up-to-date, deferred, failed and unknown hide it
  (Rime Settings' Updates page says why an update failed or waits).
- **Test hook**: an integration reports what it draws to `org.rimeos.QuickSettingsTest` on the session bus
  (`Report(ss)`), only while that name has an owner, which it watches (no polling). Only the VM tests own that name.
- **GNOME's power property** read by the VM test is PPD's `ActiveProfile` on the same proxy GNOME's own power menu uses;
  Plasma's is powerdevil's (`org.kde.Solid.PowerManagement.Actions.PowerProfile currentProfile`).
- **GNOME `enabled-extensions`**: one dconf key, so the GNOME entry in `nix/desktops` (piece 1's file) now lists both
  `kimpanel@kde.org` and `rime@rimeos.org`; a second dconf database would hide one list behind the other.
  `checks.settings-integrations-eval` fails a variant with two lists.
- **GNOME `shell-version`** is written from `gnome-shell.version`'s major and the build asserts that major is in
  `knownMajors` (50): a nixpkgs move to 51 fails the build until someone reads 51's `quickSettings.js`.
- **KDE: pure QML on `org.kde.plasma.workspace.dbus`**, no C++ plugin to build. Two facts about that module (6.8.2),
  both found by experiment: `asyncCall`'s `signature` must be a struct (`"(s)"`, `"(ssv)"`) whenever there are
  arguments, and it cannot set `ALLOW_INTERACTIVE_AUTHORIZATION` on a call. Open Rime Settings uses
  `Qt.openUrlExternally("rime-settings:<page>")` rather than `KIO::ApplicationLauncherJob` (C++ only).
- **KDE's Update click and polkit (handover to rimed):** because the plasma module cannot ask for interactive
  authorization, `Updates.Apply` (`auth_admin_keep`) from Plasma reaches rimed without the flag. rimed's polkit check
  for `Apply` (and `Mode.Set`) must pass `AllowUserInteraction` whatever the message flag says, or Plasma's click is
  refused with `NotAuthorized` instead of showing Plasma's polkit agent. GNOME's and COSMIC's calls set the flag.
- **COSMIC: two crates.** `rime-cosmic-model` (zbus only) holds every D-Bus read and both actions and is what the
  unit test compiles in about a minute; `cosmic-applet-rime` (libcosmic, about 4 minutes) only draws. The applet
  uses `tokio::spawn` from `update()` with `SingleThreadExecutor`, the pattern every shipped cosmic-applets applet
  uses (checked in cosmic-applets 1.11.0).
- **COSMIC panel default**: nixpkgs' cosmic-panel installs no `share/cosmic`, so cosmic-panel's own compiled default
  is what a new user gets. Rime installs cosmic-panel's `data/default_schema` (Panel and its entries) with
  `org.rimeos.CosmicAppletRime` inserted before the power applet, linked by the COSMIC module's `pathsToLink`
  `/share/cosmic`. The build fails if cosmic-panel's default stops listing the power applet. It is a default: a user
  who already changed the panel keeps their own list and adds Rime in COSMIC Settings → Desktop → Panel → Applets.
- **No power-profile toggle in any integration** (§6.1): unchanged.

**Branches.**

- **rime-os `nix/settings-pkg` is based on `feat/nixos` c54c25060 + `nix/desktops` 269263491** (fast-forward), not
  on `df8a25051`: the GNOME entry it edits and the module list it adds to exist only from there.
- **Pushes**: the task asked both not to push and to push rime-shell `nix/settings-app` through the push clone so
  rime-os can lock it. rime-shell `nix/settings-app` was pushed (ab8ca519); rime-os `nix/settings-pkg` was not.
  `flake.lock` locks rime-shell at ab8ca519 while its `original` still follows `feat/nixos`: **merge
  `nix/settings-app` into rime-shell `feat/nixos` before the release job re-locks the input**, or a re-lock drops
  Rime Settings.
- **`nix/desktops` was not merged into `nix/settings-pkg`** (no cherry-picks either: piece 1 owns those commits).
  Since it was written, `nix/desktops` gained the rimed contract (677034535: §6.2 `Mode.Active`/`Set`, `Updates`, §7
  PPD API) and the greeter's session environment (8a9bab87a). `checks.settings-app-gnome` was proved on a temporary
  merge of the two branches (deleted afterwards) and is in `nix/ci/checks-not-in-ci.txt` on `nix/settings-pkg` alone,
  where it fails at login: without 8a9bab87a greetd starts GNOME in a `tty` logind session and mutter answers "Failed
  to find any matching session". **Drop that skip line when the branches merge.** Done at the wave-5 integration:
  `nix/desktops`, then `nix/settings-pkg`, merged into `feat/nixos` (neither rebased) and the line deleted; rime-shell
  `nix/settings-app` merged into rime-shell `feat/nixos` and `flake.lock` re-locked to it.

**The GNOME VM check (`checks.settings-app-gnome`).**

- **GNOME is enabled in the test machine** (`rime.desktops.gnome.enable`), not installed with `rime install`:
  installing from a release is piece 1's `desktops-install`, which already proves rimed's PPD answers under GNOME,
  KDE and COSMIC. This check proves what this piece adds, in a session reached by typing the password into rime-greet.
- **App id, not window title.** GNOME 50 has no `introspect` setting any more: Shell Introspect's `GetWindows`
  answers only in unsafe mode or to the owner of `org.freedesktop.impl.portal.desktop.gtk`/`.gnome`
  (js/misc/introspect.js). The test's probe stops `xdg-desktop-portal-gtk.service` (D-Bus-activated; it comes back on
  the next request), owns the gtk name for one call and asserts `app-id` `org.rimeos.Settings.desktop` and `wm-class`
  `org.rimeos.Settings` on exactly one window. Nothing in the shipped system does this.
- **The app is started in a `systemd-run --user --scope`**, as GNOME starts apps. Started straight from the test's
  `su - rime`, it sat in su's PAM session, which is not the active seat session, and polkit refused it
  `switch-profile` (`allow_active` only).
- **Power is driven through the app's own handler** (`qs ipc call settings power <tier>`, the function the Power
  page's control calls), after the Power page is shown: PowerProfileService picks its backend with one owner check
  when the page appears. The two changes above were made in the same run and were not separated.
- **Found, not this piece's to fix:** GNOME started by rime-greet says "Screen Lock disabled: Screen Locking requires
  the GNOME display manager" (screenshot `gnome-pass-screens/settings-app.png`). GNOME's lock needs GDM; with
  rime-greet a GNOME session has no lock screen. Handed to the desktops piece (open-items `build:settings`).
- **KDE and COSMIC VM checks** were not written by this piece; wave 6 wrote them (below).

**Verification (adversarial re-check, 2026-11-03).** Evidence in `/var/lab/rime-nix/artifacts/settings-verify/`.

- Re-run from a clean `git archive` of rime-shell ab8ca519: `run-settings-app-test.sh` 28/0, `run-power-profile-service-test.sh`
  15/0. `checks.settings-quicksettings-{gnome,kde,cosmic}` and `checks.settings-integrations-eval` built at 500b6175c's
  drvPaths; the three `no-properties-changed` mutants FAIL (gnome 11, kde 3, cosmic 9 failed).
- `checks.settings-app-gnome`: the temporary merge was reproduced (500b6175c + `nix/desktops` d9627d0af, only
  `nix/tests/default.nix` conflicted, both import lines kept) and evaluates to the same outPath as the recorded pass
  (`lcvmxjpy…-vm-test-run-rime-settings-app-gnome`, valid in the store); `--rebuild` ran the VM again: every subtest
  passed (test script 51.44 s), the build's non-zero exit is only `--rebuild`'s output comparison (screenshots differ).
- Found and fixed: the bootc owner check above (new case "another daemon owns the API" in
  `run-power-profile-service-test.sh`, mutant `owner-by-name` = the old `NameHasOwner` check, FAILS), and the
  `hyprctl-page` mutant for the stub assertion. `flake.lock` re-locked to rime-shell 0d5aac66; the results at the
  re-locked head are recorded in p2-gates S1, S2 and S5. `checks.settings-app-gnome` now also sends that owner check
  from the user's session and requires rimed's answer: its Power subtest would pass through the `rime tier` fallback
  too, so without it the check did not show which path the app took (PASS, `owner check: v s "balanced"`). That
  assertion has no mutant: making rimed refuse it would need a rimed built without the power-profiles names.
- Branch base: `nix/settings-pkg` was cut at `nix/desktops` 269263491, so it carries `nix/desktops`' first three
  commits (81669c7a9, c59812edb, 269263491). If `nix/desktops` is rebased before it merges, those become duplicates
  here: merge `nix/desktops` first, then this branch.
- The GNOME VM check's "desktop's own power property" is PPD `ActiveProfile` read with `gdbus` from the session (the
  property GNOME's power menu reads), not GNOME's toggle widget: a stand-in, stated as such.

**The KDE and COSMIC VM checks (wave 6, `nix/desktops-polish`).** Evidence in `/var/lab/rime-nix/artifacts/polish6/`
(`kde-3.log`, `cosmic-2.log`, `gnome-1.log`, screenshots in `{kde,cosmic,gnome}-pass/`, mutants in `mut-*.log`).

- **Same structure as the GNOME check** (`desktopMachine` + `commonScript` in `nix/tests/settings-app.nix`): the desktop
  enabled directly, the password typed into rime-greet, Rime Settings started with `gtk-launch` in a
  `systemd-run --user --scope`, Power driven through the app's own IPC handler, no Rime Shell process in the session.
  The compositor's socket name is read, not assumed: Plasma's is `wayland-1`.
- **Plasma's tray** is asserted twice: the applet's report reaches the sink (it loaded and draws) and the user's
  `plasma-org.kde.plasma.desktop-appletsrc` names `org.rimeos.quicksettings` (the system tray adopted it).
- **KWin window check**: there is no KDE equivalent of GNOME's Introspect, so the test loads a KWin script
  (`org.kde.kwin.Scripting.loadScript`, then `Script<n>.run`) that sends `workspace.windowList()` (resourceClass,
  desktopFileName, caption) to the sink. A stand-in read through KWin's own scripting API, not Plasma's task manager.
- **Pressing the applet's controls**: the sink's `Act(s)` method emits the signal `Act(s)`; the applet listens to it
  (only from the owner of `org.rimeos.QuickSettingsTest`) and runs the same function the control's click runs. A
  stand-in for a pointer click on the popup: it proves everything after the click (rimed, polkit, the agent), not the
  button's hit area. The process that can own that name could call rimed itself as the same user, so the hook gives
  it nothing new.
- **KDE `Updates.Apply` proven**: with `state=available` in `/run/rime-update/state`, pressing Update raises Plasma's
  polkit agent ("Authentication is required to install a Rime OS update", `kde-pass/polkit-prompt.png`). Escape:
  the applet logs `rime: Apply refused` and `rime-update.service` keeps its InvocationID, state and start time.
  The test admin's password: rimed starts `rime-update.service` (new InvocationID; it then fails, as it must in a VM
  with no release channel). Mutant `apply-not-interactive` (rimed checking Apply without AllowUserInteraction)
  FAILS: no prompt appears. So the §13 handover (rimed passes AllowUserInteraction whatever the message flag) works.
- **KDE power write path proven**: powerdevil's `setProfile s power-saver` on the session bus (the call Plasma's
  battery applet makes, `PowerProfilesControl::setProfile`) moves rimed's `Tier` to power-saver, `powerprofilesctl`
  agrees and `rime tier` marks it; then back to balanced. App Power -> performance is read back by powerdevil's
  `currentProfile`.
- **COSMIC**: the first-login screen reader proof is §12.9. The power check reads rimed's `Tier` and
  `powerprofilesctl`; COSMIC has no session-side power property the test can read without its battery applet (§12.5).
- **Mutants, each observed FAILING**: kde `tray-not-adopted` (the tray subtest, the applet never reports),
  `wrong-app-id` (the KWin window subtest), `apply-not-interactive` (the cancelled-prompt subtest, no prompt);
  cosmic `panel-default-not-found` (the applet subtest: no applet process in 120 s) and `screen-reader-unpatched` (the first-login subtest: "orca runs at the first COSMIC login", which also reproduces the defect from its cause).
- **CI: all three run in CI** (none added to `nix/ci/checks-not-in-ci.txt`). Measured on this host: test script
  KDE 97-108 s (two runs), COSMIC 72 s, GNOME 57 s; the VM system's closure KDE 11.1 GB, COSMIC 11.2 GB, GNOME 9.8 GB. One closure
  fits the check job's disk (free-disk-space asks for 40 GB), unlike desktops-install's four systems, and
  settings-app-gnome already passes there. COSMIC builds Rime's patched Initial Setup from source (not in
  cache.nixos.org): one Rust build of a libcosmic app, the same size as `cosmic-applet-rime`, which the leg also builds.
- The sink gained the `Act` method, so `settings-app-gnome`'s derivation changed: re-run, PASS (`gnome-1.log`).
