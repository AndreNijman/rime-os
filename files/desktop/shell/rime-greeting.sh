# Rime OS — fastfetch greeting for interactive terminals (rime-logs 33, 14)
#
# shellcheck shell=bash
# No shebang because this is sourced, by /etc/bashrc for bash and by the seeded
# ~/.zshrc for zsh. bash is declared because it is the only one of the two that
# the linter can read, and the two dialects agree on everything in this file:
# there is no $ZSH_VERSION branch here, unlike agent.sh next door.
#
# ONE file, sourced by BOTH shells: /etc/bashrc for bash and the seeded ~/.zshrc
# for zsh. It used to be an inline block appended only to /etc/bashrc — but zsh is
# the DEFAULT LOGIN SHELL on Rime OS (see /etc/default/useradd), so in practice no
# user ever saw the greeting in their own terminal. It only ever appeared if you
# explicitly started bash. Keeping the logic in one place is also why the colour
# handling below cannot drift between the two shells.
#
# Written in POSIX sh on purpose: it is sourced by bash and zsh, and must not
# depend on the syntax of either — so no bash-only test brackets, no arrays, no
# `local`. The build asserts this file is free of bash-only test syntax, which is
# also why that syntax is described here in words rather than written out.
#
# Opt out with RIME_NO_GREETING=1 — set it in ~/.zshrc.local or ~/.bashrc.d, which
# are both read BEFORE this runs.

_rime_greet=1

# Once per shell session. RIME_GREETED is exported, so a nested shell (or a tmux
# pane, or a subshell) does not greet you a second time.
[ -n "${RIME_GREETED:-}" ] && _rime_greet=0

# Explicit user opt-out.
[ -n "${RIME_NO_GREETING:-}" ] && _rime_greet=0
# …under the name it had before the rename, set in a file this image never rewrites.
[ -n "${APEX_NO_GREETING:-}" ] && _rime_greet=0  # rime-rename: keep — opt-out users already set

# Interactive only. Printing a 20-line logo into a non-interactive shell corrupts
# scp/sftp/rsync sessions and anything parsing command output.
case $- in
    *i*) ;;
    *)   _rime_greet=0 ;;
esac

# stdout must be a terminal. An interactive shell can still have its output
# redirected, and a captured greeting is just garbage in a file.
[ -t 1 ] || _rime_greet=0

# Dumb or unset TERM means something like Emacs tramp or a bare pipe on the far
# end of a login: no cursor control, so the logo renders as line noise.
case "${TERM:-}" in
    ""|dumb) _rime_greet=0 ;;
esac

command -v fastfetch >/dev/null 2>&1 || _rime_greet=0

# ── The copy kept from the last run ──────────────────────────────────────────
# Every new terminal used to run fastfetch, which runs `uname | cut` for the
# kernel line, plus `gsettings` for the logo colour: about 14 ms of processes
# before the first prompt (measured 2026-12-14). Everything the greeting shows
# is fixed for a boot except two lines, uptime and memory, so the output is kept
# in ~/.cache/rime-shell/greeting with those two values as placeholders, and
# printed from there with the two values read from /proc by the shell itself.
# fastfetch runs again when the copy is from another boot, host, user,
# desktop, terminal or shell, or is older than the accent file Rime Shell
# rewrites on every wallpaper and light/dark change, or than the config.
_rime_greet_cache="${XDG_CACHE_HOME:-$HOME/.cache}/rime-shell/greeting"
_rime_greet_accent_file="${XDG_CACHE_HOME:-$HOME/.cache}/rime-shell/accent-ansi"

_rime_greet_key() {
    _rime_greet_boot=
    _rime_greet_host=
    read -r _rime_greet_boot 2>/dev/null < /proc/sys/kernel/random/boot_id
    read -r _rime_greet_host 2>/dev/null < /proc/sys/kernel/hostname
    _rime_greet_shell="sh"
    [ -n "${BASH_VERSION:-}" ] && _rime_greet_shell=bash
    [ -n "${ZSH_VERSION:-}" ] && _rime_greet_shell=zsh
    _rime_greet_k="#rime-greeting 1|${_rime_greet_boot}|${_rime_greet_host}|${USER:-}|${_rime_greet_shell}|${XDG_CURRENT_DESKTOP:-}|${TERM:-}|${TERM_PROGRAM:-}|${SSH_CONNECTION:+ssh}|${RIME_TERM_GRAPHICS_FORCE:-}"
}

