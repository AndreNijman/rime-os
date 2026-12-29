# What the phone does to save its battery. docs/mobile/power.md has the reasons and the numbers.
{ config, lib, pkgs, ... }:

let
  cfg = config.rime.phone.sleep;
  rime-power = import ./package.nix { inherit pkgs; };

  # Frames from TCP port 5228, where Google's push service sends what wakes a web app: IPv4 without options, and
  # IPv6. The offset is into the Ethernet frame; a dash is any byte.
  any = n: lib.concatStringsSep ":" (lib.genList (_: "-") n);
  pushFrames = [
    "12+08:00:45:${any 8}:06:${any 10}:14:6c"
    "12+86:dd:${any 6}:06:${any 33}:14:6c"
  ];
in
{
  imports = [ ./charging.nix ];

  options.rime.phone.sleep = {
    enable = lib.mkEnableOption ''
      sleep by itself while the screen is off. The shell tells logind that the session is idle; logind sleeps
      `delay` later, and again that long after anything but a person has woken the phone. A block inhibitor for
      `idle` or `sleep` keeps it awake'';

    delay = lib.mkOption {
      type = lib.types.ints.between 5 600;
      default = 10;
      description = "Seconds awake with the screen off before the phone sleeps.";
    };

    wakeForPush = lib.mkEnableOption ''
      waking for messages: the Wi-Fi chip wakes the phone for its push connection, and the phone wakes by itself
      often enough to keep that connection open'';

    pushInterval = lib.mkOption {
      type = lib.types.ints.between 5 60;
      default = 20;
      description = "Minutes between the wakes that keep the push connection open.";
    };
  };

  config = lib.mkMerge [
    {
      environment.systemPackages = [ rime-power ];

      # Suspend-to-idle. Firmware sleep ("deep") is asked for only by `rime-power measure deep`, until it is proven.
      systemd.sleep.settings.Sleep = {
        MemorySleepMode = "s2idle";
        AllowHibernation = false;
        AllowSuspendThenHibernate = false;
        AllowHybridSleep = false;
      };

      # logind powers off on a press by default. The shell owns the key (rime-shell, dots-extra/mobile/labwc/rc.xml).
      services.logind.settings.Login.HandlePowerKey = "ignore";

      networking.networkmanager.wifi.powersave = true;

      # One write-back wake-up every 15 s in place of every 5 s, and fewer for the memory statistics.
      boot.kernel.sysctl = {
        "vm.dirty_writeback_centisecs" = 1500;
        "vm.stat_interval" = 10;
      };

      # The logs are small, and nothing here needs an hourly look.
      systemd.timers.logrotate.timerConfig.OnCalendar = lib.mkForce "daily";
      systemd.user.timers.rime-storage-notice.timerConfig.OnUnitActiveSec = lib.mkForce "6h";
    }

    (lib.mkIf cfg.enable {
      services.logind.settings.Login = {
        IdleAction = "suspend";
        IdleActionSec = cfg.delay;
      };
      systemd.services.rime-stay-awake = {
        description = "Keep the phone awake while it has no screen session";
        wantedBy = [ "systemd-logind.service" ];
        after = [ "systemd-logind.service" ];
        serviceConfig = {
          ExecStart = lib.getExe (pkgs.writeShellApplication {
            name = "rime-stay-awake";
            runtimeInputs = [ pkgs.coreutils pkgs.systemd ];
            text = builtins.readFile ./stay-awake.sh;
          });
          Restart = "always";
          RestartSec = 1;
        };
      };
    })

    (lib.mkIf cfg.wakeForPush {
      # Before every sleep, because the chip forgets it when its driver reloads.
      systemd.services.rime-wake-for-push = {
        description = "Let the Wi-Fi chip wake the phone for messages";
        wantedBy = [ "sleep.target" ];
        before = [ "sleep.target" ];
        serviceConfig.Type = "oneshot";
        path = [ pkgs.iw ];
        script = ''
          for phy in /sys/class/ieee80211/*; do
            [ -e "$phy" ] || continue
            iw phy "''${phy##*/}" wowlan enable disconnect patterns ${lib.escapeShellArgs pushFrames} ||
              echo "''${phy##*/} can't wake the phone for messages" >&2
          done
        '';
      };

      # Being awake is all it takes: the browser sends its own heartbeat when it finds that one is due.
      systemd.timers.rime-push-heartbeat = {
        description = "Wake the phone to keep the message connection open";
        wantedBy = [ "timers.target" ];
        timerConfig = {
          OnBootSec = "${toString cfg.pushInterval}min";
          OnUnitActiveSec = "${toString cfg.pushInterval}min";
          AccuracySec = "1min";
          WakeSystem = true;
        };
      };
      systemd.services.rime-push-heartbeat = {
        description = "Keep the message connection open";
        serviceConfig = {
          Type = "oneshot";
          ExecStart = "${pkgs.coreutils}/bin/true";
        };
      };
    })
  ];
}
