# The start of a script that brings up hardware which can hang the phone (./package.nix puts the two together).
#
# `begin` leaves a marker on disk before the first step and `finish` removes it, so a start that never finished is
# found by the next one, which then leaves that hardware off. `--retry` tries again.
# The script sets `name` (as in name=rime-wifi) and then calls guard "$@".

root=${RIME_START_ROOT:-}
tick=${RIME_START_TICK:-0.2}

log() { echo "$name: $*"; }
guard() {
  state=$root/var/lib/${name:?}
  marker=$state/started
  case ${1:-} in
    '') ;;
    --retry) rm -f "$marker" ;;
    *)
      echo "usage: $name-start [--retry]" >&2
      exit 2
      ;;
  esac
}
begin() {
  if [[ -e $marker ]]; then
    log "the last start never finished, so this stays off. Read that start's log (journalctl -b -1), then try again with: $name-start --retry"
    exit 1
  fi
  mkdir -p "$state"
  date -Is > "$marker"
  sync -f "$marker"
}
finish() {
  rm -f "$marker"
  sync -f "$state"
}
fail() {
  log "$*"
  finish
  exit 1
}
# wait_for TRIES COMMAND...
wait_for() {
  local tries=$1
  shift
  for ((; tries > 0; tries--)); do
    "$@" && return 0
    sleep "$tick"
  done
  return 1
}
load() {
  local module
  for module; do
    modprobe "$module" || fail "$module did not load"
  done
}
