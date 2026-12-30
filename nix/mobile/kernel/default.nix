# The Pixel 7a (lynx) kernel: Image, modules and device trees from one pinned OmaMobile commit, with clang and
# nixpkgs' linuxManualConfig. `pkgs` is an aarch64-linux package set, native or cross.
#
# Layout (nixpkgs' own): $out/Image, $out/dtbs/exynos/google/gs201-lynx.dtb, $modules/lib/modules/<modDirVersion>.
# The device tree carries symbols and is not overlaid; overlays belong to the boot image builder.
#
# Called with `import`, not callPackage, for the reason nix/pkgs/kernel/default.nix gives.
{ pkgs }:

let
  inherit (pkgs) lib;
  pin = import ./pin.nix { inherit (pkgs) fetchFromGitHub fetchurl; };
  toolchain = import ./toolchain.nix { inherit (pkgs) llvmPackages_21 buildPackages; };
  configHas = line: lib.elem line (lib.splitString "\n" (builtins.readFile ./config));
  clang = toolchain.stdenv.cc.version;
  kernel = pkgs.linuxManualConfig {
    pname = "linux-rime-mobile";
    inherit (pin) version modDirVersion src;
    inherit (toolchain) stdenv extraMakeFlags;
    kernelPatches = (import ./series.nix).patches;

    # A path, so NixOS reads it at evaluation time without import-from-derivation.
    configfile = ./config;

    features = {
      efiBootStub = configHas "CONFIG_EFI_STUB=y";
      netfilterRPFilter = configHas "CONFIG_IP6_NF_MATCH_RPFILTER=m";
    };

    extraMeta = {
      branch = lib.versions.majorMinor pin.version;
      description = "Rime Mobile's kernel for the Pixel 7a (OmaMobile ${builtins.substring 0 12 pin.rev})";
      platforms = [ "aarch64-linux" ];
    };
  };
in
# A nixpkgs update must not change the compiler on the side (./toolchain.nix).
assert lib.assertMsg (configHas ''CONFIG_CC_VERSION_TEXT="clang version ${clang}"'')
  "nix/mobile/kernel/config was not made with clang ${clang}, the one ./toolchain.nix now gives";
# modules_install strips each module and then signs it. nixpkgs strips the output again afterwards, which cuts the
# signature off, because it sits past the end of the ELF file.
kernel.overrideAttrs (old: {
  stripExclude = old.stripExclude ++ [ "*.ko" ];
})
