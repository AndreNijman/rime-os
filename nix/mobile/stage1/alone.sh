# For a rescue that nobody may be beside: back to fastboot when it has been left alone for ten minutes, and a restart by
# the chip's watchdog if the kernel itself hangs. In the image's /tools, where /init looks for it (mkRescueSet's tools).
# `touch /run/stay` in the rescue shell keeps the phone here; the watchdog stays on.
say() { echo "rime: $*" > /dev/kmsg; }

limit=$(tr ' ' '\n' < /proc/cmdline | sed -n 's/^rime\.alone=//p')
limit=${limit:-600}

if [ -c /dev/watchdog0 ]; then
  (
    # Left open on purpose: if this stops, so does the feeding.
    exec 9> /dev/watchdog0
    while :; do
      echo >&9
      sleep 3
    done
  ) &
  say "the watchdog restarts the phone if the kernel hangs"
else
  say "no watchdog"
fi

say "left alone, this goes to fastboot in $limit s; touch /run/stay to keep it"
waited=0
while [ "$waited" -lt "$limit" ]; do
  sleep 5
  waited=$((waited + 5))
  # Counts from the start again once the file is gone.
  [ ! -e /run/stay ] || waited=0
done
say "left alone, going to fastboot"
sleep 1
reboot-to bootloader
