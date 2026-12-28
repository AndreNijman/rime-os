# rime-mobile's checks: checks.aarch64-linux.mobile-*.
{ pkgs, self }:

{
  mobile-boot = import ./boot.nix { inherit pkgs self; };
  mobile-calendar = import ./calendar.nix { inherit pkgs; };
  mobile-clock = import ./clock.nix { inherit pkgs; };
  mobile-watch = import ./watch.nix { inherit pkgs; };
  mobile-closure = import ./closure.nix { inherit pkgs self; };
  mobile-web-apps = import ./web-apps.nix { inherit pkgs self; };
  mobile-android = import ./android.nix { inherit pkgs self; };
  mobile-graphics = import ./graphics.nix { inherit pkgs self; };
  mobile-roblox = import ./roblox.nix { inherit pkgs self; };
  mobile-settled = import ./settled.nix { inherit pkgs self; };
  mobile-power-rescue = import ./power-rescue.nix { inherit pkgs; };
  mobile-power-sleep = import ./power-sleep.nix { inherit pkgs; };
  mobile-power-tool = import ./power-tool.nix { inherit pkgs; };
  mobile-whatsapp = import ./whatsapp.nix { inherit pkgs self; };
}
