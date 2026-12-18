#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  mutate-gaming-discord.sh — prove "stop ends the helper and Equibop" in
#  tests/test-rime-gaming-discord.sh catches the two start-up gaps
#  rime-gaming-discord closes, and that the shipped order holds when start-up
#  is slow.
#
#  `stop` finds the helper through its pidfile and asks it with SIGTERM. Each
#  mutant reopens one gap and widens it with a 0.5 s sleep, which is what a
#  loaded runner does to it occasionally:
#    pidfile-after-launch   the pidfile is written after Equibop starts, so a
#                           `stop` in between finds nothing and returns.
#    handler-after-launch   the TERM handler goes in after Equibop starts, so a
#                           TERM in between ends the helper by default action
#                           and Equibop is left running.
#  Each must turn that assertion red. The controls put the same sleep into the
#  shipped order, just before and just after Equibop starts, and the suite must
#  stay green. All four must run, or this script fails.
#
#  Mutants are applied to a copy (HELPER=); the tree is never edited. A mutant
#  whose anchor is gone counts as a failure of this script: it would prove
#  nothing.  Run from anywhere:  ./tests/mutate-gaming-discord.sh
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="${ROOT}/files/system/libexec/rime-gaming-discord"
SUITE="${ROOT}/tests/test-rime-gaming-discord.sh"
NAME="stop ends the helper and Equibop, the owner still running"

WORK="$(mktemp -d "${TMPDIR:-/tmp}/mutate-gaming-discord-XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

failures=0
ran=0

# make NAME FIND REPLACE: a copy of the helper with FIND (exactly once)
# replaced by REPLACE, printed as a path; fails when the anchor is not there.
make() {
    python3 - "$SRC" "${WORK}/$1" "$2" "$3" <<'EOF' || return 1
import sys
src, out, find, repl = sys.argv[1:]
text = open(src).read()
if text.count(find) != 1:
    sys.exit("anchor found %d times, expected once" % text.count(find))
open(out, "w").write(text.replace(find, repl))
EOF
    printf '%s\n' "${WORK}/$1"
}

# expect red|green NAME FIND REPLACE
expect() {
    local want=$1 name=$2 copy out got
    if ! copy=$(make "$name" "$3" "$4"); then
        echo "FAIL  ${name}: anchor gone, nothing tested"; failures=$((failures + 1)); return
    fi
    out=$(HELPER="$copy" "$SUITE" 2>&1)
    ran=$((ran + 1))
    if grep -qxF "FAIL  ${NAME}" <<<"$out"; then got=red; else got=green; fi
    if [ "$want" = green ] && ! grep -q ', 0 failed$' <<<"$out"; then got=red; fi
    if [ "$got" = "$want" ]; then
        echo "PASS  ${name}: ${got}"
    else
        echo "FAIL  ${name}: expected ${want}, got ${got}"
        grep -A1 '^FAIL' <<<"$out" | sed 's/^/      /'
        failures=$((failures + 1))
    fi
}

LAUNCHED='            out.close()
'
HANDLERS='    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, on_signal)
'
EARLY_PIDFILE='    write_pidfile(me)
'

# Mutant 1: no pidfile until after the launch (and a slow launch).
copy=$(make step1 "$EARLY_PIDFILE" '') || { echo "FAIL  pidfile-after-launch: anchor gone"; failures=$((failures + 1)); copy=; }
if [ -n "$copy" ]; then
    SRC="$copy" expect red pidfile-after-launch "$LAUNCHED" "${LAUNCHED}        time.sleep(0.5)
        write_pidfile(me)
"
fi

# Mutant 2: the TERM handler installed only after the launch.
copy=$(make step2 "$HANDLERS" '') || { echo "FAIL  handler-after-launch: anchor gone"; failures=$((failures + 1)); copy=; }
if [ -n "$copy" ]; then
    SRC="$copy" expect red handler-after-launch "$LAUNCHED" "${LAUNCHED}        time.sleep(0.5)
        for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(s, on_signal)
"
fi

# Controls: the shipped order with the same sleep before and after the launch.
expect green slow-before-launch "$EARLY_PIDFILE" "${EARLY_PIDFILE}    time.sleep(0.5)
"
expect green slow-after-launch "$LAUNCHED" "${LAUNCHED}        time.sleep(0.5)
"

# Fail closed: every mutant and control above must have run the suite.
if [ "$ran" != 4 ]; then
    echo "FAIL  ${ran} of 4 mutants and controls ran"; failures=$((failures + 1))
fi
if [ "$failures" = 0 ]; then echo "mutate-gaming-discord: all verdicts as expected"; exit 0; fi
echo "mutate-gaming-discord: ${failures} wrong verdict(s)"; exit 1
