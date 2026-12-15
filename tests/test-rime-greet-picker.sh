#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  test-rime-greet-picker.sh — the login screen's session picker: a logo to the
#  left of each session's name, laid out and swapped the way the owner asked.
#
#  Builds the SHIPPED files/desktop/rime-greet/GreetSurface.qml under
#  qmltestrunner on the offscreen platform, beside tests/greet-picker-test.qml
#  and the vendored logos (files/desktop/rime-greet/session-icons), and reads
#  positions, sizes and image status off the live items. Nothing here opens a
#  window, starts a compositor or talks to greetd.
#
#  Then it proves the assertions can fail: six mutants of the surface, each a
#  one-line change that breaks one promise, must each make the fixture fail.
#    no-generic   a session with no logo shows nothing (a gap)
#    async-logo   the logo loads asynchronously (a frame with the new name and
#                 no logo)
#    logo-right   the logo is drawn to the right of the name
#    box-follows  the picker's box follows the current name's width (the arrows
#                 jump while cycling)
#    speck        the logo is sized off the capitals again (14 px beside a
#                 20 px line: a speck)
#    row-grows    the picker's box is padded taller than its arrows (the row
#                 grows and everything centred on it moves)
#
#  Needs qmltestrunner (qt6-qtdeclarative-devel), Qt's SVG image plugin
#  (qt6-qtsvg) and python3 (the mutants). Without the runner it SKIPs; CI
#  treats that as not run.
#
#  Run from anywhere: ./tests/test-rime-greet-picker.sh
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
pipe_has() { grep "$@" >/dev/null; }
set +e

cd "$(dirname "$0")" || exit 2
ROOT="$(cd .. && pwd)"

SURFACE="$ROOT/files/desktop/rime-greet/GreetSurface.qml"
FIXTURE="$ROOT/tests/greet-picker-test.qml"
ICONS="$ROOT/files/desktop/rime-greet/session-icons"
for f in "$SURFACE" "$FIXTURE" "$ICONS/niri.svg" "$ICONS/hyprland.svg"; do
    [ -f "$f" ] || { echo "FATAL: cannot find $f" >&2; exit 2; }
done

pass=0; fail=0; skip=0
ok()  { printf 'PASS  %s\n' "$1"; pass=$((pass + 1)); }
bad() { printf 'FAIL  %s%s\n' "$1" "${2:+  — $2}"; fail=$((fail + 1)); }
section() { printf '\n── %s ──\n' "$1"; }
finish() {
    printf '\nrime-greet-picker: %d passed, %d failed, %d skipped\n' "$pass" "$fail" "$skip"
    [ "$fail" -eq 0 ]
}

runner=""
for c in qmltestrunner-qt6 qmltestrunner \
         /usr/lib64/qt6/bin/qmltestrunner /usr/lib/qt6/bin/qmltestrunner; do
    if command -v "$c" >/dev/null 2>&1; then runner="$c"; break; fi
done
if [ -z "$runner" ]; then
    echo "SKIP: qmltestrunner not installed (qt6-qtdeclarative-devel)"
    exit 0
fi

WORK="$(mktemp -d "${TMPDIR:-/tmp}/rime-greet-picker.XXXXXX")" || exit 2
cleanup() { rm -rf "$WORK"; }
trap cleanup EXIT INT TERM

# stage <dir> <surface file>: a tree qmltestrunner can run.
stage() {
    mkdir -p "$1/icons" || return 1
    cp "$2" "$1/GreetSurface.qml" || return 1
    cp "$FIXTURE" "$1/tst_greet_picker.qml" || return 1
    cp "$ICONS"/*.svg "$1/icons/" || return 1
}

# run_fixture <dir>: sets RUN_OUT (the runner's output), RUN_TOTALS, RUN_PASS, RUN_FAIL.
run_fixture() {
    RUN_OUT="$(env -u WAYLAND_DISPLAY -u DISPLAY -u HYPRLAND_INSTANCE_SIGNATURE \
            QT_QPA_PLATFORM=offscreen \
            QT_LOGGING_RULES="qt.qml.binding.removal.info=false" \
            timeout 120 "$runner" -platform offscreen -input "$1/tst_greet_picker.qml" 2>&1)"
    RUN_TOTALS="$(printf '%s\n' "$RUN_OUT" | grep -m1 '^Totals:')"
    RUN_PASS="$(printf '%s' "$RUN_TOTALS" | sed -nE 's/.*Totals: ([0-9]+) passed.*/\1/p')"
    RUN_FAIL="$(printf '%s' "$RUN_TOTALS" | sed -nE 's/.*, ([0-9]+) failed.*/\1/p')"
}

