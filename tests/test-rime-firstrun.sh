#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  Assertions for the self-healing blocks of /usr/libexec/rime-shell-firstrun.
#
#  That script runs at every login and edits files that belong to the user, so
#  the interesting question is never "does it write the new value" but "does it
#  leave everything else exactly as it was, every time it runs". The blocks are
#  extracted from the shipped script by their own comment markers and executed
#  verbatim against throwaway HOMEs — nothing here re-implements them, and a
#  renamed or deleted block fails the test instead of silently skipping it.
#
#  Needs neither root nor network. Run from the repository root:
#      ./tests/test-rime-firstrun.sh
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail
# grep -q exits at its first match; under pipefail a producer that is still
# writing then fails (EPIPE, or 141 from SIGPIPE) and so does the pipeline,
# at random. pipe_has reads its input to the end.
pipe_has() { grep "$@" >/dev/null; }

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="${ROOT}/files/system/libexec/rime-shell-firstrun"
[ -f "$SRC" ] || { printf 'missing %s\n' "$SRC" >&2; exit 1; }

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

pass=0
fail=0
skipped=0
ok()   { printf 'PASS  %s\n' "$1"; pass=$((pass + 1)); }
bad()  { printf 'FAIL  %s\n' "$1"; fail=$((fail + 1)); }
skip() { printf 'SKIP  %s\n' "$1"; skipped=$((skipped + 1)); }
section() { printf '\n── %s ──\n' "$1"; }

extract() {
    local first="$1" out="$2" must="$3"
    sed -n "/^${first}/,/^fi$/p" "$SRC" > "$out"
    grep -q "$must" "$out" \
        || { printf 'could not extract the block starting %s\n' "$first" >&2; exit 1; }
}

extract '# Repair an already-seeded ~\/.zshrc' "${WORK}/zshrc-block.sh" ZSH_AUTOSUGGEST_HIGHLIGHT_STYLE

# The blocks log through the script's own helper and read HOME/HYPR_CONF, so the
# harness supplies exactly those and nothing else.
run_zshrc()   { HOME="$1" bash -c 'set -euo pipefail; log() { :; }; source "$1"' -- "${WORK}/zshrc-block.sh"; }

section "zsh autosuggestion colour"
# The bug: zle lower-cases a colour spec when it stores the highlight, and
# zsh-autosuggestions removes its highlight by exact string match, so the
# upper-case value Rime used to ship left accepted text grey.
h="${WORK}/zsh-seeded"; mkdir -p "$h"
printf '%s\n' '# user header' \
               "ZSH_AUTOSUGGEST_HIGHLIGHT_STYLE='fg=#4A5162'" \
               "alias ll='eza -l'" > "${h}/.zshrc"
chmod 0640 "${h}/.zshrc"
inode="$(stat -c %i "${h}/.zshrc")"
mode="$(stat -c %a "${h}/.zshrc")"
run_zshrc "$h"
grep -qxF "ZSH_AUTOSUGGEST_HIGHLIGHT_STYLE='fg=#4a5162'" "${h}/.zshrc" \
    && ok "the upper-case colour is rewritten" || bad "the upper-case colour is rewritten"
grep -qxF "alias ll='eza -l'" "${h}/.zshrc" \
    && ok "the user's own lines survive" || bad "the user's own lines survive"
[ "$(stat -c %i "${h}/.zshrc")" = "$inode" ] \
    && ok "the file keeps its inode" || bad "the file keeps its inode"
[ "$(stat -c %a "${h}/.zshrc")" = "$mode" ] \
    && ok "the file keeps its mode" || bad "the file keeps its mode"
[ -z "$(find "$h" -maxdepth 1 -name '.zshrc.rime.*')" ] \
    && ok "no temporary file is left behind" || bad "no temporary file is left behind"
run_zshrc "$h"
[ "$(grep -c ZSH_AUTOSUGGEST_HIGHLIGHT_STYLE "${h}/.zshrc")" = 1 ] \
    && ok "re-running changes nothing" || bad "re-running changes nothing"

h="${WORK}/zsh-custom"; mkdir -p "$h"
printf '%s\n' "ZSH_AUTOSUGGEST_HIGHLIGHT_STYLE='fg=#123456'" > "${h}/.zshrc"
cp "${h}/.zshrc" "${WORK}/zsh-custom.orig"
run_zshrc "$h"
cmp -s "${h}/.zshrc" "${WORK}/zsh-custom.orig" \
    && ok "a colour the user chose is left alone" || bad "a colour the user chose is left alone"

h="${WORK}/zsh-none"; mkdir -p "$h"
run_zshrc "$h"
[ ! -e "${h}/.zshrc" ] \
    && ok "no ~/.zshrc is invented" || bad "no ~/.zshrc is invented"

section "zsh greeting hooks in an inherited ~/.zshrc"
# A home carried to another system keeps the seeding system's absolute paths;
# the block repoints them only where they do not exist and this system's do.
# The block's paths are redirected at throwaway directories: OLD_APEX and
# OLD_RIME stand for the spellings homes were seeded with, HERE for this system.
extract '# Point an inherited ~\/.zshrc' "${WORK}/hooks-block.sh" ZSHRC_HOOKS_HERE
OLD_APEX="${WORK}/old-apex/shell"; OLD_RIME="${WORK}/old-rime/shell"; HERE="${WORK}/here/shell"
mkdir -p "$HERE"; : > "${HERE}/greeting.sh"; : > "${HERE}/agent.sh"
sed -i -e "s|^ZSHRC_HOOKS_HERE=.*|ZSHRC_HOOKS_HERE=\"${HERE}\"|" \
       -e "s|\"/u\"\"sr/share/rime/shell\" \"/u\"\"sr/share/apex/shell\"|\"${OLD_RIME}\" \"${OLD_APEX}\"|" \
       "${WORK}/hooks-block.sh"
grep -qF "\"${OLD_RIME}\" \"${OLD_APEX}\"" "${WORK}/hooks-block.sh" \
    || { printf 'could not redirect the on-disk spellings in the extracted block\n' >&2; exit 1; }
run_hooks() { HOME="$1" bash -c 'set -euo pipefail; log() { :; }; source "$1"' -- "${WORK}/hooks-block.sh"; }
seeded_lines() {
    printf '%s\n' '# user header' \
        "[[ -r $1/agent.sh ]] && source $1/agent.sh" \
        "[[ -r $1/greeting.sh ]] && source $1/greeting.sh" \
        "alias ll='eza -l'"
}

h="${WORK}/hooks-apex"; mkdir -p "$h"
seeded_lines "$OLD_APEX" > "${h}/.zshrc"
chmod 0640 "${h}/.zshrc"
inode="$(stat -c %i "${h}/.zshrc")"
run_hooks "$h"
grep -qxF "[[ -r ${HERE}/greeting.sh ]] && source ${HERE}/greeting.sh" "${h}/.zshrc" \
    && ok "an APEX-era greeting line sources this system's greeting" \
    || bad "an APEX-era greeting line sources this system's greeting"
grep -qxF "[[ -r ${HERE}/agent.sh ]] && source ${HERE}/agent.sh" "${h}/.zshrc" \
    && ok "the agent hook line is repointed too" || bad "the agent hook line is repointed too"
! pipe_has -F "$OLD_APEX" < "${h}/.zshrc" \
    && ok "no old spelling is left" || bad "no old spelling is left"
grep -qxF "alias ll='eza -l'" "${h}/.zshrc" && grep -qxF '# user header' "${h}/.zshrc" \
    && ok "the user's own lines survive" || bad "the user's own lines survive"
[ "$(stat -c %i "${h}/.zshrc")" = "$inode" ] && [ "$(stat -c %a "${h}/.zshrc")" = 640 ] \
    && ok "the file keeps its inode and mode" || bad "the file keeps its inode and mode"
[ -z "$(find "$h" -maxdepth 1 -name '.zshrc.rime.*')" ] \
    && ok "no temporary file is left behind" || bad "no temporary file is left behind"
seeded_lines "$OLD_APEX" > "${WORK}/hooks-apex.orig"
cmp -s "${h}/.zshrc.pre-hooks.bak" "${WORK}/hooks-apex.orig" \
    && ok "the original is kept as ~/.zshrc.pre-hooks.bak" || bad "the original is kept as ~/.zshrc.pre-hooks.bak"
cp "${h}/.zshrc" "${WORK}/hooks-apex.once"
run_hooks "$h"
cmp -s "${h}/.zshrc" "${WORK}/hooks-apex.once" \
    && ok "re-running changes nothing" || bad "re-running changes nothing"
cmp -s "${h}/.zshrc.pre-hooks.bak" "${WORK}/hooks-apex.orig" \
    && ok "re-running keeps the first backup" || bad "re-running keeps the first backup"

# An edit that lands between the snapshot and the write wins: cmp (the block's
# last look before writing) sees the file changed and nothing is written.
h="${WORK}/hooks-raced"; mkdir -p "$h"
seeded_lines "$OLD_APEX" > "${h}/.zshrc"
HOME="$h" bash -c 'set -euo pipefail; log() { :; }
    cmp() { printf "%s\n" "# edited meanwhile" >> "$HOME/.zshrc"; command cmp "$@"; }
    source "$1"' -- "${WORK}/hooks-block.sh"
{ seeded_lines "$OLD_APEX"; printf '%s\n' "# edited meanwhile"; } > "${WORK}/hooks-raced.want"
cmp -s "${h}/.zshrc" "${WORK}/hooks-raced.want" \
    && ok "an edit made during the rewrite is kept, nothing overwrites it" \
    || bad "an edit made during the rewrite is kept, nothing overwrites it"
[ -z "$(find "$h" -maxdepth 1 -name '.zshrc.rime.*')" ] && [ ! -e "${h}/.zshrc.pre-hooks.bak" ] \
    && ok "a skipped rewrite leaves no temporary file and no backup" \
    || bad "a skipped rewrite leaves no temporary file and no backup"

h="${WORK}/hooks-rime"; mkdir -p "$h"
seeded_lines "$OLD_RIME" > "${h}/.zshrc"
run_hooks "$h"
grep -qxF "[[ -r ${HERE}/greeting.sh ]] && source ${HERE}/greeting.sh" "${h}/.zshrc" \
    && ok "a bootc-Rime greeting line is repointed (the move to NixOS)" \
    || bad "a bootc-Rime greeting line is repointed (the move to NixOS)"

h="${WORK}/hooks-present"; mkdir -p "$h" "$OLD_RIME"
: > "${OLD_RIME}/greeting.sh"; : > "${OLD_RIME}/agent.sh"
seeded_lines "$OLD_RIME" > "${h}/.zshrc"; cp "${h}/.zshrc" "${WORK}/hooks-present.orig"
run_hooks "$h"
cmp -s "${h}/.zshrc" "${WORK}/hooks-present.orig" \
    && ok "a path that exists on this system is left alone" \
    || bad "a path that exists on this system is left alone"
rm -rf "${WORK}/old-rime"

h="${WORK}/hooks-nohere"; mkdir -p "$h"
seeded_lines "$OLD_APEX" > "${h}/.zshrc"; cp "${h}/.zshrc" "${WORK}/hooks-nohere.orig"
mv "$HERE" "${HERE}.away"
run_hooks "$h"
mv "${HERE}.away" "$HERE"
cmp -s "${h}/.zshrc" "${WORK}/hooks-nohere.orig" \
    && ok "nothing is repointed at a greeting this system lacks" \
    || bad "nothing is repointed at a greeting this system lacks"

h="${WORK}/hooks-none"; mkdir -p "$h"
run_hooks "$h"
[ ! -e "${h}/.zshrc" ] && ok "no ~/.zshrc is invented" || bad "no ~/.zshrc is invented"

# ─────────────────────────────────────────────────────────────────────────────
#  labwc config seeding
#
#  labwc has no IPC, so everything the compositor does for the shell is declared
#  in these files up front. A seeding bug is therefore not a cosmetic problem: it
#  is the difference between a working session and a bare grey screen with no way
#  to discover why. And because the files belong to the user afterwards, the
#  interesting property is again that re-running leaves their edits alone.
# ─────────────────────────────────────────────────────────────────────────────
extract '# ── 6b\. labwc config' "${WORK}/labwc-block.sh" 'rime-shell-autostart'

# The Hyprland rule migration, extracted so the assertion below drives the real
# sed rather than a copy of it that can drift.
sed -n '/^# Hyprland 0\.54+ removed syntax/,/^done$/p' "$SRC" > "${WORK}/hypr-mig-block.sh"
grep -q 'suppress_event maximize' "${WORK}/hypr-mig-block.sh" \
    || { printf 'could not extract the Hyprland migration block\n' >&2; exit 1; }

# The block hardcodes the INSTALLED template directory, which does not exist in a
# checkout. Redirect that single path at the repo copies so the real logic runs
# against the real templates. (That the install path itself exists is asserted at
# image build time in Containerfile.base, which is where it belongs.)
TMPL="${ROOT}/files/desktop/labwc"
sed -i "s|LABWC_TMPL_DIR=/usr/share/rime/labwc|LABWC_TMPL_DIR=${TMPL}|" "${WORK}/labwc-block.sh"
grep -q "LABWC_TMPL_DIR=${TMPL}" "${WORK}/labwc-block.sh" \
    || { printf 'could not redirect LABWC_TMPL_DIR in the extracted block\n' >&2; exit 1; }
