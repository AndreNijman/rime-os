# rime.android: Android apps under Waydroid, off until one is opened. docs/nixos/android-apps.md.
{ config, lib, pkgs, ... }:

let
  cfg = config.rime.android;
  firewall = "/run/current-system/sw/libexec/rime-firewall";
in
{
  options.rime.android.enable = lib.mkEnableOption "Android apps, under Waydroid";

  config = lib.mkIf cfg.enable {
    virtualisation.waydroid = {
      enable = true;
      # Rime's firewall is nftables. The module picks the matching build only when nftables.service is on, which Rime
      # refuses (nix/modules/security.nix).
      package = pkgs.waydroid-nftables;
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
