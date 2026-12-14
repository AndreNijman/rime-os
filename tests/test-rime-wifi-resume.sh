#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  test-rime-wifi-resume.sh — the MT7925 resume repair
#  (files/system/system-sleep/rime-wifi-resume) picks the card by its driver
#  and judges that card's own link.
#
#  Regression: the hook took the FIRST wl* name. A USB Wi-Fi adapter
#  (wlp197s0f3u1, rtl8xxxu) sorts before the built-in card (wlp3s0, mt7925e),
#  so the hook saw a driver it does not repair and exited: no repair after any
#  lid-open for as long as the adapter was plugged in.
#
#  Regression: a gateway that drops ICMP (common on guest, school and
#  enterprise networks) read as a dead link, and the driver was reloaded on
#  every resume there. A ping-less gateway that answers every ARP request is
#  now healthy; the wedged card (no ping reply, ARP lost too) is still reloaded.
#
#  Fixture sysfs trees (RIME_SYSFS); systemd-run, ip, ping, arping, nmcli,
#  modprobe, logger and sleep are stubs on PATH that record what they were asked.
#
#  Run from anywhere:  ./tests/test-rime-wifi-resume.sh
# ─────────────────────────────────────────────────────────────────────────────
# shellcheck disable=SC2015  # ok && pass || fail: ok never fails
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOOK="${ROOT}/files/system/system-sleep/rime-wifi-resume"

pass=0
fail=0
ok()  { printf 'PASS  %s\n' "$1"; pass=$((pass + 1)); }
bad() { printf 'FAIL  %s\n' "$1"; fail=$((fail + 1)); [ -n "${2:-}" ] && printf '      %s\n' "$2"; }

WORK="$(mktemp -d "${TMPDIR:-/tmp}/rime-wifi-resume-XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

# ── Fixture sysfs: interface -> device/driver symlink, as the kernel lays it out
iface() {  # root name driver
    mkdir -p "$1/bus/drivers/$3" "$1/devices/$2" "$1/class/net/$2"
    ln -s "$1/bus/drivers/$3" "$1/devices/$2/driver"
    ln -s "$1/devices/$2" "$1/class/net/$2/device"
}
BOTH="${WORK}/sys-both";    iface "$BOTH" wlp197s0f3u1 rtl8xxxu; iface "$BOTH" wlp3s0 mt7925e
ONLY="${WORK}/sys-l16";     iface "$ONLY" wlp3s0 mt7925e
DONGLE="${WORK}/sys-dongle"; iface "$DONGLE" wlp197s0f3u1 rtl8xxxu
NONE="${WORK}/sys-none";    mkdir -p "$NONE/class/net"

# ── Stubs. ROUTES = "dev=gw ..." (the default route each interface has);
#    ROUTE_AFTER = how many `ip route ... dev X` queries answer nothing before
#    the route appears (DHCP still running); PING_RC = what ping returns;
#    ARP = one word per arping call, 1 = the gateway replied, anything else or
#    no word left = no reply.
BIN="${WORK}/bin"; mkdir -p "$BIN"
LOG="${WORK}/calls"
for t in systemd-run nmcli modprobe logger sleep; do
    printf '#!/usr/bin/env bash\nprintf "%%s %%s\\n" "%s" "$*" >> "%s"\n' "$t" "$LOG" > "$BIN/$t"
done
cat > "$BIN/ip" <<EOF
#!/usr/bin/env bash
printf 'ip %s\n' "\$*" >> "$LOG"
dev=""; prev=""
for a in "\$@"; do [ "\$prev" = dev ] && dev="\$a"; prev="\$a"; done
if [ -n "\$dev" ] && [ -n "\${ROUTE_AFTER:-}" ]; then
    n=\$(( \$(cat "$LOG.ipn" 2>/dev/null || echo 0) + 1 )); echo "\$n" > "$LOG.ipn"
    [ "\$n" -le "\$ROUTE_AFTER" ] && exit 0
