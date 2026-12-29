# The phone's session: labwc and Rime's phone shell on tty1, started at boot for the phone's one user.
#
# There is no login screen. The shell's lock screen is it: RIME_SHELL_START_LOCKED makes the shell come up locked, and
# PAM checks the PIN, which is the user's password.
{ config, lib, pkgs, ... }:

let
  cfg = config.rime.mobile.session;
  uid = toString cfg.uid;
  # logind hands out a screen only once udev knows it, and labwc gives up without one: a second lost, or several.
  waitForScreen = pkgs.writeShellScript "rime-phone-wait-for-screen" ''
    for _ in {1..50}; do
      cards=(/dev/dri/card*)
      if [ -e "''${cards[0]}" ]; then exec ${pkgs.systemd}/bin/udevadm wait --timeout=5 "''${cards[@]}"; fi
      ${pkgs.coreutils}/bin/sleep 0.1
    done
  '';
  labwcDir = "${config.rime.desktop.shell.package.shellDir}/dots-extra/mobile/labwc";

  # labwc runs this once it is up. What the user's units need of its environment goes to them first, then the target
  # that says there is a screen. The stop is for a labwc that came back after a crash: what drew on the old one is over.
  started = pkgs.writeShellScript "rime-phone-started" ''
    systemctl --user stop rime-phone-session.target graphical-session.target
    dbus-update-activation-environment --systemd WAYLAND_DISPLAY XDG_CURRENT_DESKTOP XDG_SESSION_TYPE QT_QPA_PLATFORM
    systemctl --user start rime-phone-session.target
  '';

  # With LABWC_RENDER_BUDGET_MS set, it puts a frame together that long before the refresh, so a touch is seen a refresh
  # sooner. Unset here: the number depends on how long the 7a's GPU takes, which is not measured yet.
  #
  # With LABWC_TOUCH_SPEED_PERCENT set, the app under a finger gets at least that share of the fastest core while
  # something moves (docs/mobile/speed.md). With LABWC_LAST_USED=1 every app is marked with how long ago it was in front,
  # for when memory runs out (docs/mobile/memory.md).
  labwc = pkgs.labwc.overrideAttrs (old: {
    patches = (old.patches or [ ]) ++ [ ./labwc/late-frame.patch ./labwc/touch-speed.patch ./labwc/last-used.patch ];
  });
  # pam_systemd gives a session on a screen CAP_WAKE_ALARM, and every app would inherit it. The portal has no such
  # capability, so the kernel keeps it out of the app's /proc and it turns the app away: no settings, no file picker.
  withoutCapabilities = "${lib.getExe' pkgs.util-linux "setpriv"} --inh-caps=-all --ambient-caps=-all";
