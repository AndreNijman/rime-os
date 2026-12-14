#!/usr/bin/env bash
# rime-open-terminal: a new window in the user's running terminal when that is
# safe, else exactly xdg-terminal-exec.
#
# The shipped helper runs against stub programs on PATH, each a script named
# after the program it stands for (so its process name is that program's):
#   alacritty    as an INSTANCE (`alacritty --stub-instance`): creates its IPC
#                socket file $XDG_RUNTIME_DIR/Alacritty-<display>-<pid>.sock and
#                stays alive; as `alacritty msg ...`: records the request and
#                answers per $MSG_MODE (ok, fail, hang)
#   ghostty      as an INSTANCE: stays alive, its pid published for busctl
#   busctl       answers GetConnectionUnixProcessID with the ghostty
#                instance's pid (or no such name), records Activate and answers
#                per $MSG_MODE; refuses to run without --auto-start=no on Activate
#   xdg-terminal-exec  --print-id prints $DEFAULT_ID; otherwise records its
#                arguments: that line is the fallback (a normal start)
# Every branch the helper has is a case below. The instances are started with
# the same environment the helper gets, unless a case changes it on purpose;
# the stubs' own answers are set through files, so they are not part of it.
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
helper="$here/../files/system/libexec/rime-open-terminal"
[ -x "$helper" ] || { echo "FAIL: $helper missing"; exit 1; }

pass=0; fail=0
ok()  { echo "  PASS  $1"; pass=$((pass + 1)); }
bad() { echo "  FAIL  $1"; fail=$((fail + 1)); }

# Short: unix socket paths are limited to 108 bytes.
W="$(mktemp -d /tmp/rot.XXXXXX)"
pids=()
cleanup() { for p in "${pids[@]}"; do kill "$p" 2>/dev/null; done; rm -rf "$W"; }
trap cleanup EXIT INT TERM
mkdir -p "$W/bin" "$W/run" "$W/home"; chmod 700 "$W/run"
LOG="$W/calls"

cat > "$W/bin/alacritty" <<'EOF'
#!/bin/bash
if [ "${1:-}" = --stub-instance ]; then
    python3 -c 'import socket,sys; s=socket.socket(socket.AF_UNIX); s.bind(sys.argv[1])' \
        "$XDG_RUNTIME_DIR/Alacritty-$WAYLAND_DISPLAY-$$.sock"
    while :; do sleep 1; done
fi
if [ "${1:-}" = msg ]; then
    echo "alacritty $*" >> "$STUB_LOG"
    case "$(cat "$STUB_DIR/msg-mode" 2>/dev/null || echo ok)" in
        ok)   exit 0 ;;
        fail) echo "Error: connection refused" >&2; exit 1 ;;
        hang) sleep 5; exit 0 ;;
    esac
fi
echo "alacritty-start $*" >> "$STUB_LOG"
EOF
cat > "$W/bin/ghostty" <<'EOF'
#!/bin/bash
if [ "${1:-}" = --stub-instance ]; then
    echo $$ > "$STUB_DIR/ghostty.pid"
    while :; do sleep 1; done
fi
echo "ghostty-start $*" >> "$STUB_LOG"
EOF
cat > "$W/bin/busctl" <<'EOF'
#!/bin/bash
case "$*" in
    *GetConnectionUnixProcessID*com.mitchellh.ghostty*)
        if [ -s "$STUB_DIR/ghostty.pid" ] && kill -0 "$(cat "$STUB_DIR/ghostty.pid")" 2>/dev/null; then
            echo "u $(cat "$STUB_DIR/ghostty.pid")"; exit 0
        fi
        echo "Could not get PID of name 'com.mitchellh.ghostty': no such name" >&2; exit 1 ;;
    *Activate*new-window*)
        echo "busctl $*" >> "$STUB_LOG"
        case " $* " in *" --auto-start=no "*) ;; *) echo "busctl without --auto-start=no" >> "$STUB_LOG"; exit 1 ;; esac
        case "$(cat "$STUB_DIR/msg-mode" 2>/dev/null || echo ok)" in
            ok)   exit 0 ;;
            fail) exit 1 ;;
            hang) sleep 5; exit 0 ;;
        esac ;;
esac
exit 1
EOF
cat > "$W/bin/xdg-terminal-exec" <<'EOF'
#!/bin/bash
if [ "${1:-}" = --print-id ]; then echo "xte --print-id" >> "$STUB_LOG"; cat "$STUB_DIR/default-id" 2>/dev/null || echo Alacritty.desktop; exit 0; fi
echo "xte-start$(printf ' [%s]' "$@")" >> "$STUB_LOG"
EOF
chmod +x "$W/bin/"*

