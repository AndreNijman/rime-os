#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  test-rime-greet-edges.sh — the login screen's edges, read off the pixels.
#
#  The defect: a light frame round the login screen on every output, about
#  48 px wide, brightest at the bottom, white for anyone whose published accent
#  is #ffffff. GreetSurface.qml paints a fallback gradient (dark at the top,
#  the accent at the bottom) and the blurred wallpaper over it. MultiEffect's
#  default autoPaddingEnabled blurred the wallpaper against transparent pixels
#  outside the screen, so the wallpaper's outer band faded out and the gradient
#  showed through it. Measured on a 1920x1200 greeter with a #ffffff accent:
#  the bottom row read (80,80,80) and the bottom corners (121,121,121) over a
#  background of (3,3,3) 45 px further in.
#
#  What this suite does: starts the shipped GreetSurface.qml (staged byte for
#  byte) full screen in a private headless wlroots compositor, with a #ffffff
#  accent and a wallpaper of one flat colour, takes the compositor's own frame
#  with grim, and asserts that every pixel of the outermost rows and columns is
#  the blurred wallpaper's colour, which it reads 80 px in from each corner.
#  A flat wallpaper blurs to itself, so anything else at an edge is something
#  showing through it. That reference must itself be the wallpaper as the
#  surface dims it, (0,8,38): clean edges round some other uniform fill prove
#  nothing about the wallpaper.
#
#  Real: GreetSurface.qml, Qt Quick, MultiEffect, the wayland QPA, a wlroots
#  compositor and grim. Fake: the palette and the greetd context
#  (tests/greet-edges-app.qml), as in the AT-SPI suite.
#
#  Needs: a qml runtime (qt6-qtdeclarative-devel), qt6-qtwayland, sway, grim
#  and python3. Without them it SKIPs and says nothing was measured. CI runs it
#  in a Fedora container (pr-validation.yml), because the runner's Qt 6.4 has
#  no QtQuick.Effects.
#
#  Run from anywhere: ./tests/test-rime-greet-edges.sh
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail

cd "$(dirname "$0")" || exit 2
TESTS="$(pwd)"
ROOT="$(cd .. && pwd)"
SURFACE="${RIME_GREET_SURFACE:-$ROOT/files/desktop/rime-greet/GreetSurface.qml}"
FIXTURE="$TESTS/greet-edges-app.qml"

pass=0; fail=0; skip=0
ok()  { printf 'PASS  %s\n' "$1"; pass=$((pass + 1)); }
bad() { printf 'FAIL  %s%s\n' "$1" "${2:+  — $2}"; fail=$((fail + 1)); }
section() { printf '\n── %s ──\n' "$1"; }
finish() {
    printf '\nrime-greet-edges: %d passed, %d failed, %d skipped\n' "$pass" "$fail" "$skip"
    [ "$fail" -eq 0 ]
}

for f in "$SURFACE" "$FIXTURE"; do
    [ -f "$f" ] || { echo "FATAL: cannot find $f" >&2; exit 2; }
done

QMLRUN=""
for c in qml-qt6 qml /usr/lib64/qt6/bin/qml /usr/lib/qt6/bin/qml; do
    command -v "$c" >/dev/null 2>&1 && { QMLRUN="$c"; break; }
done
for need in sway grim python3; do
    command -v "$need" >/dev/null 2>&1 || { echo "SKIP: no $need. Nothing was measured."; exit 0; }
done
[ -n "$QMLRUN" ] || { echo "SKIP: no qml runtime (qt6-qtdeclarative-devel). Nothing was measured."; exit 0; }

W=""
COMP_PID=""
APP_PID=""
cleanup() {
    [ -n "$APP_PID"  ] && kill "$APP_PID"  2>/dev/null
    [ -n "$COMP_PID" ] && kill "$COMP_PID" 2>/dev/null
    [ -n "$W" ] && rm -rf "$W"
}
trap cleanup EXIT INT TERM
W="$(mktemp -d)" || exit 2
chmod 0700 "$W"
mkdir -p "$W/stage" "$W/run" && chmod 0700 "$W/run"

cp "$SURFACE" "$W/stage/GreetSurface.qml" || exit 2
cp "$FIXTURE" "$W/stage/app.qml"          || exit 2
# The wallpaper: 1920x1080 of one colour, (40, 90, 140).
python3 - "$W/stage/wall.ppm" <<'PY' || exit 2
import sys
w, h = 1920, 1080
with open(sys.argv[1], "wb") as f:
    f.write(b"P6\n%d %d\n255\n" % (w, h))
    f.write(bytes((40, 90, 140)) * (w * h))
