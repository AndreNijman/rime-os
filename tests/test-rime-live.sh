#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  test-rime-live.sh — the live-update engine end to end, through the real
#  `rime` binary, against a fake sysroot.
#
#  What runs for real: the planner, the transaction record and audit log, the
#  live layer builder (copies, owners, modes, whiteouts, extension-release),
#  file verification after the merge, the activators' ordering, rollback, and
#  the status document the shell reads.
#
#  What is stubbed (on PATH): bootc, ostree, rpm, systemctl, systemd-sysext,
#  loginctl, systemd-run. The sysext stub "merges" by rebuilding the fake /usr
#  from the booted tree plus the layer, honouring whiteouts, so the engine's
#  own post-merge verification reads real files.
#
#  Runs inside `unshare -Urm` (uid 0 in a user and mount namespace) so the
#  builder can chown and create whiteouts, and so `rime update`'s absolute
#  helpers (/usr/bin/skopeo, the boot-path migration engine) can be replaced
#  by stubs for this process only: the image signature check then fails
#  closed, never reaching a registry. Nothing outside a temp directory is touched;
#  `RIME_LIVE_ROOT` prefixes every path the engine uses.
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
set +e
cd "$(dirname "$0")" || exit 2
REPO="$(cd .. && pwd)"

if [ "${RIME_LIVE_IN_NS:-0}" != 1 ]; then
    RIME_BIN=${RIME_BIN:-$REPO/rimed/target/debug/rime}
    if [ ! -x "$RIME_BIN" ]; then
        echo "building the rime binary (not found at $RIME_BIN)…"
        ( cd "$REPO/rimed" && cargo build --locked --bin rime ) || { echo "FATAL: build failed"; exit 2; }
    fi
    command -v unshare >/dev/null || { echo "SKIP: no unshare"; exit 0; }
    if ! unshare -Urm true 2>/dev/null; then
        echo "SKIP: user namespaces are not available here"
        exit 0
    fi
    exec env RIME_LIVE_IN_NS=1 RIME_BIN="$RIME_BIN" unshare -Urm "$(pwd)/$(basename "$0")" "$@"
fi

T=$(mktemp -d /tmp/rime-live-test.XXXXXX)
trap 'rm -rf "$T"' EXIT
R="$T/root"
B=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
S=cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc
BD="$R/sysroot/ostree/deploy/default/deploy/$B.0"
SD="$R/sysroot/ostree/deploy/default/deploy/$S.0"

pass=0; fail=0
ok()  { printf 'PASS  %s\n' "$1"; pass=$((pass+1)); }
bad() { printf 'FAIL  %s  %s\n' "$1" "$2"; fail=$((fail+1)); }

mkdir -p "$T/bin"
cat > "$T/bin/bootc" <<STUB
#!/bin/sh
echo "bootc \$*" >> "$T/calls"
# The staged deployment is download-only until --from-downloaded unlocks it.
case "\$*" in
  *--download-only*) echo true > "$T/dlonly" ;;
  *--from-downloaded*) echo false > "$T/dlonly" ;;
esac
case "\$1" in
  status) sed "s/@DLONLY@/\$(cat "$T/dlonly" 2>/dev/null || echo false)/; s/@SOFT@/\$(cat "$T/soft" 2>/dev/null || echo true)/" "$T/bootc-status.json" ;;
esac
STUB
cat > "$T/bin/ostree" <<STUB
#!/bin/sh
echo "ostree \$*" >> "$T/calls"
cat "$T/ostree-diff"
STUB
cat > "$T/bin/rpm" <<STUB
#!/bin/sh
case "\$*" in *"$S"*) cat "$T/rpm-staged" ;; *) cat "$T/rpm-booted" ;; esac
STUB
# rime-remoted is a USER unit (Containerfile.base): the system manager answers
# for it the way the real one did on 2026-12-14, and each user manager from
# $T/remoted-state (is-active) and $T/remoted-rc (the restart's exit code; a
# restart that works leaves it active).
# rimed's restart exits $T/rimed-rc.
cat > "$T/bin/systemctl" <<STUB
#!/bin/sh
echo "systemctl \$*" >> "$T/calls"
case "\$*" in
  "--user --machine="*"is-active rime-remoted.service")
    st=\$(cat "$T/remoted-state" 2>/dev/null || echo active); echo "\$st"; [ "\$st" = active ] ;;
  "--user --machine="*"try-restart rime-remoted.service")
    rc=\$(cat "$T/remoted-rc" 2>/dev/null || echo 0); [ "\$rc" = 0 ] && echo active > "$T/remoted-state"; exit "\$rc" ;;
  "--user --machine="*"show -p MainPID --value rime-remoted.service") echo 4343 ;;
  *rime-remoted.service*) [ "\$1" = --user ] && exit 0
    echo "Failed to \$1 rime-remoted.service: Unit rime-remoted.service not found." >&2; exit 5 ;;
  *list-units*) printf 'rimed.service loaded active running Rime\n' ;;
  "restart rimed.service") exit \$(cat "$T/rimed-rc" 2>/dev/null || echo 0) ;;
  *"is-active rimed.service"*) echo active ;;
  *"show -p MainPID --value rimed.service"*) echo 4242 ;;
esac
STUB
cat > "$T/bin/systemd-sysext" <<STUB
#!/bin/sh
echo "systemd-sysext \$*" >> "$T/calls"
[ -f "$T/sysext.fail" ] && exit 1
# A merge: /usr = booted /usr + the layer, whiteouts removing.
rm -rf "$R/usr"; cp -a "$BD/usr" "$R/usr"
L="$R/run/extensions/rime-live"
[ -d "\$L/usr" ] || exit 0
( cd "\$L" && find usr -mindepth 1 ) | while read -r p; do
  if [ -c "\$L/\$p" ]; then rm -rf "$R/\$p"
  elif [ -d "\$L/\$p" ] && [ ! -L "\$L/\$p" ]; then mkdir -p "$R/\$p"
  else rm -rf "$R/\$p"; cp -a "\$L/\$p" "$R/\$p"; fi
