#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  test-installer-console.sh — the text consoles, after Fedora 45 made kmscon
#  the default one.
#
#  ── What changed under us ──────────────────────────────────────────────────
#
#  Fedora 45's preset enables kmsconvt@.service as the implementation of
#  autovt@ (the name logind starts when someone switches to VT 2..6) and
#  disables getty@. Two consequences for the installer, both checked here:
#
#   1. Its live environment has no kmscon and runs no preset, and Fedora 45's
#      systemd no longer ships autovt@.service as a static link to getty@
#      (Fedora 43's did). So autovt@tty2 resolved to nothing, and the rescue
#      path every failure screen prints ("Ctrl+Alt+F2, login root/rime") was
#      a dead screen. Containerfile.installer now enables getty@.service, which
#      creates the alias, and keeps every name for a console on tty1 masked:
#      getty@tty1, autovt@tty1 and kmsconvt@tty1. The masks are checked where
#      they matter, in a fedora:45 container BOOTED with systemd: systemd 262
#      loads a unit referenced as autovt@tty1 through the alias, as the live
#      getty@ template, and a mask on getty@tty1 alone is then ignored. A
#      symlink check cannot see that; `systemctl show ... -p LoadState` can.
#      kmscon in the live env is refused by the build; that refusal is run
#      against a container that has kmscon installed.
#
#   2. kmscon does not read /etc/vconsole.conf. At start it takes its layout
#      from XKB_DEFAULT_* in its environment if any is set, and only otherwise
#      asks systemd-localed (locale1) for X11Layout/X11Variant/...; with no
#      xkb-* layout option in kmscon.conf it then follows locale1 changes live
#      (kmscon 10, src/main.c + src/misc/dbus.c). On a Rime image the
#      environment comes first: the 50-rime-keymap system-environment
#      generator exports XKB_DEFAULT_* from /etc/X11/xorg.conf.d/00-keyboard.conf
#      into the manager environment, which kmsconvt@ inherits. localed reads
#      that same file. This suite checks the two halves that Rime owns: the
#      engine's own set_locale_keymap_in() writes 00-keyboard.conf into a fake
#      deploy tree, and for each case a real Fedora 45 systemd-localed (in a
#      container, on a private system bus) and the shipped generator, run on
#      that file, must report the same layout and variant. It does NOT start
#      kmscon; the kmscon side is the source reading above plus a manual
#      QEMU run (see the PR).
#
#  ── What it will not do ─────────────────────────────────────────────────────
#
#  No root, no block device, nothing on this machine's bus. The podman legs
#  run against the live env's own base image (Containerfile.installer's FROM,
#  a digest-pinned registry.fedoraproject.org/fedora:45) with the fixtures mounted
#  read-only (one `podman run --rm`, and one throwaway image booted with
#  --systemd=always, removed afterwards); they need the Fedora mirrors for dnf.
#  Without podman (or a reachable registry/mirror) they print SKIP, and CI
#  fails a run that skipped them.
#
#  Run from anywhere: ./installer/test-installer-console.sh
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
# +e like every suite here: CI runs `bash -e {0}`, and under -e a failing
# assignment would end the run silently, mid-section.
set +e

cd "$(dirname "$0")" || exit 2
ENGINE="$PWD/rime-install"
UNIT="$PWD/rime-installer.service"
CF="$PWD/Containerfile.installer"
ISO="$PWD/build-live-iso.sh"
GEN="$PWD/../files/system/systemd/rime-keymap-env"
for f in "$ENGINE" "$UNIT" "$CF" "$ISO" "$GEN"; do
    [ -f "$f" ] || { echo "FATAL: cannot find $f" >&2; exit 2; }
done
# The image the live env is built FROM (Containerfile.installer), read out of
# that file so the two cannot drift: a digest pin there is a pin here.
CF_FROM="$(sed -n 's/^FROM[[:space:]]\{1,\}\([^[:space:]]\{1,\}\).*/\1/p' "$CF" | head -1)"
[ -n "$CF_FROM" ] || die "no FROM line in $CF; this suite would not know which Fedora to measure"
IMAGE="${RIME_TEST_FEDORA_IMAGE:-$CF_FROM}"

pass=0; fail=0; skip=0
ok()  { printf 'PASS  %s\n' "$1"; pass=$((pass + 1)); }
bad() { printf 'FAIL  %s%s\n' "$1" "${2:+  — $2}"; fail=$((fail + 1)); }
skp() { printf 'SKIP  %s%s\n' "$1" "${2:+  — $2}"; skip=$((skip + 1)); }
section() { printf '\n── %s ──\n' "$1"; }
die() { printf 'FATAL: %s\n' "$1" >&2; exit 2; }
is() {
    local name=$1 want=$2 got=$3
    if [ "$got" = "$want" ]; then ok "$name"
    else bad "$name" "want [$want] got [$got]"; fi
}
finish() {
    printf '\ninstaller-console: %d passed, %d failed, %d skipped\n' "$pass" "$fail" "$skip"
    [ "$fail" -eq 0 ]
}

