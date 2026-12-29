# The Pixel 7a's Bluetooth controller (WCN6855) comes up without an address, and the kernel keeps it from BlueZ until it
# has one. docs/nixos/mobile.md.
{ lib, pkgs, ... }:

{
  # When the controller appears, so again if the driver is bound anew. A power cycle needs nothing: the kernel gives the
  # chip the address it was told. Controllers only: a connection is a device of the same subsystem, of type `link`.
  services.udev.extraRules = ''
    ACTION=="add", SUBSYSTEM=="bluetooth", KERNEL=="hci[0-9]*", ENV{DEVTYPE}=="host", DRIVERS=="hci_uart_qca", TAG+="systemd", ENV{SYSTEMD_WANTS}+="rime-bt-address@%k.service"
  '';

  systemd.services."rime-bt-address@" = {
    description = "Bluetooth address of %i";
    before = [ "bluetooth.service" ];
    # A new version has nothing to do for a controller that has its address.
    restartIfChanged = false;
    serviceConfig = {
      Type = "oneshot";
      ExecStart = "${lib.getExe (import ./package.nix { inherit pkgs; })} %i";
      TimeoutStartSec = 60;
      StateDirectory = "rime-bt-address";
      StateDirectoryMode = "0700";
      UMask = "0077";

      # Setting the address is network administration; the device tree and the one file need no privilege of root's.
      CapabilityBoundingSet = "CAP_NET_ADMIN";
      RestrictAddressFamilies = "AF_BLUETOOTH";
      NoNewPrivileges = true;
      ProtectSystem = "strict";
      ProtectHome = true;
      PrivateTmp = true;
      PrivateDevices = true;
      ProtectKernelTunables = true;
      ProtectKernelModules = true;
      ProtectKernelLogs = true;
      ProtectControlGroups = true;
      ProtectClock = true;
      ProtectHostname = true;
      RestrictNamespaces = true;
      RestrictRealtime = true;
      RestrictSUIDSGID = true;
      LockPersonality = true;
      MemoryDenyWriteExecute = true;
      SystemCallArchitectures = "native";
      SystemCallFilter = [ "@system-service" ];
    };
  };
}
