# rime.clock: alarms and timers that ring whether or not the phone is asleep, a clock app is open, or a watch is near.
# docs/nixos/clock.md.
{ config, lib, pkgs, ... }:

let
  package = pkgs.callPackage ./package.nix { };
in
{
  options.rime.clock.enable = lib.mkEnableOption "Rime Clock's alarm and timer service";

  config = lib.mkIf config.rime.clock.enable {
    environment.systemPackages = [ package ];

    systemd.user.sockets.rime-clock = {
      description = "Rime Clock";
      wantedBy = [ "sockets.target" ];
      socketConfig = {
        ListenStream = "%t/rime-clock.sock";
        SocketMode = "0600";
      };
    };
    # Started with the session and not by its first client: an alarm set yesterday has none.
    systemd.user.services.rime-clock = {
      description = "Rime Clock";
      wantedBy = [ "default.target" ];
      requires = [ "rime-clock.socket" ];
      after = [ "rime-clock.socket" ];
      startLimitIntervalSec = 0;
      serviceConfig = {
        ExecStart = "${lib.getExe package} daemon";
        Restart = "always";
        RestartSec = 1;
        # To set the clock chip, which wakes a sleeping phone. systemd gives it to a person's own services.
        AmbientCapabilities = [ "CAP_WAKE_ALARM" ];
      };
    };
  };
}