W="$(mktemp -d "${TMPDIR:-/tmp}/rime-inst-console.XXXXXX")" || exit 2
BOOT_IMG="localhost/rime-inst-console-boot:$$"
cleanup() {
    [ -n "${BOOT_CID:-}" ] && podman stop -t 2 "$BOOT_CID" >/dev/null 2>&1
    podman image rm -f "$BOOT_IMG" >/dev/null 2>&1
    rm -rf "$W"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# ─────────────────────────────────────────────────────────────────────────────
section "the live env's base image is pinned"
# A tag (fedora:45) moves under the build: the ISO a release builds would not
# be the one its PR tested. Only a digest is accepted.
if [[ "$CF_FROM" =~ ^registry\.fedoraproject\.org/fedora@sha256:[0-9a-f]{64}$ ]]; then
    ok "Containerfile.installer's FROM is a fedora image pinned by digest"
else
    bad "Containerfile.installer's FROM is a fedora image pinned by digest" "got '$CF_FROM'"
fi

section "cage owns tty1 against every console that could take it"
# ─────────────────────────────────────────────────────────────────────────────
# One systemd property can be split over several lines; collect them all.
unit_list() {  # $1 = key — every value of that key, one unit per line
    sed -n "s/^$1=//p" "$UNIT" | tr ' ' '\n' | sed '/^$/d'
}
for u in getty@tty1.service kmsconvt@tty1.service; do
    # grep >/dev/null, not -q: under pipefail an early-exiting grep can make
    # the producer die of SIGPIPE and turn a match into a failure.
    if unit_list Conflicts | grep -x "$u" >/dev/null && unit_list After | grep -x "$u" >/dev/null; then
        ok "rime-installer.service conflicts with and orders after $u"
    else
        bad "rime-installer.service conflicts with and orders after $u" \
            "Conflicts: $(unit_list Conflicts | tr '\n' ' ')"
    fi
done
# Naming autovt@tty1 here makes systemd load getty@tty1 through the alias,
# unmasked (the booted leg below shows it). It must not come back.
if unit_list Conflicts | grep -x 'autovt@tty1.service' >/dev/null \
   || unit_list After | grep -x 'autovt@tty1.service' >/dev/null; then
    bad "rime-installer.service does not name autovt@tty1 (it would unmask getty@tty1)"
else
    ok "rime-installer.service does not name autovt@tty1 (it would unmask getty@tty1)"
fi

# ─────────────────────────────────────────────────────────────────────────────
section "an installer that ends leaves a way on"
# ─────────────────────────────────────────────────────────────────────────────
# Measured in a VM: a step before the launcher ran past systemd's 45 s start limit, the unit failed, and the person got
# a root prompt under the boot messages, with nothing that opened the installer again.
is "nothing runs before the launcher" "" "$(sed -n 's/^ExecStartPre=//p' "$UNIT")"
is "the start has no time limit" infinity "$(sed -n 's/^TimeoutStartSec=//p' "$UNIT")"
is "a seatd that cannot start does not cancel the installer" "" "$(unit_list Requires)"
for k in OnFailure OnSuccess; do
    is "the unit hands over to the message ($k)" "rime-installer-ended.service" "$(unit_list "$k")"
done
is "nothing in the unit waits for an answer while it stops" "" "$(sed -n 's/^ExecStopPost=//p' "$UNIT")"
for u in "$UNIT" "$PWD/rime-installer-ended.service"; do
    n=${u##*/}; s=$(sed -n 's/^TimeoutStopSec=//p' "$u")
    if [[ "$s" =~ ^[1-9][0-9]?$ ]]; then ok "stopping $n has a limit, so it cannot hold up a shutdown"
    else bad "stopping $n has a limit, so it cannot hold up a shutdown" "got '$s'"; fi
    is "$n also hangs up a command line, which ignores SIGTERM" yes "$(sed -n 's/^SendSIGHUP=//p' "$u")"
    is "$n leaves no crash dumps" 0 "$(sed -n 's/^LimitCORE=//p' "$u")"
    is "$n can start any number of times" 0 "$(sed -n 's/^StartLimitIntervalSec=//p' "$u")"
done

mkdir -p "$W/end"; for c in chvt dmesg kill python3; do printf '#!/bin/sh\nexit 0\n' > "$W/end/$c"; done
cat > "$W/end/systemctl" <<'EOS'
#!/bin/sh
case "$*" in is-active*) echo "${ACTIVE:-failed}" ;; "show -P Result rime-installer.service") echo "$RESULT" ;; show*) echo 1 ;; *) echo "$*" >> "$CALLS" ;; esac
EOS
chmod +x "$W/end/"*
ended() {  # $1 = the unit's result  $2 = what is typed, and then nothing: the terminal stays open. Up to 5 s.
    : > "$W/end.calls"
    { printf '%b' "$2"; exec sleep "${OPEN:-5}"; } | env PATH="$W/end:$PATH" CALLS="$W/end.calls" RESULT="$1" \
        RIME_INSTALLER_TTY=/dev/null RIME_INSTALLER_STATE_DIR="$W/end.state" RIME_INSTALLER_LOG="$W/end.log" \
        RIME_INSTALLER_RETRY_WAIT=0 timeout 4 "$PWD/rime-installer-ended" > "$W/end.screen" 2>&1
    end_rc=$?
}
calls() { tr '\n' '|' < "$W/end.calls"; }
says() {  # $1 = test name, then the texts that must be on the screen, after "!" the ones that must not
    local n=$1 miss="" want=1 t; shift
    for t in "$@"; do
        if [ "$t" = "!" ]; then want=0; continue; fi
        if grep -qF -- "$t" "$W/end.screen"; then [ $want = 1 ] || miss+=" [$t is there]"; else [ $want = 0 ] || miss+=" [no $t]"; fi
    done
    if [ -z "$miss" ]; then ok "$n"; else bad "$n" "$miss"; fi
}
_start="--no-block start rime-installer.service|"
rm -rf "$W/end.state"; mkdir "$W/end.state"
ended timeout ""; is "before an install, first failure: starts again by itself" "$_start" "$(calls)"
ended signal "";  is "before an install, second failure: starts again by itself" "$_start" "$(calls)"
ended timeout ""; is "third failure: does not loop" "" "$(calls)"
says "third failure: says what to do" "could not stay open" "Press Enter to open it again" "another USB stick" "!" "did not finish"
is "the message stays until it is answered" 124 "$end_rc"
ended "" ""; is "a result systemd does not tell does not reopen it" "" "$(calls)"
ended timeout "\n"; is "Enter opens the installer again" "$_start" "$(calls)"
ended success "";   is "a normal end does not reopen it" "" "$(calls)"
says "a normal end says so" "installer is closed" "!" "another USB stick"

echo /dev/fake1 > "$W/end.state/writing"
ended signal ""; is "during an install: does not start again by itself" "" "$(calls)"
says "during an install: says that the disk is not usable" "did not finish" "/dev/fake1 is not usable yet" "Press Enter to open the installer and start again" "!" "is installed"
printf 'status=failed\n' > "$W/end.state/result"
ended signal "\n"; is "during an install, recorded as failed: Enter starts again" "$_start" "$(calls)"
says "during an install, recorded as failed: the same message" "did not finish"
rm "$W/end.state/writing"; printf 'status=ok\n' > "$W/end.state/result"
ended signal ""; is "after an install: does not start again by itself" "" "$(calls)"
says "after an install: says that it is installed" "Rime OS is installed. Do not install it again." "recovery key" "!" "not usable" "another USB stick"
ended signal "r\n"; is "after an install: r restarts" "--no-block reboot|" "$(calls)"
echo status=failed > "$W/end.state/refused"
ended signal ""; says "after an install and a refused second one: says where the key is" "Rime OS is installed. Do not install it again." "changed nothing" "Show the finished installation" "!" "open the last page again" "not usable"
rm "$W/end.state/result" "$W/end.state/refused"

