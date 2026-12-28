# rime-mobile's checks: checks.aarch64-linux.mobile-*.
{ pkgs, self }:

{
  mobile-boot = import ./boot.nix { inherit pkgs self; };
  mobile-closure = import ./closure.nix { inherit pkgs self; };
  mobile-earbuds = import ./earbuds.nix { inherit pkgs self; };
  mobile-power-rescue = import ./power-rescue.nix { inherit pkgs; };
  mobile-power-sleep = import ./power-sleep.nix { inherit pkgs; };
  mobile-power-tool = import ./power-tool.nix { inherit pkgs; };
}
