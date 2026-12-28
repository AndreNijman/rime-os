# Everything Rime adds to the pinned commit, in order.
{
  # Patches: { name = "..."; patch = ./patches/....patch; }. None yet: the tree is built as OmaMobile published it.
  patches = [ ];

  # Config fragments, merged after OmaMobile's. Every option they name must survive olddefconfig (./config.nix).
  fragments = [ ./rime.config ];
}
