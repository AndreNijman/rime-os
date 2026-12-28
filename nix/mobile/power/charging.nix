# Charging and the USB port of the Google Tensor phones, whose MAX77759 chip does both.
{ lib, pkgs, ... }:

let
  usb-data = pkgs.writeShellApplication {
    name = "rime-usb-data";
    runtimeInputs = [ pkgs.coreutils pkgs.i2c-tools ];
    text = builtins.readFile ./usb-data.sh;
  };
in
{
  # The charger's driver turns charging off when it loads, and on again only when a Type-C driver reports a source. That
  # driver stays out (below), so charging has to be told to stay on: at 500 mA, what any USB port gives, and only
  # between 0 and 55 degrees C, with less current near either end. The guard reads the battery's gauge, so that loads
  # first.
  boot.extraModprobeConfig = ''
    options max77759_charger default_ilim_ua=500000 temp_guard=1
    softdep max77759_charger pre: max17042_battery
  '';

  # tcpci_maxim takes the port over from the setup that the USB link runs on. gpio_max77759 switches the 5 V output,
  # which nothing here uses.
  boot.blacklistedKernelModules = [ "tcpci_maxim" "gpio_max77759" ];

  # The chip cuts the USB data lines when the cable leaves, and without its Type-C driver nothing connects them again.
  # The charger's driver sends an event when power comes or goes, so nothing has to poll.
  services.udev.extraRules = ''
    SUBSYSTEM=="power_supply", KERNEL=="max77759-charger", ATTR{online}=="1", RUN+="${pkgs.systemd}/bin/systemctl --no-block start rime-usb-data.service"
  '';
  systemd.services.rime-usb-data = {
    description = "Connect the USB data lines";
    serviceConfig = {
      Type = "oneshot";
      ExecStart = lib.getExe usb-data;
    };
    # Several events come with one plug.
    startLimitIntervalSec = 0;
  };
}
