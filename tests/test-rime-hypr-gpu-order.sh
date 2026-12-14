#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  test-rime-hypr-gpu-order.sh — which GPU Hyprland renders on, when the user
#  opted in to rendering on the GPU that drives the external monitor.
#
#  Part 1 drives files/system/libexec/rime-hypr-gpu-order against fake /sys and
#  /dev trees, one per kind of machine the image ships to. Part 2 runs the
#  shipped rime/gpu.lua under LuaJIT with a stub `hl`, to prove the module hands
#  the compositor what the helper printed and nothing else.
#
#  The failures it exists to catch:
#    1. a value on a machine with one GPU, or where the external display is
#       already on the rendering GPU (Intel-only, AMD-only, mux, iGPU HDMI);
#    2. a value on battery, which keeps the dGPU awake for the whole session;
#    3. a value that leaves a card out: aquamarine drops every card the list
#       does not name, and every screen on it with the card;
#    4. the order following card numbers instead of roles (card numbers follow
#       driver probe order, which differs between machines);
#    5. a peripheral battery (a wireless mouse) read as "this laptop is on
#       battery", which would make the option do nothing on a desktop;
#    6. the Lua side passing through a value the helper did not print, or
#       overriding a value the user already set.
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
pipe_has() { grep "$@" >/dev/null; }

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HELPER="$REPO/files/system/libexec/rime-hypr-gpu-order"
MODULE="$REPO/files/desktop/hypr/rime/gpu.lua"

pass=0; fail=0; skipped=0
ok()   { printf 'PASS  %s\n' "$1"; pass=$((pass+1)); }
bad()  { printf 'FAIL  %s %s\n' "$1" "${2:-}"; fail=$((fail+1)); }
skip() { printf 'SKIP  %s\n' "$1"; skipped=$((skipped+1)); }
sec()  { printf '\n── %s ──\n' "$1"; }

for f in "$HELPER" "$MODULE"; do
    [[ -f "$f" ]] || { echo "FATAL: missing $f" >&2; exit 1; }
