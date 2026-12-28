# rime-mobile's checks: checks.aarch64-linux.mobile-*.
{ pkgs, self }:

let
  images = import ../images { inherit pkgs; hostPkgs = pkgs; };
  kernel = import ../kernel { inherit pkgs; };
in
{
  mobile-image-boot = import ./boot-image.nix { inherit pkgs self images kernel; };
  mobile-boot = import ./boot.nix { inherit pkgs self; };
  mobile-closure = import ./closure.nix { inherit pkgs self; };
}
