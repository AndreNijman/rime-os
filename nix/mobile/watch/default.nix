# rime.watch: a Wear OS watch joined to this phone by Rime's own watch app. docs/nixos/watch.md.
{ config, lib, pkgs, ... }:

let
  package = pkgs.callPackage ./package.nix { };
in
{
  options.rime.watch.enable = lib.mkEnableOption "Rime Watch, which joins a Wear OS watch to this phone";

  config = lib.mkIf config.rime.watch.enable {
    hardware.bluetooth = {
      enable = true;
      # For Device1.PreferredBearer, which src/bluez.rs sets.
      settings.General.Experimental = true;
    };
    environment.systemPackages = [ package ];

    # The shell connects at login and that starts the daemon.
    systemd.user.sockets.rime-watch = {
      description = "Rime Watch";
      # A second daemon, in the greeter's or root's user manager, would fight this one for the watch.
      unitConfig.ConditionUser = "!@system";
      wantedBy = [ "sockets.target" ];
      socketConfig = {
        ListenStream = "%t/rime-watch.sock";
        SocketMode = "0600";
      };
    };
    systemd.user.services.rime-watch = {
      description = "Rime Watch";
      unitConfig.ConditionUser = "!@system";
      serviceConfig = {
        ExecStart = "${lib.getExe package} daemon";
        Restart = "on-failure";
        RestartSec = 5;
      };
    };

    # Two radio settings only the kernel's management socket has; src/radio.rs says which.
    systemd.services.rime-watch-radio = {
      description = "Rime Watch radio settings";
      wantedBy = [ "bluetooth.target" ];
      after = [ "bluetooth.service" ];
      partOf = [ "bluetooth.service" ];
      serviceConfig = {
        ExecStart = "${lib.getExe package} radio";
        Restart = "on-failure";
        RestartSec = 5;
        DynamicUser = true;
        AmbientCapabilities = [ "CAP_NET_ADMIN" ];
        CapabilityBoundingSet = [ "CAP_NET_ADMIN" ];
        # No PrivateNetwork: Bluetooth sockets exist in the host's network namespace only.
        RestrictAddressFamilies = [ "AF_UNIX" "AF_BLUETOOTH" ];
        IPAddressDeny = "any";
        NoNewPrivileges = true;
        ProtectSystem = "strict";
        ProtectHome = true;
        ProtectProc = "invisible";
        ProtectClock = true;
        ProtectControlGroups = true;
        ProtectHostname = true;
        ProtectKernelLogs = true;
        ProtectKernelModules = true;
        ProtectKernelTunables = true;
        PrivateDevices = true;
        PrivateTmp = true;
        RestrictNamespaces = true;
        RestrictRealtime = true;
        LockPersonality = true;
        MemoryDenyWriteExecute = true;
        SystemCallArchitectures = "native";
        SystemCallFilter = [ "@system-service" "~@privileged" "~@resources" ];
      };
    };
  };
}
