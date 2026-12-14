#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  test-rime-lock-cmd-check.sh — rime-shell-firstrun's check that hypridle's
#  lock_cmd reaches a shell (lock_cmd_reaches_shell).
#
#  ── Why this file exists ────────────────────────────────────────────────────
#  A lock_cmd that reaches no shell stops the idle lock and nothing says so,
#  which is why firstrun fails the login's provisioning over it. Since the
#  rename there are two ways to get it wrong that the old check (the first
#  `qs -c` path must hold a shell.qml) could not tell apart:
#
#    * rime-session-migrate chains a customised lock_cmd as
#      `qs -c /usr/share/apex-shell … || qs -c /usr/share/rime-shell …`, so a
#      rollback to APEX still locks. Only the SECOND call reaches this image's
#      shell; the check must read past the first. (rime-rename: keep)
#    * /usr/share/apex-shell is this image's alias of its own shell. It has a
#      shell.qml, and an IPC call through it reaches nothing: quickshell finds
#      an instance by the path it is given ("No running instances"). A
#      lock_cmd that names only the alias passed the old check and never
#      locked. (rime-rename: keep)
#    * a path that holds a shell.qml is not a running shell. A machine moved
#      from bootc to NixOS kept a lock_cmd whose first call named an old copy
#      of the shell under ~/.local/share. The copy still had its shell.qml, so
#      the check passed on every login while no shell ran from it, and the
#      idle lock and the lock before suspend did nothing. A path counts now
#      only when it is the directory the session starts the shell from:
#      SRC_DIR, or the launcher's RIME_SHELL_DIR/APEX_SHELL_DIR override when (rime-rename: keep)
#      that holds a shell.
#
#  The function is taken out of the shipped script and run against fixture
#  shells; the old "any shell.qml counts" rule, put back, must fail the case
#  above.
#
#  Run from anywhere: ./tests/test-rime-lock-cmd-check.sh
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
# grep -q exits at its first match; under pipefail a producer that is still
# writing then fails (EPIPE, or 141 from SIGPIPE) and so does the pipeline,
# at random. pipe_has reads its input to the end.
pipe_has() { grep "$@" >/dev/null; }
set +e
cd "$(dirname "$0")/.." || exit 2

FIRSTRUN=files/system/libexec/rime-shell-firstrun
[ -f "$FIRSTRUN" ] || { echo "cannot find $FIRSTRUN"; exit 2; }

WORK=$(mktemp -d "${TMPDIR:-/tmp}/rime-lockcmd-test.XXXXXX") || exit 2
trap 'rm -rf "$WORK"' EXIT

pass=0 fail=0
ok()  { printf 'PASS  %s\n' "$1"; pass=$((pass + 1)); }
bad() { printf 'FAIL  %s  %s\n' "$1" "${2:-}"; fail=$((fail + 1)); }

extract() { sed -n '/^lock_cmd_reaches_shell() {$/,/^}$/p' "$1"; }
FN="$(extract "$FIRSTRUN")"
if [ -z "$FN" ]; then
    echo "FAIL  lock_cmd_reaches_shell() not found in $FIRSTRUN"; exit 1
fi

# The image: the real shell, and the old name as a link to it.
IMG="$WORK/usr/share"
mkdir -p "$IMG/rime-shell"; echo 'ShellRoot {}' > "$IMG/rime-shell/shell.qml"
ln -s rime-shell "$IMG/apex-shell"   # rime-rename: keep — the image's alias
REAL="$IMG/rime-shell" ALIAS="$IMG/apex-shell"   # rime-rename: keep
# A home with a copy of the user's own (the L16's live shell) and a stale one.
H="$WORK/home"; mkdir -p "$H/.local/share/live" "$H/.local/src"
echo 'ShellRoot {}' > "$H/.local/share/live/shell.qml"

# A developer's checkout the launcher can be pointed at, and one with no shell.
mkdir -p "$H/src/rime-shell" "$H/src/empty"
echo 'ShellRoot {}' > "$H/src/rime-shell/shell.qml"

