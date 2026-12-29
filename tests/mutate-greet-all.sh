#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  mutate-greet-all.sh — mutate-greet-power.sh, in shards, and
#  mutate-greet-atspi.sh, side by side. One after the other they took 290 s,
#  the longest step of pull-request validation (2026-12-29).
#
#  Each runs in a copy of the checkout of its own, so no mutant sees another's
#  edit, and each proves its suites green in that copy before its first mutant.
#  It passes only when every run ended well and the mutants caught add up to
#  the mutants written in the two scripts, counted here from their text: one
#  that no shard took fails it.
#
#      ./tests/mutate-greet-all.sh [SHARDS]     (default 3; clean checkout)
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2
shards="${1:-3}"
case "$shards" in '' | *[!0-9]* | 0*) echo "usage: mutate-greet-all.sh [SHARDS]" >&2; exit 2 ;; esac

work="$(mktemp -d "${TMPDIR:-/tmp}/mutate-greet.XXXXXX")" || exit 2
trap 'rm -rf "$work"' EXIT

pids=(); names=()
start() { # start <name> <command...>: in its own copy of the tree, with its own TMPDIR
    local name="$1"; shift
    mkdir -p "$work/$name/tmp" && cp -a . "$work/$name/tree" || exit 2
    ( cd "$work/$name/tree" && TMPDIR="$work/$name/tmp" exec "$@" ) > "$work/$name/log" 2>&1 &
    pids+=("$!"); names+=("$name")
}
for ((k = 1; k <= shards; k++)); do
    start "power-$k-of-$shards" ./tests/mutate-greet-power.sh "$k/$shards"
done
start atspi ./tests/mutate-greet-atspi.sh

rc=0; caught=0
for i in "${!pids[@]}"; do
    wait "${pids[i]}"; one=$?
    log="$work/${names[i]}/log"
    echo "── ${names[i]} (exit $one) ──"
    cat "$log"
    [ "$one" -eq 0 ] || rc=1
    n="$(sed -nE 's/^mutants applied=([0-9]+), failed-to-apply=0, caught=\1, SURVIVED=0$/\1/p' "$log")"
    case "$n" in
        '' | *[!0-9]*) echo "${names[i]}: no single line that says every mutant was caught" >&2; rc=1 ;;
        *) caught=$((caught + n)) ;;
    esac
done

written="$(cat tests/mutate-greet-power.sh tests/mutate-greet-atspi.sh | grep -cE '^mutate [A-Z][0-9]+ ')"
printf 'greeter mutants: written=%d, caught=%d\n' "$written" "$caught"
[ "$written" -gt 0 ] && [ "$caught" -eq "$written" ] || { echo "not every mutant written was caught" >&2; rc=1; }
exit "$rc"
