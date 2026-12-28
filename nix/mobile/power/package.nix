# rime-power: reads the battery gauge and the kernel's sleep counters, and measures a mode of the phone.
{ pkgs }:

pkgs.writeShellApplication {
  name = "rime-power";
  runtimeInputs = with pkgs; [ coreutils gawk systemd ];
  text = builtins.readFile ./rime-power.sh;
}
