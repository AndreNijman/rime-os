#!/usr/bin/env bash
# run.sh COMMAND...: COMMAND with a home, a session bus and an unlocked keyring of its own. The session bus is its
# system bus as well, so what logind would do is the test's to play.
set -euo pipefail
HOME=$(mktemp -d)
export HOME
mkdir -m700 "$HOME/run"
export XDG_RUNTIME_DIR=$HOME/run XDG_CONFIG_HOME=$HOME/config XDG_DATA_HOME=$HOME/data XDG_CACHE_HOME=$HOME/cache
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY all_proxy ALL_PROXY
# shellcheck disable=SC2016
exec dbus-run-session --config-file="${DBUS_SESSION_CONF:?}" -- sh -c '
  export DBUS_SYSTEM_BUS_ADDRESS=$DBUS_SESSION_BUS_ADDRESS
  printf "x\n" | gnome-keyring-daemon --unlock --components=secrets >/dev/null 2>&1
  exec "$@"' sh "$@"
