# The release side (docs/nixos/updates-and-release.md, D6): the tool, its pinned cosign, the release plan the
# workflow builds from, and the local stand-in. flake.nix exposes these as packages.
# `redistributable` is nix/redistributable.nix; checks.release-plan passes altered copies to its mutants.
{ pkgs, self, redistributable ? import ../redistributable.nix { inherit (pkgs) lib; } }:
let
  lib = pkgs.lib;

  # cosign v2.5.2, as the design pins (§5.6): the release format verify.rs reads is the `.sig` tag, which v3's
  # bundle format does not write by default. Same binary the workflow installs (sigstore/cosign-installer).
  cosign = pkgs.runCommand "cosign-2.5.2"
    {
      src = pkgs.fetchurl {
        url = "https://github.com/sigstore/cosign/releases/download/v2.5.2/cosign-linux-amd64";
        hash = "sha256-vP6uBVV6nzE+5DktLzNdD/aeu/0jIBnjc2+wSZn+FzQ=";
      };
      meta.mainProgram = "cosign";
    } ''
    install -Dm755 $src $out/bin/cosign
  '';

  rime-nix-release = pkgs.stdenvNoCC.mkDerivation {
    pname = "rime-nix-release";
    version = "1";
    src = lib.fileset.toSource {
      root = ./.;
      fileset = lib.fileset.unions [ ./rime_nix_release.py ./delta/rime_delta.py ./crosscheck-rime-trust.sh ./mint-test-signing.sh ./fake_github.py ];
    };
    nativeBuildInputs = [ pkgs.makeWrapper ];
    buildInputs = [ pkgs.bash ];
    dontBuild = true;
    installPhase = ''
      runHook preInstall
      install -Dm644 rime_nix_release.py $out/lib/rime-nix-release/rime_nix_release.py
      # `deltas` pairs paths with the rules G2 measured with (docs/nixos/delta.md §3).
      install -Dm644 delta/rime_delta.py $out/lib/rime-nix-release/delta/rime_delta.py
      install -Dm755 ${../../files/scripts/next-release-id} $out/libexec/rime-nix-release/next-release-id
      install -Dm755 crosscheck-rime-trust.sh $out/bin/crosscheck-rime-trust
      install -Dm755 mint-test-signing.sh $out/bin/mint-test-signing
      # TEST stand-in for GitHub's release API (stand-in and VM tests only; production talks to api.github.com).
      install -Dm644 fake_github.py $out/lib/rime-nix-release/fake_github.py
      makeWrapper ${pkgs.python3}/bin/python3 $out/bin/fake-github --add-flags $out/lib/rime-nix-release/fake_github.py
      patchShebangs $out/libexec $out/bin
      # nix itself is NOT wrapped in: the tool drives the Nix the machine runs (CI's installer, a VM's nix.package).
      makeWrapper ${pkgs.python3}/bin/python3 $out/bin/rime-nix-release \
        --add-flags $out/lib/rime-nix-release/rime_nix_release.py \
        --prefix PATH : ${lib.makeBinPath [ pkgs.openssl pkgs.skopeo cosign pkgs.coreutils pkgs.git pkgs.zstd ]} \
        --set-default RIME_NEXT_RELEASE_ID $out/libexec/rime-nix-release/next-release-id \
        --set-default RIME_COSIGN ${cosign}/bin/cosign
      for s in crosscheck-rime-trust mint-test-signing; do
        wrapProgram $out/bin/$s --prefix PATH : ${lib.makeBinPath [ pkgs.openssl pkgs.skopeo cosign pkgs.coreutils ]} \
          --set-default RIME_COSIGN ${cosign}/bin/cosign
      done
      runHook postInstall
    '';
    meta.mainProgram = "rime-nix-release";
  };

  variants = import ./variants.nix { inherit self lib; };
  # What the release and its checks read from the variants' systems, each system evaluated once and let go (withSystem;
  # deepSeq leaves nothing of it in the result). Read through the flake, not from this import: everything that imports
  # this file then shares one walk of the 48 systems within an evaluator, some 400 s that each of them took alone.
  facts = self.legacyPackages.${pkgs.stdenv.hostPlatform.system}.rime-release.facts;
  catalogueData = import ../catalogue/catalogue.nix;
  catalogueApps = variants.plain.system.config.system.build.rimeCatalogue.passthru.apps;
  # R14 (nix/redistributable.nix): an app whose bytes the public cache may not carry is published as its derivation
  # only, and built on the machine; the exact paths that hold vendor bytes go to the plan's non_redistributable list.
  redist = redistributable;
  plainPkgs = variants.plain.system.pkgs;
  published = lib.filterAttrs (n: _: redist.mayPublish plainPkgs n catalogueData.entries.${n}) catalogueApps;
  deviceBuilt = lib.filterAttrs (n: _: !(published ? ${n})) catalogueApps;
  drvOf = p: builtins.unsafeDiscardOutputDependency p.drvPath;
  catalogueVersion = name:
    lib.getVersion (lib.attrByPath (lib.splitString "." (lib.head catalogueData.entries.${name}.attrs)) null
      variants.plain.system.pkgs);
  components = import ./components.nix { inherit lib; };
  str = p: builtins.unsafeDiscardStringContext (toString p);

  # What the publish job needs to know about the variants, as data: toplevel paths (context discarded, so building
  # the plan builds nothing), publishable, and the component paths. The workflow builds it from the checked-out
  # commit; `manifest` refuses a plan whose toplevel is not the one the build job produced.
  rime-release-plan = pkgs.writeText "rime-release-plan.json" (builtins.toJSON {
    variants = lib.mapAttrs
      (n: v: {
        toplevel = str facts.${n}.toplevel;
        inherit (v) publishable note;
        inherit (facts.${n}) components;
      })
      variants;
    # The class 2 catalogue (§3.1 `catalogue[]`): one build per buildable `nix` entry of nix/catalogue/catalogue.nix,
    # from the plain system's own package set (system.build.rimeCatalogue), so every variant's machines fetch the
    # same build. checks.release-plan fails when a buildable entry has no build here.
    catalogue = lib.mapAttrsToList (name: p: { inherit name; version = catalogueVersion name; out = str p; }) published
      ++ lib.mapAttrsToList (name: p: { inherit name; version = catalogueVersion name; out = str (drvOf p); build = "device"; })
        deviceBuilt;
    non_redistributable = lib.unique (map str (lib.concatLists
      (lib.mapAttrsToList (redist.vendorPaths plainPkgs.rime.rime-vendor-sources) deviceBuilt)));
    # The published disk floors: check-stage refuses a release whose systems have outgrown them.
    floors = (import ./floors.nix).releaseCheck;
  });

  # Building this builds every variant's toplevel; `result/<variant>` is each one.
  rime-release-toplevels = pkgs.linkFarm "rime-release-toplevels"
    (lib.mapAttrsToList (name: _: { inherit name; path = facts.${name}.toplevel; }) variants);

  # What nix-release.yml's matrix is made of (flake.nix: legacyPackages.<system>.rime-release, which CI's per-output
  # evaluation does not walk). `names` is the variant set itself: the workflow's matrix is `names` as JSON, never a
  # list written in the workflow, and checks.release-plan compares it with its own count of the feature subsets.
  # Reading `names` or `legs` evaluates no system (attrNames of variants.nix). `toplevel.<name>` is what a matrix leg
  # builds for each of its variants; `drvPaths` is every toplevel's derivation, from which the base job works out what two or more legs would
  # otherwise each build (rime-nix-release shared). `base` is the variant with no feature, which every other one
  # extends: the base job stages its Rime paths once, so a leg does not stage again, at zstd 19, what Rime's cache
  # already served unchanged (the dry run lists only what is BUILT, not what is fetched).
  matrix = {
    names = lib.attrNames variants;
    facts = lib.mapAttrs
      (_: v: v.withSystem (s:
        let
          c = s.config;
          f = {
            # With its context: rime-release-toplevels builds it.
            toplevel = "${c.system.build.toplevel}";
            components = lib.mapAttrs (_: map str) (components c s.pkgs);
            # What the system carries, for checks.release-plan.
            carried = {
              gaming = c.rime.gaming.enable;
              virtualization = c.rime.virtualization.enable;
              anticheat = c.rime.anticheat.enable;
            } // lib.genAttrs (lib.attrNames (import ../desktops)) (d: c.rime.desktops.${d}.enable) // {
              # A published system carries no account with a password in its configuration (rime-vm's rime/rime test
              # account is why rime-vm was never publishable).
              passwordAccounts = lib.attrNames (lib.filterAttrs (_: u: u.initialPassword != null || u.password != null
                || u.initialHashedPassword != null || u.hashedPassword != null) c.users.users);
            };
          };
        in
        builtins.deepSeq f f))
      variants;
    # The legs: which variants each matrix leg builds together (legs.nix). The estimates come from floors.nix; a
    # variant without one fails the evaluation, so the workflow's `variants` job, before any leg runs.
    legs = import ./legs.nix {
      inherit lib;
      names = lib.attrNames variants;
      unpacked = n: (import ./floors.nix).floors.${n}.unpacked
        or (throw "nix/release/floors.nix has no closure estimate for ${n}: legs.nix cannot size its leg");
    };
    base = variants.plain.system.config.system.build.toplevel;
    toplevel = lib.mapAttrs (_: v: v.withSystem (s: s.config.system.build.toplevel)) variants;
    drvPaths = lib.mapAttrs (_: v: v.withSystem (s: str s.config.system.build.toplevel.drvPath)) variants;
  };

  # The bridge payload's closure (docs/nixos/bridge.md "Where a payload comes from"; the workflow's payload job): a
  # moved bootc machine installs `plain` (update.toml's base, and the bridge carries no rime-feature switch), so the
  # payload is the plain toplevel's closure. Building it builds only closureInfo once that toplevel is realised.
  rime-bridge-payload-closure = pkgs.closureInfo { rootPaths = [ variants.plain.system.config.system.build.toplevel ]; };

  # Building this builds every PUBLISHED class 2 app; `result/<name>` is each one. The release job passes each to
  # `rime-nix-release closure --catalogue-out`, so the apps' closures are signed and published with the release. A
  # device-built app (R14) is linked as its derivation, which builds nothing: the release carries the recipe only.
  rime-release-catalogue = pkgs.linkFarm "rime-release-catalogue"
    (lib.mapAttrsToList (name: path: { inherit name path; }) published
      ++ lib.mapAttrsToList (name: p: { inherit name; path = drvOf p; }) deviceBuilt);

  fixtures = import ./fixtures.nix { inherit pkgs; };

  rime-release-standin = pkgs.writeShellApplication {
    name = "rime-release-standin";
    runtimeInputs = [ rime-nix-release cosign pkgs.versitygw pkgs.distribution pkgs.awscli2 pkgs.openssl
                      pkgs.skopeo pkgs.curl pkgs.coreutils pkgs.gnugrep pkgs.python3 pkgs.git ];
    text = builtins.readFile ./standin.sh;
    runtimeEnv = {
      STANDIN_PLAN = fixtures.plan;
      STANDIN_PLAIN = fixtures.plain;
      STANDIN_LUKS = fixtures.luks;
    };
  };
in
{
  inherit cosign rime-nix-release rime-release-plan rime-release-toplevels rime-release-catalogue rime-release-standin fixtures variants facts matrix rime-bridge-payload-closure;
  catalogue = { inherit published deviceBuilt; };
}