# _rime_greet_values: the two live values, formatted as fastfetch formats them.
_rime_greet_size() {   # kB -> _rime_greet_sz, two decimals, binary units
    if [ "$1" -ge 1048576 ]; then
        _rime_greet_v=$(( ($1 * 100 + 524288) / 1048576 )); _rime_greet_u=GiB
    elif [ "$1" -ge 1024 ]; then
        _rime_greet_v=$(( ($1 * 100 + 512) / 1024 )); _rime_greet_u=MiB
    else
        _rime_greet_v=$(( $1 * 100 )); _rime_greet_u=KiB
    fi
    _rime_greet_f=$(( _rime_greet_v % 100 ))
    [ "$_rime_greet_f" -lt 10 ] && _rime_greet_f="0$_rime_greet_f"
    _rime_greet_sz="$(( _rime_greet_v / 100 )).$_rime_greet_f $_rime_greet_u"
}
_rime_greet_plural() {   # n unit -> appended to _rime_greet_up
    _rime_greet_up="${_rime_greet_up:+$_rime_greet_up, }$1 $2"
    [ "$1" -ne 1 ] && _rime_greet_up="${_rime_greet_up}s"
}
_rime_greet_values() {
    _rime_greet_s=0
    read -r _rime_greet_s _rime_greet_x 2>/dev/null < /proc/uptime
    _rime_greet_s=${_rime_greet_s%%.*}
    case "$_rime_greet_s" in ""|*[!0-9]*) _rime_greet_s=0 ;; esac
    # fastfetch rounds to the nearest minute (measured: 56 min 32 s shows as
    # 57 mins), then splits days, hours and minutes.
    _rime_greet_m=$(( (_rime_greet_s + 30) / 60 ))
    _rime_greet_up=
    [ $(( _rime_greet_m / 1440 )) -gt 0 ] && _rime_greet_plural $(( _rime_greet_m / 1440 )) day
    [ $(( _rime_greet_m % 1440 / 60 )) -gt 0 ] && _rime_greet_plural $(( _rime_greet_m % 1440 / 60 )) hour
    [ $(( _rime_greet_m % 60 )) -gt 0 ] && _rime_greet_plural $(( _rime_greet_m % 60 )) min
    [ -z "$_rime_greet_up" ] && _rime_greet_plural "$_rime_greet_s" sec

    _rime_greet_total=0
    _rime_greet_avail=0
    while read -r _rime_greet_n _rime_greet_kb _rime_greet_x; do
        case "$_rime_greet_n" in
            MemTotal:) _rime_greet_total=$_rime_greet_kb ;;
            MemAvailable:) _rime_greet_avail=$_rime_greet_kb; break ;;
        esac
    done 2>/dev/null < /proc/meminfo
    _rime_greet_mem=
    if [ "$_rime_greet_total" -gt 0 ] 2>/dev/null; then
        _rime_greet_used=$(( _rime_greet_total - _rime_greet_avail ))
        _rime_greet_p=$(( (_rime_greet_used * 200 + _rime_greet_total) / (_rime_greet_total * 2) ))
        # fastfetch's percentage colours: the green one (the accent, when
        # given), then 93 above 50 % and 91 above 80 %.
        _rime_greet_c=$_rime_greet_green
        [ "$_rime_greet_p" -gt 50 ] && _rime_greet_c=$_rime_greet_yellow
        [ "$_rime_greet_p" -gt 80 ] && _rime_greet_c=$_rime_greet_red
        _rime_greet_size "$_rime_greet_used"; _rime_greet_mem="$_rime_greet_sz / "
        _rime_greet_size "$_rime_greet_total"
        _rime_greet_mem="${_rime_greet_mem}${_rime_greet_sz} (${_rime_greet_c}${_rime_greet_p}%${_rime_greet_reset})"
    fi
}

