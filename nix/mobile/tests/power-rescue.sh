# rescue-sleep.sh under BusyBox, against a made-up /sys.
set -u
export RIME_POWER_ROOT=$PWD/phone
root=$RIME_POWER_ROOT
failed=0
ok() { if [ "$2" = "$3" ]; then echo "ok: $1"; else echo "FAILED: $1: got '$2', not '$3'"; failed=1; fi; }

# Only programs that the rescue ramdisk has (nix/mobile/stage1). The waits are skipped, and a restart is only written down.
mkdir bin
for name in sh cat grep ls mkdir rm setsid; do ln -s "$(command -v busybox)" "bin/$name"; done
printf '#!/bin/sh\n' > bin/sleep
printf '#!/bin/sh\necho "$*" >> "%s/restarted"\n' "$root" > bin/reboot
chmod +x bin/sleep bin/reboot
PATH=$PWD/bin

fresh() {
  rm -rf "$root"
  mkdir -p "$root/sys/power" "$root/sys/class/rtc/rtc0" "$root/sys/module/gs201_sleep/parameters" \
    "$root/sys/devices/platform/system-sleep" "$root/proc" "$root/dev" "$root/run"
  echo "none / rootfs rw 0 0" > "$root/proc/mounts"
  : > "$root/sys/class/rtc/rtc0/wakealarm"
  : > "$root/sys/power/state"
  echo 0 > "$root/sys/module/gs201_sleep/parameters/deep_tries"
  echo 7 > "$root/sys/devices/platform/system-sleep/sleeps"
}
try() { sh "$SCRIPT" "$@" > /dev/null 2>&1; echo $?; }
slept() { cat "$root/sys/power/state"; }

fresh
ok "an unknown mode is refused" "$(try hibernate 60)" 1
ok "a short sleep is refused" "$(try deep 10)" 1
echo "/dev/sda1 /data ext4 rw 0 0" >> "$root/proc/mounts"
ok "a mounted disk is refused" "$(try deep 60)" 1
fresh
rm "$root/sys/module/gs201_sleep/parameters/deep_tries"
ok "deep without the driver is refused" "$(try deep 60)" 1
fresh
rm "$root/sys/class/rtc/rtc0/wakealarm"
ok "no alarm is refused" "$(try deep 60)" 1
ok "and none of those slept" "$(slept)" ""

# The kernel log is a file here, so a write replaces the last one: read the end state.
fresh
echo > "$root/run/awake"
sh "$SCRIPT" deep 60 detached
ok "deep asks the kernel" "$(slept)" mem
ok "with the alarm set" "$(cat "$root/sys/class/rtc/rtc0/wakealarm")" "+60"
ok "and takes the permission back" "$(cat "$root/sys/module/gs201_sleep/parameters/deep_tries")" 0
ok "and goes back to s2idle" "$(cat "$root/sys/power/mem_sleep")" s2idle
ok "an answer keeps the rescue running" "$(ls "$root/restarted" 2> /dev/null)" ""

fresh
sh "$SCRIPT" deep 60 detached
ok "silence restarts the phone" "$(cat "$root/restarted")" -f
exit "$failed"