run_labwc() {
    # Note the two different $1s: the outer one is this function's argument (the
    # throwaway HOME), the inner one is the bash -c script's first positional
    # argument (the extracted block). They do not collide because they are in
    # different scopes.
    HOME="$1" bash -c '
        set -euo pipefail
        log() { :; }
        KB_LAYOUT=us
        KB_VARIANT=
        # The real script derives this from VARIANT_ID before reaching the
        # labwc block (chartreuse on Daily, gold on Gaming). The block only
        # consumes it, so the harness supplies the Daily value.
        RIME_ACCENT="#D9F99D"
        render_hypr_tmpl() {
            sed -e "s|@HOME@|${HOME}|g" \
                -e "s|@KB_LAYOUT@|${KB_LAYOUT}|g" \
                -e "s|@KB_VARIANT@|${KB_VARIANT}|g" "$1"
        }
        # `--` is $0, so the block path is $1. LABWC_TMPL_DIR is set by the
        # block itself, redirected at extraction time.
        source "$1"
    ' -- "${WORK}/labwc-block.sh"
}

section "labwc config seeding"

if ! command -v labwc >/dev/null 2>&1 && [ ! -x /usr/bin/labwc ]; then
    printf 'SKIP  labwc not installed; seeding block is guarded on it\n'
else
    h="${WORK}/labwc-fresh"; mkdir -p "$h"
    run_labwc "$h"
    for f in rc.xml menu.xml autostart environment; do
        [ -s "${h}/.config/labwc/${f}" ] \
            && ok "seeded ${f}" || bad "seeded ${f}"
    done
    grep -q 'rime-shell-autostart' "${h}/.config/labwc/autostart" \
        && ok "autostart starts Rime Shell" || bad "autostart starts Rime Shell"
    # The keybinds must not hardcode the shell's install path: `rime shell`
    # exists so a renamed IPC target is fixed once in the CLI rather than in
    # every seeded config on every machine.
    grep -q 'command="rime shell' "${h}/.config/labwc/rc.xml" \
        && ok "keybinds go through rime shell" || bad "keybinds go through rime shell"
    ! grep -q 'command="qs -p' "${h}/.config/labwc/rc.xml" \
        && ok "no raw qs invocation in keybinds" || bad "no raw qs invocation in keybinds"
    grep -q '<layout>icon:iconify,max,close</layout>' "${h}/.config/labwc/rc.xml" \
        && grep -q '<maximizedDecoration>titlebar</maximizedDecoration>' "${h}/.config/labwc/rc.xml" \
        && ok "native window controls remain available" \
        || bad "native window controls remain available"
    # A session that cannot be detected by the shell is a session with a bar that
    # thinks it is on an unknown compositor.
    grep -q '^XDG_CURRENT_DESKTOP=labwc' "${h}/.config/labwc/environment" \
        && ok "environment identifies the compositor" \
        || bad "environment identifies the compositor"
    # Placeholders must be substituted, not shipped literally.
    ! grep -q '@HOME@\|@KB_LAYOUT@' "${h}/.config/labwc/autostart" "${h}/.config/labwc/environment" \
        && ok "no placeholders survive substitution" || bad "no placeholders survive substitution"
    [ -x "${h}/.config/labwc/autostart" ] \
        && ok "autostart is executable" || bad "autostart is executable"

    # Idempotence: a second login must not duplicate the autostart block.
    run_labwc "$h"
    [ "$(grep -c 'rime-shell-autostart' "${h}/.config/labwc/autostart")" = 1 ] \
        && ok "re-running does not duplicate autostarts" \
        || bad "re-running does not duplicate autostarts"

    # A user's own edits must survive.
    h="${WORK}/labwc-edited"; mkdir -p "${h}/.config/labwc"
    printf '%s\n' '# my own config' > "${h}/.config/labwc/rc.xml"
    cp "${h}/.config/labwc/rc.xml" "${WORK}/labwc-rc.orig"
    run_labwc "$h"
    cmp -s "${h}/.config/labwc/rc.xml" "${WORK}/labwc-rc.orig" \
        && ok "a hand-written rc.xml is left alone" || bad "a hand-written rc.xml is left alone"

    # An autostart predating Rime Shell gets repaired rather than replaced.
    h="${WORK}/labwc-legacy"; mkdir -p "${h}/.config/labwc"
    printf '%s\n' '# pre-existing' 'xterm &' > "${h}/.config/labwc/autostart"
    run_labwc "$h"
    grep -q 'rime-shell-autostart' "${h}/.config/labwc/autostart" \
        && ok "a legacy autostart gains the shell" || bad "a legacy autostart gains the shell"
    grep -qxF 'xterm &' "${h}/.config/labwc/autostart" \
        && ok "the user's own autostart lines survive" || bad "the user's own autostart lines survive"
    grep -qxF '[ -x /usr/libexec/rime-session-activate ] && /usr/libexec/rime-session-activate &' \
        "${h}/.config/labwc/autostart" \
        && ok "a legacy autostart gains rime-session-activate" \
        || bad "a legacy autostart gains rime-session-activate"

    # graphical-session.target (xdg-desktop-portal requires it): a fresh seed
    # carries the call once, and a second login does not add another.
    h="${WORK}/labwc-fresh"
    [ "$(grep -c 'rime-session-activate' "${h}/.config/labwc/autostart")" = 1 ] \
        && ok "a fresh autostart calls rime-session-activate once" \
        || bad "a fresh autostart calls rime-session-activate once" \
               "$(grep -c 'rime-session-activate' "${h}/.config/labwc/autostart")"

    # An autostart seeded BEFORE the helper existed (it already starts the
    # Shell, so the Shell repair above leaves it alone) still gains the call,
    # keeps every line it had, and gains it only once.
    h="${WORK}/labwc-preportal"; mkdir -p "${h}/.config/labwc"
    printf '%s\n' '# seeded by an older Rime' 'awww-daemon &' '/usr/libexec/rime-shell-autostart &' 'my-own-thing &' \
        > "${h}/.config/labwc/autostart"
    cp "${h}/.config/labwc/autostart" "${WORK}/labwc-preportal.orig"
    run_labwc "$h"
    grep -qxF '[ -x /usr/libexec/rime-session-activate ] && /usr/libexec/rime-session-activate &' \
        "${h}/.config/labwc/autostart" \
        && ok "a pre-portal autostart gains rime-session-activate" \
        || bad "a pre-portal autostart gains rime-session-activate"
    head -n "$(wc -l < "${WORK}/labwc-preportal.orig")" "${h}/.config/labwc/autostart" \
        | cmp -s - "${WORK}/labwc-preportal.orig" \
        && ok "a pre-portal autostart keeps every line it had, in order" \
        || bad "a pre-portal autostart keeps every line it had, in order"
    run_labwc "$h"
    [ "$(grep -c 'rime-session-activate' "${h}/.config/labwc/autostart")" = 1 ] \
        && ok "a second login does not add rime-session-activate again" \
        || bad "a second login does not add rime-session-activate again"

    # A user who commented the call out keeps it commented out.
    h="${WORK}/labwc-optout"; mkdir -p "${h}/.config/labwc"
    printf '%s\n' '/usr/libexec/rime-shell-autostart &' '# /usr/libexec/rime-session-activate &' \
        > "${h}/.config/labwc/autostart"
    cp "${h}/.config/labwc/autostart" "${WORK}/labwc-optout.orig"
    run_labwc "$h"
    cmp -s "${h}/.config/labwc/autostart" "${WORK}/labwc-optout.orig" \
        && ok "a commented-out rime-session-activate is not added back" \
        || bad "a commented-out rime-session-activate is not added back"

fi

section "labwc autostart PATH on NixOS"
# NixOS: the PATH line its template seeded until 2026-12 had no rime-apps
# profile, so an app `rime install` put there was not found from labwc.
# Rime's exact earlier line becomes the template's current one; a line the
# user changed stays. The template here is a NixOS-shaped copy (the repo's
# is the bootc one, which nix/modules/desktop.nix rewrites at build time).
ntmpl="${WORK}/labwc-nixos-tmpl"; cp -r "${TMPL}" "$ntmpl"
sed -i 's|^PATH=.*$|PATH="@HOME@/.local/bin:/run/wrappers/bin:$HOME/.nix-profile/bin:/nix/var/nix/profiles/rime-apps/bin:/run/current-system/sw/bin"|' \
    "${ntmpl}/autostart"
sed "s|LABWC_TMPL_DIR=${TMPL}\$|LABWC_TMPL_DIR=${ntmpl}|" "${WORK}/labwc-block.sh" > "${WORK}/labwc-block-nixos.sh"
grep -q "LABWC_TMPL_DIR=${ntmpl}" "${WORK}/labwc-block-nixos.sh" \
    || { printf 'could not point the labwc block at the NixOS template\n' >&2; exit 1; }
# As run_labwc, with the NixOS-shaped template (or the block given as $2), and
# a stub labwc on PATH: the block is guarded on labwc being installed, and
# this half needs no compositor, so it runs on every runner.
mkdir -p "${WORK}/stub-labwc"
printf '#!/bin/sh\nexit 0\n' > "${WORK}/stub-labwc/labwc"; chmod 0755 "${WORK}/stub-labwc/labwc"
run_labwc_nixos() {
    PATH="${WORK}/stub-labwc:${PATH}" HOME="$1" bash -c '
        set -euo pipefail; log() { printf "%s\n" "$*" >> "${HOME}/firstrun.log"; }
        KB_LAYOUT=us; KB_VARIANT=; RIME_ACCENT="#91C2DC"
        render_hypr_tmpl() { sed -e "s|@HOME@|${HOME}|g" -e "s|@KB_LAYOUT@|${KB_LAYOUT}|g" -e "s|@KB_VARIANT@|${KB_VARIANT}|g" "$1"; }
        source "$1"' -- "${2:-${WORK}/labwc-block-nixos.sh}"
}
h="${WORK}/labwc-nixos-old"; mkdir -p "${h}/.config/labwc"
old_line="PATH=\"${h}/.local/bin:/run/wrappers/bin:${h}/.nix-profile/bin:/etc/profiles/per-user/\${USER}/bin:/nix/var/nix/profiles/default/bin:/run/current-system/sw/bin\""
new_line="PATH=\"${h}/.local/bin:/run/wrappers/bin:\$HOME/.nix-profile/bin:/nix/var/nix/profiles/rime-apps/bin:/run/current-system/sw/bin\""
printf '%s\n' '# seeded by Rime on NixOS' "$old_line" 'export PATH' 'awww-daemon &' \
    '/run/current-system/sw/libexec/rime-shell-autostart &' \
    '[ -x /usr/libexec/rime-session-activate ] && /usr/libexec/rime-session-activate &' 'my-own-thing &' \
    > "${h}/.config/labwc/autostart"
chmod 0755 "${h}/.config/labwc/autostart"
cp -p "${h}/.config/labwc/autostart" "${WORK}/labwc-nixos-old.orig"
sed "s|^PATH=.*\$|${new_line}|" "${h}/.config/labwc/autostart" > "${WORK}/labwc-nixos-old.want"
run_labwc_nixos "$h"
cmp -s "${h}/.config/labwc/autostart" "${WORK}/labwc-nixos-old.want" \
    && ok "Rime's earlier NixOS PATH line becomes the template's, every other line as it was" \
    || bad "Rime's earlier NixOS PATH line becomes the template's, every other line as it was" \
           "$(diff "${WORK}/labwc-nixos-old.want" "${h}/.config/labwc/autostart")"
[ -x "${h}/.config/labwc/autostart" ] && ok "the repaired autostart is still executable" \
    || bad "the repaired autostart is still executable"
cmp -s "${h}/.config/labwc/autostart.pre-session-path" "${WORK}/labwc-nixos-old.orig" \
    && ok "the file as it was is kept beside it as autostart.pre-session-path" \
    || bad "the file as it was is kept beside it as autostart.pre-session-path"
run_labwc_nixos "$h"
cmp -s "${h}/.config/labwc/autostart" "${WORK}/labwc-nixos-old.want" \
    && ok "a second login changes nothing" || bad "a second login changes nothing"
h="${WORK}/labwc-nixos-edited"; mkdir -p "${h}/.config/labwc"
printf '%s\n' "PATH=\"${h}/.local/bin:/opt/mine/bin:/run/current-system/sw/bin\"" 'export PATH' \
    '/run/current-system/sw/libexec/rime-shell-autostart &' \
    '[ -x /usr/libexec/rime-session-activate ] && /usr/libexec/rime-session-activate &' \
    > "${h}/.config/labwc/autostart"
cp "${h}/.config/labwc/autostart" "${WORK}/labwc-nixos-edited.orig"
run_labwc_nixos "$h"
cmp -s "${h}/.config/labwc/autostart" "${WORK}/labwc-nixos-edited.orig" \
    && ok "a PATH line the user wrote is left alone" || bad "a PATH line the user wrote is left alone"
# Mutant: the same block without the repair leaves the earlier line, so the
# first check above can fail.
sed 's|^        if \[ -f "\${LABWC_DIR}/autostart" \] && \[ -n "\${_labwc_new_path}" \] \\$|        if false \\|' \
    "${WORK}/labwc-block-nixos.sh" > "${WORK}/labwc-block-nopath.sh"
if cmp -s "${WORK}/labwc-block-nixos.sh" "${WORK}/labwc-block-nopath.sh"; then
    bad "the no-repair mutant applied (the line moved; update the sed)"
else
    h="${WORK}/labwc-nixos-mutant"; mkdir -p "${h}/.config/labwc"
    old_line="PATH=\"${h}/.local/bin:/run/wrappers/bin:${h}/.nix-profile/bin:/etc/profiles/per-user/\${USER}/bin:/nix/var/nix/profiles/default/bin:/run/current-system/sw/bin\""
    printf '%s\n' "$old_line" '/run/current-system/sw/libexec/rime-shell-autostart &' \
        '[ -x /usr/libexec/rime-session-activate ] && /usr/libexec/rime-session-activate &' \
        > "${h}/.config/labwc/autostart"
    run_labwc_nixos "$h" "${WORK}/labwc-block-nopath.sh"
    grep -qxF -- "$old_line" "${h}/.config/labwc/autostart" \
        && ok "without the repair the earlier PATH line stays (the check can fail)" \
        || bad "without the repair the earlier PATH line stays (the check can fail)"