OPEN=0 ended success ""; is "end of input (Ctrl+D) does not end the message" 124 "$end_rc"
_n=$(grep -c "installer is closed" "$W/end.screen")
if [ "$_n" -ge 2 ] && [ "$_n" -le 6 ]; then ok "it is shown again, about once a second"; else bad "it is shown again, about once a second" "$_n times in 4 s"; fi
ACTIVE=active ended success "x\n"; is "an installer that runs again gets the screen" "0 " "$end_rc $(calls)"
ended success "c\n"; says "c opens a command line" "Type exit to come back"

section "the engine marks the disk before it changes it"
# Every place that says the disk is being changed goes through wrote_disk; none sets the variable past it.
is "WROTE_DISK is set in one place" 1 "$(cat "$ENGINE" "$PWD/rime-install-nixos.sh" | grep -v '^[[:space:]]*#' | grep -cE '(^|[^A-Za-z_])WROTE_DISK=1')"
is "and that place is wrote_disk" 1 "$(sed -n '/^wrote_disk() {/,/^}/p' "$ENGINE" | grep -c 'WROTE_DISK=1')"
is "wrote_disk is called by both engines" "3 1" "$(grep -cE '^ +wrote_disk( |$)' "$ENGINE") $(grep -cE '^ +wrote_disk( |$)' "$PWD/rime-install-nixos.sh")"
# shellcheck disable=SC2034  # read by the two functions, which eval lifts out of the engine
(
    set +u; log() { :; }
    eval "$(sed -n '/^refused() {/,/^}/p; /^wrote_disk() {/,/^}/p; /^write_result() {/,/^}/p' "$ENGINE")"
    RESULT_FILE="$W/eng/result"; REFUSED_FILE="$W/eng/refused"; WRITING_FILE="$W/eng/writing"; RESULT_ON=1; DISK=/dev/fake; TARGET=/dev/fake2
    wrote_disk; printf '%s,' "$WROTE_DISK" "$(cat "$WRITING_FILE")"
    write_result failed no; [ -e "$WRITING_FILE" ] && printf 'kept,'
    write_result ok ""; [ -e "$WRITING_FILE" ] || printf 'gone,'
    RESULT_ON=0; wrote_disk; [ -e "$WRITING_FILE" ] || printf 'dry-run-none,'
    # A finished install, then a second run that is refused before it changes anything, then one that does change a disk.
    RESULT_ON=1; RESULT_OK_WRITTEN=0; RESULT_RECOVERY_KEY=k; write_result ok ""
    RESULT_OK_WRITTEN=0; RESULT_RECOVERY_KEY=""
    eval "$(sed -n '/^if \[ "\$RIME_HOLDS_LOCK" = 1 \]/,/^fi$/p' "$ENGINE" | sed '1s/.*/if true; then/')"
    # An engine that is killed here has said so already; one that refuses says why.
    grep -qx 'message=The installation stopped before it changed a disk. The Rime OS that was installed before is still there.' "$REFUSED_FILE" && printf 'told-from-the-start,'
    write_result failed "Too small."; grep -qx recovery_key=k "$RESULT_FILE" && printf 'refused-keeps-key,'
    grep -qx 'message=Too small. The Rime OS that was installed before is still there.' "$REFUSED_FILE" && printf 'says-why,'
    wrote_disk; [ -e "$RESULT_FILE" ] || [ -e "$REFUSED_FILE" ] || printf 'change-ends-it,'
    write_result failed no; grep -qx status=failed "$RESULT_FILE" && printf 'failed,'
    eval "$(sed -n '/^if \[ "\$RIME_HOLDS_LOCK" = 1 \]/,/^fi$/p' "$ENGINE" | sed '1s/.*/if true; then/')"
    [ -e "$RESULT_FILE" ] || printf 'failure-cleared,'
    # The mark goes last: with a result file that cannot be written it must stay.
    rm -rf "$W/eng/result"; mkdir "$W/eng/result"; mkdir "$W/eng/result/x"; mv() { return 1; }
    write_result ok ""; [ -e "$WRITING_FILE" ] && printf 'mark-last'
) > "$W/eng.out" 2>&1
is "the mark: set before the change, kept by a failure, removed by a finished install" "1,/dev/fake2,kept,gone,dry-run-none,told-from-the-start,refused-keeps-key,says-why,change-ends-it,failed,failure-cleared,mark-last" "$(cat "$W/eng.out")"

section "a signal cannot cut the engine's clean-up short"
( eval "$(sed -n '/^on_signal() {/,/^}/p' "$ENGINE")"
  restore_console() { :; }; die() { kill -HUP "$BASHPID"; kill -TERM "$BASHPID"; echo cleaned; exit 1; }
  trap on_signal INT TERM HUP; kill -TERM "$BASHPID"; sleep 1 ) > "$W/sig.out" 2>&1
is "SIGHUP and SIGTERM during the clean-up are ignored" cleaned "$(tail -1 "$W/sig.out")"

section "the launcher's report does not end a running install"
eval "$(sed -n '/^write_report() {/,/^}/p' "$PWD/rime-installer-launch")"
# shellcheck disable=SC2034  # read by write_report
( LOG="$W/none"; start_failures=2; relaunches=0; RIME_INSTALL_LOCK="$W/engine.lock"
  : > "$RIME_INSTALL_LOCK"; write_report 1 > "$W/rep.free"
  exec 9>>"$RIME_INSTALL_LOCK"; flock -n 9; write_report 1 > "$W/rep.busy" ) 2>/dev/null
is "no install running: exit tries again" "1 0" "$(grep -c 'To try again, type exit' "$W/rep.free") $(grep -c 'STILL RUNNING' "$W/rep.free")"
is "an install running: says so, and not to type exit" "0 1" "$(grep -c 'To try again, type exit' "$W/rep.busy") $(grep -c 'STILL RUNNING. Do not type exit' "$W/rep.busy")"

