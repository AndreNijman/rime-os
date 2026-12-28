# The phone edition (`nix/mobile`)

`nixosConfigurations.rime-mobile` is Rime for an aarch64 phone. It carries the parts of Rime that do not depend on
the machine: the base system, `rimed` and its daemons, the firewall and the rest of the security policy.

**What is off.** Rime's x86 kernel with its NVIDIA, MSI and controller modules, gaming, the anti-cheat entry and the
shim + GRUB boot chain. An assertion in `nix/mobile/default.nix` refuses a configuration that turns one on, and
`mobile-closure` reads the built closure for their packages. The desktop is off too; the phone has its own session.

**What it leaves open.** It names no kernel, module or firmware. The phone's boot image supplies them.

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

## Updates

No aarch64 release is published. The timed update check is off. `rime update` refuses a manifest whose `system` is
not the one the client was compiled for (`rimed-core` `nixrel::HOST_SYSTEM`), so a phone cannot install a PC's
release, nor a PC a phone's.

## Checks

| Check | What it proves |
| --- | --- |
| `mobile-boot` | The system boots on an emulated Cortex-A76 (ARMv8.2, as the Tensor G2's cores are). `rimed` answers root and a user, the helper daemons, NetworkManager, sshd (keys only) and the firewall run, the phone's shell comes up locked and PAM takes the right PIN only, and no unit failed |
| `mobile-closure` | No PC-only package is in the closure. `init` is the stage 2 script. Seven altered lists must each be refused |
| `mobile-clock` | [Rime Clock](clock.md): alarms and timers ring with no app open, wake the machine, and survive a new time zone and a restart |
| `mobile-calendar` | [Rime Calendar](calendar.md): a reminder comes with no app open, wakes the machine, survives a restart, and a press brings the app up |
| `mobile-watch` | The phone's half of [Rime Watch](watch.md) pairs with, talks to, loses and finds a stand-in watch over two simulated radios and the real BlueZ and kernel |
| `mobile-web-apps` | The web apps' launcher, menu entries and browser policy, and Chromium's Widevine module ([web-apps.md](web-apps.md)) |
| `mobile-android` | Android is not started at boot, the firewall opens for it only while it runs, and Rime's changes to Waydroid work ([android-apps.md](android-apps.md)) |
| `mobile-graphics` | the phone's OpenGL and Vulkan drivers accept the 7a's GPU, simulated ([android-apps.md](android-apps.md#speed)) |
| `mobile-roblox` | The Roblox launcher takes only an app Roblox signed, keeps one version, and the client refuses what Rime left out ([roblox.md](roblox.md)) |
| `mobile-power-rescue` | The script for the first firmware sleeps refuses what it should, and always leaves a way back |
| `mobile-power-sleep` | With the screen off, logind puts the phone to sleep and back to sleep after each wake. A call holds it awake |
| `mobile-power-tool` | `rime-power` gets its figures right and never sleeps without an alarm |
| `mobile-whatsapp` | The WhatsApp app's launcher, browser policy and phone layout ([whatsapp.md](whatsapp.md)) |
| `rimed-cargo-test` | `rimed`'s own tests, compiled for and run on ARM |

`.github/workflows/nix-mobile.yml` runs them on hosted ARM runners. By hand they need an ARM machine:

```
nix build path:.#checks.aarch64-linux.mobile-boot -L
```

An x86 machine with a binfmt handler for `qemu-aarch64` cannot build them: `rimed`'s build runs its tests under
bubblewrap, and user-mode QEMU refuses the new namespace.

`mobile-boot` uses nixpkgs' stock kernel and NixOS's initrd, so it says nothing about a phone's hardware, and starting
through the stage 2 script is the boot image's to test. `mobile-closure` checks that `init` is that script.