fi

# A symbolic link (a dotfiles checkout, stow) stays a link and its target keeps
# its bytes, whether the link is the file or the labwc directory; the backup is
# made once and never overwritten. Each check has a mutant that can fail it.
# old_autostart FILE HOME: an autostart carrying Rime's earlier line for HOME.
old_autostart() {
    printf '%s\n' '# seeded by Rime on NixOS' \
        "PATH=\"$2/.local/bin:/run/wrappers/bin:$2/.nix-profile/bin:/etc/profiles/per-user/\${USER}/bin:/nix/var/nix/profiles/default/bin:/run/current-system/sw/bin\"" \
        'export PATH' '/run/current-system/sw/libexec/rime-shell-autostart &' \
        '[ -x /usr/libexec/rime-session-activate ] && /usr/libexec/rime-session-activate &' \
        'my-own-thing &' > "$1"
    chmod 0755 "$1"
}
# mutate SRC OUT FROM TO: SRC with its one line FROM replaced by TO, as OUT.
mutate() {
    FROM="$3" TO="$4" awk '$0 == ENVIRON["FROM"] { print ENVIRON["TO"]; n++; next } { print }
        END { exit n == 1 ? 0 : 3 }' "$1" > "$2" \
        || bad "mutant $(basename "$2") applied (the line moved; update the test)"
}
# link_file_home / link_dir_home / link_cfg_home NAME [BLOCK]: ${WORK}/NAME as
# a home whose labwc autostart (or labwc directory, or ~/.config) is a link
# into ${WORK}/NAME-dotfiles, with the block run once in it.
link_file_home() {
    local h="${WORK}/$1" d="${WORK}/$1-dotfiles"
    mkdir -p "${h}/.config/labwc" "$d"
    old_autostart "${d}/autostart" "$h"; cp -p "${d}/autostart" "${d}/autostart.orig"
    ln -s "${d}/autostart" "${h}/.config/labwc/autostart"
    run_labwc_nixos "$h" "${2:-${WORK}/labwc-block-nixos.sh}"
}
link_cfg_home() {
    local h="${WORK}/$1" d="${WORK}/$1-dotfiles/config"
    mkdir -p "$h" "${d}/labwc"
    old_autostart "${d}/labwc/autostart" "$h"; cp -p "${d}/labwc/autostart" "${WORK}/$1.orig"
    ln -s "$d" "${h}/.config"
    run_labwc_nixos "$h" "${2:-${WORK}/labwc-block-nixos.sh}"
}
link_dir_home() {
    local h="${WORK}/$1" d="${WORK}/$1-dotfiles/labwc"
    mkdir -p "${h}/.config" "$d"
    old_autostart "${d}/autostart" "$h"; cp -p "${d}/autostart" "${WORK}/$1.orig"
    ln -s "$d" "${h}/.config/labwc"
    run_labwc_nixos "$h" "${2:-${WORK}/labwc-block-nixos.sh}"
}

link_file_home labwc-link-file
h="${WORK}/labwc-link-file"; d="${h}-dotfiles"
[ -L "${h}/.config/labwc/autostart" ] && cmp -s "${d}/autostart" "${d}/autostart.orig" \
    && ok "a linked autostart stays a link and its target keeps its bytes" \
    || bad "a linked autostart stays a link and its target keeps its bytes"
[ ! -e "${h}/.config/labwc/autostart.pre-session-path" ] && [ ! -e "${d}/autostart.pre-session-path" ] \
    && ok "a linked autostart gets no backup (nothing was changed)" \
    || bad "a linked autostart gets no backup (nothing was changed)"
grep -q 'autostart is a symbolic link, so .* was left alone' "${h}/firstrun.log" 2>/dev/null \
    && ok "the log says a linked autostart was left alone because it is a link" \
    || bad "the log says a linked autostart was left alone because it is a link" "$(cat "${h}/firstrun.log" 2>&1)"
mutate "${WORK}/labwc-block-nixos.sh" "${WORK}/labwc-block-nofilelink.sh" \
    '            elif [ -L "${LABWC_DIR}/autostart" ]; then' '            elif false; then'
link_file_home labwc-link-file-mutant "${WORK}/labwc-block-nofilelink.sh"
[ ! -L "${WORK}/labwc-link-file-mutant/.config/labwc/autostart" ] \
    && ok "without the file-link check the link becomes a regular file (the check can fail)" \
    || bad "without the file-link check the link becomes a regular file (the check can fail)"

link_dir_home labwc-link-dir
h="${WORK}/labwc-link-dir"; d="${h}-dotfiles/labwc"
[ -L "${h}/.config/labwc" ] && cmp -s "${d}/autostart" "${WORK}/labwc-link-dir.orig" \
    && [ ! -e "${d}/autostart.pre-session-path" ] \
    && ok "an autostart in a linked labwc directory keeps its bytes, and no backup is made" \
    || bad "an autostart in a linked labwc directory keeps its bytes, and no backup is made"
grep -q 'labwc is a symbolic link, so .* was left alone' "${h}/firstrun.log" 2>/dev/null \
    && ok "the log says a linked labwc directory was left alone because it is a link" \
    || bad "the log says a linked labwc directory was left alone because it is a link" "$(cat "${h}/firstrun.log" 2>&1)"
mutate "${WORK}/labwc-block-nixos.sh" "${WORK}/labwc-block-nodirlink.sh" \
    '            elif [ -L "${LABWC_DIR%/}" ]; then' '            elif false; then'
link_dir_home labwc-link-dir-mutant "${WORK}/labwc-block-nodirlink.sh"
cmp -s "${WORK}/labwc-link-dir-mutant-dotfiles/labwc/autostart" "${WORK}/labwc-link-dir-mutant.orig" \
    && bad "without the directory-link check the file in the linked directory is rewritten (the check can fail)" \
    || ok "without the directory-link check the file in the linked directory is rewritten (the check can fail)"
# The same with a trailing slash on the directory: `[ -L dir/ ]` follows the
# link, which is what the %/ in the check is for.
mutate "${WORK}/labwc-block-nixos.sh" "${WORK}/labwc-block-slash.sh" \
    '    LABWC_DIR="${HOME}/.config/labwc"' '    LABWC_DIR="${HOME}/.config/labwc/"'
link_dir_home labwc-link-slash "${WORK}/labwc-block-slash.sh"
cmp -s "${WORK}/labwc-link-slash-dotfiles/labwc/autostart" "${WORK}/labwc-link-slash.orig" \
    && ok "a linked labwc directory named with a trailing slash is left alone too" \
    || bad "a linked labwc directory named with a trailing slash is left alone too"
mutate "${WORK}/labwc-block-slash.sh" "${WORK}/labwc-block-slash-nostrip.sh" \
    '            elif [ -L "${LABWC_DIR%/}" ]; then' '            elif [ -L "${LABWC_DIR}" ]; then'
link_dir_home labwc-link-slash-mutant "${WORK}/labwc-block-slash-nostrip.sh"
cmp -s "${WORK}/labwc-link-slash-mutant-dotfiles/labwc/autostart" "${WORK}/labwc-link-slash-mutant.orig" \
    && bad "without the %/ a trailing slash defeats the directory-link check (the check can fail)" \
    || ok "without the %/ a trailing slash defeats the directory-link check (the check can fail)"

link_cfg_home labwc-link-cfg
h="${WORK}/labwc-link-cfg"; d="${h}-dotfiles/config/labwc"
[ -L "${h}/.config" ] && cmp -s "${d}/autostart" "${WORK}/labwc-link-cfg.orig" \
    && [ ! -e "${d}/autostart.pre-session-path" ] \
    && ok "an autostart under a linked ~/.config keeps its bytes, and no backup is made" \
    || bad "an autostart under a linked ~/.config keeps its bytes, and no backup is made"
grep -q 'config directory .* is a symbolic link, so .* was left alone' "${h}/firstrun.log" 2>/dev/null \
    && ok "the log says a linked ~/.config was left alone because it is a link" \
    || bad "the log says a linked ~/.config was left alone because it is a link" "$(cat "${h}/firstrun.log" 2>&1)"
mutate "${WORK}/labwc-block-nixos.sh" "${WORK}/labwc-block-nocfglink.sh" \
    '            if [ -L "${_labwc_cfg}" ]; then' '            if false; then'
link_cfg_home labwc-link-cfg-mutant "${WORK}/labwc-block-nocfglink.sh"
d="${WORK}/labwc-link-cfg-mutant-dotfiles/config/labwc"
! cmp -s "${d}/autostart" "${WORK}/labwc-link-cfg-mutant.orig" && [ -e "${d}/autostart.pre-session-path" ] \
    && ok "without the ~/.config check the checkout's autostart is rewritten and a backup left in it (the check can fail)" \
    || bad "without the ~/.config check the checkout's autostart is rewritten and a backup left in it (the check can fail)"

# A backup already there is kept, and the PATH line is still replaced.
h="${WORK}/labwc-nixos-bak"; mkdir -p "${h}/.config/labwc"
old_autostart "${h}/.config/labwc/autostart" "$h"
printf 'an earlier backup\n' > "${h}/.config/labwc/autostart.pre-session-path"
run_labwc_nixos "$h"
[ "$(cat "${h}/.config/labwc/autostart.pre-session-path")" = 'an earlier backup' ] \
    && ok "an existing autostart.pre-session-path is not overwritten" \
    || bad "an existing autostart.pre-session-path is not overwritten"
grep -q 'rime-apps/bin' "${h}/.config/labwc/autostart" \
    && ok "with an existing backup the PATH line is still replaced" \
    || bad "with an existing backup the PATH line is still replaced"
grep -q 'the file as it was was not saved: .*autostart.pre-session-path already exists' "${h}/firstrun.log" 2>/dev/null \
    && ! grep -q 'the file as it was is ' "${h}/firstrun.log" \
    && ok "the log says the file was not saved when a backup already exists" \
    || bad "the log says the file was not saved when a backup already exists" "$(cat "${h}/firstrun.log" 2>&1)"
grep -q 'the file as it was is .*autostart.pre-session-path' "${WORK}/labwc-nixos-old/firstrun.log" 2>/dev/null \
    && ok "the log names the backup when one was made" \
    || bad "the log names the backup when one was made"
mutate "${WORK}/labwc-block-nixos.sh" "${WORK}/labwc-block-bakclobber.sh" \
    '                    && if [ -e "${_labwc_bak}" ] || [ -L "${_labwc_bak}" ]; then' \
    '                    && if false; then'
h="${WORK}/labwc-nixos-bak-mutant"; mkdir -p "${h}/.config/labwc"
old_autostart "${h}/.config/labwc/autostart" "$h"
printf 'an earlier backup\n' > "${h}/.config/labwc/autostart.pre-session-path"
run_labwc_nixos "$h" "${WORK}/labwc-block-bakclobber.sh"
[ "$(cat "${h}/.config/labwc/autostart.pre-session-path")" != 'an earlier backup' ] \
    && ok "without the existence check the earlier backup is overwritten (the check can fail)" \
    || bad "without the existence check the earlier backup is overwritten (the check can fail)"
mutate "${WORK}/labwc-block-nixos.sh" "${WORK}/labwc-block-nobak.sh" \
    '                           cp -p -- "${LABWC_DIR}/autostart" "${_labwc_bak}" \' \
    '                           : \'
h="${WORK}/labwc-nixos-nobak-mutant"; mkdir -p "${h}/.config/labwc"
old_autostart "${h}/.config/labwc/autostart" "$h"
run_labwc_nixos "$h" "${WORK}/labwc-block-nobak.sh"
[ ! -e "${h}/.config/labwc/autostart.pre-session-path" ] && grep -q 'rime-apps/bin' "${h}/.config/labwc/autostart" \
    && ok "without the copy the file is replaced with no backup (the check can fail)" \
    || bad "without the copy the file is replaced with no backup (the check can fail)"

# The shipped XML must be well-formed: labwc has no --verify-config, and a
# malformed rc.xml makes it fall back to defaults SILENTLY — a session that
# starts with no keybinds and no shell.
section "labwc shipped config validity"
if command -v xmllint >/dev/null 2>&1; then
    xmllint --noout "${TMPL}/rc.xml" 2>/dev/null \
        && ok "rc.xml is well-formed XML" || bad "rc.xml is well-formed XML"
    xmllint --noout "${TMPL}/menu.xml" 2>/dev/null \
        && ok "menu.xml is well-formed XML" || bad "menu.xml is well-formed XML"
else
    printf 'SKIP  xmllint unavailable\n'
fi

# ── the developer's own session must be untouched ────────────────────────────
# Counted before the labwc block below, compared after. A nested compositor
# creates a new wayland-N socket in $XDG_RUNTIME_DIR, so this is a direct
# measurement of the thing that went wrong rather than a proxy for it.
_socks_before=$(find "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" -maxdepth 1 \
                     -name 'wayland-*' -type s 2>/dev/null | wc -l)

