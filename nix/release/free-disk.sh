#!/usr/bin/env bash
# Free a hosted runner's disk for a release job without making the job wait for it first.
#
#   free-disk.sh start   removes the preinstalled toolchains no release job uses, as root, in the background, and
#                        returns at once
#   free-disk.sh wait    blocks until that removal has finished, and fails unless it succeeded; then prints df
#
# The removal took 54-182 s per job in run 49438613441 (a leg: 1-3 min of a 5-8 min job). Started first, it overlaps
# the Nix install, the artifact downloads and the evaluation; `wait` goes right before the first step that needs the
# space. The result is the one the old blocking step gave (111 GB free after it, 94 GB after a leg's build, same
# run), and a removal that fails still fails the job, at `wait`.
# State: $RUNNER_TEMP/free-disk (rc appears, written atomically, only once rm returned; log holds rm's output).
set -euo pipefail

DIRS=(/usr/share/dotnet /usr/local/lib/android /opt/ghc /opt/hostedtoolcache/CodeQL /usr/local/.ghcup
      /usr/share/swift /usr/local/share/boost)
state="${RUNNER_TEMP:?free-disk: RUNNER_TEMP is not set}/free-disk"

case "${1:-}" in
    start)
        [ ! -e "$state" ] || { echo "free-disk: started already ($state exists)" >&2; exit 1; }
        mkdir -p "$state"
        df -h /
        # A session of its own with stdio on files: the step returns while rm runs, and nothing holds its output open.
        # A sudo that cannot run (it asks for a password) is a failure with an exit status too, never a missing rc.
        # shellcheck disable=SC2016 # expanded by the inner shell, on purpose
        setsid bash -c 'rc=0; sudo -n rm -rf -- "${@:2}" || rc=$?; echo "$rc" > "$1.tmp" && mv "$1.tmp" "$1"' \
            free-disk "$state/rc" "${DIRS[@]}" < /dev/null > "$state/log" 2>&1 &
        echo "free-disk: removing ${DIRS[*]} in the background (pid $!)"
        ;;
    wait)
        [ -d "$state" ] || { echo "::error::free-disk: wait without start ($state is missing)"; exit 1; }
        limit="${FREE_DISK_WAIT:-900}"
        t0=$SECONDS
        until [ -s "$state/rc" ]; do
            [ $((SECONDS - t0)) -lt "$limit" ] || { echo "::error::free-disk: the removal did not finish in ${limit} s"; exit 1; }
            sleep 2
        done
        rc="$(cat "$state/rc")"
        if [ "$rc" != 0 ]; then
            echo "::error::free-disk: removing the preinstalled toolchains failed (exit $rc)"
            cat "$state/log"
            exit 1
        fi
        echo "free-disk: done; waited $((SECONDS - t0)) s for it here"
        df -h / "$RUNNER_TEMP"
        ;;
    *)
        echo "usage: free-disk.sh start|wait" >&2
        exit 2
        ;;
esac
