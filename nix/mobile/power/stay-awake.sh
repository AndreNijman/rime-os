# Keep the phone awake while it has no screen session. logind calls a system without sessions idle, so it would sleep
# in the middle of a boot, and again and again after the shell has crashed, with nothing there to turn the screen on.

has_screen() {
  local id type state
  while read -r id _; do
    { read -r type; read -r state; } < <(loginctl show-session "$id" --value -p Type -p State 2> /dev/null) || continue
    # Both orders: loginctl prints properties in its own.
    case "$type $state" in
      *closing*) ;;
      *wayland*) return 0 ;;
    esac
  done < <(loginctl list-sessions --no-legend)
  return 1
}

holder=
update() {
  if has_screen; then
    if [ -n "$holder" ]; then
      kill "$holder"
      wait "$holder" || true
      holder=
    fi
  elif [ -z "$holder" ]; then
    systemd-inhibit --what=idle --who=rime --why="the phone has no screen session" sleep infinity &
    holder=$!
  fi
}

# Asleep between events. The first look comes before the listener too, because a boot can't wait for it.
update
while read -r line; do
  case $line in
    *Monitoring* | *Member=Session*) update ;;
  esac
done < <(busctl --system monitor \
  --match="type='signal',sender='org.freedesktop.login1',interface='org.freedesktop.login1.Manager',member='SessionNew'" \
  --match="type='signal',sender='org.freedesktop.login1',interface='org.freedesktop.login1.Manager',member='SessionRemoved'" 2>&1)
exit 1