# labwc itself is the only authority on whether an action name and its arguments
# are valid; xmllint cannot know that `Focus direction=...` is not a thing.
if command -v labwc >/dev/null 2>&1; then
    d="${WORK}/labwc-parse"; mkdir -p "$d"
    cp "${TMPL}/rc.xml" "${TMPL}/menu.xml" "$d/"
    sed -e 's|@KB_LAYOUT@|us|g' -e 's|@KB_VARIANT@||g' "${TMPL}/environment" > "${d}/environment"
    # Grep for CONFIG diagnostics specifically, not any error: config parsing
    # happens before the backend comes up and is the only thing under test.
    #
    # WLR_BACKENDS=headless, and WAYLAND_DISPLAY and DISPLAY removed, and that
    # is not tidiness — it is a bug fix. The previous version unset only
    # HYPRLAND_INSTANCE_SIGNATURE and reasoned that labwc "will fail to open a
    # backend here (no seat in CI)". True in CI; false on a developer's
    # machine, where there IS a seat and a live session, so labwc succeeded and
    # opened a NESTED COMPOSITOR WINDOW on whatever workspace the developer was
    # using — for six seconds, once per run of this file. It interrupted real
    # work.
    #
    # "Safe because CI has no display" is the mirror image of "works on my
    # machine", and it is the more dangerous of the two: the failure lands on a
    # person rather than on a build.
    parse_out="$(timeout 6 env -u HYPRLAND_INSTANCE_SIGNATURE \
                     -u WAYLAND_DISPLAY -u DISPLAY \
                     WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1 \
                     labwc -C "$d" 2>&1 \
                 | grep -iE 'invalid argument for action|invalid action|unexpected element' \
                 || true)"
    if [ -z "$parse_out" ]; then
        ok "labwc parses rc.xml with no errors"
    else
        printf '%s\n' "$parse_out" | head -5
        bad "labwc parses rc.xml with no errors"
    fi
else
    printf 'SKIP  labwc unavailable; cannot validate action names\n'
fi

# The assertion that keeps the fix above from being undone. If a future change
# lets labwc attach to the developer's session again, this fails here instead
# of putting a window on someone's workspace mid-task.
_socks_after=$(find "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" -maxdepth 1 \
                    -name 'wayland-*' -type s 2>/dev/null | wc -l)
if [ "$_socks_before" = "$_socks_after" ]; then
    ok "no compositor was started on the session running the tests"
else
    bad "no compositor was started on the session running the tests"
fi

# ─────────────────────────────────────────────────────────────────────────────
#  labwc window chrome
#
#  themerc-override is the first-boot default; matugen overwrites this exact
#  path from the live palette once the user changes wallpaper. labwc IGNORES an
#  unrecognised theme key in silence, so a typo here does not fail a session, it
#  just quietly leaves that element on the built-in grey — which is exactly the
#  Openbox-fallback look the Floating pass exists to remove. Hence a key-name
#  check rather than a parse check.
# ─────────────────────────────────────────────────────────────────────────────
# ─────────────────────────────────────────────────────────────────────────────
#  labwc input settings
#
#  labwc ignores an unrecognised element in SILENCE — no warning, no error, the
#  session starts fine and the setting simply does not exist. That is how
#  `<tapToClick>yes</tapToClick>` shipped: not a labwc element (it is `<tap>`),
#  so the line did nothing, and it looked correct because tap-to-click is on by
#  default anyway.
#
#  So the check is against the NAMES labwc actually implements, taken from the
#  package's own exhaustive reference rather than from memory.
# ─────────────────────────────────────────────────────────────────────────────
# ─────────────────────────────────────────────────────────────────────────────
#  Hyprland window-rule migration
#
#  The migration and the shipped template must agree, because they configure the
#  same compositor. They did not, twice, in opposite directions: the template was
#  once "corrected" to Hyprland 0.51.1 syntax after checking the PUBLISHED core
#  image, which was stale — Containerfile.core builds 0.56.2, where only the
#  `match:` forms parse.
#
#  So this asserts the migration's OUTPUT equals what the template ships. That is
#  the invariant; which syntax is currently right is the Containerfile's
#  `Hyprland --verify-config` assertion to decide.
# ─────────────────────────────────────────────────────────────────────────────
section "Hyprland rule migration agrees with the template"

HYPR_TMPL="${ROOT}/files/desktop/hypr/hyprland.lua"
HYPR_MODULES="${ROOT}/files/desktop/hypr/rime"
if [ ! -f "$HYPR_TMPL" ]; then
    bad "the Hyprland template is present"
else
    mig="${WORK}/mig.conf"
    # The pre-0.54 spellings an upgrading user would still have on disk.
    {
        printf 'windowrule = suppressevent maximize, class:.*\n'
        printf 'windowrule = nofocus, class:^$, title:^$, xwayland:1, floating:1, fullscreen:0, pinned:0\n'
    } > "$mig"

    # Run the real block against it, not a copy of the sed.
    # HYPR_LEGACY_CONF, not HYPR_CONF: since P0-025 the seeded config is
    # hyprland.lua and HYPR_CONF names it, while this block is precisely the one
    # that still has to reach a leftover hyprlang hyprland.conf — it runs before
    # rime-hypr-migrate converts it.
    HOME="${WORK}/mighome" bash -c '
        set -euo pipefail
        log() { :; }
        KB_LAYOUT=us; KB_VARIANT=; RIME_ACCENT="#D9F99D"
        render_hypr_tmpl() { cat "$1"; }
        HYPR_LEGACY_CONF="$2"
        mkdir -p "$(dirname "$2")"
        source "$1"
    ' -- "${WORK}/hypr-mig-block.sh" "$mig" >/dev/null 2>&1 || true

    for want in 'suppress_event maximize, match:class' 'no_focus on'; do
        grep -qF "$want" "$mig" \
            && ok "migration produces: ${want}" || bad "migration produces: ${want}"
    done
    # And the shipped tree expresses the same two rules. It cannot ship the same
    # SPELLING any more — the rules are hl.window_rule calls in rime/rules.lua
    # since P0-025 — so the invariant is checked semantically: both rules are
    # present, and the pre-0.54 spellings the sed above removes are absent from
    # the tree the sed can no longer reach.
    for want in 'suppress_event = "maximize"' 'no_focus = true'; do
        grep -qF "$want" "${HYPR_MODULES}/rules.lua" \
            && ok "the shipped rules module expresses: ${want}" \
            || bad "the shipped rules module expresses: ${want}"
    done
    grep -qE 'suppressevent|nofocus,' "${HYPR_MODULES}/rules.lua" \
        && bad "the shipped rules module carries no pre-0.54 spelling" \
        || ok "the shipped rules module carries no pre-0.54 spelling"
    # Nothing may still carry the pre-0.54 spelling after migrating.
    grep -qE 'suppressevent|nofocus,' "$mig" \
        && bad "no pre-0.54 spelling survives migration" \
        || ok "no pre-0.54 spelling survives migration"

    # The togglesplit rewrite, every login: once, not once per login. It used
    # to match its own output and grow a `layoutmsg, ` per login (180 of them,
    # measured on a real config). A grown line is collapsed back.
    run_mig() {
        HOME="${WORK}/mighome" bash -c '
            set -euo pipefail
            log() { :; }
            HYPR_LEGACY_CONF="$2"
            source "$1"
        ' -- "${WORK}/hypr-mig-block.sh" "$1" >/dev/null 2>&1 || true
    }
    ts="${WORK}/togglesplit.conf"
    printf 'bind = $mainMod, J, togglesplit\nbind = SUPER, K, layoutmsg, layoutmsg, layoutmsg, togglesplit\n' > "$ts"
    run_mig "$ts"; run_mig "$ts"; run_mig "$ts"
    [ "$(grep -c 'layoutmsg, togglesplit$' "$ts")" = 2 ] && ! grep -q 'layoutmsg, layoutmsg' "$ts" \
        && ok "the togglesplit rewrite happens once, however many logins run it" \
        || bad "the togglesplit rewrite happens once, however many logins run it ($(tr '\n' '|' < "$ts"))"
    # The shell's migration leaves the old fragment name as a symlink.
    mkdir -p "${WORK}/tslink"
    printf 'bind = SUPER, J, togglesplit\n' > "${WORK}/tslink/RimeShellKeybinds.conf"
    ln -s RimeShellKeybinds.conf "${WORK}/tslink/ApexShellKeybinds.conf"
    run_mig "${WORK}/tslink/ApexShellKeybinds.conf"
    [ -L "${WORK}/tslink/ApexShellKeybinds.conf" ] \
        && grep -q 'layoutmsg, togglesplit' "${WORK}/tslink/RimeShellKeybinds.conf" \
        && ok "a symlinked fragment is migrated through the link, which stays a link" \
        || bad "a symlinked fragment is migrated through the link, which stays a link"
fi

# ─────────────────────────────────────────────────────────────────────────────
#  Every generated module the template requires must be SAFE TO BE MISSING.
#
#  This section used to assert the opposite, because hyprlang needed it:
#  Hyprland treats a `source =` with no matching file as a FATAL config error
#  and refuses the ENTIRE config, so on boot #1 — before the shell and the
#  settings generators have written anything — every sourced file had to be
#  pre-created or the user got no keybinds and no window rules at all.
#
#  Lua removed the need and replaced it with a sharper failure. An uncaught
#  `require` of a missing module does not just fail: it aborts the config AND
#  skips every hl.* call below it. hyprland.lua's loader therefore asks
#  package.searchpath first and treats absent as "not generated yet".
#
#  So the invariant is now the reverse one, and it is checked the only way that
#  proves anything: build the seeded tree with the generated modules genuinely
#  absent and hand it to the Hyprland in this image.
# ─────────────────────────────────────────────────────────────────────────────
section "a generated module that does not exist yet is survivable"

if [ ! -f "$HYPR_TMPL" ]; then
    bad "the Hyprland template is present"
else
    # The loader has to look before it leaps. Asserted separately from the parse
    # below because a template that dropped the guard would still parse here —
    # the modules are absent, so a bare require would abort, but a template that
    # required nothing at all would pass a parse check while doing nothing.
    grep -q 'package.searchpath' "$HYPR_TMPL" \
        && ok "the loader checks package.searchpath before requiring" \
        || bad "the loader checks package.searchpath before requiring"

    # Every generated module is named, and none of them is shipped.
    for gen in monitors input shell-keybinds user-overrides; do
        if grep -q "^rime(\"${gen}\")" "$HYPR_TMPL"; then
            ok "the template requires the generated module: ${gen}"
        else
            bad "the template requires the generated module: ${gen}"
        fi
        [ -e "${HYPR_MODULES}/${gen}.lua" ] \
            && bad "${gen}.lua is generated, so the image must not ship one" \
            || ok "${gen}.lua is generated, so the image must not ship one"
    done

    if ! command -v Hyprland >/dev/null 2>&1; then
        skip "Hyprland is not installed; cannot parse the seeded tree"
    else
        CH="${WORK}/cfghome"
        mkdir -p "${CH}/rime"
        sed -e 's|@KB_LAYOUT@|us|g' -e 's|@KB_VARIANT@||g' "$HYPR_TMPL" > "${CH}/hyprland.lua"
        for f in "${HYPR_MODULES}"/*.lua; do
            sed -e 's|@KB_LAYOUT@|us|g' -e 's|@KB_VARIANT@||g' "$f" \
                > "${CH}/rime/$(basename "$f")"
        done
        rt="$(mktemp -d)"; chmod 0700 "$rt"
        out="$(XDG_RUNTIME_DIR="$rt" timeout 60 env -u WAYLAND_DISPLAY \
                 -u HYPRLAND_INSTANCE_SIGNATURE Hyprland --i-am-really-stupid \
                 --verify-config --config "${CH}/hyprland.lua" 2>&1 || true)"
        rm -rf "$rt"
        case "$out" in
            *"config ok"*) ok "the seeded tree parses with every generated module absent" ;;
            *) bad "the seeded tree parses with every generated module absent: ${out##*Config parsing result:}" ;;
        esac

        # ...and a module that is present but BROKEN must not take the rest with
        # it. This is the half that pays for the loader's pcall: the defaults
        # are already applied by the time a bad generated file is reached, so a
        # settings page writing one wrong line costs that page, not the desktop.
        printf 'this is not lua(((\n' > "${CH}/rime/monitors.lua"
        rt="$(mktemp -d)"; chmod 0700 "$rt"
        out="$(XDG_RUNTIME_DIR="$rt" timeout 60 env -u WAYLAND_DISPLAY \
                 -u HYPRLAND_INSTANCE_SIGNATURE Hyprland --i-am-really-stupid \
                 --verify-config --config "${CH}/hyprland.lua" 2>&1 || true)"
        rm -rf "$rt"
        case "$out" in
            *"config ok"*) bad "a broken generated module is REPORTED, not swallowed" ;;
            *monitors*)    ok "a broken generated module is reported by name" ;;
            *)             bad "a broken generated module is reported by name: ${out##*Config parsing result:}" ;;
        esac
    fi
fi

section "labwc input settings"

# labwc ships rc.xml.all as its complete annotated reference. Preferring it over
# a hardcoded list means the check tracks the installed labwc rather than
# whatever was true when this test was written.
LABWC_REF=""
for cand in /usr/share/doc/labwc/rc.xml.all /usr/share/doc/labwc-*/rc.xml.all; do
    [ -f "$cand" ] && { LABWC_REF="$cand"; break; }
done

if [ -z "$LABWC_REF" ]; then
    printf 'SKIP  labwc rc.xml.all unavailable; cannot check libinput element names\n'
