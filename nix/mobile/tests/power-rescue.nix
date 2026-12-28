# mobile-power-rescue: the first firmware sleep's script refuses what it should and always leaves a way back.
{ pkgs }:

pkgs.runCommand "rime-mobile-power-rescue" { nativeBuildInputs = [ pkgs.busybox pkgs.shellcheck ]; } ''
  shellcheck -s sh ${../power/rescue-sleep.sh}
  SCRIPT=${../power/rescue-sleep.sh} ${pkgs.runtimeShell} ${./power-rescue.sh}
  touch $out
''