done

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# ── fixture builders ─────────────────────────────────────────────────────────
# A machine is a directory with sys/ and dev/. Cards and connectors are laid
# out the way the kernel does: /sys/class/drm/cardN -> device (PCI function
# with class, vendor, boot_vga) and /sys/class/drm/cardN-<CONNECTOR>/status.
machine() { M="$WORK/$1"; mkdir -p "$M/sys/class/drm" "$M/sys/class/power_supply" "$M/dev/dri"; }
# card N CLASS VENDOR BOOT_VGA [PCI]
card() {
    local n=$1 class=$2 vendor=$3 boot=$4 pci=${5:-0000:00:0$1.0}
    local dev="$M/sys/devices/pci0000:00/$pci"
    mkdir -p "$dev"
    printf '%s\n' "$class" > "$dev/class"
    printf '%s\n' "$vendor" > "$dev/vendor"
    printf '%s\n' "$boot" > "$dev/boot_vga"
    mkdir -p "$M/sys/class/drm/card$n"
    ln -s "../../../devices/pci0000:00/$pci" "$M/sys/class/drm/card$n/device"
    : > "$M/dev/dri/card$n"
}
# conn N NAME STATUS
conn() { mkdir -p "$M/sys/class/drm/card$1-$2"; printf '%s\n' "$3" > "$M/sys/class/drm/card$1-$2/status"; }
# psu NAME TYPE [online|scope VALUE]...
psu() {
    local d="$M/sys/class/power_supply/$1"; mkdir -p "$d"; printf '%s\n' "$2" > "$d/type"; shift 2
    while [[ $# -ge 2 ]]; do printf '%s\n' "$2" > "$d/$1"; shift 2; done
}
INTEL=0x8086 NVIDIA=0x10de AMD=0x1002 VGA=0x030000 DISPLAY3D=0x030200

decide() { RIME_SYSFS="$M/sys" RIME_DEVFS="$M/dev" "$HELPER" 2>"$M/why"; }
expect() {
    local want=$1 name=$2 got rc
    got="$(decide)"; rc=$?
    if [[ $rc -ne 0 ]]; then bad "$name" "(exit $rc: $(cat "$M/why"))"; return; fi
    if [[ "$got" == "$want" ]]; then ok "$name"; else bad "$name" "(got '$got', wanted '$want'; why: $(cat "$M/why"))"; fi
}
says_why() {
    if [[ -s "$M/why" ]]; then ok "$1: says why on stderr"; else bad "$1: says why on stderr" "(stderr empty)"; fi
}

# The live layout this was written for: NVIDIA probes first (card0, HDMI),
# Intel second (card1, the panel), charger in.
hybrid_nv_first() {
    machine "$1"
    card 0 "$VGA" "$NVIDIA" 0 0000:01:00.0; conn 0 HDMI-A-1 "${2:-connected}"
    card 1 "$VGA" "$INTEL" 1 0000:00:02.0; conn 1 eDP-1 connected; conn 1 DP-1 disconnected
    psu ADP1 Mains online "${3:-1}"; psu BAT1 Battery scope System
}

sec "single-GPU machines: nothing to choose"
machine intel-only
card 0 "$VGA" "$INTEL" 1; conn 0 eDP-1 connected; conn 0 HDMI-A-1 connected
psu AC Mains online 1; psu BAT0 Battery
expect "" "Intel only, panel + HDMI connected: no value"; says_why "Intel only"

machine amd-only
card 1 "$VGA" "$AMD" 1; conn 1 eDP-1 connected; conn 1 DP-2 connected
psu ACAD Mains online 1; psu BAT0 Battery
expect "" "AMD only, panel + DP connected: no value"

machine mux-dgpu-only
card 0 "$VGA" "$NVIDIA" 1 0000:01:00.0; conn 0 eDP-1 connected; conn 0 HDMI-A-1 connected
psu ADP1 Mains online 1; psu BAT1 Battery
expect "" "dGPU-only (MUX), panel and HDMI on NVIDIA: no value"

sec "hybrid laptops"
hybrid_nv_first hybrid-ext-on-dgpu
expect "/dev/dri/card0:/dev/dri/card1" "HDMI on the dGPU, on AC: dGPU first, iGPU still listed"
says_why "hybrid on AC"

machine hybrid-numbers-swapped
card 0 "$VGA" "$INTEL" 1 0000:00:02.0; conn 0 eDP-1 connected
card 1 "$DISPLAY3D" "$NVIDIA" 0 0000:01:00.0; conn 1 HDMI-A-1 connected; conn 1 DP-1 connected
psu ADP1 Mains online 1; psu BAT1 Battery
expect "/dev/dri/card1:/dev/dri/card0" "same machine, cards numbered the other way: order follows the role"

hybrid_nv_first hybrid-on-battery connected 0
expect "" "HDMI on the dGPU but on battery: no value"

machine hybrid-usbc-charger
card 0 "$VGA" "$NVIDIA" 0 0000:01:00.0; conn 0 DP-1 connected
card 1 "$VGA" "$INTEL" 1 0000:00:02.0; conn 1 eDP-1 connected
psu ucsi-source-psy-USBC000:001 USB online 1; psu BAT0 Battery
expect "/dev/dri/card0:/dev/dri/card1" "charging over USB-C counts as AC"

# Some drivers still report a USB-C or Power Delivery charger with the older
# type names rather than USB plus usb_type.
for usbtype in USB_C USB_PD USB_PD_DRP; do
    machine "hybrid-charger-$usbtype"
    card 0 "$VGA" "$NVIDIA" 0 0000:01:00.0; conn 0 DP-1 connected
    card 1 "$VGA" "$INTEL" 1 0000:00:02.0; conn 1 eDP-1 connected
    psu charger "$usbtype" online 1; psu BAT0 Battery
    expect "/dev/dri/card0:/dev/dri/card1" "a $usbtype charger online counts as AC"
done
machine hybrid-charger-usbpd-offline
card 0 "$VGA" "$NVIDIA" 0 0000:01:00.0; conn 0 DP-1 connected
card 1 "$VGA" "$INTEL" 1 0000:00:02.0; conn 1 eDP-1 connected
psu charger USB_PD online 0; psu BAT0 Battery
expect "" "a USB_PD supply that is not online is not AC"

hybrid_nv_first hybrid-no-external disconnected
expect "" "hybrid with nothing plugged in: no value"

machine hybrid-ext-on-igpu
card 0 "$VGA" "$NVIDIA" 0 0000:01:00.0; conn 0 DP-1 disconnected
card 1 "$VGA" "$INTEL" 1 0000:00:02.0; conn 1 eDP-1 connected; conn 1 HDMI-A-1 connected
psu ADP1 Mains online 1; psu BAT1 Battery
expect "" "hybrid with the external on the iGPU: already no copy, no value"

machine hybrid-ext-on-both
card 0 "$VGA" "$NVIDIA" 0 0000:01:00.0; conn 0 HDMI-A-1 connected
card 1 "$VGA" "$INTEL" 1 0000:00:02.0; conn 1 eDP-1 connected; conn 1 DP-1 connected
psu ADP1 Mains online 1; psu BAT1 Battery
expect "" "externals on both GPUs: moving the renderer only moves the copy, no value"

machine hybrid-lid-closed
card 0 "$VGA" "$NVIDIA" 0 0000:01:00.0; conn 0 HDMI-A-1 connected
card 1 "$VGA" "$INTEL" 1 0000:00:02.0; conn 1 eDP-1 disconnected
psu ADP1 Mains online 1; psu BAT1 Battery
expect "/dev/dri/card0:/dev/dri/card1" "no panel connected: boot VGA is the default, HDMI on the other card wins"

machine three-cards
card 0 "$VGA" "$NVIDIA" 0 0000:01:00.0; conn 0 HDMI-A-1 connected
card 1 "$VGA" "$INTEL" 1 0000:00:02.0; conn 1 eDP-1 connected
card 2 "$VGA" "$AMD" 0 0000:05:00.0; conn 2 DP-3 disconnected
psu ADP1 Mains online 1; psu BAT1 Battery
expect "/dev/dri/card0:/dev/dri/card1:/dev/dri/card2" "three cards: every card is listed, the chosen one first"

sec "desktops and peripheral batteries"
machine desktop-two-gpus
card 0 "$VGA" "$INTEL" 1 0000:00:02.0; conn 0 HDMI-A-1 disconnected
card 1 "$VGA" "$AMD" 0 0000:03:00.0; conn 1 DP-1 connected
psu hidpp_battery_0 Battery scope Device
expect "/dev/dri/card1:/dev/dri/card0" "no system battery, a wireless mouse's battery: treated as a desktop"

sec "refusals: an unusual machine is left alone"
hybrid_nv_first missing-devnode
rm -f "$M/dev/dri/card0"
expect "" "a card with no /dev/dri node: no value"

hybrid_nv_first usb-display-adapter
mkdir -p "$M/sys/devices/usb1/1-1"; printf '0x000000\n' > "$M/sys/devices/usb1/1-1/class"
mkdir -p "$M/sys/class/drm/card2"; ln -s ../../../devices/usb1/1-1 "$M/sys/class/drm/card2/device"
: > "$M/dev/dri/card2"; conn 2 DVI-I-1 connected
expect "" "a USB display adapter's card: no value"

machine two-panels
card 0 "$VGA" "$NVIDIA" 0 0000:01:00.0; conn 0 eDP-2 connected; conn 0 HDMI-A-1 connected
card 1 "$VGA" "$INTEL" 1 0000:00:02.0; conn 1 eDP-1 connected
psu ADP1 Mains online 1; psu BAT1 Battery
expect "" "built-in panels on both cards: the default cannot be named, no value"

sec "usage"
if "$HELPER" extra >/dev/null 2>&1; then bad "an argument is a usage error"; else ok "an argument is a usage error"; fi
if RIME_SYSFS="$WORK/nonexistent" "$HELPER" >"$WORK/out" 2>/dev/null && [[ ! -s "$WORK/out" ]]; then
    ok "no /sys/class/drm: exit 0, no value"
else
    bad "no /sys/class/drm: exit 0, no value"
fi

# ── Part 2: the shipped Lua module ───────────────────────────────────────────
sec "rime/gpu.lua hands over what the helper printed, and only that"
if ! command -v luajit >/dev/null 2>&1 && ! command -v lua >/dev/null 2>&1; then
    skip "no lua interpreter (luajit or lua); the module was not run"
else
    LUA="$(command -v luajit || command -v lua)"
    mkdir -p "$WORK/lua/rime"
    # The module with its helper path pointed at a stub; the rest is the shipped
    # file byte for byte. The substitution must hit exactly once.
    sed 's|"/usr/libexec/rime-hypr-gpu-order"|os.getenv("STUB_HELPER")|' "$MODULE" > "$WORK/lua/rime/gpu.lua"
    if [[ "$(grep -c 'os.getenv("STUB_HELPER")' "$WORK/lua/rime/gpu.lua")" -eq 1 ]]; then
        ok "the helper path is a single literal the test can point at a stub"
    else
        bad "the helper path is a single literal the test can point at a stub"
    fi
    cat > "$WORK/lua/run.lua" <<'EOF'
package.path = arg[1] .. "/?.lua;" .. package.path
local calls = {}
hl = { env = function(k, v) calls[#calls + 1] = k .. "=" .. v end }
local got = require("rime.gpu").render_on_external_gpu()
io.write(table.concat(calls, ";"), "|", tostring(got), "\n")
EOF
    stub() { printf '#!/bin/sh\necho ran >> "%s/ran"\n%s\n' "$WORK" "$1" > "$WORK/stub"; chmod +x "$WORK/stub"; rm -f "$WORK/ran"; }
    # Login is modelled the way Hyprland presents it: the instance signature is
    # set and its lock file does not exist yet (the backend is not open).
    mkdir -p "$WORK/rt/hypr/testsig"
    lua_run() {
        env -u AQ_DRM_DEVICES STUB_HELPER="$WORK/stub" XDG_RUNTIME_DIR="$WORK/rt" \
            HYPRLAND_INSTANCE_SIGNATURE=testsig "$@" "$LUA" "$WORK/lua/run.lua" "$WORK/lua" 2>/dev/null
    }
    lua_is() {
        local want=$1 name=$2 got; shift 2
        got="$(lua_run "$@")"
        if [[ "$got" == "$want" ]]; then ok "$name"; else bad "$name" "(got '$got', wanted '$want')"; fi
    }

    stub "echo /dev/dri/card0:/dev/dri/card1"
    lua_is "AQ_DRM_DEVICES=/dev/dri/card0:/dev/dri/card1|/dev/dri/card0:/dev/dri/card1" \
        "a value from the helper is set with hl.env"
    stub "exit 0"
    lua_is "|nil" "no value from the helper: hl.env is not called"
    stub "echo '/dev/dri/card0'"
    lua_is "|nil" "a single card is not a GPU order: ignored"
    stub "echo '/dev/dri/card0:/dev/dri/card1; rm -rf ~'"
    lua_is "|nil" "a value with anything else in it: ignored"
    stub "echo /dev/dri/card0:/dev/dri/card1/foo"
    lua_is "|nil" "a path with a suffix after the card: ignored"
    stub "echo /dev/dri/card0:/dev/dri/card1:"
    lua_is "|nil" "a trailing empty entry: ignored"
    stub "echo /dev/dri/card0::/dev/dri/card1"
    lua_is "|nil" "an empty entry in the middle: ignored"
    stub "echo /dev/dri/card0:/dev/dri/renderD128"
    lua_is "|nil" "a render node instead of a card: ignored"
    stub "echo /dev/dri/card2:/dev/dri/card0:/dev/dri/card1"
    lua_is "AQ_DRM_DEVICES=/dev/dri/card2:/dev/dri/card0:/dev/dri/card1|/dev/dri/card2:/dev/dri/card0:/dev/dri/card1" \
        "three cards: accepted"

    sec "rime/gpu.lua decides at login only"
    stub "echo /dev/dri/card0:/dev/dri/card1"
    : > "$WORK/rt/hypr/testsig/hyprland.lock"
    lua_is "|nil" "on a reload (the instance lock file exists): nothing is set"
    if [[ -e "$WORK/ran" ]]; then
        bad "on a reload: the helper is not even run"
    else
        ok "on a reload: the helper is not even run"
    fi
    rm -f "$WORK/rt/hypr/testsig/hyprland.lock"
    lua_is "|nil" "outside Hyprland (no instance signature): nothing is set" HYPRLAND_INSTANCE_SIGNATURE=
    stub "echo /dev/dri/card0:/dev/dri/card1"
    lua_is "|nil" "AQ_DRM_DEVICES already set: left alone" AQ_DRM_DEVICES=/dev/dri/card1
    if [[ -e "$WORK/ran" ]]; then
        bad "AQ_DRM_DEVICES already set: the helper is not even run"
    else
        ok "AQ_DRM_DEVICES already set: the helper is not even run"
    fi

    # And end to end: the module running the real helper over the hybrid fixture.
    hybrid_nv_first lua-e2e
    sed 's|"/usr/libexec/rime-hypr-gpu-order"|os.getenv("STUB_HELPER")|' "$MODULE" > "$WORK/lua/rime/gpu.lua"
    got="$(env -u AQ_DRM_DEVICES STUB_HELPER="$HELPER" RIME_SYSFS="$M/sys" RIME_DEVFS="$M/dev" \
        XDG_RUNTIME_DIR="$WORK/rt" HYPRLAND_INSTANCE_SIGNATURE=testsig "$LUA" "$WORK/lua/run.lua" "$WORK/lua" 2>/dev/null)"
    if [[ "$got" == "AQ_DRM_DEVICES=/dev/dri/card0:/dev/dri/card1|/dev/dri/card0:/dev/dri/card1" ]]; then
        ok "module + real helper on the hybrid fixture: dGPU first"
    else
        bad "module + real helper on the hybrid fixture: dGPU first" "(got '$got')"
    fi
fi

sec "nothing turns it on by default"
# Every shipped Hyprland Lua file except the module itself, comments dropped.
callers="$(for f in "$REPO/files/desktop/hypr/hyprland.lua" "$REPO"/files/desktop/hypr/rime/*.lua; do
    [[ "${f##*/}" == gpu.lua ]] && continue
    grep -vE '^[[:space:]]*--' "$f"
done | grep -E 'rime\.gpu|rime\("gpu"\)|render_on_external_gpu' || true)"
if [[ -z "$callers" ]]; then
    ok "no shipped config line calls the module (it is opt-in)"
else
    bad "no shipped config line calls the module (it is opt-in)" "($callers)"
fi

# ── Part 3: the image build's own module/loader check ────────────────────────
# Containerfile.base fails the build when a shipped rime/*.lua is not named in
# hyprland.lua. gpu.lua must NOT be named (it is opt-in), so the check carries
# an exception. Run the stanza itself, paths pointed at this repository, so a
# missing exception fails here and not 50 minutes into an image build.
sec "the image build's module check accepts the shipped tree"
stanza="$(awk '/# Every static module named in the entry point/{on=1} on{print} on && /^    done; \\$/{n++; if(n==2) exit}' "$REPO/Containerfile.base")"
if [[ "$(printf '%s\n' "$stanza" | grep -c '^    done; \\$')" -ne 2 ]]; then
    bad "found the two module/loader loops in Containerfile.base"
else
    ok "found the two module/loader loops in Containerfile.base"
    script="$(printf '%s\n' "$stanza" | grep -vE '^[[:space:]]*#' | sed -e 's/; \\$/;/' \
        -e "s|/usr/share/rime/hypr|$REPO/files/desktop/hypr|g")"
    # A separate `sh -e`, as the RUN's `set -eux` is: errexit is ignored inside
    # an `if` condition in THIS shell, which would make the check vacuous.
    sh -e -c "$script" >/dev/null 2>&1; rc=$?
    if [[ $rc -eq 0 ]]; then
        ok "the shipped tree passes the build's module/loader check"
    else
        bad "the shipped tree passes the build's module/loader check" "(exit $rc)"
    fi
    # Negative control: a shipped module the entry point does not name must fail
    # the same check, or the step above proves nothing.
    mkdir -p "$WORK/tree/rime"; cp "$REPO/files/desktop/hypr/hyprland.lua" "$WORK/tree/"
    cp "$REPO"/files/desktop/hypr/rime/*.lua "$WORK/tree/rime/"; : > "$WORK/tree/rime/unwired.lua"
    script2="$(printf '%s\n' "$stanza" | grep -vE '^[[:space:]]*#' | sed -e 's/; \\$/;/' \
        -e "s|/usr/share/rime/hypr|$WORK/tree|g")"
    # Named so it sorts FIRST: the check must fail on it, not merely end on it.
    mv "$WORK/tree/rime/unwired.lua" "$WORK/tree/rime/aaa-unwired.lua"
    sh -e -c "$script2" >/dev/null 2>&1; rc=$?
    if [[ $rc -ne 0 ]]; then
        ok "negative control: an unwired module fails the build's check"
    else
        bad "negative control: an unwired module fails the build's check"
    fi
fi

printf '\nrime hypr-gpu-order: %d passed, %d failed, %d skipped\n' "$pass" "$fail" "$skipped"
[[ "$fail" -eq 0 ]]