done
STUB
cat > "$T/bin/loginctl" <<STUB
#!/bin/sh
case "\$1" in
  list-sessions)
    if [ -f "$T/late-login" ]; then rm -f "$T/late-login"; exit 0; fi
    [ -f "$T/nobody" ] || echo "4 1000 andre seat0 2684 user tty1 no -" ;;
  show-session) printf 'Type=wayland\nClass=user\nRemote=no\nState=active\nDesktop=%s\nService=greetd\nName=andre\nUser=1000\nLockedHint=%s\n' "\$(cat "$T/desktop" 2>/dev/null || echo hyprland)" "\$(cat "$T/locked")" ;;
esac
STUB
cat > "$T/bin/systemd-run" <<STUB
#!/bin/sh
echo "systemd-run \$*" >> "$T/calls"
# helper-rc applies to the new revision only: putting the old shell back ("-") works.
case "\$*" in *" shell - "*|*" hypr - "*) rc=0 ;; *) rc=\$(cat "$T/helper-rc" 2>/dev/null || echo 0) ;; esac
echo "running shell revision new-shell (pid 77)"
exit \$rc
STUB
chmod +x "$T"/bin/*
export PATH="$T/bin:$PATH" RIME_LIVE_ROOT="$R"

mkfile() { mkdir -p "$(dirname "$1")"; printf '%s' "$2" > "$1"; }

setup() {
    rm -rf "$R" "$T/calls" "$T/helper-rc" "$T/sysext.fail" "$T/dlonly" "$T/soft" \
        "$T/nobody" "$T/remoted-state" "$T/remoted-rc" "$T/rimed-rc" "$T/desktop" "$T/late-login"
    mkdir -p "$R/proc/sys/kernel/random" "$R/proc/4242" "$R/proc/4343" "$R/var/lib/rime/pkg" "$R/run/extensions"
    echo "boot-1" > "$R/proc/sys/kernel/random/boot_id"
    for d in "$BD" "$SD"; do
        mkfile "$d/usr/lib/os-release" $'ID=fedora\nVERSION_ID=45\n'
        mkfile "$d/usr/share/rime-shell/shell.qml" "old shell"
        mkfile "$d/usr/share/rime-shell/src/Gone.qml" "old"
        mkfile "$d/usr/share/rime-shell/.rime-shell-commit" "old-shell"
        mkfile "$d/usr/bin/rimed" "old rimed"
        mkfile "$d/usr/share/rime/release.json" '{"id":"2026.10.10"}'
        mkdir -p "$d/usr/lib/sysimage/rpm"
    done
    mkfile "$SD/usr/share/rime-shell/shell.qml" "new shell"
    mkfile "$SD/usr/share/rime-shell/src/New.qml" "new"
    rm "$SD/usr/share/rime-shell/src/Gone.qml"
    mkfile "$SD/usr/share/rime-shell/.rime-shell-commit" "new-shell"
    mkfile "$SD/usr/share/rime/release.json" '{"id":"2026.10.11"}'
    chmod 0755 "$SD/usr/bin/rimed"
    cp -a "$BD/usr" "$R/usr"
    ln -s /usr/bin/rimed "$R/proc/4242/exe"
    ln -s /usr/bin/rime-remoted "$R/proc/4343/exe"
    echo no > "$T/locked"
    printf 'systemd 0:262-3.fc45 x86_64\n' > "$T/rpm-booted"
    printf 'systemd 0:262-3.fc45 x86_64\n' > "$T/rpm-staged"
    cat > "$T/ostree-diff" <<EOF
M    /usr/share/rime-shell/shell.qml
M    /usr/share/rime-shell/.rime-shell-commit
A    /usr/share/rime-shell/src/New.qml
D    /usr/share/rime-shell/src/Gone.qml
M    /usr/share/rime/release.json
EOF
    cat > "$T/bootc-status.json" <<EOF
{"status":{"booted":{"image":{"image":{"image":"ghcr.io/andrenijman/rime-os:daily","transport":"registry"},"imageDigest":"sha256:$(printf b%.0s $(seq 64))"},"ostree":{"checksum":"$B","deploySerial":0,"stateroot":"default"},"downloadOnly":false,"softRebootCapable":true},
"staged":{"image":{"image":{"image":"ghcr.io/andrenijman/rime-os:daily","transport":"registry"},"imageDigest":"sha256:$(printf c%.0s $(seq 64))"},"ostree":{"checksum":"$S","deploySerial":0,"stateroot":"default"},"downloadOnly":@DLONLY@,"softRebootCapable":@SOFT@},"rollback":null}}
EOF
    # What `rime update` leaves after verifying the staged digest.
    mkdir -p "$R/var/lib/rime/live"
    cat > "$R/var/lib/rime/live/txn.json" <<EOF
{"schema":1,"id":"t0","boot_id":"boot-1","state":"deferred","booted_digest":"sha256:$(printf b%.0s $(seq 64))",
 "target_digest":"sha256:$(printf c%.0s $(seq 64))","target_release":null,"plan":null,"layer":null,"previous_layer":null,
 "outcomes":{},"history":[{"state":"discovered","at":1,"note":""},{"state":"verified","at":2,"note":""},
 {"state":"staged","at":3,"note":""},{"state":"planned","at":4,"note":""},{"state":"deferred","at":5,"note":""}]}
EOF
}

apply() { "$RIME_BIN" live apply > "$T/out" 2>&1; echo $?; }
jq_() { python3 -I -c "import json,sys; d=json.load(open('$R/run/rime-live/status.json')); print(eval(sys.argv[1]))" "$1"; }
comp_state() { jq_ "[c['state'] for c in d['components'] if c['component']=='$1'][0]"; }
L="$R/run/extensions/rime-live"

# 1. A shell-only release in an unlocked session activates live.
setup
rc=$(apply)
if [ "$rc" = 0 ] && [ "$(cat "$R/usr/share/rime-shell/shell.qml")" = "new shell" ]; then ok "shell release: new files are what /usr reads"; else bad "shell release" "rc=$rc $(cat "$T/out")"; fi
[ ! -e "$R/usr/share/rime-shell/src/Gone.qml" ] && [ -c "$L/usr/share/rime-shell/src/Gone.qml" ] && ok "removed file is an overlay whiteout" || bad "whiteout" "$(ls -l "$L/usr/share/rime-shell/src" 2>&1)"
[ ! -e "$L/usr/share/rime/release.json" ] && ok "release.json never enters the live layer" || bad "release.json in layer" ""
grep -q '^ID=fedora$' "$L/usr/lib/extension-release.d/extension-release.rime-live" && grep -q '^VERSION_ID=45$' "$L/usr/lib/extension-release.d/extension-release.rime-live" && ok "extension-release matches the booted OS" || bad "extension-release" ""
grep -q 'systemd-run --user --machine=andre@.host .*rime-live-session shell new-shell 4' "$T/calls" && ok "shell replaced through the session helper with the staged revision" || bad "helper call" "$(grep systemd-run "$T/calls")"
[ "$(jq_ "d['state']")" = active ] && [ "$(comp_state shell)" = active ] && ok "status.json: active, shell active" || bad "status" "$(cat "$R/run/rime-live/status.json")"
[ "$(stat -c %a "$R/run/rime-live/status.json")" = 644 ] && [ "$(stat -c %a "$R/var/lib/rime/live/txn.json")" = 600 ] && ok "status world-readable, record root-only" || bad "modes" ""
grep -q '"state":"active"' "$R/var/lib/rime/live/history.jsonl" && ok "audit log records the transaction" || bad "history" ""
grep -q 'bootc upgrade' "$T/calls" && bad "apply must not stage or queue" "$(grep bootc "$T/calls")" || ok "apply never runs bootc upgrade"

# 2. Live rollback removes the layer and puts the old shell back.
"$RIME_BIN" live rollback > "$T/out" 2>&1; rc=$?
if [ "$rc" = 0 ] && [ ! -e "$L" ] && [ "$(cat "$R/usr/share/rime-shell/shell.qml")" = "old shell" ]; then ok "rime live rollback restores the booted files"; else bad "rollback" "rc=$rc $(cat "$T/out")"; fi
grep -q 'rime-live-session shell - 4' "$T/calls" && ok "rollback restarts the old shell leniently" || bad "rollback helper" "$(grep systemd-run "$T/calls")"
[ "$(jq_ "d['state']")" = rolled-back ] && ok "status.json: rolled-back" || bad "rollback status" ""
jq_ "d['summary']" | grep -q 'removed on request' && ok "status.json: a requested rollback is not called a failure" || bad "rollback summary" "$(jq_ "d['summary']")"

# 2b. A later update deferred (screen locked) and left the earlier layer in
# place: rollback still removes it and restarts what it held, and the deferred
# record stays as it is.
setup; cp "$R/var/lib/rime/live/txn.json" "$T/txn-deferred.json"
apply >/dev/null
cp "$T/txn-deferred.json" "$R/var/lib/rime/live/txn.json"; : > "$T/calls"
"$RIME_BIN" live rollback > "$T/out" 2>&1; rc=$?
if [ "$rc" = 0 ] && [ ! -e "$L" ] && [ "$(cat "$R/usr/share/rime-shell/shell.qml")" = "old shell" ] \
    && grep -q 'rime-live-session shell - 4' "$T/calls"; then ok "rollback removes a layer an earlier transaction left"; else bad "rollback after deferral" "rc=$rc $(cat "$T/out")"; fi
grep -Eq '"state": ?"deferred","booted' "$R/var/lib/rime/live/txn.json" && ok "rollback leaves the later deferred record alone" || bad "deferred record" "$(head -c 300 "$R/var/lib/rime/live/txn.json")"
grep '"state":"layer-removed"' "$R/var/lib/rime/live/history.jsonl" | grep -q '"ok":true' && ok "that rollback is written to the audit log" || bad "rollback not audited" "$(tail -n 2 "$R/var/lib/rime/live/history.jsonl")"

# 3. Locked session: the shell is deferred, nothing is put in the layer.
setup; echo yes > "$T/locked"
rc=$(apply)
[ "$rc" = 0 ] && [ "$(comp_state shell)" = deferred ] && [ ! -e "$L/usr/share/rime-shell" ] && ! grep -q systemd-run "$T/calls" 2>/dev/null \
    && ok "locked: shell deferred, layer untouched, helper never run" || bad "locked" "rc=$rc $(cat "$T/out")"
[ "$(cat "$R/usr/share/rime-shell/shell.qml")" = "old shell" ] && ok "locked: /usr still reads the booted shell" || bad "locked files" ""
# 3b. bootc says the STAGED deployment cannot be soft-rebooted into (the
# booted one still says it can): no soft reboot is recommended.
setup; echo yes > "$T/locked"; echo false > "$T/soft"
apply >/dev/null
jq_ "d['recommendation']" | grep -q 'soft-reboot' && bad "soft reboot recommended for a staged deployment bootc cannot enter" "$(jq_ "d['recommendation']")" || ok "no soft reboot recommended when the staged deployment cannot take one"

# 4. The helper fails: everything is undone.
setup; echo 1 > "$T/helper-rc"
rc=$(apply)
if [ "$rc" = 1 ] && [ ! -e "$L" ] && [ "$(cat "$R/usr/share/rime-shell/shell.qml")" = "old shell" ] && [ "$(comp_state shell)" = failed-rolled-back ]; then ok "failed activation rolls back"; else bad "rollback on failure" "rc=$rc $(cat "$T/out")"; fi
[ "$(jq_ "d['state']")" = rolled-back ] && ok "status.json: rolled-back after failure" || bad "fail status" "$(jq_ "d['state']")"

# 5. The helper reports the session locked at the last moment: deferred, undone, exit 0.
setup; echo 3 > "$T/helper-rc"
rc=$(apply)
[ "$rc" = 0 ] && [ ! -e "$L/usr/share/rime-shell" ] && [ "$(comp_state shell)" = deferred ] && ok "late lock: deferred and the shell files withdrawn" || bad "late lock" "rc=$rc $(cat "$T/out")"
jq_ "d['summary']" | grep -q 'session locked' && ok "status.json: a late lock is not called a failure" || bad "late lock summary" "$(jq_ "d['summary']")"

# 6. The sysext merge fails: nothing claimed.
setup; : > "$T/sysext.fail"
rc=$(apply)
[ "$rc" = 1 ] && [ "$(comp_state shell)" != active ] && ok "merge failure is reported, not claimed" || bad "sysext fail" "rc=$rc"

# 7. rimed: daemon-reload, restart, and its running binary checked.
setup
mkfile "$SD/usr/bin/rimed" "new rimed"
printf 'M    /usr/bin/rimed\nM    /usr/share/rime/release.json\n' > "$T/ostree-diff"
rc=$(apply)
if [ "$rc" = 0 ] && grep -q 'systemctl restart rimed.service' "$T/calls" && [ "$(comp_state rime-daemon)" = active ]; then ok "rimed restarted live and verified"; else bad "rimed" "rc=$rc $(cat "$T/out")"; fi

# 7b. rimed's restart fails: a failed SYSTEM unit restart still rolls back and
# fails the step, as before.
setup; echo 1 > "$T/rimed-rc"
mkfile "$SD/usr/bin/rimed" "new rimed"
printf 'M    /usr/bin/rimed\nM    /usr/share/rime/release.json\n' > "$T/ostree-diff"
rc=$(apply)
[ "$rc" = 1 ] && [ ! -e "$L/usr/bin/rimed" ] && [ "$(comp_state rime-daemon)" = failed ] \
    && ok "a failed rimed restart is reported and the layer withdrawn" || bad "rimed restart failure" "rc=$rc state=$(comp_state rime-daemon) $(cat "$T/out")"

# 7c-7g. rime-remoted is a USER unit: restarted in the logged-in person's
# manager, never through the system manager (which has no such unit), and a
# per-user restart that cannot be delivered never fails the update.
remoted_setup() {
    setup
    for d in "$BD" "$SD"; do mkfile "$d/usr/bin/rime-remoted" "old remoted"; done
    mkfile "$SD/usr/bin/rime-remoted" "new remoted"
    printf 'M    /usr/bin/rime-remoted\nM    /usr/share/rime/release.json\n' > "$T/ostree-diff"
}
sys_remoted() { grep -E '^systemctl (restart|try-restart|is-active|show) .*rime-remoted' "$T/calls"; }
remoted_setup
rc=$(apply)
if [ "$rc" = 0 ] && grep -qx 'systemctl --user --machine=andre@.host try-restart rime-remoted.service' "$T/calls" \
    && ! sys_remoted && [ "$(cat "$R/usr/bin/rime-remoted")" = "new remoted" ] && [ "$(comp_state rime-services)" = active ]; then
    ok "rime-remoted restarted in the user's own manager, not the system one"
else bad "rime-remoted user restart" "rc=$rc $(sys_remoted) $(cat "$T/out")"; fi
remoted_setup; : > "$T/nobody"
rc=$(apply)
[ "$rc" = 0 ] && ! grep -q 'rime-remoted' "$T/calls" && grep -q 'nobody is logged in' "$T/out" && [ -e "$L/usr/bin/rime-remoted" ] \
    && [ "$(comp_state rime-services)" = active-at-next-use ] && ok "nobody logged in: rime-remoted installed live, picked up at the next login" || bad "rime-remoted nobody" "rc=$rc $(cat "$T/out")"
remoted_setup; echo inactive > "$T/remoted-state"
rc=$(apply)
[ "$rc" = 0 ] && ! grep -q 'try-restart' "$T/calls" && grep -q 'rime-remoted.service is inactive' "$T/out" \
    && [ "$(comp_state rime-services)" = active-at-next-use ] && ok "a stopped rime-remoted is left stopped" || bad "rime-remoted stopped" "rc=$rc $(cat "$T/out")"
remoted_setup; echo 1 > "$T/remoted-rc"
rc=$(apply)
[ "$rc" = 0 ] && [ -e "$L/usr/bin/rime-remoted" ] && grep -q 'was NOT restarted' "$T/out" \
    && grep -q 'warning: rime-remoted.service could not be restarted for andre' "$T/out" \
    && [ "$(comp_state rime-services)" = active-at-next-use ] && ! grep -q 'active now' "$T/out" \
    && ok "a per-user restart that fails is reported as not restarted, and the update still succeeds" \
    || bad "rime-remoted restart fails" "rc=$rc state=$(comp_state rime-services) $(cat "$T/out")"
# A copy still starting counts as running: it is restarted once it settles.
remoted_setup; echo activating > "$T/remoted-state"
rc=$(apply)
[ "$rc" = 0 ] && grep -qx 'systemctl --user --machine=andre@.host try-restart rime-remoted.service' "$T/calls" \
    && [ "$(comp_state rime-services)" = active ] && ok "an activating rime-remoted is restarted too" || bad "rime-remoted activating" "rc=$rc $(cat "$T/out")"
# Someone logs in after the update was measured: the restart still reaches them.
remoted_setup; : > "$T/late-login"
rc=$(apply)
[ "$rc" = 0 ] && grep -qx 'systemctl --user --machine=andre@.host try-restart rime-remoted.service' "$T/calls" \
    && [ "$(comp_state rime-services)" = active ] && ok "a login after measuring is reached by the restart" || bad "rime-remoted late login" "rc=$rc $(cat "$T/out")"
# Only the unit file changes: the running relay is restarted under the new
# definition, after its manager re-read it. In a gamescope-only session too.
remoted_setup; echo gamescope > "$T/desktop"
mkfile "$SD/usr/lib/systemd/user/rime-remoted.service" "[Service]"
printf 'A    /usr/lib/systemd/user/rime-remoted.service\n' > "$T/ostree-diff"
rc=$(apply)
seq_="$(grep -E -- '--user --machine=andre@.host (daemon-reload|try-restart)' "$T/calls" | sed 's/.*@.host //' | tr '\n' '|')"
[ "$rc" = 0 ] && [ "$seq_" = "daemon-reload|try-restart rime-remoted.service|" ] \
    && ok "a new relay unit file: user manager reloaded, then the relay restarted (gamescope session)" || bad "rime-remoted unit file" "rc=$rc seq=$seq_ $(cat "$T/out")"
# Undoing an activation re-runs its restarts: the user one must not turn the
# undo into a failure either. The shell helper fails, the step rolls back.
remoted_setup; echo 1 > "$T/helper-rc"
printf 'M    /usr/bin/rime-remoted\nM    /usr/share/rime-shell/shell.qml\n' > "$T/ostree-diff"
rc=$(apply)
[ "$rc" = 1 ] && [ "$(jq_ "d['state']")" = rolled-back ] && ! sys_remoted \
    && [ "$(grep -c 'try-restart rime-remoted' "$T/calls")" = 2 ] \
    && ok "rollback restarts rime-remoted in the user's manager and completes" || bad "rime-remoted rollback" "rc=$rc state=$(jq_ "d['state']") $(cat "$T/out")"

# The table of user units in the engine matches where the image installs each
# restart-safe unit: a system unit under /usr/lib/systemd/system, a user unit
# under /usr/lib/systemd/user.
CL="$REPO/rimed/rimed-core/src/live/classify.rs"
safe=$(sed -n 's/^pub const RESTART_SAFE_UNITS: \[&str; [0-9]*\] = \[\(.*\)\];$/\1/p' "$CL" | tr -d '" ' | tr ',' ' ')
users=$(sed -n 's/^pub const USER_UNITS: \[&str; [0-9]*\] = \[\(.*\)\];$/\1/p' "$CL" | tr -d '" ' | tr ',' ' ')
scope_bad=""
[ -n "$safe" ] && [ -n "$users" ] || scope_bad="could not read the tables from $CL"
for u in $safe; do
    case " $users " in *" $u "*) want=user ;; *) want=system ;; esac
    grep -Eq "^COPY [^ ]+ /usr/lib/systemd/$want/$u\$" "$REPO/Containerfile.base" || scope_bad="$scope_bad $u is not installed as a $want unit;"
done
[ -z "$scope_bad" ] && ok "restart-safe units ($safe) are restarted in the manager the image installs them in" || bad "unit scope table" "$scope_bad"

# 8. A Rime binary whose libraries cannot be proven is deferred, with its dependents.
setup
cp /bin/true "$SD/usr/bin/rime"; cp /bin/true "$BD/usr/bin/rime"; printf 'x' >> "$SD/usr/bin/rime"
printf 'M    /usr/bin/rime\nM    /usr/share/rime-shell/shell.qml\n' > "$T/ostree-diff"
rc=$(apply)
[ "$(comp_state rime-tools)" = deferred ] && [ "$(comp_state shell)" = deferred ] && [ ! -e "$L/usr/bin/rime" ] \
    && ok "unproven libraries defer the tools and the shell that needs them" || bad "elf" "rc=$rc $(cat "$T/out")"

# 9. Kernel and systemd changes are reported with what they need, never acted on.
setup
printf 'M    /usr/lib/modules/7.2.10/vmlinuz\nM    /usr/lib/systemd/systemd\n' > "$T/ostree-diff"
mkfile "$SD/usr/lib/modules/7.2.10/vmlinuz" k; mkfile "$SD/usr/lib/systemd/systemd" s
rc=$(apply)
[ "$(comp_state kernel)" = pending ] && [ "$(comp_state systemd)" = pending ] && [ "$(jq_ "d['remaining']")" = kernel-transition ] \
    && ok "kernel/systemd: pending, remaining = kernel-transition" || bad "pending" "$(cat "$R/run/rime-live/status.json")"
grep -qE 'soft-reboot|reboot|kexec' "$T/calls" && bad "a disruptive command ran" "$(cat "$T/calls")" || ok "no reboot, soft-reboot or kexec was run"

# 10. Only a deployment `rime update` verified in this boot is ever activated.
setup; echo "boot-2" > "$R/proc/sys/kernel/random/boot_id"
rc=$(apply)
[ "$rc" = 1 ] && [ ! -e "$L" ] && grep -q 'not verified' "$T/out" && ok "unverified (other boot) staged deployment refused" || bad "verify gate" "rc=$rc $(cat "$T/out")"
setup; sed -i 's/cccc/dddd/' "$R/var/lib/rime/live/txn.json"
rc=$(apply)
[ "$rc" = 1 ] && [ ! -e "$L" ] && ok "a different staged digest is refused" || bad "digest gate" "rc=$rc"

# 11. An interrupted activation is undone on the next run.
setup
apply >/dev/null
python3 -I - "$R/var/lib/rime/live/txn.json" <<'EOF'
import json,sys
p=sys.argv[1]; t=json.load(open(p)); t["state"]="activating"; json.dump(t,open(p,"w"))
EOF
"$RIME_BIN" live apply --only rime-tools > "$T/out" 2>&1
grep -q '"state":"rolled-back"' "$R/var/lib/rime/live/history.jsonl" && grep -q 'interrupted mid-activation' "$T/out" \
    && ok "crash recovery undoes an interrupted activation" || bad "recovery" "$(cat "$T/out")"

# 12. status --json is the document, for anyone.
"$RIME_BIN" live status --json | python3 -I -c 'import json,sys; d=json.load(sys.stdin); assert d["schema"]==1' && ok "rime live status --json" || bad "status json" ""

# ── `rime update` itself ─────────────────────────────────────────────────────
# Both absolute helpers it may run are replaced, for this namespace only.
printf '#!/bin/sh\necho "skopeo stub: no registry in this test" >&2\nexit 1\n' > "$T/skopeo"
# The migration engine stub records that it ran (and with what), then answers
# with $T/migrate-rc: 10 (refused) unless a case says otherwise.
cat > "$T/boot-migrate" <<STUB
#!/bin/sh
echo "\$*" >> "$T/migrate-ran"
exit \$(cat "$T/migrate-rc" 2>/dev/null || echo 10)
STUB
chmod +x "$T/skopeo" "$T/boot-migrate"
[ -e /usr/bin/skopeo ] && mount --bind "$T/skopeo" /usr/bin/skopeo
ENGINE_STUBBED=0
if [ -e /usr/libexec/rime-boot-migrate ]; then
    mount --bind "$T/boot-migrate" /usr/libexec/rime-boot-migrate && ENGINE_STUBBED=1
fi
export HOME="$T/home"; mkdir -p "$HOME"
upd() { "$RIME_BIN" update --force --fsync --skip-packages --skip-flatpak --skip-firmware "$@" > "$T/out" 2>&1; echo $?; }
nolayer_setup() { setup; rm -f "$R/var/lib/rime/live/txn.json"; }
bootc_seq() { grep '^bootc upgrade' "$T/calls" | sed 's/^bootc upgrade *//' | tr '\n' '|'; }

