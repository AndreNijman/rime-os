# The NVIDIA userspace of the anti-cheat entry: nixpkgs' NVIDIA driver build at the version of Universal Blue's
# kmod-nvidia (./pin.nix nvidia.driverVersion), with that signed kmod as its `open` kernel module. The kernel module
# and the userspace must be the same release (the driver refuses a mismatch, "API mismatch"); the default entry keeps
# Rime's own pin (nix/pkgs/kernel/packages.nix, the same release today). The userspace is not signed and is built by Nix as usual;
# only the module is the vendor's. checks.anticheat-artifacts asserts version(userspace) == version(kmod).
#
# Hashes: prefetched 2026-12-18 (nix store prefetch-file / nix flake prefetch github:NVIDIA/<repo>/620.85.02).
# openSha256 is the open-gpu-kernel-modules source at that tag. It is never fetched here (the `open` module is
# replaced) but it keeps nixpkgs' licence gate and firmware extraction in their open-module shape.
{
  pkgs,
  pin,
  nvidiaKmod,
}:

let
  inherit (pkgs) lib;
  driver = pkgs.linuxPackages.nvidiaPackages.mkDriver {
    version = "620.85.02";
    sha256_64bit = "sha256-fk2KHmkMo9S5vVZQ0ZRQuGTvlw600Kizp038uEOV5TQ=";
    openSha256 = "sha256-pMAfJikevW482raBJdRBfqMwP9tJemA2znTVJRumPCo=";
    settingsSha256 = "sha256-FNI2CPrH4Bwde4lHH4jiR8veuZLkz9mzJqnYfRRkMws=";
    persistencedSha256 = "sha256-VpnStvOPKS7teaUY3enObBuDSaS4F1p71ZyXBV8T8as=";
  };
in
assert lib.assertMsg (driver.version == pin.nvidia.driverVersion)
  "anticheat NVIDIA userspace ${driver.version} != the vendor kmod's ${pin.nvidia.driverVersion}";
driver.overrideAttrs (old: {
  passthru = old.passthru // {
    open = nvidiaKmod;
  };
})
