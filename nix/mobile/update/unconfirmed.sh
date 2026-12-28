# After an update: wait until somebody confirms it or unlocks the phone's screen, or else restart into fastboot, once.
set -u

root=${RIME_UPDATE_ROOT:-}
marker=$root/var/lib/rime-mobile-update/unconfirmed
limit=${RIME_UPDATE_LIMIT:-900}

declare -A locked=()
# A session that was locked and is not any more: its owner sees the screen, and touch works. One that never locked says
# nothing, because a shell that crashed looks the same.
unlocked() {
  local id rest
  while read -r id rest; do
    case $(loginctl show-session "$id" --property LockedHint --value 2> /dev/null) in
      yes) locked[$id]=1 ;;
      no) [ -z "${locked[$id]:-}" ] || return 0 ;;
    esac
  done < <(loginctl list-sessions --no-legend)
  return 1
}
uptime() { local up; read -r up _ < "$root/proc/uptime"; echo "${up%.*}"; }

echo "this update is not confirmed: fastboot follows $limit s after the start, unless the phone is unlocked first"
while [ "$(uptime)" -lt "$limit" ]; do
  [ -e "$marker" ] || { echo "confirmed"; exit 0; }
  if unlocked; then
    echo "the phone was unlocked, so the update works"
    rm -f "$marker"
    exit 0
  fi
  sleep "${RIME_UPDATE_STEP:-3}"
done
[ -e "$marker" ] || { echo "confirmed"; exit 0; }

# Without this driver the restart carries no word, and the phone would only start the same system again.
word=
for device in "$root"/sys/bus/platform/drivers/nvmem-reboot-mode/*/driver; do [ ! -e "$device" ] || word=1; done
if [ -z "$word" ]; then
  echo "nobody confirmed the update, but this kernel cannot restart into fastboot"
  exit 0
fi
echo "nobody confirmed the update; restarting into fastboot"
# Once per update, so the next start stays up for a look.
rm -f "$marker"
sync "${marker%/*}"
exec systemctl reboot --reboot-argument=bootloader
