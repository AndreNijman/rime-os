# Rime's NixOS VM tests, exposed as checks.x86_64-linux.<name>. One file per test.
{ pkgs, self }:

{
  vm-boot = import ./vm-boot.nix { inherit pkgs self; };
  rimed = import ./rimed.nix { inherit pkgs self; };
  libexec = import ./libexec.nix { inherit pkgs self; };
  # No VM: the package's own checkPhase is the suite (every refusal of the Pixel 7a flasher, backup and extractor).
  mobile-provision = self.packages.x86_64-linux.rime-mobile-provision;
  desktop = import ./desktop.nix { inherit pkgs self; };
  desktop-plymouth-stuck = import ./desktop-plymouth-stuck.nix { inherit pkgs self; };
  fast-login = import ./fast-login.nix { inherit pkgs self; };
  inherit (import ./seamless-boot.nix { inherit pkgs self; }) seamless-boot seamless-boot-luks seamless-boot-luks-root;
  shell = import ./shell.nix { inherit pkgs self; };
  gaming = import ./gaming.nix { inherit pkgs self; };
  security = import ./security.nix { inherit pkgs self; };
  size = import ./size.nix { inherit pkgs self; };
  fedora-parity = import ./fedora-parity.nix { inherit pkgs self; };
  hostlayer = import ./hostlayer.nix { inherit pkgs self; };
  hostlayer-katana = import ./hostlayer-katana.nix { inherit pkgs self; };
  activation = import ./activation.nix { inherit pkgs self; };
  polish = import ./polish.nix { inherit pkgs self; };
  release-unit = import ./release-unit.nix { inherit pkgs self; };
  release-standin = import ./release-standin.nix { inherit pkgs self; };
  release-github = import ./release-github.nix { inherit pkgs self; };
  update-client = import ./update-client.nix { inherit pkgs self; };
  update-e2e = import ./update-e2e.nix { inherit pkgs self; };
  release-plan = import ./release-plan.nix { inherit pkgs self; };
  release-licences = import ./release-licences.nix { inherit pkgs self; };
  update-delta = import ./update-delta.nix { inherit pkgs self; };
  update-floors = import ./update-floors.nix { inherit pkgs self; };
  update-variants = import ./update-variants.nix { inherit pkgs self; };
  branding = import ./branding.nix { inherit pkgs self; };
  greeting = import ./greeting.nix { inherit pkgs self; };
  greeting-vm = import ./greeting-vm.nix { inherit pkgs self; };
  terminal-migrate = import ./terminal-migrate.nix { inherit pkgs self; };
  terminal-look = import ./terminal-look.nix { inherit pkgs self; };
  delta = import ./delta.nix { inherit pkgs self; };
  unit-docs = import ./unit-docs.nix { inherit pkgs self; };
  rimed-session = import ./rimed-session.nix { inherit pkgs self; };
  earbuds = import ./earbuds.nix { inherit pkgs; system = self.nixosConfigurations.rime-vm.config; };
  # VM with two emulated Bluetooth controllers: the LE Audio switch, off as shipped.
  le-audio = import ./le-audio.nix { inherit pkgs; };
  # rimed's cargo test (nix/pkgs/rimed.nix cargoTest; the packages rimed is only compiled). nix-release builds it too.
  rimed-cargo-test = pkgs.rime.rimed.cargoTest;
}
# kernel-config-fresh, kernel-gate, kernel-vm, kernel-boot-budget
// import ./kernel.nix { inherit pkgs self; }
# ci, ci-userns
// import ./ci.nix { inherit pkgs self; }
# kernel-sign, kernel-sign-workflow
// import ./kernel-sign.nix { inherit pkgs self; }
# mobile-images, mobile-slot-success, mobile-stage1 (the Pixel 7a's boot and root images)
// import ./mobile-images.nix { inherit pkgs self; }
# mobile-first-start (the phone owner's account, and the way in over USB)
// import ./mobile-first-start.nix { inherit pkgs self; }
# mobile-update (updating a phone over ssh, and undoing it)
// import ./mobile-update.nix { inherit pkgs self; }
# mobile-control, mobile-control-refuses (rime-phone, which drives a phone from the computer)
// import ./mobile-control.nix { inherit pkgs self; }
# boot-hook-unit, boot-hook-vm
// import ./boot.nix { inherit pkgs self; }
# catalogue, catalogue-data
// import ./catalogue.nix { inherit pkgs self; }
# branding-surfaces-static, branding-surfaces (the ridge on os-release, the splash and the greeter)
// import ./branding-surfaces.nix { inherit pkgs self; }
# installer-nixos, installer-target-eval (the NixOS install path of installer/rime-install)
// import ./installer.nix { inherit pkgs self; }
# boot-loader-scan, boot-microcode, boot-esp-budget, luks-boot, kernel-vm-signed
// import ./bootmatrix.nix { inherit pkgs self; }
# keymap-luks
// import ./keymap.nix { inherit pkgs self; }
# hostgates-net, hostgates-disks, hostgates-wifi-eval
// import ./hostgates.nix { inherit pkgs self; }
# niri-default, libexec-pycache, hostname-default
// import ./hygiene.nix { inherit pkgs self; }
# bridge-unit, bridge-refusals, rootfs-unit, rootfs-boot-vm, bridge-published-boot
// import ./bridge.nix { inherit pkgs self; }
# bridge-payload (the payload's builder and release signer, + mutants)
// import ./bridge-payload.nix { inherit pkgs self; }
# pkg-translate (+ .katana)
// import ./pkg-translate.nix { inherit pkgs self; }
# equibop
// { equibop = import ./equibop.nix { inherit pkgs self; }; }
# vendor-apps (+ .mutants: inrelease-tampered, rpm-tampered)
// { vendor-apps = import ./vendor-apps.nix { inherit pkgs self; }; }
# claude-code-npm (+ .mutants.bad-integrity)
// { claude-code-npm = import ./claude-code-npm.nix { inherit pkgs self; }; }
# fwupd-esp (+ .mutants.esp-pinned)
// { fwupd-esp = import ./fwupd-esp.nix { inherit pkgs self; }; }
# kernel-panic (VM: flood, panic, restart, pstore record, `rime crash`; + .mutants), kernel-panic-shipped
// import ./kernel-panic.nix { inherit pkgs self; }
# anticheat-artifacts, anticheat-checker, anticheat-entry (VM) (+ .mutants): the anti-cheat game kernel entry
// import ./anticheat.nix { inherit pkgs self; }
# anticheat-update (VM, + .mutants): enable / disable through the published-variant path
// { anticheat-update = import ./anticheat-update.nix { inherit pkgs self; }; }
# boot-good-moved (VM, + .mutants): rime-boot-good records a good start on a machine moved from bootc
// { boot-good-moved = import ./boot-good-moved.nix { inherit pkgs self; }; }
# virtualization
// { virtualization = import ./virtualization.nix { inherit pkgs self; }; }
# vendor-verify, vendor-fetch-refuses
// import ./vendor-verify.nix { inherit pkgs self; }
# gaming-launch (P2)
// { gaming-launch = import ./gaming-launch.nix { inherit pkgs self; }; }
# vm-harness, vm-harness-vm
// import ./vm-harness.nix { inherit pkgs self; }
# luks-tpm-rebind (rime-luks-tpm-status, rime luks, rime doctor)
// import ./luks-tpm.nix { inherit pkgs self; }
# desktops-eval (+ .mutants; docs/nixos/desktops.md §8.1, §12.19)
// import ./desktops.nix { inherit pkgs self; }
# desktops-install-{gnome,kde,cosmic} (+ .mutants; docs/nixos/desktops.md §8.1)
// import ./desktops-install.nix { inherit pkgs self; }
# desktops-together-{install,login} (+ .mutants): several desktops on one machine (docs/nixos/desktops.md D3)
// import ./desktops-together.nix { inherit pkgs self; }
# settings-quicksettings-{gnome,kde,cosmic} (docs/nixos/desktops.md §8.2; + .mutants)
// import ./settings-quicksettings.nix { inherit pkgs self; }
// import ./settings-integrations-eval.nix { inherit pkgs self; }
# settings-app-{gnome,kde,cosmic} (VM; docs/nixos/desktops.md §8.2; + .mutants)
// import ./settings-app.nix { inherit pkgs self; }
# gnome-unlock (+ .mutants): rime-gnome-unlock's own tests in the sandbox (docs/nixos/desktops.md §12.4)
// import ./gnome-unlock.nix { inherit pkgs self; }
# desktop-lock-{gnome,kde,cosmic} (VM; docs/nixos/desktops.md §12.4, §12.5; + gnome .mutants)
// import ./desktop-lock.nix { inherit pkgs self; }
# desktops-typing-{gnome,gnome-gaming,gnome-screen-reader,kde,cosmic} (VM: every key reaches apps and the terminal,
# fcitx5's panel in GNOME, the default wallpaper, no screen reader at the first login; + .mutants)
// import ./desktops-typing.nix { inherit pkgs self; }
# desktops-screen-reader-{gnome,cosmic} (VM: no screen reader unless asked; GNOME's orca.service enable stays in
# GNOME; the leaked links are repaired; + .mutants)
// import ./desktops-screen-reader.nix { inherit pkgs self; }
# desktops-background-{gnome,kde,cosmic} (VM: what a first login starts in the background, measured; + kde .mutants)
// import ./desktops-background.nix { inherit pkgs self; }
# desktops-look-{gnome,kde,cosmic} (VM: Rime's look at a first login, read by apps of each toolkit and the portal; the
# user's own light mode and accent survive a re-login and an update; the keypad types digits at the lock screen;
# + .mutants; docs/nixos/desktops.md §12.17, §12.18)
// import ./desktops-look.nix { inherit pkgs self; }
# desktops-cosmic-logout (VM: ten COSMIC logouts, none lasting 60 s, the length of a hang; .diag, + .mutants;
# docs/nixos/desktops.md §12.19)
// import ./desktops-cosmic-logout.nix { inherit pkgs self; }
# desktops-qt6ct-repair (rime-qt6ct-repair against a scratch home: only Rime's old qt6ct.conf and an empty one are
# cleared; + .mutants; docs/nixos/desktops.md §12.20)
// import ./desktops-qt6ct-repair.nix { inherit pkgs self; }
# desktops-plasma-upgrade (VM: Plasma users from before Rime's look, after the update that brings it; + .mutants;
# docs/nixos/desktops.md §12.20)
// import ./desktops-plasma-upgrade.nix { inherit pkgs self; }
# greeter-sessions, greeter-sessions-desktops (VM: the session picker's list, names and logos; + .mutants)
// import ./greeter-sessions.nix { inherit pkgs self; }
# greet-lock-edges{,-gnome,-kde,-cosmic} (VM: no light frame round the greeter and the lock; + .mutants), -pin
// import ./greet-lock-edges.nix { inherit pkgs self; }
# greet-retry (VM: the session picked at rime-greet survives a refused password; + .mutants)
// import ./greet-retry.nix { inherit pkgs self; }
# greet-power-key (VM: a short press of the power key at rime-greet opens its power menu instead of powering off;
# in a session it still powers off; + .mutants)
// import ./greet-power-key.nix { inherit pkgs self; }
# avahi-resolvconf (+ .mutants: no-ready-gate, unprivileged-cleanup; nix/modules/avahi-resolvconf.nix)
// { avahi-resolvconf = import ./avahi-resolvconf.nix { inherit pkgs self; }; }
# gnome-first-login (VM: GNOME logs in although the user manager joins the bus late; + .mutants.bare-exec, .mutants.always-wait)
// { gnome-first-login = import ./gnome-first-login.nix { inherit pkgs self; }; }
# gnome-keyring-client-race (+ .mutants.unpatched; nix/modules/gnome-keyring-client-race.nix)
// { gnome-keyring-client-race = import ./gnome-keyring-client-race.nix { inherit pkgs self; }; }
# shell-kept (the Shell's kept panel windows on Hyprland; phase "short"; nix/tests/shell-kept.nix)
// { shell-kept = import ./shell-kept.nix { inherit pkgs self; }; }
# hypr-lua (Hyprland driven in Lua only; display scale snap, XKB refusal, the Shell's eval writes and config probe;
# nix/tests/hypr-lua.nix)
// { hypr-lua = import ./hypr-lua.nix { inherit pkgs self; }; }
# installed-app-launch (VM: the first `rime install` of an app, then its bare name from the running Hyprland session's
# user manager, compositor, an open terminal and Rime Shell's launcher; + .mutants; nix/tests/installed-app-launch.nix)
// { installed-app-launch = import ./installed-app-launch.nix { inherit pkgs self; }; }
# shell-start (the Shell starts at login despite IPC clients naming its config; a dead start is retried, then
# reported; + .mutants; nix/tests/shell-start.nix)
// { shell-start = import ./shell-start.nix { inherit pkgs self; }; }
