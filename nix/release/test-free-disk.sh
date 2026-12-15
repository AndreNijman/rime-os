#!/usr/bin/env bash
# free-disk.sh with stub sudo and rm on PATH (nothing is removed): start returns before the removal ends, wait blocks
# until it has, passes on success and fails on a failed removal, a sudo that cannot run, a removal that never ends
# and a wait without a start. Run by checks.release-unit. usage: test-free-disk.sh FREE-DISK-SCRIPT
set -euo pipefail
script="$(readlink -f "${1:?usage: test-free-disk.sh FREE-DISK-SCRIPT}")"
work="$(mktemp -d)"
real_rm="$(command -v rm)"  # the stub rm below comes first on PATH
trap '"$real_rm" -rf "$work"' EXIT
mkdir -p "$work/stub"
# The stubs run under this bash: the Nix build sandbox has no /usr/bin/env.
{ echo "#!$BASH"; cat <<'SH'
[ "$1" = -n ] || { echo "sudo without -n: $*" >&2; exit 97; }
shift
[ -z "${STUB_SUDO_FAILS:-}" ] || { echo "sudo: a password is required" >&2; exit 1; }
exec "$@"
SH
} > "$work/stub/sudo"
{ echo "#!$BASH"; cat <<'SH'
echo "$*" >> "$STUB_LOG"
[ ! -e "$STUB_GATE" ] || while [ -e "$STUB_GATE" ]; do sleep 0.2; done
exit "${STUB_RM_RC:-0}"
SH
} > "$work/stub/rm"
chmod +x "$work/stub/sudo" "$work/stub/rm"
pass=0
run_() { timeout 60 "$BASH" "$script" "$@"; }  # a start that blocks on the removal is a failure, not a hang
fail() { echo "FAIL: $*"; exit 1; }
case_() { # NAME: a fresh RUNNER_TEMP per case
    rt="$work/$1"; mkdir -p "$rt"
    export RUNNER_TEMP="$rt" STUB_LOG="$rt/rm.log" STUB_GATE="$rt/gate" PATH="$work/stub:$PATH"
}

case_ ok
touch "$STUB_GATE"
timeout 10 "$BASH" "$script" start > "$RUNNER_TEMP/start.out" 2>&1 || fail "start failed or waited for the removal"
[ ! -s "$RUNNER_TEMP/free-disk/rc" ] || fail "the removal finished before start returned: start blocked"
run_ start > /dev/null 2>&1 && fail "a second start was accepted"
( sleep 1; "$real_rm" -f "$STUB_GATE" ) &
FREE_DISK_WAIT=30 run_ wait > "$RUNNER_TEMP/wait.out" 2>&1 || fail "wait failed: $(cat "$RUNNER_TEMP/wait.out")"
grep -qF -- "-rf -- /usr/share/dotnet /usr/local/lib/android" "$STUB_LOG" || fail "rm was not asked for the toolchains"
grep -qF "free-disk: done" "$RUNNER_TEMP/wait.out" || fail "wait did not say it finished"
pass=$((pass + 1))

case_ rm-fails
STUB_RM_RC=1 run_ start > /dev/null 2>&1
FREE_DISK_WAIT=30 run_ wait > "$RUNNER_TEMP/wait.out" 2>&1 && fail "a failed removal passed"
grep -qF "failed (exit 1)" "$RUNNER_TEMP/wait.out" || fail "a failed removal was not named: $(cat "$RUNNER_TEMP/wait.out")"
pass=$((pass + 1))

case_ no-sudo
STUB_SUDO_FAILS=1 run_ start > /dev/null 2>&1
FREE_DISK_WAIT=30 run_ wait > "$RUNNER_TEMP/wait.out" 2>&1 && fail "a sudo that cannot run passed"
grep -qF "a password is required" "$RUNNER_TEMP/wait.out" || fail "sudo's refusal was not shown"
pass=$((pass + 1))

case_ never-ends
touch "$STUB_GATE"
run_ start > /dev/null 2>&1
FREE_DISK_WAIT=2 run_ wait > "$RUNNER_TEMP/wait.out" 2>&1 && fail "a removal that never ended passed"
grep -qF "did not finish in 2 s" "$RUNNER_TEMP/wait.out" || fail "the time limit was not named"
"$real_rm" -f "$STUB_GATE"
pass=$((pass + 1))

case_ no-start
run_ wait > "$RUNNER_TEMP/wait.out" 2>&1 && fail "wait without start passed"
pass=$((pass + 1))

run_ bogus > /dev/null 2>&1 && fail "an unknown verb passed"
wait
echo "test-free-disk: $pass cases passed"
