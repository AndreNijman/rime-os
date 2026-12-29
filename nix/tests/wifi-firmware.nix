# wifi-firmware: the shipped system's firmware tree really holds the MT7925 Wi-Fi build Rime pins
# (nix/pkgs/mt7925-firmware.nix), not linux-firmware's, and the bootc image pins the same two files. Two packages carry
# the same file names, and which one wins is only a matter of order.
{ pkgs, self }:

pkgs.runCommand "rime-wifi-firmware" { nativeBuildInputs = [ pkgs.zstd pkgs.xz ]; } ''
  set -euo pipefail
  dir=${self.nixosConfigurations.rime.config.hardware.firmware}/lib/firmware/mediatek/mt7925
  n=0
  while read -r want name; do
    found=$(find -L "$dir" -maxdepth 1 -name "$name*")
    [ "$(wc -l <<<"$found")" = 1 ] && [ -n "$found" ] || { echo "FAIL: not exactly one $name in $dir: $found"; exit 1; }
    case "$found" in
      *.zst) zstd -dc < "$found" > f ;; # stdin: zstd skips a symlink
      *.xz) xz -dc < "$found" > f ;;
      *) cat "$found" > f ;;
    esac
    got=$(sha256sum f | cut -d' ' -f1)
    [ "$got" = "$want" ] || { echo "FAIL: $name is $got, Rime pins $want"; exit 1; }
    grep -F "$want  $name" ${../../Containerfile.core} > /dev/null || { echo "FAIL: Containerfile.core does not pin $name to $want"; exit 1; }
    echo "ok: $name $got"
    n=$((n + 1))
  done < ${../pkgs/mt7925-firmware.sha256}
  [ "$n" = 2 ]
  # The rest of the card's firmware (Bluetooth) still comes from linux-firmware.
  ls "$dir" | grep -E '^BT_RAM_CODE_MT7925' > /dev/null
  echo "PASS: $n MT7925 Wi-Fi files" | tee $out
''
