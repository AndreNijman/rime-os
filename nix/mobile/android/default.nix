# rime.android: Android apps under Waydroid, off until one is opened. docs/nixos/android-apps.md.
{ config, lib, pkgs, ... }:

let
  cfg = config.rime.android;
  firewall = "/run/current-system/sw/libexec/rime-firewall";
in
{
  options.rime.android = {
    enable = lib.mkEnableOption "Android apps, under Waydroid";

    messages = lib.mkOption {
      type = lib.types.listOf (lib.types.strMatching "[A-Za-z0-9_.]+");
      default = [ "com.whatsapp" ];
      description = ''
        Android apps whose messages and calls have to arrive while nobody uses Android, by package name. With one of them
        installed, Android starts with the phone, and wakes from its pause when Google's push service sends something.
        That holds for every Android app's messages then. With none of them installed, it costs nothing.
      '';
    };
  };

  config = lib.mkIf cfg.enable {
    virtualisation.waydroid = {
      enable = true;
      # Rime's firewall is nftables. The module picks the matching build only when nftables.service is on, which Rime
      # refuses (nix/modules/security.nix).
      package = pkgs.callPackage ./waydroid.nix { };
    };

    # Read each time Android starts (waydroid.patch).
    environment.etc."rime/android.prop".text = lib.generators.toKeyValue { } {
      # Rime draws the phone at 2.5 times, and Android counts 160 to one: the same size of text and buttons in both.
      "ro.sf.lcd_density" = 400;
      # OpenGL ES 3.1, what Mesa supports on this GPU. Waydroid would claim 3.2.
      "ro.opengles.version" = 196609;
      # A phone, not a desktop: each app fills the screen and is its own card in Rime. "true" floats every app in a small
      # window with a title bar.
      "persist.waydroid.multi_windows" = "false";
      # An app's picture goes to Rime as it is, without Android copying it into a picture of the whole screen first.
      "persist.waydroid.use_subsurface" = "true";
      # Pausing Android is rime-android-rest's. Android's own way waits a minute or more, and would pause an app that records
      # a trip in the background.
      "persist.waydroid.suspend" = "false";
      # hwcomposer.rime.so, below.
      "ro.hardware.hwcomposer" = "rime";
      # Android's own start picture. Nobody sees it, and Android waits for it to play to its end.
      "debug.sf.nobootanimation" = 1;
    };
    # Laid over Android's /vendor (waydroid.patch).
    environment.etc."rime/android-vendor".source = "${pkgs.callPackage ./hwc { }}/vendor";

    # Waydroid starts it each time Android's container starts (waydroid.patch).
    systemd.services.rime-android-rest = {
      description = "Pause Android while nobody uses it";
      bindsTo = [ "waydroid-container.service" ];
      after = [ "waydroid-container.service" ];
      path = [ config.virtualisation.waydroid.package pkgs.libnotify ];
      environment.PYTHONDONTWRITEBYTECODE = "1";
      serviceConfig = {
        ExecStart = "${pkgs.python3}/bin/python3 ${./rest}/rime_android_rest.py ${toString config.rime.mobile.session.uid} ${toString cfg.messages}";
        Restart = "on-failure";
        RestartSec = 5;
        RestartSteps = 5;
        RestartMaxDelaySec = 300;
      };
    };

    # Waydroid writes the launcher entry when the app is installed and deletes it with the app.
    systemd.user.services.rime-android-messages = lib.mkIf (cfg.messages != [ ]) {
      description = "Android, waiting for messages";
      partOf = [ "graphical-session.target" ];
      after = [ "graphical-session.target" ];
      wantedBy = [ "graphical-session.target" ];
      unitConfig.ConditionPathExists = map (app: "|%h/.local/share/applications/waydroid.${app}.desktop") cfg.messages;
      serviceConfig.ExecStart = "${lib.getExe config.virtualisation.waydroid.package} session start";
    };

    # Installs, lists and removes apps for Rime's own screens and for "rime install". Nothing of it runs until it is asked.
    environment.systemPackages = [ (pkgs.writeShellScriptBin "rime-android-pm" ''
      PATH=${config.virtualisation.waydroid.package}/bin:$PATH exec ${pkgs.python3}/bin/python3 -B ${./pm}/rime_android_pm.py "$@"
    '') ];
    systemd.sockets.rime-android-pm = {
      description = "Install and remove Android apps";
      wantedBy = [ "sockets.target" ];
      listenStreams = [ "/run/rime-android-pm.sock" ];
      socketConfig = {
        Accept = true;
        # The phone's user and nobody else: root works at the other end. Not SocketUser, which fails while there is no such
        # account: a new phone's first start makes it later than this.
        SocketMode = "0600";
        ExecStartPost = "${pkgs.coreutils}/bin/chown ${toString config.rime.mobile.session.uid} /run/rime-android-pm.sock";
      };
    };
    systemd.services."rime-android-pm@" = {
      description = "Install or remove an Android app";
      path = [ config.virtualisation.waydroid.package ];
      serviceConfig = {
        ExecStart = "${pkgs.python3}/bin/python3 -B ${./pm}/rime_android_pm.py serve";
        StandardInput = "socket";
        StandardOutput = "journal";
        StandardError = "journal";
        StateDirectory = "rime-android-pm";
      };
    };

    systemd.services.waydroid-container = {
      # Not at boot. Opening Android asks for the D-Bus name, and D-Bus starts this unit.
      wantedBy = lib.mkForce [ ];
      serviceConfig = {
        # Rime's firewall drops what Android asks the phone for: an address and name lookups. This opens those two on
        # Waydroid's own link, as sharing a connection does, and shuts them again.
        ExecStartPre = "${firewall} hotspot add waydroid0";
        ExecStopPost = "${firewall} hotspot remove waydroid0";
      };
    };
  };
}
