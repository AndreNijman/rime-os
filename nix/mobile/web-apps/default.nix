# rime.webApps: services that have no Linux app for a phone, as their own web clients. docs/nixos/web-apps.md.
{ config, lib, pkgs, ... }:

let
  cfg = config.rime.webApps;
  all = import ./apps.nix;
  package = pkgs.callPackage ./package.nix { apps = lib.getAttrs cfg.apps all; };
in
{
  options.rime.webApps = {
    enable = lib.mkEnableOption "web apps for services without a Linux app for a phone";
    apps = lib.mkOption {
      type = lib.types.listOf (lib.types.enum (lib.attrNames all));
      default = lib.attrNames all;
      description = "The web apps to install, by their names in nix/mobile/web-apps/apps.nix.";
    };
    drm = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        Google's Widevine module in Chromium, which Spotify and the paid video services need. Its licence does not
        allow redistribution, so a published release cannot carry it (nix/redistributable.nix).
      '';
    };
  };

  config = lib.mkIf cfg.enable {
    # Every Chromium on the phone, so that a second app built on Chromium does not bring a second copy.
    nixpkgs.overlays = lib.optional cfg.drm (_: prev: { chromium = prev.chromium.override { enableWideVine = true; }; });

    environment.systemPackages = [ package ];

    programs.chromium = {
      enable = true;
      # Without this, closing the last window ends Chromium and its push connection. Everything else a site wants
      # (notifications, microphone, camera, location) it has to ask for.
      extraOpts.BackgroundModeEnabled = true;
    };

    systemd.user.services.rime-web-apps = {
      description = "Web apps, waiting for notifications";
      partOf = [ "graphical-session.target" ];
      after = [ "graphical-session.target" ];
      wantedBy = [ "graphical-session.target" ];
      serviceConfig = {
        ExecStart = "${lib.getExe package} --background";
        Restart = "on-failure";
        RestartSec = 30;
      };
    };
  };
}
