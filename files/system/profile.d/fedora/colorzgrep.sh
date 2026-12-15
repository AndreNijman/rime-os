# shellcheck shell=sh
# Rime OS copy of Fedora's /etc/profile.d/colorzgrep.sh (gzip package), installed over it by
# Containerfile.base; originals.sha256 names the file it replaces.
#
# Fedora decides whether to colour by running /usr/libexec/grepconf.sh -c,
# which runs `grep -qsi "^COLOR.*none" /etc/GREP_COLORS`: two processes in
# every interactive shell, three scripts in a row (colorgrep, colorxzgrep,
# colorzgrep). The same test is made here with the shell's own `read`.
[ -f /usr/libexec/grepconf.sh ] || return

_rime_grep_color=1
if [ -r /etc/GREP_COLORS ]; then
    while IFS= read -r _rime_grep_line || [ -n "$_rime_grep_line" ]; do
        case "$_rime_grep_line" in
            [Cc][Oo][Ll][Oo][Rr]*[Nn][Oo][Nn][Ee]*) _rime_grep_color=0; break ;;
        esac
    done < /etc/GREP_COLORS
fi
if [ "$_rime_grep_color" = 0 ]; then
    unset _rime_grep_color _rime_grep_line
    return
fi
unset _rime_grep_color _rime_grep_line

alias zgrep='zgrep --color=auto' 2>/dev/null
alias zfgrep='zfgrep --color=auto' 2>/dev/null
alias zegrep='zegrep --color=auto' 2>/dev/null
