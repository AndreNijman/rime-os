# rime-qt6ct-repair (nix/desktops/qt6ct-repair.nix), run against a scratch home for each case it must and must not
# touch. Each case starts from a fresh home; the script runs twice (the second run must change nothing).
#
#   desktops-qt6ct-repair   the copy of either qt6ct.conf Rime shipped (the version before the rename is checked against
#                           its sha256 in git, aad7fe5d9) is moved to qt6ct.conf.pre-rime; an empty file is removed;
#                           with .pre-rime already there the stale file is removed and the backup is unchanged. Left
#                           alone: Rime's file with one line more, a file qt6ct or the user wrote that names the same
#                           /usr/share palette, a symlink to a stale copy, a home with no file.
#
# Mutants (passthru.mutants; each must FAIL):
#   loose   any file naming /usr/share/qt6ct/colors matches (not the exact bytes)
{ pkgs, self }:

let
  inherit (pkgs) lib;
  check = { name, loose ? false }:
    let repair = import ../desktops/qt6ct-repair.nix { inherit pkgs loose; };
    in pkgs.runCommand "rime-desktops-qt6ct-repair${lib.optionalString (name != "") "-${name}"}" { } ''
      set -u
      fail=0
      no() { echo "FAILED: $*"; fail=1; }
      [ "$(sha256sum < ${repair.before} | cut -d' ' -f1)" = 7a23ec2777b394a62f624b03e2fff9c8f7cca406806748338199e805b9cb6e4d ] \
        || no "the version before the rename is not the bytes Rime shipped"
      edited=$TMPDIR/edited.conf
      # What qt6ct writes itself after a change in its window: its own keys, the same palette path.
      printf '[Appearance]\ncolor_scheme_path=/usr/share/qt6ct/colors/darker.conf\ncustom_palette=true\nicon_theme=breeze\nstandard_dialogs=default\nstyle=Fusion\n' > $edited
      plus=$TMPDIR/plus.conf
      cat ${repair.current} > $plus; echo 'stylesheets=@Invalid()' >> $plus

      # case NAME SETUP: a fresh home, SETUP (evaluated there, $f the file) run in it, then the script twice.
      case_() {
        name=$1
        export HOME=$TMPDIR/home-$name; unset XDG_CONFIG_HOME
        d=$HOME/.config/qt6ct; mkdir -p $d; f=$d/qt6ct.conf
        eval "$2"
        ${repair}; ${repair}
        echo "== $name"; ls -la $d
      }
      gone() { [ ! -e "$f" ] && [ ! -L "$f" ] || no "$name: $f is still there"; }
      kept() { cmp -s "$f" "$1" || no "$name: $f was changed or removed"; }
      backup() { cmp -s "$f.pre-rime" "$1" || no "$name: no backup with the old bytes"; }
      nobackup() { [ ! -e "$f.pre-rime" ] || no "$name: a backup was made"; }

      case_ current 'cp ${repair.current} $f';          gone; backup ${repair.current}
      case_ before 'cp ${repair.before} $f';            gone; backup ${repair.before}
      case_ empty 'touch $f';                           gone; nobackup
      case_ plus 'cp $plus $f';                         kept $plus; nobackup
      case_ edited 'cp $edited $f';                     kept $edited; nobackup
      case_ symlink 'ln -s ${repair.current} $f';       [ -L "$f" ] || no "$name: the symlink is gone"; nobackup
      case_ none true;                                gone; nobackup
      taken() { cp ${repair.current} $f; printf 'older\n' > $f.pre-rime; }
      case_ taken taken;                              gone; [ "$(cat $f.pre-rime)" = older ] || no "$name: the earlier backup was replaced"
      export XDG_CONFIG_HOME=$TMPDIR/xdg; mkdir -p $XDG_CONFIG_HOME/qt6ct; cp ${repair.current} $XDG_CONFIG_HOME/qt6ct/qt6ct.conf
      ${repair}
      [ -e $XDG_CONFIG_HOME/qt6ct/qt6ct.conf.pre-rime ] && [ ! -e $XDG_CONFIG_HOME/qt6ct/qt6ct.conf ] || no "XDG_CONFIG_HOME: not used"

      [ $fail = 0 ] || exit 1
      touch $out
    '';
in
{
  desktops-qt6ct-repair = check { name = ""; } // {
    mutants.loose = check { name = "mutant-loose"; loose = true; };
  };
}
