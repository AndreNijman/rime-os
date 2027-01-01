# rime.earbuds: Bluetooth audio for earbuds, and rime-buds, which controls Sony earbuds. docs/nixos/earbuds.md.
{ config, lib, pkgs, ... }:

let
  package = pkgs.callPackage ./package.nix { };
  # Switches LE Audio on until the next restart. Off, Bluetooth runs exactly as it would without this.
  leAudio = pkgs.callPackage ./le-audio/package.nix { bluez = config.hardware.bluetooth.package; };
in
{
  options.rime.earbuds = {
    enable = lib.mkEnableOption "Bluetooth earbuds: audio, media buttons and the controls of Sony's WF-1000XM6";
    package = lib.mkOption {
      type = lib.types.package;
      default = package;
      description = "The rime-buds package.";
    };
  };

  config = lib.mkIf config.rime.earbuds.enable {
    # fedora-parity.nix adds mpris-proxy with it, which brings the earbuds' play, pause and skip to the players.
    hardware.bluetooth.enable = true;

    # As in modules/desktop.nix, which is off on a phone.
    security.rtkit.enable = true;
    services.pipewire = {
      enable = true;
      alsa.enable = true;
      pulse.enable = true;
      wireplumber.enable = true;
      # Codecs, adaptive LDAC bitrate and the switch to the headset profile while something records are WirePlumber's
      # defaults. mobile-earbuds checks them, so a nixpkgs update cannot take one away unseen.
      wireplumber.extraConfig."51-rime-earbuds"."monitor.bluez.rules" = [{
        # Not every audio device: a watch has the same profiles and must not take the sound. PipeWire reads the form
        # factor from the class of device; the name covers Sony earbuds that announce another class.
        matches = [
          { "device.form-factor" = "~(headset|headphone)"; }
          { "device.alias" = "~WF-1000XM.*"; }
        ];
        # Earbuds that come back by themselves may open one profile only, and music or calls would then be missing.
        actions.update-props."bluez5.auto-connect" = [ "a2dp_sink" "hfp_hf" ];
      }];
    };

    # rime-remoted pauses the players with playerctl before the earbuds go to another computer.
    environment.systemPackages = [ config.rime.earbuds.package leAudio pkgs.playerctl ];

    systemd.user.services.rime-buds = {
      description = "Sony earbud controls";
      # bluetoothd is a system service that may start later; the daemon waits for its adapter.
      wantedBy = [ "default.target" ];
      # The login screen's account has its own user manager, and must not hold the earbuds' control channel.
      unitConfig.ConditionUser = "!@system";
      serviceConfig = {
        ExecStart = "${lib.getExe config.rime.earbuds.package} daemon";
        Restart = "on-failure";
        RestartSec = 10;
        # It talks to two Unix sockets, D-Bus and its own. BlueZ hands it the RFCOMM channel already open.
        RestrictAddressFamilies = [ "AF_UNIX" ];
        NoNewPrivileges = true;
        MemoryDenyWriteExecute = true;
        LockPersonality = true;
        RestrictNamespaces = true;
        RestrictRealtime = true;
        RestrictSUIDSGID = true;
        SystemCallArchitectures = "native";
        SystemCallFilter = [ "@system-service" "~@privileged @resources" ];
        UMask = "0077";
      };
    };
  };
}
