#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  test-rime-greet-drift.sh: the login screen's two looks, on the shipped
#  GreetSurface.qml (tests/greet-drift-test.qml).
#
#  Drift is the default: every field stands on the dock at the bottom and the
#  clock is between the plates, from 800x600 up. Classic is drawn for whoever
#  chose it, and when Rime Shell's plates cannot be loaded.
#
#  Needs qmltestrunner; SKIPs without it. Run from anywhere.
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
cd "$(dirname "$0")" || exit 2
SURFACE=../files/desktop/rime-greet/GreetSurface.qml
runner=""
for c in qmltestrunner-qt6 qmltestrunner /usr/lib64/qt6/bin/qmltestrunner /usr/lib/qt6/bin/qmltestrunner; do
    command -v "$c" >/dev/null 2>&1 && { runner="$c"; break; }
done
[ -n "$runner" ] || { echo "SKIP: qmltestrunner not installed (qt6-qtdeclarative-devel)"; exit 0; }
W="$(mktemp -d)" || exit 2
trap 'rm -rf "$W"' EXIT INT TERM
pass=0; fail=0
ok()  { printf 'PASS  %s\n' "$1"; pass=$((pass + 1)); }
bad() { printf 'FAIL  %s\n' "$1"; fail=$((fail + 1)); }

# run <surface>: OUT, and how many passed and failed
run() {
    cp "$1" "$W/GreetSurface.qml" && cp greet-drift-test.qml "$W/tst_drift.qml" || exit 2
    printf 'import QtQuick\nItem { property real topWidth: 190; property real topHeight: 38; property real dockWidth: 404; property real dockHeight: 142 }\n' > "$W/plates.qml"
    OUT="$(env -u WAYLAND_DISPLAY -u DISPLAY QT_QPA_PLATFORM=offscreen timeout 120 "$runner" -platform offscreen -input "$W/tst_drift.qml" 2>&1)"
    read -r P F < <(printf '%s\n' "$OUT" | sed -nE 's/^Totals: ([0-9]+) passed, ([0-9]+) failed.*/\1 \2/p')
}
run "$SURFACE"
if [ "${P:-0}" = 11 ] && [ "${F:-1}" = 0 ]; then ok "both looks: $P passed"
else bad "both looks: ${P:-none} passed of 11, ${F:-?} failed"; printf '%s\n' "$OUT" | grep -A3 -E '^FAIL|rror' | head -40; fi

mutant() {   # mutant <name> <from> <to>
    python3 - "$SURFACE" "$W/mutant.qml" "$2" "$3" <<'PY' || { bad "mutant $1 applies"; return; }
import sys
s = open(sys.argv[1], encoding="utf-8").read()
sys.exit(1) if s.count(sys.argv[3]) != 1 else open(sys.argv[2], "w", encoding="utf-8").write(s.replace(sys.argv[3], sys.argv[4]))
PY
    P=""; F=""; run "$W/mutant.qml"
    if [ "${F:-0}" -gt 0 ]; then ok "mutant caught: $1"; else bad "mutant not caught: $1"; fi
}
mutant "Classic cannot be chosen" ' && root.ctx.loginStyle !== "classic"' ''
mutant "the card ignores the dock" 'y: root.drift ? root.dockTop + 20 :' 'y:'
mutant "an empty status line gives up its place" 'Math.max(1, implicitWidth)' 'implicitWidth'

printf '\nrime-greet-drift: %d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
