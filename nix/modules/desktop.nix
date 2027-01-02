# Desktop: greetd + rime-greet, the Hyprland/niri/labwc sessions, portals, audio, fonts, input methods,
# keyring, Plymouth, Flatpak and the desktop services (PLAN.md 4.8, out/understand-desktop.md).
#
# Ported from the bootc image: Containerfile.core (desktop stack, fonts, IME, Nerd Font, printing,
# bluetooth, power), Containerfile.base (greeter, PAM, portals, sessions, Flathub) and Containerfile.rime
# (Plymouth). Upstream NixOS modules are used wherever one exists; Rime's own files are copied from
# files/** unchanged and only their FHS paths are rewritten at build time.
#
# ── Where the bootc paths go (the rule other workers should follow) ─────────────────────────────────
# Files a user COPIES into their home (the Hyprland/labwc configs rime-shell-firstrun seeds) must not
# name a /nix/store path: the copy outlives the generation and a garbage collection would break it. So
# FHS paths are rewritten to the stable profile of the running system:
#
#   /usr/libexec/<x>               -> /run/current-system/sw/libexec/<x>   (environment.pathsToLink "/libexec")
#   /usr/share/{rime,rime-shell,rime-greet,backgrounds}/...
#                                  -> /run/current-system/sw/share/...     (pathsToLink below)
#   /usr/bin/<x>                   -> /run/current-system/sw/bin/<x>
#   /usr/share/wayland-sessions    -> /etc/rime/wayland-sessions           (= the display manager's session set)
#   PATH=...:/usr/local/bin:/usr/bin:/usr/local/sbin
#                                  -> the NixOS PATH (the wrappers, then every environment.profiles bin dir)
#
# Files read in place by a running system service (the greetd config, PAM) use store paths.
{ config, lib, pkgs, ... }:

