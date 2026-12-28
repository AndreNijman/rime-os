# rime-bt-address: the Bluetooth controller's address, the same at every start.
{ pkgs, bluez ? pkgs.bluez }:

pkgs.writeShellApplication {
  name = "rime-bt-address";
  runtimeInputs = [ pkgs.coreutils bluez ];
  text = builtins.readFile ./rime-bt-address.sh;
}
