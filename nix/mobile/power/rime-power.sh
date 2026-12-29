# rime-power snapshot
#   The gauge and the sleep counters, one "name value" a line.
#
# rime-power sleep [on|off]
#   Whether the phone may sleep by itself, and why not. off lasts over a restart. Changing it needs root.
#
# rime-power measure awake|s2idle|deep [minutes]
#   Average current over that long (10 minutes unless given), from the gauge's charge counter. s2idle and deep set the
#   clock's alarm first and refuse to sleep without it. deep allows the kernel one firmware sleep, then puts s2idle
#   back. Needs root, and the cable out: a phone that isn't discharging has no such figure.
#   Each run adds a line to /var/lib/rime-power/log.tsv.

# Tests point this at a made-up tree, with a program in it that does the sleeping.
root=${RIME_POWER_ROOT:-}
sys=$root/sys
log=$root/var/lib/rime-power/log.tsv
sleeper=$sys/devices/platform/system-sleep
tries=$sys/module/gs201_sleep/parameters/deep_tries

die() {
  echo "rime-power: $*" >&2
  exit 1
}

# The first line of a file, or a dash.
get() {
  local line
  if [ -r "$1" ] && IFS= read -r line < "$1" 2>/dev/null; then
    echo "$line"
  else
    echo -
  fi
}

battery() {
  local supply
  for supply in "$sys"/class/power_supply/*; do
    if [ "$(get "$supply/type")" = Battery ] && [ -r "$supply/charge_counter" ]; then
      echo "$supply"
      return
    fi
  done
  die "no battery gauge with a charge counter"
}

# Seconds since boot, sleep included.
clock() {
  cut -d ' ' -f 1 "$root/proc/uptime"
}

snapshot() {
  local gauge name
  gauge=$(battery)
  echo "uptime_s $(clock)"
  for name in status capacity charge_counter current_now voltage_now temp; do
    echo "$name $(get "$gauge/$name")"
  done
  for name in success fail last_failed_dev last_hw_sleep; do
    echo "suspend_$name $(get "$sys/power/suspend_stats/$name")"
  done
  echo "wake_irq $(get "$sys/power/pm_wakeup_irq")"
  echo "mem_sleep $(get "$sys/power/mem_sleep")"
  for name in sleeps turned_down mif_downs mif_request wakeup_stat wakeup2_stat; do
    echo "deep_$name $(get "$sleeper/$name")"
  done
  for name in "$sys"/class/devfreq/*mif*/cur_freq "$sys"/class/devfreq/*memory-controller*/cur_freq; do
    if [ -r "$name" ]; then echo "memory_hz $(get "$name")"; fi
  done
}

# field NAME SNAPSHOT
field() {
  awk -v name="$1" '$1 == name { print $2; exit }' <<< "$2"
}

back_to_s2idle() {
  if [ -w "$tries" ]; then echo 0 > "$tries"; fi
  echo s2idle > "$sys/power/mem_sleep"
}

set_alarm() {
  local alarm=$sys/class/rtc/rtc0/wakealarm
  # The clock refuses a second alarm over a first.
  { echo 0 > "$alarm" && echo "+$1" > "$alarm"; } 2> /dev/null || die "couldn't set the clock's alarm, not sleeping"
  [ "$(get "$alarm")" != - ] || die "the clock shows no alarm, not sleeping"
}

# Straight to the kernel: nothing else should run between two sleeps of a measurement.
fall_asleep() {
  if [ -n "$root" ]; then
    "$root/asleep" "$1"
  else
    echo mem > "$sys/power/state"
  fi
}

# Sleep until the alarm. Something else may wake the phone first: go back to sleep, and count it.
sleep_until() {
  local end=$1 mode=$2 now before after
  wakes=0
  while now=$(clock) && now=${now%.*} && [ $((end - now)) -gt 5 ]; do
    set_alarm $((end - now))
    if [ "$mode" = deep ]; then echo 1 > "$tries"; fi
    before=$(get "$sys/power/suspend_stats/success")
    fall_asleep "$mode" || die "the kernel refused to sleep, see the kernel log"
    after=$(get "$sys/power/suspend_stats/success")
    [ "$after" != "$before" ] || die "the kernel didn't sleep, see the kernel log"
    wakes=$((wakes + 1))
  done
}

