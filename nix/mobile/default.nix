# rime-mobile: Rime on an aarch64 phone (nixosConfigurations.rime-mobile). docs/nixos/mobile.md.
#
# The areas of Rime that do not depend on the machine: the base system, rimed and its daemons, and the security
# policy. Everything built for a PC stays off: Rime's x86 kernel and its NVIDIA, MSI and controller modules, gaming,
# the anti-cheat entry, and the shim + GRUB boot chain. The desktop is off too; the phone's session is session.nix.
#
# This file names no kernel, no kernel module and no firmware. A phone's boot image chooses those, so the same
# system also boots in a VM on nixpkgs' stock kernel (nix/mobile/tests/boot.nix).
{ config, lib, pkgs, ... }:

{
  imports = [
    ./android
    ./apps.nix
    ./bluetooth
    ./calendar
    ./camera
    ./claude-code.nix
    ./display
    ./clock
    ./graphics
    ./login.nix
    ./look.nix
    ./maps.nix
    ./modem/module.nix
    ./power
    ./roblox
    ./session.nix
    ./sound
    ./start
    ./store
    ./watch
    ./web-apps
    ./whatsapp
    ./wifi
  ];

  nixpkgs.hostPlatform = "aarch64-linux";

  # No hostName: host.toml names the machine at activation, as on every Rime system. This names the toplevel.
  system.name = "rime-mobile";

  rime = {
    services.enable = true;
    security.enable = true;
    # A TPM2 unlock needs a TPM.
    luksTpm.enable = false;
    calendar.enable = true;
    clock.enable = true;
    watch.enable = true;
    earbuds.enable = true;
    android.enable = true;
    claudeCode.enable = true;
    camera.enable = true;
    # Installed, but it waits for a person until it has been proven on the phone.
    modem = {
      enable = true;
      startAtBoot = false;
    };
    roblox.enable = true;
    webApps.enable = true;
    whatsapp.enable = true;
  };

  # Services whose own Linux app exists for ARM. The rest are web apps (docs/nixos/web-apps.md).
  environment.systemPackages = with pkgs; [
    localsend
    proton-authenticator
    signal-desktop # linked to the phone that holds the account, like a computer
  ];

  # The phone's own bootloader starts an Android boot image; NixOS installs no loader of its own.
  boot.loader.grub.enable = false;

  # The boot image brings its own ramdisk. Without NixOS's, <toplevel>/init is the stage 2 script, which activates the
  # system and then starts systemd; with it, init is systemd itself and expects the activation to be done.
  boot.initrd.enable = false;

  # userdata, formatted by the installer. The label is the contract with the boot image, which mounts it and runs
  # <system profile>/init.
  fileSystems."/" = {
    device = "/dev/disk/by-label/rime-root";
    fsType = "ext4";
  };

  # linux-firmware holds PC firmware. A phone's own comes from its factory image and may not be redistributed.
  hardware.enableRedistributableFirmware = false;

  # No aarch64 release is published, so the timed check could only fail. `rime update` stays and refuses a release
  # for another architecture (rimed-core nixrel::HOST_SYSTEM).
  systemd.timers.rime-update-check.enable = false;

  assertions = [
    {
      assertion = !(config.system.nixos-init.enable || config.system.etc.overlay.enable);
      message = "rime-mobile: the boot image runs the stage 2 script, which needs system.nixos-init and system.etc.overlay off.";
    }
  ] ++ map (area: {
    assertion = !config.rime.${area}.enable;
    message = "rime-mobile: rime.${area} is built for x86 PCs and must stay off.";
  }) [ "kernel" "gaming" "boot" "anticheat" ];
}