else
    ok "labwc's own element reference is available"

    # Every element name labwc documents inside <libinput>, commented or not.
    sed -n '/<libinput>/,/<\/libinput>/p' "$LABWC_REF" \
        | grep -oE '<[a-zA-Z]+>' | tr -d '<>' | sort -u > "${WORK}/labwc-input-known"

    # Every element name the shipped config actually uses.
    sed -n '/<libinput>/,/<\/libinput>/p' "${TMPL}/rc.xml" \
        | grep -vE '^\s*<!--' \
        | grep -oE '<[a-zA-Z]+>' | tr -d '<>' | sort -u > "${WORK}/labwc-input-used"

    unknown=""
    while IFS= read -r el; do
        case "$el" in libinput|device) continue ;; esac
        grep -qxF "$el" "${WORK}/labwc-input-known" || unknown="${unknown} ${el}"
    done < "${WORK}/labwc-input-used"

    if [ -z "$unknown" ]; then
        ok "every <libinput> element is one labwc implements"
    else
        printf '  not implemented by labwc:%s\n' "$unknown"
        printf '  (labwc ignores these silently, so the setting does nothing)\n'
        bad "every <libinput> element is one labwc implements"
    fi

    # The specific regression, named, so it cannot come back quietly.
    #
    # Non-comment lines only: the comment above the block explains what went
    # wrong and therefore contains the string "<tapToClick>". Grepping the whole
    # file made the documentation trip the check on the fixed config.
    live_libinput() {
        sed -n '/<libinput>/,/<\/libinput>/p' "${TMPL}/rc.xml" | grep -vE '^\s*<!--|^\s*[a-zA-Z]'
    }
    live_libinput | pipe_has '<tapToClick>' \
        && bad "tap-to-click uses labwc's own element name" \
        || ok "tap-to-click uses labwc's own element name"
    live_libinput | pipe_has '<tap>yes</tap>' \
        && ok "tap-to-click is enabled with <tap>" \
        || bad "tap-to-click is enabled with <tap>"
fi

section "labwc window chrome"
THEMERC="${TMPL}/themerc-override"
if [ ! -f "$THEMERC" ]; then
    bad "themerc-override is shipped"
else
    ok "themerc-override is shipped"

    # The accent placeholder must be present in the template and gone after
    # seeding: an unsubstituted @ACCENT@ is not a colour, and labwc drops the
    # line, leaving the active border on the default.
    grep -q '@ACCENT@' "$THEMERC" \
        && ok "themerc-override carries the @ACCENT@ placeholder" \
        || bad "themerc-override carries the @ACCENT@ placeholder"

    # The seeding half only has an answer where the block actually ran. The
    # seeding block is guarded on labwc being installed, so on a runner without
    # it there is no seeded file to inspect and asserting one would be checking
    # the guard, not the behaviour.
    if ! command -v labwc >/dev/null 2>&1 && [ ! -x /usr/bin/labwc ]; then
        printf 'SKIP  labwc not installed; nothing was seeded to inspect\n'
    elif [ -f "${h}/.config/labwc/themerc-override" ]; then
        ok "themerc-override is seeded into the user config"
        grep -q '@ACCENT@' "${h}/.config/labwc/themerc-override" \
            && bad "seeded themerc-override has no unsubstituted placeholder" \
            || ok "seeded themerc-override has no unsubstituted placeholder"
        grep -qE '^window\.active\.border\.color: #[0-9A-Fa-f]{6}$' \
             "${h}/.config/labwc/themerc-override" \
            && ok "the seeded accent is a real hex colour" \
            || bad "the seeded accent is a real hex colour"
    else
        bad "themerc-override is seeded into the user config"
    fi

    # Every key must be one labwc actually knows. The man page is the only
    # authority; without it this is unverifiable and skipping is honest.
    if man 5 labwc-theme >/dev/null 2>&1; then
        man 5 labwc-theme 2>/dev/null | col -b \
            | grep -oE "^ {3,7}[a-z][a-z0-9.*-]+" | tr -d ' ' | sort -u \
            > "${WORK}/labwc-theme-keys"
        unknown=""
        while IFS= read -r key; do
            grep -qxF "$key" "${WORK}/labwc-theme-keys" || unknown="${unknown} ${key}"
        done <<EOF
$(grep -vE '^\s*#|^\s*$' "$THEMERC" | sed 's/:.*//' | tr -d ' ' | sort -u)
EOF
        if [ -z "$unknown" ]; then
            ok "every themerc-override key is one labwc documents"
        else
            printf '  unknown keys:%s\n' "$unknown"
            bad "every themerc-override key is one labwc documents"
        fi
    else
        printf 'SKIP  labwc-theme(5) unavailable; cannot validate theme key names\n'
    fi

    # Geometry has to stay in step with rc.xml: labwc derives titlebar height
    # from the font, so the 36-40 px target only holds for this pairing.
    grep -q '<name>Noto Sans</name>' "${TMPL}/rc.xml" \
        && ok "rc.xml uses a proportional face for window chrome" \
        || bad "rc.xml uses a proportional face for window chrome"
    grep -qE '<cornerRadius>1[0-2]</cornerRadius>' "${TMPL}/rc.xml" \
        && ok "rc.xml sets a 10-12 px corner radius" \
        || bad "rc.xml sets a 10-12 px corner radius"
    grep -qE '^window\.titlebar\.padding\.height: 11$' "$THEMERC" \
        && ok "titlebar padding matches the 36-40 px target" \
        || bad "titlebar padding matches the 36-40 px target"
    # Both dimensions, and the hover radius that has to be half of them for the
    # highlight to be a circle. An `(width|height)` alternation here would pass
    # with one of the two wrong.
    if grep -qE '^window\.button\.width: 30$' "$THEMERC" \
       && grep -qE '^window\.button\.height: 30$' "$THEMERC" \
       && grep -qE '^window\.button\.hover\.bg\.corner-radius: 15$' "$THEMERC"; then
        ok "window buttons are 30x30 with a circular hover"
    else
        bad "window buttons are 30x30 with a circular hover"
    fi
fi

# ─────────────────────────────────────────────────────────────────────────────
#  labwc keybinds vs the shell's own defaults
#
#  Maintained by hand (labwc has no IPC to push bindings over and no include
#  mechanism), so they can drift silently. Only runnable where a shell tree is
#  available; the image build runs the same script against the vendored copy.
# ─────────────────────────────────────────────────────────────────────────────
section "labwc keybinds match the shell defaults"
CHECK="${ROOT}/files/scripts/check-labwc-keybinds"
SHELL_TREE=""
# The CHECKOUT first, then the installed copy. The image build calls the checker
# with an explicit /usr/share/rime-shell path (Containerfile.base), so this
# ordering only affects a local run — and there, the vendored copy on the machine
# is whatever the last image shipped, which lags the tree being tested. Checking
# a change against a stale source of truth fails for a reason that has nothing
# to do with the change.
for cand in "${ROOT}/../rime-shell" /usr/share/rime-shell; do
    [ -f "${cand}/src/services/config_tab/KeybindService.qml" ] && { SHELL_TREE="$cand"; break; }
done

if [ -z "$SHELL_TREE" ]; then
    printf 'SKIP  no rime-shell tree available to compare against\n'
elif ! command -v python3 >/dev/null 2>&1; then
    printf 'SKIP  python3 unavailable\n'
else
    if python3 "$CHECK" "$SHELL_TREE" "${TMPL}/rc.xml" >/dev/null 2>&1; then
        ok "every shell popup bind matches KeybindService"
    else
        # `| head -12` here used to END THE SUITE. This file is `set -euo
        # pipefail`; the checker prints 13 lines, head took 12 and closed the
        # pipe, python died of SIGPIPE, pipefail surfaced 141 and errexit
        # exited — before `bad` ran, before the summary, and before every
        # section below this one. So a genuine mismatch reported as a crash
        # with no verdict, and any assertion added after this point silently
        # never ran. `awk` reads its input to the end, so there is no early
        # close and no SIGPIPE; `|| true` is for the checker's own non-zero
        # exit, which is the thing being reported rather than an error.
        python3 "$CHECK" "$SHELL_TREE" "${TMPL}/rc.xml" 2>&1 | awk 'NR <= 12' || true
        bad "every shell popup bind matches KeybindService"
    fi
fi

# ─────────────────────────────────────────────────────────────────────────────
#  niri: the stock waybar spawn
#
#  MEASURED ON KATANA 2026-09-19 (evidence §5.4): the niri session ran waybar
#  AND quickshell. niri's upstream default-config.kdl — which is what lands in
#  ~/.config/niri/config.kdl whether niri writes it or this script copies it —
#  carries `spawn-at-startup "waybar"` at line 271, and this script only ever
#  APPENDED to that file, so every niri user got two bars.
#
#  The block edits a file that belongs to the user, so the properties that
#  matter are the ones the labwc section above cares about too: it changes one
#  line and only that line, it is idempotent, it leaves a config the user
#  edited alone, and it never leaves niri with something niri refuses.
# ─────────────────────────────────────────────────────────────────────────────
section "niri: one bar, not two"

sed -n '/^    NIRI_BIN=/,/^    fi$/p' "$SRC" > "${WORK}/niri-bar-block.sh"
grep -q 'NIRI_STOCK_WAYBAR' "${WORK}/niri-bar-block.sh" \
    || { printf 'could not extract the niri waybar block\n' >&2; exit 1; }

NIRI_BIN_T="$(command -v niri 2>/dev/null || echo /usr/bin/niri)"
run_niri_bar() {  # <config path>
    NIRI_CONF="$1" bash -c '
        set -uo pipefail
        log() { :; }
        source "$1"
    ' -- "${WORK}/niri-bar-block.sh"
}

# The real upstream default, not a hand-typed excerpt: a two-line paraphrase
# would pass a test that the actual file fails.
UPSTREAM=""
for cand in /usr/share/doc/niri/default-config.kdl /usr/share/niri/default-config.kdl; do
    [ -f "$cand" ] && { UPSTREAM="$cand"; break; }
done

if [ ! -x "$NIRI_BIN_T" ]; then
    skip "niri is not installed; the waybar block is not exercised"
elif [ -z "$UPSTREAM" ]; then
    skip "niri's default-config.kdl is not on this machine; nothing to transform"
else
    c="${WORK}/niri-stock.kdl"
    cp "$UPSTREAM" "$c"
    before_lines="$(wc -l < "$c")"
    # Proves the fixture really is the broken shape. Without it every
    # assertion below could be measuring a file that never had the line.
    grep -qxF 'spawn-at-startup "waybar"' "$c" \
        && ok "the upstream default really does start waybar" \
        || bad "the upstream default really does start waybar"
    line="$(grep -nxF 'spawn-at-startup "waybar"' "$c" | cut -d: -f1)"

    run_niri_bar "$c"

    if grep -qxF 'spawn-at-startup "waybar"' "$c"; then
        bad "the stock waybar spawn is disabled"
    else
        ok "the stock waybar spawn is disabled"
    fi
    [ "$(wc -l < "$c")" = "$before_lines" ] \
        && ok "the file has exactly as many lines as before" \
        || bad "the file has exactly as many lines as before"
    # The whole file, minus the one line, byte for byte. A substitution
    # anywhere else could not survive this.
    a="$(sed "${line}d" "$UPSTREAM" | sha256sum)"
    b="$(sed "${line}d" "$c" | sha256sum)"
    [ "$a" = "$b" ] \
        && ok "not one other byte of the user's config changed" \
        || bad "not one other byte of the user's config changed"
    "$NIRI_BIN_T" validate --config "$c" >/dev/null 2>&1 \
        && ok "niri still accepts the config" \
        || bad "niri still accepts the config" \
               "$("$NIRI_BIN_T" validate --config "$c" 2>&1 | head -5)"
    [ -f "${c}.pre-rime-bar.bak" ] \
        && ok "a backup of the original is kept beside it" \
        || bad "a backup of the original is kept beside it"
    [ -z "$(find "${WORK}" -maxdepth 1 -name 'niri-stock.kdl.rimenew.*')" ] \
        && ok "no temporary file is left behind" \
        || bad "no temporary file is left behind"

    # Idempotence: a per-login unit runs this every single login.
    sum_once="$(sha256sum < "$c")"
    run_niri_bar "$c"
    run_niri_bar "$c"
    [ "$(sha256sum < "$c")" = "$sum_once" ] \
        && ok "running it again changes nothing" \
        || bad "running it again changes nothing"

    # A user who edited that line meant it. Only upstream's exact spelling at
    # column 0 is touched.
    c2="${WORK}/niri-user.kdl"
    sed 's|^spawn-at-startup "waybar"$|spawn-at-startup "waybar" // I want this|' \
        "$UPSTREAM" > "$c2"
    cp "$c2" "${WORK}/niri-user.orig"
    run_niri_bar "$c2"
    cmp -s "$c2" "${WORK}/niri-user.orig" \
        && ok "a waybar line the user edited is left alone" \
        || bad "a waybar line the user edited is left alone"

    # A config that is already broken is not this block's to make worse.
    c3="${WORK}/niri-broken.kdl"
    { cat "$UPSTREAM"; printf 'this-is-not-a-niri-node {\n'; } > "$c3"
    cp "$c3" "${WORK}/niri-broken.orig"
    run_niri_bar "$c3"
    cmp -s "$c3" "${WORK}/niri-broken.orig" \
        && ok "a config niri already rejects is not edited" \
        || bad "a config niri already rejects is not edited"

    # And a config that never had the line is not invented into one.
    c4="${WORK}/niri-nobar.kdl"
    grep -vxF 'spawn-at-startup "waybar"' "$UPSTREAM" > "$c4"
    cp "$c4" "${WORK}/niri-nobar.orig"
    run_niri_bar "$c4"
    cmp -s "$c4" "${WORK}/niri-nobar.orig" \
        && ok "a config with no stock waybar spawn is untouched" \
        || bad "a config with no stock waybar spawn is untouched"
fi

section "the seeded keyboard layout is one xkbcommon can build"
# The block from XKB_CONF= to the `us` fallback, run with a fake xkbcli that
# knows `de` (variant nodeadkeys) and nothing else, and an xorg.conf.d snippet
# under WORK instead of /etc.
KB="${WORK}/kb-block.sh"
sed -n '/^XKB_CONF=/,/^\[ -n "\${KB_LAYOUT}" \] || KB_LAYOUT="us"$/p' "$SRC" \
    | sed "s|^XKB_CONF=.*|XKB_CONF=\"\${KB_TEST_CONF}\"|" > "$KB"
