#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  mutate-greet-power.sh — prove the power-key assertions in
#  tests/greet-a11y-test.qml (run by test-rime-greet-a11y.sh) and
#  tests/greet-context-test.qml (run by test-rime-greet-context.sh) can fail.
#
#  Each mutant changes ONE rule of the login screen's power key
#  (GreetSurface.qml "Power menu", power.js, GreetContext.qml's lock and
#  actions) and a NAMED test function must go red. A mutant whose anchor is gone counts as a failure of this script, not a
#  pass: it would prove nothing. The VM-level mutants (the lock itself, its
#  heartbeat, its holder, the surface gate) are passthru.mutants of
#  checks.greet-power-key (nix/tests/greet-power-key.nix).
#
#  Same harness rules as mutate-greet-atspi.sh: restores are `git checkout --`,
#  and the file set is compared against HEAD after every mutate and restore.
#  Run it on a clean checkout: ./tests/mutate-greet-power.sh
#  ./tests/mutate-greet-power.sh K/N runs every Nth mutant from the Kth, for
#  mutate-greet-all.sh, which checks that the shards add up to all of them.
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
pipe_has() { grep "$@" >/dev/null; }
cd "$(dirname "$0")/.." || exit 2

SURFACE="files/desktop/rime-greet/GreetSurface.qml"
POWERJS="files/desktop/rime-greet/power.js"
CONTEXT="files/desktop/rime-greet/GreetContext.qml"
FILES="$SURFACE $POWERJS $CONTEXT"
A11Y="./tests/test-rime-greet-a11y.sh"
CTX="./tests/test-rime-greet-context.sh"

SHARD=1; SHARDS=1
if [ $# -gt 0 ]; then
    [[ "$1" =~ ^([1-9][0-9]?)/([1-9][0-9]?)$ ]] || { echo "usage: $0 [K/N]" >&2; exit 2; }
    SHARD="${BASH_REMATCH[1]}"; SHARDS="${BASH_REMATCH[2]}"
    [ "$SHARD" -le "$SHARDS" ] || { echo "$0: there is no shard $1" >&2; exit 2; }
fi

written=0; applied=0; noapply=0; caught=0; survived=0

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
    local suite="$1"
    env -i HOME="$HOME" PATH="$PATH" USER="${USER:-$(id -un)}" TMPDIR="${TMPDIR:-/tmp}" \
        ${QML_IMPORT_PATH:+QML_IMPORT_PATH="$QML_IMPORT_PATH"} \
        ${QT_PLUGIN_PATH:+QT_PLUGIN_PATH="$QT_PLUGIN_PATH"} \
        "$suite" 2>&1
}

# mutate <id> <file> <from> <to> <test function that must go red> [suite]
mutate() {
    local id="$1" file="$2" from="$3" to="$4" want="$5" suite="${6:-$A11Y}"
    written=$((written + 1))
    [ $(((written - 1) % SHARDS + 1)) -eq "$SHARD" ] || return 0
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
    local out; out="$(run_suite "$suite")"
    if printf '%s' "$out" | pipe_has -E "^FAIL!  : .*::${want}\("; then
        printf '%-4s CAUGHT    %s\n' "$id" "$want"
        caught=$((caught + 1))
    else
        printf '%-4s SURVIVED  %s\n' "$id" "$want"
        printf '%s\n' "$out" | grep -E '^(FAIL|SKIP|rime-greet-)' | sed 's/^/      /'
        survived=$((survived + 1))
    fi
    restore
}

echo "── baseline: the suites must be green before any mutant means anything ──"
for suite in "$A11Y" "$CTX"; do
    base="$(run_suite "$suite")"
    printf '%s\n' "$base" | grep -E '^rime-greet-'
    if ! printf '%s' "$base" | pipe_has -E '^rime-greet-[a-z0-9]+: [0-9]+ passed, 0 failed, 0 skipped'; then
        echo "ABORT: $suite is not green (or skipped) to begin with" >&2
        printf '%s\n' "$base" | grep -E '^(FAIL|SKIP)' >&2
        exit 3
    fi
done

echo
echo "── the mutants ──"

mutate P1 "$SURFACE" \
    '            powerCancel.forceActiveFocus()
            // After Cancel has focus' \
    '            powerShutdown.forceActiveFocus()
            // After Cancel has focus' \
    test_050_power_key_opens_the_menu_on_cancel

mutate P2 "$SURFACE" \
    'if (event.key === Qt.Key_PowerOff) {' \
    'if (false) {' \
    test_050_power_key_opens_the_menu_on_cancel

# The menu lets a key through to the root, which forwards it into the password field.
mutate P3 "$SURFACE" \
    '                if (event.key === Qt.Key_Escape) root.ctx.closePowerMenu()
            }
            event.accepted = true' \
    '                if (event.key === Qt.Key_Escape) root.ctx.closePowerMenu()
            }' \
    test_053_printable_key_closes_and_is_not_passed_on

