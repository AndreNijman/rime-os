#!/usr/bin/env bash
# rime-plymouth-handover: the boot splash is handed to the login screen, never to the text console
# (files/system/libexec/rime-plymouth-handover says how). Runs the shipped script against a stand-in plymouthd (a
# process whose comm is "plymouthd", named in a fixture pid file) and a stand-in `plymouth` client on PATH that
# records what it was asked; then checks the NixOS edition wires it in (the bootc image has no handover).
set -u
cd "$(dirname "$0")/.." || exit 1
S=files/system/libexec/rime-plymouth-handover
pass=0; fail=0
ok()  { pass=$((pass + 1)); echo "PASS  $1"; }
bad() { fail=$((fail + 1)); echo "FAIL  $1"; }
T="$(mktemp -d)"
daemon=""
cleanup() { [ -n "$daemon" ] && kill "$daemon" 2>/dev/null; rm -rf "$T"; }
trap cleanup EXIT

mkdir -p "$T/bin" "$T/run/user/$(id -u)" "$T/sys/class/graphics/fb0" "$T/dev"
# the kernel's console framebuffer, as fbdev describes it (bytes per row; columns,rows) and as plymouthd leaves it on a
# boot where it drew into it: not one zero byte. fb_reset puts that frame back.
printf '16\n' > "$T/sys/class/graphics/fb0/stride"
printf '4,3\n' > "$T/sys/class/graphics/fb0/virtual_size"
fb_reset() { head -c 48 /dev/zero | tr '\0' '\377' > "$T/dev/fb0"; }
fb_zeros() { [ "$(wc -c < "$T/dev/fb0")" = 48 ] && [ "$(tr -d '\0' < "$T/dev/fb0" | wc -c)" = 0 ]; }
fb_reset
# the client: records its arguments; RIME_TEST_HANG makes it never answer
cat > "$T/bin/plymouth" <<EOF
#!/bin/sh
echo "\$*" >> "$T/asked"
[ -n "\${RIME_TEST_HANG:-}" ] && exec sleep 60
exit 0
EOF
chmod +x "$T/bin/plymouth"
ln -s "$(command -v sleep)" "$T/plymouthd"

start_daemon() { "$T/plymouthd" 300 & daemon=$!; echo "$daemon" > "$T/pid"; }
stop_daemon() { [ -n "$daemon" ] && kill "$daemon" 2>/dev/null; wait "$daemon" 2>/dev/null; daemon=""; }
# run <args...>: prints "<rc> <elapsed tenths>"; the client's calls are in $T/asked
run() {
    local t0 t1 rc
    : > "$T/asked"
    t0=$(date +%s%N)
    PATH="$T/bin:$PATH" RIME_PLYMOUTH_PIDFILE="$T/pid" RIME_USER_RUNTIME="$T/run/user" \
        RIME_SYS_GRAPHICS="$T/sys/class/graphics" RIME_DEV="$T/dev" \
        sh "$S" "$@" > "$T/out" 2>&1; rc=$?
    t1=$(date +%s%N)
    echo "$rc $(( (t1 - t0) / 100000000 ))"
}
me="$(id -un)"; marker="$T/run/user/$(id -u)/rime-greet-drawn"

# a. no plymouthd: nothing to do, the client is never run.
rm -f "$T/pid"
read -r rc el <<<"$(run deactivate)"
[ "$rc" = 0 ] && [ ! -s "$T/asked" ] && ok "deactivate with no splash: nothing asked, exit 0" || bad "deactivate with no splash: rc=$rc asked='$(cat "$T/asked")'"
read -r rc el <<<"$(run quit "$me")"
[ "$rc" = 0 ] && [ ! -s "$T/asked" ] && [ "$el" -le 3 ] && ok "quit with no splash: returns at once" || bad "quit with no splash: rc=$rc ${el}00 ms"

# b. a stale pid file naming some other process is not a splash.
sleep 300 & other=$!; echo "$other" > "$T/pid"
read -r rc el <<<"$(run deactivate)"
[ ! -s "$T/asked" ] && kill -0 "$other" 2>/dev/null && ok "a pid file naming another process is ignored" || bad "stale pid file acted on"
kill "$other"; wait "$other" 2>/dev/null

