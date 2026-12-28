# Trusty and the GSA on the Pixel 7a, started once and in order by rime-trusty.service. A service that needs them
# imports this module, and has `requires` and `after` on that unit.
{ lib, pkgs, ... }:

let
  start = import ./package.nix { inherit pkgs; } { name = "rime-trusty-start"; script = ./rime-trusty-start.sh; };
in
{
  boot.blacklistedKernelModules = [ "trusty_core" "trusty_log" "trusty_ipc" "trusty_virtio" "gsa" ];

  environment.systemPackages = [ start ];

  systemd.services.rime-trusty = {
    description = "Start the drivers of the phone's secure system";
    after = [ "local-fs.target" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      ExecStart = lib.getExe start;
      TimeoutStartSec = 60;
    };
  };
}
