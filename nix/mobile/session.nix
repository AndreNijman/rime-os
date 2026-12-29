# The phone's session: labwc and Rime's phone shell on tty1, started at boot for the phone's one user.
#
# There is no login screen. The shell's lock screen is it: RIME_SHELL_START_LOCKED makes the shell come up locked, and
# PAM checks the PIN, which is the user's password.
{ config, lib, pkgs, ... }:

let
  cfg = config.rime.mobile.session;
  uid = toString cfg.uid;
  exp = import ./exp-variant.nix;
  waitForAccess = pkgs.writeShellScript "rime-phone-wait-for-access" ''
    ok() {
      local cards=(/dev/dri/card*) c
      for c in "''${cards[@]}"; do [ -r "$c" ] && [ -w "$c" ] || return 1; done
    }
    read -r t0 _ < /proc/uptime
    ok && { echo "EXP access at once, at $t0"; exit 0; }
    for ((i = 0; i < 6000; i++)); do
      ${pkgs.coreutils}/bin/sleep 0.1
      ok && { read -r t1 _ < /proc/uptime; echo "EXP access waited from $t0 to $t1"; exit 0; }
    done
    echo "EXP access never came, from $t0"
  '';
  # logind hands out a screen only once udev knows it, and labwc gives up without one: a second lost, or several.
  waitForScreen = pkgs.writeShellScript "rime-phone-wait-for-screen" ''
    for _ in {1..50}; do
      cards=(/dev/dri/card*)
      if [ -e "''${cards[0]}" ]; then exec ${pkgs.systemd}/bin/udevadm wait --timeout=5 "''${cards[@]}"; fi
      ${pkgs.coreutils}/bin/sleep 0.1
    done
  '';
  # udev goes through some 1,900 devices at a start, and the session needs the screen. Asking for the screen first
  # (--prioritized-subsystem) does not get it first: in emulation, where a pass takes minutes, udevd began at the 953rd
  # event and came back to the screen after 741 others, 88 s later. The session had restarted eight times by then, and
  # once a serial console came later than the 300 s systemd gives it. So the screen and the consoles get a pass of their
  # own, which ends before the rest is asked for. The rest leaves them out: a second `add` would reach a running session.
  # Not --include-parents: it reaches /sys/devices/platform, which has no bus and so no event, and --settle waits for
  # that one until the timeout. If the first pass fails, the second is the whole of it, as before.
  coldplug = pkgs.writeShellScript "rime-phone-coldplug" ''
    trigger=(${config.systemd.package}/bin/udevadm trigger --type=all --action=add)
    rest=(--prioritized-subsystem=drm,module,block,tpmrm,net,tty,input)
    if ${pkgs.coreutils}/bin/timeout 120 "''${trigger[@]}" --subsystem-match=drm --subsystem-match=tty --settle; then
      rest=(--subsystem-nomatch=drm --subsystem-nomatch=tty --prioritized-subsystem=module,block,tpmrm,net,input)
    else
      echo "the screen's devices did not settle on their own; asking for every device" >&2
    fi
    exec "''${trigger[@]}" "''${rest[@]}"
  '';
  labwcDir = "${config.rime.desktop.shell.package.shellDir}/dots-extra/mobile/labwc";

  # labwc runs this once it is up. What the user's units need of its environment goes to them first, then the target
  # that says there is a screen. The stop is for a labwc that came back after a crash: what drew on the old one is over.
  started = pkgs.writeShellScript "rime-phone-started" ''
    systemctl --user stop rime-phone-session.target graphical-session.target
    dbus-update-activation-environment --systemd WAYLAND_DISPLAY XDG_CURRENT_DESKTOP XDG_SESSION_TYPE QT_QPA_PLATFORM
    systemctl --user start rime-phone-session.target
  '';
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
    systemd.services.systemd-udev-trigger.serviceConfig.ExecStart = lib.mkIf exp.early [ "" "${coldplug}" ];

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

      environment = {
        RIME_SHELL_START_LOCKED = "1";
        # Come up before udev has reached the touchscreen and the buttons, and take them when it has.
        WLR_LIBINPUT_NO_DEVICES = "1";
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
        ExecStart = "${pkgs.runtimeShell} -lc ${lib.escapeShellArg "${lib.optionalString exp.wait "${waitForAccess}; "}exec ${lib.getExe pkgs.labwc} -C ${labwcDir} -s ${started}"}";
        WorkingDirectory = "~";
        User = cfg.uid;
        SupplementaryGroups = lib.mkIf exp.group [ "video" ];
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
    environment.systemPackages = [ pkgs.labwc ];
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