# c. deactivate asks plymouthd to drop the display; for the login screen's own session that is all.
start_daemon
read -r rc el <<<"$(PAM_USER=greetd run deactivate greetd)"
[ "$rc" = 0 ] && [ "$(cat "$T/asked")" = "deactivate" ] && ok "deactivate asks 'plymouth deactivate'" || bad "deactivate asked '$(cat "$T/asked")' rc=$rc"
# c2. a session greetd starts without the login screen (the Gaming Mode switch, an autologin): no greeter will say it
#     has drawn, so the splash ends there, keeping its last frame, instead of plymouth-quit waiting 20 s.
read -r rc el <<<"$(PAM_USER=someone run deactivate greetd)"
[ "$rc" = 0 ] && [ "$(tr '\n' '|' < "$T/asked")" = "deactivate|quit --retain-splash|" ] \
    && ok "a session without the login screen ends the splash at once, keeping its frame" \
    || bad "direct session: asked '$(tr '\n' '|' < "$T/asked")'"

# d. quit waits for the login screen to say it has drawn, then quits keeping the splash's last frame.
rm -f "$marker"
( sleep 0.6; : > "$marker" ) &
read -r rc el <<<"$(run quit "$me")"; wait $!
[ "$rc" = 0 ] && [ "$(cat "$T/asked")" = "quit --retain-splash" ] && [ "$el" -ge 5 ] && [ "$el" -le 20 ] \
    && ok "quit waits for the greeter (${el}00 ms) and keeps the last frame (--retain-splash)" \
    || bad "quit: rc=$rc ${el}00 ms asked '$(cat "$T/asked")'"

# d2. ...and then clears the kernel's console framebuffer, every byte of it and no more, so the splash's frame plymouthd
#     may have drawn there does not come back when a compositor exits (a logout, a greeter restart).
fb_zeros && ok "after the kept frame, the console framebuffer is cleared (48 bytes, all zero)" \
         || bad "console framebuffer after quit: $(wc -c < "$T/dev/fb0") bytes, $(tr -d '\0' < "$T/dev/fb0" | wc -c) not zero"

# e. a login screen that never draws: the splash ends without --retain-splash after the bound, and says so.
fb_reset; rm -f "$marker"
read -r rc el <<<"$(RIME_HANDOVER_WAIT=1 run quit "$me")"
[ "$rc" = 0 ] && [ "$(cat "$T/asked")" = "quit" ] && [ "$el" -ge 9 ] && [ "$el" -le 25 ] \
    && ok "no greeter frame within the bound: plain quit after ${el}00 ms" || bad "no greeter: rc=$rc ${el}00 ms asked '$(cat "$T/asked")'"
grep -q 'did not draw within 1 s' "$T/out" && ok "...and says why" || bad "no reason given: $(cat "$T/out")"
# e2. ...and leaves the console framebuffer alone: no compositor holds the display, the text console is what shows.
[ "$(tr -d '\0' < "$T/dev/fb0" | wc -c)" = 48 ] && ok "...and the console framebuffer is left as it was" \
                                                || bad "plain quit touched the console framebuffer"

# e3. a framebuffer whose size cannot be read is left alone and the log says so; the handover still exits 0.
printf '\n' > "$T/sys/class/graphics/fb0/stride"; fb_reset; : > "$marker"
read -r rc el <<<"$(run quit "$me")"
[ "$rc" = 0 ] && [ "$(tr -d '\0' < "$T/dev/fb0" | wc -c)" = 48 ] && grep -q 'fb0: no size to clear' "$T/out" \
    && ok "a framebuffer with no size is left as it is, and logged" || bad "unsized framebuffer: rc=$rc $(cat "$T/out")"
printf '16\n' > "$T/sys/class/graphics/fb0/stride"
# e4. a framebuffer that cannot be written: logged, exit 0.
fb_reset; chmod a-w "$T/dev/fb0"
read -r rc el <<<"$(run quit "$me")"
chmod u+w "$T/dev/fb0"
if [ "$(id -u)" = 0 ]; then ok "(as root a read-only fixture is writable: e4 not meaningful)"
else [ "$rc" = 0 ] && grep -q 'fb0 could not be cleared' "$T/out" && ok "a framebuffer that cannot be written is logged; exit 0" \
                                                              || bad "unwritable framebuffer: rc=$rc $(cat "$T/out")"; fi
# e5. a framebuffer sysfs names but /dev does not have: nothing is created in its place.
mv "$T/dev/fb0" "$T/fb0.kept"
read -r rc el <<<"$(run quit "$me")"
[ "$rc" = 0 ] && [ ! -e "$T/dev/fb0" ] && grep -q 'fb0 is not there' "$T/out" \
    && ok "a framebuffer with no device node is not created as a file" || bad "missing node: rc=$rc $(ls "$T/dev") $(cat "$T/out")"
mv "$T/fb0.kept" "$T/dev/fb0"
rm -f "$marker"