# 13. No signature, no --allow-unverified: nothing is pulled.
nolayer_setup
rc=$(upd)
[ "$rc" != 0 ] && ! grep -q '^bootc upgrade' "$T/calls" && [ ! -e "$L" ] && ok "update: unverifiable image refused before any pull" || bad "update refusal" "rc=$rc $(bootc_seq) $(tail -3 "$T/out")"

# 14. --plan: downloads to measure, never queues, never activates.
nolayer_setup
rc=$(upd --plan --allow-unverified)
[ "$rc" = 0 ] && [ "$(bootc_seq)" = "--download-only|" ] && [ ! -e "$L" ] && ! grep -q systemd-run "$T/calls" \
    && ok "update --plan: download-only, nothing queued or activated" || bad "plan" "rc=$rc seq=$(bootc_seq) $(tail -3 "$T/out")"
grep -q 'Rime Shell' "$T/out" && ok "update --plan prints the per-component plan" || bad "plan output" "$(cat "$T/out")"

# 15. --no-live: verified and queued for boot, nothing live.
nolayer_setup
rc=$(upd --no-live --allow-unverified)
[ "$rc" = 0 ] && [ "$(bootc_seq)" = "--download-only|--from-downloaded|" ] && [ ! -e "$L/usr/share/rime-shell" ] \
    && [ "$(jq_ "d['staged_for_boot']")" = True ] && ok "update --no-live: queued for boot, no live layer" || bad "no-live" "rc=$rc seq=$(bootc_seq) $(tail -3 "$T/out")"