grep -q 'xkb_compiles' "$KB" || { printf 'could not extract the keyboard block\n' >&2; exit 1; }
KBBIN="${WORK}/kb-bin"; mkdir -p "$KBBIN"
cat > "${KBBIN}/xkbcli" <<'SH'
#!/bin/sh
case " $* " in
    *" --layout de --variant nodeadkeys "*) exit 0 ;;
    *" --variant "*) exit 1 ;;
    *" --layout de "*) exit 0 ;;
esac
exit 1
SH
chmod +x "${KBBIN}/xkbcli"
kb_seed() {  # $1 layout, $2 variant -> prints "layout|variant"
    printf 'Section "InputClass"\n  Option "XkbLayout" "%s"\n  Option "XkbVariant" "%s"\nEndSection\n' \
        "$1" "$2" > "${WORK}/00-keyboard.conf"
    KB_TEST_CONF="${WORK}/00-keyboard.conf" PATH="${KBBIN}:$PATH" bash -c \
        'log() { :; }; set -euo pipefail; . "$1"; printf "%s|%s" "$KB_LAYOUT" "$KB_VARIANT"' _ "$KB"
}
[ "$(kb_seed de nodeadkeys)" = "de|nodeadkeys" ] \
    && ok "a layout + variant xkbcommon builds is seeded as is" \
    || bad "a layout + variant xkbcommon builds is seeded as is ($(kb_seed de nodeadkeys))"
[ "$(kb_seed de bogus)" = "de|" ] \
    && ok "a variant that does not fit is dropped, the layout kept" \
    || bad "a variant that does not fit is dropped, the layout kept ($(kb_seed de bogus))"
[ "$(kb_seed xx '')" = "us|" ] \
    && ok "a layout xkbcommon cannot build falls back to us" \
    || bad "a layout xkbcommon cannot build falls back to us ($(kb_seed xx ''))"

section "hypridle.conf: a kept copy must lock this session"
# The managed-copy block, cut from the shipped script with the helpers defined
# inside it, and run against throwaway HOMEs and shell trees. The paths in the
# fixtures live under the work directory, so whether this machine has a
# /usr/share/rime-shell (or an old alias) changes nothing.
IB="${WORK}/hypridle-block.sh"
sed -n '/^# ── hypridle: the IMAGE copy is authoritative/,/^fi$/p' "$SRC" > "$IB"
grep -q 'hypridle_replace_unreachable "' "$IB" && grep -q '^lock_cmd_reaches_shell() {$' "$IB" \
    || { printf 'could not extract the hypridle block\n' >&2; exit 1; }
I="${WORK}/idle"; mkdir -p "$I"
LIVE_REL=".local/share/apex-shell-live"   # rime-rename: keep — where an old copy of the shell sat in a home

# The shell's hypridle.conf: "dim" = the Shell that dims through its own IPC,
# "old" = the brightnessctl pair it replaced. @S@ is the shell's directory.
idle_image() {  # $1 dim|old
    printf '%s\n' '# rime-shell idle daemon config (hypridle).' \
        'general {' \
        '    lock_cmd = qs -c @S@ ipc call lockscreen lock' \
        '    before_sleep_cmd = loginctl lock-session' \
        '    after_sleep_cmd = @S@/src/scripts/DpmsControl.sh on' \
        '}' 'listener {' '    timeout = 300'
    if [ "$1" = dim ]; then
        printf '%s\n' '    on-timeout = qs -c @S@ ipc call idle dim' \
                      '    on-resume = qs -c @S@ ipc call idle wake'
    else
        printf '%s\n' '    on-timeout = brightnessctl -s set 10%' '    on-resume = brightnessctl -r'
    fi
    printf '%s\n' '}' 'listener {' '    timeout = 330' '    on-timeout = loginctl lock-session' '}' \
        'listener {' '    timeout = 360' \
        '    on-timeout = @S@/src/scripts/DpmsControl.sh off; qs -c @S@ ipc call idle screenOff' \
        '    on-resume = @S@/src/scripts/DpmsControl.sh on; qs -c @S@ ipc call idle wake' '}' \
        'listener {' '    timeout = 900' '    on-timeout = loginctl suspend' '}'
}
mk_shell() {  # $1 directory, $2 dim|old
    mkdir -p "$1/src/config" "$1/src/scripts"
    echo 'ShellRoot {}' > "$1/shell.qml"
    printf '#!/bin/sh\n' > "$1/src/scripts/DpmsControl.sh"
    idle_image "$2" | sed "s#@S@#$1#g" > "$1/src/config/hypridle.conf"
}
# The copy a machine moved from the bootc edition kept: an older image's
# managed copy plus the rename's chain, with an old copy of the shell first.
# $1 = home, $2 = where that image kept the shell, $3 = the renamed shell path.
legacy_idle() {
    printf '%s\n' '# MANAGED COPY of the old shell'"'"'s hypridle.conf' \
        'general {' \
        "    lock_cmd = qs -p $1/$LIVE_REL ipc call lockscreen lock || qs -c $2 ipc call lockscreen lock || qs -c $3 ipc call lockscreen lock" \
        '    before_sleep_cmd = loginctl lock-session' \
        '    inhibit_sleep = 3' \
        "    after_sleep_cmd = $2/src/scripts/DpmsControl.sh on" \
        '}' 'listener {' '    timeout = 300' \
        '    on-timeout = brightnessctl -s set 10%' '    on-resume = brightnessctl -r' '}' \
        'listener {' '    timeout = 330' '    on-timeout = loginctl lock-session' '}' \
        'listener {' '    timeout = 360' \
        "    on-timeout = $2/src/scripts/DpmsControl.sh off" \
        "    on-resume = $2/src/scripts/DpmsControl.sh on" '}' \
        'listener {' '    timeout = 900' '    on-timeout = loginctl suspend' '}'
}  # rime-rename: keep — the function writes the pre-rename names a real copy holds
# One login's run of the block: stdout to <home>.out, stderr to <home>.err.
# EXTRA_PATH puts stubs first.
run_idle() {  # $1 home, $2 shell dir, [$3 block]
    env -u XDG_STATE_HOME -u RIME_SHELL_DIR -u APEX_SHELL_DIR \
        HOME="$1" SRC_DIR="$2" PATH="${EXTRA_PATH:+${EXTRA_PATH}:}$PATH" \
        bash -c 'set -euo pipefail; log() { printf "[rime-shell-firstrun] %s\n" "$*"; }; source "$1"' \
        -- "${3:-$IB}" > "$1.out" 2> "$1.err"
}
saves() { find "$1/.config/hypr" -maxdepth 1 -name 'hypridle.conf.rime-saved-*' | sort; }
nsaves() { saves "$1" | grep -c . || true; }
stamp_of() { tr -d '[:space:]' 2>/dev/null < "$1/.local/state/rime/hypridle.conf.sha256"; }
sum_of() { sha256sum "$1" | cut -d' ' -f1; }

S="${I}/sys/share/rime-shell"; mk_shell "$S" dim
OLD="${I}/sys/share/apex-shell"    # rime-rename: keep — the old image's path, absent here
OLDR="${I}/usr/share/rime-shell"   # the bootc path, absent on the other edition

# (a) the moved machine's copy, with the old shell copy still in the home: it
#     has a shell.qml and no shell runs from it.
for stale in with without; do
    h="${I}/home-a-${stale}"; mkdir -p "$h/.config/hypr"
    if [ "$stale" = with ]; then
        mkdir -p "$h/.local/share/apex-shell-live"   # rime-rename: keep
        echo 'ShellRoot {}' > "$h/.local/share/apex-shell-live/shell.qml"   # rime-rename: keep
    fi
    legacy_idle "$h" "$OLD" "$OLDR" > "$h/.config/hypr/hypridle.conf"
    cp -p "$h/.config/hypr/hypridle.conf" "${I}/orig-a-${stale}"
    run_idle "$h" "$S"
    sv="$(saves "$h")"
    if cmp -s "$h/.config/hypr/hypridle.conf" "$S/src/config/hypridle.conf" \
       && [ "$(nsaves "$h")" = 1 ] && cmp -s "$sv" "${I}/orig-a-${stale}" \
       && [ "$(stamp_of "$h")" = "$(sum_of "$S/src/config/hypridle.conf")" ] \
       && pipe_has -F "could not lock this session (its lock_cmd names $h/.local/share/apex-shell-live $OLD $OLDR, not $S): saved it as $sv" "$h.out"; then  # rime-rename: keep
        ok "an old copy that cannot lock is saved and replaced (old shell copy ${stale} in the home)"
    else
        bad "an old copy that cannot lock is saved and replaced (old shell copy ${stale} in the home): saves=$(nsaves "$h") out=$(cat "$h.out")"
    fi
    [ ! -s "$h.err" ] && ok "…and nothing on stderr (${stale})" || bad "…and nothing on stderr (${stale}): $(cat "$h.err")"
    run_idle "$h" "$S"
    if [ "$(nsaves "$h")" = 1 ] && cmp -s "$h/.config/hypr/hypridle.conf" "$S/src/config/hypridle.conf" \
       && [ ! -s "$h.out" ] && [ ! -s "$h.err" ]; then
        ok "…and the next login does nothing (${stale})"
    else
        bad "…and the next login does nothing (${stale}): saves=$(nsaves "$h") out=$(cat "$h.out") err=$(cat "$h.err")"
    fi
done

# (a1) after a replace, two more logins: still exactly one save.
h="${I}/home-a1"; mkdir -p "$h/.config/hypr"
legacy_idle "$h" "$OLD" "$OLDR" > "$h/.config/hypr/hypridle.conf"
run_idle "$h" "$S"; run_idle "$h" "$S"; run_idle "$h" "$S"
if [ "$(nsaves "$h")" = 1 ] && cmp -s "$h/.config/hypr/hypridle.conf" "$S/src/config/hypridle.conf"; then
    ok "a replace happens once: three logins, exactly one save"
else
    bad "a replace happens once: three logins, $(nsaves "$h") saves"
fi

# (a4) an image copy that cannot lock this session either (its lock_cmd names
#      another path): the user's file is not replaced by it, on any login.
S_BAD="${I}/sys-bad/share/rime-shell"; mk_shell "$S_BAD" dim
sed -i "s#^\(    lock_cmd = qs -c \)[^ ]*#\1${I}/elsewhere/rime-shell#" "$S_BAD/src/config/hypridle.conf"
h="${I}/home-a4"; mkdir -p "$h/.config/hypr"
legacy_idle "$h" "$OLD" "$OLDR" > "$h/.config/hypr/hypridle.conf"
cp -p "$h/.config/hypr/hypridle.conf" "${I}/orig-a4"
run_idle "$h" "$S_BAD"
first_ok=0
if cmp -s "$h/.config/hypr/hypridle.conf" "${I}/orig-a4" && [ "$(nsaves "$h")" = 0 ] \
   && pipe_has -F 'neither your ~/.config/hypr/hypridle.conf nor the image copy' "$h.out" && [ ! -s "$h.err" ]; then
    first_ok=1
fi
run_idle "$h" "$S_BAD"
if [ "$first_ok" = 1 ] && cmp -s "$h/.config/hypr/hypridle.conf" "${I}/orig-a4" && [ "$(nsaves "$h")" = 0 ]; then
    ok "an image copy that cannot lock either is not installed, and no save is made, on two logins"
else
    bad "an image copy that cannot lock either is not installed: saves=$(nsaves "$h") out=$(cat "$h.out")"
fi

# (a2) a save never overwrites an earlier one, even in the same second.
DBIN="${I}/date-bin"; mkdir -p "$DBIN"
printf '#!/bin/sh\necho 20261214-101010\n' > "$DBIN/date"; chmod +x "$DBIN/date"
h="${I}/home-a2"; mkdir -p "$h/.config/hypr"
legacy_idle "$h" "$OLD" "$OLDR" > "$h/.config/hypr/hypridle.conf"
cp -p "$h/.config/hypr/hypridle.conf" "${I}/orig-a2"
echo 'an earlier save' > "$h/.config/hypr/hypridle.conf.rime-saved-20261214-101010"
EXTRA_PATH="$DBIN" run_idle "$h" "$S"
if [ "$(cat "$h/.config/hypr/hypridle.conf.rime-saved-20261214-101010")" = 'an earlier save' ] \
   && cmp -s "$h/.config/hypr/hypridle.conf.rime-saved-20261214-101010-1" "${I}/orig-a2" \
   && cmp -s "$h/.config/hypr/hypridle.conf" "$S/src/config/hypridle.conf"; then
    ok "a second save in the same second gets its own name; the earlier one is untouched"
else
    bad "a second save in the same second gets its own name: $(saves "$h" | tr '\n' ' ')"
fi

# (a3) when the save fails, the file is not replaced.
CBIN="${I}/cp-bin"; mkdir -p "$CBIN"
cat > "$CBIN/cp" <<'SH'
#!/bin/sh
for a in "$@"; do case "$a" in *rime-saved-*) echo "cp: cannot create '$a'" >&2; exit 1 ;; esac; done
PATH="${PATH#*:}" exec cp "$@"
SH
chmod +x "$CBIN/cp"
h="${I}/home-a3"; mkdir -p "$h/.config/hypr"
legacy_idle "$h" "$OLD" "$OLDR" > "$h/.config/hypr/hypridle.conf"
cp -p "$h/.config/hypr/hypridle.conf" "${I}/orig-a3"
EXTRA_PATH="$CBIN" run_idle "$h" "$S"
if cmp -s "$h/.config/hypr/hypridle.conf" "${I}/orig-a3" && [ -z "$(stamp_of "$h")" ] \
   && pipe_has -F 'saving a copy of it to' "$h.out"; then
    ok "a copy that cannot be saved is left in place, and the run says so"
