# rime.roblox: Roblox from the user's own copy of its Android app. docs/nixos/roblox.md.
{ config, lib, pkgs, ... }:

{
  options.rime.roblox.enable = lib.mkEnableOption "Roblox, from the user's own copy of its Android app";

  config = lib.mkIf config.rime.roblox.enable {
    environment.systemPackages = [ (pkgs.callPackage ./package.nix { }) ];
  };
}
