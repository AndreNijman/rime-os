# mobile-start-guards: the order and the hang guard of the Pixel 7a's Trusty and Wi-Fi starts, on made-up phones.
{ pkgs }:

let
  start = import ../secure-world/package.nix { inherit pkgs; };
  # As the package builds them, without its PATH, so the test's modprobe is the one that runs.
  script = parts: pkgs.writeText "script" (pkgs.lib.concatMapStringsSep "\n" builtins.readFile parts);
in
pkgs.runCommand "rime-mobile-start-guards" {
  # shellcheck runs when these are built.
  packages = [
    (start { name = "rime-trusty-start"; script = ../secure-world/rime-trusty-start.sh; })
    (start { name = "rime-wifi-start"; script = ../wifi/rime-wifi-start.sh; })
  ];
} ''
  strict() { { echo "set -euo pipefail"; cat "$2"; } > "$1.sh"; }
  strict trusty ${script [ ../secure-world/guard.sh ../secure-world/rime-trusty-start.sh ]}
  strict wifi ${script [ ../secure-world/guard.sh ../wifi/rime-wifi-start.sh ]}
  strict mac ${script [ ../wifi/rime-wifi-mac.sh ]}
  bash ${./start-guards.sh} $PWD/trusty.sh $PWD/wifi.sh $PWD/mac.sh
  touch $out
''
