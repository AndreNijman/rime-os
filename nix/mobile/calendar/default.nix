# rime.calendar: the phone's calendars, and reminders that arrive while it sleeps. The app is Rime Shell's
# (app-calendar.qml there). docs/nixos/calendar.md.
{ config, lib, pkgs, ... }:

let
  package = pkgs.callPackage ./package.nix { };
in
{
  options.rime.calendar.enable = lib.mkEnableOption "Rime Calendar's service, for its app and for Rime Shell";

  config = lib.mkIf config.rime.calendar.enable {
    environment.systemPackages = [ package ];

    # Where the calendars are kept and synced, and the passwords for them.
    services.gnome = {
      evolution-data-server.enable = true;
      gnome-keyring.enable = lib.mkDefault true;
    };
    programs.dconf.enable = true;
    # Evolution's own reminders would be a second copy of each.
    systemd.user.services.evolution-alarm-notify.enable = false;

    # An .ics file, and the address a sign-in at Google ends at.
    xdg.mime.defaultApplications = lib.genAttrs [
      "text/calendar"
      "x-scheme-handler/com.googleusercontent.apps.590402290962-2i0b7rqma8b9nmtfrcp7fa06g6cf7g74"
    ] (_: lib.mkForce "org.rimeos.CalendarOpen.desktop");

    systemd.user.sockets.rime-calendar = {
      description = "Rime Calendar";
      # Not for the greeter's or root's user manager, which systemd gives no CAP_WAKE_ALARM.
      unitConfig.ConditionUser = "!@system";
      wantedBy = [ "sockets.target" ];
      socketConfig = {
        ListenStream = "%t/rime-calendar.sock";
        SocketMode = "0600";
      };
    };
    # A reminder set yesterday has no client to start this, but nothing on the first screen waits for it either: the
    # timer below starts it once the phone has settled, and the socket sooner if somebody asks.
    systemd.user.services.rime-calendar = {
      description = "Rime Calendar";
      requires = [ "rime-calendar.socket" ];
      after = [ "rime-calendar.socket" ];
      unitConfig.ConditionUser = "!@system";
      startLimitIntervalSec = 0;
      serviceConfig = {
        ExecStart = "${lib.getExe package} daemon";
        Restart = "always";
        RestartSec = 2;
        RestartSteps = 5;
        RestartMaxDelaySec = 300;
        Nice = 5;
        # For the timer that wakes a sleeping phone when something is due. systemd gives it to a person's own services.
        AmbientCapabilities = [ "CAP_WAKE_ALARM" ];
      };
    };
    systemd.user.timers.rime-calendar = {
      description = "Rime Calendar's reminders after a start";
      unitConfig.ConditionUser = "!@system";
      wantedBy = [ "timers.target" ];
      timerConfig.OnStartupSec = 20;
    };
  };
}
