# The toplevels a release publishes (docs/nixos/updates-and-release.md §3.1 `variants`, §11.6).
#
# Every variant is the generic installed system (`nixosConfigurations.rime`, D9: one toplevel for plain and LUKS
# machines) with a set of the catalogue's offered FEATURES on. A feature is a prebuilt system part a machine selects
# with `rime install` (steam -> gaming, qemu -> virtualization): the switch file /var/lib/rime/switch/
# rime-feature@<feature>.target.on. The update client installs the variant named by its base (`plain`, update.toml)
# plus every switched-on feature, sorted and joined with "-" (rimed/rime/src/nixos/variant.rs `name`):
#
#   plain                          no feature (A4: what an install ships unless gaming is chosen)
#   plain-gaming                   Steam, Gaming Mode, gamescope, 32-bit graphics
#   plain-virtualization           QEMU/KVM, libvirt, OVMF, swtpm, virtiofsd
#   plain-gaming-virtualization    both
#   plain-gnome, plain-gnome-kde, plain-cosmic-gaming-gnome-kde-virtualization, ...
#                                  any combination of GNOME, KDE Plasma and COSMIC on top (D3, superseded 2026-12-14:
#                                  every subset of the offered features, 2^5 = 32 variants)
#   plain-anticheat-gaming, ...    the anti-cheat game kernel entry (opt-in, docs/nixos/anticheat.md), NOT BUILT while
#                                  the catalogue does not offer it (experimental). It `requires` gaming, so offering
#                                  it adds the 16 sets with gaming: 48 variants in all
#
# checks.release-plan fails when an offered feature set has no variant here, or a variant's system does not carry
# exactly its features. The shipped profile (nix/hosts/profile.nix) turns gaming ON for rime-vm and the test
# machines, so every variant states both options with mkForce.
#
# `publishable = false` makes `rime-nix-release publish` refuse the variant unless --allow-test-variants is given.
#
# EVALUATING EVERY VARIANT: use `withSystem`, never `system`. `system` is an attribute, so once read it stays in this
# attrset for as long as the attrset is reachable: reading all 32 that way held every configuration at once (20.8 GB
# peak in one evaluator, measured 2026-12-14, against a 16 GB hosted runner). `withSystem f` evaluates the variant's
# system afresh and keeps only what `f` returns, so the evaluator frees each system after its result is forced
# (4.4 GB peak for all 32 toplevel drvPaths). `system` is for code that reads one or two variants.
# `catalogue`: the catalogue to read the offered features from; checks.release-plan passes one with a feature flipped.
{ self, lib ? self.inputs.nixpkgs.lib, catalogue ? import ../catalogue/catalogue.nix }:
let
  features = lib.sort (a: b: a < b) (lib.attrNames (lib.filterAttrs (_: f: f.offered) catalogue.features));
  base = "plain";

  # Every subset of the offered features, each sorted: any combination of desktops beside gaming and virtualization,
  # less the sets where a feature lacks a feature it `requires` (with anticheat offered: 2^6 = 64 sets, 48 built).
  requires = f: catalogue.features.${f}.requires or [ ];
  complete = set: lib.all (f: lib.all (r: lib.elem r set) (requires f)) set;
  subsets = lib.filter complete (lib.foldr (f: acc: acc ++ map (s: [ f ] ++ s) acc) [ [ ] ] features);
  desktops = lib.attrNames (import ../desktops);
  name = set: lib.concatStringsSep "-" ([ base ] ++ lib.sort (a: b: a < b) set);

  mkSystem = set:
    self.nixosConfigurations.rime.extendModules {
      modules = [
        {
          rime.gaming.enable = lib.mkForce (lib.elem "gaming" set);
          rime.virtualization.enable = lib.mkForce (lib.elem "virtualization" set);
          rime.anticheat.enable = lib.mkForce (lib.elem "anticheat" set);
          rime.desktops = lib.genAttrs desktops (d: { enable = lib.mkForce (lib.elem d set); });
          # The toplevel says which variant it is (nixos-system-rime-plain-gaming-...); the generic system sets no
          # host name, which would name every variant "unnamed".
          system.name = "rime-${name set}";
        }
      ];
    };

  variant = set: {
    system = mkSystem set;
    withSystem = f: f (mkSystem set);
    inherit features;
    selected = set;
    publishable = true;
    note = if set == [ ] then "the generic installed system" else "with ${lib.concatStringsSep " and " set}";
  };
in
lib.listToAttrs (map (set: lib.nameValuePair (name set) (variant set)) subsets)