PY

section "the staged surface is the shipped one"
sum_of() { sha256sum < "$1" | cut -d' ' -f1; }
if [ "$(sum_of "$SURFACE")" = "$(sum_of "$W/stage/GreetSurface.qml")" ]; then
    ok "GreetSurface.qml staged byte for byte"
else
    bad "GreetSurface.qml staged byte for byte"; finish; exit 1
fi

# ── a private compositor: headless, its own runtime directory, no inputs ────
cat > "$W/sway.conf" <<'CONF'
output HEADLESS-1 resolution 1280x800 bg #00ff00 solid_color
default_border none
xwayland disable
CONF
# Fedora's sway carries a file capability (cap_sys_nice). A container whose
# bounding set lacks it (rootless podman, docker's default set) refuses to exec
# the file at all, so the suite runs a plain copy: cp drops the xattr.
cp "$(command -v sway)" "$W/sway" || exit 2
env -i HOME="$W" PATH="$PATH" XDG_RUNTIME_DIR="$W/run" \
    WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1 WLR_RENDERER=pixman \
    "$W/sway" -c "$W/sway.conf" >"$W/sway.log" 2>&1 &
COMP_PID=$!
SOCK=""
for _ in $(seq 1 100); do
    for c in "$W/run"/wayland-*; do
        [ -S "$c" ] && { SOCK="$(basename "$c")"; break 2; }
    done
    sleep 0.1
done
if [ -z "$SOCK" ]; then
    echo "SKIP: the private compositor did not start. Nothing was measured."
    sed 's/^/    sway: /' "$W/sway.log" | tail -20
    skip=$((skip + 1)); finish; exit 0
fi

env -i HOME="$W" PATH="$PATH" XDG_RUNTIME_DIR="$W/run" WAYLAND_DISPLAY="$SOCK" \
    QT_QPA_PLATFORM=wayland LIBGL_ALWAYS_SOFTWARE=1 \
    "$QMLRUN" "$W/stage/app.qml" >"$W/app.log" 2>&1 &
APP_PID=$!

# The surface is up once the compositor's green is gone from the whole frame
# and the four interior points agree (the wallpaper has loaded and blurred).
section "the frame"
measure() {
    env -i PATH="$PATH" XDG_RUNTIME_DIR="$W/run" WAYLAND_DISPLAY="$SOCK" \
        grim -t ppm "$W/frame.ppm" 2>/dev/null || return 2
    python3 - "$W/frame.ppm" <<'PY'
import re, sys
data = open(sys.argv[1], "rb").read()
# The header ends at the ONE whitespace byte after maxval; the pixels may start
# with bytes that are themselves whitespace (10 is a newline), so no split().
m = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", data)
assert m, data[:20]
w, h = int(m.group(1)), int(m.group(2))
px = data[m.end():]
assert len(px) == 3 * w * h, (len(px), w, h)
def at(x, y):
    i = 3 * (y * w + x)
    return tuple(px[i:i + 3])
green = sum(1 for i in range(0, len(px), 3) if px[i:i + 3] == b"\x00\xff\x00")
magenta = sum(1 for i in range(0, len(px), 3) if px[i:i + 3] == b"\xff\x00\xff")
inner = [at(80, 80), at(w - 81, 80), at(80, h - 81), at(w - 81, h - 81)]
ref = inner[0]
spread = max(abs(a - b) for p in inner for a, b in zip(p, ref))
def worst(points):
    d, where = -1, None
    for (x, y) in points:
        p = at(x, y)
        e = max(abs(a - b) for a, b in zip(p, ref))
        if e > d:
            d, where = e, (x, y, p)
    return d, where
edges = {
    "top":    worst([(x, 0) for x in range(w)]),
    "bottom": worst([(x, h - 1) for x in range(w)]),
    "left":   worst([(0, y) for y in range(h)]),
    "right":  worst([(w - 1, y) for y in range(h)]),
}
print(f"size {w}x{h} green {green} magenta {magenta} ref {ref} spread {spread}")
for k, (d, where) in edges.items():
    print(f"edge {k} {d} {where[0]},{where[1]} {where[2]}")
PY
}

