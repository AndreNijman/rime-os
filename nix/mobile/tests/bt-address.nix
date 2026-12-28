# mobile-bt-address: rime-bt-address against a stand-in btmgmt that answers as BlueZ's does, and the unit and the rule
# of the system as built.
{ pkgs, system }:

let
  # A line of ./answers is one answer; without one the address is taken.
  btmgmt = pkgs.writeShellScriptBin "btmgmt" ''
    [ "$1 $3" = "--index public-addr" ] || exit 9
    echo "$2 $4" >> asked
    answer=$(head -n 1 answers 2> /dev/null)
    [ -z "$answer" ] || sed -i 1d answers
    case "$answer" in
      invalid) echo "Set Public Address failed with status 0x11 (Invalid Index)" ;;
      refused) echo "Set Public Address for $4 failed with status 0x0c (Not Supported)" ;;
      on) echo "Set Public Address failed with status 0x0b (Rejected)" ;;
      *) echo "hci$2 Set Public Address complete, options: " ;;
    esac
  '';
in
pkgs.runCommand "rime-mobile-bt-address" {
  nativeBuildInputs = [ (import ../bluetooth/package.nix { inherit pkgs; bluez = btmgmt; }) pkgs.systemd ];
} ''
  bash ${./bt-address.sh}

  etc=${system.system.build.etc}/etc
  unit=$etc/systemd/system/rime-bt-address@.service
  grep -qx 'Before=bluetooth.service' $unit
  grep -qx 'StateDirectoryMode=0700' $unit
  grep -q 'rime-bt-address %i$' $unit
  grep 'rime-bt-address@%k.service' $etc/udev/rules.d/99-local.rules > rule.rules
  [ "$(wc -l < rule.rules)" = 1 ]
  udevadm verify --no-style rule.rules
  touch $out
''