# _rime_greet_print FILE: a copy (two header lines, then fastfetch's output),
# with the two values put in.
_rime_greet_print() {
    {
        IFS= read -r _rime_greet_l          # the key
        # "#pc <green> <yellow> <red> <reset>": the four escapes, written by
        # printf when the copy was made, so printing needs no printf process.
        IFS= read -r _rime_greet_l
        _rime_greet_l=${_rime_greet_l#\#pc }
        _rime_greet_green=${_rime_greet_l%% *}; _rime_greet_l=${_rime_greet_l#* }
        _rime_greet_yellow=${_rime_greet_l%% *}; _rime_greet_l=${_rime_greet_l#* }
        _rime_greet_red=${_rime_greet_l%% *}; _rime_greet_reset=${_rime_greet_l#* }
        _rime_greet_values
        while IFS= read -r _rime_greet_l; do
            _rime_greet_sub
            printf '%s\n' "$_rime_greet_l"
        done
        if [ -n "$_rime_greet_l" ]; then
            _rime_greet_sub
            printf '%s' "$_rime_greet_l"
        fi
    } < "$1"
}
# fastfetch ends a value given as a custom format with a reset (ESC [ m) it
# does not print after its own uptime and memory text, so it goes with the
# placeholder.
_rime_greet_sub() {
    case "$_rime_greet_l" in *"@RIME_UPTIME@$_rime_greet_reset"*)
        _rime_greet_l="${_rime_greet_l%%@RIME_UPTIME@*}${_rime_greet_up}${_rime_greet_l#*"@RIME_UPTIME@$_rime_greet_reset"}" ;;
    esac
    case "$_rime_greet_l" in *@RIME_UPTIME@*)
        _rime_greet_l="${_rime_greet_l%%@RIME_UPTIME@*}${_rime_greet_up}${_rime_greet_l#*@RIME_UPTIME@}" ;;
    esac
    case "$_rime_greet_l" in *"@RIME_MEMORY@$_rime_greet_reset"*)
        _rime_greet_l="${_rime_greet_l%%@RIME_MEMORY@*}${_rime_greet_mem}${_rime_greet_l#*"@RIME_MEMORY@$_rime_greet_reset"}" ;;
    esac
    case "$_rime_greet_l" in *@RIME_MEMORY@*)
        _rime_greet_l="${_rime_greet_l%%@RIME_MEMORY@*}${_rime_greet_mem}${_rime_greet_l#*@RIME_MEMORY@}" ;;
    esac
}

# _rime_greet_from_cache: print the kept copy if it is still the right one.
_rime_greet_from_cache() {
    [ -r "$_rime_greet_cache" ] || return 1
    _rime_greet_key
    IFS= read -r _rime_greet_l < "$_rime_greet_cache" || return 1
    [ "$_rime_greet_l" = "$_rime_greet_k" ] || return 1
    [ "$_rime_greet_accent_file" -nt "$_rime_greet_cache" ] && return 1
    [ /etc/fastfetch/config.jsonc -nt "$_rime_greet_cache" ] && return 1
    _rime_greet_print "$_rime_greet_cache"
}

# _rime_greet_fastfetch CONFIG ARGS...: run fastfetch once with uptime and
# memory as placeholders, keep the output, and print it. A config that shows
# something else that changes within a boot (a module named below, or a
# command other than the kernel line's) is never kept: it runs as it always did.
# Nor is one that names uptime or memory in a form the placeholder did not
# reach (a bare "uptime" in the module list, or a format of its own): the
# output is kept only when each of the two it names came back as a placeholder.
# Every external tool below is called through `command`: this file is sourced
# into the interactive shell after its aliases exist, and the shipped zshrc
# aliases grep to rg (where -E means an encoding) and cat to bat.
_rime_greet_fastfetch() {
    _rime_greet_conf=$1
    shift
    if [ -z "$_rime_greet_conf" ] || [ ! -r "$_rime_greet_conf" ]; then
        fastfetch "$@"
        return
    fi
    _rime_greet_key
    _rime_greet_green=32
    _rime_greet_prev=
    for _rime_greet_a in "$@"; do
        [ "$_rime_greet_prev" = --percent-color-green ] && _rime_greet_green=$_rime_greet_a
        _rime_greet_prev=$_rime_greet_a
    done
    _rime_greet_live='(swap|disk|battery|poweradapter|datetime|date|time|loadavg|processes|cpuusage|netio|diskio|publicip|localip|media|player|weather|bluetooth|wifi|sound|brightness|packages|users|terminalsize|display|monitor|theme|icons|font|cursor|wallpaper|camera|gamepad|btrfs|zpool|physicaldisk|physicalmemory|dns|netusage|keyboard|mouse|tpm)'
    # A module is named either as "type": "<name>" or as a bare "<name>" in the
    # modules list (a key such as "display": { is followed by a colon instead).
    if command grep -q -i -E "\"type\": *\"${_rime_greet_live}\"|\"${_rime_greet_live}\" *([],]|\$)" "$_rime_greet_conf" \
       || { command grep -q '"type": *"command"' "$_rime_greet_conf" \
            && command grep '"type": *"command"' "$_rime_greet_conf" | command grep -v -q -F '"text": "uname -r | cut -d- -f1"'; } \
       || ! command mkdir -p "${_rime_greet_cache%/*}" 2>/dev/null; then
        fastfetch --config "$_rime_greet_conf" "$@"
        return
    fi
    command sed -e 's/"type": *"uptime"/&, "format": "@RIME_UPTIME@"/' \
        -e 's/"type": *"memory"/&, "format": "@RIME_MEMORY@"/' \
        "$_rime_greet_conf" > "$_rime_greet_cache.$$.jsonc"
    if { printf '%s\n#pc \033[%sm \033[93m \033[91m \033[m\n' "$_rime_greet_k" "$_rime_greet_green"
         fastfetch --config "$_rime_greet_cache.$$.jsonc" --pipe false "$@"; } \
            > "$_rime_greet_cache.$$" 2>/dev/null; then
        command rm -f "$_rime_greet_cache.$$.jsonc"
        if { ! command grep -q -E '"uptime"' "$_rime_greet_conf" || command grep -q '@RIME_UPTIME@' "$_rime_greet_cache.$$"; } \
           && { ! command grep -q -E '"memory"' "$_rime_greet_conf" || command grep -q '@RIME_MEMORY@' "$_rime_greet_cache.$$"; } \
           && command mv -f "$_rime_greet_cache.$$" "$_rime_greet_cache"; then
            _rime_greet_print "$_rime_greet_cache"
        else
            # Shown once, as it is, and not kept.
            _rime_greet_print "$_rime_greet_cache.$$"
            command rm -f "$_rime_greet_cache.$$"
        fi
    else
        command rm -f "$_rime_greet_cache.$$.jsonc" "$_rime_greet_cache.$$"
        fastfetch --config "$_rime_greet_conf" "$@"
    fi
}

