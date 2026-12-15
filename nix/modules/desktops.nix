# Other desktops (docs/nixos/desktops.md §2, §4): GNOME, KDE Plasma and COSMIC from nixpkgs' own modules, with Rime's
# policy on top. The table is nix/desktops/default.nix; this module turns each entry into rime.desktops.<id>.enable.
#
# A release builds every combination of these (nix/release/variants.nix; D3, superseded 2026-12-14); a machine
# selects each with `rime install gnome` (the switch file rime-feature@gnome.target.on), and any number may be on.
# Nothing here is on by default.
#
# Shared rules, applied whether or not a desktop is on, so every variant behaves the same:
#   - power-profiles-daemon never runs (desktop.nix forces it off): rimed serves its D-Bus API (§7), and COSMIC's
#     module would otherwise turn system76-power on, a second writer of the files rimed writes.
#   - blueman-applet starts only in Rime's sessions: GNOME, Plasma and COSMIC have their own Bluetooth UI, and two
#     Bluetooth agents fight over pairing. Rime's sessions do not process /etc/xdg/autostart at all.
#   - kwallet-pam's autostart runs only in Plasma (it has no ShowIn and would start kwalletd in every session).
#   - rime-greet is the one display manager (D8): no desktop, alone or together, turns on GDM, SDDM or COSMIC's
#     greeter.
#   - No desktop exports a Qt platform theme globally (D7): COSMIC's goes in its session (nix/desktops).
#   - GNOME and Plasma together: both set programs.ssh.askPassword at mkDefault, which makes the option unreadable;
#     GNOME's (seahorse) wins, beside gnome-keyring, the one Secret Service (D12).
{ config, lib, pkgs, ... }:
let
  table = import ../desktops;
  cfg = config.rime.desktops;
  enabled = lib.filterAttrs (id: _: cfg.${id}.enable) table;
  otherDisplayManagers = lib.attrNames (lib.filterAttrs (_: on: on) {
    gdm = config.services.displayManager.gdm.enable;
    sddm = config.services.displayManager.sddm.enable;
    # No `or false`: a renamed or removed option fails evaluation here instead of reading as "off".
    cosmic-greeter = config.services.displayManager.cosmic-greeter.enable;
  });
  secondPowerDaemons = lib.unique (
    lib.filter (n: lib.elem n [ "power-profiles-daemon" "system76-power" ]) (
      map (p: p.pname or (builtins.parseDrvName (p.name or "")).name) (
        config.environment.systemPackages ++ config.services.dbus.packages ++ config.systemd.packages
      )
    )
  );

  # An autostart entry with one key added, written under /etc/xdg/autostart, which comes before the system profile's
  # etc/xdg in XDG_CONFIG_DIRS: the autostart spec reads the first file of a name and ignores the rest.
  autostartOverride =
    name: src: line:
    pkgs.runCommand "rime-autostart-${name}" { } ''
      if grep -qE '^(Only|Not)ShowIn=' ${src}; then
        echo "${src} already restricts where it shows: re-check this override" >&2
        exit 1
      fi
      sed '/^\[Desktop Entry\]$/a ${line}' ${src} > $out
      grep -qx '${line}' $out
    '';
in
{
  options.rime.desktops = lib.mapAttrs (
    id: d:
    {
      enable = lib.mkEnableOption "the ${d.title} desktop beside Rime's sessions (${d.summary})";
    }
  ) table;

  imports = lib.mapAttrsToList (
    id: d:
    { config, lib, pkgs, ... }@args:
    {
      config = lib.mkIf config.rime.desktops.${id}.enable (d.config args);
    }
  ) table;

  config = lib.mkMerge [
    {
      assertions = [
        {
          # D8: whatever combination is on, rime-greet stays the only display manager.
          assertion = otherDisplayManagers == [ ];
          message = "rime-greet is the display manager (docs/nixos/desktops.md D8); these are on too: ${lib.concatStringsSep ", " otherDisplayManagers}";
        }
        {
          # D7: a theme in /etc/set-environment reaches every session rime-greet starts (`sh -lc`), other desktops'
          # included. A desktop's own Qt theme belongs in its session.
          assertion = config.qt.platformTheme == null && config.qt.style == null;
          message = "a global Qt theme is set (qt.platformTheme ${toString config.qt.platformTheme}, qt.style ${toString config.qt.style}); set it in that desktop's session instead (docs/nixos/desktops.md D7)";
        }
        {
          # D6: rimed owns org.freedesktop.UPower.PowerProfiles and net.hadess.PowerProfiles. A second daemon on the
          # system (or its D-Bus policy) would take the name or write the same sysfs files.
          assertion = secondPowerDaemons == [ ];
          message = "rimed serves the power-profiles API; these packages would run a second power daemon: ${lib.concatStringsSep ", " secondPowerDaemons}";
        }
      ];

      rime.desktop.extraSessions = lib.concatLists (lib.mapAttrsToList (_: d: d.sessions pkgs) enabled);

      hardware.system76.power-daemon.enable = lib.mkForce false;
    }

    (lib.mkIf ((cfg.gnome.enable or false) && (cfg.kde.enable or false)) {
      # Both modules define it at mkDefault, so it has no value at all; one priority step above mkDefault decides it.
      programs.ssh.askPassword = lib.mkOverride 999 "${pkgs.seahorse}/libexec/seahorse/ssh-askpass";
    })

    (lib.mkIf config.services.blueman.enable {
      environment.etc."xdg/autostart/blueman.desktop".source =
        autostartOverride "blueman" "${pkgs.blueman}/etc/xdg/autostart/blueman.desktop"
          "NotShowIn=GNOME;KDE;COSMIC;";
    })

    (lib.mkIf (cfg.kde.enable or false) {
      environment.etc."xdg/autostart/pam_kwallet_init.desktop".source =
        autostartOverride "pam-kwallet-init" "${pkgs.kdePackages.kwallet-pam}/etc/xdg/autostart/pam_kwallet_init.desktop"
          "OnlyShowIn=KDE;";
    })
  ];
}
