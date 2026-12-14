#!/usr/bin/env bash
# Rime's copies of Fedora's /etc/profile.d scripts (files/system/profile.d/fedora)
# give a shell exactly what Fedora's give it, without the processes.
#
# Fedora's /etc/bashrc and /etc/zshrc source every /etc/profile.d/*.sh in every
# interactive shell. flatpak.sh, debuginfod.sh, colorls.sh, colorgrep.sh,
# colorxzgrep.sh, colorzgrep.sh and which2.sh started 13 processes between them
# in each new terminal (about 35 ms, measured 2026-12-14).
#
# Each copy and its Fedora original (tests/fixtures/profile.d-fedora, the files
# the copies were written against, whose hashes Containerfile.base checks) are
# sourced side by side, by bash and by zsh the way /etc/zshrc does it (a
# function under `emulate -L ksh`), on a pty, in a throwaway HOME, against
# fixture /etc files. Both get the same path rewrite. Compared: every exported
# variable, every alias, and SHELLNAME. With strace available, the copies' common
# cases must start no process at all.
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ours="$here/../files/system/profile.d/fedora"
fed="$here/fixtures/profile.d-fedora"
command -v python3 >/dev/null || { echo "FAIL: python3 is required (pty)"; exit 1; }

pass=0; fail=0
ok()  { echo "  PASS  $1"; pass=$((pass + 1)); }
bad() { echo "  FAIL  $1"; fail=$((fail + 1)); }

W="$(mktemp -d)"
trap 'rm -rf "$W"' EXIT

# The manifest names exactly the files that are replaced, and each fixture is
# the file whose hash it lists.
# The fixtures carry a .fedora suffix: they are Fedora's files, kept byte for
# byte (some fail shellcheck), and the repository's shellcheck sweep takes every
# *.sh. Each is checked against the manifest under its installed name.
( cd "$fed" && sed 's/  \(.*\)$/  \1.fedora/' "$ours/originals.sha256" | sha256sum -c --quiet - ) >/dev/null 2>&1 \
    && ok "the fixtures are the Fedora files originals.sha256 names" \
    || bad "the fixtures are the Fedora files originals.sha256 names"
for f in "$ours"/*.sh; do
    grep -q "  ${f##*/}\$" "$ours/originals.sha256" || bad "${f##*/} is not in originals.sha256"
done

# rewrite <src> <dst>: point the system paths into the fixture root $R.
rewrite() {
    sed -e "s|/etc/|$R/etc/|g" -e "s|/var/lib/flatpak|$R/var/lib/flatpak|g" \
        -e "s|/usr/libexec/grepconf.sh|$R/grepconf.sh|g" "$1" > "$2"
}

# run <name> <shell> <script> [env…]: source <script> in <shell> on a pty and
# dump the result to $W/<name>.
run() {
    local name=$1 sh=$2 script=$3; shift 3
    local dump='env | LC_ALL=C sort | grep -v -E "^(_|SHLVL|PWD|OLDPWD|ZSH_[A-Z_]*|SHELL)="; echo "--aliases"; alias | sed "s/^alias //" | LC_ALL=C sort; echo "--SHELLNAME=${SHELLNAME-}"'
    local cmd
    case "$sh" in
        bash) cmd=(bash --norc --noprofile -i -c ". \"\$0\"; $dump" "$script") ;;
        zsh)  cmd=(zsh -f -i -c "_src() { emulate -L ksh; . \"\$1\"; }; _src \"\$0\"; $dump" "$script") ;;
    esac
    env -i HOME="$R/home" PATH="$R/bin:/usr/bin:/bin" TERM="${T:-xterm-256color}" LANG=C.UTF-8 "$@" \
        python3 -c '
import os, pty, sys
out = sys.argv[1]
pid, fd = pty.fork()
if pid == 0:
    os.execvp(sys.argv[2], sys.argv[2:])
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
' "$W/$name" "${cmd[@]}"
}

