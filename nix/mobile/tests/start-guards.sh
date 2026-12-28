# rime-trusty-start and rime-wifi-start against made-up phones, a new one per case. Run by start-guards.nix.
set -euo pipefail

trusty=$1 wifi=$2 mac=$3
export RIME_START_TICK=0
hw=ath11k/WCN6855/hw2.1
failed=0
phones=0

mkdir -p bin
export PATH=$PWD/bin:$PATH
# What loading a module does to this phone. BREAK names a module that fails, HANG one that never comes back.
cat > bin/modprobe <<'MOD'
#!/bin/sh
r=$RIME_START_ROOT aoc=$RIME_START_ROOT/sys/bus/platform/devices/181d0000.aoc
echo "$1" >> "$r/loaded"
[ "$1" = "${BREAK:-}" ] && exit 1
[ "$1" = "${HANG:-}" ] && kill -9 "$PPID"
echo "$1 16384 0 - Live 0x0" >> "$r/proc/modules"
case $1 in
  trusty_virtio) mkdir -p "$r/dev"; touch "$r/dev/trusty-ipc-dev0" ;;
  gsa) mkdir -p "$r/sys/module/gsa" ;;
  aoc_core) touch "$aoc/firmware" ;;
  aoc_char_dev) [ -n "${DEAD_AOC:-}" ] || echo "Services : 82" > "$aoc/services" ;;
  ath11k_pci) [ -n "${NO_WLAN:-}" ] || mkdir -p "$r/sys/class/net/wlan0/phy80211" ;;
esac
exit 0
MOD
printf '#!/bin/sh\nexit 0\n' > bin/rmmod
printf '#!/bin/sh\necho "$*" >> "$RIME_START_ROOT/ip"\n' > bin/ip
chmod +x bin/*

# phone [WITHOUT]: WITHOUT is a firmware file or "overlay".
phone() {
  phones=$((phones + 1))
  root=$PWD/phone$phones
  export RIME_START_ROOT=$root
  aoc=$root/sys/bus/platform/devices/181d0000.aoc
  local fw=$root/lib/firmware/updates file status=okay
  mkdir -p "$root/sys/bus/platform/devices" "$fw/$hw" "$root/proc/device-tree/trusty" \
    "$root/proc/device-tree/chosen/config" "$root/sys/module/firmware_class/parameters" "$root/sys/class/net/usb0"
  if [ "${1:-}" = overlay ]; then status=disabled; else mkdir "$aoc" "$root/sys/bus/platform/devices/14520000.pcie"; fi
  printf '%s\0' "$status" > "$root/proc/device-tree/trusty/status"
  echo -n /run/fw > "$root/sys/module/firmware_class/parameters/path"
  for file in aoc.bin "$hw"/{amss,m3,board-2}.bin; do
    [ "$file" = "${1:-}" ] || touch "$fw/$file"
  done
  : > "$root/loaded"
}
# What a restart forgets.
restart() {
  local gone=$root/before-restart
  mkdir "$gone"
  mv "$root/run" "$root/proc/modules" "$aoc/services" "$aoc/firmware" "$gone"
  : > "$root/loaded"
}
# check NAME WANTED_EXIT WANTED_TEXT COMMAND...
check() {
  local what=$1 want=$2 text=$3 got=0 out
  shift 3
  out=$("$@" 2>&1) || got=$?
  if [ "$got" = "$want" ] && [[ $out == *"$text"* ]]; then echo "ok   $what"; else
    echo "FAIL $what: exit $got (wanted $want), said: $out"
    failed=1
  fi
}
expect() {
  local what=$1
  shift
  if "$@"; then echo "ok   $what"; else
    echo "FAIL $what"
    failed=1
  fi
}
loaded() { [ "$(tr '\n' ' ' < "$root/loaded")" = "$1 " ]; }
no() { ! "$@"; }

phone
check "trusty starts" 0 "up" bash "$trusty"
expect "in order" loaded "trusty_core trusty_log trusty_ipc trusty_virtio gsa"
expect "and leaves no marker" no test -e "$root/var/lib/rime-trusty/started"
check "a second start does nothing" 0 "already up" bash "$trusty"
: > "$root/loaded"
check "wifi starts" 0 "up" bash "$wifi"
expect "in order" loaded "gs201_aoc_rails gs201_aoc_sysmmu mailbox_wc aoc_core aoc_channel_dev aoc_alsa_dev aoc_char_dev phy_gs201_pcie pci_pwrctrl_pwrseq pcie_gs201 ath11k_pci"
expect "asks for the AoC's firmware" grep -qx aoc.bin "$aoc/firmware"
expect "and leaves no marker" no test -e "$root/var/lib/rime-wifi/started"

phone
HANG=pcie_gs201 bash "$wifi" > /dev/null 2>&1 || true
expect "a hang leaves the marker" test -e "$root/var/lib/rime-wifi/started"
restart
check "the next start leaves Wi-Fi off" 1 "never finished" bash "$wifi"
expect "and loads nothing" no test -s "$root/loaded"
check "--retry tries again" 0 "up" bash "$wifi" --retry

phone
BREAK=pcie_gs201 check "a module that fails is named" 1 "pcie_gs201 did not load" bash "$wifi"
expect "and is no hang" no test -e "$root/var/lib/rime-wifi/started"
check "a retry keeps the AoC that runs" 0 "up" bash "$wifi"

phone
DEAD_AOC=1 check "an AoC that stays down" 1 "did not come online" bash "$wifi"
expect "never gets PCIe" no grep -q pcie "$root/loaded"
check "is not started twice" 1 "Restart the phone" bash "$wifi"

phone
NO_WLAN=1 check "no interface" 1 "no Wi-Fi interface" bash "$wifi"
check "a chip that stalled needs a restart" 1 "Restart the phone" bash "$wifi" --retry
restart
check "and then starts" 0 "up" bash "$wifi"

phone
echo "hci_uart 16384 0 - Live 0x0" > "$root/proc/modules"
check "a chip that Bluetooth has is left alone" 1 "already in use" bash "$wifi"
expect "and nothing loads" no test -s "$root/loaded"

phone "$hw/amss.bin"
check "missing firmware is named" 1 "$hw/amss.bin" bash "$wifi"
expect "and nothing loads" no test -s "$root/loaded"

phone
mkdir -p "$root/run/fw/$hw"
touch "$root/run/fw/$hw/board-2.bin.zst"
check "firmware that hides the phone's own is refused" 1 "hides the phone's own $hw/board-2.bin" bash "$wifi"

phone overlay
check "an image without the overlay" 0 "leaves Wi-Fi off" bash "$wifi"
check "or without Trusty" 0 "leaves Trusty off" bash "$trusty"
check "an unknown option" 2 "usage: rime-wifi-start" bash "$wifi" --force

address() {
  phone
  printf '%s\0' "$1" > "$root/proc/device-tree/chosen/config/wlan_mac1"
  bash "$mac" wlan0
}
address 00:1A:11:AA:BB:CC
expect "the phone's address is set" grep -qx "link set dev wlan0 address 00:1a:11:aa:bb:cc" "$root/ip"
for bad in 01:1a:11:aa:bb:cc 02:1a:11:aa:bb:cc 00:00:00:00:00:00 "00:1a:11:aa:bb" 'wlan1 down;'; do
  address "$bad"
  expect "address $bad is left alone" no test -e "$root/ip"
done
phone
bash "$mac" wlan0
expect "no address, no change" no test -e "$root/ip"
exit $failed
