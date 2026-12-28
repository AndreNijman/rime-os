# Everything Rime adds to the pinned commit, in order.
{
  # Patches: { name = "..."; patch = ./patches/....patch; }
  patches = [
    # An ordinary suspend must not enter firmware sleep, which nothing wakes the phone from yet.
    {
      name = "gs201-lynx-s2idle";
      patch = ./patches/gs201-lynx-s2idle.patch;
    }
  ];

  # Config fragments, merged after OmaMobile's. Every option they name must survive olddefconfig (./config.nix).
  fragments = [ ./rime.config ];
}
