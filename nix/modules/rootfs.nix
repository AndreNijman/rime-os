# rime.rootfs: the filesystems of every Rime OS NixOS machine, migrated or freshly installed (PLAN.md D2, D9).
# ONE option set for both (it replaced rime.installTarget's own copy; nix/installer/target.nix only maps onto it).
#
# The root is one btrfs, labelled `label`, directly or inside a LUKS2 volume, with three top-level subvolumes:
#
#   @nixos  /          the NixOS root (/etc, /var)
#   @nix    /nix       the store, a subvolume of its own so it can be snapshotted apart from /
#   @home   /var/home  homes; /home links to it, as on bootc
#
# Every subvolume is mounted compress-force=zstd:3 (D2). The bridge (`rime migrate start`, nix/pkgs/rime-bridge) makes
# them inside the bootc machine's existing filesystem and relabels it `rime-root` when it was `apex-root`; the
# installer (installer/rime-install-nixos.sh) makes them on a fresh disk.
#
# Where /boot comes from is a fact about the MACHINE, never the build: one published toplevel (D9) boots a machine
# moved from bootc and a fresh install alike, and updates it later (a build-time choice once shipped the fresh-install
# /boot to moved machines, which then stopped in emergency mode waiting for an ESP they do not have). /boot is NOT in
# fileSystems: the generator rime-rootfs-boot (rootfs/boot-generator.py) is its only owner and writes boot.mount at
# every boot from /var/lib/rime/host.toml [boot]:
#
#   layout = "bls"   a FRESH install (installer/rime-install-nixos.sh writes it): Rime's own ESP (FAT, label
#                    `espLabel`) at /boot; Fedora's shim + GRUB (bootupd's static config) live there and the boot hook
#                    writes BLS entries for GRUB's blscfg.
#   anything else    a machine MOVED from bootc (`rime migrate start` writes layout = "custom-cfg"): bootc left /boot
#                    either as a directory of the btrfs top level (the plain layout) or as its own ext4 partition (the
#                    installer's LUKS layout, installer/rime-install), recorded as [boot] device + fstype. The
#                    partition, or a bind of `topMount`/boot (the top level, subvolid=5, is mounted at `topMount` on
#                    every machine). The Rime boot hook (rime.boot, layout custom-cfg) writes its menu and kernels
#                    there and bootc's GRUB reads them; ostree's entries stay, so the old system still boots
#                    (emergency only, D2).
#
# `rime migrate finish` (nix/pkgs/rime-bridge/rime-migrate-finish.py, docs/nixos/bridge.md) removes the old side once
# NixOS has booted well three times: every machine has the helper on PATH (the `rime` CLI execs it by its
# /run/current-system/sw path; on a fresh install it refuses, there is no old side) and rime-migrate-good-boot.service,
# which runs only on a moved machine (`topMount`/ostree, the old side, is there) and counts every boot that reaches
# multi-user.target from @nixos in /var/lib/rime/nixos-bridge/good-boots.json.
#
# LUKS: the initrd can open a LUKS2 root (rime.luks) in both cases; which volume comes from the kernel command line
# (host.toml [boot] kernel_params, rd.luks.*: the installer writes them, the bridge carries them from bootc's).
{ config, lib, pkgs, ... }:

let
  cfg = config.rime.rootfs;
  dev = "/dev/disk/by-label/${cfg.label}";
  sub = s: {
    device = dev;
    fsType = "btrfs";
    options = [ "subvol=${s}" "compress-force=zstd:3" ];
  };
  bootGenerator = pkgs.runCommand "rime-rootfs-boot" { } ''
    install -Dm755 ${./rootfs/boot-generator.py} $out
    substituteInPlace $out \
      --replace-fail '#!/usr/bin/env python3' '#!${pkgs.python3}/bin/python3 -I' \
      --replace-fail '@topMount@' '${cfg.topMount}' \
      --replace-fail '@espLabel@' '${cfg.espLabel}'
  '';
