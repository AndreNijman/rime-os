# rime-qt6ct-repair (nix/desktops/qt6ct-repair.nix), run against a scratch home for each case it must and must not
# touch. Each case starts from a fresh home; the script runs twice (the second run must change nothing).
#
#   desktops-qt6ct-repair   the copy of either qt6ct.conf Rime shipped (both checked against their pinned sha256: the
#                           version before the rename as in git at aad7fe5d9, the current one as the script pins it)
#                           is moved to qt6ct.conf.pre-rime; an empty file is removed; with .pre-rime already there
#                           the stale file is removed and the backup is unchanged. Left alone: Rime's file with one
#                           line more, a file qt6ct or the user wrote that names the same /usr/share palette, a
#                           symlink to a stale copy, an empty file in a symlinked qt6ct directory, a stale copy under
#                           a symlinked ~/.config, an empty file under a symlinked ~/.config named with a trailing
#                           slash, a final /. or a final /.. in XDG_CONFIG_HOME, a relative XDG_CONFIG_HOME, a
#                           home with no file.
#                           Repaired as any other: a home under a symlinked parent directory (/home -> /var/home).
#
# Mutants (passthru.mutants; each must FAIL):
#   loose     any file naming /usr/share/qt6ct/colors matches (not the exact bytes)
#   filelink  no guard against a symlinked qt6ct.conf
#   dirlink   no guard against a symlinked qt6ct directory
#   cfglink   no guard against a symlinked config directory
#   slash     no stripping of XDG_CONFIG_HOME's trailing slashes
#   dot       an XDG_CONFIG_HOME ending in /. or /.. is not refused (fails the dot and dotdot cases)
#   relative  a relative XDG_CONFIG_HOME is not refused
#   anysize   any file is removed as if it were empty
{ pkgs, self }:

let
  inherit (pkgs) lib;
  check = { name, mutant ? "" }:
    let repair = import ../desktops/qt6ct-repair.nix { inherit pkgs mutant; };
    in pkgs.runCommand "rime-desktops-qt6ct-repair${lib.optionalString (name != "") "-${name}"}" { } ''
      set -u
      fail=0
      no() { echo "FAILED: $*"; fail=1; }
      [ "$(sha256sum < ${repair.before} | cut -d' ' -f1)" = 7a23ec2777b394a62f624b03e2fff9c8f7cca406806748338199e805b9cb6e4d ] \
        || no "the version before the rename is not the bytes Rime shipped"
      [ "$(sha256sum < ${repair.current} | cut -d' ' -f1)" = ${repair.currentSha256} ] \
        || no "the current version is not the pinned bytes"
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
      case_ dirlink 'rmdir $d; mkdir -p $TMPDIR/dots-qt; : > $TMPDIR/dots-qt/qt6ct.conf; ln -s $TMPDIR/dots-qt $d'
      [ -f $TMPDIR/dots-qt/qt6ct.conf ] && [ ! -s $TMPDIR/dots-qt/qt6ct.conf ] || no "$name: the empty file behind the symlinked directory is gone"
      nobackup
      cfglink() { rm -r $HOME/.config; mkdir -p $TMPDIR/dots-cfg/qt6ct; cp ${repair.current} $TMPDIR/dots-cfg/qt6ct/qt6ct.conf; ln -s $TMPDIR/dots-cfg $HOME/.config; }
      case_ cfglink cfglink;                          kept ${repair.current}; nobackup
      # A ~/.config that is a symlink into a dotfiles checkout holding an empty qt6ct.conf, named three ways.
      dots() { rm -r $HOME/.config; mkdir -p $TMPDIR/dots-$name/qt6ct; : > $TMPDIR/dots-$name/qt6ct/qt6ct.conf; ln -s $TMPDIR/dots-$name $HOME/.config; }
      indots() { [ -f $TMPDIR/dots-$name/qt6ct/qt6ct.conf ] || no "$name: the file in the dotfiles checkout is gone"; }
      case_ slash 'dots; export XDG_CONFIG_HOME=$HOME/.config/';     indots
      case_ slashes 'dots; export XDG_CONFIG_HOME=$HOME/.config//';  indots
      case_ dot 'dots; export XDG_CONFIG_HOME=$HOME/.config/.';      indots
      case_ dotdot 'dots; export XDG_CONFIG_HOME=$HOME/.config/qt6ct/..'; indots
      # Relative: resolved against the working directory, which here holds an empty file.
      case_ relative 'mkdir -p $HOME/rel/qt6ct; : > $HOME/rel/qt6ct/qt6ct.conf; cd $HOME; export XDG_CONFIG_HOME=rel'
      cd $TMPDIR; [ -f $HOME/rel/qt6ct/qt6ct.conf ] || no "$name: the file under the relative XDG_CONFIG_HOME is gone"
      # A home under a symlinked parent (as /home -> /var/home): still repaired.
      case_ symparent 'mkdir -p $TMPDIR/var-homes; mv $HOME $TMPDIR/var-homes/u; ln -s $TMPDIR/var-homes $TMPDIR/homes; export HOME=$TMPDIR/homes/u; d=$HOME/.config/qt6ct; f=$d/qt6ct.conf; cp ${repair.current} $f'
      gone; backup ${repair.current}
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
    mutants = lib.genAttrs [ "loose" "filelink" "dirlink" "cfglink" "slash" "dot" "relative" "anysize" ] (m: check { name = "mutant-${m}"; mutant = m; });
  };
}
