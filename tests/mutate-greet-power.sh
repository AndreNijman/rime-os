#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  mutate-greet-power.sh — prove the power-menu assertions in
#  tests/greet-a11y-test.qml (run by test-rime-greet-a11y.sh) can fail.
#
#  Each mutant changes ONE rule of the login screen's power menu
#  (GreetSurface.qml "Power menu", power.js) and a NAMED test function must go
#  red. A mutant whose anchor is gone counts as a failure of this script, not a
#  pass: it would prove nothing. The VM-level mutants (the lock itself, its
#  heartbeat, its holder, the surface gate) are passthru.mutants of
#  checks.greet-power-key (nix/tests/greet-power-key.nix).
#
#  Same harness rules as mutate-greet-atspi.sh: restores are `git checkout --`,
#  and the file set is compared against HEAD after every mutate and restore.
#  Run it on a clean checkout: ./tests/mutate-greet-power.sh
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
pipe_has() { grep "$@" >/dev/null; }
cd "$(dirname "$0")/.." || exit 2

SURFACE="files/desktop/rime-greet/GreetSurface.qml"
POWERJS="files/desktop/rime-greet/power.js"
FILES="$SURFACE $POWERJS"
SUITE="./tests/test-rime-greet-a11y.sh"

applied=0; noapply=0; caught=0; survived=0

tree_clean() { [ -z "$(git diff --name-only -- $FILES 2>/dev/null)" ]; }

restore() {
    git checkout -- $FILES 2>/dev/null
    if ! tree_clean; then
        echo "ABORT: the tree is still dirty after restore; verdicts would be meaningless" >&2
        exit 3
    fi
}

# A clean environment, keeping only where Qt is (on NixOS the QML modules and
# plugins are found through these, not through a system prefix).
run_suite() {
    env -i HOME="$HOME" PATH="$PATH" USER="${USER:-$(id -un)}" TMPDIR="${TMPDIR:-/tmp}" \
        ${QML_IMPORT_PATH:+QML_IMPORT_PATH="$QML_IMPORT_PATH"} \
        ${QT_PLUGIN_PATH:+QT_PLUGIN_PATH="$QT_PLUGIN_PATH"} \
        "$SUITE" 2>&1
}

# mutate <id> <file> <from> <to> <test function that must go red>
mutate() {
    local id="$1" file="$2" from="$3" to="$4" want="$5"
    if ! tree_clean; then echo "ABORT: tree dirty BEFORE $id" >&2; exit 3; fi
    if ! grep -qF -- "$from" "$file"; then
        printf '%-4s NO-APPLY  the anchor is not in %s; this mutant proves nothing\n' "$id" "$file"
        noapply=$((noapply + 1)); return
    fi
    python3 - "$file" "$from" "$to" <<'PY'
import sys
p, a, b = sys.argv[1], sys.argv[2], sys.argv[3]
s = open(p).read()
assert s.count(a) == 1, "anchor is not unique"
open(p, 'w').write(s.replace(a, b, 1))
PY
    if tree_clean; then
        printf '%-4s NO-APPLY  the edit did not change the file\n' "$id"
        noapply=$((noapply + 1)); restore; return
    fi
    applied=$((applied + 1))
    local out; out="$(run_suite)"
    if printf '%s' "$out" | pipe_has -E "^FAIL!  : .*::${want}\("; then
        printf '%-4s CAUGHT    %s\n' "$id" "$want"
        caught=$((caught + 1))
    else
        printf '%-4s SURVIVED  %s\n' "$id" "$want"
        printf '%s\n' "$out" | grep -E '^(FAIL|SKIP|rime-greet-a11y)' | sed 's/^/      /'
        survived=$((survived + 1))
    fi
    restore
}

echo "── baseline: the suite must be green before any mutant means anything ──"
base="$(run_suite)"
printf '%s\n' "$base" | grep -E '^rime-greet-a11y'
if ! printf '%s' "$base" | pipe_has -E '^rime-greet-a11y: [0-9]+ passed, 0 failed, 0 skipped'; then
    echo "ABORT: the suite is not green (or skipped) to begin with" >&2
    printf '%s\n' "$base" | grep -E '^(FAIL|SKIP)' >&2
    exit 3
fi

echo
echo "── the mutants ──"

mutate P1 "$SURFACE" \
    '            powerCancel.forceActiveFocus()
        }
        function keyChoice' \
    '            powerShutdown.forceActiveFocus()
        }
        function keyChoice' \
    test_050_power_key_opens_the_menu_on_cancel

mutate P2 "$SURFACE" \
    'if (event.key === Qt.Key_PowerOff) {' \
    'if (false) {' \
    test_050_power_key_opens_the_menu_on_cancel

# The menu lets a key through to the root, which forwards it into the password field.
mutate P3 "$SURFACE" \
    '            if (event.key === Qt.Key_Escape || typed) root.ctx.closePowerMenu()
            event.accepted = true' \
    '            if (event.key === Qt.Key_Escape || typed) root.ctx.closePowerMenu()' \
    test_053_printable_key_closes_and_is_not_passed_on

mutate P4 "$SURFACE" \
    'if (event.key === Qt.Key_Escape || typed) root.ctx.closePowerMenu()' \
    'if (event.key === Qt.Key_Escape) root.ctx.closePowerMenu()' \
    test_053_printable_key_closes_and_is_not_passed_on

mutate P5 "$SURFACE" \
    'Accessible.onPressAction: if (choice.visible) choice.chosen()' \
    'Accessible.onPressAction: choice.chosen()' \
    test_056_press_action_only_while_open

mutate P6 "$SURFACE" \
    '                    KeyNavigation.up:      powerShutdown
                    KeyNavigation.tab:     powerSuspend' \
    '                    KeyNavigation.up:      powerShutdown
                    KeyNavigation.down:    powerSuspend
                    KeyNavigation.tab:     powerSuspend' \
    test_057_arrows_do_not_wrap

mutate P7 "$SURFACE" \
    'if (Date.now() < powerMenu.armedAt) {' \
    'if (false) {' \
    test_058_tab_enter_inside_the_guard_does_nothing

mutate P8 "$SURFACE" \
    'now - root.lastTypedAt < root.powerTypingGuardMs' \
    'false' \
    test_059_typing_just_before_stretches_the_guard

mutate P9 "$SURFACE" \
    '        if (root.ctx.powerMenuOpen === true) {
            powerMenu.adopt()' \
    '        if (false) {
            powerMenu.adopt()' \
    test_060_a_surface_created_while_the_menu_is_open_joins_it

mutate P10 "$SURFACE" \
    'if (want  && root.ctx.surfaceShown) root.ctx.surfaceShown()' \
    '' \
    test_060_a_surface_created_while_the_menu_is_open_joins_it

mutate P11 "$POWERJS" \
    '    if (menuOpen !== true) return ""' \
    '' \
    test_061_power_rules_as_shipped

mutate P12 "$POWERJS" \
    'default:         return ""' \
    'default:         return String(choice)' \
    test_061_power_rules_as_shipped

mutate P13 "$POWERJS" \
    'return enabled === true && surfaces > 0' \
    'return enabled === true' \
    test_061_power_rules_as_shipped

echo
printf 'mutants applied=%d, failed-to-apply=%d, caught=%d, SURVIVED=%d\n' \
    "$applied" "$noapply" "$caught" "$survived"
if ! tree_clean; then echo "ABORT: the tree is dirty at the end of the run" >&2; exit 3; fi
echo "the tree matches HEAD"
[ "$survived" -eq 0 ] && [ "$noapply" -eq 0 ]
