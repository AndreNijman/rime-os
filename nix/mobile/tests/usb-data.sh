# rime-usb-data against a made-up /sys and a made-up chip.
set -u
export RIME_POWER_ROOT=$PWD/phone
root=$RIME_POWER_ROOT
failed=0
ok() { if [ "$2" = "$3" ]; then echo "ok: $1"; else echo "FAILED: $1: got '$2', not '$3'"; failed=1; fi; }

mkdir bin
cat > bin/i2cget <<'SH'
#!/bin/sh
[ "$*" = "-f -y 7 0x25 0x93" ] || exit 1
cat "$RIME_POWER_ROOT/switch"
SH
cat > bin/i2cset <<'SH'
#!/bin/sh
echo "$*" >> "$RIME_POWER_ROOT/written"
echo "$6" > "$RIME_POWER_ROOT/switch"
SH
# Each wait is noted, and may change the phone: "after" holds commands for the wait of that number.
cat > bin/sleep <<'SH'
#!/bin/sh
echo "$1" >> "$RIME_POWER_ROOT/waits"
after=$RIME_POWER_ROOT/after.$(wc -l < "$RIME_POWER_ROOT/waits")
[ ! -e "$after" ] || . "$after"
SH
chmod +x bin/*
export PATH=$PWD/bin:$PATH

fresh() {
  rm -rf "$root"
  mkdir -p "$root/sys/bus/i2c/devices" "$root/sys/class/power_supply/max77759-charger" \
    "$root/sys/devices/soc/10d60000.i2c/i2c-7/7-0025" "$root/sys/devices/soc/10d50000.i2c/i2c-3"
  for bus in 10d60000.i2c/i2c-7 10d50000.i2c/i2c-3; do ln -s "../../../devices/soc/$bus" "$root/sys/bus/i2c/devices/${bus##*/}"; done
  ln -s ../../../devices/soc/10d60000.i2c/i2c-7/7-0025 "$root/sys/bus/i2c/devices/7-0025"
  echo 1 > "$root/sys/class/power_supply/max77759-charger/online"
  echo 0x00 > "$root/switch"
}
written() { cat "$root/written" 2> /dev/null; }
run() { bash -euo pipefail "$SCRIPT"; }

fresh; run
ok "cut lines are connected, once, on the chip's own bus" "$(written)" "-f -y 7 0x25 0x93 0x09"
fresh; echo 0x09 > "$root/switch"; run
ok "connected lines are left alone" "$(written)" ""
fresh; echo 0 > "$root/sys/class/power_supply/max77759-charger/online"; run
ok "nothing is written without power" "$(written)" ""
fresh; echo 'echo 0x00 > "$RIME_POWER_ROOT/switch"' > "$root/after.3"; run
ok "lines that the chip cuts a moment later are connected again" "$(written | wc -l)" 2
fresh; echo 'echo 0 > "$RIME_POWER_ROOT/sys/class/power_supply/max77759-charger/online"' > "$root/after.2"
echo 'echo 1 > "$RIME_POWER_ROOT/sys/class/power_supply/max77759-charger/online"' > "$root/after.3"; run
ok "a supply that drops and returns doesn't end it" "$(paste -sd+ "$root/waits")" "0+1+1+1+1+5+5+5+5+5+5"
fresh; echo 'echo 0 > "$RIME_POWER_ROOT/sys/class/power_supply/max77759-charger/online"' > "$root/after.5"; run
ok "it ends when the cable is out" "$(paste -sd+ "$root/waits")" "0+1+1+1+5+1"
fresh; ln -s x "$root/sys/devices/soc/10d60000.i2c/i2c-7/7-0025/driver"; touch "$root/sys/devices/soc/10d60000.i2c/i2c-7/7-0025/x"; run
ok "a Type-C driver is left alone" "$(written)" ""
fresh; rm "$root/sys/bus/i2c/devices/i2c-7"; run
ok "another machine is left alone" "$(written)" ""
exit "$failed"
