# The phone's OpenGL and Vulkan drivers, and the firmware its GPU starts with. docs/nixos/android-apps.md, "Speed".
{ pkgs, ... }:

{
  hardware.graphics = {
    enable = true;
    package = pkgs.callPackage ./mesa.nix { };
  };

  # The kernel's panthor driver loads this into the GPU and can't use it without. It is Arm's, and linux-firmware may
  # pass it on. The rest of linux-firmware is for other hardware.
  hardware.firmware = [
    (pkgs.runCommand "mali-g710-firmware" { inherit (pkgs.linux-firmware) meta; } ''
      install -Dm644 ${pkgs.linux-firmware}/lib/firmware/arm/mali/arch10.8/mali_csffw.bin \
        $out/lib/firmware/arm/mali/arch10.8/mali_csffw.bin
    '')
  ];
  # NixOS compresses for its own kernel, and a phone's boot image brings another, which may not unpack it.
  hardware.firmwareCompression = "none";
}
