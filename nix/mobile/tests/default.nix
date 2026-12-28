# rime-mobile's checks: checks.aarch64-linux.mobile-*.
{ pkgs, self }:

{
  mobile-boot = import ./boot.nix { inherit pkgs self; };
  mobile-clock = import ./clock.nix { inherit pkgs; };
  mobile-watch = import ./watch.nix { inherit pkgs; };
  mobile-closure = import ./closure.nix { inherit pkgs self; };
}