in
{
  options.rime.mobile.session = {
    enable = lib.mkEnableOption "the phone's session" // { default = true; };

    uid = lib.mkOption {
      type = lib.types.ints.positive;
      default = 1000;
      description = ''
        The phone's user. By number, because accounts are made when the phone is installed, as on every Rime system, and
        this configuration does not know their names. With no such account no session starts.
      '';
    };
  };

  config = lib.mkIf cfg.enable {
    rime.desktop.shell = {
      enable = true;
      package = pkgs.rime.rime-shell.override {
        hyprlandTools = [ ];
        phoneApps = true;
      };
    };

    # A PIN changed on the phone has to last.
    users.mutableUsers = true;

    systemd.defaultUnit = "graphical.target";
    # udev goes through some 3,000 devices at a start. The screen first: the session waits for it, and little else does.
    systemd.services.systemd-udev-trigger.serviceConfig.ExecStart = [
      ""
      "${config.systemd.package}/bin/udevadm trigger --type=all --action=add --prioritized-subsystem=drm,module,block,tpmrm,net,tty,input"
    ];

    systemd.services.rime-phone = {
      description = "Rime's phone session";
      wantedBy = [ "graphical.target" ];
      before = [ "graphical.target" ];
      wants = [ "dbus.socket" "systemd-logind.service" ];
      # Not systemd-user-sessions.service, which waits for the network manager. It lifts /run/nologin, and the session's
      # PAM stack does not look at that.
      after = [
        "systemd-logind.service"
        "getty@tty1.service"
        # Loads the display driver that takes over from the bootloader's framebuffer, where the kernel has one. The DRM
        # device and the output's name change with it.
        "rime-display.service"
      ];
      conflicts = [ "getty@tty1.service" ];
      # An update must not end the session under the user's fingers; the new one starts at the next boot.
      restartIfChanged = false;
      # The first try can come before udev has set the screen up, and a start limit would then leave it black.
      startLimitIntervalSec = 0;

      environment = {
        RIME_SHELL_START_LOCKED = "1";
        # Come up before udev has reached the touchscreen and the buttons, and take them when it has.
        WLR_LIBINPUT_NO_DEVICES = "1";
        LABWC_TOUCH_SPEED_PERCENT = "60";
        LABWC_LAST_USED = "1";
        # pam_systemd reads these three: a screen session in logind's eyes, which automatic sleep waits for.
        XDG_SESSION_TYPE = "wayland";
        XDG_SESSION_CLASS = "user";
        XDG_SESSION_DESKTOP = "rime-phone";
      };
      # PATH is the session's, from pam_env, not a unit's short one.
      path = lib.mkForce [ ];
      serviceConfig = {
        ExecCondition = "+${lib.getExe pkgs.getent} passwd ${uid}";
        # Without a screen after all, labwc says so and is started again.
        ExecStartPre = "-+${waitForScreen}";
        # A login shell, for the environment every other login on Rime gets.
        ExecStart = "${pkgs.runtimeShell} -lc ${lib.escapeShellArg "exec ${withoutCapabilities} ${lib.getExe labwc} -C ${labwcDir} -s ${started}"}";
        WorkingDirectory = "~";
        User = cfg.uid;
        PAMName = "rime-phone";
        TTYPath = "/dev/tty1";
        TTYReset = true;
        TTYVHangup = true;
        TTYVTDisallocate = true;
        StandardInput = "tty-fail";
        StandardOutput = "journal";
        StandardError = "journal";
        UtmpIdentifier = "tty1";
        UtmpMode = "user";
        Restart = "always";
        RestartSec = 1;
        RestartSteps = 5;
        RestartMaxDelaySec = 30;
      };
    };
    # graphical-session.target refuses to be started by name; a session's own target brings it up.
    systemd.user.targets.rime-phone-session = {
      description = "Rime's phone session is on the screen";
      bindsTo = [ "graphical-session.target" ];
      wants = [ "graphical-session-pre.target" ];
      after = [ "graphical-session-pre.target" ];
    };

    # Nobody types a password here, so only the account and session halves are used; the lock screen's is system-auth.
    security.pam.services.rime-phone.startSession = true;

    # A press on the power key is the shell's (dots-extra/mobile/labwc/rc.xml); logind would power off.
    services.logind.settings.Login.HandlePowerKey = lib.mkDefault "ignore";

    # The shell reaches these over D-Bus or by command (labwc's key bindings run rime-shell-mobile).
    environment.systemPackages = [ labwc ];
    hardware.graphics.enable = lib.mkDefault true;
    hardware.bluetooth.enable = lib.mkDefault true;
    networking.modemmanager.enable = lib.mkDefault true;
    security.rtkit.enable = lib.mkDefault true;
    services.pipewire = {
      enable = lib.mkDefault true;
      alsa.enable = lib.mkDefault true;
      pulse.enable = lib.mkDefault true;
      wireplumber.enable = lib.mkDefault true;
      # As on the desktop (nix/modules/desktop.nix): the X11 bell starts Xwayland, and crashes PipeWire when labwc stops
      # it again.
      extraConfig.pipewire."90-rime-no-x11-bell"."context.properties"."module.x11.bell" = false;
    };
  };
}