# f. plymouthd goes away while quit waits: nothing more to do.
( sleep 0.4; kill "$daemon" ) &
read -r rc el <<<"$(RIME_HANDOVER_WAIT=5 run quit "$me")"; wait $!; wait "$daemon" 2>/dev/null; daemon=""
[ "$rc" = 0 ] && [ ! -s "$T/asked" ] && [ "$el" -le 15 ] && ok "splash gone during the wait: returns without asking" || bad "splash gone: rc=$rc ${el}00 ms asked '$(cat "$T/asked")'"

# g. a plymouthd that does not answer is stopped after 5 s, so the compositor can take the display.
start_daemon
read -r rc el <<<"$(RIME_TEST_HANG=1 run deactivate)"
sleep 0.2
if kill -0 "$daemon" 2>/dev/null; then bad "an unanswering plymouthd was left running"; stop_daemon
else ok "an unanswering plymouthd is stopped after ${el}00 ms, exit $rc"; wait "$daemon" 2>/dev/null; daemon=""; fi
[ "$el" -ge 45 ] && [ "$el" -le 70 ] && ok "...bounded at 5 s" || bad "bound: ${el}00 ms"

# g2. the plymouthd that was asked exits while the client waits, and its pid names another process by the time the
#     5 s are up: that process is not killed. /proc is a fixture here (RIME_PROC), so the "same pid, other process"
#     case is real rather than left to a pid wrapping around. Only the start time is rewritten mid-wait: the new
#     process is also called plymouthd, so a check of pid and name alone would kill it.
sleep 300 & victim=$!
P="$T/proc/$victim"; mkdir -p "$P"; echo "$victim" > "$T/pid"
printf 'plymouthd\n' > "$P/comm"
stat_line() { echo "$victim (plymouthd) S 1 $victim $victim 0 -1 4194560 0 0 0 0 0 0 0 0 20 0 1 0 $1 0 0"; }
stat_line 4242 > "$P/stat"
( sleep 1; stat_line 9999 > "$P/stat" ) &
read -r rc el <<<"$(RIME_TEST_HANG=1 RIME_PROC="$T/proc" run deactivate)"; wait $!
[ "$rc" = 0 ] || bad "deactivate with an unanswering plymouthd exited $rc"
kill -0 "$victim" 2>/dev/null && ok "a process that took the unanswering plymouthd's pid is left running" \
                              || bad "the process that took plymouthd's pid was killed"
grep -q 'nothing stopped' "$T/out" && ok "...and the log says nothing was stopped" || bad "no log: $(cat "$T/out")"
# g3. the same plymouthd (same pid, same start time) after the 5 s is the one stopped.
printf 'plymouthd\n' > "$P/comm"; stat_line 4242 > "$P/stat"
read -r rc el <<<"$(RIME_TEST_HANG=1 RIME_PROC="$T/proc" run quit nosuchuser-rime)"
[ "$rc" = 0 ] || bad "quit with an unanswering plymouthd exited $rc"
sleep 0.2
kill -0 "$victim" 2>/dev/null && { bad "the same plymouthd, identified by pid and start time, was not stopped"; kill "$victim"; } \
                              || ok "the plymouthd that was asked, still the same process, is stopped"
wait "$victim" 2>/dev/null

# g5. the fixture overrides are not honoured where a caller other than this suite can set them. Under pam_exec the
#     greeter's uid chooses the environment (greetd puts the greeter's start_session environment into PAM's, and
#     pam_exec passes it on), and as root they would aim root's kill. A process made to look like an unanswering
#     plymouthd through a fixture /proc and pid file must survive both: under PAM_TYPE, and as uid 0 (a stand-in `id`
#     reports 0; nothing here runs as root).
mkdir -p "$T/bin-root"
printf '#!/bin/sh\n[ "$*" = -u ] && { echo 0; exit 0; }\nexec %s "$@"\n' "$(command -v id)" > "$T/bin-root/id"
chmod +x "$T/bin-root/id"
for how in pam root; do
    sleep 300 & victim=$!
    P="$T/proc/$victim"; mkdir -p "$P"; echo "$victim" > "$T/pid"
    printf 'plymouthd\n' > "$P/comm"; stat_line 4242 > "$P/stat"
    if [ "$how" = pam ]; then
        read -r rc el <<<"$(PAM_TYPE=open_session PAM_USER=someone RIME_TEST_HANG=1 RIME_PROC="$T/proc" run deactivate greetd)"
    else
        read -r rc el <<<"$(PATH="$T/bin-root:$PATH" RIME_TEST_HANG=1 RIME_PROC="$T/proc" run deactivate greetd)"
    fi
    sleep 0.2
    if kill -0 "$victim" 2>/dev/null; then ok "$how: a fixture /proc and pid file are ignored; the process they point at survives (rc $rc)"
    else bad "$how: root's kill followed a fixture /proc and pid file"; fi
    grep -q "$victim" "$T/out" && bad "$how: the fixture's pid reached the log: $(cat "$T/out")"
    kill "$victim" 2>/dev/null; wait "$victim" 2>/dev/null