# 16. --live-only: activates now, leaves the deployment download-only.
nolayer_setup
rc=$(upd --live-only --allow-unverified)
[ "$rc" = 0 ] && [ "$(bootc_seq)" = "--download-only|" ] && [ "$(cat "$R/usr/share/rime-shell/shell.qml")" = "new shell" ] \
    && [ "$(jq_ "d['staged_for_boot']")" = False ] && ok "update --live-only: live, not queued" || bad "live-only" "rc=$rc seq=$(bootc_seq) $(tail -3 "$T/out")"

# 17. Default: download, verify, queue, then activate, in that order.
nolayer_setup
rc=$(upd --allow-unverified)
order="$(grep -nE '^bootc upgrade|^systemd-run' "$T/calls" | sed 's/:.*rime-live-session shell.*/:helper/; s/:bootc upgrade /:/' | cut -d: -f2 | tr '\n' ' ')"
[ "$rc" = 0 ] && [ "$order" = "--download-only --from-downloaded helper " ] && [ "$(comp_state shell)" = active ] \
    && ok "update: download → verify → queue → activate" || bad "update order" "rc=$rc order=$order $(tail -3 "$T/out")"

# 18. An overridden verification is recorded as such and never trusted later.
[ "$(jq_ "d['verified']")" = False ] && grep -q 'did NOT verify' "$R/var/lib/rime/live/history.jsonl" \
    && ok "--allow-unverified is recorded, not called verified" || bad "override record" "$(jq_ "d.get('verified')")"
