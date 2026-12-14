# shellcheck shell=sh
# Rime OS copy of Fedora's /etc/profile.d/debuginfod.sh
# (elfutils-debuginfod-client), installed over it by Containerfile.base;
# originals.sha256 names the file it replaces.
#
# Fedora builds both variables with `find | xargs cat | tr` in every
# interactive shell: three processes per new terminal. This reads the same
# files with the shell's own `read`. Fedora's find also descends into
# subdirectories of /etc/debuginfod; the package ships none, and *.urls or
# *.certpath files one level down are read here too.
#
# $HOME/.profile* or similar files may first set $DEBUGINFOD_URLS.
# If $DEBUGINFOD_URLS is not set there, we set it from system *.url files.
# $HOME/.*rc or similar files may then amend $DEBUGINFOD_URLS.
# See also [man debuginfod-client-config] for other environment variables
# such as $DEBUGINFOD_MAXSIZE, $DEBUGINFOD_MAXTIME, $DEBUGINFOD_PROGRESS.

# Concatenate the files matching a suffix, each line followed by a separator,
# as `cat | tr '\n' <sep>` does (a last line without a newline gets none).
_rime_debuginfod_join() {
    _rime_debuginfod_out=
    for _rime_debuginfod_f in /etc/debuginfod/*"$1" /etc/debuginfod/*/*"$1"; do
        [ -f "$_rime_debuginfod_f" ] || continue
        while IFS= read -r _rime_debuginfod_l; do
            _rime_debuginfod_out="$_rime_debuginfod_out$_rime_debuginfod_l$2"
        done < "$_rime_debuginfod_f"
        _rime_debuginfod_out="$_rime_debuginfod_out$_rime_debuginfod_l"
    done
}

# shellcheck disable=SC2034  # Fedora sets and unsets it; kept as Fedora has it
prefix="/usr"
if [ -z "${DEBUGINFOD_URLS:-}" ]; then
    _rime_debuginfod_join .urls ' '
    DEBUGINFOD_URLS=$_rime_debuginfod_out
    [ -n "$DEBUGINFOD_URLS" ] && export DEBUGINFOD_URLS || unset DEBUGINFOD_URLS
fi

# Similarly, the user may set DEBUGINFOD_IMA_CERT_PATH in advance
if [ -z "${DEBUGINFOD_IMA_CERT_PATH:-}" ]; then
    _rime_debuginfod_join .certpath ':'
    DEBUGINFOD_IMA_CERT_PATH=$_rime_debuginfod_out
    [ -n "$DEBUGINFOD_IMA_CERT_PATH" ] && export DEBUGINFOD_IMA_CERT_PATH || unset DEBUGINFOD_IMA_CERT_PATH
fi
unset prefix _rime_debuginfod_out _rime_debuginfod_f _rime_debuginfod_l
unset -f _rime_debuginfod_join
