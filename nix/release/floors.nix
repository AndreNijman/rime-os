# The disk floors (A11, docs/nixos/closure.md §6, §9-§11) and the on-disk estimate the update gate counts with
# (docs/nixos/updates-and-release.md §11.5), in ONE place. Pure data and integer arithmetic, no pkgs.
#
# Read by:
#   nix/modules/update.nix              `on_disk_ratio` -> /etc/rime/update.toml (the free-space gate of rime update)
#   nix/modules/packages-catalogue.nix  `floors` -> /etc/rime/catalogue.json (`rime install steam` refuses below the
#                                       floor of the system it would select)
#   nix/tests/release-plan.nix          checks.release-plan: the arithmetic below, and every published number
#   nix/installer/choices.nix           the installer's disk floors: `floors.<variant>.diskGB` for a whole disk,
#                                       `.partitionGB` for an existing partition (plain, and plain-gaming when gaming
#                                       is chosen), stamped into the ISO as nixos-choices.json and read by
#                                       installer/rime-install-nixos.sh (checks.installer-choices)
#   nix/desktops/default.nix            each desktop's measured `delta` (read here: desktopMeasured)
#
# Decision (2026-11-02, wave 3 "updates"): the gate counts ON-DISK bytes on a store mounted compress-force=zstd, as
# the unpacked NAR size times `ratioPermille`/1000 (rounded up), plus the 1 GB reserve. The ratio is the largest
# measured (plain 0.524 in closure.md §10; 0.520, 0.500, 0.502 and 0.486 for the four variants in §12) plus a margin,
# so the estimate errs high. Any other store filesystem counts the unpacked size (ratio 1); on ext4 a closure really
# takes 3.6-4.5 % more than its NAR size (§12), about 0.48 GB for every variant, which the 1 GB reserve absorbs
# (checks.update-floors holds the gate to that).
#
# A floor is what the disk must hold for the gate to accept one mass rebuild (every path new, the D6 §11.3 worst
# case) beside the installed system: partitions + the installed system on disk + the gate's need for a whole second
# closure + 1 GB for home and logs. `storeBytes` is the part on the root filesystem (what `rime install` compares
# with the size of the filesystem holding /nix); `diskGB` adds the installer's partitions and rounds up to a GB;
# `partitionGB` is `storeBytes` rounded up to a GB (the root partition when the ESP is not counted).
let
  GB = 1000000000;
  ceilDiv = a: b: (a + b - 1) / b;

  # closure.md §12 (wave 4 "updates2", 2026-11-03): all four release variant toplevels (`.#rime-release-toplevels` at
  # this tree) installed in a VM by checks.update-floors.measure (nixos-install --system, the installer's copy and
  # profile step) onto btrfs mounted compress-force=zstd:3; `onDisk` is `df` used after `nix store optimise` (a running
  # Rime optimises every path it adds: base.nix auto-optimise-store), `unpacked` the closure's NAR size from the
  # installed store's own database. checks.update-floors fails when a figure here is more than 3 % from what the VM
  # measures, so a release whose closure moves must be re-measured here.
  #
  # Before this, the two virtualization systems were ESTIMATED (plain's measurement + the NAR delta at the gate's
  # ratio); measured, they are smaller on disk than estimated (plain-virtualization 5,564,084,224 B against
  # 5,800,374,254 B), and their published floors drop by 1 GB. Decision: publish the measurement.
  # Re-measured 2026-11-13 (fedora-parity: the shell and developer tools bootc ships, +630 MB unpacked): all four within
  # 3 % again; plain keeps its published floors; plain-gaming's disk floor (18.006 GB needed), the virtualization and
  # desktop floors rise by 1 GB where the new figure needs it.
  # `virtualizationDelta` stays as a record: the measured NAR delta of plain-virtualization over plain (unchanged).
  virtualizationDelta = 650429872;
  measured = {
    plain = { unpacked = 11059897872; onDisk = 5679607808; estimated = false; };
    plain-gaming = { unpacked = 13254832552; onDisk = 6566043648; estimated = false; };
    plain-virtualization = { unpacked = 11710327800; onDisk = 5813190656; estimated = false; };
    plain-gaming-virtualization = { unpacked = 13905262472; onDisk = 6701510656; estimated = false; };
  };

  # Desktops (docs/nixos/desktops.md §9, D14): every combination of desktops on each base above, ESTIMATED like
  # virtualization: the desktops' measured closure NAR deltas (nix/desktops `delta`, 2026-11-03: the same on plain and
  # on plain-gaming to 0.07 MB) added to the base, their on-disk part at the gate's ratio. Two or three desktops add
  # the SUM of their deltas, an upper bound: they share little (GNOME and KDE: 15 paths, 0.20 GB), and plain with all
  # three measured +5.829 GB against the sum's 6.055 GB (desktops.md §3.3). Kept apart from `measured`, so a new base
  # measurement carries every desktop floor with it.
  desktopDeltas = builtins.mapAttrs (_: d: d.delta) (import ../desktops);
  featuresOf = name: builtins.filter (f: builtins.isString f && f != "plain") (builtins.split "-" name);
  variantName = set: builtins.concatStringsSep "-" ([ "plain" ] ++ builtins.sort builtins.lessThan set);
  withDesktop = m: delta: {
    unpacked = m.unpacked + delta;
    onDisk = m.onDisk + onDiskEstimate delta;
    estimated = true;
  };
  # Every non-empty set of desktops, as lists of ids.
  desktopSets = builtins.filter (s: s != [ ]) (builtins.foldl'
    (acc: d: acc ++ map (s: s ++ [ d ]) acc) [ [ ] ] (builtins.attrNames desktopDeltas));
  sumDeltas = set: builtins.foldl' (a: d: a + desktopDeltas.${d}) 0 set;
  desktopMeasured = builtins.listToAttrs (builtins.concatLists (builtins.attrValues (builtins.mapAttrs (base: m:
    map (set: {
      name = variantName (featuresOf base ++ set);
      value = withDesktop m (sumDeltas set);
    }) desktopSets) measured)));

  # The anti-cheat game kernel entry (opt-in, docs/nixos/anticheat.md "Size"), ESTIMATED like the desktops: every
  # variant with gaming plus the measured closure NAR delta of plain-anticheat-gaming over plain-gaming (Universal
  # Blue's kernel and modules, the NVIDIA userspace at the signed kmod's release with its 32-bit half and firmware, the
  # game entry's initrd and toplevel), its on-disk part at the gate's ratio. A machine that has not opted in runs a
  # variant without it, whose floor is the one above, unchanged.
  anticheatDelta = 2692465064;
  anticheatMeasured = builtins.listToAttrs (map (name: {
    name = variantName (featuresOf name ++ [ "anticheat" ]);
    value = withDesktop (measured // desktopMeasured).${name} anticheatDelta;
  }) (builtins.filter (n: builtins.elem "gaming" (featuresOf n)) (builtins.attrNames (measured // desktopMeasured))));

  ratioPermille = 550;
  reserve = GB; # the gate's reserve (§11.5)
  home = GB; # home, logs, /var: the same allowance bootc's 12 GB figure carries (closure.md §6)

  # installer/rime-install-nixos.sh: NIXOS_ESP_MIB=2048, and sgdisk's 1 MiB start alignment plus the backup GPT.
  espBytes = 2048 * 1024 * 1024;
  gptBytes = 2 * 1024 * 1024;

  onDiskEstimate = unpacked: ceilDiv (unpacked * ratioPermille) 1000;

  floor = m: rec {
    # The closure's NAR size (measured, or estimated as above): what a release leg holds (legs.nix).
    inherit (m) unpacked;
    storeBytes = m.onDisk + onDiskEstimate m.unpacked + reserve + home;
    diskBytes = storeBytes + espBytes + gptBytes;
    diskGB = ceilDiv diskBytes GB;
    # The root partition alone (the installer's "into a partition" mode, where the ESP already exists): the
    # "14 GB plain, 16 GB gaming" of the D5 handover is this figure.
    partitionGB = ceilDiv storeBytes GB;
  };
in
{
  inherit GB measured ratioPermille reserve home espBytes gptBytes onDiskEstimate virtualizationDelta;
  inherit desktopDeltas desktopMeasured anticheatDelta anticheatMeasured;
  ratio = ratioPermille / 1000.0;
  # Per release variant (nix/release/variants.nix names). A variant with no floor of its own (one not measured yet)
  # takes the largest floor of the variants whose features it contains: rimed (variant::floor_for) does that.
  floors = builtins.mapAttrs (_: floor) (measured // desktopMeasured // anticheatMeasured);
  # The published figures, stated as numbers so a change to a measurement shows up as a failing check
  # (checks.release-plan recomputes them), not as a silent new floor.
  published = {
    plain = 16;
    plain-gaming = 19;
    plain-virtualization = 17;
    plain-gaming-virtualization = 19;
    # desktops.md §9
    plain-gnome = 18;
    plain-kde = 19;
    plain-cosmic = 19;
    plain-gaming-gnome = 20;
    plain-gaming-kde = 21;
    plain-cosmic-gaming = 21;
    plain-gnome-virtualization = 18;
    plain-kde-virtualization = 20;
    plain-cosmic-virtualization = 20;
    plain-gaming-gnome-virtualization = 20;
    plain-gaming-kde-virtualization = 22;
    plain-cosmic-gaming-virtualization = 22;
    # Two or three desktops (the sum of their deltas, above)
    plain-gnome-kde = 20;
    plain-cosmic-gnome = 20;
    plain-cosmic-kde = 22;
    plain-cosmic-gnome-kde = 23;
    plain-gaming-gnome-kde = 22;
    plain-cosmic-gaming-gnome = 22;
    plain-cosmic-gaming-kde = 24;
    plain-cosmic-gaming-gnome-kde = 25;
    plain-gnome-kde-virtualization = 21;
    plain-cosmic-gnome-virtualization = 21;
    plain-cosmic-kde-virtualization = 22;
    plain-cosmic-gnome-kde-virtualization = 24;
    plain-gaming-gnome-kde-virtualization = 23;
    plain-cosmic-gaming-gnome-virtualization = 23;
    plain-cosmic-gaming-kde-virtualization = 24;
    plain-cosmic-gaming-gnome-kde-virtualization = 26;
    # The anti-cheat game kernel entry, opt-in (anticheatMeasured, above)
    plain-anticheat-cosmic-gaming = 24;
    plain-anticheat-cosmic-gaming-gnome = 25;
    plain-anticheat-cosmic-gaming-gnome-kde = 28;
    plain-anticheat-cosmic-gaming-gnome-kde-virtualization = 29;
    plain-anticheat-cosmic-gaming-gnome-virtualization = 26;
    plain-anticheat-cosmic-gaming-kde = 27;
    plain-anticheat-cosmic-gaming-kde-virtualization = 27;
    plain-anticheat-cosmic-gaming-virtualization = 25;
    plain-anticheat-gaming = 21;
    plain-anticheat-gaming-gnome = 23;
    plain-anticheat-gaming-gnome-kde = 25;
    plain-anticheat-gaming-gnome-kde-virtualization = 26;
    plain-anticheat-gaming-gnome-virtualization = 23;
    plain-anticheat-gaming-kde = 24;
    plain-anticheat-gaming-kde-virtualization = 25;
    plain-anticheat-gaming-virtualization = 22;
  };
  publishedPartition = {
    plain = 14;
    plain-gaming = 16;
    plain-virtualization = 15;
    plain-gaming-virtualization = 17;
    plain-gnome = 15;
    plain-kde = 17;
    plain-cosmic = 17;
    plain-gaming-gnome = 18;
    plain-gaming-kde = 19;
    plain-cosmic-gaming = 19;
    plain-gnome-virtualization = 16;
    plain-kde-virtualization = 17;
    plain-cosmic-virtualization = 18;
    plain-gaming-gnome-virtualization = 18;
    plain-gaming-kde-virtualization = 20;
    plain-cosmic-gaming-virtualization = 20;
    plain-gnome-kde = 18;
    plain-cosmic-gnome = 18;
    plain-cosmic-kde = 20;
    plain-cosmic-gnome-kde = 21;
    plain-gaming-gnome-kde = 20;
    plain-cosmic-gaming-gnome = 20;
    plain-cosmic-gaming-kde = 22;
    plain-cosmic-gaming-gnome-kde = 23;
    plain-gnome-kde-virtualization = 19;
    plain-cosmic-gnome-virtualization = 19;
    plain-cosmic-kde-virtualization = 20;
    plain-cosmic-gnome-kde-virtualization = 21;
    plain-gaming-gnome-kde-virtualization = 21;
    plain-cosmic-gaming-gnome-virtualization = 21;
    plain-cosmic-gaming-kde-virtualization = 22;
    plain-cosmic-gaming-gnome-kde-virtualization = 24;
    plain-anticheat-cosmic-gaming = 22;
    plain-anticheat-cosmic-gaming-gnome = 23;
    plain-anticheat-cosmic-gaming-gnome-kde = 26;
    plain-anticheat-cosmic-gaming-gnome-kde-virtualization = 26;
    plain-anticheat-cosmic-gaming-gnome-virtualization = 24;
    plain-anticheat-cosmic-gaming-kde = 25;
    plain-anticheat-cosmic-gaming-kde-virtualization = 25;
    plain-anticheat-cosmic-gaming-virtualization = 23;
    plain-anticheat-gaming = 19;
    plain-anticheat-gaming-gnome = 21;
    plain-anticheat-gaming-gnome-kde = 23;
    plain-anticheat-gaming-gnome-kde-virtualization = 24;
    plain-anticheat-gaming-gnome-virtualization = 21;
    plain-anticheat-gaming-kde = 22;
    plain-anticheat-gaming-kde-virtualization = 22;
    plain-anticheat-gaming-virtualization = 20;
  };
}
