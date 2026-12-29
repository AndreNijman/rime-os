# rime-mobile's checks: checks.aarch64-linux.mobile-*.
{ pkgs, self }:

let
  images = import ../images { inherit pkgs; hostPkgs = pkgs; };
  kernel = import ../kernel { inherit pkgs; };
in
{
  mobile-apps = import ./apps.nix { inherit pkgs self; };
  mobile-camera = import ./camera.nix { inherit pkgs self; };
  mobile-boot = import ./boot.nix { inherit pkgs self; };
  mobile-clock = import ./clock.nix { inherit pkgs; };
  mobile-watch = import ./watch.nix { inherit pkgs; };
  mobile-bt-address = import ./bt-address.nix { inherit pkgs; system = self.nixosConfigurations.rime-mobile.config; };
  mobile-claude-code = import ./claude-code.nix { inherit pkgs self; };
  mobile-closure = import ./closure.nix { inherit pkgs self; };
  mobile-store = import ./store.nix { inherit pkgs self; };
  mobile-earbuds = import ../../tests/earbuds.nix { inherit pkgs; system = self.nixosConfigurations.rime-mobile.config; };
  mobile-image-boot = import ./boot-image.nix { inherit pkgs self images kernel; };
  mobile-charging = import ./charging.nix { inherit pkgs self; };
  mobile-last-used = import ./last-used.nix { inherit pkgs; };
  mobile-memory = import ./memory.nix { inherit pkgs; };
  mobile-web-apps = import ./web-apps.nix { inherit pkgs self; };
  mobile-android = import ./android.nix { inherit pkgs self; };
  mobile-graphics = import ./graphics.nix { inherit pkgs self; };
  mobile-roblox = import ./roblox.nix { inherit pkgs self; };
  mobile-settled = import ./settled.nix { inherit pkgs self; };
  mobile-power-rescue = import ./power-rescue.nix { inherit pkgs; };
  mobile-power-sleep = import ./power-sleep.nix { inherit pkgs; };
  mobile-power-tool = import ./power-tool.nix { inherit pkgs; };
  mobile-sound = import ./sound.nix { inherit pkgs; };
  mobile-start-guards = import ./start-guards.nix { inherit pkgs; };
  mobile-whatsapp = import ./whatsapp.nix { inherit pkgs self; };
}
