# rime-qt6ct-repair: run by each of Rime's own sessions before the compositor starts (nix/modules/desktop.nix
# rimeSessionWrapper), where Qt apps are themed by qt6ct. qt6ct reads only ~/.config/qt6ct/qt6ct.conf, copying the
# system default there the first time a Qt app starts and never again (docs/nixos/desktops.md §12.20). Two homes are
# left with a file that keeps Qt apps light, and only those two are touched:
#
#   - a copy of the qt6ct.conf Rime shipped before, byte for byte (either version the repository ever had): it names
#     the palette at /usr/share/qt6ct/colors/darker.conf, which NixOS does not have. It is moved to
#     qt6ct.conf.pre-rime (kept if that name is already taken by an earlier one, the file then removed).
#   - an empty file: cosmic-settings-daemon leaves one at every COSMIC login (measured), and qt6ct never writes one.
#     It is removed; there is nothing in it to keep.
#
# It runs at every login of those sessions, not once, because COSMIC writes the empty file again. So an empty
# qt6ct.conf a user made on purpose is removed at each of those logins, with no backup: it cannot be told from
# COSMIC's. The user is told only through the journal (tag rime-qt6ct-repair) and the release note.
#
# Anything else is left alone: a file the user or qt6ct wrote, one byte more, and the file whenever it, the qt6ct
# directory or the config directory is itself a symlink (a dotfiles checkout). Trailing slashes are stripped from
# XDG_CONFIG_HOME before that test, since `[ -L link/ ]` is false; one ending in /. or /.., or not absolute, makes the
# script do nothing, with one journal line saying why. Directories above the config directory are not examined: a home under a symlinked /home is
# repaired as any other. With the file gone, qt6ct copies the current default at the next Qt app. A failure never
# stops the session: the script always exits 0.
#
# The match is pinned by sha256: an edit of files/system/qt6ct/qt6ct.conf stops evaluation here, so a new shipped
# version becomes a third matched case deliberately, or not at all.
#
# `mutant` is for the check's mutants only (desktops-qt6ct-repair):
#   loose     any file naming the /usr/share palette matches, the match this must not make;
#   filelink  the guard against a symlinked file is gone;
#   dirlink   the guard against a symlinked qt6ct directory is gone;
#   cfglink   the guard against a symlinked config directory is gone;
#   slash     trailing slashes are not stripped from XDG_CONFIG_HOME;
#   dot       an XDG_CONFIG_HOME ending in /. or /.. is not refused;
#   relative  a relative XDG_CONFIG_HOME is not refused;
#   anysize   any file is treated as empty and removed.
{ pkgs, mutant ? "" }:

let
  inherit (pkgs) lib;
  currentSha256 = "a6d72d85ed8f6751b76287fbd8599314c3e94a5095e0b91f59b2278288e36ab5";
  current =
    let
      f = ../../files/system/qt6ct/qt6ct.conf;
      got = builtins.hashFile "sha256" f;
    in assert lib.assertMsg (got == currentSha256) ''
      files/system/qt6ct/qt6ct.conf has sha256 ${got}; rime-qt6ct-repair matches ${currentSha256}. Homes may hold a
      copy of the pinned version, so keep its bytes in nix/desktops/qt6ct-repair.nix as a matched case before moving
      the pin. `before` is derived from `current` by one substitution, so it has to be kept as its own bytes too.
    ''; f;
  # The version before the rename (git show aad7fe5d9:files/system/qt6ct/qt6ct.conf): one comment line differs.
  before = pkgs.runCommand "qt6ct.conf-before-rename" { } ''
    substitute ${current} $out --replace-fail \
      '# Rime OS dark mode default (rime-logs 28-dark-mode.md).' \
      '# APEX-OS dark mode default (apex-logs 28-dark-mode.md).'  # rime-rename: keep (the shipped bytes)
  '';
  match =
    if mutant == "loose" then ''${pkgs.gnugrep}/bin/grep -q /usr/share/qt6ct/colors "$f"''
    else ''${pkgs.diffutils}/bin/cmp -s "$f" ${current} || ${pkgs.diffutils}/bin/cmp -s "$f" ${before}'';
  fileLink = lib.optionalString (mutant != "filelink") ''[ ! -L "$f" ] || exit 0'';
  dirLink = lib.optionalString (mutant != "dirlink") ''[ ! -L "$d" ] || exit 0'';
  cfgLink = lib.optionalString (mutant != "cfglink") ''[ ! -L "$c" ] || exit 0'';
  strip = lib.optionalString (mutant != "slash") ''while [ "$c" != / ] && [ "''${c%/}" != "$c" ]; do c="''${c%/}"; done'';
  empty = if mutant == "anysize" then "true" else ''[ ! -s "$f" ]'';
in
(pkgs.writeShellScript "rime-qt6ct-repair" ''
  log() { ${pkgs.util-linux}/bin/logger -t rime-qt6ct-repair -- "$*" 2>/dev/null || true; }
  c="''${XDG_CONFIG_HOME:-$HOME/.config}"
  ${strip}
  ${lib.optionalString (mutant != "relative") ''case "$c" in /*) ;; *) log "did nothing: XDG_CONFIG_HOME=$c is not absolute"; exit 0 ;; esac''}
  ${lib.optionalString (mutant != "dot") ''case "$c" in */. | */..) log "did nothing: XDG_CONFIG_HOME=$c ends in . or .., so a symlink cannot be seen"; exit 0 ;; esac''}
  d="$c/qt6ct"
  f="$d/qt6ct.conf"
  ${cfgLink}
  ${dirLink}
  ${fileLink}
  [ -f "$f" ] || exit 0
  if ${empty}; then
    rm -f -- "$f" && log "removed the empty $f; qt6ct copies Rime's default at the next Qt app"
  elif ${match}; then
    b="$f.pre-rime"
    if [ -e "$b" ] || [ -L "$b" ]; then
      rm -f -- "$f" && log "removed $f, the qt6ct.conf Rime shipped before (an earlier copy is already in $b)"
    else
      mv -- "$f" "$b" && log "moved $f, the qt6ct.conf Rime shipped before (its palette is at /usr/share), to $b"
    fi
  fi
  exit 0
'') // { inherit current currentSha256 before; }
