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

# The guard around automatic sleep. It asks the service manager for things, which only have to be the right ones.
guard=$PWD/guard
mkdir -p "$guard"
cat > "$guard/systemctl" <<'STUB'
#!/bin/sh
echo "$*" >> "$RIME_POWER_ROOT/asked"
STUB
chmod +x "$guard/systemctl"
kept=$root/var/lib/rime/sleep
now=$root/run/rime-sleep
sleep_guard() { PATH=$guard:$PATH bash "$GUARD" "$@"; }
one_sleep() {
  sleep_guard before
  test -e "$kept/asleep"
  if [ "$1" = slept ]; then echo $(($(cat "$root/sys/power/suspend_stats/success") + 1)) > "$root/sys/power/suspend_stats/success"; fi
  sleep_guard after 2> /dev/null
}

fresh
one_sleep slept
ok "a sleep leaves no mark" test ! -e "$kept/asleep"
sleep_guard boot
ok "and the next start leaves sleep on" test ! -e "$kept/off"
for _ in 1 2 3 4; do one_sleep failed; done
one_sleep slept
for _ in 1 2 3 4; do one_sleep failed; done
ok "four failures in a row are let pass" test ! -e "$now/off"
one_sleep failed
ok "the fifth switches sleep off" grep -q "^5 sleeps in a row failed" "$now/off"
ok "at once" grep -q "start rime-sleep-off.service" "$root/asked"
ok "but only until a restart" test ! -e "$kept/off"

fresh
sleep_guard before
sleep_guard boot 2> /dev/null
ok "a phone that died asleep stays awake from then on" grep -q "at 80%" "$kept/off"
ok "and the mark is gone" test ! -e "$kept/asleep"

fresh
echo 3 > "$battery/capacity"
sleep_guard before
sleep_guard boot
ok "an empty battery isn't a bad sleep" test ! -e "$kept/off"

ok "no charger" refuses sleep_guard charging
echo 1 > "$root/sys/class/power_supply/usb/online"
ok "a charger" sleep_guard charging
one_sleep slept
ok "found after a sleep, it holds the phone awake" grep -q "start rime-awake-on-charger.service" "$root/asked"
echo 0 > "$root/sys/class/power_supply/usb/online"
rm "$root/asked"
one_sleep slept
ok "and once gone it doesn't" grep -q "stop rime-awake-on-charger.service" "$root/asked"
rm "$root/asked"

# Sound: a stand-in for the sound server that plays, stops, and goes away.
cat > "$guard/pactl" <<'STUB'
#!/bin/sh
case $1 in
  list) if [ "$3" = sinks ]; then cat "$RIME_POWER_ROOT/sinks"; fi ;;
  subscribe)
    sleep 1; printf '1\tspeaker\tPipeWire\ts16le 2ch 48000Hz\tRUNNING\n' > "$RIME_POWER_ROOT/sinks"
    echo "Event 'change' on sink #1"
    sleep 1; printf '1\tspeaker\tPipeWire\ts16le 2ch 48000Hz\tIDLE\n' > "$RIME_POWER_ROOT/sinks"
    echo "Event 'change' on sink #1"
    sleep 1 ;;
esac
STUB
chmod +x "$guard/pactl"
printf '1\tspeaker\tPipeWire\ts16le 2ch 48000Hz\tSUSPENDED\n' > "$root/sinks"
ok "it ends with the sound server" refuses sleep_guard sound
ok "sleep was held off only while it played" test "$(cat "$root/asked")" = "--user --no-block stop rime-sound-playing.service
--user --no-block start rime-sound-playing.service
--user --no-block stop rime-sound-playing.service"

exit $failed