section "the recovery key stays out of the window's log and out of process arguments"
python3 - "$PWD/rime-installer-gui" > "$W/key.out" 2>&1 <<'PY'
import ast, sys, textwrap
src = open(sys.argv[1]).read()
cls = next(n for n in ast.parse(src).body if isinstance(n, ast.ClassDef) and "def on_output" in ast.get_source_segment(src, n))
fn = {n.name: textwrap.dedent(" " * n.col_offset + ast.get_source_segment(src, n)) for n in cls.body if isinstance(n, ast.FunctionDef)}
class GLib: IO_HUP = 16
g = {"GLib": GLib}
for n in ("take_recovery", "on_output"): exec(fn[n], g)
class W:
    RECOVERY_PREFIX = "RIME-INSTALL-RECOVERY-KEY: "
    take_recovery = g["take_recovery"]; on_output = g["on_output"]
    def __init__(s): s.log = ""; s.recovery_key = ""; s.proc = s; s.run_state = s
    def poll(s): return 0
    wait = poll
    def set_text(s, t): s.log += t
    def append_log(s, t): s.log += t
    def finish(s, ok, err): s.done = ok
import io
for first in ("", "a line\n"):   # the key is the line just read, and one that was left over when the engine had ended
    w = W(); w.on_output(io.StringIO(first + "RIME-INSTALL-RECOVERY-KEY: abcd-efgh\nmore\n"), 16)
    print(w.recovery_key, "abcd" in w.log, w.done)
PY
is "both ways of reading the key" "abcd-efgh False True|abcd-efgh False True|" "$(tr '\n' '|' < "$W/key.out")"
# shellcheck disable=SC2016  # a literal $KEY
is "the copy's check does not hand the key to a program as an argument" 0 "$(grep -cE '(grep|sed|awk) [^<|]*\$KEY' "$PWD/rime-install-save-key")"

section "a boot splash that does not answer cannot hold the stick"
if grep -A4 'plymouth-switch-root.service.d;' "$CF" | grep 'TimeoutStartSec=[1-9]' >/dev/null \
   && grep -- '--include /usr/lib/systemd/system/plymouth-switch-root.service.d ' "$ISO" >/dev/null; then
    ok "plymouth-switch-root has a time limit in the initramfs"
else bad "plymouth-switch-root has a time limit in the initramfs"; fi
for n in plymouth-read-write plymouth-quit plymouth-quit-wait; do
    if grep -E "$n:[1-9][0-9]*" "$CF" >/dev/null; then ok "$n has a time limit"; else bad "$n has a time limit"; fi
done
# A process with plymouthd's name, stopped, as in the real fault.
# shellcheck disable=SC2016  # $$ is the inner shell's
bash -c 'printf plymouthd > /proc/$$/comm; kill -STOP $$' & _pd=$!
sleep 0.5; echo "$_pd" > "$W/pd.pid"
RIME_PLYMOUTH_PID="$W/pd.pid" RIME_KMSG="$W/kmsg" SERVICE_RESULT=success "$PWD/rime-plymouth-unstick" t
if kill -0 "$_pd" 2>/dev/null; then ok "an answering splash is left alone"; else bad "an answering splash is left alone"; fi
RIME_PLYMOUTH_PID="$W/pd.pid" RIME_KMSG="$W/kmsg" SERVICE_RESULT=timeout "$PWD/rime-plymouth-unstick" t
wait "$_pd" 2>/dev/null; is "a stuck splash is killed" 137 "$?"
sleep 60 & _pd=$!; echo "$_pd" > "$W/pd.pid"
RIME_PLYMOUTH_PID="$W/pd.pid" RIME_KMSG="$W/kmsg" SERVICE_RESULT=timeout "$PWD/rime-plymouth-unstick" t
if kill -0 "$_pd" 2>/dev/null; then ok "another process under that pid is left alone"; else bad "another process under that pid is left alone"; fi
kill "$_pd" 2>/dev/null

# The live env's enable/mask block, exactly as the image runs it: the whole
# RUN instruction (first line to the first line without a continuation) that
# sets the default target.
RUNBLOCK="$W/units.sh"
awk '/^RUN / { blk = ""; on = 1 }
     on { blk = blk $0 "\n"; if ($0 !~ /\\$/) { on = 0
          if (blk ~ /systemctl set-default multi-user\.target/) { printf "%s", blk; exit } } }' \
    "$CF" | sed '1s/^RUN //' > "$RUNBLOCK"
n=$(wc -l < "$RUNBLOCK")
if [ "$n" -lt 5 ]; then
    bad "the live env's unit block is extracted from Containerfile.installer" "only $n lines"
    finish; exit 1
fi
ok "the live env's unit block is extracted from Containerfile.installer ($n lines)"
for want in 'systemctl set-default multi-user.target' \
            'systemctl mask getty@tty1.service' 'systemctl mask autovt@tty1.service' \
            'systemctl mask kmsconvt@tty1.service' 'systemctl enable getty@.service' \
            'rm -f /etc/systemd/system/getty.target.wants/getty@tty1.service'; do
    if grep -qF "$want" "$RUNBLOCK"; then ok "the live env runs: $want"
    else bad "the live env runs: $want"; fi
done
# Order matters: `systemctl enable getty@.service` refuses once getty@tty1 is
# masked (measured: "Unit /etc/systemd/system/getty@tty1.service is masked").
l_en=$(grep -nF 'systemctl enable getty@.service' "$RUNBLOCK" | cut -d: -f1 | head -1)
l_mk=$(grep -nF 'systemctl mask getty@tty1.service' "$RUNBLOCK" | cut -d: -f1 | head -1)
if [ -n "$l_en" ] && [ -n "$l_mk" ] && [ "$l_en" -lt "$l_mk" ]; then
    ok "getty@.service is enabled BEFORE getty@tty1 is masked"
else
    bad "getty@.service is enabled BEFORE getty@tty1 is masked" "enable line ${l_en:-none}, mask line ${l_mk:-none}"
fi
# build-live-iso.sh's console asserts, RUN against fixture rootfs trees rather
# than searched for their messages: a check that is bypassed or deleted while
# its text survives must fail here. The block is lifted out of the script from
# the getty@tty1 mask check to the end of the autovt@ case, and run under the
# script's own `set -euo pipefail` with `sudo` as a pass-through.
ISOBLOCK="$W/iso-asserts.sh"
# shellcheck disable=SC2016  # a literal $WORK in the anchor, not an expansion
sed -n '/^\[ "\$(sudo readlink "\$WORK\/rootfs\/etc\/systemd\/system\/getty@tty1\.service")" = \/dev\/null \]/,/^esac$/p' \
    "$ISO" > "$ISOBLOCK"
