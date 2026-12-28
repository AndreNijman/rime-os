# Start the Pixel 7a's Wi-Fi. Its chip boots only while the AoC, the audio and sensor processor, runs its firmware, so
# the AoC comes first, then PCIe and the Wi-Fi driver. rime-trusty.service has to be up.

name=rime-wifi
guard "$@"
tried=$root/run/rime-wifi/tried
aoc=$root/sys/bus/platform/devices/181d0000.aoc
pcie=$root/sys/bus/platform/devices/14520000.pcie
owner=/lib/firmware/updates
wifi=ath11k/WCN6855/hw2.1

aoc_online() { grep -qs '^Services : [1-9]' "$aoc/services"; }
loaded() { grep -qs "^$1 " "$root/proc/modules"; }
# exists PATHS...: whether a glob matched. This shell has no compgen.
exists() { [[ -e $1 ]]; }
interface() { exists "$root"/sys/class/net/*/phy80211; }

if [[ ! -e $aoc || ! -e $pcie ]]; then
  log "this image leaves Wi-Fi off"
  exit 0
fi
if interface; then
  log "already up"
  exit 0
fi

# The kernel looks in the system's own firmware folder first. linux-firmware has files with these names, and its
# WCN6855 firmware crashes on the 7a's board data.
system=$(cat "$root/sys/module/firmware_class/parameters/path" 2> /dev/null) || system=
missing=() hidden=()
for file in aoc.bin "$wifi"/{amss,m3,board-2}.bin; do
  [[ -e $root$owner/$file ]] || missing+=("$file")
  if [[ -n $system ]] && exists "$root$system/$file"*; then hidden+=("$file"); fi
done
if ((${#missing[@]})); then
  log "missing from $owner: ${missing[*]}. They come from the phone's own factory image (rime-mobile-provision firmware)."
  exit 1
fi
if ((${#hidden[@]})); then
  log "$system hides the phone's own ${hidden[*]}. Take them out of hardware.firmware."
  exit 1
fi
# The GSA refuses a second firmware load, and the AoC has no reset.
if [[ -e $tried ]] && ! aoc_online; then
  log "the AoC was started since the last restart and is not online. Restart the phone to try again."
  exit 1
fi
# The chip's boot ROM can stall while Bluetooth sets up its half, and a chip that stalled stays that way until a restart.
if loaded hci_uart || loaded pcie_gs201; then
  log "the Wi-Fi chip is already in use since the last restart. Restart the phone to try again."
  exit 1
fi

begin
if ! aoc_online; then
  # Turns the supplies off and on once: a sensor that kept power through a restart holds the old session.
  modprobe gs201_aoc_rails enable=1 cycle=1 || fail "gs201_aoc_rails did not load"
  rmmod gs201_aoc_rails || true

  # aoc_char_dev takes every service that is still free, so the drivers of named services load before it.
  load gs201_aoc_sysmmu mailbox_wc aoc_core aoc_channel_dev aoc_alsa_dev aoc_char_dev
  wait_for 10 test -w "$aoc/firmware" || fail "aoc_core did not take the AoC"

  mkdir -p "${tried%/*}"
  touch "$tried"
  echo aoc.bin > "$aoc/firmware" || fail "the AoC refused the firmware request"
  wait_for 75 aoc_online || fail "the AoC's firmware did not come online"
fi
log "AoC online"

# The first two only make the PCIe probe succeed at once.
load phy_gs201_pcie pci_pwrctrl_pwrseq pcie_gs201 ath11k_pci
wait_for 150 interface || fail "no Wi-Fi interface after 30 s"
log "up"
finish