section "the picker on the shipped surface"
stage "$WORK/shipped" "$SURFACE" || { bad "the shipped tree stages"; finish; exit 1; }
sum_of() { sha256sum < "$1" | cut -d' ' -f1; }
if [ "$(sum_of "$SURFACE")" = "$(sum_of "$WORK/shipped/GreetSurface.qml")" ]; then
    ok "GreetSurface.qml staged byte for byte"
else
    bad "GreetSurface.qml staged byte for byte"; finish; exit 1
fi

run_fixture "$WORK/shipped"
printf '%s\n' "$RUN_OUT" | grep -E "^(PASS|FAIL!|SKIP|XFAIL|QWARN|Totals)" || true
if printf '%s\n' "$RUN_OUT" | pipe_has -E "is not a type|module .* is not installed|Cannot assign|Required property"; then
    printf '%s\n' "$RUN_OUT" | tail -25
    bad "the staged tree loads" "GreetSurface.qml did not build under qmltestrunner"
    finish; exit 1
fi
ok "the staged tree loads"
if [ -z "$RUN_TOTALS" ]; then
    printf '%s\n' "$RUN_OUT" | tail -25
    bad "the fixture runs to completion" "no Totals line"; finish; exit 1
fi
ok "the fixture runs to completion"

# Ten test functions, plus the initTestCase and cleanupTestCase TestCase counts.
EXPECT_TESTS=12
n_ran=$(( RUN_PASS + RUN_FAIL ))
if [ "$n_ran" -eq "$EXPECT_TESTS" ]; then
    ok "all $EXPECT_TESTS fixture functions ran"
else
    bad "all $EXPECT_TESTS fixture functions ran" "$n_ran ran ($RUN_TOTALS)"
fi
if [ "$RUN_FAIL" = 0 ]; then
    ok "every picker assertion holds ($RUN_PASS passed)"
else
    printf '%s\n' "$RUN_OUT" | grep -A3 '^FAIL!' | head -60
    bad "every picker assertion holds" "$RUN_FAIL failed"
fi

section "each mutant of the surface makes the fixture fail"
# mutant <name> <the test that must fail> <python replace pair, from and to>
mutant() {
    local name="$1" must="$2" from="$3" to="$4" dir="$WORK/mutant-$1"
    mkdir -p "$dir"
    if ! python3 - "$SURFACE" "$dir/surface.qml" "$from" "$to" <<'PY'
import sys
src = open(sys.argv[1], encoding="utf-8").read()
if src.count(sys.argv[3]) != 1:
    sys.exit("the mutant's anchor occurs %d times" % src.count(sys.argv[3]))
open(sys.argv[2], "w", encoding="utf-8").write(src.replace(sys.argv[3], sys.argv[4]))
PY
    then
        bad "mutant $name applies to the shipped surface" "its anchor moved"
        return
    fi
    stage "$dir" "$dir/surface.qml"
    run_fixture "$dir"
    if [ -n "$RUN_TOTALS" ] && [ "${RUN_FAIL:-0}" -gt 0 ] \
       && printf '%s\n' "$RUN_OUT" | pipe_has -E "^FAIL! +: (qmltestrunner::)?greet-picker::$must\(\)"; then
        ok "mutant $name fails the fixture ($must)"
    else
        printf '%s\n' "$RUN_OUT" | grep -E "^(FAIL!|Totals)" | head -10
        bad "mutant $name fails the fixture ($must)" "${RUN_TOTALS:-no Totals line}"
    fi
}

mutant no-generic test_021_no_logo_gets_the_generic_icon \
    'visible: sessionLogo.status !== Image.Ready' 'visible: false'
mutant async-logo test_020_name_and_logo_change_together \
    'asynchronous: false' 'asynchronous: true'
mutant logo-right test_010_the_logo_is_left_of_the_name \
    "                    x: 0
                    // Centred on the capitals" \
    "                    x: sessionLabel.x + sessionLabel.implicitWidth + root.sessionIconGap
                    // Centred on the capitals"
mutant box-follows test_013_arrows_do_not_move_between_sessions \
    '+ Math.max(root._widestSessionName(), sessionLabel.implicitWidth))' \
    '+ sessionLabel.implicitWidth)'
mutant speck test_011_logo_size_and_vertical_centre_follow_the_capitals \
    'Math.max(12, Math.round(sessionLabel.implicitHeight))' \
    'Math.max(12, Math.round(root.sessionCapHeight * 1.3))'
mutant row-grows test_014_the_logo_moves_nothing_else \
    'height: Math.max(sessionLabel.implicitHeight, root.sessionIconSize)' \
    'height: Math.max(sessionLabel.implicitHeight, root.sessionIconSize) + 12'

finish
