# The phone's OpenGL and Vulkan drivers, and the firmware its GPU starts with. docs/nixos/android-apps.md, "Speed".
{ config, pkgs, ... }:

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

  # The GPU's clock is read-only, at 151 MHz, until the driver is given a highest rate. The 7a's goes to 848 MHz, but above
  # 572 MHz the stock system relies on protection against voltage droop that this kernel does not have.
  boot.extraModprobeConfig = "options clk_acpm gs201_gpu_max_khz=572000";
  # This kernel cannot bring the GPU back after its power is really cut. Its clock still drops when it has nothing to do.
  services.udev.extraRules = ''
    ACTION=="add|bind", SUBSYSTEM=="platform", KERNEL=="28000000.gpu", ATTR{power/control}="on"
  '';

  # The compositor picks its renderer once, when it starts. Without the GPU's render node it draws on the CPU until it is
  # restarted, so give the driver and its firmware a moment, on a kernel whose device tree has the GPU on.
  systemd.services.rime-gpu = {
    description = "Wait for the phone's GPU";
    wantedBy = [ "rime-phone.service" ];
    before = [ "rime-phone.service" ];
    after = [ "systemd-udev-trigger.service" ];
    unitConfig.ConditionPathExistsGlob = "/sys/bus/platform/devices/*.gpu";
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      # A GPU that never comes up leaves a slow phone, not a black one: rime-phone only wants this unit.
      ExecStart = "${config.systemd.package}/bin/udevadm wait --timeout=10 /dev/dri/renderD128";
    };
  };
}
