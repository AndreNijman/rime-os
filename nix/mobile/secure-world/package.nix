# A guarded start script: guard.sh, then the script itself.
{ pkgs }:

{ name, script }:
pkgs.writeShellApplication {
  inherit name;
  runtimeInputs = with pkgs; [ coreutils gnugrep kmod ];
  text = builtins.readFile ./guard.sh + "\n" + builtins.readFile script;
}
