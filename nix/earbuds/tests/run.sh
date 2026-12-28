#!/bin/sh
# Runs tests/check.py on a private bus. RIME_BUDS names the binary.
set -eu
here=$(dirname "$0")
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export HOME="$tmp" XDG_RUNTIME_DIR="$tmp" XDG_STATE_HOME="$tmp/state" PYTHONDONTWRITEBYTECODE=1
dbus-run-session --config-file="$here/bus.conf" -- sh -c '
  export DBUS_SYSTEM_BUS_ADDRESS="$DBUS_SESSION_BUS_ADDRESS"
  exec python3 "$0/check.py"' "$here"
