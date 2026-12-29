# mobile-power-tool: rime-power against a made-up /sys.
{ pkgs }:

pkgs.runCommand "rime-mobile-power-tool" {
  nativeBuildInputs = [ (import ../power/package.nix { inherit pkgs; }) pkgs.shellcheck ];
} ''
  shellcheck -s bash ${../power/sleep-guard.sh}
  GUARD=${../power/sleep-guard.sh} bash ${./power-tool.sh}
  touch $out
''