n=$(grep -c 'BUILD ASSERT FAILED' "$ISOBLOCK")
if [ "$n" -lt 5 ] || ! grep -x 'esac' "$ISOBLOCK" >/dev/null; then
    bad "build-live-iso.sh's console asserts are extracted" "$n asserts found; the anchors have moved"
    finish; exit 1
fi
ok "build-live-iso.sh's console asserts are extracted ($n asserts)"
mk_rootfs() {  # $1 = case; then name=target pairs under etc/systemd/system
    local root="$W/iso/$1" kv; shift
    local d="$root/rootfs/etc/systemd/system"
    mkdir -p "$d"
    for kv in "$@"; do mkdir -p "$(dirname "$d/${kv%%=*}")"; ln -s "${kv#*=}" "$d/${kv%%=*}"; done
    printf '%s' "$root"
}
iso_case() {  # $1 = what  $2 = expected message ('' = must pass)  $3.. = links
    local what=$1 want=$2 root rc o; shift 2
    root="$(mk_rootfs "$what" "$@")"
    o="$(WORK="$root" bash -c 'set -euo pipefail; sudo() { "$@"; }; . "$0"' "$ISOBLOCK" 2>&1)"; rc=$?
    if [ -z "$want" ]; then
        if [ "$rc" = 0 ]; then ok "build-live-iso.sh accepts $what"
        else bad "build-live-iso.sh accepts $what" "rc $rc: $o"; fi
    elif [ "$rc" != 0 ] && printf '%s\n' "$o" | grep -F "BUILD ASSERT FAILED: $want" >/dev/null; then
        ok "build-live-iso.sh refuses $what"
    else
        bad "build-live-iso.sh refuses $what" "rc $rc: ${o:-no output}"
    fi
}
G1='getty@tty1.service=/dev/null'; A1='autovt@tty1.service=/dev/null'
K1='kmsconvt@tty1.service=/dev/null'
AV='autovt@.service=/usr/lib/systemd/system/getty@.service'
iso_case "a live env with tty1 masked under every name and autovt@ = getty@" '' "$G1" "$A1" "$K1" "$AV"
iso_case "a live env whose getty@tty1 is not masked" 'getty@tty1 is not masked' "$A1" "$K1" "$AV"
iso_case "a live env whose getty@tty1 is a link but not a mask" 'getty@tty1 is not masked' \
    'getty@tty1.service=/usr/lib/systemd/system/getty@.service' "$A1" "$K1" "$AV"
iso_case "a live env where getty.target still wants getty@tty1" 'getty.target still wants getty@tty1' \
    "$G1" "$A1" "$K1" "$AV" 'getty.target.wants/getty@tty1.service=/usr/lib/systemd/system/getty@.service'
iso_case "a live env whose autovt@tty1 is not masked" 'autovt@tty1 is not masked' "$G1" "$K1" "$AV"
iso_case "a live env whose autovt@tty1 is a link but not a mask" 'autovt@tty1 is not masked' \
    "$G1" 'autovt@tty1.service=/usr/lib/systemd/system/getty@.service' "$K1" "$AV"
iso_case "a live env whose kmsconvt@tty1 is not masked" 'kmsconvt@tty1 is not masked' "$G1" "$A1" "$AV"
iso_case "a live env with no autovt@ alias" "autovt@.service is 'missing', not getty@" "$G1" "$A1" "$K1"
# kmscon is unsupported in the live env, so the ISO accepts only agetty.
iso_case "a live env whose autovt@ is kmsconvt@" 'autovt@.service is ' \
    "$G1" "$A1" "$K1" 'autovt@.service=/usr/lib/systemd/system/kmsconvt@.service'

# The booted leg below trusts only a boot that FINISHED. `systemctl
# is-system-running --wait` prints the final state and exits non-zero for
# `degraded` (normal in a container: no consoles), so the word decides, not the
# exit code; a timeout or a manager stuck in starting/initializing is no boot.
boot_state_ok() {  # $1 = what is-system-running --wait printed
    case "$1" in running|degraded) return 0 ;; *) return 1 ;; esac
}
for st in running degraded; do
    if boot_state_ok "$st"; then ok "a boot that ends '$st' counts as booted"
    else bad "a boot that ends '$st' counts as booted"; fi
done
for st in starting initializing maintenance stopping offline unknown ''; do
    if boot_state_ok "$st"; then bad "a boot that ends '${st:-no answer}' does not count as booted"
    else ok "a boot that ends '${st:-no answer}' does not count as booted"; fi
done

# ─────────────────────────────────────────────────────────────────────────────
section "the engine writes the operator's layout where localed and 50-rime-keymap read it"
# ─────────────────────────────────────────────────────────────────────────────
# Lifted out of the shipped engine with its dependencies, the same way
# test-installer-locale.sh does (see its notes on why each piece is needed).
FN="$W/fn.sh"
sed -n '/^set_locale_keymap_in()/,/^}/p' "$ENGINE" > "$FN"
sed -n '/^console_keymap_for()/,/^}/p'   "$ENGINE" >> "$FN"
sed -n '/^kbd_has()/,/^}/p'              "$ENGINE" >> "$FN"
for _dep in set_locale_keymap_in console_keymap_for kbd_has; do
    grep -q "^${_dep}()" "$FN" || die "the engine no longer defines ${_dep}(); this suite would measure nothing"
done
FAKE_ETC="$W/fake-etc"; mkdir -p "$FAKE_ETC"
sed -i -e "s|-L /etc/localtime|-L $FAKE_ETC/localtime|g" \
       -e "s|readlink /etc/localtime|readlink $FAKE_ETC/localtime|g" "$FN"
mkdir -p "$W/bin"
for t in localectl timedatectl setfiles; do
    printf '#!/usr/bin/env bash\nexit 1\n' > "$W/bin/$t"; chmod +x "$W/bin/$t"