# The environment a compositor would give both the instance and the helper.
BASE=(HOME="$W/home" PATH="$W/bin:/usr/bin:/bin" XDG_RUNTIME_DIR="$W/run"
      WAYLAND_DISPLAY=wayland-1 HYPRLAND_INSTANCE_SIGNATURE=sig-1
      DBUS_SESSION_BUS_ADDRESS="unix:path=$W/bus" STUB_LOG="$LOG" STUB_DIR="$W"
      RIME_TERMINAL_REUSE_MS=100)

start_instance() {   # start_instance <alacritty|ghostty> [env overrides...]
    local t=$1; shift
    env -i "${BASE[@]}" "$@" "$W/bin/$t" --stub-instance >/dev/null 2>&1 &
    pids+=("$!")
    local _; for _ in $(seq 1 50); do
        if [ "$t" = alacritty ]; then compgen -G "$W/run/Alacritty-*-$!.sock" >/dev/null && break
        else [ -s "$W/ghostty.pid" ] && break; fi
        sleep 0.02
    done
    LAST=$!
}
stop_all() { for p in "${pids[@]}"; do kill "$p" 2>/dev/null; wait "$p" 2>/dev/null; done; pids=(); rm -f "$W/run/"Alacritty-*.sock "$W/ghostty.pid"; }
run() {   # run [MSG_MODE=..] [DEFAULT_ID=..] [env overrides...] -- [helper args...]
    local envs=()
    echo ok > "$W/msg-mode"; echo Alacritty.desktop > "$W/default-id"
    while [ "$#" -gt 0 ] && [ "$1" != -- ]; do
        case "$1" in
            MSG_MODE=*)   echo "${1#*=}" > "$W/msg-mode" ;;
            DEFAULT_ID=*) echo "${1#*=}" > "$W/default-id" ;;
            *)            envs+=("$1") ;;
        esac
        shift
    done
    [ "${1:-}" = -- ] && shift
    : > "$LOG"
    local t0; t0=$(date +%s%N)
    ( cd "$W/home" && env -i "${BASE[@]}" "${envs[@]}" "$helper" "$@" )
    ELAPSED_MS=$(( ($(date +%s%N) - t0) / 1000000 ))
}
saw() { grep -q -F -- "$1" "$LOG"; }
fell_back() { [ "$(grep -c '^xte-start' "$LOG")" = 1 ]; }
only_fallback() { [ "$(grep -c '^xte-start' "$LOG")" = 1 ] && ! grep -q -E '^alacritty msg|^busctl --user call --auto-start=no' "$LOG"; }

# ── Alacritty ───────────────────────────────────────────────────────────────
echo "── Alacritty"
run -- ; only_fallback && ! saw "xte --print-id" \
    && ok "no instance: xdg-terminal-exec at once (not even --print-id asked)" \
    || bad "no instance: xdg-terminal-exec at once ($(tr '\n' '|' < "$LOG"))"

start_instance alacritty
run -- ; saw "alacritty msg --socket $W/run/Alacritty-wayland-1-$LAST.sock create-window --working-directory $W/home" && ! saw "xte-start" \
    && ok "an instance on this display with this environment: create-window on its socket, in the fresh-start cwd" \
    || bad "reuse (calls: $(tr '\n' '|' < "$LOG"))"

run MSG_MODE=fail -- ; saw "alacritty msg" && fell_back \
    && ok "the request fails: falls back to a normal start" \
    || bad "request fails ($(tr '\n' '|' < "$LOG"))"

run MSG_MODE=hang -- ; saw "alacritty msg" && fell_back && [ "$ELAPSED_MS" -lt 2000 ] \
    && ok "the request hangs: given up after the bound (helper returned in ${ELAPSED_MS} ms) and a normal start" \
    || bad "request hangs (${ELAPSED_MS} ms; $(tr '\n' '|' < "$LOG"))"

run -- --dir=/tmp -- vim notes; only_fallback && saw "xte-start [--dir=/tmp] [--] [vim] [notes]" && ! saw "xte --print-id" \
    && ok "arguments (a command, --dir): xdg-terminal-exec with them, untouched" \
    || bad "arguments ($(tr '\n' '|' < "$LOG"))"

run DEFAULT_ID=foot.desktop -- ; saw "xte --print-id" && only_fallback \
    && ok "the default terminal is another one (changed mid-session): normal start" \
    || bad "default changed ($(tr '\n' '|' < "$LOG"))"

run DEFAULT_ID=Alacritty.desktop:new-window -- ; only_fallback \
    && ok "a default with a desktop action: normal start" || bad "default with action"

