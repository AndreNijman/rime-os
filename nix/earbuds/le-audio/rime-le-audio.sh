# rime-le-audio: LE Audio on this computer, until it restarts. docs/nixos/earbuds.md.
#
# BlueZ keeps LE Audio behind its experimental interfaces, and the kernel keeps the sockets it needs behind a switch
# only bluetoothd throws. Both are options of bluetoothd, so "on" starts it with them, from a drop-in under /run.

dropin=/run/systemd/system/bluetooth.service.d/zz-rime-le-audio.conf
# The kernel's experimental feature "ISO socket".
iso=6fbaf188-05e0-496a-9885-d6ddfdb4e03e

usage() {
  echo "usage: rime-le-audio on | off | status | microphones"
  echo "  on           LE Audio until the next restart. Bluetooth starts again, so devices reconnect"
  echo "  off          ordinary Bluetooth only"
  echo "  status       whether it is on, and whether the Bluetooth chip can"
  echo "  microphones  what connected LE Audio devices say about their microphones (no addresses)"
}

need_root() {
  if [ "$(id -u)" -ne 0 ]; then
    echo "rime-le-audio: $1 needs root" >&2
    exit 1
  fi
}

chip_can() {
  # Only the settings are read: the full answer holds the controller's address.
  btmgmt info </dev/null | grep -q 'supported settings:.* cis-central'
}

is_on() {
  objects | jq -e --arg iso "$iso" '[.data[0][]["org.bluez.Adapter1"].ExperimentalFeatures.data // [] | .[]] | index($iso)' >/dev/null
}

objects() {
  busctl --json=short call org.bluez / org.freedesktop.DBus.ObjectManager GetManagedObjects
}

connected() {
  objects | jq -r '.data[0] | to_entries[] | select(.value["org.bluez.Device1"].Connected.data == true).key'
}

# WirePlumber 0.5.18 with PipeWire 1.6.9 crashes when bluetoothd goes away under a live LE Audio connection, so the
# devices are let go first.
restart() {
  local device
  for device in $(connected); do
    busctl call org.bluez "$device" org.bluez.Device1 Disconnect >/dev/null || true
  done
  for _ in $(seq 25); do
    [ -z "$(connected)" ] && break
    sleep 0.2
  done
  systemctl daemon-reload
  systemctl restart bluetooth.service
}

case "${1-}" in
  on)
    need_root on
    if ! chip_can; then
      echo "rime-le-audio: no Bluetooth chip here can carry LE Audio" >&2
      exit 1
    fi
    mkdir -p "${dropin%/*}"
    printf '[Service]\nExecStart=\nExecStart=%s -f /etc/bluetooth/main.conf --experimental --kernel=%s\n' "$BLUETOOTHD" "$iso" >"$dropin"
    restart
    for _ in $(seq 50); do
      if is_on; then
        echo "LE Audio is on until this computer restarts."
        exit 0
      fi
      sleep 0.2
    done
    rm -f "$dropin"
    restart
    echo "rime-le-audio: Bluetooth did not switch LE Audio on, so it is back to ordinary Bluetooth" >&2
    exit 1
    ;;
  off)
    need_root off
    if [ -e "$dropin" ]; then
      rm -f "$dropin"
      restart
    fi
    echo "LE Audio is off."
    ;;
  status)
    need_root status
    if chip_can; then echo "chip: can carry LE Audio"; else echo "chip: cannot carry LE Audio"; fi
    if is_on; then echo "LE Audio: on until the next restart"; else echo "LE Audio: off"; fi
    ;;
  microphones)
    objects | jq -r -f "$MICROPHONES"
    ;;
  -h | --help) usage ;;
  *)
    usage >&2
    exit 2
    ;;
esac