measure() {
  local mode=${1:-} minutes=${2:-10} first last seconds used start
  case $mode in awake | s2idle | deep) ;; *) die "measure awake, s2idle or deep" ;; esac
  case $minutes in '' | *[!0-9]* | 0*) die "minutes must be a whole number" ;; esac
  [ -n "$root" ] || [ "$(id -u)" = 0 ] || die "needs root"
  if [ "$mode" = deep ]; then
    [ -w "$tries" ] || die "this kernel has no firmware sleep driver"
  fi

  first=$(snapshot)
  [ "$(field status "$first")" = Discharging ] || die "the battery isn't discharging, take the cable out"
  wakes=0
  start=$(clock)
  if [ "$mode" = awake ]; then
    sleep $((minutes * 60))
  else
    trap back_to_s2idle EXIT
    echo "$mode" > "$sys/power/mem_sleep" || die "this kernel can't sleep that way"
    sleep_until $((${start%.*} + minutes * 60)) "$mode"
    back_to_s2idle
    trap - EXIT
  fi
  last=$(snapshot)
  [ "$(field status "$last")" = Discharging ] || die "the cable went in during the run, its figure would be wrong"

  seconds=$(awk -v a="$(field uptime_s "$first")" -v b="$(field uptime_s "$last")" 'BEGIN { print b - a }')
  used=$(($(field charge_counter "$first") - $(field charge_counter "$last")))
  mkdir -p "${log%/*}"
  [ -e "$log" ] || printf 'time\tmode\tseconds\tuAh\tmA\twakes\tdeep_sleeps\tmemory_downs\tkernel\n' > "$log"
  awk -v OFS='\t' -v when="$(date --iso-8601=seconds)" -v mode="$mode" -v seconds="$seconds" -v used="$used" \
    -v wakes="$wakes" -v sleeps="$(delta deep_sleeps "$first" "$last")" \
    -v downs="$(delta deep_mif_downs "$first" "$last")" -v kernel="$(uname -r)" 'BEGIN {
      print when, mode, seconds, used, sprintf("%.1f", used * 3.6 / seconds), wakes, sleeps, downs, kernel
    }' | tee -a "$log"
}

# delta NAME SNAPSHOT SNAPSHOT
delta() {
  local a b
  a=$(field "$1" "$2")
  b=$(field "$1" "$3")
  if [ "$a" = - ] || [ "$b" = - ]; then echo -; else echo $((b - a)); fi
}

# The file is what lasts; the service that holds sleep off looks at it. See sleep-guard.sh for who else writes one.
automatic_sleep() {
  local kept=$root/var/lib/rime/sleep/off now=$root/run/rime-sleep/off
  case ${1:-} in
    on)
      rm -f "$kept" "$now" "$root/run/rime-sleep/failures" || die "that needs root"
      systemctl stop rime-sleep-off.service
      ;;
    off)
      { mkdir -p "${kept%/*}" && echo "turned off by hand" > "$kept"; } || die "that needs root"
      systemctl start rime-sleep-off.service
      ;;
    '') ;;
    *) die "use: rime-power sleep [on|off]" ;;
  esac
  if ! systemctl cat rime-sleep-off.service > /dev/null 2>&1; then
    echo "off: this version doesn't sleep by itself"
  elif [ -e "$kept" ]; then
    echo "off: $(get "$kept")"
  elif [ -e "$now" ]; then
    echo "off until a restart: $(get "$now")"
  else
    echo on
  fi
}

case ${1:-} in
  snapshot) snapshot ;;
  sleep) shift; automatic_sleep "$@" ;;
  measure) shift; measure "$@" ;;
  *) die "use: rime-power snapshot | rime-power sleep [on|off] | rime-power measure awake|s2idle|deep [minutes]" ;;
esac