done
mk_deploy() {  # $1 = case name — a fake deploy root under $W/cases/<name>
    local d="$W/cases/$1"
    mkdir -p "$d/etc" "$d/usr/lib/kbd/keymaps/xkb" "$d/usr/share/zoneinfo/Australia"
    for k in us de uk fr; do : > "$d/usr/lib/kbd/keymaps/xkb/$k.map.gz"; done
    : > "$d/usr/share/zoneinfo/Australia/Perth"
    printf '%s' "$d"
}
run_fn() {  # $1 = deploy  $2 = layout  $3 = variant
    PATH="$W/bin:$PATH" KEYMAP="$2" KEYVARIANT="$3" TIMEZONE="" \
    LOG="$W/engine.log" DEPLOY="$1" \
    bash -c '
        set +u
        have() { command -v "$1" >/dev/null 2>&1; }
        log()  { printf "%s\n" "$*" >> "$LOG"; }
        . '"$FN"'
        set_locale_keymap_in "$DEPLOY"
    ' >/dev/null 2>&1
}
# name | layout | variant — what an operator picks on the keyboard page.
CASES='gb|gb|extd
de|de|nodeadkeys
fr|fr|
us|us|'
while IFS='|' read -r name layout variant; do
    d="$(mk_deploy "$name")"
    run_fn "$d" "$layout" "$variant"
    if [ -s "$d/etc/X11/xorg.conf.d/00-keyboard.conf" ] && [ -s "$d/etc/vconsole.conf" ]; then
        ok "case $name: the engine wrote 00-keyboard.conf and vconsole.conf"
    else
        bad "case $name: the engine wrote 00-keyboard.conf and vconsole.conf" "$(find "$d/etc" 2>&1 | tr '\n' ' ')"
    fi
done <<< "$CASES"

# ─────────────────────────────────────────────────────────────────────────────
section "Fedora 45, for real: autovt@ in the live env, and what kmscon would start from"
# ─────────────────────────────────────────────────────────────────────────────
if ! command -v podman >/dev/null 2>&1; then
    skp "the Fedora 45 container legs" "podman is not installed"
    finish; exit $?
fi

cp "$UNIT" "$W/rime-installer.service"
cp "$GEN" "$W/rime-keymap-env"
cat > "$W/inside.sh" <<'INSIDE'
#!/bin/bash
# Runs inside fedora:45 as root. Prints KEY=VALUE lines the host asserts on.
set -u
dnf -q -y install --setopt=install_weak_deps=False systemd util-linux >/dev/null 2>&1 \
    || { echo "SETUP=dnf-failed"; exit 0; }
# Leg 1: the live env's unit block. Its units must exist to be enabled; the
# installer's own unit is the real file, seatd/NetworkManager are stand-ins.
cp /w/rime-installer.service /usr/lib/systemd/system/rime-installer.service
for u in seatd NetworkManager; do
    printf '[Service]\nExecStart=/bin/true\n[Install]\nWantedBy=multi-user.target\n' \
        > "/usr/lib/systemd/system/$u.service"
done
echo "BEFORE_AUTOVT=$(readlink /etc/systemd/system/autovt@.service /usr/lib/systemd/system/autovt@.service | head -1)"
if sh -e /w/units.sh > /tmp/units.log 2>&1; then echo "UNITS_RC=0"; else echo "UNITS_RC=$?"; sed 's/^/UNITS_LOG=/' /tmp/units.log; fi
echo "AUTOVT=$(readlink /etc/systemd/system/autovt@.service)"
echo "GETTY1=$(readlink /etc/systemd/system/getty@tty1.service)"
echo "AUTOVT1=$(readlink /etc/systemd/system/autovt@tty1.service)"
echo "KMSCON1=$(readlink /etc/systemd/system/kmsconvt@tty1.service)"
if [ -L /etc/systemd/system/getty.target.wants/getty@tty1.service ]; then echo "WANTS1=yes"; else echo "WANTS1=no"; fi
# Leg 2: the installed system's localed, kmscon's own package, and Rime's
# 50-rime-keymap generator, all over the same 00-keyboard.conf.
dnf -q -y install --setopt=install_weak_deps=False dbus-daemon kmscon >/dev/null 2>&1 \
    || { echo "SETUP=dnf2-failed"; exit 0; }
# The live env refuses kmscon: with it installed (its %post preset made
# autovt@ an alias of kmsconvt@), the same block must stop with its own FATAL.
rm -f /etc/systemd/system/autovt@.service
systemctl preset kmsconvt@.service >/dev/null 2>&1
echo "KMSCON_AUTOVT=$(readlink /etc/systemd/system/autovt@.service)"
if sh -e /w/units.sh > /tmp/units2.log 2>&1; then echo "REFUSE_RC=0"; else echo "REFUSE_RC=$?"; fi
if grep -F 'FATAL: kmscon entered the live env' /tmp/units2.log >/dev/null; then echo "REFUSE_MSG=yes"; else echo "REFUSE_MSG=no"; sed 's/^/REFUSE_LOG=/' /tmp/units2.log; fi
# Premise (Fedora's binary, not Rime code): this kmscon has locale1 support.
grep -aq 'org.freedesktop.locale1' /usr/bin/kmscon && echo "KMSCON_LOCALE1=yes" || echo "KMSCON_LOCALE1=no"
xkb=no; for f in /etc/kmscon/*.conf; do [ -f "$f" ] && grep -qE '^[[:space:]]*xkb-(model|layout|variant|options|keymap)[[:space:]]*=' "$f" && xkb="$f"; done
echo "KMSCON_XKB_CONF=$xkb"
mkdir -p /run/dbus
dbus-daemon --system --fork --nopidfile || { echo "SETUP=dbus-failed"; exit 0; }
for c in /cases/*; do
    n="${c##*/}"
    rm -rf /etc/X11/xorg.conf.d /etc/vconsole.conf
    mkdir -p /etc/X11
    [ -d "$c/etc/X11/xorg.conf.d" ] && cp -r "$c/etc/X11/xorg.conf.d" /etc/X11/
    [ -f "$c/etc/vconsole.conf" ] && cp "$c/etc/vconsole.conf" /etc/vconsole.conf
    /usr/lib/systemd/systemd-localed & pid=$!
    v=""
    for _ in 1 2 3 4 5 6 7 8 9 10; do
        v="$(busctl --system get-property org.freedesktop.locale1 /org/freedesktop/locale1 \
               org.freedesktop.locale1 X11Layout X11Variant X11Model X11Options 2>/dev/null | tr '\n' ' ')"
        [ -n "$v" ] && break; sleep 0.5
    done
    echo "LOCALED_$n=$v"
    kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null
    # What the manager environment (and so kmsconvt@) gets on a Rime image.
    echo "GEN_$n=$(bash /w/rime-keymap-env | tr '\n' ' ')"
