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
# Anything else, a file the user or qt6ct wrote, a symlink, one byte more, is left alone. With the file gone, qt6ct
# copies the current default at the next Qt app. Each action is logged to the journal (tag rime-qt6ct-repair). A
# failure never stops the session: the wrapper ignores the exit status.
#
# `loose` is for the check's mutant only: any file naming the /usr/share palette, the match this must not make.
{ pkgs, loose ? false }:

let
  current = ../../files/system/qt6ct/qt6ct.conf;
  # The version before the rename (git show aad7fe5d9:files/system/qt6ct/qt6ct.conf): one comment line differs.
  before = pkgs.runCommand "qt6ct.conf-before-rename" { } ''
    substitute ${current} $out --replace-fail \
      '# Rime OS dark mode default (rime-logs 28-dark-mode.md).' \
      '# APEX-OS dark mode default (apex-logs 28-dark-mode.md).'  # rime-rename: keep (the shipped bytes)
  '';
  match =
    if loose then ''${pkgs.gnugrep}/bin/grep -q /usr/share/qt6ct/colors "$f"''
    else ''${pkgs.diffutils}/bin/cmp -s "$f" ${current} || ${pkgs.diffutils}/bin/cmp -s "$f" ${before}'';
in
(pkgs.writeShellScript "rime-qt6ct-repair" ''
  f="''${XDG_CONFIG_HOME:-$HOME/.config}/qt6ct/qt6ct.conf"
  log() { ${pkgs.util-linux}/bin/logger -t rime-qt6ct-repair -- "$*" 2>/dev/null || true; }
  [ -f "$f" ] && [ ! -L "$f" ] || exit 0
  if [ ! -s "$f" ]; then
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
'') // { inherit current before; }