# fresh: a new fixture root R with the Fedora /etc files and a stub flatpak
# that answers --installations as flatpak does (the system dir, or
# FLATPAK_SYSTEM_DIR, then each installations.d entry's Path=).
fresh() {
    R="$W/root-$1"; mkdir -p "$R/home" "$R/bin" "$R/var/lib/flatpak" "$R/etc/flatpak/installations.d"
    cp -r "$fed/etc/." "$R/etc/"
    sed -e "s|/etc/GREP_COLORS|$R/etc/GREP_COLORS|" "$fed/grepconf.sh" > "$R/grepconf.sh"; chmod +x "$R/grepconf.sh"
    cat > "$R/bin/flatpak" <<EOF
#!/bin/sh
[ "\$1" = --installations ] || exit 1
echo "\${FLATPAK_SYSTEM_DIR:-$R/var/lib/flatpak}"
for c in $R/etc/flatpak/installations.d/*.conf; do
    [ -e "\$c" ] && sed -n 's/^Path=//p' "\$c"
done
exit 0
EOF
    chmod +x "$R/bin/flatpak"
    for f in "$fed"/*.sh.fedora; do n="${f##*/}"; rewrite "$f" "$R/fedora-${n%.fedora}"; done
    for f in "$ours"/*.sh; do rewrite "$f" "$R/rime-${f##*/}"; done
}

# same <label> <script> [env…]: Fedora's and Rime's give the same, in bash and zsh.
# With "words" as the first env argument, both outputs are compared as sorted
# words (split at spaces and =), for a result whose order Fedora's script leaves to the file system.
same() {
    local label=$1 script=$2; shift 2
    local sh words=
    if [ "${1:-}" = words ]; then words=1; shift; fi
    for sh in bash zsh; do
        command -v "$sh" >/dev/null || continue
        run "f-$sh" "$sh" "$R/fedora-$script" "$@"
        run "r-$sh" "$sh" "$R/rime-$script" "$@"
        if [ -n "$words" ]; then
            tr ' =' '\n\n' < "$W/f-$sh" | sort > "$W/f-$sh.w" && mv "$W/f-$sh.w" "$W/f-$sh"
            tr ' =' '\n\n' < "$W/r-$sh" | sort > "$W/r-$sh.w" && mv "$W/r-$sh.w" "$W/r-$sh"
        fi
        if cmp -s "$W/f-$sh" "$W/r-$sh"; then
            ok "[$sh] $script: $label"
        else
            bad "[$sh] $script: $label ($(diff "$W/f-$sh" "$W/r-$sh" | head -4 | tr '\n' '|'))"
        fi
    done
}

# ── flatpak.sh ───────────────────────────────────────────────────────────────
fresh fp
D="XDG_DATA_HOME=$R/home/.local/share"
same "no XDG_DATA_DIRS" flatpak.sh "$D"
same "a session that already has both export dirs" flatpak.sh "$D" \
    "XDG_DATA_DIRS=$R/home/.local/share/flatpak/exports/share:$R/var/lib/flatpak/exports/share:/usr/local/share:/usr/share"
same "only the system export dir" flatpak.sh "$D" "XDG_DATA_DIRS=$R/var/lib/flatpak/exports/share:/usr/share"
same "a trailing slash on an export dir" flatpak.sh "$D" "XDG_DATA_DIRS=$R/var/lib/flatpak/exports/share/:/usr/share"
same "FLATPAK_SYSTEM_DIR set (flatpak is asked)" flatpak.sh "$D" "FLATPAK_SYSTEM_DIR=$R/opt/sys" "XDG_DATA_DIRS=/usr/share"
printf '[Installation "extra"]\nPath=%s/opt/extra\n' "$R" > "$R/etc/flatpak/installations.d/extra.conf"
same "an extra installation in installations.d (flatpak is asked)" flatpak.sh "$D" "XDG_DATA_DIRS=/usr/share"
rm -f "$R/bin/flatpak"
same "no flatpak installed" flatpak.sh "$D" "XDG_DATA_DIRS=/usr/share"