done
INSIDE

out="$(podman run --rm \
        -v "$W/inside.sh:/w/inside.sh:ro,Z" -v "$RUNBLOCK:/w/units.sh:ro,Z" \
        -v "$W/rime-installer.service:/w/rime-installer.service:ro,Z" \
        -v "$W/rime-keymap-env:/w/rime-keymap-env:ro,Z" \
        -v "$W/cases:/cases:ro,Z" \
        "$IMAGE" bash /w/inside.sh 2>"$W/podman.err")"
get() { printf '%s\n' "$out" | sed -n "s/^$1=//p" | head -1; }
if [ -z "$out" ] || [ -n "$(get SETUP)" ]; then
    skp "the Fedora 45 container legs" "could not set up ($(get SETUP)$(tail -1 "$W/podman.err"))"
    finish; exit $?
fi

# Leg 1
if [ -z "$(get BEFORE_AUTOVT)" ]; then
    ok "premise: Fedora 45 ships no autovt@ link of its own (the reason for the enable)"
else
    # Not a failure and not a skip: the enable is harmless if Fedora brings
    # the link back, and CI treats any SKIP as "the legs did not run".
    printf 'note  Fedora 45 ships an autovt@ link again (%s); the enable is now belt and braces\n' "$(get BEFORE_AUTOVT)"
fi
is "the live env's unit block runs clean on Fedora 45" "0" "$(get UNITS_RC)"
a="$(get AUTOVT)"
is "autovt@ is agetty in the live env, so Ctrl+Alt+F2 has a login" "getty@.service" "${a##*/}"
is "getty@tty1 is masked on disk in the live env" "/dev/null" "$(get GETTY1)"
is "autovt@tty1 is masked on disk in the live env" "/dev/null" "$(get AUTOVT1)"
is "kmsconvt@tty1 is masked on disk in the live env" "/dev/null" "$(get KMSCON1)"
is "getty.target does not want a console on tty1 in the live env" "no" "$(get WANTS1)"
a="$(get KMSCON_AUTOVT)"
is "premise: kmscon's preset makes autovt@ an alias of kmsconvt@" "kmsconvt@.service" "${a##*/}"
if [ "$(get REFUSE_RC)" != 0 ] && [ "$(get REFUSE_MSG)" = yes ]; then
    ok "with kmscon installed, the live env's block stops with its own FATAL"
else
    bad "with kmscon installed, the live env's block stops with its own FATAL" \
        "rc $(get REFUSE_RC), message $(get REFUSE_MSG): $(get REFUSE_LOG)"
fi

# Leg 1, booted: what systemd actually LOADS for each name of a console on
# tty1 and tty2. This is the check the symlinks above cannot make.
mkdir -p "$W/boot"
cp "$RUNBLOCK" "$W/boot/units.sh"; cp "$UNIT" "$PWD/rime-installer-ended.service" "$PWD/rime-installer-ended" "$PWD/rime-plymouth-unstick" "$W/boot/"
# The splash's limits, as the image sets them.
awk '/^RUN for u in plymouth-read-write/ { on = 1 } on { print; if ($0 !~ /\\$/) exit }' "$CF" | sed '1s/^RUN //' > "$W/boot/bounds.sh"
cat > "$W/boot/Containerfile" <<BOOTEOF
FROM $IMAGE
RUN dnf -q -y install --setopt=install_weak_deps=False systemd util-linux >/dev/null 2>&1
RUN for u in seatd NetworkManager; do printf '[Service]\nExecStart=/bin/true\n[Install]\nWantedBy=multi-user.target\n' > /usr/lib/systemd/system/\$u.service; done
COPY rime-installer.service rime-installer-ended.service /usr/lib/systemd/system/
COPY --chmod=755 rime-installer-ended /usr/bin/rime-installer-ended
COPY units.sh bounds.sh /
COPY --chmod=755 rime-plymouth-unstick /usr/libexec/rime-plymouth-unstick
RUN for u in read-write quit quit-wait; do printf '[Service]\nType=oneshot\nExecStart=/bin/sleep 600\n' > /usr/lib/systemd/system/plymouth-\$u.service; done; sh -e /bounds.sh
RUN sh -e /units.sh
BOOTEOF
boot_ok=0; boot_why=""
if podman build -q -t "$BOOT_IMG" "$W/boot" >"$W/boot.log" 2>&1; then
    BOOT_CID="$(podman run -d --rm --systemd=always "$BOOT_IMG" /sbin/init 2>>"$W/boot.log")"
    if [ -n "$BOOT_CID" ]; then
        # Wait for the boot job; only a finished boot counts (boot_state_ok).
        state="$(timeout 60 podman exec "$BOOT_CID" systemctl is-system-running --wait 2>/dev/null)"
        if boot_state_ok "$state"; then boot_ok=1
        else boot_why="systemd did not finish booting within 60 s: '${state:-no answer}'"; fi
    fi
fi
if [ "$boot_ok" != 1 ]; then
    skp "the booted Fedora 45 live-env leg" "${boot_why:-could not build or boot ($(tail -1 "$W/boot.log"))}"
else
    show() {  # $1 = unit $2 = property
        podman exec "$BOOT_CID" systemctl show "$1" -p "$2" --value 2>/dev/null
    }
    for u in getty@tty1 autovt@tty1 kmsconvt@tty1; do
        is "booted: $u.service is LoadState=masked (cage owns tty1)" "masked" "$(show "$u.service" LoadState)"
    done
    is "booted: autovt@tty2 is agetty (Ctrl+Alt+F2 has a login)" "getty@tty2.service" "$(show autovt@tty2.service Id)"
    is "booted: autovt@tty2 loads" "loaded" "$(show autovt@tty2.service LoadState)"
    deps="$(podman exec "$BOOT_CID" systemctl list-dependencies getty.target --plain 2>/dev/null | tr -d ' ' | tr '\n' ' ')"
    case " $deps " in
        "  ") bad "booted: getty.target wants no console on tty1" "list-dependencies printed nothing" ;;
        *" getty@tty1.service "*|*" autovt@tty1.service "*|*" kmsconvt@tty1.service "*)
            bad "booted: getty.target wants no console on tty1" "$deps" ;;
        *) ok "booted: getty.target wants no console on tty1" ;;
    esac
    # What systemd itself does when the installer ends. Only the terminal is replaced: a container has no tty1.
    podman exec -i "$BOOT_CID" bash -s > "$W/ended.out" 2>&1 <<'INNER'
