#!/usr/bin/env bash
# rime-greet-wait-gpu: greetd's ExecStartPre that holds the greeter until a
# real graphics driver has a DRM card (files/system/libexec/rime-greet-wait-gpu
# says why). Runs the shipped script against fixture /sys/class/drm trees.
set -u
cd "$(dirname "$0")/.." || exit 1
S=files/system/libexec/rime-greet-wait-gpu
pass=0; fail=0
ok()  { pass=$((pass + 1)); echo "PASS  $1"; }
bad() { fail=$((fail + 1)); echo "FAIL  $1"; }
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT

# card <tree> <name> <driver|-> [untagged]: a card whose device/driver link names <driver>, with a dev number
# (226:<n>, n counted per call) that udev has tagged "seat" unless the fourth argument says untagged.
minor=0
card() {
    mkdir -p "$1/$2/device" "$T/drivers/$3" "$1.tags/seat"
    [ "$3" = - ] || ln -sfn "$T/drivers/$3" "$1/$2/device/driver"
    minor=$((minor + 1)); echo "226:$minor" > "$1/$2/dev"
    [ "${4:-}" = untagged ] || : > "$1.tags/seat/c226:$minor"
}
# tag <tree> <name>: udev finishes with the card.
tag() { : > "$1.tags/seat/c$(cat "$1/$2/dev")"; }
# run <tree> <wait> [swap wait]: prints "<rc> <elapsed tenths> <output>"
run() {
    local t0 t1 out rc
    t0=$(date +%s%N)
    out="$(RIME_DRM_SYSFS="$1" RIME_UDEV_TAGS="$1.tags" RIME_UDEV_DATA="$1.data" RIME_GPU_WAIT="$2" RIME_GPU_SWAP_WAIT="${3:-60}" bash "$S" 2>&1)"; rc=$?
    t1=$(date +%s%N)
    echo "$rc $(( (t1 - t0) / 100000000 )) $out"
}

# a. a real driver's card is already there: no wait, nothing said.
D="$T/a"; card "$D" card0 simple-framebuffer; card "$D" card1 amdgpu; mkdir -p "$D/card1-eDP-1"
read -r rc el out <<<"$(run "$D" 5)"
[ "$rc" = 0 ] && [ "$el" -le 3 ] && [ -z "$out" ] && ok "a real card: returns at once, silently" || bad "a real card: rc=$rc ${el}00 ms '$out'"

# b. only the firmware framebuffer: waits the whole bound, then lets the greeter start.
D="$T/b"; card "$D" card0 simple-framebuffer
read -r rc el out <<<"$(run "$D" 1)"
[ "$rc" = 0 ] && [ "$el" -ge 9 ] && [ "$el" -le 25 ] && ok "firmware framebuffer only: waits the bound (${el}00 ms), exits 0" || bad "firmware framebuffer only: rc=$rc ${el}00 ms"
case "$out" in *"no graphics driver has a card after 1 s"*) ok "…and says it gave up" ;; *) bad "gave-up line missing: '$out'" ;; esac

# c. the real driver's card appears during the wait: returns then, not at the bound.
D="$T/c"; card "$D" card0 simple-framebuffer
( sleep 0.6; card "$D" card1 amdgpu ) &
read -r rc el out <<<"$(run "$D" 5)"; wait
[ "$rc" = 0 ] && [ "$el" -ge 5 ] && [ "$el" -le 20 ] && ok "driver arrives after 0.6 s: returned after ${el}00 ms" || bad "driver arrives late: rc=$rc ${el}00 ms"
case "$out" in *"waited "*" s for amdgpu"*) ok "…and names the driver it waited for" ;; *) bad "waited line missing: '$out'" ;; esac

# d. no card at all, and a card with no bound driver: both wait the bound and exit 0.
D="$T/d"; mkdir -p "$D"
read -r rc el out <<<"$(run "$D" 1)"
[ "$rc" = 0 ] && [ "$el" -ge 9 ] && ok "no card: waits the bound, exits 0" || bad "no card: rc=$rc ${el}00 ms"
D="$T/d2"; card "$D" card0 -
read -r rc el out <<<"$(run "$D" 1)"
[ "$rc" = 0 ] && [ "$el" -ge 9 ] && ok "a card with no driver bound is not a real card" || bad "driverless card: rc=$rc ${el}00 ms"