mutate P4 "$SURFACE" \
    '                powerMenu.typedClose = powerMenu.untouched
                root.ctx.closePowerMenu()' \
    '                powerMenu.typedClose = powerMenu.untouched' \
    test_053_printable_key_closes_and_is_not_passed_on

mutate P5 "$SURFACE" \
    'if (choice.visible) choice.chosen()' \
    'if (true) choice.chosen()' \
    test_056_press_action_only_while_open

mutate P6 "$SURFACE" \
    '                    KeyNavigation.up:      powerShutdown
                    KeyNavigation.tab:     powerSuspend' \
    '                    KeyNavigation.up:      powerShutdown
                    KeyNavigation.down:    powerSuspend
                    KeyNavigation.tab:     powerSuspend' \
    test_057_arrows_do_not_wrap

mutate P7 "$SURFACE" \
    'if (!powerMenu.armed) {' \
    'if (false) {' \
    test_058_tab_enter_inside_the_guard_does_nothing

mutate P8 "$SURFACE" \
    'root.typedRecently ? root.powerTypingGuardMs : root.powerGuardMs' \
    'root.powerGuardMs' \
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

# A letter typed first no longer gives focus back to the field typed in.
mutate P14 "$SURFACE" \
    'powerMenu.typedClose = powerMenu.untouched' \
    'powerMenu.typedClose = false' \
    test_062_typing_a_username_on_through_the_menu

# Every close gives focus back to the field the menu was opened from: Enter
# meaning "next field" leaves the password to be typed in clear.
mutate P16 "$SURFACE" \
    'if (back && f && f.visible && f.enabled) f.forceActiveFocus()' \
    'if (f && f.visible && f.enabled) f.forceActiveFocus()' \
    test_064_enter_then_the_password_stays_hidden

# Tab to another button stops counting as navigation.
mutate P17 "$SURFACE" \
    '                    id: powerSuspend
                    onActiveFocusChanged: if (activeFocus) powerMenu.untouched = false' \
    '                    id: powerSuspend' \
    test_065_tab_then_the_password_stays_hidden

# The remembered user arriving under the menu no longer sends the close to the
# password field.
mutate P18 "$SURFACE" \
    '            else powerMenu.returnFocus = null' \
    '' \
    test_066_a_name_arriving_under_the_menu_still_goes_to_the_password

# Escape's text ("\x1b") counts as a printable key: Escape gives focus back to
# the username field of a known user.
mutate P20 "$SURFACE" \
    '                && !/[\x00-\x1f\x7f]/.test(event.text)
' \
    '' \
    test_052_escape_closes_and_gives_focus_back

# A bare Shift (the first half of a capital) counts as navigation.
mutate P19 "$SURFACE" \
    'var bare = [Qt.Key_Shift, ' \
    'var bare = [' \
    test_062_typing_a_username_on_through_the_menu

mutate P15 "$SURFACE" \
    'if (!isAutoRepeat) choice.keyChosen()' \
    'choice.keyChosen()' \
    test_063_held_enter_is_not_a_choice

# The context, under tests/greet-stubs.
# The lock flap: a screen back before the stopped holder exited is never retaken.
mutate C1 "$CONTEXT" \
    'if (stopped) ctx.syncPowerKeyLock()' \
    'if (false) ctx.syncPowerKeyLock()' \
    test_013_a_flap_before_held_takes_the_lock_again "$CTX"

# The context stops asking power.js whether a choice is an action.
mutate C2 "$CONTEXT" \
    'var v = Power.actionFor(ctx.powerMenuOpen, choice)' \
    'var v = String(choice)' \
    test_020_power_action_only_from_the_open_menu "$CTX"

# The context takes the lock without a screen to show the menu on.
mutate C3 "$CONTEXT" \
    'Power.lockWanted(ctx.powerKeyMenu, ctx.powerSurfaces)' \
    'ctx.powerKeyMenu' \
    test_010_lock_waits_for_a_screen "$CTX"

# A refused lock is asked for again on a loop.
mutate C4 "$CONTEXT" \
    'else if (wasHeld) powerKeyRetry.restart()' \
    'else powerKeyRetry.restart()' \
    test_016_a_refused_lock_is_not_retried "$CTX"

# A holder that failed to start leaves the stop flag set: the next stop is skipped.
mutate C5 "$CONTEXT" \
    '            ctx.powerKeyStopping = false
            powerKeyLock.running = true' \
    '            powerKeyLock.running = true' \
    test_018_a_failed_start_does_not_swallow_the_next_stop "$CTX"

echo
printf 'mutants applied=%d, failed-to-apply=%d, caught=%d, SURVIVED=%d\n' \
    "$applied" "$noapply" "$caught" "$survived"
if ! tree_clean; then echo "ABORT: the tree is dirty at the end of the run" >&2; exit 3; fi
echo "the tree matches HEAD"
[ "$survived" -eq 0 ] && [ "$noapply" -eq 0 ]