for u in rime-installer rime-installer-ended; do
    mkdir -p /run/systemd/system/$u.service.d
    printf '[Service]\nStandardInput=null\nStandardOutput=truncate:/run/%s.screen\nTTYPath=/dev/null\nTTYReset=no\nTTYVHangup=no\nEnvironment=RIME_INSTALLER_RETRY_WAIT=0 RIME_INSTALLER_TTY=/dev/null\n' $u \
        > /run/systemd/system/$u.service.d/t.conf
done
printf '#!/bin/bash\necho x >> /run/starts\nsh -c "ulimit -Hc" > /run/core.launch\n[ "$(cat /run/how)" = clean ] && exit 0\nkill -KILL $$\n' > /usr/bin/rime-installer-launch
chmod +x /usr/bin/rime-installer-launch; systemctl daemon-reload
until_screen() { for _ in $(seq 40); do grep -q "$1" /run/rime-installer-ended.screen 2>/dev/null && return; sleep 0.5; done; }
echo killed > /run/how; systemctl start rime-installer
until_screen 'could not stay open'; echo "KILLED_STARTS=$(wc -l < /run/starts)"
echo "KILLED_SAYS=$(grep -c 'could not stay open' /run/rime-installer-ended.screen | sed 's/^[1-9].*/yes/')"
pid=$(systemctl show -P MainPID rime-installer-ended); echo "ENDED_CORE=$(awk '/^Max core file size/ {print $5 "/" $6}' /proc/$pid/limits)"
echo "LAUNCH_CORE=$(cat /run/core.launch)"
systemctl stop rime-installer-ended; rm -f /run/starts /run/rime-installer-ended.screen
echo clean > /run/how; systemctl start rime-installer
until_screen 'installer is closed'; echo "CLEAN_STARTS=$(wc -l < /run/starts)"
echo "CLEAN_SAYS=$(grep -c 'installer is closed' /run/rime-installer-ended.screen | sed 's/^[1-9].*/yes/')"
cat /var/log/rime-installer-launch.log
# A splash that does not answer: systemd ends the unit at its limit and tells the clean-up step so ($SERVICE_RESULT).
mkdir -p /run/plymouth /run/systemd/system/plymouth-quit.service.d
systemctl cat plymouth-quit.service | grep -c '^TimeoutStartSec=45' | sed 's/^/SPLASH_LIMIT=/'
printf '[Service]\nTimeoutStartSec=2\n' > /run/systemd/system/plymouth-quit.service.d/60-short.conf; systemctl daemon-reload
splash() { bash -c 'printf plymouthd > /proc/$$/comm; echo $$ > /run/plymouth/pid; while :; do sleep 1; done' & sleep 1; pd=$(cat /run/plymouth/pid); }
splash; systemctl start plymouth-quit.service; sleep 1
if kill -0 $pd 2>/dev/null; then echo SPLASH_STUCK=alive; else echo SPLASH_STUCK=stopped; fi
printf '[Service]\nExecStart=\nExecStart=/bin/true\n' > /run/systemd/system/plymouth-quit.service.d/70-answers.conf; systemctl daemon-reload
splash; systemctl start plymouth-quit.service; sleep 1
if kill -0 $pd 2>/dev/null; then echo SPLASH_ANSWERS=alive; else echo SPLASH_ANSWERS=stopped; fi
kill -KILL $pd
INNER
    e() { sed -n "s/^$1=//p" "$W/ended.out"; }
    is "booted: an installer that is killed starts again twice, by itself" 3 "$(e KILLED_STARTS)"
    is "booted: then the message says that it could not stay open" yes "$(e KILLED_SAYS)"
    is "booted: an installer that is closed does not start again" 1 "$(e CLEAN_STARTS)"
    is "booted: and the message says that it is closed" yes "$(e CLEAN_SAYS)"
    is "booted: programs started by the launcher cannot leave a crash dump" 0 "$(e LAUNCH_CORE)"
    is "booted: nor can the message and what is started from it" 0/0 "$(e ENDED_CORE)"
    is "booted: the splash's limit is the image's" 1 "$(e SPLASH_LIMIT)"
    is "booted: a splash that does not answer is stopped at the limit" stopped "$(e SPLASH_STUCK)"
    is "booted: a splash that answers is left alone" alive "$(e SPLASH_ANSWERS)"
    [ "$(e KILLED_STARTS)" = 3 ] && [ "$(e SPLASH_STUCK)" = stopped ] || sed 's/^/      /' "$W/ended.out"
    podman stop -t 2 "$BOOT_CID" >/dev/null 2>&1; BOOT_CID=""
fi

# Leg 2
is "premise: Fedora 45's kmscon has locale1 support (Fedora's binary, not Rime code)" "yes" "$(get KMSCON_LOCALE1)"
is "Fedora 45's kmscon package ships no xkb-* layout config that would pin the console" "no" "$(get KMSCON_XKB_CONF)"
# localed: `s "gb" s "extd" s "" s "" ` (layout, variant, model, options).
# The generator: XKB_DEFAULT_LAYOUT=gb XKB_DEFAULT_VARIANT=extd (no empty keys).
genval() {  # $1 = generator line  $2 = key
    printf '%s\n' "$1" | tr ' ' '\n' | sed -n "s/^XKB_DEFAULT_$2=//p" | head -1
}
while IFS='|' read -r name layout variant; do
    l="$(get "LOCALED_$name")"
    is "case $name: localed reports layout '$layout' variant '${variant:-none}'" \
       "s \"$layout\" s \"$variant\" s \"\" s \"\" " "$l"
    g="$(get "GEN_$name")"
    gl="s \"$(genval "$g" LAYOUT)\" s \"$(genval "$g" VARIANT)\" s \"$(genval "$g" MODEL)\" s \"$(genval "$g" OPTIONS)\" "
    is "case $name: 50-rime-keymap exports exactly what localed reports (kmscon starts from it)" "$l" "$gl"
done <<< "$CASES"

finish
