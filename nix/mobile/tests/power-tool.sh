# rime-power against a made-up /sys, with a clock, an alarm and a sleep that the test controls. Run by power-tool.nix.
set -euo pipefail

export RIME_POWER_ROOT=$PWD/root
root=$RIME_POWER_ROOT
battery=$root/sys/class/power_supply/max77759
failed=0

fresh() {
  rm -rf "$root"
  mkdir -p "$battery" "$root"/sys/class/power_supply/usb "$root"/sys/class/rtc/rtc0 "$root"/sys/power/suspend_stats \
    "$root"/sys/devices/platform/system-sleep "$root"/sys/module/gs201_sleep/parameters "$root"/proc
  echo USB > "$root/sys/class/power_supply/usb/type"
  echo Battery > "$battery/type"
  echo Discharging > "$battery/status"
  echo 3000000 > "$battery/charge_counter"
  echo 80 > "$battery/capacity"
  echo "1000.00 500.00" > "$root/proc/uptime"
  echo "[s2idle] deep" > "$root/sys/power/mem_sleep"
  echo 0 > "$root/sys/power/suspend_stats/success"
  echo 0 > "$root/sys/module/gs201_sleep/parameters/deep_tries"
  # Each sleep: 300 s pass at 200 mA (16667 uAh), and the alarm goes off or something else wakes the phone.
  cat > "$root/asleep" <<'SLEEP'
#!/bin/sh
cd "$RIME_POWER_ROOT" || exit 1
echo "$1 $(cat sys/power/mem_sleep) $(cat sys/module/gs201_sleep/parameters/deep_tries) $(cat sys/class/rtc/rtc0/wakealarm)" >> asleep.log
read -r now rest < proc/uptime
echo "$((${now%.*} + 300)).00 $rest" > proc/uptime
battery=sys/class/power_supply/max77759
echo $(($(cat $battery/charge_counter) - 16667)) > $battery/charge_counter
echo $(($(cat sys/power/suspend_stats/success) + 1)) > sys/power/suspend_stats/success
if [ "$1" = deep ]; then echo $(($(cat sys/devices/platform/system-sleep/sleeps) + 1)) > sys/devices/platform/system-sleep/sleeps; fi
SLEEP
  chmod +x "$root/asleep"
  for name in sleeps turned_down mif_downs; do echo 4 > "$root/sys/devices/platform/system-sleep/$name"; done
}

ok() {
  if ! "${@:2}"; then
    echo "FAIL: $1"
    failed=1
  else
    echo "ok: $1"
  fi
}
refuses() { ! "$@" > out 2>&1; }

fresh
ok "snapshot finds the battery and not the charger" test "$(rime-power snapshot | awk '$1 == "charge_counter" { print $2 }')" = 3000000
ok "snapshot shows a dash for what the phone lacks" test "$(rime-power snapshot | awk '$1 == "wake_irq" { print $2 }')" = -

echo Charging > "$battery/status"
ok "no measurement on the cable" refuses rime-power measure s2idle 1
ok "and it says why" grep -q "cable" out
fresh
ok "an unknown mode is refused" refuses rime-power measure hibernate 1
ok "minutes must be a number" refuses rime-power measure s2idle ten

ok "s2idle runs" rime-power measure s2idle 10
ok "at the right current, over both sleeps" test "$(tail -1 "$root/var/lib/rime-power/log.tsv" | cut -f 2-8 | tr '\t' ' ')" = "s2idle 600 33334 200.0 2 0 0"
ok "the second alarm covers what was left" test "$(tail -1 "$root/asleep.log")" = "s2idle s2idle 0 +300"

fresh
ok "deep runs" rime-power measure deep 10
ok "each firmware sleep was allowed one at a time" test "$(cut -d ' ' -f 1-3 "$root/asleep.log" | sort -u)" = "deep deep 1"
ok "and counted" test "$(tail -1 "$root/var/lib/rime-power/log.tsv" | cut -f 7)" = 2
ok "s2idle is back" test "$(cat "$root/sys/power/mem_sleep")" = s2idle
ok "and no firmware sleep is left allowed" test "$(cat "$root/sys/module/gs201_sleep/parameters/deep_tries")" = 0

fresh
printf '#!/bin/sh\nexit 1\n' > "$root/asleep"
ok "a refused sleep is an error" refuses rime-power measure deep 1
ok "and leaves s2idle behind" test "$(cat "$root/sys/power/mem_sleep") $(cat "$root/sys/module/gs201_sleep/parameters/deep_tries")" = "s2idle 0"

fresh
rm "$root/sys/module/gs201_sleep/parameters/deep_tries"
ok "no deep without the driver" refuses rime-power measure deep 1

# The alarm can't be set: it must not sleep.
fresh
rmdir "$root/sys/class/rtc/rtc0"
ok "no alarm, no sleep" refuses rime-power measure s2idle 1
ok "the kernel was never asked" test ! -e "$root/asleep.log"
ok "no figure was written" test ! -e "$root/var/lib/rime-power/log.tsv"

exit $failed
