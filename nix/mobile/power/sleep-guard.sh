# Look after automatic sleep, and switch it off when a sleep went wrong.
#
# boot      a phone that died asleep left its mark: sleep stays off until a person turns it on again
# before    put the mark down
# after     take it up, and count sleeps that failed in a row
# charging  whether a charger or a computer supplies power
# sound     have sleep held off while something plays or records (runs in the user's session, never ends)

# Tests point this at a made-up tree.
root=${RIME_POWER_ROOT:-}
kept=$root/var/lib/rime/sleep
now=$root/run/rime-sleep
stats=$root/sys/power/suspend_stats
allowed_failures=5
# Below this, an empty battery is the likelier reason for a phone that didn't come back.
empty_at=5

get() {
  local line=
  if [ -r "$1" ]; then IFS= read -r line < "$1" || true; fi
  echo "${line:-0}"
}

capacity() {
  local supply
  for supply in "$root"/sys/class/power_supply/*; do
    if [ "$(get "$supply/type")" = Battery ]; then
      get "$supply/capacity"
      return
    fi
  done
  echo 100
}

charging() {
  local supply
  for supply in "$root"/sys/class/power_supply/*; do
    if [ "$(get "$supply/type")" != Battery ] && [ "$(get "$supply/online")" = 1 ]; then return; fi
  done
  return 1
}

switch_off() {
  echo "automatic sleep is off: $2" >&2
  mkdir -p "${1%/*}"
  echo "$2" > "$1"
}

case ${1:-} in
  boot)
    [ -e "$kept/asleep" ] || exit 0
    percent=$(get "$kept/asleep")
    if [ "$percent" -gt "$empty_at" ]; then
      switch_off "$kept/off" "the phone went to sleep at $percent% and had to be restarted"
    fi
    rm "$kept/asleep"
    ;;
  before)
    mkdir -p "$kept" "$now"
    get "$stats/success" > "$now/successes"
    capacity > "$kept/asleep"
    sync "$kept/asleep" "$kept"
    ;;
  after)
    rm -f "$kept/asleep"
    sync "$kept"
    # A cable that came or left during the sleep may have sent no event.
    # Not a restart: a hold that is there must not lapse, or logind sleeps through the gap.
    change=stop
    if charging; then change=start; fi
    systemctl --no-block "$change" rime-awake-on-charger.service
    if [ "$(get "$stats/success")" != "$(get "$now/successes")" ]; then
      rm -f "$now/failures"
      exit 0
    fi
    failures=$(($(get "$now/failures") + 1))
    echo "$failures" > "$now/failures"
    if [ "$failures" -ge "$allowed_failures" ]; then
      switch_off "$now/off" "$failures sleeps in a row failed, last at $(get "$stats/last_failed_dev")"
      systemctl --no-block start rime-sleep-off.service
    fi
    ;;
  charging) charging ;;
  sound)
    update() {
      local want=stop
      if { pactl list short sinks; pactl list short sources; } | grep -q 'RUNNING$'; then want=start; fi
      if [ "$want" = "$did" ]; then return; fi
      systemctl --user --no-block "$want" rime-sound-playing.service
      did=$want
    }
    did=
    update
    while read -r line; do
      case $line in
        *" on sink "* | *" on source "* | *" on server "*) update ;;
      esac
    done < <(LC_ALL=C pactl subscribe)
    # The sound server is gone. The service starts again and waits for the next one.
    exit 1
    ;;
  *)
    echo "use: rime-sleep-guard boot|before|after|charging|sound" >&2
    exit 2
    ;;
esac
