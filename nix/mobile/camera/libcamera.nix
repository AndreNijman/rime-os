# libcamera for the Pixel 7a: nixpkgs' version with OmaMobile's patches (LGPL, pinned by commit), which teach it the
# phone's camera receiver, focus, noise reduction and picture tuning on the GPU, and ours for the 7a's sensors.
# Only the camera app uses it. PipeWire and everything else keep nixpkgs' build.
{
  lib,
  fetchFromGitHub,
  libcamera,
}:

let
  omamobile = fetchFromGitHub {
    owner = "omamobile";
    repo = "omamobile";
    rev = "076dd8cf4b34422b65f761f1c19601bff4c16c7d";
    sparseCheckout = [ "packages/libcamera" ];
    hash = "sha256-d0J/mMaBsfYlh1RSXpe8YctZfD9jSGpXOrBIDKQY3Q0=";
  };
in
libcamera.overrideAttrs (old: {
  pname = "libcamera-pixel-7a";

  # The patches are for exactly this version: a new one in nixpkgs must fail here and not in the middle of a patch.
  patches =
    assert lib.assertMsg (old.version == "0.7.2") "nix/mobile/camera: OmaMobile's patches are for libcamera 0.7.2, not ${old.version}";
    old.patches or [ ];

  prePatch = (old.prePatch or "") + ''
    for patch in ${omamobile}/packages/libcamera/0*.patch ${./pixel-7a-sensors.patch}; do
      patch -Np1 --fuzz=0 < "$patch"
    done
  '';

  # This phone needs one pipeline and one image processing module.
  mesonFlags = old.mesonFlags ++ [
    (lib.mesonOption "pipelines" "simple")
    (lib.mesonOption "ipas" "simple")
  ];
})
