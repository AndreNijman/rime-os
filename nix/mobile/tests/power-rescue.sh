# rescue-sleep.sh under BusyBox, against a made-up /sys.
set -u
export RIME_POWER_ROOT=$PWD/phone
root=$RIME_POWER_ROOT
failed=0
ok() { if [ "$2" = "$3" ]; then echo "ok: $1"; else echo "FAILED: $1: got '$2', not '$3'"; failed=1; fi; }

# Only programs that the rescue ramdisk has (nix/mobile/stage1). The waits are skipped.
mkdir bin
for name in sh cat grep ls mkdir rm setsid tr; do ln -s "$(command -v busybox)" "bin/$name"; done
printf '#!/bin/sh\n' > bin/sleep
printf '#!/bin/sh\necho "$*" > "%s/devmem"\n' "$root" > bin/devmem
chmod +x bin/sleep bin/devmem
PATH=$PWD/bin

fresh() {
  rm -rf "$root"
  mkdir -p "$root/sys/power" "$root/sys/class/rtc/rtc0" "$root/sys/module/gs201_sleep/parameters" \
    "$root/sys/devices/platform/system-sleep" "$root/proc/sys/kernel" "$root/proc/device-tree" "$root/dev" "$root/run"
  echo "none / rootfs rw 0 0" > "$root/proc/mounts"
  : > "$root/sys/class/rtc/rtc0/wakealarm"
  : > "$root/sys/power/state"
  printf 'google,gs201-lynx\0google,gs201\0' > "$root/proc/device-tree/compatible"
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
printf 'google,gs201-panther\0google,gs201\0' > "$root/proc/device-tree/compatible"
ok "another phone is refused" "$(try deep 60)" 1
fresh
rm "$root/sys/class/rtc/rtc0/wakealarm"
ok "no alarm is refused" "$(try deep 60)" 1
ok "and none of those slept" "$(slept)" ""

# The kernel log is a file here, so a write replaces the last one: read the end state.
fresh
echo > "$root/run/awake"
sh "$SCRIPT" deep 60 detached
ok "deep asks the kernel" "$(slept)" mem
ok "with the display stopped" "$(cat "$root/devmem")" "0x1c240030 32 0x3070"
ok "with the alarm set" "$(cat "$root/sys/class/rtc/rtc0/wakealarm")" "+60"
ok "and takes the permission back" "$(cat "$root/sys/module/gs201_sleep/parameters/deep_tries")" 0
ok "and goes back to s2idle" "$(cat "$root/sys/power/mem_sleep")" s2idle
rm "$root/devmem"
sh "$SCRIPT" deep 60 detached
ok "a second sleep leaves the display's registers alone" "$(ls "$root/devmem" 2> /dev/null)" ""
ok "an answer keeps the rescue running" "$(ls "$root/proc/sysrq-trigger" 2> /dev/null)" ""

fresh
sh "$SCRIPT" deep 60 detached
ok "silence restarts the phone" "$(cat "$root/proc/sys/kernel/panic" "$root/proc/sysrq-trigger" | tr '\n' ' ')" "5 c "
exit "$failed"