# verdict <function source> <lock_cmd> → "ok" or "fail". The launcher's
# override is whatever OVR/OVR_OLD say, never the caller's environment.
verdict() {
    local conf="$WORK/hypridle.conf"
    printf 'general {\n    lock_cmd = %s\n}\n' "$2" > "$conf"
    if env -u RIME_SHELL_DIR -u APEX_SHELL_DIR \
        ${OVR:+RIME_SHELL_DIR="$OVR"} ${OVR_OLD:+APEX_SHELL_DIR="$OVR_OLD"} \
        HOME="$H" SRC_DIR="$REAL" bash -c "set -euo pipefail; $1"'
       lock_cmd_reaches_shell "$0" >/dev/null' "$conf"; then
        echo ok
    else
        echo fail
    fi
}
is() { local got; got="$(verdict "$FN" "$3")"; if [ "$got" = "$2" ]; then ok "$1"; else bad "$1" "expected $2, got $got"; fi; }

is "the migrated chain: APEX's call first, this image's second"  ok \
   "qs -c $ALIAS ipc call lockscreen lock || qs -c $REAL ipc call lockscreen lock"
is "this image's shell alone"                                     ok \
   "qs -c $REAL ipc call lockscreen lock"
is "the alias alone reaches nothing"                              fail \
   "qs -c $ALIAS ipc call lockscreen lock"
is "…nor through -p and a shell.qml path"                         fail \
   "qs -p $ALIAS/shell.qml ipc call lockscreen lock"
is "an old copy of the shell with a shell.qml is not the session's shell" fail \
   "qs -p ~/.local/share/live ipc call lockscreen lock || qs -c $ALIAS ipc call lockscreen lock"
is "…not even with the image's real path spelled another way after it"    fail \
   "qs -p ~/.local/share/live ipc call lockscreen lock || qs -c $IMG/./rime-shell ipc call lockscreen lock"
is "…and it does not stop the image's own call later in the chain"        ok \
   "qs -p ~/.local/share/live ipc call lockscreen lock || qs -c $ALIAS ipc call lockscreen lock || qs -c $REAL ipc call lockscreen lock"
is "-p and this image's shell.qml"                                ok \
   "qs -p $REAL/shell.qml ipc call lockscreen lock"
is "this image's shell with a trailing slash"                     ok \
   "qs -c $REAL/ ipc call lockscreen lock"
OVR="$H/src/rime-shell"
is "the launcher's override, tilde-spelled in lock_cmd"           ok \
   "qs -p ~/src/rime-shell ipc call lockscreen lock"
OVR=""; OVR_OLD="$H/src/rime-shell"
is "…under its old name"                                          ok \
   "qs -p ~/src/rime-shell ipc call lockscreen lock"
OVR_OLD=""
is "the same checkout without the override is not the session's shell" fail \
   "qs -p ~/src/rime-shell ipc call lockscreen lock"
OVR="$H/src/empty"
is "an override that holds no shell does not count"               fail \
   "qs -p ~/src/empty ipc call lockscreen lock"
OVR=""
is "the developer tree that is not there"                         fail \
   "qs -c ~/.local/src/rime-shell ipc call lockscreen lock"
is "a path APEX had and this image has not"                       fail \
   "qs -c $WORK/usr/share/nothing-here ipc call lockscreen lock"
is "qs by absolute path counts as qs"                             ok \
   "/usr/bin/qs -c $REAL ipc call lockscreen lock"
is "--path= spelling"                                             ok \
   "qs --path=$REAL ipc call lockscreen lock"
is "no quickshell call at all: nothing to check"                  ok \
   "loginctl lock-session"
is "quickshell under its long name, this image's shell"          ok \
   "quickshell -c $REAL ipc call lockscreen lock"
is "quickshell under its long name, the alias"                    fail \
   "/usr/bin/quickshell -c $ALIAS ipc call lockscreen lock"
is "the subcommand-first form, this image's shell"                ok \
   "qs ipc -c $REAL call lockscreen lock"
is "the subcommand-first form, an old copy"                       fail \
   "qs ipc -p ~/.local/share/live call lockscreen lock"
is "a quickshell call that names no directory"                    fail \
   "qs ipc call lockscreen lock"
is "a program whose path merely contains quickshell"              ok \
   "/opt/quickshell-tools/lock.sh"