let
  cfg = config.rime.desktop;

  # The splash's client units, bounded (see "Boot splash" below): past the bound, plymouthd is stopped.
  plymouthBounded = timeout: {
    TimeoutStartSec = timeout;
    ExecStopPost = "${pkgs.writeShellScript "rime-plymouth-unstick" ''
      [ "$SERVICE_RESULT" = success ] && exit 0
      pid=$(cat /run/plymouth/pid 2>/dev/null) || exit 0
      # A stale pid file must not name some other process.
      [ "$(cat /proc/"$pid"/comm 2>/dev/null)" = plymouthd ] || exit 0
      echo "<4>rime: plymouthd (pid $pid) did not answer $1 ($SERVICE_RESULT); stopping it so the boot goes on" > /dev/kmsg
      # Where it is stuck, before the kill erases it: why plymouthd stops answering is still open
      # (docs/nixos/open-items.md), it recurs about once in 370 hosted boots, and a hosted VM is gone once its job
      # ends. Per thread: state, wait channel, the syscall it sits in, and its kernel stack.
      #
      # Bounded, because the reads can block: /proc/<pid>/task/*/stack and syscall take the stuck task's locks. They
      # run in the background under a 4 s SIGKILL timeout, this script waits for them at most 5 s, and the kill below
      # runs whatever they did. Without the bound a blocked read would hold this hook until systemd's stop timeout
      # (90 s), with plymouthd never killed: the very hang the bound exists to end.
      ${pkgs.coreutils}/bin/timeout -s KILL 4 ${pkgs.bash}/bin/bash -c '
        for t in /proc/"$1"/task/*; do
          st=; while IFS= read -r l; do case $l in State:*) st=''${l#State:}; break ;; esac; done 2>/dev/null < "$t/status"
          read -r wchan 2>/dev/null < "$t/wchan"; read -r sc 2>/dev/null < "$t/syscall"
          echo "<4>rime: plymouthd thread ''${t##*/}: state=''${st//[[:space:]]/} wchan=''${wchan:-?} syscall=''${sc:-?}" > /dev/kmsg
          while IFS= read -r l; do echo "<4>rime: plymouthd thread ''${t##*/} stack: $l" > /dev/kmsg; done 2>/dev/null < "$t/stack"
        done' rime-plymouth-diag "$pid" &
      diag=$!
      for _ in 1 2 3 4 5 6 7 8 9 10; do
        kill -0 "$diag" 2>/dev/null || break
        ${pkgs.coreutils}/bin/sleep 0.5
      done
      # The diagnostics' outcome does not decide the kill. Up to 5 s have passed since the check above, so the pid is
      # checked again, immediately before the kill: if plymouthd exited and the pid was reused, the kill would land
      # on some other process. A plymouthd that is gone is said, and is not this hook's failure.
      if [ "$(cat /proc/"$pid"/comm 2>/dev/null)" = plymouthd ]; then
        kill -KILL "$pid" 2>/dev/null || echo "<6>rime: plymouthd (pid $pid) exited before the kill" > /dev/kmsg
      else
        echo "<6>rime: plymouthd (pid $pid) exited during the diagnostics; nothing to kill" > /dev/kmsg
      fi
    ''} %N";
  };
  # Always ${files + "/one/file"}: the whole tree as a source makes a new system of every edit under files/, the image
  # edition's included, and so a release of nothing (checks.release-unit refuses it).
  files = ../../files;
  sw = "/run/current-system/sw";
  sessionsDir = "/etc/rime/wayland-sessions";
  hyprland = config.programs.hyprland.package;

  # The Orca links GNOME's settings daemon leaves in a user's ~/.config/systemd/user (see services.orca below). Only a
  # symlink named orca.service whose target is an orca.service in an Orca store path is touched; every removal is
  # logged with its target, which is all a link holds. Run when the user's systemd manager starts (a login after
  # the user had no session), as the user.
  screenReaderLinks = pkgs.writeShellScript "rime-screen-reader-links" ''
    set -u
    dir="''${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
    [ -d "$dir" ] || exit 0
    # GNOME's switch keeps the reader's state in this key, in the user's own dconf database, and that database is
    # the one GNOME's settings daemon reads when it enables orca.service. COSMIC keeps its own state in a database
    # of its own (start-cosmic's DCONF_PROFILE puts "cosmic" first), so a DCONF_PROFILE a COSMIC session left in
    # the user manager is ignored here.
    wanted=no
    [ "$(${pkgs.coreutils}/bin/env -u DCONF_PROFILE ${pkgs.dconf}/bin/dconf read \
          /org/gnome/desktop/a11y/applications/screen-reader-enabled 2>/dev/null)" = true ] && wanted=yes
    store='^(/nix/store/[0-9a-z]{32}-orca-[^/]+)/(share|lib)/systemd/user/orca\.service$'
    # The Orca this system runs. A link to another build is from before an update; GNOME's enable (no force)
    # cannot replace it ("File exists") and leaves it, pinning that build until it is collected.
    current=""
    system=$(${pkgs.coreutils}/bin/readlink -f /etc/systemd/user/orca.service)
    [[ $system =~ $store ]] && current=''${BASH_REMATCH[1]}
    # Plasma's switch (kded's screenreader module) keeps its state in the wants link and nowhere else, and does not
    # enable the unit again at a login: with Plasma installed that link is the user's choice, so it is kept, and moved
    # to the current build after an update.
    plasma=${if config.rime.desktops.kde.enable then "yes" else "no"}
    for link in "$dir/orca.service" "$dir"/*.wants/orca.service; do
      [ -L "$link" ] || continue
      target=$(${pkgs.coreutils}/bin/readlink -- "$link") || continue
      [[ $target =~ $store ]] || continue
      if [ "$link" = "$dir/orca.service" ]; then
        # It decides nothing about whether a reader starts: it replaces the system's orca.service, kept current
        # by every update, with this one build.
        why="it replaced the system's orca.service with one build of it"
      elif [ "$plasma" = yes ] && [ -n "$current" ]; then
        [ "$target" = "$system" ] && continue
        ${pkgs.coreutils}/bin/ln -sfn -- "$system" "$link" && echo "moved $link from $target to the system's Orca"
        continue
      elif [ ! -e "$link" ]; then
        why="its target is gone"
      elif [ "$wanted" = no ]; then
        why="the screen reader is off (screen-reader-enabled is not true)"
      elif [ -n "$current" ] && [ "''${BASH_REMATCH[1]}" != "$current" ]; then
        why="it names another Orca build than the system's ($current); GNOME enables the current one again"
      else
        continue
      fi
      ${pkgs.coreutils}/bin/rm -f -- "$link" && echo "removed $link -> $target: $why"
    done
    exit 0
  '';

  # orca.service's ExecCondition and the session watcher (services.orca below): the reader Rime's switch asks for is
  # bound to the logind session that asked (screen-reader-session.nix).
  screenReader = import ./screen-reader-session.nix { inherit pkgs; systemd = config.systemd.package; };
  orcaCondition = pkgs.writeShellScript "rime-orca-condition" screenReader.condition;
  screenReaderSession = pkgs.writeShellScript "rime-screen-reader-session" screenReader.watcher;

  # The NixOS PATH, written so it can replace bootc's "/usr/local/bin:/usr/bin:/usr/local/sbin": the setuid wrappers,
  # then the bin directory of every entry of environment.profiles, in that order. It is the list nixpkgs builds
  # /etc/set-environment, /etc/pam/environment and /etc/environment.d/50-systemd-path.conf from
  # (nixos/modules/config/shells-environment.nix, system-environment.nix), so a profile another module adds is on it
  # too. It was a hand-written copy of five of those entries, and the rime-apps profile `rime install` writes
  # (packages-catalogue.nix) was not one of them: every app installed with it was missing from the Hyprland and labwc
  # sessions' PATH, and from the user manager's, which is imported from the compositor when it starts.
  # The entries name $HOME, $USER and ${XDG_STATE_HOME} as nixpkgs writes them; each place this goes expands them at
  # run time, as a login shell does (an unset variable expands to nothing there too).
  sessionPath = lib.concatStringsSep ":"
    ([ config.security.wrapperDir ] ++ map (p: "${p}/bin") config.environment.profiles);
  # The same, as a Lua expression for session.lua: $NAME and ${NAME} replaced from os.getenv. The parentheses keep only
  # gsub's first result.
  sessionPathLua =
    assert lib.assertMsg (builtins.match ''.*["\\[:cntrl:]].*'' sessionPath == null)
      "rime.desktop: a profile path holds a character a Lua string literal would need escaped: ${sessionPath}";
    ''(("${sessionPath}"):gsub("%''${?([%w_]+)}?", function(v) return os.getenv(v) or "" end))'';

  # sed program applied to every text file Rime ships for the desktop: the generic FHS -> NixOS rule.
  fhsToNixos = pkgs.writeText "rime-fhs-to-nixos.sed" ''
    s|/usr/share/wayland-sessions|${sessionsDir}|g
    s|/usr/libexec/|${sw}/libexec/|g
    s|/usr/share/rime-shell|${sw}/share/rime-shell|g
    s|/usr/share/rime-greet|${sw}/share/rime-greet|g
    s|/usr/share/rime/|${sw}/share/rime/|g
    s|/usr/share/backgrounds/|${sw}/share/backgrounds/|g
    s|/usr/bin/|${sw}/bin/|g
  '';

  # ── Desktop data: the compositor configs Rime seeds or reads, the wallpaper, the provider file ──────
  # bootc: /usr/share/rime/{hypr,labwc,safe-graphics}, /usr/share/backgrounds/rime/default.jpg,
  # /usr/share/rime/secrets-provider. Reached at ${sw}/share/... (stable, see the header).
  rimeDesktopData = pkgs.runCommand "rime-desktop-data" { } ''
    mkdir -p $out/share/rime $out/share/backgrounds/rime
    cp -r ${files + "/desktop/hypr"} $out/share/rime/hypr
    cp -r ${files + "/desktop/labwc"} $out/share/rime/labwc
    cp -r ${files + "/desktop/safe-graphics"} $out/share/rime/safe-graphics
    cp ${files + "/system/rime-secrets-provider"} $out/share/rime/secrets-provider
    cp ${files + "/branding/wallpapers/rime-wallpaper-default.jpg"} $out/share/backgrounds/rime/default.jpg
    cp ${files + "/branding/wallpapers/rime-wallpaper-city.jpg"} $out/share/backgrounds/rime/city.jpg
    chmod -R u+w $out

    # The session PATH (session.lua:16, labwc autostart:14) names only FHS bin dirs, which on NixOS
    # would leave a session with no programs at all. Fails the build if the line ever changes.
    substituteInPlace $out/share/rime/hypr/rime/session.lua --replace-fail \
      'home .. "/.local/bin:/usr/local/bin:/usr/bin:/usr/local/sbin"' \
      'home .. "/.local/bin:" .. ${sessionPathLua}'
    substituteInPlace $out/share/rime/labwc/autostart --replace-fail \
      'PATH="@HOME@/.local/bin:/usr/local/bin:/usr/bin:/usr/local/sbin"' \
      'PATH="@HOME@/.local/bin:${sessionPath}"'
    # Every profile's bin directory is in both, spelled as environment.profiles spells it.
    [ "$(grep -c '^hl.env("PATH", ' $out/share/rime/hypr/rime/session.lua)" = 1 ]
    [ "$(grep -c '^PATH=' $out/share/rime/labwc/autostart)" = 1 ]
    for d in ${lib.escapeShellArgs (map (p: "${p}/bin") config.environment.profiles)}; do
      grep '^hl.env("PATH", ' $out/share/rime/hypr/rime/session.lua | grep -qF ":$d"
      grep '^PATH=' $out/share/rime/labwc/autostart | grep -qF ":$d"
    done

    find $out/share/rime -type f \( -name '*.lua' -o -name '*.xml' -o -name autostart \
      -o -name environment -o -name themerc-override \) -exec sed -i -f ${fhsToNixos} {} +

    # The two lines every session depends on, checked in their final form.
    grep -q 'hl.exec_cmd("${sw}/libexec/rime-shell-autostart")' $out/share/rime/hypr/rime/session.lua
    grep -q '^${sw}/libexec/rime-shell-autostart &$' $out/share/rime/labwc/autostart
    # Whatever /usr path is left is named in the build log (comments, /usr/share/lua, ...).
    grep -rn '/usr/' $out/share/rime || true
  '';

  # ── The session list ─────────────────────────────────────────────────────────────────────────────
  # bootc keeps only Rime's own entries (Containerfile.base:3147-3237), each under its project's own name:
  # "Hyprland", "niri", "labwc", plus "Rime Safe Graphics" (until 2026-12 the first three were "Rime Tiling",
  # "Rime Scrolling", "Rime Floating"; the ids, which last-session remembers, did not change). sway/labwc/
  # hyprland-uwsm stock entries are not offered. Gaming Mode comes from the gaming area through rime.desktop.extraSessions.
  # Rime's session-only environment, set by each of Rime's sessions (D7: not global, so GNOME, Plasma and COSMIC never
  # see it). The compositor and everything it starts (the Shell, apps from the launcher) inherit it.
  # The Exec line must stay ONE word: greetd runs a session as `/bin/sh -c "exec <argv joined by spaces>"` and
  # rime-greet hands it `sh -lc <Exec>`, so `sh -lc` takes the first word of a longer Exec as its script and the rest
  # become $0, $1 (an `env VAR=x compositor` Exec ran a bare `env`: no session; checks.desktop). So each session's
  # Exec is a wrapper that sets the environment and execs the real command with its arguments.
  # Before it, a qt6ct.conf in the home that keeps Qt apps light is cleared, in the two exact cases
  # nix/desktops/qt6ct-repair.nix names (a copy of Rime's earlier file, or an empty one). It always exits 0, and the
  # wrapper has no `set -e`: a failure there never keeps a session from starting.
  qt6ctRepair = import ../desktops/qt6ct-repair.nix { inherit pkgs; };
  rimeSessionWrapper = id: cmd: pkgs.writeShellScript "rime-session-${id}" ''
    export QT_QPA_PLATFORMTHEME=qt6ct ELECTRON_OZONE_PLATFORM_HINT=auto
    ${qt6ctRepair}
    exec ${cmd} "$@"
  '';
  hyprlandSession = rimeSessionWrapper "hyprland" "${hyprland}/bin/start-hyprland";
  niriSession = rimeSessionWrapper "niri" "${pkgs.niri}/bin/niri --session";
  labwcSession = rimeSessionWrapper "labwc" "${pkgs.labwc}/bin/labwc";
  safeGraphicsSession = rimeSessionWrapper "safe-graphics" "${sw}/libexec/rime-safe-graphics";

  rimeSessions = pkgs.runCommand "rime-sessions"
    {
      passthru.providedSessions = [ "hyprland" "niri" "rime-labwc" "rime-safe-graphics" ];
      # What each Exec= runs, for checks.desktops-eval (none of them may set PATH).
      passthru.sessionWrappers = [ hyprlandSession niriSession labwcSession safeGraphicsSession ];
    }
    ''
      d=$out/share/wayland-sessions
      mkdir -p $d
      cat > $d/hyprland.desktop <<EOF
      [Desktop Entry]
      Name=Hyprland
      Comment=Windows tile themselves and reflow as you open and close them
      Exec=${hyprlandSession}
      Icon=${rimeGreet}/share/rime-greet/session-icons/hyprland.svg
      Type=Application
      DesktopNames=Hyprland
      Keywords=tiling;wayland;compositor;
      EOF
      for f in niri rime-labwc rime-safe-graphics; do
        cp ${files + "/desktop/wayland-sessions"}/$f.desktop $d/$f.desktop
      done
      chmod u+w $d/*
      sed -i 's|^Exec=niri --session$|Exec=${niriSession}|' $d/niri.desktop
      sed -i 's|^Exec=labwc$|Exec=${labwcSession}|' $d/rime-labwc.desktop
      sed -i -f ${fhsToNixos} $d/rime-safe-graphics.desktop
      sed -i 's|^Exec=${sw}/libexec/rime-safe-graphics$|Exec=${safeGraphicsSession}|' $d/rime-safe-graphics.desktop
      grep -qx 'Exec=${niriSession}' $d/niri.desktop
      grep -qx 'Exec=${labwcSession}' $d/rime-labwc.desktop
      grep -qx 'Exec=${safeGraphicsSession}' $d/rime-safe-graphics.desktop
      # The logos the login screen draws beside the names (files/desktop/rime-greet/session-icons/README.md): the
      # vendored ones from the greeter's own tree, labwc's from the labwc package (Fedora's ships none, so the bootc
      # image uses the greeter tree's copy). Store paths, so the file the greeter loads is the one this build
      # checked. Safe Graphics, a Rime session rather than a desktop project's, gets Rime's own mark: the Drift
      # small-size master (files/branding/ridge/templates) in the colour the picker draws the session names in, read
      # from the greeter's palette so the two cannot drift apart. The bootc image's entry has no Icon= (that greeter
      # shows the picker's generic icon).
      sed -i 's|^Icon=/usr/share/rime-greet/|Icon=${rimeGreet}/share/rime-greet/|' $d/niri.desktop
      sed -i 's|^Icon=/usr/share/rime-greet/session-icons/labwc.svg$|Icon=${pkgs.labwc}/share/icons/hicolor/scalable/apps/labwc.svg|' \
        $d/rime-labwc.desktop
      if grep -q '^Icon=' $d/rime-safe-graphics.desktop; then exit 1; fi
      subtext=$(sed -n 's/^ *readonly property color subtext: *"\(#[0-9a-fA-F]\{6\}\)"$/\1/p' ${rimeGreet}/share/rime-greet/shell.qml)
      [ "$(printf '%s\n' "$subtext" | grep -c '^#')" = 1 ]
      mkdir -p $out/share/rime-greet/session-icons
      mark=$out/share/rime-greet/session-icons/rime-safe-graphics.svg
      [ "$(grep -o '{{accent}}' ${files + "/branding/ridge/templates/rime-symbol-small.svg.in"} | wc -l)" = 2 ]
      sed "s/{{accent}}/$subtext/g" ${files + "/branding/ridge/templates/rime-symbol-small.svg.in"} > $mark
      if grep -q '{{' $mark; then exit 1; fi
      [ "$(grep -o "fill=\"$subtext\"" $mark | wc -l)" = 2 ]
      sed -i "/^Exec=/a Icon=$mark" $d/rime-safe-graphics.desktop
      grep -qx "Icon=$mark" $d/rime-safe-graphics.desktop
      for f in hyprland niri rime-labwc rime-safe-graphics; do
        icon=$(sed -n 's/^Icon=//p' $d/$f.desktop)
        case "$icon" in /nix/store/*.svg) ;; *) echo "$f.desktop: Icon=$icon is not a store path" >&2; exit 1 ;; esac
        [ -s "$icon" ] || { echo "$f.desktop: $icon is missing or empty" >&2; exit 1; }
        grep -q '<svg' "$icon"
      done
      # One word per Exec (see rimeSessionWrapper).
      if grep -E '^Exec=.*[[:space:]]' $d/*.desktop; then exit 1; fi
      # Each session under its project's name (tests/test-rime-greet-sessions.sh), never a retired style name.
      [ "$(sed -n 's/^Name=//p' $d/hyprland.desktop $d/niri.desktop $d/rime-labwc.desktop $d/rime-safe-graphics.desktop)" \
        = "$(printf 'Hyprland\nniri\nlabwc\nRime Safe Graphics')" ]
      if grep -iE '^Name=Rime (Tiling|Scrolling|Floating)' $d/*.desktop; then exit 1; fi
    '';

  # ── Default applications in Rime's own sessions ─────────────────────────────────────────────────
  # Nothing declared these, so the first mimeinfo.cache on XDG_DATA_DIRS decided, and the Flatpak export dirs come
  # before the system profile there (nixpkgs' flatpak module adds them to environment.profiles at normal priority, the
  # system profile is mkAfter): a Flatpak disk-usage tool (Filelight) claiming inode/directory opened every folder.
  # One file per lowercased DesktopNames value of Rime's sessions (Hyprland; niri; labwc, which Safe Graphics is too),
  # in /etc/xdg: the MIME-apps spec reads $XDG_CONFIG_DIRS/<desktop>-mimeapps.list for each XDG_CURRENT_DESKTOP entry
  # before mimeapps.list, and both before any mimeinfo.cache. GLib (gio, GTK, the portal's OpenURI) and xdg-utils
  # 1.2.1 (xdg-open, which Rime Shell calls) both do. NOT /etc/xdg/mimeapps.list: that applies in every session and
  # outranks GNOME's own gnome-mimeapps.list (in the system profile's share/applications, a data dir), so folders in
  # GNOME would open in Thunar (checks.desktops-together-login, mutant global-defaults). Plasma and COSMIC keep theirs
  # only because nix/desktops repeats them in /etc/xdg, where a desktop's own file comes before mimeapps.list. The
  # user's ~/.config/mimeapps.list still comes first. Only types with an obvious handler this module installs, written
  # as shared-mime-info's canonical names (xdg-mime compares the string; checks.desktop asserts both).
  rimeSessionDefaults = {
    "inode/directory" = "thunar.desktop";
    "application/pdf" = "org.gnome.Evince.desktop";
    "image/png" = "qimgv.desktop";
    "image/jpeg" = "qimgv.desktop";
    "image/gif" = "qimgv.desktop";
    "image/webp" = "qimgv.desktop";
    "audio/mpeg" = "mpv.desktop";
    "audio/flac" = "mpv.desktop";
    "video/mp4" = "mpv.desktop";
    "video/webm" = "mpv.desktop";
    "video/matroska" = "mpv.desktop";
  };
  rimeSessionMimeapps = lib.generators.toINI { } { "Default Applications" = rimeSessionDefaults; };

  # ── rime-greet: Rime's Quickshell greeter (files/desktop/rime-greet) ────────────────────────────
  # Read in place by the greeter, so its own files are store paths; helpers it calls use the stable
  # profile like everything else. The tree is rime-ridge-files' copy: files/desktop/rime-greet with the
  # Drift lockup in Rime Blue in place of the bootc image's chartreuse mark.
  rimeGreet = pkgs.runCommand "rime-greet" { } ''
    mkdir -p $out/share
    cp -r ${pkgs.rime.rime-ridge-files}/share/rime-greet $out/share/rime-greet
    chmod -R u+w $out
    g=$out/share/rime-greet
    substituteInPlace $g/sway-greet.conf \
      --replace-fail 'exec "qs -p /usr/share/rime-greet/shell.qml; swaymsg exit"' \
                     'exec "${lib.getExe' pkgs.quickshell "qs"} -p '"$g"'/shell.qml; ${lib.getExe' pkgs.sway "swaymsg"} exit"'
    sed -i "s|/usr/share/rime-greet|$g|g" $g/*.qml $g/sway-greet.conf $g/labwc-greet/*
    sed -i -f ${fhsToNixos} $g/*.qml $g/sway-greet.conf $g/labwc-greet/*
    grep -q '${sessionsDir}/\*.desktop' $g/GreetContext.qml
    grep -q 'bindsym --to-code Mod4+Mod1+s exec ${sw}/libexec/rime-screen-reader toggle' $g/sway-greet.conf
  '';

  # ── rime-keyring-login: the login password becomes the keyring's (Containerfile.base:3864-3905) ─
  # Run by pam_exec in greetd's auth stack. Python, with four FHS paths made explicit, and one name:
  # the "a daemon is already running, move nothing" guard matches /proc/PID/comm, and on NixOS the
  # daemon is a wrapGAppsHook wrapper's target, so its comm is ".gnome-keyring-" (".gnome-keyring-daemon-
  # wrapped", cut to 15 bytes), never "gnome-keyring-d". Unpatched, the guard never fires and the helper
  # renames keyring files under a live daemon. checks.desktop asserts the comm and the guard.
  keyringLogin = pkgs.runCommand "rime-keyring-login" { } ''
    mkdir -p $out/libexec
    cp ${files + "/system/libexec/rime-keyring-login"} $out/libexec/rime-keyring-login
    chmod u+w,+x $out/libexec/rime-keyring-login
    substituteInPlace $out/libexec/rime-keyring-login \
      --replace-fail '#!/usr/bin/python3' '#!${pkgs.python3}/bin/python3' \
      --replace-fail 'CHKPWD = "/usr/sbin/unix_chkpwd"' 'CHKPWD = "/run/wrappers/bin/unix_chkpwd"' \
      --replace-fail 'PROVIDER_FILE = "/usr/share/rime/secrets-provider"' \
                     'PROVIDER_FILE = "${rimeDesktopData}/share/rime/secrets-provider"' \
      --replace-fail 'GNOME_KEYRING_DAEMON = "/usr/bin/gnome-keyring-daemon"' \
                     'GNOME_KEYRING_DAEMON = "${pkgs.gnome-keyring}/bin/gnome-keyring-daemon"' \
      --replace-fail 'ctypes.CDLL("libcrypto.so.3")' 'ctypes.CDLL("${lib.getLib pkgs.openssl}/lib/libcrypto.so.3")' \
      --replace-fail 'if comm != "gnome-keyring-d":' 'if comm not in ("gnome-keyring-d", ".gnome-keyring-"):'
    ${pkgs.python3}/bin/python3 -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' \
      $out/libexec/rime-keyring-login
  '';

  # ── 50-rime-keymap: the system keymap reaches greetd's greeter host (files/system/systemd/rime-keymap-env)
  # NixOS writes /etc/X11/xorg.conf.d/00-keyboard.conf from services.xserver.xkb (graphical-desktop.nix),
  # the same file localectl writes on Fedora, so the generator runs unchanged; only its PATH is given.
  # Only the script is interpolated (`files + "/…"`), never `''${files}/…`: that copies the whole files/ tree
  # (11 MiB, bootc's Plymouth art included) into the store, and from this runtime script into every closure.
  # checks.size refuses a closure that holds the files/ tree (mutant files-tree-back).
  keymapGenerator = pkgs.writeShellScript "50-rime-keymap" ''
    export PATH=${lib.makeBinPath [ pkgs.coreutils pkgs.gnused ]}
    exec ${pkgs.bash}/bin/bash ${files + "/system/systemd/rime-keymap-env"}
  '';

  # niri's default config as the system offers it (sw/share/doc/niri/default-config.kdl, which rime-shell-firstrun
  # copies to ~/.config/niri/config.kdl on a machine that has none). Upstream's file, with ONE line changed: its
  # Mod+T spawns alacritty, every other terminal bind Rime ships runs rime-open-terminal (the default terminal,
  # Ghostty: terminal.nix; a new window in it when it already runs, else xdg-terminal-exec), so here it does too. Decided here rather than in rime-shell-firstrun, which bootc
  # shares: the file is NixOS's own build output, bootc is unchanged, and a user's existing config.kdl (a migrated
  # machine's) is theirs and is left alone (its Mod+T still works: terminal.nix installs Alacritty).
  # The build fails if upstream's line is not there exactly once, or if niri rejects the result.
  # checks.niri-default reads the file from the rime-vm toplevel; its mutant is upstream's file.
  niriDefaultConfig = pkgs.runCommand "rime-niri-default-config" { nativeBuildInputs = [ pkgs.niri ]; } ''
    src=${pkgs.niri.doc}/share/doc/niri/default-config.kdl
    stock='Mod+T hotkey-overlay-title="Open a Terminal: alacritty" { spawn "alacritty"; }'
    [ "$(grep -cF "$stock" "$src")" = 1 ] || { echo "niri's default-config.kdl no longer has: $stock" >&2; exit 1; }
    mkdir -p $out/share/doc/niri
    awk -v stock="$stock" '
      { line = $0; sub(/^[ \t]+/, "", line) }
      line == stock { sub(/\{ spawn "alacritty"; \}/, "{ spawn \"/run/current-system/sw/libexec/rime-open-terminal\"; }"); sub(/: alacritty"/, "\"") }
      { print }
    ' "$src" > $out/share/doc/niri/default-config.kdl
    grep -F 'Mod+T hotkey-overlay-title="Open a Terminal" { spawn "/run/current-system/sw/libexec/rime-open-terminal"; }' \
      $out/share/doc/niri/default-config.kdl
    if grep -F 'spawn "alacritty"' $out/share/doc/niri/default-config.kdl; then exit 1; fi
    [ "$(diff "$src" $out/share/doc/niri/default-config.kdl | grep -c '^[<>]')" = 2 ]
    HOME=$TMPDIR niri validate --config $out/share/doc/niri/default-config.kdl
  '';

  # JetBrainsMono Nerd Font at the version the bootc image pins (Containerfile.core:1490, v3.5.1);
  # nixpkgs carries 3.5.0. rime-greet draws its text and its glyphs with this family.
  nerdFontJetBrainsMono = pkgs.nerd-fonts.jetbrains-mono.overrideAttrs (old: {
    version = "3.5.1+2.304";
    src = pkgs.fetchurl {
      url = "https://github.com/ryanoasis/nerd-fonts/releases/download/v3.5.1/JetBrainsMono.tar.xz";
      hash = "sha256-BNXo+QNpP53RPhb4Z+mUg05oHrPHLA0zencNzaCQEM8=";
    };
  });

  # PAM auth lines (login, which greetd substacks, and greetd itself) that can succeed without the
  # typed password rime-keyring-login reads. Containerfile.base:3880 refuses the same modules.
  passwordlessAuthLines = lib.filter
    (l: lib.hasPrefix "auth " l && lib.any (m: lib.hasInfix "/${m}.so" l) [
      "pam_fprintd" "pam_u2f" "pam_p11" "pam_pkcs11" "pam_sss" "pam_systemd_home" "pam_howdy"
      "pam_ssh_agent_auth" "pam_rssh" "pam_ussh" "pam_kanidm"
    ])
    (lib.concatMap (svc: lib.splitString "\n" config.security.pam.services.${svc}.text) [ "login" "greetd" ]);

  # The system keymap as the greeter host reads it (sway/labwc: XKB_DEFAULT_*), the same variables and
  # source file values rime-keymap-env writes; empty ones are left out, as that script does.
  greeterXkbEnv =
    let
      xkb = config.services.xserver.xkb;
      vars = lib.filterAttrs (_: v: v != "") {
        XKB_DEFAULT_LAYOUT = xkb.layout;
        XKB_DEFAULT_VARIANT = xkb.variant;
        XKB_DEFAULT_MODEL = xkb.model;
        XKB_DEFAULT_OPTIONS = xkb.options;
      };
    in
    lib.optionalString (vars != { }) ("${pkgs.coreutils}/bin/env "
      + lib.concatStrings (lib.mapAttrsToList (k: v: "${k}=${lib.escapeShellArg v} ") vars));

  # ... but the MACHINE's keymap is host.toml's, which rime-hostlayer apply writes to
  # /etc/X11/xorg.conf.d/00-keyboard.conf at every activation; the configuration's is only the default.
  # The installer2 OVMF run showed a gb install's greeter on English (US): the account password is typed there,
  # so a password with `"` or `@` could not be typed. When the greeter starts, the same generator the manager
  # runs (rime-keymap-env) is read; a layout there replaces all four configuration values.
  greeterKeymap = pkgs.writeShellScript "rime-greeter-keymap" ''
    env=$(${keymapGenerator} 2>/dev/null || true)
    case "$env" in
      *XKB_DEFAULT_LAYOUT=*)
        unset XKB_DEFAULT_LAYOUT XKB_DEFAULT_VARIANT XKB_DEFAULT_MODEL XKB_DEFAULT_OPTIONS
        while IFS= read -r kv; do
          case "$kv" in XKB_DEFAULT_[A-Z]*=*) export "$kv" ;; esac
        done <<< "$env" ;;
    esac
    exec "$@"
  '';

  # greetd's config exactly as the greetd module generates it (same derivation, same store path).
  greetdToml = (pkgs.formats.toml { }).generate "greetd.toml" config.services.greetd.settings;

  # The login barrier without network.target and remote-fs.target: systemd's own unit, rewritten by the script the
  # bootc image runs on Fedora's (files/scripts/rime-user-sessions-unit says what is kept and why). It replaces the
  # upstream unit instead of adding to it (see systemd.suppressedSystemUnits below), so it carries what nixpkgs sets
  # on the upstream one: X-RestartIfChanged=false (user.nix; a live switch must not restart the barrier).
  userSessionsUnit = pkgs.runCommand "rime-systemd-user-sessions" { } ''
    install -d $out/lib/systemd/system
    ${pkgs.bash}/bin/bash ${files + "/scripts/rime-user-sessions-unit"} \
      ${config.systemd.package}/example/systemd/system/systemd-user-sessions.service > unit
    sed '/^\[Service\]$/a X-RestartIfChanged=false' unit > $out/lib/systemd/system/systemd-user-sessions.service
    grep -qx 'X-RestartIfChanged=false' $out/lib/systemd/system/systemd-user-sessions.service
    grep -qx 'WantsMountsFor=/home /var/home' $out/lib/systemd/system/systemd-user-sessions.service
  '';

  # Firefox defaults: files/system/firefox/policies.json (dark UI, about:home) + rime-default-prefs.js.
  firefoxPolicies = (lib.importJSON (files + "/system/firefox/policies.json")).policies;

  # shell
  shellCfg = cfg.shell;
  shellPkg = shellCfg.package;

  # shell: what a compositor session execs once at start (bootc: /usr/libexec/rime-shell-autostart, exec'd from
  # files/desktop/hypr/rime/session.lua, the labwc autostart and the niri config). It runs rime-os's own
  # launcher unchanged and only supplies, by environment, what that launcher reads from Fedora paths:
  #   RIME_SHELL_DIR     the shell directory; the path contract in nix/pkgs/rime-shell.nix
  #   RIME_QML_DIR       the Rime.I18n module root (bootc: /usr/lib64/rime-shell/qml)
  #   RIME_SECRETS_START the login-keyring hand-over (bootc: /usr/libexec/rime-secrets-start)
  # PATH is set here, not inherited: the session's own PATH may not hold the system profile (session.lua sets
  # PATH to Fedora's directories), and the launcher needs pgrep, hypridle and quickshell from it.
  shellAutostart = pkgs.writeShellScriptBin "rime-shell-autostart" ''
    export RIME_SHELL_DIR="''${RIME_SHELL_DIR:-${shellPkg.shellDir}}"
    export RIME_QML_DIR="''${RIME_QML_DIR:-${shellPkg.qmlImportPath}}"
    export RIME_SECRETS_START="''${RIME_SECRETS_START:-${pkgs.rime.rime-libexec}/libexec/rime-secrets-start}"
    export QT_PLUGIN_PATH="${shellPkg.qtPluginPath}''${QT_PLUGIN_PATH:+:$QT_PLUGIN_PATH}"
    export PATH="${lib.makeBinPath shellPkg.runtimeDeps}:/run/wrappers/bin:/run/current-system/sw/bin''${PATH:+:$PATH}"
    # Run by bash, not executed: the file is 0644 in git (the image installs it with COPY --chmod=0755).
    exec ${pkgs.bash}/bin/bash ${pkgs.rime.rime-libexec}/libexec/rime-shell-autostart "$@"
  '';
in
{
  # The Drift-mark identity: os-release, icons, the boot splash artwork and its per-owner accent.
  imports = [ ./branding.nix ];

  options.rime.desktop = {
    enable = lib.mkEnableOption "Rime's desktop (sessions, Shell, portals)";

    extraSessions = lib.mkOption {
      type = lib.types.listOf lib.types.package;
      default = [ ];
      example = lib.literalExpression "[ pkgs.rime.rime-gaming-session ]";
      description = ''
        More login sessions for the greeter, besides Rime's own (Tiling, Scrolling, Floating, Safe
        Graphics). Each package carries share/wayland-sessions/<id>.desktop and passthru.providedSessions,
        like services.displayManager.sessionPackages. Gaming Mode is added here by the gaming area.
      '';
    };

    greeterUser = lib.mkOption {
      type = lib.types.str;
      default = "greetd";
      description = ''
        Account the greeter runs as. bootc's is `greetd` (Fedora's sysusers), and /var/lib/rime-greet on
        an existing machine belongs to it, so Rime keeps the name rather than NixOS's `greeter`.
      '';
    };

    # shell
    shell = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = cfg.enable;
        defaultText = lib.literalExpression "config.rime.desktop.enable";
        description = "Rime Shell (the bar, launcher, notifications and lock screen) and what it needs at run time.";
      };

      package = lib.mkOption {
        type = lib.types.package;
        default = pkgs.rime.rime-shell;
        defaultText = lib.literalExpression "pkgs.rime.rime-shell";
        description = "The Rime Shell package.";
      };

      autostart = lib.mkOption {
        type = lib.types.package;
        readOnly = true;
        default = shellAutostart;
        defaultText = lib.literalMD "a wrapper around rime-os's `rime-shell-autostart`";
        description = ''
          The command a compositor session runs once at start to bring up hypridle and Rime Shell
          (`''${autostart}/bin/rime-shell-autostart`, also on PATH as `rime-shell-autostart`). Idempotent.
        '';
      };
    };
  };

  config = lib.mkMerge [
    (lib.mkIf cfg.enable {
      assertions = [
        {
          # Containerfile.base:3803-3862: exactly one Secret Service, the one the login unlocks.
          assertion = !(config.services.oo7.enable or false);
          message = "rime.desktop: oo7 must stay off; Rime's login unlocks gnome-keyring (files/system/rime-secrets-provider).";
        }
        {
          # Containerfile.core:1392: the Accessible.* fix (quickshell 916a0dd) is in 0.3.2 and later.
          assertion = lib.versionAtLeast pkgs.quickshell.version "0.3.2";
          message = "rime.desktop: quickshell ${pkgs.quickshell.version} predates the accessibility fix Rime needs (>= 0.3.2).";
        }
        {
          # Containerfile.base:3014-3093: Rime's Hyprland config is Lua, validated against 0.57.
          assertion = lib.versionAtLeast hyprland.version "0.57";
          message = "rime.desktop: Hyprland ${hyprland.version} cannot read Rime's Lua config (needs >= 0.57).";
        }
        {
          # The keyring-login hook needs a typed password in the stack: pam_exec expose_authtok PROMPTS
          # when there is none, so a module that can succeed without one (fingerprint, token, homed,
          # sssd, ssh agent) would put a second password prompt in front of the login. bootc refuses the
          # same list in system-auth (Containerfile.base:3880). Read from the generated PAM text, so any
          # option that adds such a module (fprintd, u2f, p11, sssd, homed, howdy, ...) is caught.
          assertion = passwordlessAuthLines == [ ];
          message = "rime.desktop: the login stack can succeed without a typed password, so rime-keyring-login "
            + "would prompt for one: ${lib.concatStringsSep "; " passwordlessAuthLines}";
        }
      ];

      # ── Login: greetd running rime-greet in sway on VT 1 (files/desktop/rime-greet/greetd-config.toml) ─
      services.greetd = {
        enable = true;
        settings.default_session = {
          user = cfg.greeterUser;
          # rime-greet-session gives the greeter a session bus + accessibility bus, then execs sway.
          # --unsupported-gpu: sway exits on any machine where nvidia-drm binds without it (rime-logs 46).
          # The XKB_DEFAULT_* prefix: greetd does not pass the manager environment (where 50-rime-keymap
          # puts the keymap) to the greeter, measured in checks.desktop: show-environment had the keymap,
          # the greeter's sway did not. On NixOS the keymap is configuration (services.xserver.xkb), so
          # it is handed to the greeter host directly.
          # RIME_GREET_POWER_KEY=1: the greeter holds logind's handle-power-key lock and a short press of the power
          # key opens its power menu instead of powering off (GreetContext.qml "The power key at the login screen";
          # checks.greet-power-key). NixOS only: bootc's greeter (xdm_t) is not measured, so it does not set it.
          command = "${pkgs.coreutils}/bin/env RIME_GREET_POWER_KEY=1 ${greeterXkbEnv}${greeterKeymap} ${sw}/libexec/rime-greet-session ${lib.getExe pkgs.sway} --unsupported-gpu"
            + " -c ${rimeGreet}/share/rime-greet/sway-greet.conf";
        };
      };
      # ── The desktop <-> Gaming Mode one-shot (bootc files/system/units/50-rime-greetd-switch.conf) ─────
      # rime-session-select leaves /run/rime-greet/switch.toml (greetd's config + an [initial_session] for the
      # switching user); rime-greetd spends it at the next greetd start and writes RIME_GREETD_ARGS=--config <it>
      # to greetd.env. With no one-shot the variable is empty and greetd reads /etc/greetd/config.toml, which is
      # the module's own generated toml (bootc reads the same path). Without this the switch ends the session
      # and greetd shows the greeter again instead of starting the chosen session.
      environment.etc."greetd/config.toml".source = greetdToml;
      systemd.services.greetd.serviceConfig = {
        # Start the greeter as soon as greetd's job runs, as Fedora's greetd.service (Type=simple) does on bootc.
        # nixpkgs' module sets Type=idle, which holds the exec until systemd's job queue drains (up to 5 s plus 1 s):
        # over 30 boots of one NixOS laptop greetd opened the greeter's session 3-12 s after "Started greetd.service"
        # (median 6 s; bootc on another laptop: 0-1 s), and in the two boots with a full journal greetd exec'd in the same second
        # as "Startup finished", 6 s after it was started. idle exists so boot status text does not land on a text
        # greeter's VT (useTextGreeter); Rime's greeter is sway, which takes VT 1 in graphics mode, after
        # plymouth-quit-wait, on a `quiet` kernel command line.
        Type = lib.mkForce "simple";
        EnvironmentFile = "-/run/rime-greet/greetd.env";
        # rime-greet-wait-gpu first: with Type=simple the greeter's sway would otherwise start while the GPU driver is
        # still initialising (amdgpu is not in the initrd: on one laptop its card appeared a second after greetd's
        # job ran), on a firmware-framebuffer card the kernel is about to remove. It returns at once when a real
        # driver's card exists and gives up after 5 s.
        # The handover's `forget` last: a login screen's "drawn" marker left from before this start is not this
        # start's (rime-plymouth-handover, plymouth-quit below).
        ExecStartPre = [
          "-${pkgs.rime.rime-libexec}/libexec/rime-greet-wait-gpu"
          "-${pkgs.rime.rime-libexec}/libexec/rime-greetd"
          "-${pkgs.rime.rime-libexec}/libexec/rime-plymouth-handover forget ${cfg.greeterUser}"
        ];
        ExecStart = lib.mkForce "${lib.getExe config.services.greetd.package} $RIME_GREETD_ARGS";
      };
      # The login screen and every login no longer wait for NetworkManager (network.target) or remote-fs.target:
      # the barrier is userSessionsUnit above. A same-named systemd.services entry would only add a drop-in, and
      # After= cannot be taken away by one, so the upstream unit is suppressed and the rewritten one installed; the
      # multi-user.target.wants link nixpkgs copied for the upstream unit is dropped with it, so it is wanted here.
      # checks.fast-login boots with NetworkManager held and logs in (mutant: the ordering put back).
      systemd.suppressedSystemUnits = [ "systemd-user-sessions.service" ];
      systemd.packages = [ userSessionsUnit ];
      systemd.targets.multi-user.wants = [ "systemd-user-sessions.service" ];
      # ...and its shutdown half: systemd's barrier also made sessions stop before the network and remote mounts
      # did. This unit stops before both and ends the sessions then (files/system/units/rime-end-sessions.service).
      systemd.services.rime-end-sessions = {
        description = "Rime: end login sessions before the network at shutdown";
        after = [ "network.target" "remote-fs.target" ];
        wantedBy = [ "multi-user.target" ];
        # A live switch must not stop it (the script does nothing outside a shutdown anyway).
        restartIfChanged = false;
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
          ExecStart = "${pkgs.coreutils}/bin/true";
          ExecStop = "${pkgs.rime.rime-libexec}/libexec/rime-end-sessions";
        };
      };

      users.users.${cfg.greeterUser} = {
        isSystemUser = true;
        group = cfg.greeterUser;
        description = "Rime login screen";
        home = "/var/lib/rime-greet";
      };
      users.groups.${cfg.greeterUser} = { };
      systemd.tmpfiles.rules = [
        # The greeter's memory (last user/session, published wallpapers and accents). Z: a machine that
        # came from bootc carries it owned by Fedora's greetd uid, which NixOS numbers differently.
        "d /var/lib/rime-greet 0755 ${cfg.greeterUser} ${cfg.greeterUser} -"
        "Z /var/lib/rime-greet - ${cfg.greeterUser} ${cfg.greeterUser} -"
        # ...except wallpapers/, which root's rime-greet-wallpaper publishes into and the greeter only
        # reads (bootc tmpfiles: root:root). Without this the recursive Z above hands every published
        # wallpaper and accent to the greeter account at each boot. Parents are processed first, so
        # this runs after the Z above. (The directory itself is created by the libexec area.)
        "Z /var/lib/rime-greet/wallpapers - root root -"
        # Flatpak writes its own path into every launcher it exports: Exec=/usr/bin/flatpak run … on bootc Rime and
        # Fedora. A machine moved from bootc keeps those launchers (/var/lib/flatpak, and every home's
        # ~/.local/share/flatpak), NixOS has no /usr/bin/flatpak, and so the launcher, the dock and the menu started
        # nothing. One link makes every launcher work, whichever system wrote it.
        "L+ /usr/bin/flatpak - - - - /run/current-system/sw/bin/flatpak"
      ];
      # VARIANT_ID=rime (it picks the greeter's edition accent, GreetContext.qml:313-320) is set in branding.nix.

      environment.etc."systemd/system-environment-generators/50-rime-keymap".source = keymapGenerator;

      # ── Sessions ────────────────────────────────────────────────────────────────────────────────────
      services.displayManager.sessionPackages = lib.mkForce ([ rimeSessions ] ++ cfg.extraSessions);
      # The PATH Rime's Hyprland and labwc sessions set, as written into session.lua and the labwc autostart
      # (checks.desktops-eval reads it).
      system.build.rimeSessionPath = sessionPath;
      services.displayManager.defaultSession = "hyprland"; # niri.nix sets "niri" at mkDefault
      environment.etc."rime/wayland-sessions".source =
        "${config.services.displayManager.sessionData.desktops}/share/wayland-sessions";

      programs.hyprland.enable = true; # 0.57 + xdg-desktop-portal-hyprland
      # The Hyprland session execs start-hyprland directly, as bootc does, and never goes through UWSM. The option
      # stays at the package's own default (true) only because false is a different derivation: Hyprland
      # would be rebuilt from source instead of coming from the binary cache.
      programs.hyprland.withUWSM = true;
      programs.niri.enable = true;
      programs.labwc.enable = true;

      environment.pathsToLink = [
        "/libexec"
        "/share/rime"
        "/share/rime-greet"
        "/share/rime-shell"
        "/share/backgrounds"
        # size: documentation.doc is off (base.nix), so share/doc is not linked; these two are (see niri.doc below).
        "/share/doc/niri"
        "/share/doc/labwc"
      ];

      # ── Keyring: the password typed at the login screen opens it (Containerfile.base:3767-3905) ───
      # services.gnome.gnome-keyring enables pam_gnome_keyring in `login`; greetd's stack is
      # `auth substack login` / `session include login`, so that is the stack greetd uses.
      # (security.pam.services.greetd.enableGnomeKeyring would do nothing: greetd has useDefaultRules = false.)
      services.gnome.gnome-keyring.enable = true;
      # rime-keyring-login runs right after the password was checked (inside the login substack) and
      # renames an existing default keyring to `login` when that password opens it. The daemon starts
      # only in the session phase (auto_start), so the rename always happens before it reads the files.
      security.pam.services.greetd.rules.auth.rime-keyring-login = {
        order = config.security.pam.services.greetd.rules.auth.login.order + 50;
        control = "optional";
        modulePath = "${pkgs.pam}/lib/security/pam_exec.so";
        # Never `stdout`: pam_exec would hand it to the greeter as a message.
        args = [ "quiet" "expose_authtok" "${keyringLogin}/libexec/rime-keyring-login" ];
      };
      # The session itself runs `gnome-keyring-daemon --start --components=secrets` (#103: without it
      # the PAM-started daemon exits ~2 min after login). That is rime-secrets-start, which
      # rime-shell-autostart runs from every Rime session; both are rime-libexec scripts.

      # ── Portals (files/system/xdg-desktop-portal/*-portals.conf) ──────────────────────────────────
      xdg.portal = {
        enable = true;
        extraPortals = [
          pkgs.xdg-desktop-portal-gtk
          pkgs.xdg-desktop-portal-gnome
          pkgs.xdg-desktop-portal-wlr
        ];
        config = {
          hyprland = {
            default = [ "hyprland" "gtk" ];
            "org.freedesktop.impl.portal.ScreenCast" = [ "hyprland" ];
            "org.freedesktop.impl.portal.Screenshot" = [ "hyprland" ];
            "org.freedesktop.impl.portal.Secret" = [ "gnome-keyring" ];
          };
          labwc = {
            default = [ "gtk" ];
            "org.freedesktop.impl.portal.ScreenCast" = [ "wlr" ];
            "org.freedesktop.impl.portal.Screenshot" = [ "wlr" ];
            "org.freedesktop.impl.portal.Secret" = [ "gnome-keyring" ];
            "org.freedesktop.impl.portal.Inhibit" = [ "none" ];
          };
          niri = {
            default = lib.mkForce [ "gtk" "gnome" ]; # niri.nix says gnome first; Rime prefers gtk
            "org.freedesktop.impl.portal.ScreenCast" = [ "gnome" ];
            "org.freedesktop.impl.portal.Screenshot" = [ "gnome" ];
            "org.freedesktop.impl.portal.Secret" = [ "gnome-keyring" ];
          };
        };
      };

      # ── Audio: PipeWire + WirePlumber + pulse (Containerfile.core:1366) ───────────────────────────
      security.rtkit.enable = true;
      services.pipewire = {
        enable = true;
        alsa.enable = true;
        # size: 32-bit ALSA (pkgsi686Linux.pipewire) is gaming.nix's; bootc's image had no i686 audio (docs/nixos/closure.md).
        pulse.enable = true;
        wireplumber.enable = true;
        # No X11 bell. nixpkgs builds libpipewire-module-x11-bell and pipewire.conf loads it whenever an X display
        # answers (Xwayland). When Xwayland goes away at logout the module's X I/O error handler crashes pipewire
        # (SEGV in libspa-support, a core dump at every shutdown). The bootc image never installed the module.
        extraConfig.pipewire."90-rime-no-x11-bell"."context.properties"."module.x11.bell" = false;
      };

      # ── Input methods: fcitx5 (Containerfile.core:1786-1814) ──────────────────────────────────────
      # Wayland frontend: only XMODIFIERS is exported (GTK/QT_IM_MODULE on Wayland break native input),
      # which is exactly the bootc choice. The Rime sessions start fcitx5 themselves.
      i18n.inputMethod = {
        enable = true;
        type = "fcitx5";
        fcitx5 = {
          waylandFrontend = true;
          addons = with pkgs; [
            fcitx5-gtk
            qt6Packages.fcitx5-chinese-addons
            fcitx5-hangul
            fcitx5-anthy
            fcitx5-m17n
            qt6Packages.fcitx5-configtool
          ];
        };
      };

      # ── Fonts (Containerfile.core:1490-1501, 2011-2031) ───────────────────────────────────────────
      fonts = {
        enableDefaultPackages = true;
        packages = with pkgs; [
          nerdFontJetBrainsMono
          jetbrains-mono
          noto-fonts
          noto-fonts-cjk-sans
          noto-fonts-cjk-serif
          noto-fonts-color-emoji
          liberation_ttf
          dejavu_fonts
        ];
      };

      # ── Network, Bluetooth, printing, scanning (Containerfile.core:1607-1780, 1940-1990) ──────────
      networking.networkmanager = {
        enable = true;
        # vpnc: removed from nixpkgs as insecure (on bootc F45 obsoleted it too, Containerfile.core:1979).
        # size: openconnect without the GNOME auth dialog, as Fedora's NetworkManager-openconnect (no -gnome subpackage
        # on bootc); the dialog is the only webkitgtk 4.1 user, 176 MiB (docs/nixos/closure.md).
        plugins = with pkgs; [ networkmanager-openvpn (networkmanager-openconnect.override { withGnome = false; }) ];
      };
      hardware.bluetooth.enable = true;
      services.blueman.enable = true;
      rime.earbuds.enable = lib.mkDefault true;
      services.printing = {
        enable = true; # socket-activated by default on NixOS (cups.socket), as on bootc
        drivers = with pkgs; [ gutenprint hplip ];
      };
      services.avahi = {
        enable = true;
        nssmdns4 = true; # .local printer discovery (authselect with-mdns4 on bootc)
        # rime-remoted publishes _rime-remote._tcp with avahi-publish-service (user services)
        settings.publish = {
          disable-publishing = false;
          disable-user-service-publishing = false;
          publish-addresses = true;
        };
      };
      hardware.sane = {
        enable = true;
        extraBackends = [ pkgs.sane-airscan ];
      };

      # ── Power, sensors, devices ─────────────────────────────────────────────────────────────────────
      # No power-profiles-daemon (docs/nixos/desktops.md D6): rimed serves its D-Bus API itself, so every desktop's
      # power control drives Rime's tiers and nothing else writes platform_profile/EPP. Forced: GNOME and Plasma
      # turn it on by default.
      services.power-profiles-daemon.enable = lib.mkForce false;
      services.thermald.enable = true;
      # Only with thermald: these lines alone would make a unit of it, without a program to run.
      systemd.services.thermald = lib.mkIf config.services.thermald.enable {
        # thermald is Intel-only and restarts on failure: skip it cleanly elsewhere (10-rime-intel-only.conf).
        serviceConfig.ExecCondition =
          "${pkgs.bash}/bin/sh -c '${pkgs.gnugrep}/bin/grep -q GenuineIntel /proc/cpuinfo'";
        # A virtual machine exposes the host's GenuineIntel but no thermal sensors, and thermald exits 1 ("No thermal
        # sensors found") there: real hardware only, skipped rather than failed.
        unitConfig.ConditionVirtualization = "no";
        # Kept stopped while rimed holds the CPU's power limits (bootc: files/system/units/20-rime-cpu-limits.conf).
        # Not a runtime mask: NixOS units are in /etc, which outranks a mask in /run. Nothing holds the file in a
        # system without rimed.
        unitConfig.ConditionPathExists = "!/run/rimed/cpu-limits-held";
      };
      services.upower.enable = true;
      services.udisks2.enable = true;
      services.gvfs.enable = true;
      services.fwupd.enable = true;
      services.geoclue2.enable = true;
      services.switcherooControl.enable = true;
      services.hardware.bolt.enable = true;
      hardware.sensor.iio.enable = true;
      programs.dconf.enable = true;

      # ── Accessibility: Orca + the AT-SPI bus the greeter publishes on (Containerfile.core:1815) ──
      services.gnome.at-spi2-core.enable = true;
      services.orca.enable = true;
      # Orca starts in GNOME and Plasma, or for a live session whose user asked through Rime's switch, and nowhere else.
      # GNOME's settings daemon (gsd-a11y-settings, manage_orca) answers screen-reader-enabled=true at every GNOME
      # start with StartUnit and, independently of it, a persistent EnableUnitFilesWithFlags (gnome-settings-systemd.c:
      # two separate D-Bus calls; a failed enable is only a warning): links in ~/.config/systemd/user (orca.service and
      # graphical-session.target.wants/orca.service) that point into the store. orca.service is
      # WantedBy=graphical-session.target, so from then on every graphical session of that user started a reader:
      # Rime's Hyprland, and COSMIC, where cosmic-session runs its own orca and the two `orca --replace` replaced each
      # other until the unit's restart limit. Plasma's own switch is the same enable and start of this unit (kded's
      # screenreader module), so the unit runs there too. A skipped unit is inactive with Result=exec-condition.
      # checks.desktops-screen-reader-{gnome,kde,cosmic}.
      systemd.user.services.orca = {
        overrideStrategy = "asDropin";
        serviceConfig.ExecCondition = "${orcaCondition}";
      };
      systemd.user.services.rime-screen-reader-session = {
        description = "Stop the screen reader Rime's switch started when the session that asked for it ends";
        partOf = [ "orca.service" ];
        after = [ "orca.service" ];
        unitConfig.ConditionUser = "!@system";
        serviceConfig = {
          ExecStart = screenReaderSession;
          SyslogIdentifier = "rime-screen-reader-session";
        };
      };
      # The links that enable leaves behind, removed when the user manager starts: the one that replaces the
      # system's orca.service with one build of it (a garbage collection breaks it), a wants link to another Orca
      # build than the system's, and the wants link unless the user has the reader on. With Plasma installed the wants
      # link stays and is moved to the system's build.
      systemd.user.services.rime-screen-reader-links = {
        description = "Remove the Orca links GNOME left in the user's systemd configuration";
        wantedBy = [ "default.target" ];
        before = [ "orca.service" ];
        unitConfig.ConditionUser = "!@system";
        serviceConfig = {
          Type = "oneshot";
          ExecStart = screenReaderLinks;
          # `journalctl --user -t rime-screen-reader-links`. A oneshot this short often exits before the journal
          # attributes its lines to the unit, so a query by unit misses some of them.
          SyslogIdentifier = "rime-screen-reader-links";
        };
      };
      services.speechd.enable = true;
      # size: espeak-ng without MBROLA, as bootc ships it (no mbrola voices on Fedora); mbrola-voices is 645 MiB.
      services.speechd.package = pkgs.speechd.override { espeak = pkgs.espeak-ng.override { mbrolaSupport = false; }; };

      # ── Text consoles are kmscon (Containerfile.base "Text consoles are kmscon on Fedora 45", rime-os #125) ──
      # Fedora 45's preset makes kmsconvt@ the autovt@, so Ctrl+Alt+F2..F6 open kmscon; the NixOS module does the
      # same (autovt@ alias, getty@ suppressed). The keyboard follows the configured layout: on NixOS that is
      # services.xserver.xkb (what the installer writes), handed to kmscon with useXkbConfig, the declarative
      # counterpart of bootc's 50-rime-keymap XKB_DEFAULT_* and localed. greetd owns VT 1: the NixOS greetd unit
      # conflicts with getty@tty1 only, so it is made to conflict with kmscon's tty1 instance too (bootc checks
      # Fedora's greetd.service for both).
      services.kmscon = {
        enable = true;
        useXkbConfig = true;
      };
      systemd.services.greetd.conflicts = lib.mkIf config.services.greetd.enable [ "kmsconvt@tty1.service" ];

      # ── Boot splash (Containerfile.rime:265-312; bootc kargs.d `quiet splash`) ────────────────────
      # The theme (the Drift mark and its accents) is chosen in branding.nix.
      boot.plymouth.enable = true;
      # A splash that stops answering must not hold the boot. plymouth-read-write (Before=sysinit.target) has no
      # timeout of its own, plymouth-quit-wait has none at all (TimeoutSec=0) and greetd starts after it: a plymouthd
      # that never answers its socket left hosted run 41450212626's desktop check with no sysinit.target, and on a
      # machine would hold the splash until the default 90 s and then the greeter forever. Each client unit is bounded,
      # and one that does not finish stops plymouthd (SIGKILL, by its pid file: a stopped process ignores SIGTERM), so
      # the boot and the greeter go on without a splash. checks.desktop-plymouth-stuck freezes plymouthd to prove it.
      systemd.services.plymouth-read-write.serviceConfig = plymouthBounded "15s";
      systemd.services.plymouth-quit-wait.serviceConfig = plymouthBounded "60s";
      # Draw on the firmware framebuffer from the first frame. plymouthd otherwise ignores simpledrm until its
      # DeviceTimeout (8 s) runs out, and no GPU driver is in the initrd (checks.kernel-boot-budget), so the splash
      # waited for the GPU driver in the real root: on a laptop with amdgpu it never drew at all (plymouth.debug,
      # "no displays available to show splash on", then quit 5 s later), and an encrypted disk's passphrase prompt
      # was not drawn for the first 8 s. The firmware framebuffer is the panel's native mode on a UEFI laptop; on a
      # 640x480, 800x600 or 1024x768 one plymouth still waits for the real driver (its drm plugin's own check).
      boot.plymouth.extraConfig = "UseSimpledrm=1";
      # The splash stays up while greetd starts and is handed to the login screen, never to the text console
      # (files/system/libexec/rime-plymouth-handover): greetd no longer waits for plymouth-quit-wait; greetd's PAM
      # session stack has plymouthd drop the display (below, after greetd has switched VT 1 to text mode, which the
      # display could not show while plymouthd held it); plymouth-quit ends the splash, keeping its last frame,
      # once the login screen has drawn. checks.seamless-boot samples the screen through all of it.
      services.greetd.greeterManagesPlymouth = true;
      systemd.services.plymouth-quit = {
        after = [ "greetd.service" ];
        serviceConfig = plymouthBounded "30s" // {
          ExecStart = [ "" "${pkgs.rime.rime-libexec}/libexec/rime-plymouth-handover quit ${cfg.greeterUser}" ];
        };
      };
      security.pam.services.greetd.rules.session.rime-plymouth-handover = {
        order = config.security.pam.services.greetd.rules.session.login.order + 50;
        control = "optional";
        modulePath = "${pkgs.pam}/lib/security/pam_exec.so";
        args = [ "quiet" "${pkgs.rime.rime-libexec}/libexec/rime-plymouth-handover" "deactivate" cfg.greeterUser ];
      };
      # nixpkgs' plymouth has the bootc image's crash on hide (files/system/src/plymouth/README.md): when the initrd
      # draws on simpledrm and the real DRM device comes up without a usable display, the script plugin (the Rime
      # theme) keeps a freed keyboard and plymouthd segfaults hiding the splash. Same patch as Containerfile.core.
      # Built against the initrd's systemd, as nixpkgs' default package is: plymouth's systemd-ask-password-plymouth
      # unit names that systemd's systemd-tty-ask-password-agent, and the initrd carries only the initrd's
      # (boot.initrd.systemd.storePaths). Built against pkgs.systemd, the unit named a binary the initrd does not have:
      # "Forward Password Requests to Plymouth" failed (status 203/EXEC) at the first passphrase request, while the
      # console agent stays off whenever plymouthd runs, so nothing could answer an encrypted disk's prompt
      # (checks.seamless-boot-luks; measured in the shipped initrd: the unit names systemd-262 avshcbcr..., the initrd
      # carries systemd-262 6qqq5prq...).
      boot.plymouth.package = (pkgs.plymouth.override { systemd = config.boot.initrd.systemd.package; }).overrideAttrs (old: {
        patches = (old.patches or [ ]) ++ [ (files + "/system/src/plymouth/plymouth-keyboard-removed-handler.patch") ];
      });
      # `splash` itself comes from boot.plymouth (nixpkgs' plymouth module adds it): naming it here as well put
      # `splash splash` on every boot entry (installer2, checks.installer-polish-eval).
      boot.kernelParams = [ "quiet" ];
      boot.consoleLogLevel = lib.mkDefault 3;

      # ── Flatpak + Flathub (files/system/units/rime-flathub-setup.service) ─────────────────────────
      services.flatpak.enable = true;
      # (/usr/bin/flatpak, for launchers exported on bootc Rime, is linked in systemd.tmpfiles.rules above.)
      environment.etc."flatpak/flathub.flatpakrepo".source = files + "/system/flatpak/flathub.flatpakrepo";
      systemd.services.rime-flathub-setup = {
        description = "Rime OS: register the Flathub Flatpak remote (first boot)";
        documentation = [ "https://flathub.org" ];
        wantedBy = [ "multi-user.target" ];
        wants = [ "network-online.target" ];
        after = [ "network-online.target" ];
        unitConfig = {
          ConditionPathExists = [ "!/var/lib/flatpak/.rime-flathub-added" "/etc/flatpak/flathub.flatpakrepo" ];
          StartLimitIntervalSec = "20min";
          StartLimitBurst = 10;
        };
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
          ExecStart = "${lib.getExe pkgs.flatpak} remote-add --if-not-exists --system flathub /etc/flatpak/flathub.flatpakrepo";
          ExecStartPost = "${pkgs.coreutils}/bin/touch /var/lib/flatpak/.rime-flathub-added";
          Restart = "on-failure";
          RestartSec = "60s";
          TimeoutStartSec = "2min";
        };
      };

      # ── Browser, terminal, default apps, theme (Containerfile.base:566-631, 2566) ─────────────────
      programs.firefox = {
        enable = true;
        policies = firefoxPolicies;
        # the bootc prefs file sets these with pref() (user may change them), so not locked; the
        # homepage and pinned tiles already come from policies.json with Status "default".
        preferencesStatus = "default";
        preferences."startup.homepage_override_url" = "";
      };
      xdg.mime = {
        enable = true;
        defaultApplications = {
          "x-scheme-handler/http" = "firefox.desktop";
          "x-scheme-handler/https" = "firefox.desktop";
          "x-scheme-handler/about" = "firefox.desktop";
          "x-scheme-handler/unknown" = "firefox.desktop";
          "text/html" = "firefox.desktop";
          "application/xhtml+xml" = "firefox.desktop";
        };
      };
      # The terminal (Ghostty, Alacritty, xdg-terminal-exec, $TERMINAL) is nix/modules/terminal.nix.
      # Rime's session-only environment (QT_QPA_PLATFORMTHEME=qt6ct, ELECTRON_OZONE_PLATFORM_HINT=auto) is set by the
      # wrapper each of Rime's own sessions runs (rimeSessionWrapper), not globally: COSMIC sets qt5ct and does not
      # evaluate with both, and Plasma must not be themed by qt6ct (docs/nixos/desktops.md D7).
      environment.etc = {
        # bootc: /etc/gtk-{3,4}.0/settings.ini. nixpkgs' GTK is built with sysconfdir = its own store
        # path, so /etc/gtk-N.0 is never read; GTK also reads $XDG_CONFIG_DIRS/gtk-N.0, and NixOS sets
        # XDG_CONFIG_DIRS=/etc/xdg. Under Hyprland there is no settings daemon, so this is what makes
        # GTK apps dark by default.
        "xdg/gtk-3.0/settings.ini".source = files + "/system/gtk/gtk-3.0-settings.ini";
        "xdg/gtk-4.0/settings.ini".source = files + "/system/gtk/gtk-4.0-settings.ini";
        # The file names qt6ct's dark palette by its bootc path, /usr/share/qt6ct, which NixOS does not have: qt6ct
        # then kept Qt's light default palette in Rime's sessions. Here it names the same palette at a path in /etc,
        # because qt6ct copies this file into ~/.config/qt6ct/qt6ct.conf the first time a Qt app starts and reads only
        # that copy afterwards: a store path there would point at a qt6ct that a later generation and a garbage
        # collection remove. The build fails if the palette is not in the qt6ct this system installs.
        "xdg/qt6ct/qt6ct.conf".source = pkgs.runCommand "qt6ct.conf" { } ''
          substitute ${files + "/system/qt6ct/qt6ct.conf"} $out \
            --replace-fail /usr/share/qt6ct/colors/darker.conf /etc/xdg/qt6ct/colors/darker.conf
        '';
        "xdg/qt6ct/colors/darker.conf".source = pkgs.runCommand "qt6ct-darker.conf" { } ''
          palette=${pkgs.qt6Packages.qt6ct}/share/qt6ct/colors/darker.conf
          grep -q '^active_colors=' "$palette"
          cp "$palette" $out
        '';
        "mpv/mpv.conf".source = files + "/desktop/mpv/mpv.conf";
        # Default applications in Rime's own sessions (rimeSessionMimeapps above).
        "xdg/hyprland-mimeapps.list".text = rimeSessionMimeapps;
        "xdg/niri-mimeapps.list".text = rimeSessionMimeapps;
        "xdg/labwc-mimeapps.list".text = rimeSessionMimeapps;
      };
      programs.dconf.profiles.user.databases = [
        { settings."org/gnome/desktop/interface" = { color-scheme = "prefer-dark"; gtk-theme = "Adwaita"; }; }
      ];

      # ── What the sessions call (Containerfile.core:1366-1383, 1649-1662) ──────────────────────────
      environment.systemPackages = with pkgs; [
        rimeDesktopData
        rimeGreet
        pkgs.rime.rime-libexec # the session helpers, at ${sw}/libexec (see the header)
        # size: documentation.doc is off (base.nix), but the scripts read these two files from share/doc:
        # rime-shell-firstrun seeds niri's default-config.kdl (Rime's copy of it: niriDefaultConfig above),
        # rime-input-apply reads labwc's rc.xml.all.
        niriDefaultConfig
        labwc.doc
        mate-polkit # polkit agent: ${sw}/libexec/polkit-mate-authentication-agent-1 (session.lua:43)
        at-spi2-core # at-spi-bus-launcher / at-spi2-registryd for rime-greet-session

        quickshell
        sway # the greeter host only; not offered as a session
        xwayland-satellite
        foot # Safe Graphics' terminal (software rendering); Ghostty and Alacritty are terminal.nix's
        hyprlock
        hypridle
        hyprsunset
        hyprshot
        hyprland-guiutils # bootc builds hyprland-qtutils for this: Hyprland's dialogs + ANR manager
        grimblast
        awww
        matugen
        playerctl
        brightnessctl
        wl-clipboard
        slurp
        wtype
        cliphist
        libnotify
        lm_sensors
        cava
        wf-recorder
        imagemagick
        qt6Packages.qt6ct
        mpv
        mpvScripts.mpris
        xdg-user-dirs
        xdg-utils
        gammastep
        jq
        kanshi
        wlr-randr
        wlopm
        bazaar
        thunar
        thunar-volman
        thunar-archive-plugin
        evince
        qimgv
        _7zz
        unzip
        unar
        xarchiver
        btop
        qalculate-gtk
        fastfetch
        pavucontrol
        gparted
        networkmanagerapplet # nm-connection-editor
        bluez-tools
        simple-scan
        libsecret
        adwaita-icon-theme
      ];
    })

    # shell
    (lib.mkIf shellCfg.enable {
      environment.systemPackages = [
        shellPkg
        shellCfg.autostart
        # The shell calls ~15 rime-os helpers (rime-switcher, rime-session-select, rime-greet-wallpaper, ...)
        # through ${shellPkg.shellDir}'s rewritten /run/current-system/sw/libexec paths.
        pkgs.rime.rime-libexec
        # Icons the shell resolves through Quickshell.iconPath (app icons fall back to hicolor/Adwaita).
        pkgs.adwaita-icon-theme
        pkgs.hicolor-icon-theme
        pkgs.qt6.qtimageformats # see QT_PLUGIN_PATH below
      ]
      ++ shellPkg.runtimeDeps;

      # The path contract (nix/pkgs/rime-shell.nix): /run/current-system/sw/share/rime-shell must exist and
      # /run/current-system/sw/libexec must hold rime-os's helpers.
      # /share/hyprshade: the colour-filter picker lists /usr/share/hyprshade/shaders (rewritten to the profile;
      # QuickSettings.qml shaderPaths). Nothing else links it, so without this the system shaders vanish silently.
      environment.pathsToLink = [
        "/share/rime-shell"
        "/libexec"
        "/share/hyprshade"
      ];

      # `rime shell` (rimed/rime/src/main.rs) and the launcher read it; sessions that bypass the wrapper still agree.
      environment.sessionVariables.RIME_SHELL_DIR = shellPkg.shellDir;
      # The product sessions (session.lua, the labwc autostart, niri) exec the profile's libexec/rime-shell-autostart,
      # not the `autostart` wrapper above, so the wrapper's QT_PLUGIN_PATH (qtimageformats: webp/tiff wallpapers) has
      # to reach them through the session environment: the profile's Qt plugin dir, with qtimageformats linked in.
      environment.profileRelativeSessionVariables.QT_PLUGIN_PATH = [ "/${pkgs.qt6.qtbase.qtPluginPrefix}" ];

      # The shell's text uses both family names: "JetBrains Mono" and "JetBrainsMono Nerd Font" (icon glyphs).
      fonts.packages = [
        pkgs.jetbrains-mono
        nerdFontJetBrainsMono # size: the 3.5.1 pin above, not nixpkgs' 3.5.0 (one Nerd Font, 229 MiB saved)
      ];

      # The lock screen authenticates with PamContext { config: "system-auth" } (src/windows/Lockscreen.qml).
      # Fedora ships /etc/pam.d/system-auth; NixOS does not, and an unknown service falls through to "other",
      # which denies: the user could never unlock. This declares it with NixOS's default (pam_unix) rules.
      security.pam.services.system-auth = { };

      # org.rimeos.shell.agent.policy is read from the system profile's share/polkit-1/actions.
      security.polkit.enable = lib.mkDefault true;

      # Quickshell.Services.UPower (battery, power profiles) talks to the upower daemon.
      services.upower.enable = lib.mkDefault true;
    })
  ];
}
