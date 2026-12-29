# The phone's labwc. What each patch adds is off until its variable is set: ../session.nix.
{ pkgs }:

pkgs.labwc.overrideAttrs (old: {
  patches = (old.patches or [ ]) ++ [ ./late-frame.patch ./touch-speed.patch ./last-used.patch ];
})