"$RIME_BIN" live rollback >/dev/null 2>&1
rc=$(apply)
[ "$rc" = 1 ] && [ ! -e "$L" ] && ok "live apply refuses a deployment that only --allow-unverified let through" || bad "override trusted" "rc=$rc $(cat "$T/out")"

# 19. Soft reboot: only on request, only verified, only when bootc says it can.
setup
"$RIME_BIN" live soft-reboot > "$T/out" 2>&1; rc=$?
[ "$rc" = 2 ] && ! grep -q -- '--apply' "$T/calls" 2>/dev/null && grep -q -- '--yes' "$T/out" && ok "soft-reboot without --yes explains and does nothing" || bad "soft-reboot confirm" "rc=$rc $(cat "$T/out")"
setup; echo false > "$T/soft"
"$RIME_BIN" live soft-reboot --yes > "$T/out" 2>&1; rc=$?
[ "$rc" = 1 ] && ! grep -q -- '--apply' "$T/calls" 2>/dev/null && ok "soft-reboot refused when bootc says it cannot apply the update" || bad "soft-reboot capable" "rc=$rc $(cat "$T/out")"
setup; echo "boot-2" > "$R/proc/sys/kernel/random/boot_id"
"$RIME_BIN" live soft-reboot --yes > "$T/out" 2>&1; rc=$?
[ "$rc" = 1 ] && ! grep -q -- '--apply' "$T/calls" 2>/dev/null && ok "soft-reboot refused for an unverified deployment" || bad "soft-reboot verify" "rc=$rc"
setup; apply >/dev/null; : > "$T/calls"
"$RIME_BIN" live soft-reboot --yes > "$T/out" 2>&1; rc=$?
[ "$rc" = 0 ] && [ ! -e "$L" ] && grep -qx 'bootc upgrade --apply --soft-reboot=required' "$T/calls" \
    && ok "soft-reboot --yes: live layer removed, bootc applies the queued deployment" || bad "soft-reboot" "rc=$rc $(cat "$T/calls") $(cat "$T/out")"
