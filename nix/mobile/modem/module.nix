# The 7a's modem as services. README.md has the parts and the rules they keep.
#
# Everything is off until rime.modem.enable, and then still skipped on a phone that rime-modem-setup hasn't prepared, or
# whose device tree doesn't describe the modem. The order: no sleep, then the drivers and Google's two programs
# (rime-modem), then registration, texts and calls (omamobile-sitd), then the data route and the D-Bus bridge.
{ config, lib, pkgs, ... }:

let
  cfg = config.rime.modem;
  modem = import ./. { inherit pkgs; };
  inherit (modem) rime-modem radio;
  libDir = "${rime-modem}/lib/rime-modem";
  prepared = {
    ConditionPathExists = [
      "/var/lib/rime/modem/root"
      "/var/lib/rime/modem/nv.sha256"
      "/var/lib/rime/modem/state/props.conf"
      # modem.dtso. Without it the drivers have nothing to drive.
      "/sys/firmware/devicetree/base/cpif"
    ];
  };
in
{
  options.rime.modem = {
    enable = lib.mkEnableOption "the phone's modem: mobile data, texts and calls";

    startAtBoot = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        Start the modem with the phone. Without this, `systemctl start rime-modem.target` does it. Either way it starts
        once: after it has stopped, only a restart of the phone brings it back.
      '';
    };

    countryCode = lib.mkOption {
      type = lib.types.strMatching "[1-9][0-9]{0,2}";
      default = "61";
      description = "The calling code of the country whose way of typing phone numbers the phone follows.";
    };
  };

  config = lib.mkMerge [
    {
      # Only rime-modem's start loads these. By themselves they would power the modem on in the middle of the boot.
      boot.blacklistedKernelModules = [ "cpif" "shm_ipc" "pcie_gs201_cp" ];

      # The modem's firmware, settings and calibration belong to this one phone, and nothing on Linux writes them.
      services.udev.extraRules = ''
        SUBSYSTEM=="block", ENV{PARTNAME}=="efs|efs_backup|modem_userdata|modem_a|modem_b", RUN+="${pkgs.util-linux}/bin/blockdev --setro $devnode"
      '';
    }

    (lib.mkIf cfg.enable {
      environment.systemPackages = [ rime-modem radio ];

      # The bridge takes ModemManager's name on D-Bus, with ModemManager's policies.
      networking.modemmanager.enable = false;
      services.dbus.packages = [ radio ];
      security.polkit.enable = true;
      networking.networkmanager.unmanaged = [ "interface-name:rmnet*" ];

      # The modem's programs mount copies of its partitions. They are no drives to show to anyone.
      services.udev.extraRules = ''
        SUBSYSTEM=="block", KERNEL=="loop*", ATTR{loop/backing_file}=="/run/omamobile-vendor/*", ENV{UDISKS_IGNORE}="1", ENV{UDISKS_AUTO}="0"
      '';

      systemd.targets.rime-modem = {
        description = "Mobile data, texts and calls";
        wantedBy = lib.optional cfg.startAtBoot "multi-user.target";
        # The network can take minutes. Without this, everything after multi-user.target would wait for it.
        unitConfig.DefaultDependencies = false;
        conflicts = [ "shutdown.target" ];
        before = [ "shutdown.target" ];
        wants = [ "rime-modem.service" "omamobile-sitd.service" "omamobile-sit-data.service" "omamobile-mmd.service" ];
      };

      systemd.services = {
        # Nobody has shown that a 7a can sleep with its modem up. rime-modem looks for this lock before it loads a driver,
        # and once one is loaded only a restart of the phone ends it.
        rime-modem-inhibit = {
          description = "No sleep while the modem's drivers are loaded";
          before = [ "rime-modem.service" ];
          unitConfig = prepared // { RefuseManualStop = true; };
          restartIfChanged = false;
          serviceConfig = {
            ExecCondition = "${libDir}/omamobile-modem-sleep-policy inhibit";
            ExecStart = "${config.systemd.package}/bin/systemd-inhibit --what=sleep:idle --who=rime-modem --why='The modem is on' --mode=block ${pkgs.coreutils}/bin/sleep infinity";
          };
        };

        rime-modem = {
          description = "The modem";
          requires = [ "rime-modem-inhibit.service" ];
          after = [ "rime-modem-inhibit.service" "systemd-modules-load.service" ];
          unitConfig = prepared;
          # An update must not switch the modem off: it would stay off until the phone restarts.
          restartIfChanged = false;
          serviceConfig = {
            Type = "notify";
            NotifyAccess = "all";
            ExecStart = "${libDir}/omamobile-modem-start";
            ExecStop = "${libDir}/omamobile-vendor-chroot modem stop";
            ExecStopPost = "${libDir}/omamobile-modem-start --stopped";
            TimeoutStartSec = "5min";
            # The modem goes off before the program that serves its settings does.
            TimeoutStopSec = 40;
            KillMode = "mixed";
          };
        };

        omamobile-sitd = {
          description = "Mobile network registration, texts and calls";
          requires = [ "rime-modem.service" ];
          after = [ "rime-modem.service" ];
          unitConfig.ConditionPathExists = "/dev/umts_ipc0";
          restartIfChanged = false;
          environment.RIME_MODEM_COUNTRY = cfg.countryCode;
          serviceConfig = {
            Type = "notify";
            NotifyAccess = "main";
            ExecStartPre = "${libDir}/omamobile-modem-cp wait-online 120";
            ExecStart = "${radio}/bin/omamobile-sitd --bringup";
            # A SIM, the registration and calls over 4G can take minutes on a freshly started modem.
            TimeoutStartSec = "15min";
            # Time to end a call.
            TimeoutStopSec = 60;
            RuntimeDirectory = "omamobile-sit";
            RuntimeDirectoryMode = "0700";
            RuntimeDirectoryPreserve = true;
            StateDirectory = "omamobile-sit";
            StateDirectoryMode = "0700";
            ProtectSystem = "full";
            ProtectHome = true;
            PrivateTmp = true;
            NoNewPrivileges = true;
            RestrictAddressFamilies = [ "AF_UNIX" "AF_NETLINK" "AF_INET" "AF_INET6" ];
            SystemCallArchitectures = "native";
          };
        };

        omamobile-sit-data = {
          description = "Mobile data, behind Wi-Fi";
          requires = [ "omamobile-sitd.service" ];
          after = [ "omamobile-sitd.service" ];
          unitConfig.ConditionPathExists = "/dev/umts_ipc0";
          serviceConfig = {
            ExecStart = "${radio}/bin/omamobile-sit-data";
            Restart = "on-failure";
            RestartSec = 10;
            CapabilityBoundingSet = [ "CAP_NET_ADMIN" "CAP_NET_RAW" ];
            ProtectHome = true;
            PrivateTmp = true;
            NoNewPrivileges = true;
            RestrictAddressFamilies = [ "AF_UNIX" "AF_NETLINK" "AF_INET" "AF_INET6" ];
            SystemCallArchitectures = "native";
          };
        };

        # It never starts the modem, and shows none until sitd is up. Root, because D-Bus lets only root own the name.
        omamobile-mmd = {
          description = "The modem for phone apps (ModemManager's D-Bus API)";
          after = [ "dbus.service" "omamobile-sitd.service" ];
          serviceConfig = {
            Type = "dbus";
            BusName = "org.freedesktop.ModemManager1";
            ExecStart = "${radio}/bin/omamobile-mmd";
            Restart = "on-failure";
            RestartSec = 5;
            CapabilityBoundingSet = "";
            ProtectSystem = "strict";
            ProtectHome = true;
            PrivateTmp = true;
            PrivateDevices = true;
            PrivateNetwork = true;
            NoNewPrivileges = true;
            ProtectKernelTunables = true;
            ProtectKernelModules = true;
            ProtectKernelLogs = true;
            ProtectControlGroups = true;
            ProtectClock = true;
            ProtectHostname = true;
            RestrictNamespaces = true;
            RestrictRealtime = true;
            RestrictSUIDSGID = true;
            LockPersonality = true;
            RestrictAddressFamilies = [ "AF_UNIX" ];
            SystemCallArchitectures = "native";
          };
        };
      };
    })
  ];
}
