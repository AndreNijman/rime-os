# rime.whatsapp: the WhatsApp app and what it needs from the system. docs/nixos/whatsapp.md.
{ config, lib, pkgs, ... }:

let
  package = pkgs.callPackage ./package.nix { };
  origin = [ "https://web.whatsapp.com" ];
in
{
  options.rime.whatsapp.enable = lib.mkEnableOption "WhatsApp, as WhatsApp's own web client linked to another phone";

  config = lib.mkIf config.rime.whatsapp.enable {
    environment.systemPackages = [ package ];

    # Managed policy covers every Chromium on the system, so it grants WhatsApp's origin only.
    programs.chromium = {
      enable = true;
      extraOpts = {
        # Without this, closing the last window ends Chromium and its push connection.
        BackgroundModeEnabled = true;
        NotificationsAllowedForUrls = origin;
        AudioCaptureAllowedUrls = origin;
        VideoCaptureAllowedUrls = origin;
      };
    };

    # Calls and notifications reach a phone on which nobody has opened the app since it started.
    systemd.user.services.rime-whatsapp = {
      description = "WhatsApp, waiting for messages";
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
