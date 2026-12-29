# Everything Rime adds to the pinned commit, in order.
let
  # A directory of numbered patches, applied in name order.
  directory =
    prefix: dir:
    map (file: {
      name = "${prefix}-${file}";
      patch = dir + "/${file}";
    }) (builtins.filter (f: builtins.match ".*\\.patch" f != null) (builtins.attrNames (builtins.readDir dir)));
in
{
  # Patches: { name = "..."; patch = ./patches/....patch; }
  patches = [
    # An ordinary suspend must not enter firmware sleep, which nothing wakes the phone from yet.
    {
      name = "gs201-lynx-s2idle";
      patch = ./patches/gs201-lynx-s2idle.patch;
    }
    # A panic restarts warm, or its log is gone.
    {
      name = "gs201-lynx-panic-warm";
      patch = ./patches/gs201-lynx-panic-warm.patch;
    }
  ]
  # The TPU driver, switched off in the 7a's device tree (../tpu/README.md).
  ++ directory "tpu" ./patches/tpu
  # The 7a's panel and GPU. The display nodes stay off until an overlay turns them on.
  ++ directory "display" ./patches/display
  # Firmware sleep. The driver refuses it unless its deep_tries parameter allows a try, so nothing changes by default.
  # Its register tables come from ./gen-gs201-sleep.py.
  ++ directory "sleep" ./patches/sleep
  # The 7a's Wi-Fi chip on PCIe, which has to wait for the AoC's firmware. Off until an overlay turns it on.
  ++ directory "wifi" ./patches/wifi
  # The video decoder, held behind its SysMMUs. Off until an overlay turns it on.
  ++ directory "video" ./patches/video
  # What a deep sleep takes away with the whole system up, and how it comes back: storage, pins, GPU, display and Wi-Fi's
  # link.
  ++ directory "resume" ./patches/resume
  # The charger: no false events, and an advertised limit obeyed.
  ++ directory "charging" ./patches/charging
  # The speakers start muted, until the service that protects them has run.
  ++ directory "sound" ./patches/sound
  # The three cameras. Off until an overlay turns them on.
  ++ directory "camera" ./patches/camera
  # A module that turns off the blocks nothing uses. It loads by name only.
  ++ directory "power" ./patches/power;

  # Config fragments, merged after OmaMobile's. Every option they name must survive olddefconfig (./config.nix).
  fragments = [
    ./rime.config
    ./tpu.config
  ];
}