if [ "${_rime_greet}" = 1 ]; then
    RIME_GREETED=1
    export RIME_GREETED
    if ! _rime_greet_from_cache; then
    # The logo is drawn in the foreground colour, so it has to invert with the
    # desktop theme or it disappears against the background on a light scheme.
    _rime_logo_color=white
    case "$(gsettings get org.gnome.desktop.interface color-scheme 2>/dev/null)" in
        *light*) _rime_logo_color=black ;;
    esac
    # Accent colour, so the greeting tracks the desktop palette instead of the
    # static brand chartreuse it used to be built around. Rime Shell's matugen
    # pipeline rewrites this file on every wallpaper change, already formatted as
    # an SGR parameter string (38;2;R;G;B) — the greeting is POSIX sh and has no
    # business doing hex arithmetic to use a colour.
    _rime_accent_file="${XDG_CACHE_HOME:-$HOME/.cache}/rime-shell/accent-ansi"
    _rime_accent=""
    if [ -r "${_rime_accent_file}" ]; then
        read -r _rime_accent < "${_rime_accent_file}" || _rime_accent=""
    fi
    # Only digits and semicolons reach a terminal escape. A truncated or
    # part-written file (matugen rewrites it under the running shell) would
    # otherwise be pasted straight into the output.
    case "${_rime_accent}" in
        ""|*[!0-9\;]*) _rime_accent="" ;;
    esac

    # The accent also replaces the "low" colour of percentages (memory, disk):
    # fastfetch's own green there was the last green left in the greeting.
    # Yellow and red stay, because those are warnings and mean something.
    #
    # No accent yet — a first login before any wallpaper has been picked — means
    # no --color at all, leaving the config's own default rather than forcing
    # some colour that may not suit the scheme. A config that is missing (a
    # partial image, or a user deleted it) still greets, uncached.
    if [ -n "${_rime_accent}" ]; then
        _rime_greet_fastfetch /etc/fastfetch/config.jsonc --logo-color-1 "${_rime_logo_color}" --color "${_rime_accent}" --percent-color-green "${_rime_accent}"
    else
        _rime_greet_fastfetch /etc/fastfetch/config.jsonc --logo-color-1 "${_rime_logo_color}"
    fi
    unset _rime_logo_color _rime_accent _rime_accent_file
    fi
fi

unset _rime_greet _rime_greet_cache _rime_greet_accent_file _rime_greet_k _rime_greet_l \
    _rime_greet_boot _rime_greet_host _rime_greet_shell _rime_greet_s _rime_greet_m _rime_greet_x _rime_greet_up \
    _rime_greet_total _rime_greet_avail _rime_greet_n _rime_greet_kb _rime_greet_mem _rime_greet_used \
    _rime_greet_p _rime_greet_c _rime_greet_v _rime_greet_u _rime_greet_f _rime_greet_sz _rime_greet_green \
    _rime_greet_yellow _rime_greet_red _rime_greet_reset \
    _rime_greet_conf _rime_greet_prev _rime_greet_a _rime_greet_live
unset -f _rime_greet_key _rime_greet_size _rime_greet_plural _rime_greet_values _rime_greet_print \
    _rime_greet_sub _rime_greet_from_cache _rime_greet_fastfetch