run HYPRLAND_INSTANCE_SIGNATURE=sig-2 -- ; only_fallback && ! saw "xte --print-id" \
    && ok "an instance from another compositor instance (environment differs): never asked" \
    || bad "other compositor ($(tr '\n' '|' < "$LOG"))"

run EXTRA_VAR=1 -- ; only_fallback && ! saw "xte --print-id" \
    && ok "an instance whose environment differs at all (started by hand, an agent sandbox): never asked" \
    || bad "environment differs ($(tr '\n' '|' < "$LOG"))"

run WAYLAND_DISPLAY=wayland-2 -- ; only_fallback \
    && ok "another WAYLAND_DISPLAY (a nested compositor, a second login): never asked" \
    || bad "other display ($(tr '\n' '|' < "$LOG"))"
stop_all

start_instance alacritty WAYLAND_DISPLAY=wayland-1 SHLVL=3 _=/usr/bin/xdg-terminal-exec PWD=/elsewhere
run -- ; saw "alacritty msg" && ! saw "xte-start" \
    && ok "only _, SHLVL, PWD and OLDPWD may differ (what a launcher in between rewrites)" \
    || bad "launcher-rewritten variables ($(tr '\n' '|' < "$LOG"))"
stop_all

start_instance alacritty; dead=$LAST; kill "$dead"; wait "$dead" 2>/dev/null; pids=()
[ -S "$W/run/Alacritty-wayland-1-$dead.sock" ] || bad "fixture: the dead instance's socket should stay"
run -- ; only_fallback && ! saw "alacritty msg" \
    && ok "a stale socket (its process gone): never asked, normal start" \
    || bad "stale socket ($(tr '\n' '|' < "$LOG"))"
rm -f "$W/run/"Alacritty-*.sock

printf '#!/bin/bash\nwhile :; do sleep 1; done\n' > "$W/notalacritty"; chmod +x "$W/notalacritty"
env -i "${BASE[@]}" "$W/notalacritty" & np=$!; pids+=("$np")
python3 -c 'import socket,sys; socket.socket(socket.AF_UNIX).bind(sys.argv[1])' "$W/run/Alacritty-wayland-1-$np.sock"
run -- ; only_fallback && ! saw "alacritty msg" \
    && ok "a socket whose pid is some other program: never asked" \
    || bad "pid is not alacritty ($(tr '\n' '|' < "$LOG"))"
stop_all

# ── Ghostty ─────────────────────────────────────────────────────────────────
echo "── Ghostty"
run DEFAULT_ID=com.mitchellh.ghostty.desktop -- ; only_fallback && ! saw "busctl --user call --auto-start=no" \
    && ok "no instance owns the name: normal start, and no Activate (nothing D-Bus could start)" \
    || bad "no ghostty ($(tr '\n' '|' < "$LOG"))"

start_instance ghostty
run DEFAULT_ID=com.mitchellh.ghostty.desktop -- ; saw "busctl --user call --auto-start=no com.mitchellh.ghostty /com/mitchellh/ghostty org.gtk.Actions Activate sava{sv} new-window 0 0" && ! saw "xte-start" \
    && ok "an instance with this environment owns the name: the new-window action, with --auto-start=no" \
    || bad "ghostty reuse ($(tr '\n' '|' < "$LOG"))"
run DEFAULT_ID=com.mitchellh.ghostty.desktop MSG_MODE=fail -- ; saw "busctl --user call --auto-start=no" && fell_back \
    && ok "the action fails: normal start" || bad "ghostty fails"
run DEFAULT_ID=com.mitchellh.ghostty.desktop MSG_MODE=hang -- ; saw "busctl --user call --auto-start=no" && fell_back && [ "$ELAPSED_MS" -lt 2000 ] \
    && ok "the action hangs: given up after the bound (${ELAPSED_MS} ms), normal start" || bad "ghostty hangs (${ELAPSED_MS} ms)"
run DEFAULT_ID=com.mitchellh.ghostty.desktop WAYLAND_DISPLAY=wayland-2 -- ; only_fallback \
    && ok "the name's owner runs on another display: never asked" || bad "ghostty other display"
run DEFAULT_ID=Alacritty.desktop -- ; only_fallback \
    && ok "Ghostty is running but the default is Alacritty: normal start" || bad "ghostty not default"
stop_all

# ── Neither ─────────────────────────────────────────────────────────────────
run DEFAULT_ID=org.gnome.Console.desktop -- ; only_fallback \
    && ok "any other terminal: today's path, untouched" || bad "other terminal"
run WAYLAND_DISPLAY= -- ; only_fallback && ok "no WAYLAND_DISPLAY: normal start" || bad "no display"

echo "test-rime-open-terminal: passed=$pass failed=$fail"
[ "$fail" -eq 0 ]
