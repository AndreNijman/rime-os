#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  test-rime-notice-no-server.sh — the Rime notices when nothing on the session
#  bus serves notifications.
#
#  Measured on two laptops: rime-crash-notice failed 112 times (17 start-limit
#  hits) in a user manager with no notification server: notify-send answered
#  "ServiceUnknown", the helper exited 1, Restart=on-failure ran it again. The
#  GPU and storage notices recorded a notice as said BEFORE notify-send ran, so
#  a failed send lost it for good.
#
#  Runs the shipped helpers with the REAL notify-send on a private session bus
#  (dbus-run-session with a config that has no <servicedir>, so nothing on the
#  host can be activated or reached; a bus with the stock config would
#  auto-activate whatever the host has), first with no notification server,
#  then with tests/fake-notify-server.py owning org.freedesktop.Notifications:
#    1. no server: each notice exits 0, says why, and records nothing as said;
#    2. a server: the same notice is shown once and recorded;
#    3. a bus that cannot be reached at all is still a crash-notice failure
#       (exit 1: the unit's retry is for that);
#    4. a server that comes up after the crash notice first asked (a lingering
#       user manager starts before the desktop) still gets the notice.
#
#  Needs dbus-run-session, notify-send (libnotify) and python3-gi. Missing ones
#  SKIP locally and FAIL on CI (GITHUB_ACTIONS), so the suite cannot pass there
#  without running.
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LIBEXEC="${RIME_NOTICE_LIBEXEC_UNDER_TEST:-$REPO/files/system/libexec}"

