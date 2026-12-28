# Everything Rime adds to the pinned commit, in order.
{
  # Patches: { name = "..."; patch = ./patches/....patch; }
  patches = [
    # An ordinary suspend must not enter firmware sleep, which nothing wakes the phone from yet.
    {
      name = "gs201-lynx-s2idle";
      patch = ./patches/gs201-lynx-s2idle.patch;
    }
    # The 7a's panel and GPU. The display nodes stay off until an overlay turns them on.
    {
      name = "lynx-display-binding";
      patch = ./patches/lynx-display-binding.patch;
    }
    {
      name = "lynx-display-panel";
      patch = ./patches/lynx-display-panel.patch;
    }
    {
      name = "lynx-display-decon";
      patch = ./patches/lynx-display-decon.patch;
    }
    {
      name = "lynx-display-board";
      patch = ./patches/lynx-display-board.patch;
    }
    {
      name = "lynx-gpu";
      patch = ./patches/lynx-gpu.patch;
    }
    {
      name = "lynx-display-panel-cold-start";
      patch = ./patches/lynx-display-panel-cold-start.patch;
    }
    {
      name = "lynx-display-90hz";
      patch = ./patches/lynx-display-90hz.patch;
    }
  ];

  # Config fragments, merged after OmaMobile's. Every option they name must survive olddefconfig (./config.nix).
  fragments = [ ./rime.config ];
}