grep -q '"state":"superseded"' "$R/var/lib/rime/live/history.jsonl" && ok "soft-reboot closes the transaction" || bad "soft-reboot txn" ""

# 20. After a soft reboot (same boot id, another deployment) a stale layer is dropped.
setup; apply >/dev/null
sed -i "s/\"checksum\":\"$B\"/\"checksum\":\"$S\"/; s/\"imageDigest\":\"sha256:b\{64\}\"/\"imageDigest\":\"sha256:$(printf e%.0s $(seq 64))\"/" "$T/bootc-status.json"
"$RIME_BIN" live apply > "$T/out" 2>&1
[ ! -e "$L" ] && grep -q 'another deployment' "$R/var/lib/rime/live/history.jsonl" && ok "a new deployment in the same boot supersedes the old layer" || bad "soft-reboot recovery" "$(cat "$T/out")"
E64="sha256:$(printf e%.0s $(seq 64))"; B64="sha256:$(printf b%.0s $(seq 64))"
[ "$(jq_ "d['booted']['digest']")" = "$E64" ] && [ "$(jq_ "d['from']['digest']")" = "$B64" ] \
    && ok "status.json: booted is the deployment running now, from is the record's" || bad "stale booted digest" "booted=$(jq_ "d['booted']['digest']") from=$(jq_ "d['from']['digest']")"

