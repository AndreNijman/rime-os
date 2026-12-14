# Rime: the game environment for Steam started from the desktop.
#
# shellcheck shell=sh
# No shebang because nothing executes this: /etc/profile.d is SOURCED, by sh,
# bash or zsh, so it is written for sh.
#
# greetd starts every session as `/bin/sh -c '. /etc/profile; … exec <cmd>'`,
# so what this exports is in the compositor's environment and reaches Rime
# Shell, its launcher, every terminal and the Steam (and games) any of them
# start. Gaming Mode applies the same list in /usr/libexec/rime-gamescope-steam.
# The list itself, and why each entry is there, is /usr/libexec/rime-game-env.
#
# Fedora's /etc/bashrc and /etc/zshrc source profile.d again for each new
# interactive shell. The helper prints nothing for an environment it already
# produced, but asking it was still a process in every new terminal (2-4 ms,
# measured 2026-12-14), so the environment it produced is marked with
# RIME_GAME_ENV=1 and a shell that inherits the mark does not ask again. A
# login with a fresh environment (ssh, su -, a new session) has no mark and
# asks. Silent: a terminal never shows a line from here.
if [ "${RIME_GAME_ENV:-}" != 1 ] && [ -x "${RIME_GAME_ENV_HELPER:-/usr/libexec/rime-game-env}" ]; then
    while IFS= read -r _rime_game_env; do
        case "$_rime_game_env" in
            [A-Za-z_]*=*) export "${_rime_game_env?}" ;;
        esac
    done <<RIME_GAME_ENV
$("${RIME_GAME_ENV_HELPER:-/usr/libexec/rime-game-env}" 2>/dev/null)
RIME_GAME_ENV
    unset _rime_game_env
    RIME_GAME_ENV=1
    export RIME_GAME_ENV
fi
