# shellcheck shell=sh
# Rime OS copy of Fedora's /etc/profile.d/flatpak.sh (flatpak package),
# installed over it by Containerfile.base; originals.sha256 names the file it
# replaces. Same result, without `flatpak --installations` in every shell.
#
# Fedora's /etc/bashrc and /etc/zshrc source every profile.d script in every
# interactive shell, so each new terminal started the flatpak binary only to be
# told /var/lib/flatpak again: 11-14 ms per shell (measured 2026-12-14). The
# installations flatpak reports are the system one plus any configured under
# /etc/flatpak/installations.d or FLATPAK_SYSTEM_DIR; with neither, the list is
# known without asking, and with either, flatpak is still asked as before.

if command -v flatpak > /dev/null; then
    _rime_flatpak_ask=0
    [ -n "${FLATPAK_SYSTEM_DIR:-}" ] && _rime_flatpak_ask=1
    for _rime_flatpak_conf in /etc/flatpak/installations.d/*.conf; do
        [ -e "$_rime_flatpak_conf" ] && _rime_flatpak_ask=1
    done
    if [ "$_rime_flatpak_ask" = 1 ]; then
        new_dirs=$(
            (
                unset G_MESSAGES_DEBUG
                echo "${XDG_DATA_HOME:-"$HOME/.local/share"}/flatpak"
                GIO_USE_VFS=local flatpak --installations
            ) | (
                new_dirs=
                while read -r install_path
                do
                    share_path=$install_path/exports/share
                    case ":$XDG_DATA_DIRS:" in
                        (*":$share_path:"*) :;;
                        (*":$share_path/:"*) :;;
                        (*) new_dirs=${new_dirs:+${new_dirs}:}$share_path;;
                    esac
                done
                echo "$new_dirs"
            )
        )
    else
        new_dirs=
        for _rime_flatpak_share in \
            "${XDG_DATA_HOME:-"$HOME/.local/share"}/flatpak/exports/share" \
            /var/lib/flatpak/exports/share; do
            case ":$XDG_DATA_DIRS:" in
                (*":$_rime_flatpak_share:"*) :;;
                (*":$_rime_flatpak_share/:"*) :;;
                (*) new_dirs=${new_dirs:+${new_dirs}:}$_rime_flatpak_share;;
            esac
        done
    fi
    export XDG_DATA_DIRS
    XDG_DATA_DIRS="${new_dirs:+${new_dirs}:}${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"
    unset new_dirs _rime_flatpak_ask _rime_flatpak_conf _rime_flatpak_share
fi