# ── debuginfod.sh ────────────────────────────────────────────────────────────
fresh dbg
same "Fedora's urls and certpath" debuginfod.sh
same "DEBUGINFOD_URLS already set" debuginfod.sh "DEBUGINFOD_URLS=https://example.invalid/"
# Fedora's find reads the files in the directory's own order, which differs
# between file systems (tmpfs and ext4 disagree); the copy reads them sorted.
# So a file whose last line has no newline is compared on its own, and two
# files are compared as a set of URLs.
mv "$R/etc/debuginfod/elfutils.urls" "$W/elfutils.urls"
printf 'https://a.invalid/\nhttps://b.invalid/' > "$R/etc/debuginfod/zz-nonl.urls"
same "a file whose last line has no newline" debuginfod.sh
rm -f "$R/etc/debuginfod/zz-nonl.urls"
mv "$W/elfutils.urls" "$R/etc/debuginfod/elfutils.urls"
printf 'https://a.invalid/\nhttps://b.invalid/\n' > "$R/etc/debuginfod/zz-second.urls"
same "a second file (as a set of URLs)" debuginfod.sh words
rm -f "$R"/etc/debuginfod/*
same "no files" debuginfod.sh

# ── the three grep colour scripts ────────────────────────────────────────────
for s in colorgrep.sh colorxzgrep.sh colorzgrep.sh; do
    fresh "g-$s"
    same "Fedora's GREP_COLORS" "$s"
    printf 'COLOR none\n' >> "$R/etc/GREP_COLORS"
    same "GREP_COLORS says COLOR none" "$s"
    rm -f "$R/etc/GREP_COLORS"
    same "no GREP_COLORS" "$s"
done

# ── colorls.sh ───────────────────────────────────────────────────────────────
fresh ls
same "system DIR_COLORS, xterm-256color" colorls.sh
same "  again, from Rime's kept copy" colorls.sh
T=alacritty same "another TERM" colorls.sh
T=lightbgcolor same "a TERM with its own DIR_COLORS.<TERM>" colorls.sh
same "COLORTERM set" colorls.sh COLORTERM=truecolor
same "USER_LS_COLORS set" colorls.sh USER_LS_COLORS=1 "LS_COLORS=di=01;31"
cp "$R/etc/DIR_COLORS" "$R/home/.dir_colors"; printf 'DIR 01;33\n' >> "$R/home/.dir_colors"
same "a personal ~/.dir_colors" colorls.sh
rm -f "$R/home/.dir_colors"
sleep 1.1; printf 'DIR 01;35\n' >> "$R/etc/DIR_COLORS"
same "an edited /etc/DIR_COLORS, newer than the kept copy" colorls.sh
printf 'COLOR none\n' >> "$R/etc/DIR_COLORS"
same "DIR_COLORS says COLOR none" colorls.sh

# ── which2.sh ────────────────────────────────────────────────────────────────
fresh which
same "the shell's own name" which2.sh

# ── no processes on the common paths ─────────────────────────────────────────
ST="${STRACE:-$(command -v strace || true)}"
if [ -n "$ST" ] && [ -x "$ST" ]; then
    fresh st
    run warm-ls bash "$R/rime-colorls.sh"   # keeps the copy
    for s in flatpak.sh debuginfod.sh colorgrep.sh colorxzgrep.sh colorzgrep.sh colorls.sh which2.sh; do
        env -i HOME="$R/home" PATH="$R/bin:/usr/bin:/bin" TERM=xterm-256color \
            XDG_DATA_HOME="$R/home/.local/share" \
            "XDG_DATA_DIRS=$R/home/.local/share/flatpak/exports/share:$R/var/lib/flatpak/exports/share:/usr/share" \
            python3 -c '
import os, pty, sys
pid, fd = pty.fork()
if pid == 0:
    os.execvp(sys.argv[1], sys.argv[1:])
while True:
    try:
        if not os.read(fd, 65536): break
    except OSError:
        break
os.waitpid(pid, 0)
' "$ST" -f -qq -e trace=execve,clone,clone3,fork,vfork -o "$W/st-$s" bash --norc --noprofile -i -c ". \"\$0\"" "$R/rime-$s"
        n="$(grep -c -E 'execve\(|clone|fork' "$W/st-$s")"
        [ "$n" = 1 ] && ok "$s starts no process in a session shell" \
            || bad "$s starts no process in a session shell (strace saw $n: $(grep -E 'execve\(' "$W/st-$s" | sed -n 2,3p | cut -c1-90 | tr '\n' '|'))"
    done
else
    echo "  SKIP  strace not installed: the no-process checks did not run"
fi

echo "test-profile-d-fast: passed=$pass failed=$fail"
[ "$fail" -eq 0 ]
