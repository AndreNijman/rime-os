# Connect the USB data lines while the cable supplies power: register 0x93 (USBSW_CTRL) of the MAX77759's port
# controller, to the value that the bootloader leaves. Nothing else is written.

# Tests point this at a made-up tree.
sys=${RIME_POWER_ROOT:-}/sys
controller=0x25
register=0x93
connected=0x09

bus=
for adapter in "$sys"/bus/i2c/devices/i2c-*; do
  # The one bus that the chip is on, by its address in the SoC: a number depends on the order of the drivers.
  case $(readlink -f "$adapter") in
    */10d60000.*) bus=${adapter##*-} ;;
  esac
done
[ -n "$bus" ] || exit 0

# A Type-C driver looks after this itself.
if [ -e "$sys/bus/i2c/devices/$bus-0025/driver" ]; then exit 0; fi

online() { [ "$(cat "$sys/class/power_supply/max77759-charger/online")" = 1 ]; }

# The chip may cut the lines a moment after the power arrives. The slow checks after that are for a supply that drops and
# returns over and over: its events find this still running, instead of starting it every time.
for wait in 0 1 1 1 5 5 5 5 5 5; do
  sleep "$wait"
  if ! online; then
    sleep 1
    online || exit 0
  fi
  if [ "$(i2cget -f -y "$bus" "$controller" "$register")" != "$connected" ]; then
    i2cset -f -y "$bus" "$controller" "$register" "$connected"
    echo "connected the USB data lines"
  fi
done
