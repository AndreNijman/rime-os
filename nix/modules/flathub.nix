# Flatpak, with Flathub as its one remote (files/system/units/rime-flathub-setup.service). The desktop and the phone
# both turn it on; `rime install` and the phone's Rime Apps install from it.
{ config, lib, pkgs, ... }:

{
  options.rime.flathub.enable = lib.mkEnableOption "Flatpak apps from Flathub";

  config = lib.mkIf config.rime.flathub.enable {
    services.flatpak.enable = true;
    environment.etc."flatpak/flathub.flatpakrepo".source = ../../files/system/flatpak/flathub.flatpakrepo;
    systemd.services.rime-flathub-setup = {
      description = "Rime OS: register the Flathub Flatpak remote (first boot)";
      documentation = [ "https://flathub.org" ];
      # Not after network-online.target: the remote and its key come from the file, so this works with no network, and
      # a phone that starts without one would wait a minute and then count NetworkManager-wait-online as failed.
      wantedBy = [ "multi-user.target" ];
      unitConfig = {
        ConditionPathExists = [ "!/var/lib/flatpak/.rime-flathub-added" "/etc/flatpak/flathub.flatpakrepo" ];
        StartLimitIntervalSec = "20min";
        StartLimitBurst = 10;
      };
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
        ExecStart = "${lib.getExe pkgs.flatpak} remote-add --if-not-exists --system flathub /etc/flatpak/flathub.flatpakrepo";
        ExecStartPost = "${pkgs.coreutils}/bin/touch /var/lib/flatpak/.rime-flathub-added";
        Restart = "on-failure";
        RestartSec = "60s";
        TimeoutStartSec = "2min";
      };
    };
  };
}
