# rime.camera: the phone's cameras, for the camera app and through PipeWire for every other one. docs/mobile/camera.md.
{ config, lib, pkgs, ... }:

let
  libcamera = pkgs.callPackage ./libcamera.nix { };
in
{
  options.rime.camera.enable = lib.mkEnableOption "the phone's cameras in PipeWire, for browsers and video calls";

  config = lib.mkIf config.rime.camera.enable {
    # Only PipeWire itself opens the cameras; its clients link nixpkgs' build and need no rebuild.
    services.pipewire.package = pkgs.pipewire.override { inherit libcamera; };

    # `cam`, which lists the cameras and takes test frames.
    environment.systemPackages = [ libcamera ];

    # libcamera processes pictures in memory from this heap. uaccess gives it to whoever is logged in at the phone,
    # and has to be set before systemd's 73-seat-late.rules.
    services.udev.packages = [
      (pkgs.writeTextDir "lib/udev/rules.d/70-rime-camera.rules" ''
        SUBSYSTEM=="dma_heap", KERNEL=="system", TAG+="uaccess"
      '')
    ];
  };
}