fi
for r in \${ROUTES:-}; do
    d="\${r%%=*}"; g="\${r#*=}"
    if [ -z "\$dev" ] || [ "\$dev" = "\$d" ]; then
        echo "default via \$g dev \$d proto dhcp metric 600"
        [ -n "\$dev" ] && exit 0
    fi
done
EOF
cat > "$BIN/ping" <<EOF
#!/usr/bin/env bash
printf 'ping %s\n' "\$*" >> "$LOG"
exit "\${PING_RC:-0}"
EOF
cat > "$BIN/arping" <<EOF
#!/usr/bin/env bash
printf 'arping %s\n' "\$*" >> "$LOG"
n=\$(( \$(cat "$LOG.arpn" 2>/dev/null || echo 0) + 1 )); echo "\$n" > "$LOG.arpn"
set -- \${ARP:-}
[ "\${!n:-0}" = 1 ]
EOF
chmod +x "$BIN"/*

run() {  # sysfs phase [VAR=value...]
    local sys="$1" phase="$2"; shift 2
    : > "$LOG"; rm -f "$LOG.ipn" "$LOG.arpn"
    env PATH="$BIN:$PATH" RIME_SYSFS="$sys" "$@" bash "$HOOK" "$phase" >/dev/null 2>&1
}
called() { grep -q -- "$1" "$LOG"; }
count()  { grep -c -- "$1" "$LOG"; }

# ── post: which card starts the probe ───────────────────────────────────────
run "$BOTH" post
called "^systemd-run .*--unit=rime-wifi-resume-probe .* probe$" \
    && ok "USB adapter sorted first: the MT7925 card still gets its resume probe" \
    || bad "USB adapter sorted first" "calls: $(tr '\n' '|' < "$LOG")"

run "$ONLY" post
called "^systemd-run .* probe$" && ok "MT7925 alone: probe started" \
    || bad "MT7925 alone" "calls: $(tr '\n' '|' < "$LOG")"

run "$DONGLE" post
! called "^systemd-run" && ok "only a USB adapter: nothing to repair, no probe" \
    || bad "only a USB adapter" "calls: $(tr '\n' '|' < "$LOG")"

run "$NONE" post
! called "^systemd-run" && ok "no Wi-Fi at all: no probe" \
    || bad "no Wi-Fi" "calls: $(tr '\n' '|' < "$LOG")"

run "$BOTH" pre
[ ! -s "$LOG" ] && ok "pre (going to sleep): does nothing" \
    || bad "pre phase" "calls: $(tr '\n' '|' < "$LOG")"

# ── probe: the card's own route and link ────────────────────────────────────
run "$BOTH" probe ROUTES="wlp197s0f3u1=10.9.9.1" PING_RC=1
! called "^ping" && ! called "^modprobe" \
    && ok "default route only through the USB adapter: the MT7925 is not judged by it, no reload" \
    || bad "route through the adapter" "calls: $(tr '\n' '|' < "$LOG")"
called "^logger .*no default route on wlp3s0" && ok "  and the journal says which card had no route" \
    || bad "  journal names the card" "calls: $(tr '\n' '|' < "$LOG")"

run "$BOTH" probe ROUTES="wlp197s0f3u1=10.9.9.1 wlp3s0=192.168.1.1" PING_RC=1
called "^ping -I wlp3s0 .*192.168.1.1$" && ok "failing MT7925 link: pinged through wlp3s0 to its own gateway" \
    || bad "ping through the card" "calls: $(tr '\n' '|' < "$LOG")"
called "^modprobe -r mt7925e" && called "^modprobe mt7925e$" && ok "  and the driver is reloaded" \
    || bad "  driver reloaded" "calls: $(tr '\n' '|' < "$LOG")"

run "$BOTH" probe ROUTES="wlp197s0f3u1=10.9.9.1 wlp3s0=192.168.1.1" PING_RC=0
called "^ping -I wlp3s0 " && ! called "^modprobe" && ok "healthy MT7925 link: no reload" \
    || bad "healthy link" "calls: $(tr '\n' '|' < "$LOG")"

# ── probe: a gateway that drops ping ────────────────────────────────────────
run "$ONLY" probe ROUTES="wlp3s0=10.0.0.1" PING_RC=1 ARP="1 1 1"
called "^arping -q -c 1 -w 1 -I wlp3s0 10.0.0.1$" && ! called "^modprobe" && ! called "^nmcli" \
    && ok "gateway drops ping but answers 3 of 3 ARP requests: no reload" \
    || bad "ping-less gateway" "calls: $(tr '\n' '|' < "$LOG")"
called "^logger .*does not answer ping but answered 3 of 3 ARP" && ok "  and the journal says why" \
    || bad "  journal says why" "calls: $(tr '\n' '|' < "$LOG")"

run "$ONLY" probe ROUTES="wlp3s0=10.0.0.1" PING_RC=1 ARP=""
[ "$(count "^modprobe -r mt7925e")" -eq 1 ] && [ "$(count "^modprobe mt7925e$")" -eq 1 ] \
    && ok "dead link (no ping reply, no ARP reply): the driver is reloaded exactly once" \
    || bad "dead link" "calls: $(tr '\n' '|' < "$LOG")"
[ "$(count "^arping")" -eq 1 ] && ok "  and ARP stops at the first miss (1 s, not 3)" \
    || bad "  ARP stops at the first miss" "calls: $(tr '\n' '|' < "$LOG")"
called "^logger .*failing after resume (no ping reply, 0 of 3 ARP replies)" \
    && ok "  and the journal gives both counts" \
    || bad "  journal gives both counts" "calls: $(tr '\n' '|' < "$LOG")"

run "$ONLY" probe ROUTES="wlp3s0=10.0.0.1" PING_RC=1 ARP="1 1 0"
called "^modprobe -r mt7925e" && called "^logger .*2 of 3 ARP replies" \
    && ok "lossy link (no ping reply, 2 of 3 ARP replies): still the wedged card, reloaded" \
    || bad "lossy link" "calls: $(tr '\n' '|' < "$LOG")"

run "$ONLY" probe ROUTES="wlp3s0=10.0.0.1" PING_RC=0 ARP="0 0 0"
! called "^arping" && ! called "^modprobe" \
    && ok "ping answered: healthy on the first sign, no ARP asked" \
    || bad "ping answered" "calls: $(tr '\n' '|' < "$LOG")"

run "$BOTH" probe ROUTES="wlp197s0f3u1=10.9.9.1 wlp3s0=10.0.0.1" PING_RC=1 ARP="1 1 1"
called "^arping .*-I wlp3s0 10.0.0.1$" && ! called "^arping .*wlp197s0f3u1" && ! called "^modprobe" \
    && ok "USB adapter present: ARP asks through the MT7925 card, for its own gateway" \
    || bad "ARP through the card" "calls: $(tr '\n' '|' < "$LOG")"

# ── probe: the route arrives while the probe waits ──────────────────────────
run "$ONLY" probe ROUTES="wlp3s0=10.0.0.1" ROUTE_AFTER=3 PING_RC=0
[ "$(count "^sleep 1$")" -eq 3 ] && called "^ping -I wlp3s0 .*10.0.0.1$" && ! called "no default route" \
    && ok "no route for 3 s, then one: judged on the route that arrived" \
    || bad "route arrives late" "calls: $(tr '\n' '|' < "$LOG")"

run "$ONLY" probe ROUTES="wlp3s0=10.0.0.1" ROUTE_AFTER=99 PING_RC=1
! called "^ping" && ! called "^arping" && ! called "^modprobe" && called "^logger .*no default route on wlp3s0" \
    && ok "no route within 20 s (no network in range): left alone" \
    || bad "no route at all" "calls: $(tr '\n' '|' < "$LOG")"

# ── the shipped copy is the same script ─────────────────────────────────────
bash -n "$HOOK" && ok "bash -n" || bad "bash -n"

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