missing=()
command -v dbus-run-session >/dev/null || missing+=(dbus-run-session)
command -v notify-send >/dev/null || missing+=(notify-send)
python3 -c 'import gi; gi.require_version("Gio", "2.0")' 2>/dev/null || missing+=(python3-gi)
if ((${#missing[@]})); then
    if [[ -n "${GITHUB_ACTIONS:-}" ]]; then
        echo "FAIL: missing ${missing[*]}" >&2; exit 1
    fi
    echo "SKIP: missing ${missing[*]}"; exit 0
fi

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cat > "$WORK/bus.conf" <<'CONF'
<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN" "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig><type>session</type><listen>unix:tmpdir=/tmp</listen><auth>EXTERNAL</auth>
<policy context="default"><allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/><allow own="*"/></policy></busconfig>
CONF

# Inputs each notice reads: a crash from this boot, a doctor that names an
# undriven NVIDIA GPU, a storage row needing attention, an available update.
printf 'boot-x\n' > "$WORK/boot_id"
printf 'c1\t%s\tpanic\tboot-x\tKernel panic - not syncing: test\t\t/x\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$WORK/history"
cat > "$WORK/rime" <<'EOF'
#!/usr/bin/env bash
case "${1:-} ${2:-}" in
    "doctor "*) echo '[WARN] NVIDIA GPU 10de:1b80 at 0000:01:00.0 is a Pascal GPU. No driver is loaded for it.'; exit 0 ;;
    "storage warnings") echo '[attention] /dev/sda health            the drive reports itself as failing'; exit 1 ;;
esac
exit 64
EOF
chmod +x "$WORK/rime"
printf 'state=available\ndigest=sha256:abc\n' > "$WORK/update-state"

export WORK LIBEXEC REPO
dbus-run-session --config-file="$WORK/bus.conf" -- bash -c '
set -uo pipefail
pass=0 fail=0
ok()  { printf "PASS  %s\n" "$1"; pass=$((pass+1)); }
bad() { printf "FAIL  %s %s\n" "$1" "${2:-}"; fail=$((fail+1)); }
run() {  # $1 = helper; stderr to $WORK/err; returns its status
    HOME="$WORK/home" XDG_STATE_HOME="$WORK/state" RIME_BIN="$WORK/rime" \
    RIME_CRASH_HISTORY="$WORK/history" RIME_BOOT_ID_FILE="$WORK/boot_id" \
    RIME_UPDATE_STATE="$WORK/update-state" RIME_LIVE_STATUS="$WORK/none" \
    RIME_CRASH_NOTICE_TRIES="${TRIES:-2}" RIME_CRASH_NOTICE_PAUSE="${PAUSE:-0}" \
        "$LIBEXEC/$1" >/dev/null 2>"$WORK/err"
}
seen() { [[ -s "$WORK/state/rime/$1" ]]; }
notices=(rime-crash-notice:crash-notice.seen rime-gpu-notice:gpu-notice.seen
         rime-storage-notice:storage-warnings.seen rime-update-notice:update-notice.seen)

printf "\n── no notification server on the bus ──\n"
probe=$(notify-send probe probe 2>&1)
if [[ "$probe" == *org.freedesktop.DBus.Error.ServiceUnknown* ]]; then
    ok "the bus has no notification server (notify-send: ServiceUnknown)"
else
    bad "the private bus is not empty: the rest would prove nothing"
fi
for n in "${notices[@]}"; do
    h=${n%%:*} f=${n#*:}
    run "$h"; rc=$?
    [[ $rc -eq 0 ]] && ok "$h exits 0 (no restart loop)" || bad "$h exits 0 (no restart loop)" "rc=$rc: $(cat "$WORK/err")"
    if seen "$f"; then bad "$h records nothing as said" "$f written"; else ok "$h records nothing as said"; fi
done
for h in rime-crash-notice rime-gpu-notice rime-storage-notice; do
    run "$h"
    grep -q "no notification server" "$WORK/err" && ok "$h says why in the journal" \
        || bad "$h says why in the journal" "$(cat "$WORK/err")"
done

printf "\n── a notification server that comes up late (a lingering manager, the desktop not up yet) ──\n"
# The crash notice keeps asking for a while; it must not give up at the first
# ServiceUnknown, or a crash is said a whole boot late.
rm -f "$WORK/ready"; mkfifo "$WORK/ready"
TRIES=40 PAUSE=0.25 run rime-crash-notice &
notice=$!
sleep 1.5
if kill -0 "$notice" 2>/dev/null; then ok "the crash notice is still waiting 1.5 s in"; else bad "the crash notice gave up at once"; fi
python3 "$REPO/tests/fake-notify-server.py" "$WORK/notify.jsonl" > "$WORK/ready" &
server=$!
if read -r -t 10 line < "$WORK/ready" && [[ "$line" == ready ]]; then
    ok "fake notification server owns org.freedesktop.Notifications"
else
    bad "fake notification server never became ready"
fi
wait "$notice"; rc=$?
if [[ $rc -eq 0 ]] && grep -q "Rime restarted after a system crash" "$WORK/notify.jsonl" 2>/dev/null && seen crash-notice.seen; then
    ok "it is said once the server appears, and recorded"
else
    bad "late server" "rc=$rc: $(cat "$WORK/err")"
fi
rm -rf "$WORK/state"

printf "\n── a notification server is on the bus ──\n"
for n in "${notices[@]}"; do
    h=${n%%:*} f=${n#*:}
    before=$(grep -c "\"op\": \"notify\"" "$WORK/notify.jsonl" 2>/dev/null)
    run "$h"; rc=$?
    after=$(grep -c "\"op\": \"notify\"" "$WORK/notify.jsonl" 2>/dev/null)
    [[ $rc -eq 0 && $after -eq $((before + 1)) ]] && ok "$h: the kept notice is shown" \
        || bad "$h: the kept notice is shown" "rc=$rc, notifications $before -> $after: $(cat "$WORK/err")"
    seen "$f" && ok "$h: and recorded as said" || bad "$h: and recorded as said"
    run "$h"
    again=$(grep -c "\"op\": \"notify\"" "$WORK/notify.jsonl" 2>/dev/null)
    [[ $again -eq $after ]] && ok "$h: once" || bad "$h: once" "shown again"
done
kill "$server" 2>/dev/null; wait "$server" 2>/dev/null

printf "\n── a bus that cannot be reached is still a crash-notice failure ──\n"
rm -rf "$WORK/state"
DBUS_SESSION_BUS_ADDRESS=unix:path=/nonexistent run rime-crash-notice; rc=$?
[[ $rc -ne 0 ]] && ok "exit $rc: the unit retries, as designed" || bad "unreachable bus exits non-zero" "rc=0"
seen crash-notice.seen && bad "and the crash is not marked announced" || ok "and the crash is not marked announced"

printf "\n%d passed, %d failed\n" "$pass" "$fail"
[[ $fail -eq 0 ]]
'
