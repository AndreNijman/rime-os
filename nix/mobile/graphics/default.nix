# The phone's OpenGL and Vulkan drivers. docs/nixos/android-apps.md, "Speed".
{ pkgs, ... }:

{
  hardware.graphics = {
    enable = true;
    package = pkgs.callPackage ./mesa.nix { };
  };
}
