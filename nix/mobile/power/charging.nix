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
  # The charger's driver sends an event when power comes, so nothing has to poll. It also sends several a second while the
  # phone takes all that the port gives, so only the step from no power to power counts: udev keeps the last state.
  services.udev.extraRules = ''
    SUBSYSTEM=="power_supply", KERNEL=="max77759-charger", IMPORT{db}="RIME_CABLE_WAS"
    SUBSYSTEM=="power_supply", KERNEL=="max77759-charger", ENV{POWER_SUPPLY_ONLINE}=="1", ENV{RIME_CABLE_WAS}!="1", RUN+="${pkgs.systemd}/bin/systemctl --no-block start rime-usb-data.service"
    SUBSYSTEM=="power_supply", KERNEL=="max77759-charger", ENV{POWER_SUPPLY_ONLINE}=="?*", ENV{RIME_CABLE_WAS}="$env{POWER_SUPPLY_ONLINE}"
  '';
  # A cable that left and came back during sleep looks like no change at all.
  powerManagement.resumeCommands = "${pkgs.systemd}/bin/systemctl --no-block start rime-usb-data.service";
  systemd.services.rime-usb-data = {
    description = "Connect the USB data lines";
    serviceConfig = {
      # Not oneshot: that counts as starting for as long as the script's slow checks take, and the whole system with it.
      # A second start while it runs still does nothing.
      Type = "exec";
      ExecStart = lib.getExe usb-data;
    };
    # A limit would miss a replug. Each start lasts half a minute, so they can't pile up.
    startLimitIntervalSec = 0;
  };
}
