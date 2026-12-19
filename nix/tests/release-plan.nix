# checks.release-plan: what a release publishes covers what the machines can ask for (docs/nixos/updates-and-release.md
# §3.1, §11.5, §11.6; closure.md §11). Evaluation plus one small Python run; it builds no system.
#
#   1. The catalogue: every buildable class 2 entry of nix/catalogue/catalogue.nix (kind "nix" with attrs) has a build
#      in rime-release-plan's `catalogue[]`, with a version and a store path; an entry with no attrs must say why
#      (`pending`); the plan names nothing the catalogue does not. The catalogue is read here from the data file
#      itself, not from the generator that writes the plan.
#   2. The variants: one per set of the catalogue's offered features (every set: any combination of desktops), named
#      as rimed's variant::name names them (base "plain", features sorted, joined with "-"), and each variant's system
#      carries exactly its features.
#   3. The floors: every published floor in nix/release/floors.nix is the arithmetic of its parts; every variant has
#      one; the plain system renders the same floors into /etc/rime/catalogue.json and the gate's ratio into
#      /etc/rime/update.toml.
#   4. Redistribution (R14, nix/redistributable.nix): every app whose licence (nixpkgs meta.license, read here, not
#      through redistributable.nix's rule) does not allow redistribution is device-built: the plan names its
#      derivation (build "device"), never its output, and redistributable.nix lists it with a reason; the plan's
#      non_redistributable list holds each device-built app's output and none of the published apps' outputs.
#      Mutants (passthru, must FAIL): "publish-vendor-apps" (an empty list and a rule that allows everything: the
#      vendor apps are published as built outputs) and "unlisted" (the list emptied: the rule still keeps them off the
#      cache, but nothing records why).
#   5. The legs (nix/release/legs.nix, nix-release.yml's matrix): every variant in exactly one leg, no more legs than
#      maxLegs, no leg over maxLegBytes, each leg keyed and titled by its sorted variants. The release's 48 variants
#      (the anti-cheat entry offered) are 24 twin pairs along virtualization, and the 32 with it switched off are 16.
#      Also evaluated: a budget just under the largest pair of those 32, which must split that pair and nothing else
#      (17 legs), and a budget under the largest variant alone, which must refuse to evaluate rather than build a leg
#      that does not fit.
{ pkgs, self, redistributable ? null, mutant ? null }:

let
  lib = pkgs.lib;
  release = import ../release ({ inherit pkgs self; } // lib.optionalAttrs (redistributable != null) { inherit redistributable; });
  redistReal = import ../redistributable.nix { inherit lib; };
  plainPkgs = release.variants.plain.system.pkgs;
  # Each package's licence as nixpkgs records it (meta.license, as JSON); release-plan-check.py decides from it.
  licences = p: lib.toList (p.meta.license or [ ]);
  buildableEntries = lib.filterAttrs (_: e: e.kind == "nix" && (e.attrs or [ ]) != [ ]) catalogue.entries;
  redist = {
    listed = lib.mapAttrs (_: d: d.reason) (if redistributable != null then redistributable.deviceBuilt else redistReal.deviceBuilt);
    licences = lib.mapAttrs (_: e: map (a: { attr = a; licences = licences (lib.attrByPath (lib.splitString "." a) null plainPkgs); }) e.attrs) buildableEntries;
    # What each app is when built, and as a recipe, independently of the release's own split.
    outs = lib.mapAttrs (n: _: map (o: str release.variants.plain.system.config.system.build.rimeCatalogue.passthru.apps.${n}.${o}.outPath)
      (release.variants.plain.system.config.system.build.rimeCatalogue.passthru.apps.${n}.outputs or [ "out" ])) buildableEntries;
    drvs = lib.mapAttrs (n: _: str (builtins.unsafeDiscardOutputDependency release.variants.plain.system.config.system.build.rimeCatalogue.passthru.apps.${n}.drvPath)) buildableEntries;
  };
  str = p: builtins.unsafeDiscardStringContext (toString p);
  catalogue = import ../catalogue/catalogue.nix;
  floors = import ../release/floors.nix;

  offered = lib.sort (a: b: a < b) (lib.attrNames (lib.filterAttrs (_: f: f.offered) catalogue.features));
  # Every subset, written out independently of variants.nix's own fold.
  powerset = xs: if xs == [ ] then [ [ ] ] else
    let rest = powerset (lib.tail xs); in rest ++ map (s: [ (lib.head xs) ] ++ s) rest;
  # Every one (desktops.md D3, superseded 2026-12-14: any combination of desktops). `groups` names the desktops.
  groups = lib.mapAttrs (_: f: f.group or null) catalogue.features;
  # A feature's `requires` (anticheat needs gaming): the release builds no set that lacks one.
  requires = lib.mapAttrs (_: f: f.requires or [ ]) catalogue.features;
  complete = s: lib.all (f: lib.all (r: lib.elem r s) requires.${f}) s;
  expectedVariants = map (s: lib.concatStringsSep "-" ([ "plain" ] ++ lib.sort (a: b: a < b) s))
    (lib.filter complete (powerset offered));
  desktopIds = lib.attrNames (import ../desktops);

  # withSystem: one configuration in memory at a time (variants.nix); deepSeq leaves nothing of it in the result.
  carried = lib.mapAttrs (_: v: v.withSystem (s: let c = s.config; r = {
    gaming = c.rime.gaming.enable;
    virtualization = c.rime.virtualization.enable;
    anticheat = c.rime.anticheat.enable;
  } // lib.genAttrs desktopIds (d: c.rime.desktops.${d}.enable) // {
    # A published system carries no account with a password in its configuration (rime-vm's rime/rime test
    # account is why rime-vm was never publishable).
    passwordAccounts = lib.attrNames (lib.filterAttrs (_: u: u.initialPassword != null || u.password != null
      || u.initialHashedPassword != null || u.hashedPassword != null) c.users.users);
  }; in builtins.deepSeq r r)) release.variants;

  plainEtc = release.variants.plain.system.config.environment.etc;

  # The release with the anti-cheat entry switched off (`offered = false`, the one-line switch-off), read for its
  # variant names only (no system is evaluated).
  withoutAnticheat = catalogue // {
    features = catalogue.features // { anticheat = catalogue.features.anticheat // { offered = false; }; };
  };
  namesWithoutAnticheat = lib.attrNames (import ../release/variants.nix { inherit self lib; catalogue = withoutAnticheat; });

  # 5. The legs (legs.nix is pure: names and sizes in, legs out): the release's own, the release with the anti-cheat
  # entry switched off, a budget that must split, and one that must refuse.
  legsOf = args: import ../release/legs.nix ({ inherit lib; } // args);
  unpackedOf = n: floors.floors.${n}.unpacked;
  largest = names: lib.foldl' lib.max 0 (map unpackedOf names);
  scenario = expect: names: plan: { inherit expect names; inherit (plan) legs maxLegs maxLegBytes; };
  legsInput = {
    real = scenario 24 release.matrix.names release.matrix.legs;
    without = scenario 16 namesWithoutAnticheat (legsOf { names = namesWithoutAnticheat; unpacked = unpackedOf; });
    # the largest variant's pair is largest + pairOverhead: one byte under it, only that pair is not made
    tight = scenario 17 namesWithoutAnticheat (legsOf {
      names = namesWithoutAnticheat; unpacked = unpackedOf;
      maxLegBytes = largest namesWithoutAnticheat + release.matrix.legs.pairOverhead - 1;
    });
    refusesTooBig = !(builtins.tryEval (builtins.deepSeq (legsOf {
      names = release.matrix.names; unpacked = unpackedOf; maxLegBytes = largest release.matrix.names - 1;
    }).legs true)).success;
  };

  input = pkgs.writeText "release-plan-input.json" (builtins.toJSON {
    inherit offered expectedVariants carried redist groups requires namesWithoutAnticheat;
    anticheatOffered = catalogue.features.anticheat.offered;
    # nix-release.yml's matrix is this list (the flake's legacyPackages.x86_64-linux.rime-release.names).
    matrixNames = release.matrix.names;
    legs = legsInput;
    entries = catalogue.entries;
    floors = {
      inherit (floors) ratioPermille reserve home espBytes gptBytes GB published publishedPartition;
      measured = lib.mapAttrs (_: m: { inherit (m) unpacked onDisk; })
        (floors.measured // floors.desktopMeasured // floors.anticheatMeasured);
      inherit (floors) anticheatDelta;
      base = lib.mapAttrs (_: m: { inherit (m) unpacked onDisk; }) floors.measured;
      inherit (floors) desktopDeltas;
      computed = lib.mapAttrs (_: f: { inherit (f) storeBytes diskGB partitionGB; }) floors.floors;
    };
    rendered = {
      catalogue = builtins.fromJSON (builtins.unsafeDiscardStringContext plainEtc."rime/catalogue.json".text);
    };
  });
in
pkgs.runCommand ("rime-release-plan-check" + lib.optionalString (mutant != null) "-mutant-${mutant}")
  {
    nativeBuildInputs = [ pkgs.python3 ];
    passthru.mutants = lib.optionalAttrs (mutant == null) {
      publish-vendor-apps = import ./release-plan.nix {
        inherit pkgs self;
        mutant = "publish-vendor-apps";
        redistributable = redistReal // { deviceBuilt = { }; mayPublish = _: _: _: true; };
      };
      unlisted = import ./release-plan.nix {
        inherit pkgs self;
        mutant = "unlisted";
        redistributable = redistReal // { deviceBuilt = { }; };
      };
    };
    plan = release.rime-release-plan;
    updateToml = plainEtc."rime/update.toml".source;
    inherit input;
  }
  ''
    python3 -I ${./release-plan-check.py} "$plan" "$input" "$updateToml" | tee $out
  ''
