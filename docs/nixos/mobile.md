# The phone edition (`nix/mobile`)

`nixosConfigurations.rime-mobile` is Rime for an aarch64 phone. It carries the parts of Rime that do not depend on
the machine: the base system, `rimed` and its daemons, the firewall and the rest of the security policy.

**What is off.** Rime's x86 kernel with its NVIDIA, MSI and controller modules, gaming, the anti-cheat entry and the
shim + GRUB boot chain. An assertion in `nix/mobile/default.nix` refuses a configuration that turns one on, and
`mobile-closure` reads the built closure for their packages. The desktop is off too; the phone has its own session.

**What it leaves open.** It names no kernel, module or firmware. The phone's boot image supplies them.

## The starting apps

`nix/mobile/apps.nix` lists them by job in `rime.mobile.apps`, with the services they call, the file types they open
and the settings that make them fit, such as Kirigami's phone layout. `nix/mobile/look.nix` gives GTK and KDE apps
Rime's charcoal and white, the Figtree font and no close button. `nix/mobile/gtk4.css` is the style sheet for the
GNOME apps and has the light look too; GTK 3 and KDE apps are always dark. GTK reads links at
`~/.config/gtk-4.0/gtk.css` and `gtk-3.0/gtk.css`, made at login where there is no such file yet.

Each app has a plain `name` there, which its launcher shows; the maker's own name still finds it in a search, and its About
page keeps it. `nix/pkgs/mobile-icons` draws the folders, the file types and the apps' pictures on their first screens in
the home screen's cut shapes. GTK takes what it lacks from Adwaita.

Two things keep the apps' first window quick. `gtk.iconCache.enable` gives every icon theme its index, without which each
GTK app reads hicolor's 700 folders. `nix/mobile/media-plugins.nix` gives every app that plays or records the same folder
of GStreamer plugins, so that they share GStreamer's index instead of replacing each other's. A user timer makes the index
15 s after the login. A new app that uses GStreamer goes through `withMediaPlugins` in `nix/mobile/apps.nix`.

- **Firefox** has one row at the bottom: back, address, tabs and menu. The layout is Mobile Config for Firefox's and
  the look is Rime's (`nix/pkgs/mobile-config-firefox`). Upstream's policies, which download an extension and remove
  search engines, are not used.
- **Maps** is Pure Maps, with OSM Scout Server behind it (`nix/mobile/maps.nix`). It opens on an online map, with
  search from Photon and car directions from OSRM's public server; none of them wants an account. For use without
  internet, download a region in **Offline Maps** (Australia is 2.7 GB), then choose the Offline profile in Maps' menu:
  the map, search and directions then all come from the phone. The server is a socket-activated user unit. It starts on
  the first request and leaves after two minutes without one.