# e. a connector directory alone (card0-eDP-1) is not a card.
D="$T/e"; card "$D" card0-eDP-1 amdgpu
read -r rc el out <<<"$(run "$D" 1)"
[ "$rc" = 0 ] && [ "$el" -ge 9 ] && ok "a connector entry is not taken for a card" || bad "connector taken for a card: ${el}00 ms"

# e2. the real driver's card exists but udev has not tagged it for a seat yet: logind would refuse it ("No such
#     device", the greeter's compositor exits), so the wait goes on until udev has, and no longer.
D="$T/e2"; card "$D" card0 simple-framebuffer; card "$D" card1 amdgpu untagged
read -r rc el out <<<"$(run "$D" 1)"
[ "$rc" = 0 ] && [ "$el" -ge 9 ] && ok "a card udev has not tagged for a seat is not ready" || bad "untagged card taken: rc=$rc ${el}00 ms"
( sleep 0.6; tag "$D" card1 ) &
read -r rc el out <<<"$(run "$D" 5)"; wait
[ "$rc" = 0 ] && [ "$el" -ge 5 ] && [ "$el" -le 20 ] && ok "udev tags it after 0.6 s: returned after ${el}00 ms" || bad "tag arrives late: rc=$rc ${el}00 ms"

# e3. the real driver takes over the firmware card's NUMBER: the tag that is there is the removed card's until udev
#     has done the swap, and sway started before that gets the old card's removal and dies. Longer than the bound.
swap() {   # swap <tree>: firmware card0 known to udev since 100; replaced after 0.4 s by a real card0, same number
    D="$1"; card "$D" card0 simple-framebuffer; mkdir -p "$D.data"; N=$(cat "$D/card0/dev")
    printf 'I:100\nQ:seat\n' > "$D.data/c$N"
}
real() { ln -sfn "$T/drivers/bochs-drm" "$1/card0/device/driver"; }
mkdir -p "$T/drivers/bochs-drm"
swap "$T/e3"
( sleep 0.4; real "$D"; sleep 1.6; printf 'I:900\nQ:seat\n' > "$D.data/c$N" ) &
read -r rc el out <<<"$(run "$D" 1)"; wait
[ "$rc" = 0 ] && [ "$el" -ge 19 ] && [ "$el" -le 40 ] && ok "same number, udev still at the old card: waited for the swap (${el}00 ms), past the 1 s bound" || bad "swap not waited for: rc=$rc ${el}00 ms '$out'"
swap "$T/e4"
( sleep 0.4; real "$D" ) &
read -r rc el out <<<"$(run "$D" 1 2)"; wait
[ "$rc" = 0 ] && [ "$el" -ge 19 ] && [ "$el" -le 40 ] && ok "a swap udev never finishes: gives up at its own bound" || bad "endless swap: rc=$rc ${el}00 ms"
# The same number, but the real card was there from the start: nothing to compare with, no wait.
D="$T/e5"; card "$D" card0 amdgpu; mkdir -p "$D.data"; echo I:100 > "$D.data/c$(cat "$D/card0/dev")"
read -r rc el out <<<"$(run "$D" 5)"
[ "$rc" = 0 ] && [ "$el" -le 3 ] && ok "a real card from the start: no wait" || bad "real card held back: ${el}00 ms"

# f. a bad bound falls back to 5 s rather than looping for ever or not at all.
D="$T/a"
read -r rc el out <<<"$(run "$D" abc)"
[ "$rc" = 0 ] && ok "a non-numeric bound still exits 0" || bad "non-numeric bound: rc=$rc"

# g. the units run it before greetd, tolerating its absence, on both editions.
grep -qx 'ExecStartPre=-/usr/libexec/rime-greet-wait-gpu' files/system/units/50-rime-greetd-switch.conf \
    && ok "bootc drop-in runs it as ExecStartPre" || bad "bootc drop-in does not run it"
grep -q 'libexec/rime-greet-wait-gpu' nix/modules/desktop.nix \
    && ok "NixOS greetd unit runs it" || bad "NixOS greetd unit does not run it"

echo "rime-greet-wait-gpu: $pass passed, $fail failed"
[ "$fail" = 0 ]
