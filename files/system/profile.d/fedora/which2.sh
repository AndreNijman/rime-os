# shellcheck shell=sh
# Rime OS copy of Fedora's /etc/profile.d/which2.sh (which package), installed
# over it by Containerfile.base; originals.sha256 names the file it replaces.
#
# Fedora names the running shell with `basename $(readlink /proc/$$/exe)`: two
# processes in every interactive shell. bash and zsh say who they are in
# a variable (bash and zsh name their binary that way); any other shell
# still asks /proc.

if [ -n "${BASH_VERSION:-}" ]; then
    SHELLNAME=bash
elif [ -n "${ZSH_VERSION:-}" ]; then
    SHELLNAME=zsh
elif [ -r /proc/$$/exe ]; then
    # shellcheck disable=SC2046  # Fedora's line, unchanged
    SHELLNAME=$(basename $(readlink /proc/$$/exe))
else
    SHELLNAME="unknown"
fi

case "$SHELLNAME" in
*ksh*|zsh)
    alias which='alias | /usr/bin/which --tty-only --read-alias --show-tilde --show-dot'
    ;;
bash|sh)
    alias which='(alias; declare -f) | /usr/bin/which --tty-only --read-alias --read-functions --show-tilde --show-dot'
    ;;
*)
    ;;
esac