# The rule this replaced, put back: any path with a shell.qml counts.
MUT="$(printf '%s\n' "$FN" | sed 's/^        for own in "\${SRC_DIR}".*; do$/        [ -s "${p}\/shell.qml" ] \&\& ok=1\n&/')"
if [ "$MUT" = "$FN" ]; then
    bad "mutant: any shell.qml counts" "the sed changed nothing; the mutant tests nothing"
elif [ "$(verdict "$MUT" "qs -p ~/.local/share/live ipc call lockscreen lock || qs -c $ALIAS ipc call lockscreen lock")" = ok ]; then
    ok "caught: with the old rule, the old copy of the shell passes again"
else
    bad "mutant: any shell.qml counts" "the old copy still fails; the case does not test the rule"
fi
# Only the short name read, as before.
MUT4="$(printf '%s\n' "$FN" | sed 's/(qs|quickshell)(\[\[:space:\]\]+ipc)?/qs/')"
if [ "$MUT4" = "$FN" ]; then
    bad "mutant: only \`qs -c\` read" "the sed changed nothing; the mutant tests nothing"
elif [ "$(verdict "$MUT4" "quickshell -c $REAL ipc call lockscreen lock")" = fail ] \
     && [ "$(verdict "$MUT4" "qs ipc -c $REAL call lockscreen lock")" = fail ]; then
    ok "caught: reading only \`qs -c\`, a working \`quickshell -c\` or \`qs ipc -c\` call is not seen"
else
    bad "mutant: only \`qs -c\` read" "the working calls still pass; the cases do not test it"
fi
# A quickshell call with no directory passes when that rule is gone.
MUT5="$(printf '%s\n' "$FN" | sed '/^        if grep -E .*(qs|quickshell).* >\/dev\/null; then$/,/^        fi$/d')"
if [ "$MUT5" = "$FN" ]; then
    bad "mutant: a directory-less quickshell call" "the sed changed nothing; the mutant tests nothing"
elif [ "$(verdict "$MUT5" "qs ipc call lockscreen lock")" = ok ]; then
    ok "caught: without the rule, a quickshell call naming no directory passes"
else
    bad "mutant: a directory-less quickshell call" "it still fails; the case does not test the rule"
fi
# The override must hold a shell.
MUT3="$(printf '%s\n' "$FN" | sed '/^    \[ -n "\${override}" \] && \[ -s "\${override}\/shell.qml" \] || override=""$/d')"
if [ "$MUT3" = "$FN" ]; then
    bad "mutant: the override's shell not checked" "the sed changed nothing; the mutant tests nothing"
elif [ "$(OVR="$H/src/empty" verdict "$MUT3" "qs -p ~/src/empty ipc call lockscreen lock")" = ok ]; then
    ok "caught: without the shell check, an empty override counts"
else
    bad "mutant: the override's shell not checked" "the empty override still fails; the case does not test the rule"
fi
# And the read past the first call.
MUT2="$(printf '%s\n' "$FN" | sed 's/^\(    cmd="\$(sed -n .*\)$/\1\n    cmd="${cmd%%||*}"/')"
if [ "$MUT2" = "$FN" ]; then
    bad "mutant: only the first call read" "the sed changed nothing; the mutant tests nothing"
elif [ "$(verdict "$MUT2" "qs -c $ALIAS ipc call lockscreen lock || qs -c $REAL ipc call lockscreen lock")" = fail ]; then
    ok "caught: reading only the first call fails the migrated chain"
else
    bad "mutant: only the first call read" "the chain still passes"
fi

# The function is used, and a failure fails the login's provisioning.
if grep -qE '^if \[ -f "\$\{_idle_conf\}" \] && ! _lock_paths="\$\(lock_cmd_reaches_shell "\$\{_idle_conf\}"\)"; then$' "$FIRSTRUN" \
   && grep -A1 -E '_lock_paths="\$\(lock_cmd_reaches_shell' "$FIRSTRUN" | pipe_has 'fail_check "hypridle lock_cmd reaches no shell'; then
    ok "firstrun runs it and fails provisioning when it says no"
else
    bad "firstrun runs it and fails provisioning when it says no"
fi

printf '\nlock-cmd-check: %d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
