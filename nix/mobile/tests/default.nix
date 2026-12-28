# rime-mobile's checks: checks.aarch64-linux.mobile-*.
{ pkgs, self }:

{
  mobile-boot = import ./boot.nix { inherit pkgs self; };
  mobile-closure = import ./closure.nix { inherit pkgs self; };
  mobile-web-apps = import ./web-apps.nix { inherit pkgs self; };
  mobile-android = import ./android.nix { inherit pkgs self; };
  mobile-graphics = import ./graphics.nix { inherit pkgs self; };
  mobile-roblox = import ./roblox.nix { inherit pkgs self; };
}