- **Back**: the shell's side swipe reaches an app as Alt+Left unless the app is listed in
  `/etc/xdg/rime-shell/mobile-back.d/*.json` (window's app id to key). `10-rime-apps.json` there comes from `backKey` in
  `nix/mobile/apps.nix` and gives GNOME's apps Escape, which closes their dialogs as well as their pages. Files keeps
  Alt+Left, because Escape does not go up a folder, so back does not close Files' own dialogs. Console keeps it
  because programs in a terminal need Escape. Contacts and both map apps carry a small patch each for back
  (`nix/pkgs/mobile-*`).
- **File pickers** come from Phosh's portal. GTK's own needs 554 px and puts its Open button off the screen.
- **Messages** (Chatty) links libolm for Matrix, which is unmaintained and has known side-channel flaws. SMS does not
  use it. The phone's configuration permits that one package by name; the PC's does not.
- **Passwords that apps save**, such as Mail's, go in the user's GNOME keyring. The PIN at the lock screen opens it
  (`nix/mobile/login.nix`), and a new PIN set with `passwd` becomes the keyring's too.

## Claude Code

`claude` in the terminal is Anthropic's own ARM build, from nixpkgs (`nix/mobile/claude-code.nix`). Type `claude` and
follow the sign-in: the browser opens at Claude's page. Nothing about an account is in the image. Its self-update is
off, because the program is part of the system; a new version comes with a system update.

A published release cannot carry it (`nix/redistributable.nix`): Anthropic's licence has not been checked for
redistribution. `rime.claudeCode.enable = false` leaves it out.

## The contract with a boot image

- The root filesystem is ext4 with the label `rime-root`.
- After mounting it, the boot image runs `/nix/var/nix/profiles/system/init`, the ordinary NixOS stage 2 script. That
  holds because `boot.initrd.enable` is off: with NixOS's own initrd, `init` is systemd and skips the activation.
  `system.nixos-init` and the `/etc` overlay need that initrd, so an assertion keeps both off.
- No bootloader is installed, and nothing outside the root filesystem is written.

## The session

`rime-phone.service` (`nix/mobile/session.nix`) starts labwc and Rime's phone shell on tty1 at boot, as a logind
session of class `user` and type `wayland`.

- It runs for uid 1000 (`rime.mobile.session.uid`). The installer makes that account; without it no session starts.
- There is no login screen. The unit sets `RIME_SHELL_START_LOCKED`, so the shell shows its lock screen before
  anything else, and the PIN is the account's password. The configuration ships no account and no PIN.
- It starts after `rime-display.service`, the unit that loads the phone's display driver, if the system has one.
- An update does not restart it. The new shell starts at the next boot.
- Once labwc is up, its environment goes to the user's services and `graphical-session.target` starts, again after a
  crash of labwc.

## Updates

No aarch64 release is published. The timed update check is off. `rime update` refuses a manifest whose `system` is
not the one the client was compiled for (`rimed-core` `nixrel::HOST_SYSTEM`), so a phone cannot install a PC's
release, nor a PC a phone's.

## Checks

| Check | What it proves |
| --- | --- |
| `mobile-apps` | Every app opens under labwc at 1080x2400, scale 2.5, and its window fits the 432x888 between the shell's bars and the 432x654 above the keyboard. Files open in the app meant for them. A window that is too wide must be refused. The run's `mobile-apps` artifact holds a picture of each |
| `mobile-boot` | The system boots on an emulated Cortex-A76 (ARMv8.2, as the Tensor G2's cores are). `rimed` answers root and a user, the helper daemons, `rime-buds`, NetworkManager, sshd (keys only) and the firewall run, the phone's shell comes up locked and PAM takes the right PIN only, the PIN opens the keyring and a wrong one does not, the map server starts on a request and leaves when idle, text is in Rime's fonts, and no unit failed |
| `mobile-bt-address` | The Bluetooth controller gets the bootloader's address, or a random one made once, and the same one at every later start. It is readable by root only and not in the log |
| `mobile-claude-code` | `claude` starts in a terminal of the phone's size, Shift+Tab changes its mode, and the programs it calls are there. No sign-in |
| `mobile-closure` | No PC-only package is in the closure. `init` is the stage 2 script. Seven altered lists must each be refused |
| `mobile-clock` | [Rime Clock](clock.md): alarms and timers ring with no app open, wake the machine, and survive a new time zone and a restart |
| `mobile-watch` | The phone's half of [Rime Watch](watch.md) pairs with, talks to, loses and finds a stand-in watch over two simulated radios and the real BlueZ and kernel |
| `mobile-earbuds` | PipeWire has the LDAC, AAC and SBC plugins, and a copy without LDAC is refused. WirePlumber opens the music and the call profile together and switches to the call one for a recording. `rime-buds` and `mpris-proxy` start with the session ([earbuds.md](earbuds.md)) |
| `mobile-image-boot` | The phone's own kernel, ramdisk and root image start Rime in the emulator (docs/mobile/images.md) |
| `mobile-charging` | The charger's driver is told to stay on, and the USB data lines are connected again after a replug |
| `mobile-web-apps` | The web apps' launcher, menu entries and browser policy, and Chromium's Widevine module ([web-apps.md](web-apps.md)) |
| `mobile-android` | Android is not started at boot, the firewall opens for it only while it runs, and Rime's changes to Waydroid work ([android-apps.md](android-apps.md)) |
| `mobile-graphics` | the phone's OpenGL and Vulkan drivers accept the 7a's GPU, simulated ([android-apps.md](android-apps.md#speed)) |
| `mobile-roblox` | The Roblox launcher takes only an app Roblox signed, keeps one version, and the client refuses what Rime left out ([roblox.md](roblox.md)) |
| `mobile-power-rescue` | The script for the first firmware sleeps refuses what it should, and always leaves a way back |
| `mobile-power-sleep` | With the screen off, logind puts the phone to sleep and back to sleep after each wake. A call holds it awake |
| `mobile-power-tool` | `rime-power` gets its figures right and never sleeps without an alarm |
| `mobile-start-guards` | the Pixel 7a's Trusty and Wi-Fi starts keep their order, and a start that hung stays off the next time |
| `mobile-store` | `rime install` installs from a signed stand-in for Flathub and refuses a PC's packages with a reason. The phone's user finds, gets, updates and removes an app through Rime Apps' helper, without root, and Rime Apps opens with the list in it (docs/nixos/rime-apps.md) |
| `mobile-whatsapp` | The WhatsApp app's launcher, browser policy and phone layout ([whatsapp.md](whatsapp.md)) |
| `rimed-cargo-test` | `rimed`'s own tests, compiled for and run on ARM |

`.github/workflows/nix-mobile.yml` runs them on hosted ARM runners. By hand they need an ARM machine:

```
nix build path:.#checks.aarch64-linux.mobile-boot -L
```

An x86 machine with a binfmt handler for `qemu-aarch64` cannot build them: `rimed`'s build runs its tests under
bubblewrap, and user-mode QEMU refuses the new namespace.

`mobile-apps` opens first screens only, with software rendering and no modem, camera, sound or network. It says nothing
about speed, touch or the pages further in.

`mobile-boot` uses nixpkgs' stock kernel and NixOS's initrd, so it says nothing about a phone's hardware, and starting
through the stage 2 script is the boot image's to test. `mobile-closure` checks that `init` is that script.
