# The Pixel 7a's sound: two speakers, the top one of which is also the earpiece, and the microphones. Goes together with
# the "sound" device tree overlay (nix/mobile/images/overlays/sound.dtso); without it nothing here starts.
# docs/mobile/sound.md.
{ config, lib, pkgs, ... }:

let
  inherit (import ./package.nix { inherit pkgs; }) rime-sound route ucm;
  ours = kind: [{ "node.name" = "~alsa_${kind}.*"; "api.alsa.card.name" = "google,aoc-snd-card"; }];
  # The card's mmap shows the audio processor's own ring, which PipeWire must not write to. Google opens both of these
  # PCMs with four periods of 20 ms.
  stream = {
    "api.alsa.disable-mmap" = true;
    "api.alsa.period-size" = 960;
    "api.alsa.period-num" = 4;
  };
in
{
  options.rime.mobile.sound.speakers = lib.mkOption {
    type = lib.types.enum [ "off" "quiet" "low" "medium" "everyday" ];
    default = "off";
    description = ''
      How loud the speakers and the earpiece may go. "off" keeps both amplifiers muted and leaves the microphones on.
      `rime-sound speakers` overrides this on one phone.
    '';
  };

  config = {
    # Only rime-sound loads the amplifiers' driver. The sound card appears with it, and its speakers must be muted first.
    boot.blacklistedKernelModules = [ "snd_soc_cs35l41_spi" ];

    environment.systemPackages = [ rime-sound route ];

    systemd.services.rime-sound = {
      description = "Sound, and the guard over the speakers";
      wantedBy = [ "multi-user.target" ];
      # Wi-Fi's start brings up the audio processor, which sound needs too.
      wants = [ "rime-wifi.service" ];
      after = [ "local-fs.target" "rime-wifi.service" ];
      unitConfig.ConditionPathExists = "/sys/firmware/devicetree/base/sound-aoc";
      startLimitIntervalSec = 300;
      startLimitBurst = 5;
      # Muted for the moment it takes, and a call or an alarm would lose its sound.
      restartIfChanged = false;
      serviceConfig = {
        Type = "notify";
        ExecStart = "${lib.getExe rime-sound} run --speakers ${config.rime.mobile.sound.speakers}";
        ExecStopPost = "${lib.getExe rime-sound} mute";
        TimeoutStartSec = 90;
        # After a crash, not after a refusal (3).
        Restart = "on-failure";
        RestartSec = 2;
        RestartPreventExitStatus = 3;
        RuntimeDirectory = "rime-sound";
        StateDirectory = "rime-sound";
        # Writes /sys, loads modules and reads one file from the persist partition. The rest of the phone is not its business.
        ProtectSystem = "strict";
        ProtectHome = true;
        PrivateTmp = true;
        PrivateNetwork = true;
        NoNewPrivileges = true;
        RestrictAddressFamilies = [ "AF_UNIX" "AF_NETLINK" ];
      };
    };

    # PipeWire has to hear of a removal, or it keeps the card that went and misses the one that takes its number.
    services.udev.extraRules = ''
      ACTION!="remove", SUBSYSTEM=="sound", KERNEL=="card*", KERNELS=="sound-aoc", TEST!="/run/rime-sound/ready", ENV{ACP_IGNORE}="1"
    '';

    systemd.user.services = lib.genAttrs [ "pipewire" "wireplumber" ] (_: { environment.ALSA_CONFIG_UCM2 = "${ucm}"; });

    services.pipewire.wireplumber.extraConfig."51-rime-sound"."monitor.alsa.rules" = [
      {
        matches = [{ "device.name" = "~alsa_card.*"; "api.alsa.card.name" = "google,aoc-snd-card"; }];
        actions.update-props = {
          "device.description" = "Phone";
          "device.form-factor" = "internal";
          # The amplifiers' levels are rime-sound's.
          "api.alsa.soft-mixer" = true;
        };
      }
      { matches = ours "output"; actions.update-props = stream; }
      { matches = ours "input"; actions.update-props = stream; }
    ];
  };
}
