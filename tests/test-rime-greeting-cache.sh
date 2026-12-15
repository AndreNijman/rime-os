#!/usr/bin/env bash
# The terminal greeting (files/desktop/shell/rime-greeting.sh) prints the copy
# it kept from the boot's first run, with uptime and memory filled in by the
# shell itself, and runs fastfetch again only when the copy is stale.
#
# Every new terminal used to run fastfetch (and, through its kernel line, sh,
# uname and cut) plus gsettings: about 14 ms before the first prompt. The
# shipped file is sourced by bash and zsh under a real pty, in a throwaway HOME,
# with recording stubs for fastfetch and gsettings first on PATH (the stub
# fastfetch prints what the module formats in the config it is given ask for,
# so the placeholders and the kept copy are exercised for real). Checked:
#   - the first greeting runs fastfetch once and keeps the copy;
#   - the second runs no fastfetch and no gsettings, and shows the same lines
#     with uptime and memory read from /proc as fastfetch formats them;
#   - a newer accent file, another TERM, or a config with a module that changes
#     within a boot makes it run fastfetch again (or every time);
#   - with strace available, the second greeting starts no process at all;
#   - with the real fastfetch available, the kept copy prints exactly what
#     fastfetch prints (the uptime and memory lines included).
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
greeting="$here/../files/desktop/shell/rime-greeting.sh"
config="$here/../files/system/fastfetch/config.jsonc"
[ -r "$greeting" ] && [ -r "$config" ] || { echo "FAIL: shipped files missing"; exit 1; }
command -v python3 >/dev/null || { echo "FAIL: python3 is required (pty)"; exit 1; }

pass=0; fail=0
ok()  { echo "  PASS  $1"; pass=$((pass + 1)); }
bad() { echo "  FAIL  $1"; fail=$((fail + 1)); }

W="$(mktemp -d)"
trap '[ -n "${KEEP:-}" ] || rm -rf "$W"' EXIT
real_fastfetch="$(command -v fastfetch || true)"

