# mobile-last-used: labwc marks every app with how long ago it was in front, and never the shell, which has windows too.
{ pkgs }:

let
  # A window, and for the shell a bar in the same program
  app = pkgs.writeText "app.qml" ''
    import Quickshell
    ShellRoot { FloatingWindow { color: "teal" } }
  '';
  shell = pkgs.writeText "shell.qml" ''
    import Quickshell
    import Quickshell.Io
    ShellRoot {
      PanelWindow { anchors.top: true; anchors.left: true; anchors.right: true; implicitHeight: 40 }
      FloatingWindow { id: settings; visible: false }
      IpcHandler { target: "settings"; function open(): void { settings.visible = true } }
    }
  '';
in
pkgs.runCommand "rime-mobile-last-used" { nativeBuildInputs = [ (import ../labwc { inherit pkgs; }) pkgs.quickshell pkgs.wlrctl ]; } ''
  export HOME=$NIX_BUILD_TOP XDG_RUNTIME_DIR=$NIX_BUILD_TOP/run LABWC_LAST_USED=1
  export WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1 QT_QUICK_BACKEND=software QT_QPA_PLATFORM=wayland
  mkdir -m 700 $XDG_RUNTIME_DIR
  labwc > labwc.log 2>&1 &
  for i in $(seq 100); do [ -S $XDG_RUNTIME_DIR/wayland-0 ] && break; sleep 0.1; done
  export WAYLAND_DISPLAY=wayland-0

  # is WHEN "MARK..." PID...: the marks, waited for
  is() {
    local when=$1 want=$2 got; shift 2
    for i in $(seq 100); do
      got=$(for p; do cat /proc/$p/oom_score_adj; done | xargs)
      [ "$got" = "$want" ] && { echo "$when: $got"; return; }
      sleep 0.2
    done
    echo "FAIL: $when: $got, not $want"; cat *.log; exit 1
  }
  windows() { for i in $(seq 100); do [ $(wlrctl toplevel list | wc -l) = $1 ] && return; sleep 0.2; done; echo "FAIL: not $1 windows"; cat *.log; exit 1; }

  quickshell -p ${shell} > shell.log 2>&1 & S=$!
  sleep 2
  quickshell -p ${app} > a.log 2>&1 & A=$!
  windows 1; is "an app opened" "0 200" $S $A
  quickshell ipc -p ${shell} call settings open
  windows 2; sleep 1; is "the shell's own window opened" "0 200" $S $A
  quickshell -p ${app} > b.log 2>&1 & B=$!
  windows 3; is "another app opened" "0 400 200" $S $A $B
  quickshell -p ${app} > c.log 2>&1 & C=$!
  windows 4; is "and one more" "0 450 400 200" $S $A $B $C
  grep "^$C " $XDG_RUNTIME_DIR/rime-mobile/last-used
  ! grep "^$S " $XDG_RUNTIME_DIR/rime-mobile/last-used
  touch $out
''