done
rm -rf "$T/proc"

# g6. a session without the login screen whose deactivate went unanswered: plymouthd was stopped, so nothing claims
#     the splash ended keeping its last frame.
start_daemon
read -r rc el <<<"$(PAM_USER=someone RIME_TEST_HANG=1 run deactivate greetd)"
stop_daemon
if grep -q 'keeping its last frame\|let go of the display' "$T/out"; then bad "after a stopped plymouthd the log claims a handover: $(cat "$T/out")"
else ok "a stopped plymouthd is logged as stopped, not as a kept frame"; fi
grep -q 'stopping it' "$T/out" && ok "...and the log says it was stopped" || bad "no stop logged: $(cat "$T/out")"

# g6. every override the helper reads is one it drops under PAM and as root: a new one added without that would let
#     the greeter's uid steer a root-run helper (g5 shows it for RIME_PROC; this holds the list complete).
read_vars="$(grep -o '\${RIME_[A-Z_]*:-' "$S" | tr -d '${:-' | sort -u | tr '\n' ' ')"
dropped="$(grep -m1 '^    unset RIME_' "$S")"
missing=""
for v in $read_vars; do case " $dropped " in *" $v "*) ;; *) missing="$missing $v" ;; esac; done
[ -n "$read_vars" ] && [ -z "$missing" ] && ok "every fixture override is dropped under PAM and as root ($(echo $read_vars | wc -w) names)" \
                                         || bad "overrides read but not dropped:$missing (read: $read_vars)"

# g4. forget: a "drawn" marker an earlier login screen left is removed before greetd starts the next one, so quit waits
#     for this start's login screen instead of ending the splash on the old marker (greetd's ExecStartPre runs it).
start_daemon
: > "$marker"
read -r rc el <<<"$(run forget "$me")"
[ "$rc" = 0 ] && [ ! -e "$marker" ] && [ ! -s "$T/asked" ] && ok "forget removes the earlier login screen's marker and asks plymouth nothing" \
                                                       || bad "forget: rc=$rc marker $( [ -e "$marker" ] && echo left || echo gone) asked '$(cat "$T/asked")'"
read -r rc el <<<"$(RIME_HANDOVER_WAIT=1 run quit "$me")"
[ "$el" -ge 9 ] && grep -q 'did not draw within 1 s' "$T/out" && ok "...and quit then waits for a login screen of its own (${el}00 ms)" \
                                                          || bad "quit acted on a forgotten marker after ${el}00 ms: $(cat "$T/out")"
stop_daemon
read -r rc el <<<"$(run forget nosuchuser-rime)"
[ "$rc" = 0 ] && ok "forget for an unknown user exits 0" || bad "forget unknown user: rc=$rc"

# h. unknown verbs never fail a login.
read -r rc el <<<"$(run bogus)"
[ "$rc" = 0 ] && ok "an unknown verb exits 0" || bad "unknown verb: rc=$rc"

# i. the NixOS edition wires it in: simpledrm from the first frame, greetd not after plymouth-quit-wait, plymouthd
#    deactivated from greetd's PAM session stack, plymouth-quit running the handover.
D=nix/modules/desktop.nix
grep -q 'boot.plymouth.extraConfig = "UseSimpledrm=1";' "$D" && ok "NixOS: plymouthd draws on simpledrm from the start" || bad "NixOS: UseSimpledrm missing"
grep -q 'services.greetd.greeterManagesPlymouth = true;' "$D" && ok "NixOS: greetd does not wait for plymouth-quit-wait" || bad "NixOS: greetd still after plymouth-quit-wait"
grep -q 'libexec/rime-plymouth-handover quit ${cfg.greeterUser}' "$D" && ok "NixOS: plymouth-quit runs the handover" || bad "NixOS: plymouth-quit not wired"
grep -q 'libexec/rime-plymouth-handover forget ${cfg.greeterUser}"' "$D" && ok "NixOS: greetd forgets an earlier login screen's marker before it starts" || bad "NixOS: greetd ExecStartPre forget not wired"
grep -q 'rules.session.rime-plymouth-handover' "$D" && grep -q '"deactivate" cfg.greeterUser \]' "$D" && ok "NixOS: greetd's PAM session deactivates the splash" || bad "NixOS: PAM rule missing"

echo "rime-plymouth-handover: $pass passed, $fail failed"
[ "$fail" = 0 ]
