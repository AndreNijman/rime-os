# Hands the 7a's screen from the bootloader's framebuffer to its own driver, before the session starts. It only runs with
# boot images whose device tree has the display controller on (nix/mobile/images/overlays/display.dtso).
{ pkgs, ... }:

{
  # gs_decon picks the link's speed when it loads, so it must not load before the panel's commands are allowed.
  boot.blacklistedKernelModules = [ "gs_decon" ];

  systemd.services.rime-display = {
    description = "Start the phone's display driver";
    wantedBy = [ "rime-phone.service" ];
    before = [ "rime-phone.service" ];
    after = [ "local-fs.target" "systemd-modules-load.service" ];
    unitConfig.ConditionPathExists = "/sys/bus/platform/devices/1c240000.display-controller";
    path = [ pkgs.kmod pkgs.coreutils ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      TimeoutStartSec = 60;
      ExecStart = "${pkgs.runtimeShell} ${./start.sh}";
    };
    restartIfChanged = false;
  };
}
