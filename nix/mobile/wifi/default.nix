# The Pixel 7a's Wi-Fi. Goes together with the "wifi" device tree overlay (nix/mobile/images/overlays/wifi.dtso):
# without this module the overlay lets udev load secure-world drivers in any order, and without the overlay this does
# nothing.
{ lib, pkgs, ... }:

let
  start = import ../secure-world/package.nix { inherit pkgs; } { name = "rime-wifi-start"; script = ./rime-wifi-start.sh; };
  mac = pkgs.writeShellApplication {
    name = "rime-wifi-mac";
    runtimeInputs = [ pkgs.coreutils pkgs.iproute2 ];
    text = builtins.readFile ./rime-wifi-mac.sh;
  };
in
{
  imports = [ ../secure-world ];

  # Only rime-wifi-start loads these, in its order.
  boot.blacklistedKernelModules = [
    "gs201_aoc_sysmmu" "gs201_aoc_boot" "gs201_aoc_rails" "mailbox_wc"
    "aoc_core" "aoc_channel_dev" "aoc_char_dev" "aoc_alsa_dev" "aoc_alsa_dev_util"
    "pcie_gs201"
  ];

  environment.systemPackages = [ start ];

  systemd.services.rime-wifi = {
    description = "Start Wi-Fi";
    wantedBy = [ "multi-user.target" ];
    requires = [ "rime-trusty.service" ];
    after = [ "local-fs.target" "rime-trusty.service" ];
    unitConfig.ConditionPathExists = "/sys/bus/platform/devices/14520000.pcie";
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      # Not in the middle of a sleep: half of this chain has never been through one.
      ExecStart = "${pkgs.systemd}/bin/systemd-inhibit --what=sleep:idle --who=rime --why=\"Wi-Fi is starting\" ${lib.getExe start}";
      TimeoutStartSec = 90;
    };
  };

  # Runs before NetworkManager hears of the interface.
  services.udev.extraRules = ''
    ACTION=="add", SUBSYSTEM=="net", DRIVERS=="ath11k_pci", RUN+="${lib.getExe mac} $name"
  '';
}
