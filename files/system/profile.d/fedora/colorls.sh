# shellcheck shell=sh
# Rime OS copy of Fedora's /etc/profile.d/colorls.sh (coreutils-common),
# installed over it by Containerfile.base; originals.sha256 names the file it
# replaces.
#
# Fedora runs `dircolors --sh /etc/DIR_COLORS` and a grep in every interactive
# shell, which every new terminal pays again. With no ~/.dir_colors (the only
# case changed here), LS_COLORS depends on the system file, TERM and COLORTERM
# alone, so the result is kept in ~/.cache/rime-shell/dircolors/ under those
# three names and read back with `.`; a system file newer than the copy (an
# edited /etc/DIR_COLORS) makes it again. A personal ~/.dir_colors takes
# Fedora's path unchanged.

# color-ls initialization

# Skip all for noninteractive shells.
[ ! -t 0 ] && return

#when USER_LS_COLORS defined do not override user LS_COLORS, but use them.
if [ -z "$USER_LS_COLORS" ]; then

  alias ll='ls -l' 2>/dev/null
  alias l.='ls -d .*' 2>/dev/null

  INCLUDE=
  COLORS=

  for colors in "$HOME/.dir_colors.$TERM" "$HOME/.dircolors.$TERM" \
      "$HOME/.dir_colors" "$HOME/.dircolors"; do
    [ -e "$colors" ] && COLORS="$colors" && \
    INCLUDE="`/usr/bin/cat "$COLORS" | /usr/bin/grep '^INCLUDE' | /usr/bin/cut -d ' ' -f2-`" && \
    break
  done

  _rime_colors_cache=
  if [ -z "$COLORS" ]; then
    [ -e "/etc/DIR_COLORS.$TERM" ] && COLORS="/etc/DIR_COLORS.$TERM"
    [ -z "$COLORS" ] && [ -e "/etc/DIR_COLORS" ] && COLORS="/etc/DIR_COLORS"
    case "${TERM:-}/${COLORTERM:-}" in
      */*/*|/*) ;;   # a name with a slash in it, or no TERM: no file name to keep it under
      *) [ -n "$COLORS" ] && \
         _rime_colors_cache="${XDG_CACHE_HOME:-$HOME/.cache}/rime-shell/dircolors/${COLORS##*/}.${TERM}.${COLORTERM:-none}" ;;
    esac
  fi

  # Existence of $COLORS already checked above.
  [ -n "$COLORS" ] || { unset _rime_colors_cache; return; }

  _rime_colors_none=
  # -nt is in bash, zsh and dash, the shells that source profile.d here
  # (/bin/sh is bash on Fedora); POSIX leaves it out.
  # shellcheck disable=SC3013
  if [ -n "$_rime_colors_cache" ] && [ -r "$_rime_colors_cache" ] \
       && ! [ "$COLORS" -nt "$_rime_colors_cache" ]; then
    # shellcheck source=/dev/null  # written by this script (below), from dircolors
    . "$_rime_colors_cache"
  elif [ -n "$_rime_colors_cache" ]; then
    _rime_colors_out="`/usr/bin/dircolors --sh $COLORS 2>/dev/null`"
    eval "$_rime_colors_out"
    _rime_colors_none=0
    /usr/bin/grep -qi "^COLOR.*none" $COLORS >/dev/null 2>/dev/null && _rime_colors_none=1
    if /usr/bin/mkdir -p "${_rime_colors_cache%/*}" 2>/dev/null \
       && printf '%s\n_rime_colors_none=%s\n' "$_rime_colors_out" "$_rime_colors_none" \
            > "$_rime_colors_cache.$$" 2>/dev/null; then
      /usr/bin/mv -f "$_rime_colors_cache.$$" "$_rime_colors_cache" 2>/dev/null \
        || /usr/bin/rm -f "$_rime_colors_cache.$$"
    fi
    unset _rime_colors_out
  elif [ -e "$INCLUDE" ];
  then
    TMP="`/usr/bin/mktemp .colorlsXXX -q --tmpdir=/tmp`"
    [ -z "$TMP" ] && return

    /usr/bin/cat "$INCLUDE" >> $TMP
    /usr/bin/grep -v '^INCLUDE' "$COLORS" >> $TMP

    eval "`/usr/bin/dircolors --sh $TMP 2>/dev/null`"
    /usr/bin/rm -f $TMP
  else
    eval "`/usr/bin/dircolors --sh $COLORS 2>/dev/null`"
  fi
  unset _rime_colors_cache

  [ -z "$LS_COLORS" ] && { unset _rime_colors_none; return; }
  if [ -n "$_rime_colors_none" ]; then
    [ "$_rime_colors_none" = 1 ] && { unset _rime_colors_none; return; }
  else
    /usr/bin/grep -qi "^COLOR.*none" $COLORS >/dev/null 2>/dev/null && return
  fi
  unset _rime_colors_none
fi

unset TMP COLORS INCLUDE

alias ll='ls -l --color=auto' 2>/dev/null
alias l.='ls -d .* --color=auto' 2>/dev/null
alias ls='ls --color=auto' 2>/dev/null
