# rime-mobile's checks: checks.aarch64-linux.mobile-*.
{ pkgs, self }:

{
  mobile-boot = import ./boot.nix { inherit pkgs self; };
  mobile-closure = import ./closure.nix { inherit pkgs self; };
  mobile-whatsapp = import ./whatsapp.nix { inherit pkgs self; };
}