else
    bad "a copy that cannot be saved is left in place: out=$(cat "$h.out")"
fi

# (c) a customised copy that locks this session: kept, and only the old dim
#     pair is rewritten. The user's own listener, odd spacing and a comment
#     quoting the old command all stay.
kept_idle() {  # $1 shell dir
    printf '%s\n' '# my idle config' \
        'general {' "    lock_cmd = qs -c $1 ipc call lockscreen lock" \
        '    before_sleep_cmd = loginctl lock-session' '}' \
        '# on-timeout = brightnessctl -s set 10%   (what the image used to do)' \
        'listener {' '    timeout = 120' '    on-timeout = notify-send "idle soon"' '}' \
        'listener {' '    timeout = 300' \
        '    on-timeout   =  brightnessctl  -s set 10%' '	on-resume = brightnessctl -r  ' '}' \
        'listener {' '    timeout = 600' '    on-timeout = loginctl lock-session' '}'
}
h="${I}/home-c"; mkdir -p "$h/.config/hypr"
kept_idle "$S" > "$h/.config/hypr/hypridle.conf"; cp -p "$h/.config/hypr/hypridle.conf" "${I}/orig-c"
run_idle "$h" "$S"
changed="$(diff "${I}/orig-c" "$h/.config/hypr/hypridle.conf" | grep '^>' || true)"
want="$(printf '%s\n' "> 	on-resume = qs -c $S ipc call idle wake  " ">     on-timeout   =  qs -c $S ipc call idle dim" | sort)"
if [ "$(printf '%s\n' "$changed" | sort)" = "$want" ] \
   && [ "$(wc -l < "$h/.config/hypr/hypridle.conf")" = "$(wc -l < "${I}/orig-c")" ] \
   && cmp -s "$h/.config/hypr/hypridle.conf.pre-idle-dim.bak" "${I}/orig-c" \
   && pipe_has -F 'on-timeout = notify-send "idle soon"' "$h/.config/hypr/hypridle.conf" \
   && pipe_has -F '# on-timeout = brightnessctl -s set 10%   (what the image used to do)' "$h/.config/hypr/hypridle.conf" \
   && [ "$(nsaves "$h")" = 0 ] && [ -z "$(stamp_of "$h")" ] \
   && pipe_has -F 'the idle dim now goes through the shell' "$h.out" \
   && pipe_has -F 'keeping your customised' "$h.out" && [ ! -s "$h.err" ]; then
    ok "a kept copy that locks: only the old dim pair is rewritten, with a backup"
else
    bad "a kept copy that locks: only the old dim pair is rewritten: changed=[$changed] out=$(cat "$h.out") err=$(cat "$h.err")"
fi
cp -p "$h/.config/hypr/hypridle.conf" "${I}/after-c"
run_idle "$h" "$S"
if cmp -s "$h/.config/hypr/hypridle.conf" "${I}/after-c" && ! pipe_has -F 'idle dim' "$h.out" \
   && pipe_has -F 'brightnessctl  -s set 10%' "$h/.config/hypr/hypridle.conf.pre-idle-dim.bak"; then
    ok "…and the next login changes nothing, backup included"
else
    bad "…and the next login changes nothing: out=$(cat "$h.out")"
fi
# The user puts the old pair back by hand: it is repaired again, and the first
# backup (the file before any repair) is the one that stays.
cp "${I}/orig-c" "$h/.config/hypr/hypridle.conf"
printf '# put back by hand\n' >> "$h/.config/hypr/hypridle.conf"
run_idle "$h" "$S"
if cmp -s "$h/.config/hypr/hypridle.conf.pre-idle-dim.bak" "${I}/orig-c" \
   && pipe_has -F 'the idle dim now goes through the shell' "$h.out"; then
    ok "…and a later repair never overwrites the first backup"
else
    bad "…and a later repair never overwrites the first backup: out=$(cat "$h.out")"
fi

# (c-old) the same copy under a shell that still dims with brightnessctl: the
#     image decides, so nothing is rewritten.
S_OLD="${I}/sys-old/share/rime-shell"; mk_shell "$S_OLD" old
h="${I}/home-c-old"; mkdir -p "$h/.config/hypr"
kept_idle "$S_OLD" > "$h/.config/hypr/hypridle.conf"; cp -p "$h/.config/hypr/hypridle.conf" "${I}/orig-c-old"
run_idle "$h" "$S_OLD"
if cmp -s "$h/.config/hypr/hypridle.conf" "${I}/orig-c-old" && [ ! -e "$h/.config/hypr/hypridle.conf.pre-idle-dim.bak" ]; then
    ok "under a shell that does not dim through IPC, the old pair stays"
else
    bad "under a shell that does not dim through IPC, the old pair stays: out=$(cat "$h.out")"
fi

# (c-half) an on-timeout without its on-resume is not half rewritten.
h="${I}/home-c-half"; mkdir -p "$h/.config/hypr"
kept_idle "$S" | grep -v 'on-resume = brightnessctl -r' > "$h/.config/hypr/hypridle.conf"
cp -p "$h/.config/hypr/hypridle.conf" "${I}/orig-c-half"
run_idle "$h" "$S"
if cmp -s "$h/.config/hypr/hypridle.conf" "${I}/orig-c-half" && pipe_has -F 'left the old brightnessctl dim' "$h.out"; then
    ok "an old dim with no matching on-resume is left alone, and the run says so"
else
    bad "an old dim with no matching on-resume is left alone: out=$(cat "$h.out")"
fi

# (c2) command paths under a shell directory that is gone point at this shell.
#     A gone path outside a shell directory, a file this shell does not have
#     and a comment are left as they are.
h="${I}/home-c2"; mkdir -p "$h/.config/hypr"
printf '%s\n' 'general {' "    lock_cmd = qs -c $OLD ipc call lockscreen lock || qs -c $S ipc call lockscreen lock" \
    "    after_sleep_cmd = $OLD/src/scripts/DpmsControl.sh on" '}' \
    "# after_sleep_cmd = $OLD/src/scripts/DpmsControl.sh on" \
    'listener {' '    timeout = 360' \
    "    on-timeout = $OLD/src/scripts/DpmsControl.sh off && ~/$LIVE_REL/src/scripts/DpmsControl.sh off" \
    "    on-resume = $OLD/src/scripts/DpmsControl.sh on" '}' \
    'listener {' '    timeout = 400' "    on-timeout = ${I}/gone/tool.sh; $OLD/src/scripts/Gone.sh" '}' \
    > "$h/.config/hypr/hypridle.conf"   # rime-rename: keep — the old copy's path
cp -p "$h/.config/hypr/hypridle.conf" "${I}/orig-c2"
run_idle "$h" "$S"
want="$(printf '%s\n' 'general {' "    lock_cmd = qs -c $OLD ipc call lockscreen lock || qs -c $S ipc call lockscreen lock" \
    "    after_sleep_cmd = $S/src/scripts/DpmsControl.sh on" '}' \
    "# after_sleep_cmd = $OLD/src/scripts/DpmsControl.sh on" \
    'listener {' '    timeout = 360' \
    "    on-timeout = $S/src/scripts/DpmsControl.sh off && $S/src/scripts/DpmsControl.sh off" \
    "    on-resume = $S/src/scripts/DpmsControl.sh on" '}' \
    'listener {' '    timeout = 400' "    on-timeout = ${I}/gone/tool.sh; $OLD/src/scripts/Gone.sh" '}')"
if [ "$(cat "$h/.config/hypr/hypridle.conf")" = "$want" ] \
   && cmp -s "$h/.config/hypr/hypridle.conf.pre-shell-paths.bak" "${I}/orig-c2" \
   && pipe_has -F '4 command path(s) under a shell directory' "$h.out" && [ ! -s "$h.err" ]; then
    ok "dead command paths under an old shell directory now point at this shell, with a backup"
else
    bad "dead command paths under an old shell directory: $(diff <(printf '%s\n' "$want") "$h/.config/hypr/hypridle.conf") out=$(cat "$h.out")"
fi
run_idle "$h" "$S"
! pipe_has -F 'command path' "$h.out" && ok "…and the next login changes nothing" \
    || bad "…and the next login changes nothing: $(cat "$h.out")"

# (d) a lock_cmd with no quickshell: the user locks with another program, and
#     the file is left exactly as it is, old dim and dead path included.
h="${I}/home-d"; mkdir -p "$h/.config/hypr"
printf '%s\n' 'general {' '    lock_cmd = pidof hyprlock || hyprlock' "    after_sleep_cmd = $OLD/src/scripts/DpmsControl.sh on" '}' \
    'listener {' '    timeout = 300' '    on-timeout = brightnessctl -s set 10%' '    on-resume = brightnessctl -r' '}' \
    > "$h/.config/hypr/hypridle.conf"
cp -p "$h/.config/hypr/hypridle.conf" "${I}/orig-d"
run_idle "$h" "$S"
if cmp -s "$h/.config/hypr/hypridle.conf" "${I}/orig-d" && [ "$(find "$h/.config/hypr" -name 'hypridle.conf?*' | grep -c . || true)" = 0 ] \
   && pipe_has -F 'keeping your customised' "$h.out" && [ ! -s "$h.err" ]; then
    ok "a lock_cmd that calls no quickshell: the file is not touched"
else
    bad "a lock_cmd that calls no quickshell: the file is not touched: out=$(cat "$h.out")"
fi

# (e) the managed copy: refreshed from a changed image, exactly as before.
h="${I}/home-e"; mkdir -p "$h/.config/hypr" "$h/.local/state/rime"
cp "$S_OLD/src/config/hypridle.conf" "$h/.config/hypr/hypridle.conf"
sum_of "$h/.config/hypr/hypridle.conf" > "$h/.local/state/rime/hypridle.conf.sha256"
run_idle "$h" "$S"
if cmp -s "$h/.config/hypr/hypridle.conf" "$S/src/config/hypridle.conf" \
   && [ "$(stamp_of "$h")" = "$(sum_of "$S/src/config/hypridle.conf")" ] \
   && [ "$(cat "$h.out")" = '[rime-shell-firstrun] refreshed ~/.config/hypr/hypridle.conf from the image (you had not modified it)' ] \
   && [ "$(nsaves "$h")" = 0 ]; then
    ok "the managed copy is refreshed from the image"
else
    bad "the managed copy is refreshed from the image: out=$(cat "$h.out")"
fi

# (f) no stamp, nothing to do: no output at all, on either stream.
h="${I}/home-f"; mkdir -p "$h/.config/hypr"
cp "$S/src/config/hypridle.conf" "$h/.config/hypr/hypridle.conf"
run_idle "$h" "$S"
if [ ! -s "$h.err" ] && [ ! -s "$h.out" ] && [ "$(stamp_of "$h")" = "$(sum_of "$S/src/config/hypridle.conf")" ]; then
    ok "a copy with no stamp yet: adopted, and no error output"
else
    bad "a copy with no stamp yet: err=$(cat "$h.err")"
fi

# (g) the NixOS edition: the script as rime-libexec.nix rewrites it (its own FHS
#     table, read out of the package) and the shell's hypridle.conf as
#     rime-shell.nix rewrites it, under a /run/current-system/sw/share path.
NIXPKG="${ROOT}/nix/pkgs/rime-libexec.nix"
python3 - "$NIXPKG" > "${I}/fhs.sed" <<'PY'
import re, sys
text = open(sys.argv[1], encoding="utf-8").read()
block = text[text.index("fhsRules = ["):]
block = block[:block.index("\n  ];")]
for a, b in re.findall(r'^\s*\[ "((?:[^"\\]|\\.)*)" "((?:[^"\\]|\\.)*)" \]', block, re.M):
    print(f"s#{a.replace(chr(92) * 2, chr(92))}#{b}#g")
PY
NIXFR="${I}/rime-shell-firstrun.nix"
sed -f "${I}/fhs.sed" "$SRC" > "$NIXFR"
IBN="${I}/hypridle-block.nix.sh"
sed -n '/^# ── hypridle: the IMAGE copy is authoritative/,/^fi$/p' "$NIXFR" > "$IBN"
if [ "$(grep -c . "${I}/fhs.sed")" -ge 20 ] && pipe_has -F 'SRC_DIR="/run/current-system/sw/share/rime-shell"' "$NIXFR" \
   && grep -q 'hypridle_repair_kept$' "$IBN" && ! grep -n '/usr/' "$IBN" >/dev/null; then
    ok "the NixOS rewrite of the script: SRC_DIR moves and the block names no /usr path"
else
    bad "the NixOS rewrite of the script: $(grep -c . "${I}/fhs.sed") rules; $(grep -n '/usr/' "$IBN" | head -3)"
fi
SN="${I}/nix/run/current-system/sw/share/rime-shell"
mk_shell "$SN" dim
idle_image dim | sed "s#@S@#/usr/share/rime-shell#g" | sed "s#/usr/share/rime-shell#$SN#g" \
    > "$SN/src/config/hypridle.conf"
h="${I}/home-g"; mkdir -p "$h/.config/hypr" "$h/.local/share/apex-shell-live"   # rime-rename: keep
echo 'ShellRoot {}' > "$h/.local/share/apex-shell-live/shell.qml"   # rime-rename: keep
legacy_idle "$h" /usr/share/apex-shell /usr/share/rime-shell > "$h/.config/hypr/hypridle.conf"   # rime-rename: keep
cp -p "$h/.config/hypr/hypridle.conf" "${I}/orig-g"
run_idle "$h" "$SN" "$IBN"
if cmp -s "$h/.config/hypr/hypridle.conf" "$SN/src/config/hypridle.conf" && cmp -s "$(saves "$h")" "${I}/orig-g" \
   && pipe_has -F "not $SN): saved it as" "$h.out" && [ ! -s "$h.err" ]; then
    ok "NixOS: the moved machine's copy naming /usr/share paths is saved and replaced"