# The stub prints, for each module object in the config, `<type>=<format>` (or
# `<type>=value`), so a placeholder the greeting put in comes back out.
mkdir -p "$W/bin" "$W/etc/fastfetch"
cat > "$W/bin/fastfetch" <<'EOF'
#!/usr/bin/env bash
echo fastfetch >> "$STUB_LOG"
conf=
while [ $# -gt 0 ]; do [ "$1" = --config ] && conf=$2; shift; done
printf '\033[1mRIME\033[m header\n'
grep -o '"type": *"[a-z]*"[^}]*' "$conf" | while IFS= read -r m; do
    t=${m#*\"type\": \"}; t=${t%%\"*}
    case "$m" in *'"format": "'*) f=${m#*\"format\": \"}; f=${f%%\"*} ;; *) f=value ;; esac
    printf '%s=%s\n' "$t" "$f"
done
printf 'tail-without-newline'
EOF
printf '#!/bin/sh\necho gsettings >> "$STUB_LOG"\necho "'"'"'prefer-dark'"'"'"\n' > "$W/bin/gsettings"
chmod +x "$W/bin/fastfetch" "$W/bin/gsettings"

# greet <name> [env…]: source the shipped greeting in an interactive bash (or
# SHELLX=zsh) under a pty; stdout to $W/<name>.out. The /etc path is rewritten
# to the fixture copy, the same rewrite for every run.
sed "s|/etc/fastfetch/config.jsonc|$W/etc/fastfetch/config.jsonc|g" "$greeting" > "$W/greeting.sh"
cp "$config" "$W/etc/fastfetch/config.jsonc"
HOMEDIR="$W/home"; mkdir -p "$HOMEDIR/.cache/rime-shell"
printf '38;2;1;2;3\n' > "$HOMEDIR/.cache/rime-shell/accent-ansi"
touch -d '-1 hour' "$HOMEDIR/.cache/rime-shell/accent-ansi"
greet() {
    local name=$1; shift
    : > "$W/stub.log"
    env -i HOME="$HOMEDIR" USER=tester PATH="${GPATH:-$W/bin:/usr/bin:/bin}" TERM="${GTERM:-xterm-256color}" \
        XDG_CURRENT_DESKTOP=Hyprland STUB_LOG="$W/stub.log" "$@" \
        python3 -c '
import os, pty, sys
shell = sys.argv[1]; script = sys.argv[2]; out = sys.argv[3]
pid, fd = pty.fork()
if pid == 0:
    os.execvp(shell, [shell, "-f" if shell == "zsh" else "--norc", "-i", "-c", ". " + script])
buf = b""
while True:
    try:
        d = os.read(fd, 65536)
    except OSError:
        break
    if not d:
        break
    buf += d
os.waitpid(pid, 0)
open(out, "wb").write(buf.replace(b"\r\n", b"\n"))
' "${SHELLX:-bash}" "${GSCRIPT:-$W/greeting.sh}" "$W/$name.out"
}
ran() { grep -c -x "$1" "$W/stub.log" | tr -d ' '; }

# ── first and second greeting ────────────────────────────────────────────────
greet first
[ "$(ran fastfetch)" = 1 ] && ok "the first greeting runs fastfetch once" \
    || bad "the first greeting runs fastfetch once (ran $(ran fastfetch))"
cache="$HOMEDIR/.cache/rime-shell/greeting"
[ -s "$cache" ] && ok "  and keeps a copy" || bad "  and keeps a copy"
grep -q '^uptime=@RIME_UPTIME@$' "$cache" && grep -q '^memory=@RIME_MEMORY@$' "$cache" \
    && ok "  uptime and memory are placeholders in the copy" \
    || bad "  uptime and memory are placeholders in the copy"

greet second
[ "$(ran fastfetch)" = 0 ] && [ "$(ran gsettings)" = 0 ] \
    && ok "the second greeting runs neither fastfetch nor gsettings" \
    || bad "the second greeting runs neither fastfetch nor gsettings (fastfetch $(ran fastfetch), gsettings $(ran gsettings))"
strip() { sed -e 's/^uptime=.*/uptime=U/' -e 's/^memory=.*/memory=M/' "$1"; }
[ "$(strip "$W/first.out")" = "$(strip "$W/second.out")" ] \
    && ok "  and prints the same lines" || bad "  and prints the same lines"
tail -c 21 "$W/second.out" | grep -q 'tail-without-newline$' \
    && ok "  a last line with no newline stays without one" \
    || bad "  a last line with no newline stays without one"

# The two live values, against /proc read here.
read -r up _ < /proc/uptime; up=${up%%.*}
want_up=""
add() { want_up="${want_up:+$want_up, }$1 $2"; [ "$1" -ne 1 ] && want_up="${want_up}s"; }
m=$(((up + 30) / 60))   # fastfetch rounds to the nearest minute
[ $((m / 1440)) -gt 0 ] && add $((m / 1440)) day
[ $((m % 1440 / 60)) -gt 0 ] && add $((m % 1440 / 60)) hour
[ $((m % 60)) -gt 0 ] && add $((m % 60)) min
[ -z "$want_up" ] && add "$up" sec
got_up="$(sed -n 's/^uptime=//p' "$W/second.out")"
[ "$got_up" = "$want_up" ] && ok "uptime is read from /proc ($got_up)" \
    || bad "uptime is read from /proc (got '$got_up', want '$want_up')"
grep -q -E '^memory=[0-9]+\.[0-9]{2} (GiB|MiB|KiB) / [0-9]+\.[0-9]{2} (GiB|MiB|KiB) \(.\[38;2;1;2;3m[0-9]+%.\[m\)$' "$W/second.out" \
    && ok "memory is formatted as fastfetch formats it, in the accent" \
    || bad "memory is formatted as fastfetch formats it ($(grep '^memory=' "$W/second.out" | cat -v))"

SHELLX=zsh greet zsh
[ "$(ran fastfetch)" = 1 ] && ok "zsh keeps a copy of its own (the shell is in the key)" \
    || bad "zsh keeps a copy of its own (ran $(ran fastfetch))"
SHELLX=zsh greet zsh2
[ "$(ran fastfetch)" = 0 ] && [ "$(strip "$W/zsh.out")" = "$(strip "$W/zsh2.out")" ] \
    && ok "  and prints it the second time, the same lines" \
    || bad "  and prints it the second time, the same lines (ran $(ran fastfetch))"

# ── the shell's own aliases ─────────────────────────────────────────────────
# The greeting is sourced after the shell's aliases are defined, and the shipped
# zshrc aliases grep to rg and cat to bat. An alias on any tool the greeting
# calls must not be what runs: the first greeting still keeps its copy, the
# second still starts no fastfetch, and nothing an alias prints reaches the
# terminal.
{ for t in grep sed rm mv mkdir cat; do
      printf "alias %s='echo ALIASED-%s; false'\n" "$t" "$t"
  done
  printf '. %s\n' "$W/greeting.sh"; } > "$W/aliased.sh"
for sh in bash zsh; do
    rm -f "$cache"*
    SHELLX=$sh GSCRIPT="$W/aliased.sh" greet "alias-$sh"
    SHELLX=$sh GSCRIPT="$W/aliased.sh" greet "alias-$sh-2"
    [ "$(ran fastfetch)" = 0 ] && ! grep -q ALIASED "$W/alias-$sh.out" "$W/alias-$sh-2.out" \
        && grep -q '^uptime=' "$W/alias-$sh-2.out" \
        && ok "$sh: aliases on grep, sed, rm, mv, mkdir and cat do not reach the greeting" \
        || bad "$sh: an alias ran inside the greeting ($(grep -h -o 'ALIASED-[a-z]*' "$W/alias-$sh.out" "$W/alias-$sh-2.out" | sort -u | tr '\n' ' '), second run fastfetch $(ran fastfetch))"
done
rm -f "$cache"*

# ── what makes it run fastfetch again ────────────────────────────────────────
greet before-accent
touch "$HOMEDIR/.cache/rime-shell/accent-ansi"; sleep 1.1; touch "$HOMEDIR/.cache/rime-shell/accent-ansi"
greet after-accent
[ "$(ran fastfetch)" = 1 ] && ok "an accent file newer than the copy (wallpaper or light/dark) runs fastfetch" \
    || bad "an accent file newer than the copy runs fastfetch (ran $(ran fastfetch))"
GTERM=xterm-kitty greet other-term
[ "$(ran fastfetch)" = 1 ] && ok "another TERM runs fastfetch" || bad "another TERM runs fastfetch"
cp "$config" "$W/etc/fastfetch/config.jsonc.bak"
sed -i 's/"type": "memory",/"type": "disk", "key": "d" }, { "type": "memory",/' "$W/etc/fastfetch/config.jsonc"
greet disk1; greet disk2
[ "$(ran fastfetch)" = 1 ] && ok "a config with a module that changes within a boot (disk) runs fastfetch every time" \
    || bad "a config with a module that changes within a boot runs fastfetch every time (ran $(ran fastfetch))"
cp "$W/etc/fastfetch/config.jsonc.bak" "$W/etc/fastfetch/config.jsonc"
greet back; greet back2
[ "$(ran fastfetch)" = 0 ] && ok "  and the shipped config is kept again" || bad "  and the shipped config is kept again"
# A config naming uptime as a bare module (the placeholder cannot reach it)
# is never kept, or the uptime would stop for the rest of the boot.
cp "$config" "$W/etc/fastfetch/config.jsonc.bak2"
sed -i 's/{ "type": "uptime", "key": "│ uptime   │" },/"uptime",/' "$W/etc/fastfetch/config.jsonc"
greet bare1; greet bare2
[ "$(ran fastfetch)" = 1 ] && ok "a bare \"uptime\" module (no placeholder) is never kept" \
    || bad "a bare \"uptime\" module (no placeholder) is never kept (ran $(ran fastfetch))"
cp "$W/etc/fastfetch/config.jsonc.bak2" "$W/etc/fastfetch/config.jsonc"
greet optout RIME_NO_GREETING=1
[ ! -s "$W/optout.out" ] || cat -v "$W/optout.out" >&2; [ ! -s "$W/optout.out" ] && [ "$(ran fastfetch)" = 0 ] && ok "RIME_NO_GREETING=1 prints nothing" \
    || bad "RIME_NO_GREETING=1 prints nothing"

# ── no process on the kept path ──────────────────────────────────────────────
ST="${STRACE:-$(command -v strace || true)}"
if [ -n "$ST" ] && [ -x "$ST" ]; then
    greet warm
    env -i HOME="$HOMEDIR" USER=tester PATH="$W/bin:/usr/bin:/bin" TERM=xterm-256color \
        XDG_CURRENT_DESKTOP=Hyprland STUB_LOG="$W/stub.log" \
        python3 -c '
import os, pty, sys
pid, fd = pty.fork()
if pid == 0:
    os.execvp(sys.argv[1], [sys.argv[1], "-f", "-qq", "-e", "trace=execve,clone,clone3,fork,vfork", "-o", sys.argv[3],
                            "bash", "--norc", "-i", "-c", ". " + sys.argv[2]])
while True:
    try:
        if not os.read(fd, 65536): break
    except OSError:
        break
os.waitpid(pid, 0)
' "$ST" "$W/greeting.sh" "$W/strace.log"
    n="$(grep -c -E 'execve\(|clone|fork' "$W/strace.log")"
    [ "$n" = 1 ] && ok "a kept greeting starts no process (strace: only the shell's own exec)" \
        || bad "a kept greeting starts no process (strace saw $n exec/fork: $(grep -E 'execve|clone|fork' "$W/strace.log" | sed -n 2,4p | tr '\n' '|'))"
else
    echo "  SKIP  strace not installed: the no-process check did not run"
fi

# ── against the real fastfetch ───────────────────────────────────────────────
if [ -n "$real_fastfetch" ]; then
    rm -f "$cache"
    GPATH="$W/realbin:/usr/bin:/bin"
    mkdir -p "$W/realbin"; cp "$W/bin/gsettings" "$W/realbin/"
    # The two runs read uptime and memory a moment apart, so a turned uptime
    # minute or memory in use moving by 0.01 GiB (a busy host does that) makes
    # one attempt differ. Up to five attempts; the format is what is compared.
    for _ in 1 2 3 4 5; do
        GPATH="$GPATH" greet real1; GPATH="$GPATH" greet real2
        env -i HOME="$HOMEDIR" PATH=/usr/bin:/bin USER=tester TERM=xterm-256color \
            "$real_fastfetch" --config "$W/etc/fastfetch/config.jsonc" --logo-color-1 white \
            --color '38;2;1;2;3' --percent-color-green '38;2;1;2;3' --pipe false > "$W/direct.out" 2>/dev/null
        cmp -s "$W/real2.out" "$W/direct.out" && break
    done
    cmp -s "$W/real2.out" "$W/direct.out" \
        && ok "with the real fastfetch, the kept copy prints exactly what fastfetch prints" \
        || bad "with the real fastfetch, the kept copy prints exactly what fastfetch prints ($(diff <(sed 's/\x1b\[[0-9;]*m//g' "$W/real2.out") <(sed 's/\x1b\[[0-9;]*m//g' "$W/direct.out") | head -4 | tr '\n' '|'))"
else
    echo "  SKIP  fastfetch not installed: the byte-for-byte comparison did not run"
fi

echo "test-rime-greeting-cache: passed=$pass failed=$fail"
[ "$fail" -eq 0 ]
