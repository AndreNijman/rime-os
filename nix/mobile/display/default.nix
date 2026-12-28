# Hands the 7a's screen from the bootloader's framebuffer to its own driver, before the session starts. It only runs with
# boot images whose device tree has the display controller on (nix/mobile/images/overlays/display.dtso).
{ pkgs, ... }:

{
  # gs_decon picks the link's speed when it loads, so it must not load before the panel's commands are allowed.
  boot.blacklistedKernelModules = [ "gs_decon" ];
  # With the screen off the panel sleeps too, which saves about 180 mW. A wake then takes 240 ms instead of 62 (both
  # measured on a 7a).
  boot.extraModprobeConfig = "options gs_decon screen_off=2";

  systemd.services.rime-display = {
    description = "Start the phone's display driver";
    wantedBy = [ "rime-phone.service" ];
    before = [ "rime-phone.service" ];
    after = [ "local-fs.target" "systemd-modules-load.service" ];
    unitConfig.ConditionPathExists = "/sys/bus/platform/devices/1c240000.display-controller";
    path = [ pkgs.kmod pkgs.coreutils pkgs.systemd ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      TimeoutStartSec = 60;
      ExecStart = "${pkgs.runtimeShell} ${./start.sh}";
    };
    restartIfChanged = false;
  };

  # udev starts this as soon as the panel is there, when its driver still refuses every command. start.sh starts it again
  # once commands are allowed. At shutdown it saves the level as usual.
  systemd.services."systemd-backlight@backlight:1c2c0000.dsi.0" = {
    overrideStrategy = "asDropin";
    unitConfig.ConditionPathExists = "/run/rime/panel-commands";
  };
}