in
{
  options.rime.rootfs = {
    enable = lib.mkEnableOption "the @nixos/@nix/@home btrfs layout of a Rime OS machine (D2)";
    label = lib.mkOption {
      type = lib.types.str;
      default = "rime-root";
      description = "Label of the btrfs that holds the subvolumes (the bridge relabels apex-root to this).";
    };
    espLabel = lib.mkOption {
      type = lib.types.str;
      default = "RIME-ESP";
      description = "FAT label of Rime's own EFI System Partition, mounted at /boot when host.toml [boot] layout = \"bls\".";
    };
    topMount = lib.mkOption {
      type = lib.types.str;
      default = "/mnt/rime-top";
      description = "Where the btrfs top level (subvolid=5) is mounted when /boot is bound from it (a moved machine's plain layout).";
    };
    bootGenerator = lib.mkOption {
      type = lib.types.package;
      readOnly = true;
      default = bootGenerator;
      description = "The rime-rootfs-boot generator this configuration installs (for the checks).";
    };
  };

  imports = [
    (lib.mkRemovedOptionModule [ "rime" "rootfs" "boot" ] ''
      Where /boot is comes from /var/lib/rime/host.toml [boot] at every boot (nix/modules/rootfs.nix), never from the
      build: one toplevel serves a moved machine and a fresh install.
    '')
  ];

  config = lib.mkIf cfg.enable {
    fileSystems = {
      "/" = sub "@nixos";
      "/nix" = sub "@nix" // { neededForBoot = true; };
      "/var/home" = sub "@home";
      # The top level: a moved machine's plain layout binds /boot from it, and finish reads the old side there.
      ${cfg.topMount} = { device = dev; fsType = "btrfs"; options = [ "subvolid=5" ]; };
    };
    boot.initrd.supportedFilesystems.btrfs = true;
    systemd.tmpfiles.rules = [ "L /home - - - - /var/home" ];
    # One toplevel opens a LUKS2 root when the command line names one (host.toml [boot] kernel_params).
    rime.luks.enable = lib.mkDefault true;
    systemd.generators.rime-rootfs-boot = "${bootGenerator}";
    # /boot is FAT (a fresh install's ESP) or ext4 (a moved machine's LUKS layout): both fscks and modules.
    boot.supportedFilesystems = { vfat = true; ext4 = true; };
    # Only finish on PATH, not the bootc-side bridge beside it (it loads that by its own store path).
    environment.systemPackages = [
      (pkgs.runCommand "rime-migrate-finish" { } ''
        mkdir -p $out/bin
        ln -s ${pkgs.rime.rime-bridge}/bin/rime-migrate-finish $out/bin/rime-migrate-finish
      '')
    ];
    systemd.services.rime-migrate-good-boot = {
      description = "Count a good NixOS boot for rime migrate finish";
      wantedBy = [ "multi-user.target" ];
      after = [ "multi-user.target" ];
      unitConfig = {
        # A moved machine only: its old side (ostree's repo and deployments) is in the top level until finish
        # removes it; a fresh install has none.
        RequiresMountsFor = cfg.topMount;
        ConditionPathExists = [ "${cfg.topMount}/ostree" "!/var/lib/rime/nixos-bridge/finish.json" ];
      };
      serviceConfig = {
        Type = "oneshot";
        # also completes a start record a power cut left past its commit point (M3)
        ExecStart = "${pkgs.rime.rime-bridge}/bin/rime-migrate-finish --record-boot --top ${cfg.topMount}";
      };
    };
    # H2: until someone logs in here, the old home is the one that counts. What the old system changed in it (and
    # in the carried /var trees) after `start` copied it comes over at every start, before the greeter and before
    # any session can begin, until the first login. Copies only; deletes nothing on either side.
    systemd.services.rime-migrate-resync = {
      description = "Copy what the old system changed after the move began";
      wantedBy = [ "multi-user.target" ];
      after = [ "local-fs.target" ];
      before = [ "display-manager.service" "greetd.service" "systemd-user-sessions.service" ];
      unitConfig = {
        RequiresMountsFor = [ cfg.topMount "/var/home" ];
        # any-login.json: a login by any means (a text console, ssh), written by rime-migrate-first-login; from then
        # on the home here may hold changes the old one would overwrite
        ConditionPathExists = [ "${cfg.topMount}/ostree" "!/var/lib/rime/nixos-bridge/finish.json"
                                "!/var/lib/rime/nixos-bridge/first-login.json"
                                "!/var/lib/rime/nixos-bridge/any-login.json" ];
      };
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${pkgs.rime.rime-bridge}/bin/rime-migrate-finish --resync --top ${cfg.topMount}";
        # The greeter waits for this, and on katana it took two minutes (120 changed names, 7.9 GB read) behind a
        # splash that said nothing: say why the start is slow, and clear it after. `-`: no splash is no failure.
        ExecStartPre = lib.optional config.boot.plymouth.enable
          "-${config.boot.plymouth.package}/bin/plymouth display-message --text=\"Bringing over what changed on the old system...\"";
        ExecStartPost = lib.optional config.boot.plymouth.enable
          "-${config.boot.plymouth.package}/bin/plymouth hide-message --text=\"Bringing over what changed on the old system...\"";
        # A failure leaves the greeter to start all the same (Before= is order, not a requirement): finish then
        # refuses (resync-missing) until a later start copied everything, or the person says to go on without it.
        TimeoutStartSec = "30min";
      };
    };
    # H3: the start GRUB's fallback waits for is blessed only once a person has logged in at the greeter
    # (first-login.json), not when multi-user.target is reached: a greeter that never comes up, or a login that
    # never works, is a start that did not go well. On a moved machine rime-boot-good.service (rime.boot, the
    # blessing) is skipped at boot until that file exists; this unit waits for the login (Type=simple: the boot
    # does not wait with it), records it and starts rime-boot-good.service then. After FALLBACK_TRIES (2) starts
    # with no login GRUB starts the old system again, which takes the move back. Once recorded, both conditions
    # read it and the blessing is as on any NixOS machine.
    systemd.services.rime-migrate-first-login = {
      description = "Wait for the first login on Rime OS on NixOS after the move";
      wantedBy = [ "multi-user.target" ];
      after = [ "multi-user.target" "systemd-logind.service" "display-manager.service" "greetd.service" ];
      unitConfig = {
        RequiresMountsFor = cfg.topMount;
        ConditionPathExists = [ "${cfg.topMount}/ostree" "!/var/lib/rime/nixos-bridge/finish.json"
                                "!/var/lib/rime/nixos-bridge/first-login.json" ];
      };
      serviceConfig = {
        Type = "simple";
        ExecStart = "${pkgs.rime.rime-bridge}/bin/rime-migrate-finish --await-login";
      };
    };
    systemd.services.rime-boot-good = lib.mkIf ((config.rime.boot.enable or false) && (config.rime.boot.hideMenu or false)) {
      # triggering conditions (|): not a moved machine (no old side in the top level), or a login recorded. The top
      # level must be mounted for the first to mean anything: without it /ostree is absent on a moved machine too, and
      # a start nobody logged in to would be blessed.
      unitConfig.RequiresMountsFor = cfg.topMount;
      unitConfig.ConditionPathExists = [ "|!${cfg.topMount}/ostree" "|/var/lib/rime/nixos-bridge/first-login.json" ];
    };
  };
}