# ── the boot-path migration runs only when asked, and only when healthy ──
# 2026-11-01: `rime update` used to run the engine on every update. Every case
# below reads the engine stub's record, so "the engine never ran" is measured,
# not inferred from the output. The phase is read from RIME_MIGRATE_STATE (the
# engine's own state hook), the recovery rows from an empty RIME_RECOVER_ROOT,
# and `systemctl --failed` — run by absolute path — from $T/failed-units
# through a stub bound over /usr/bin/systemctl for this namespace only. Not
# RIME_TRUST_ROOT: under a fixture trust root `rime update` refuses to deploy.
F="$T/fixture"
cat > "$T/systemctl-abs" <<STUB
#!/bin/sh
case "\$1" in --failed) cat "$T/failed-units" 2>/dev/null; exit 0 ;; esac
exec "$T/bin/systemctl" "\$@"
STUB
chmod +x "$T/systemctl-abs"
SYSTEMCTL_STUBBED=0
[ -e /usr/bin/systemctl ] && mount --bind "$T/systemctl-abs" /usr/bin/systemctl && SYSTEMCTL_STUBBED=1
mig_setup() {   # $1 = phase ("" for none), $2 = failed units ("" for none)
    nolayer_setup
    rm -rf "$F" "$T/migrate-ran" "$T/migrate-rc"
    mkdir -p "$F/state"
    [ -n "$1" ] && printf '%s\n' "$1" > "$F/state/phase"
    printf '%s' "$2" > "$T/failed-units"
}
mupd() { RIME_MIGRATE_STATE="$F/state" RIME_RECOVER_ROOT="$F" upd --no-live --allow-unverified "$@"; }
mboot() { RIME_MIGRATE_STATE="$F/state" RIME_RECOVER_ROOT="$F" "$RIME_BIN" boot migrate > "$T/out" 2>&1; echo $?; }
ran() { [ -s "$T/migrate-ran" ]; }

# The engine must be AT its absolute path for these cases to mean anything: a
# machine without it never runs the migration, gated or not. Where the host has
# no engine (a CI runner) put the stub there: a read-only overlay keeps the
# rest of /usr/libexec, and where overlay is refused (an overlay /usr) a tmpfs
# holding only the stub will do — these are the last cases, and nothing they
# run needs anything else from /usr/libexec.
if [ "$ENGINE_STUBBED" != 1 ]; then
    mkdir -p "$T/libexec-stub" && cp "$T/boot-migrate" "$T/libexec-stub/rime-boot-migrate"
    if mount -t overlay overlay -o lowerdir="$T/libexec-stub":/usr/libexec /usr/libexec 2>/dev/null; then
        ENGINE_STUBBED=1
    elif mount -t tmpfs tmpfs /usr/libexec && cp "$T/boot-migrate" /usr/libexec/rime-boot-migrate; then
        ENGINE_STUBBED=1
    fi
fi
if [ "$ENGINE_STUBBED" != 1 ] || [ "$SYSTEMCTL_STUBBED" != 1 ]; then
    bad "boot-path migration cases" "could not place the stubs (engine=$ENGINE_STUBBED systemctl=$SYSTEMCTL_STUBBED)"
