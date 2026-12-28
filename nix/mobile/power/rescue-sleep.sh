#!/bin/sh
# One sleep from the rescue shell, where nothing is mounted: sh rescue-sleep.sh s2idle|deep [seconds]
# docs/mobile/power.md says when to use it. It runs under the rescue ramdisk's BusyBox.
#
# The USB cable's shell goes away during a firmware sleep and might not come back, so the test runs apart from it, and
# what it finds goes to the kernel log. When nobody answers within two minutes of waking, the phone restarts: a phone
# that restarts by itself has woken.

root=${RIME_POWER_ROOT:-}
sys=$root/sys
alarm=$sys/class/rtc/rtc0/wakealarm
tries=$sys/module/gs201_sleep/parameters/deep_tries
answer=$root/run/awake
stopped=$root/run/display-stopped

say() { echo "rescue-sleep: $*" > "$root/dev/kmsg"; }
die() { echo "rescue-sleep: $*" >&2; exit 1; }

counters() {
  for name in sleeps turned_down mif_downs mif_request wakeup_stat wakeup2_stat; do
    printf '%s=%s ' "$name" "$(cat "$sys/devices/platform/system-sleep/$name" 2> /dev/null || echo -)"
  done
}

mode=$1
seconds=${2:-60}
case $mode in s2idle | deep) ;; *) die "use: rescue-sleep.sh s2idle|deep [seconds]" ;; esac
case $seconds in '' | *[!0-9]* | 0*) die "seconds must be a whole number" ;; esac
[ "$seconds" -ge 30 ] || die "30 seconds at least: the alarm must not go off before the phone is asleep"

if [ "$3" != detached ]; then
  # Everything that can be refused is refused here, while there is still somebody to tell.
  grep -q 'google,gs201-lynx' "$root/proc/device-tree/compatible" || die "not a Pixel 7a"
  if grep -q '^/dev/' "$root/proc/mounts"; then die "a disk is mounted, not sleeping"; fi
  if [ "$mode" = deep ]; then
    [ -w "$tries" ] || die "this kernel has no firmware sleep driver"
  fi
  [ -w "$alarm" ] || die "no clock alarm, not sleeping"
  rm -f "$answer"
  setsid sh "$0" "$mode" "$seconds" detached < /dev/null > /dev/null 2>&1 &
  echo "sleeping for $seconds s from 5 s from now. After it: echo > /run/awake, then dmesg | grep sleep"
  exit 0
fi

sleep 5
echo "$mode" > "$sys/power/mem_sleep" || { say "this kernel can't sleep that way"; exit 1; }
echo 0 > "$alarm"
echo "+$seconds" > "$alarm"
[ -n "$(cat "$alarm")" ] || { say "the clock shows no alarm, not sleeping"; exit 1; }
if [ "$mode" = deep ]; then echo 1 > "$tries"; fi

# The display controller still sends the bootloader's picture to the panel and reads memory for it. Mask its trigger, as
# the bootloader leaves it (TRIG_CON 0x3070); the panel holds its last picture. Once in a start, before
# the first sleep: a firmware sleep may cut the block's power, and touching it after that hangs the chip.
if [ ! -e "$stopped" ]; then
  devmem 0x1c240030 32 0x3070 || { say "couldn't stop the display, not sleeping"; exit 1; }
  echo > "$stopped"
fi

say "before $mode: $(counters)"
if echo mem > "$sys/power/state"; then result=woke; else result=refused; fi
if [ -w "$tries" ]; then echo 0 > "$tries"; fi
echo s2idle > "$sys/power/mem_sleep"
say "$result from $mode: $(counters)"

waited=0
while [ "$waited" -lt 120 ]; do
  if [ -e "$answer" ]; then say "answered, staying in rescue"; exit 0; fi
  sleep 2
  waited=$((waited + 2))
done
say "nobody answered, restarting"
# Not reboot: BusyBox's hangs on this chip, and a hang here would look like a phone that never woke. A panic does
# restart it, and no disk is mounted to be harmed.
echo 5 > "$root/proc/sys/kernel/panic"
echo c > "$root/proc/sysrq-trigger"
