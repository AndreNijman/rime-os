#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  test-rime-greet-context.sh — the login screen's power key, measured on the
#  SHIPPED files/desktop/rime-greet/GreetContext.qml: when it takes logind's
#  handle-power-key lock, when it lets it go and takes it again, and that a
#  power action happens only from the open menu.
#
#  GreetContext needs Quickshell, which qmltestrunner does not have, so
#  tests/greet-stubs stands in for the three modules it imports
#  (Quickshell, Quickshell.Io, Quickshell.Services.Greetd). The stubs run
#  nothing: a Process records what it was asked to run, and the fixture
#  (tests/greet-context-test.qml) decides when it prints and when it exits.
#  Like Quickshell's own, a stub Process asked to stop keeps `running` true
#  until it has exited. The stubs carry only the members the context uses; one
#  Quickshell does not have would test the context against an API it cannot
#  call.
#
#  Real: GreetContext.qml and power.js, staged byte for byte and checked.
#  Headless: `-platform offscreen`, no display, no greetd, no systemctl.
#
#  Run from anywhere: ./tests/test-rime-greet-context.sh
#  Its mutants: ./tests/mutate-greet-power.sh
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
pipe_has() { grep "$@" >/dev/null; }
set +e

cd "$(dirname "$0")" || exit 2
ROOT="$(cd .. && pwd)"

CONTEXT="$ROOT/files/desktop/rime-greet/GreetContext.qml"
POWERJS="$ROOT/files/desktop/rime-greet/power.js"
FIXTURE="$ROOT/tests/greet-context-test.qml"
STUBS="$ROOT/tests/greet-stubs"
for f in "$CONTEXT" "$POWERJS" "$FIXTURE" "$STUBS/Quickshell/qmldir"; do
    [ -e "$f" ] || { echo "FATAL: cannot find $f" >&2; exit 2; }
done

pass=0; fail=0; skip=0
ok()  { printf 'PASS  %s\n' "$1"; pass=$((pass + 1)); }
bad() { printf 'FAIL  %s%s\n' "$1" "${2:+  — $2}"; fail=$((fail + 1)); }
finish() {
    printf '\nrime-greet-context: %d passed, %d failed, %d skipped\n' "$pass" "$fail" "$skip"
    [ "$fail" -eq 0 ]
}

runner=""
for c in qmltestrunner-qt6 qmltestrunner \
         /usr/lib64/qt6/bin/qmltestrunner /usr/lib/qt6/bin/qmltestrunner; do
    if command -v "$c" >/dev/null 2>&1; then runner="$c"; break; fi
done
if [ -z "$runner" ]; then
    echo "SKIP: qmltestrunner not installed (qt6-qtdeclarative-devel)"
    printf '\nrime-greet-context: 0 passed, 0 failed, 1 skipped\n'
    exit 0
fi

STAGE="$(mktemp -d "${TMPDIR:-/tmp}/rime-greet-context.XXXXXX")" || exit 2
cleanup() { rm -rf "$STAGE"; }
trap cleanup EXIT INT TERM

cp "$CONTEXT" "$STAGE/GreetContext.qml"        || exit 2
cp "$POWERJS" "$STAGE/power.js"                || exit 2
cp "$FIXTURE" "$STAGE/tst_greet_context.qml"   || exit 2

printf '── the staged context is the shipped one ──\n'
sum_of() { sha256sum < "$1" | cut -d' ' -f1; }
for pair in "GreetContext.qml:$CONTEXT" "power.js:$POWERJS"; do
    name="${pair%%:*}"; src="${pair#*:}"
    if [ "$(sum_of "$src")" = "$(sum_of "$STAGE/$name")" ]; then
        ok "$name staged byte for byte"
    else
        bad "$name staged byte for byte" "the staged copy differs from the shipped file"
        finish; exit 1
    fi
done

printf '\n── the power key, on the shipped context ──\n'
out="$(env -u WAYLAND_DISPLAY -u DISPLAY -u HYPRLAND_INSTANCE_SIGNATURE \
        QT_QPA_PLATFORM=offscreen \
        timeout 180 "$runner" -platform offscreen -import "$STUBS" \
        -input "$STAGE/tst_greet_context.qml" 2>&1)"
status=$?
printf '%s\n' "$out" | grep -E "^(PASS|FAIL!|SKIP|XFAIL|Totals)" || true

if printf '%s\n' "$out" | pipe_has -E "is not a type|module .* is not installed|Cannot assign|Required property|is not ready"; then
    printf '%s\n' "$out" | tail -25
    bad "the staged context loads" "GreetContext.qml did not build against the stubs"
    finish; exit 1
fi
ok "the staged context loads"

totals="$(printf '%s\n' "$out" | grep -m1 '^Totals:')"
if [ -z "$totals" ]; then
    printf '%s\n' "$out" | tail -25
    bad "the fixture runs to completion" "no Totals line"
    finish; exit 1
fi
n_pass="$(printf '%s' "$totals" | sed -E 's/.*Totals: ([0-9]+) passed.*/\1/')"
n_fail="$(printf '%s' "$totals" | sed -E 's/.*, ([0-9]+) failed.*/\1/')"

# Exact: initTestCase + the test functions + cleanupTestCase.
EXPECT_TESTS=13
if [ $(( n_pass + n_fail )) -eq "$EXPECT_TESTS" ]; then
    ok "all $EXPECT_TESTS fixture test functions ran"
else
    bad "all $EXPECT_TESTS fixture test functions ran" "$(( n_pass + n_fail )) ran ($totals)"
fi
if [ "$n_fail" -eq 0 ]; then
    ok "every power-key assertion on the context holds ($n_pass passed)"
else
    printf '%s\n' "$out" | grep -A3 '^FAIL!' | head -60
    bad "every power-key assertion on the context holds" "$n_fail failed"
fi
if [ "$status" -ne 0 ] && [ "$n_fail" -eq 0 ]; then
    bad "the runner exited cleanly" "exit $status with no failing assertion"
fi
finish
