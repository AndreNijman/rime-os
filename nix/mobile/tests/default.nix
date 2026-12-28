# rime-mobile's checks: checks.aarch64-linux.mobile-*.
{ pkgs, self }:

{
  mobile-boot = import ./boot.nix { inherit pkgs self; };
  mobile-watch = import ./watch.nix { inherit pkgs; };
  mobile-closure = import ./closure.nix { inherit pkgs self; };
}