M=""
for _ in $(seq 1 60); do
    sleep 0.5
    kill -0 "$APP_PID" 2>/dev/null || break
    M="$(measure)" || { M=""; continue; }
    case "$M" in
        *" green 0 "*) spread="$(printf '%s\n' "$M" | sed -n 's/.* spread \([0-9]*\)$/\1/p' | head -1)"
                       [ "${spread:-99}" -le 3 ] && break ;;
    esac
done
if [ -z "$M" ]; then
    echo "SKIP: no frame could be read (the surface or grim failed). Nothing was measured."
    sed 's/^/    qml: /' "$W/app.log" | tail -20
    skip=$((skip + 1)); finish; exit 0
fi
sleep 1  # one more frame after the wallpaper settled, then the measurement
M="$(measure)" || { bad "grim read the frame"; finish; exit 1; }
printf '%s\n' "$M" | sed 's/^/    /'
# RIME_GREET_EDGES_FRAME=<path>: keep the measured frame (PPM) for a person to look at.
if [ -n "${RIME_GREET_EDGES_FRAME:-}" ]; then
    cp "$W/frame.ppm" "$RIME_GREET_EDGES_FRAME" || {
        echo "FATAL: could not save the frame to $RIME_GREET_EDGES_FRAME" >&2; exit 2; }
fi

# "size WxH green N magenta N ref (R, G, B) spread S": line() drops the leading
# "size ", tr the punctuation, and each field lands in its own variable.
line() { printf '%s\n' "$M" | sed -n "s/^$1 //p" | head -1; }
read -r _ l_green green l_magenta magenta l_ref ref1 ref2 ref3 l_spread spread <<<"$(line size | tr -d '(),')"
# Every number is a number and every label the expected one, or nothing below
# is judged: a changed summary line must fail here, not compare a label.
if [ "$l_green $l_magenta $l_ref $l_spread" != "green magenta ref spread" ]; then
    bad "the measurement's summary line parses" "$(line size)"; finish; exit 1
fi
for v in "$green" "$magenta" "$ref1" "$ref2" "$ref3" "$spread"; do
    case "$v" in ''|*[!0-9]*) bad "the measurement's summary line parses" "$(line size)"; finish; exit 1 ;; esac
done

[ "$green" = 0 ] && ok "the surface covers the whole output (no compositor background)" \
    || bad "the surface covers the whole output" "$green compositor-green pixels"
[ "$magenta" = 0 ] && ok "no window background shows anywhere" \
    || bad "no window background shows anywhere" "$magenta magenta pixels"

# The four interior points must agree: the fallback gradient runs from a dark
# teal at the top to the accent (#ffffff) at the bottom, so if it were what
# painted them, the top and bottom pairs would differ by far more than 3.
[ "$spread" -le 3 ] && ok "the blurred wallpaper painted the background ($ref1,$ref2,$ref3, spread $spread)" \
    || bad "the blurred wallpaper painted the background" "interior points differ by $spread"
# And it is the wallpaper's colour, not the gradient's: blue over red.
[ "$ref3" -gt "$ref1" ] && ok "the background is the wallpaper's hue (blue $ref3 > red $ref1)" \
    || bad "the background is the wallpaper's hue" "($ref1,$ref2,$ref3)"
# And it is THIS wallpaper as the surface dims it, not any uniform blue: (40,90,140)
# through brightness -0.30, saturation -0.10 and the 0.35 black scrim reads
# (0,8,38), on llvmpipe and on a GPU. A surface that painted some other flat fill
# would have clean edges too, so the edges alone prove nothing about the wallpaper.
near() { local d=$(( $1 - $2 )); [ "${d#-}" -le 6 ]; }
if near "$ref1" 0 && near "$ref2" 8 && near "$ref3" 38; then
    ok "the background is the wallpaper as the surface dims it (($ref1,$ref2,$ref3) within 6 of (0,8,38))"
else
    bad "the background is the wallpaper as the surface dims it" "($ref1,$ref2,$ref3), want (0,8,38) within 6"
fi

section "the outermost rows and columns are the background"
for e in top bottom left right; do
    read -r d xy p <<<"$(line "edge $e")"
    case "$d" in ''|*[!0-9]*) bad "the $e edge's measurement parses" "$(line "edge $e")"; continue ;; esac
    if [ "$d" -le 4 ]; then
        ok "$e edge: every pixel within 4 levels of the background (worst $d)"
    else
        bad "$e edge: every pixel within 4 levels of the background" "worst $d at $xy, $p"
    fi
done

finish
