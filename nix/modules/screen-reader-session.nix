# The two scripts that bind Rime's screen reader to the logind session that asked for it, as text: orca.service's
# ExecCondition and rime-screen-reader-session's ExecStart (desktop.nix). Text, so checks.desktops-screen-reader can
# build its mutants from the shipped scripts instead of from copies of them.
{ pkgs, systemd }:
let
  gdbus = "${pkgs.glib.bin}/bin/gdbus";

  # session_state prints the State logind gives for session $s (active, online, opening, closing), or "gone" when
  # logind answers that it has no such session. Anything else (no answer within 5 s, logind restarting, the bus)
  # returns 1 with the error on stderr: that is not an answer, and neither script takes it for one. gdbus, not
  # loginctl, because gdbus prints the D-Bus error's name and loginctl only its message (measured, systemd 262:
  # "GDBus.Error:org.freedesktop.login1.NoSuchSession: No session 'nosuch' known" against "Failed to get path for
  # session 'nosuch': No session 'nosuch' known").
  sessionState = ''
    session_state() {
      local out path
      if ! out=$(${gdbus} call --system --timeout 5 --dest org.freedesktop.login1 \
            --object-path /org/freedesktop/login1 --method org.freedesktop.login1.Manager.GetSession "$s" 2>&1); then
        case $out in
          *org.freedesktop.login1.NoSuchSession*) echo gone; return 0 ;;
        esac
        echo "logind did not answer about session $s: $out" >&2
        return 1
      fi
      # (objectpath '/org/freedesktop/login1/session/_38',)
      path=''${out#*\'}; path=''${path%%\'*}
      # A session removed between the two calls fails here; the next look gets NoSuchSession from GetSession.
      if ! out=$(${gdbus} call --system --timeout 5 --dest org.freedesktop.login1 --object-path "$path" \
            --method org.freedesktop.DBus.Properties.Get org.freedesktop.login1.Session State 2>&1); then
        echo "logind did not answer about session $s: $out" >&2
        return 1
      fi
      # (<'active'>,)
      out=''${out#*\'}; echo "''${out%%\'*}"
    }
  '';
in
{
  # orca.service's ExecCondition: GNOME or Plasma, whose switches start the unit, or a live session that asked through
  # Rime's switch. rime-screen-reader records the asking session's logind id in RIME_SCREEN_READER. The user manager
  # outlives a session (another login of the user, a re-login inside logind's UserStopDelaySec), so a bare "it was
  # asked" in its environment would start a reader at the next login of any desktop.
  condition = ''
    case ":''${XDG_CURRENT_DESKTOP:-}:" in *:GNOME:* | *:KDE:*) exit 0 ;; esac
    s=''${RIME_SCREEN_READER:-}
    if [ -z "$s" ]; then
      echo "not GNOME or Plasma, and Rime's switch did not ask for a reader: not starting"
      exit 1
    fi
    ${sessionState}
    for wait in 1 2 0; do
      if state=$(session_state); then
        case "$state" in
          active|online) exit 0 ;;
        esac
        echo "the session that asked for a reader ($s) is $state: not starting"
        exit 1
      fi
      sleep "$wait"
    done
    # Three looks with no answer: the reader the user asked for starts. A skipped start is a screen that goes
    # silent for somebody who cannot see it, and a crashed reader's restart would be skipped for good.
    echo "logind did not answer about session $s three times: starting the reader it asked for"
    exit 0
  '';

  # rime-screen-reader-session: started by rime-screen-reader beside the reader it asked for. When the asking session
  # ends, the reader stops and the asking goes, so a session that comes after it (COSMIC, Plasma, with readers of
  # their own) starts clean.
  watcher = ''
    set -u
    s=''${RIME_SCREEN_READER:-}
    [ -n "$s" ] || exit 0
    ${sessionState}
    # Woken by logind, not by a clock: logind moves a new /run/systemd/sessions/<id> into place whenever the
    # session's state changes (closing included: session_stop saves it) and deletes it when the session is gone.
    # That directory, with those two events, is what sd_login_monitor(3) watches. The watch is set up before the
    # first look, so a session that ends in between is still seen.
    coproc EV { exec ${pkgs.inotify-tools}/bin/inotifywait -m -e moved_to -e delete --format %f /run/systemd/sessions 2>&1; }
    ready=no
    while read -r -t 10 -u "''${EV[0]}" line; do
      if [ "$line" = "Watches established." ]; then ready=yes; break; fi
    done
    if [ "$ready" != yes ]; then
      echo "cannot watch /run/systemd/sessions (''${line:-no answer}): the reader stays on" >&2
      exit 1
    fi
    delay=0
    while :; do
      if state=$(session_state); then
        delay=0
        case "$state" in active|online) ;; *) break ;; esac
      else
        # Not an answer: the reader stays, and the next look comes after 1, 2, 4 ... 60 s.
        delay=$(( delay == 0 ? 1 : (delay >= 32 ? 60 : delay * 2) ))
      fi
      # Asleep until logind writes this session's file (or the backoff after a failed look runs out).
      while :; do
        if [ "$delay" -eq 0 ]; then
          read -r -u "''${EV[0]}" name
        else
          read -r -t "$delay" -u "''${EV[0]}" name
        fi
        rc=$?
        [ "$rc" -gt 128 ] && break
        if [ "$rc" -ne 0 ]; then
          echo "the watch on /run/systemd/sessions ended: the reader stays on" >&2
          exit 1
        fi
        [ "$name" = "$s" ] && break
      done
    done
    systemctl=${systemd}/bin/systemctl
    # Only if nothing asked again since: a newer session's asking is that session's.
    if $systemctl --user show-environment | ${pkgs.gnugrep}/bin/grep -qxF "RIME_SCREEN_READER=$s"; then
      $systemctl --user unset-environment RIME_SCREEN_READER
      echo "session $s ($state) asked for the reader: stopping it"
      $systemctl --user --no-block stop orca.service
    fi
  '';
}
