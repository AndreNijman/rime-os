# Generates the phone kernel's .config the way OmaMobile does (arm64 defconfig, then its fragment), with ./series.nix's
# fragments merged last. The kernel is built from the COMMITTED copy of the output (./config), so a change shows in
# review and NixOS can read it at evaluation time. `mobile-kernel-config-fresh` fails while ./config is stale.
#
# A fragment line that names an option this tree lacks is dropped by olddefconfig without an error. Here that is an
# error, unless the option is in `expectedDrops`.
{
  lib,
  llvmPackages,
  buildPackages,
  path,
  fetchFromGitHub,
  fetchurl,
  writeText,
  bison,
  flex,
  perl,
  bc,
  openssl,
  elfutils,
  python3Minimal,
  pahole,
}:

let
  pin = import ./pin.nix { inherit fetchFromGitHub fetchurl; };
  series = import ./series.nix;
  toolchain = import ./toolchain.nix { inherit llvmPackages buildPackages; };
  commonMakeFlags = import (path + "/pkgs/os-specific/linux/kernel/common-flags.nix") {
    inherit lib buildPackages;
    inherit (toolchain) stdenv extraMakeFlags;
  };
  # Options in OmaMobile's fragment that the pinned tree cannot give. The check also fails when one of these is set
  # after all, so the list cannot go stale.
  expectedDrops = [
    # The panel drivers of the 7a (S6E3FC5) and the 9 Pro are not on OmaMobile's branch yet. Until the 7a's is, the
    # display is the framebuffer the bootloader leaves running (simpledrm).
    "CONFIG_DRM_PANEL_SAMSUNG_S6E3FC5"
    "CONFIG_DRM_PANEL_GOOGLE_CM4"
    # Excluded by DRM_SIMPLEDRM=y, which drives the same framebuffer.
    "CONFIG_FB_SIMPLE"
  ];
  releaseFragment = writeText "release.config" ''
    CONFIG_LOCALVERSION="${pin.localVersion}"
  '';
in
toolchain.stdenv.mkDerivation {
  pname = "rime-mobile-kernel-config";
  inherit (pin) version src;
  patches = map (p: p.patch) series.patches;

  depsBuildBuild = [ buildPackages.stdenv.cc ];
  nativeBuildInputs = [
    bison
    flex
    perl
    bc
    openssl
    elfutils
    python3Minimal
    pahole
  ];

  __structuredAttrs = true;
  makeFlags = commonMakeFlags;

  postPatch = ''
    patchShebangs scripts
  '';

  configurePhase = ''
    runHook preConfigure
    make "''${makeFlags[@]}" defconfig
    scripts/kconfig/merge_config.sh -m .config ${pin.upstreamFragment} ${lib.concatMapStringsSep " " (f: "${f}") series.fragments} ${releaseFragment}
    make "''${makeFlags[@]}" olddefconfig
    runHook postConfigure
  '';

  buildPhase = ''
    runHook preBuild
    python3 -I ${./check-config.py} .config \
      --drops ${writeText "expected-drops" (lib.concatLines expectedDrops)} \
      ${pin.upstreamFragment} ${lib.concatMapStringsSep " " (f: "${f}") series.fragments} ${releaseFragment}
    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    install -m 0644 .config $out
    runHook postInstall
  '';

  passthru = { inherit pin; };
}
