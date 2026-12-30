# linuxPackages for Rime's kernel: nixpkgs' linuxPackagesFor, plus Rime's out-of-tree module pins.
#
#   nvidia   nixpkgs nvidiaPackages.production = 620.85.02 at the flake's nixpkgs pin, the same release the anti-cheat
#            entry runs (new_feature is still 615.78.08). Open kernel modules (Turing+), see nix/modules/kernel.nix.
#   msi-ec   BeardOverflow commit 92102fc1 (2026-12-15) by its tarball sha256; nixpkgs carries 2026-08-02. Installed under
#            updates/ so it wins over the in-tree msi-ec (battery hook only, no Cooler Boost/fan mode).
#   xone, xpadneo  nixpkgs' (xone 0.5.8 dlundqvist, xpadneo 0.10.5).
#
# Used two ways: `rimeKernelPackagesFor kernel` for checks, and as a kernelPackages extension in the NixOS module
# (where boot.kernelPackages has already applied NixOS's own kernel.override).
{ lib, fetchurl }:

let
  msiEcCommit = "92102fc149707bc918cd9935eb80aca65c8310d6";
  msiEcSha256 = "a3e748c60c10d849f2077e472def2292d3fe78777462491b95fa3515821469a0";
  nvidiaVersion = "620.85.02";

  extension = self: super: {
    msi-ec = super.msi-ec.overrideAttrs (old: {
      version = "0-unstable-rime-${lib.substring 0 8 msiEcCommit}";
      src = fetchurl {
        url = "https://github.com/BeardOverflow/msi-ec/archive/${msiEcCommit}.tar.gz";
        sha256 = msiEcSha256;
        name = "msi-ec-${msiEcCommit}.tar.gz";
      };
      makeFlags = (old.makeFlags or [ ]) ++ [ "INSTALL_MOD_DIR=updates" ];
      # Its Makefile starts `_SRC := $(if $(src),$(src),.)` (for akmod). stdenv exports $src = the
      # tarball, so make would include <tarball>/Makefile.vars. Unset it for the build and install phases.
      preBuild = (old.preBuild or "") + ''
        unset src
      '';
    });

    # The driver Rime pins, by version: a nixpkgs bump that moves production off this version fails evaluation
    # here instead of silently changing the NVIDIA driver.
    rimeNvidia =
      let
        p = self.nvidiaPackages.production;
      in
      assert lib.assertMsg (p.version == nvidiaVersion)
        "Rime pins NVIDIA ${nvidiaVersion}; this nixpkgs has production = ${p.version}. Pin it with nvidiaPackages.mkDriver or move the pin deliberately.";
      p;
  };
in
{
  inherit extension nvidiaVersion msiEcCommit;
}