else
    bad "NixOS: the moved machine's copy is saved and replaced: out=$(cat "$h.out") err=$(cat "$h.err")"
fi
h="${I}/home-g2"; mkdir -p "$h/.config/hypr"
kept_idle "$SN" > "$h/.config/hypr/hypridle.conf"
run_idle "$h" "$SN" "$IBN"
if pipe_has -Fx "    on-timeout   =  qs -c $SN ipc call idle dim" "$h/.config/hypr/hypridle.conf" \
   && pipe_has -F "on-resume = qs -c $SN ipc call idle wake" "$h/.config/hypr/hypridle.conf"; then
    ok "NixOS: a kept copy's old dim pair names the NixOS shell path"
else
    bad "NixOS: a kept copy's old dim pair names the NixOS shell path: out=$(cat "$h.out")"
fi

section "the default wallpaper and the extra"
# The shipped lines, from the copies to the repaint, run against throwaway HOMEs
# with the system images redirected at two files of this harness.
WB="${WORK}/wall-block.sh"
sed -n '/^# Seed the shell.s shipped wallpapers/,/^# ── 5\. /p' "$SRC" > "$WB"
grep -q '_wmark=' "$WB" && grep -q 'rime-os-city.jpg' "$WB" \
    || { printf 'could not extract the wallpaper block\n' >&2; exit 1; }
WS="${WORK}/wall-sys"; mkdir -p "${WS}/src/src/assets/wallpapers"
echo bird > "${WS}/default.jpg"; echo city > "${WS}/city.jpg"; echo extra > "${WS}/src/src/assets/wallpapers/x.jpg"
run_wall() {
    mkdir -p "$1/Pictures/Wallpapers" "$1/ud"
    HOME="$1" USER_DATA="$1/ud" SRC_DIR="${WS}/src" SYS_WALLPAPER="${WS}/default.jpg" SYS_CITY="${WS}/city.jpg" \
        bash -c 'set -euo pipefail; log() { :; }; source "$1"' -- "$WB"
}
saved() { sed -n 's/.*"currentWall":"\([^"]*\)".*/\1/p' "$1/ud/wallpaper.json"; }

h="${WORK}/wall-new"; run_wall "$h"
[ "$(saved "$h")" = "$h/Pictures/Wallpapers/rime-os-bird.jpg" ] && [ "$(cat "$(saved "$h")")" = bird ] \
    && ok "a new account starts on the default" || bad "a new account starts on the default"
[ "$(cat "$h/Pictures/Wallpapers/rime-os-city.jpg")" = city ] \
    && ok "a new account has the city photo as an extra" || bad "a new account has the city photo as an extra"

[ -z "$(find "$h" -name '*.tmp')" ] \
    && ok "no temporary file is left in the new account" || bad "no temporary file is left in the new account"

# A city picked from the picker after the first login stays.
pick() { printf '{"currentWall":"%s","scheme":"neutral","mode":"light"}\n' "$2" > "$1/ud/wallpaper.json"; ln -sfn "$2" "$1/.curr_wall"; }
pick "$h" "$h/Pictures/Wallpapers/rime-os-city.jpg"; run_wall "$h"
[ "$(saved "$h")" = "$h/Pictures/Wallpapers/rime-os-city.jpg" ] && [ -L "$h/.curr_wall" ] \
    && ok "a new account that picks the city keeps it" || bad "a new account that picks the city keeps it"

for _n in rime-os-default.jpg apex-os-default.jpg; do   # rime-rename: keep (the name an APEX image copied it under)
    h="${WORK}/wall-${_n}"; mkdir -p "$h/Pictures/Wallpapers" "$h/ud"
    echo city > "$h/Pictures/Wallpapers/${_n}"
    pick "$h" "$h/Pictures/Wallpapers/${_n}"; run_wall "$h"
    [ "$(saved "$h")" = "$h/Pictures/Wallpapers/rime-os-bird.jpg" ] && [ "$(cat "$(saved "$h")")" = bird ] \
        && [ ! -L "$h/.curr_wall" ] && [ "$(cat "$h/Pictures/Wallpapers/${_n}")" = city ] \
        && ok "an account on the city (${_n}) moves to the bird and still has the city" \
        || bad "an account on the city (${_n}) moves to the bird and still has the city"
    grep -q '"scheme":"neutral","mode":"light"' "$h/ud/wallpaper.json" \
        && ok "its other wallpaper settings survive (${_n})" || bad "its other wallpaper settings survive (${_n})"
    pick "$h" "$h/Pictures/Wallpapers/${_n}"; run_wall "$h"
    [ "$(saved "$h")" = "$h/Pictures/Wallpapers/${_n}" ] && [ -L "$h/.curr_wall" ] \
        && ok "picking the city again sticks (${_n})" || bad "picking the city again sticks (${_n})"
done
[ ! -e "${WORK}/wall-rime-os-default.jpg/Pictures/Wallpapers/rime-os-city.jpg" ] \
    && ok "no second city photo beside rime-os-default.jpg" || bad "no second city photo beside rime-os-default.jpg"

h="${WORK}/wall-own"; mkdir -p "$h/Pictures/Wallpapers" "$h/ud"
echo mine > "$h/Pictures/Wallpapers/mine.jpg"
pick "$h" "$h/Pictures/Wallpapers/mine.jpg"; cp "$h/ud/wallpaper.json" "$h/before"; run_wall "$h"
cmp -s "$h/before" "$h/ud/wallpaper.json" && [ -L "$h/.curr_wall" ] \
    && ok "an account with any other wallpaper is left alone" || bad "an account with any other wallpaper is left alone"

h="${WORK}/wall-broken"; mkdir -p "$h/ud"; printf '{not json' > "$h/ud/wallpaper.json"
if run_wall "$h" && [ "$(cat "$h/ud/wallpaper.json")" = '{not json' ] && [ ! -e "$h/ud/default-wallpaper" ]; then
    ok "a wallpaper.json that cannot be read is left alone, and looked at again next time"
else
    bad "a wallpaper.json that cannot be read is left alone, and looked at again next time"
fi

h="${WORK}/wall-sys-path"; mkdir -p "$h/ud"
pick "$h" "${WS}/default.jpg"; run_wall "$h"
[ ! -L "$h/.curr_wall" ] && [ "$(saved "$h")" = "${WS}/default.jpg" ] \
    && ok "an account on the system file is painted again with the new default" \
    || bad "an account on the system file is painted again with the new default"
ln -s "${WS}/default.jpg" "$h/.curr_wall"; run_wall "$h"
[ -L "$h/.curr_wall" ] && ok "once, not at every login" || bad "once, not at every login"

section "Hyprland modules are replaced whole"
# The refresh runs while Hyprland starts. Written in place, a module is empty
# for a moment, and an empty rime/session.lua is a session with no Rime Shell.
# A descriptor opened before the refresh tells the two apart without a race:
# renamed over, it still reads the whole old file; truncated, it reads nothing.
M="${WORK}/hypr-modules"; mkdir -p "${M}/tmpl"
sed -n -e '/^render_hypr_tmpl() {/,/^}/p' -e '/^install_hypr_tmpl() {/,/^}/p' \
       -e '/^seed_hypr_modules() {/,/^}/p' "$SRC" > "${M}/block.sh"
[ "$(grep -c '^}' "${M}/block.sh")" = 3 ] \
    || { printf 'could not extract the Hyprland module refresh\n' >&2; exit 1; }
run_modules() {
    HOME="$1" bash -c 'set -euo pipefail; log() { printf "%s\n" "$*"; }
        KB_LAYOUT=us; KB_VARIANT=; RIME_HYPR_MODULES="$2"; source "$1"; seed_hypr_modules' \
        -- "${M}/block.sh" "${M}/tmpl" > "$1/log" 2>&1
}
printf 'start("@HOME@/new")\n' > "${M}/tmpl/session.lua"
printf 'same()\n' > "${M}/tmpl/rules.lua"
h="${M}/home"; d="${h}/.config/hypr/rime"; mkdir -p "$d"
printf 'start("old")\n' > "${d}/session.lua"; printf 'same()\n' > "${d}/rules.lua"
inode="$(stat -c %i "${d}/rules.lua")"
exec 7< "${d}/session.lua"
run_modules "$h"
[ "$(cat <&7)" = 'start("old")' ] \
    && ok "a reader that had the module open sees all of it" || bad "a reader that had the module open sees all of it"
exec 7<&-
[ "$(cat "${d}/session.lua")" = "start(\"${h}/new\")" ] \
    && ok "the module carries the image's version" || bad "the module carries the image's version"
[ "$(stat -c %i "${d}/rules.lua")" = "$inode" ] \
    && ok "a module that did not change is left alone" || bad "a module that did not change is left alone"
[ "$(find "$d" -mindepth 1 | wc -l)" = 2 ] \
    && ok "no temporary file is left behind" || bad "no temporary file is left behind"
mv "${d}/session.lua" "${h}/mine.lua"; ln -s "${h}/mine.lua" "${d}/session.lua"
printf 'start("newer")\n' > "${M}/tmpl/session.lua"
run_modules "$h"
[ -L "${d}/session.lua" ] && [ "$(cat "${h}/mine.lua")" = 'start("newer")' ] \
    && ok "a symlinked module stays a symlink" || bad "a symlinked module stays a symlink"
# A render that fails must not cost the module that is there, nor the login.
sed -i 's/^    sed -e/    false \&\& sed -e/' "${M}/block.sh"
if run_modules "$h" && [ "$(cat "${h}/mine.lua")" = 'start("newer")' ] \
   && pipe_has -F 'WARN: could not refresh session.lua' "${h}/log" && [ ! -e "${h}/mine.lua.rime-new" ]; then
    ok "a failed refresh keeps the module from last time"
else
    bad "a failed refresh keeps the module from last time"
fi

section "First login: Hyprland's modules before its config"

# hyprland.lua skips a module that is missing, so session.lua has to be there
# first. The shipped block is run as it stands, on the two first logins it has
# (no config yet, and a hyprlang one to convert); what is beside hyprland.lua
# is looked at the moment before the file appears.
sed -n '/^render_hypr_tmpl() {$/,/^# ── zsh + starship/p' "$SRC" \
    | sed "s|/usr/libexec/rime-hypr-migrate|${WORK}/migrate|g" > "${WORK}/hypr-step0.sh"
grep -q "^if \[ -x ${WORK}/migrate \]" "${WORK}/hypr-step0.sh" && grep -q '^if \[ ! -f "${HYPR_CONF}" \]' "${WORK}/hypr-step0.sh" \
    || { echo 'could not extract the Hyprland seeding block' >&2; exit 1; }
cat > "${WORK}/migrate" <<'EOF'
#!/usr/bin/env bash
ls "$2/.config/hypr/rime/session.lua" >> "$SEEN" 2>/dev/null || echo missing >> "$SEEN"
: > "$2/.config/hypr/hyprland.lua"
EOF
chmod +x "${WORK}/migrate"
echo 'require("rime.session")' > "${WORK}/hyprland.tmpl"
h="${WORK}/hypr-order"
mkdir -p "${WORK}/modules"; echo 'start("shell")' > "${WORK}/modules/session.lua"
first_login() {   # first_login <block> <fresh|hyprlang>: what was there when hyprland.lua appeared
    rm -rf "$h"; mkdir -p "$h/.config/hypr"; : > "${WORK}/seen"
    [ "$2" = fresh ] || echo 'monitor=,preferred,auto,1' > "$h/.config/hypr/hyprland.conf"
    HOME="$h" SEEN="${WORK}/seen" HYPR_CONF="$h/.config/hypr/hyprland.lua" HYPR_LEGACY_CONF="$h/.config/hypr/hyprland.conf" \
    RIME_HYPR_TMPL="${WORK}/hyprland.tmpl" RIME_HYPR_MODULES="${WORK}/modules" bash -c '
        set -euo pipefail
        log() { :; }
        is_stock_hypr_conf() { false; }
        mv() { case "${*: -1}" in */hyprland.lua) ls "$HOME/.config/hypr/rime/session.lua" >> "$SEEN" 2>/dev/null || echo missing >> "$SEEN" ;; esac; command mv "$@"; }
        KB_LAYOUT=de; KB_VARIANT=
        source "$1"
    ' -- "$1" 2>/dev/null
    [ -f "$h/.config/hypr/hyprland.lua" ] || echo "no hyprland.lua"
    sed 's|.*/||' "${WORK}/seen"
}
for kind in fresh hyprlang; do
    got="$(first_login "${WORK}/hypr-step0.sh" "$kind")"
    [ "$got" = session.lua ] && ok "first login ($kind): the modules are there before hyprland.lua" \
        || bad "first login ($kind): the modules are there before hyprland.lua: ${got}"
done
# self-test: modules installed last, as they were, must be caught both times.
{ sed '/^seed_hypr_modules$/d' "${WORK}/hypr-step0.sh"; echo seed_hypr_modules; } > "${WORK}/hypr-step0-old.sh"
[ "$(first_login "${WORK}/hypr-step0-old.sh" fresh)" = missing ] && [ "$(first_login "${WORK}/hypr-step0-old.sh" hyprlang)" = missing ] \
    && ok "self-test: modules installed after hyprland.lua are caught" || bad "self-test: modules installed after hyprland.lua are not caught"

printf '\nrime-shell-firstrun: %d passed, %d failed, %d skipped\n' "$pass" "$fail" "$skipped"
[ "$fail" -eq 0 ]
