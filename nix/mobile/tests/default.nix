# rime-mobile's checks: checks.aarch64-linux.mobile-*. `pkgs` is the machine that runs the test, not the guest.
{ pkgs, self }:

{
  mobile-boot = import ./boot.nix { inherit pkgs self; };
  mobile-closure = import ./closure.nix { inherit pkgs self; };
}
