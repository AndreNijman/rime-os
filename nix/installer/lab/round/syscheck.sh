# syscheck.sh DISK plain|plain-gaming: the boot entry on the disk names exactly the system in the ISO's JSON. Reads the image, starts nothing.
set -euo pipefail
want=$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["systems"][sys.argv[2]])' "$PLAN" "$2")
for first in $(sgdisk -p "$1" | awk '$6 == "EF00" {print $2}'); do
  conf=$(mcopy -n -i "$1@@$((first * 512))" ::/loader/entries/rime-generation-1.conf - 2>/dev/null) || continue
  echo "$conf"; grep -qF "init=$want/init" <<<"$conf" && { echo "the installed system is $want"; exit 0; }
done
echo "NO BOOT ENTRY FOR $want"; exit 1
