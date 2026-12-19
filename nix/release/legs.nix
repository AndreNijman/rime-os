# Which variants each release leg builds together (nix-release.yml's `variant` matrix; docs/nixos/updates-and-release.md
# §7 "Legs"). Pure: variant names in, legs out, no system evaluated, so the workflow's `variants` job reads it as
# cheaply as the names themselves.
#
# A leg builds a TWIN PAIR: a variant and the variant with one more feature (plain-gnome and plain-gnome-virtualization).
# The smaller twin's closure is nearly all inside the larger one's, so the second toplevel costs the leg only the
# paths that differ (its own toplevel, etc, system-path and the like), never a second copy of what the two share.
# Measured on release b109a41c6's 32 leg closures: the union of a twin pair is at most 22 MB over the larger twin along
# virtualization, at most 92 MB along any feature. Rime paths two or more variants build come from the base job
# either way (rime-nix-release shared).
#
# The rule, deterministic and declared: for each feature of `packBy` in order, every variant still alone whose twin
# with that feature exists and is still alone is paired with it, unless the pair's estimated closure is over
# `maxLegBytes` (then both wait for the next feature, and a variant no feature pairs builds alone). `packBy` is every
# feature in the order of the closure it adds (measured NAR deltas: virtualization 0.65 GB, floors.nix
# `virtualizationDelta`; GNOME 1.11, KDE 2.42 and COSMIC 2.52 GB, nix/desktops `delta`; gaming 2.19 GB, floors.nix
# plain-gaming over plain; the anti-cheat game entry, when offered, 2.69 GB measured). Pairing along the smallest one
# holds the least in all: each leg holds its pair feature's closure, every other feature is in half the legs either
# way. A feature that is not offered pairs nothing. Every variant has a virtualization twin, so 32 variants are 16
# legs and 48 (the anti-cheat entry offered; it `requires` gaming) are 24, all along virtualization; the rest of the
# list only pairs what a future `requires` leaves without one.
#
# `unpacked name`: the variant's closure NAR size estimate (floors.nix `floors.<name>.unpacked`: measured, or a
# measured base plus desktop deltas, which errs high: 19.96 GB estimated for the largest variant, 19.66 GB measured).
# A leg's estimate is its largest variant's plus `pairOverhead` (128 MB, over the 92 MB measured) for each other one.
# `maxLegBytes`: the most a leg may hold. A hosted runner has about 110 GB free once free-disk.sh ran; the largest
# variant's leg held an 18.3 GB closure and 92 GB were still free after its build (run 50420122526), so 40 GB keeps a
# leg 2x clear of the largest pair and leaves over 60 GB for the base stage, the substituter copy and the leg's own
# stage. A pair over it is not made (both variants wait for the next feature, or build alone); a variant over it on
# its own fails the evaluation, because no grouping makes it fit. `maxLegs`: the most legs a plan may need (one wave fits under
# check_workflow.py's LEGS_AT_ONCE); the workflow and checks.release-plan both refuse a plan over it.
{ lib, names, unpacked, packBy ? [ "virtualization" "gnome" "gaming" "kde" "cosmic" "anticheat" ]
, maxLegBytes ? 40000000000, pairOverhead ? 128000000, maxLegs ? 24 }:
let
  sort = lib.sort (a: b: a < b);
  featuresOf = n: lib.tail (lib.splitString "-" n);
  nameOf = fs: lib.concatStringsSep "-" ([ "plain" ] ++ sort fs);
  twin = n: f: nameOf (featuresOf n ++ [ f ]);
  bytesOf = vs: lib.foldl' lib.max 0 (map unpacked vs) + pairOverhead * (lib.length vs - 1);
  tooBig = lib.filter (n: unpacked n > maxLegBytes) names;
  pairAlong = acc: f:
    let
      lowers = lib.filter
        (n: !(lib.elem f (featuresOf n)) && lib.elem (twin n f) acc.alone && bytesOf [ n (twin n f) ] <= maxLegBytes)
        acc.alone;
      paired = lowers ++ map (n: twin n f) lowers;
    in
    {
      groups = acc.groups ++ map (n: [ n (twin n f) ]) lowers;
      alone = lib.filter (n: !(lib.elem n paired)) acc.alone;
    };
  packed =
    if tooBig != [ ] then throw "legs.nix: ${lib.concatStringsSep ", " tooBig} alone hold more than maxLegBytes (${toString maxLegBytes})"
    else lib.foldl' pairAlong { groups = [ ]; alone = sort names; } packBy;
  leg = vs: let s = sort vs; in {
    leg = lib.head s; # the leg's key: its concurrency group and artifact name
    variants = s;
    title = lib.concatStringsSep " + " s;
    bytes = bytesOf s;
  };
in
{
  inherit maxLegs maxLegBytes pairOverhead packBy;
  legs = lib.sort (a: b: a.leg < b.leg) (map leg (packed.groups ++ map (n: [ n ]) packed.alone));
}