else
    # 21. A plain update never runs the engine.
    mig_setup "" ""
    rc=$(mupd)
    [ "$rc" = 0 ] && ! ran && [ "$(bootc_seq)" = "--download-only|--from-downloaded|" ] \
        && ok "update: the boot path is left alone unless asked" || bad "unasked migration" "rc=$rc ran=$(cat "$T/migrate-ran" 2>/dev/null) $(tail -3 "$T/out")"

    # 22. phase=failed, not asked: named, engine untouched, update goes on.
    mig_setup failed ""
    rc=$(mupd)
    [ "$rc" = 0 ] && ! ran && grep -q 'boot-path migration \[last-attempt-failed\]' "$T/out" \
        && grep -q 'rime-boot-migrate retry' "$T/out" && [ "$(bootc_seq)" = "--download-only|--from-downloaded|" ] \
        && ok "update: a failed earlier attempt is named, and nothing retries" || bad "failed phase notice" "rc=$rc $(cat "$T/out")"

    # 23. Asked and healthy: the engine runs; its refusal does not stop the update.
    mig_setup "" ""
    rc=$(mupd --migrate-boot)
    [ "$rc" = 0 ] && [ "$(cat "$T/migrate-ran" 2>/dev/null)" = auto ] && [ "$(bootc_seq)" = "--download-only|--from-downloaded|" ] \
        && ok "update --migrate-boot: healthy machine runs the engine; a refusal lets the update go on" || bad "asked+healthy" "rc=$rc ran=$(cat "$T/migrate-ran" 2>/dev/null) seq=$(bootc_seq) $(tail -3 "$T/out")"

    # 24. Asked, healthy, and the engine migrates: no image update in the same run.
    mig_setup "" ""; echo 0 > "$T/migrate-rc"
    rc=$(mupd --migrate-boot)
    [ "$rc" = 0 ] && ran && ! grep -q '^bootc upgrade' "$T/calls" 2>/dev/null && grep -q 'boot path was migrated' "$T/out" \
        && ok "update --migrate-boot: a migration replaces this run's image update" || bad "instead-of" "rc=$rc seq=$(bootc_seq) $(tail -3 "$T/out")"

    # 25. Asked, but a unit has failed: refused by name, engine untouched.
    mig_setup "" "broken-thing.service"
    rc=$(mupd --migrate-boot)
    [ "$rc" = 0 ] && ! ran && grep -q 'REFUSED \[unhealthy\]' "$T/out" && grep -q 'broken-thing.service' "$T/out" \
        && [ "$(bootc_seq)" = "--download-only|--from-downloaded|" ] \
        && ok "update --migrate-boot: an unhealthy machine is refused, and still updated" || bad "asked+unhealthy" "rc=$rc ran=$(cat "$T/migrate-ran" 2>/dev/null) $(tail -5 "$T/out")"

    # 26. Asked, phase=failed: refused by name before any health probe.
    mig_setup failed ""
    rc=$(mupd --migrate-boot)
    [ "$rc" = 0 ] && ! ran && grep -q 'REFUSED \[last-attempt-failed\]' "$T/out" \
        && ok "update --migrate-boot: a failed attempt is not re-armed" || bad "asked+failed" "rc=$rc $(tail -5 "$T/out")"

    # 26b. Committed in this boot (BootNext set), plain update: the engine is
    # still consulted, says "reboot", and no image is staged on top of it.
    mig_setup committed ""; echo 0 > "$T/migrate-rc"
    rc=$(mupd)
    [ "$rc" = 0 ] && ran && ! grep -q '^bootc upgrade' "$T/calls" 2>/dev/null \
        && ok "update: a committed migration is never stacked with an image update" || bad "committed+unasked" "rc=$rc ran=$(cat "$T/migrate-ran" 2>/dev/null) seq=$(bootc_seq) $(tail -3 "$T/out")"

    # 26c. A waiting stage, plain update: left alone, said, update goes on.
    mig_setup staged ""
    rc=$(mupd)
    [ "$rc" = 0 ] && ! ran && grep -q 'boot-path migration \[staged\]' "$T/out" \
        && [ "$(bootc_seq)" = "--download-only|--from-downloaded|" ] \
        && ok "update: a waiting stage is named, not committed" || bad "staged+unasked" "rc=$rc $(tail -5 "$T/out")"
    # Each line of a notice starts with "rime:" at the margin. A Rust string
    # continued without a trailing backslash keeps the source indentation.
    grep -E '^[[:space:]]+rime: ' "$T/out" >/dev/null \
        && bad "staged notice layout" "$(grep -E '^[[:space:]]+rime: ' "$T/out")" \
        || ok "update: the staged notice is not indented by the source"
    mig_setup failed ""
    mupd >/dev/null
    grep -E '^[[:space:]]+rime: ' "$T/out" >/dev/null \
        && bad "failed notice layout" "$(grep -E '^[[:space:]]+rime: ' "$T/out")" \
        || ok "update: the last-attempt-failed notice is not indented by the source"

    # 27. `rime boot migrate`: the same gate, its own exit codes.
    mig_setup "" ""; echo 0 > "$T/migrate-rc"
    rc=$(mboot)
    [ "$rc" = 0 ] && [ "$(cat "$T/migrate-ran")" = auto ] && ! grep -q '^bootc' "$T/calls" 2>/dev/null \
        && ok "boot migrate: healthy machine migrates, and nothing else runs" || bad "boot migrate" "rc=$rc $(cat "$T/out")"
    mig_setup "" ""
    rc=$(mboot)
    [ "$rc" = 10 ] && ran && ok "boot migrate: the engine's refusal is exit 10" || bad "boot migrate refused" "rc=$rc $(cat "$T/out")"
    mig_setup "" "broken-thing.service"
    rc=$(mboot)
    [ "$rc" = 10 ] && ! ran && grep -q 'REFUSED \[unhealthy\]' "$T/out" \
        && ok "boot migrate: an unhealthy machine is refused before the engine" || bad "boot migrate unhealthy" "rc=$rc $(cat "$T/out")"
    mig_setup failed ""
    rc=$(mboot)
    [ "$rc" = 10 ] && ! ran && grep -q 'REFUSED \[last-attempt-failed\]' "$T/out" \
        && ok "boot migrate: a failed attempt is refused by name" || bad "boot migrate failed" "rc=$rc $(cat "$T/out")"
fi

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" = 0 ]
