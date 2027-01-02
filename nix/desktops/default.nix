# Rime's other desktops (docs/nixos/desktops.md §2): one entry per desktop, read by
#
#   nix/modules/desktops.nix      options rime.desktops.<id>.enable; applies `config` and the session packages
#   nix/catalogue/catalogue.nix   one class 1 feature per entry (group "desktop") plus a toggle per id and alias
#   nix/release/variants.nix      the release variants: every subset of the features, so any combination of desktops
#                                 (D3, superseded 2026-12-14)
#   nix/release/floors.nix        the disk floor of each published variant (base + the measured deltas, D14)
#
# Pure data at the top level (no pkgs): the catalogue imports this file and reads only title/summary/aliases.
#
#   title         what `rime` prints ("GNOME is installed")
#   summary       one line for `rime search` / `rime info`
#   aliases       more catalogue names for the same desktop
#   sessions      pkgs -> the session packages for rime.desktop.extraSessions (desktop.nix mkForces the display
#                 manager's sessionPackages, so a desktop module's own entry never reaches the greeter)
#   sessionIds    the session file ids those packages provide (= passthru.providedSessions; checks.desktops-eval)
#   desktopNames  the session file's DesktopNames, which rime-greet passes as XDG_CURRENT_DESKTOP
#   delta         measured closure NAR bytes the desktop adds to its base system (2026-11-03, measure-sizes.txt);
#                 floors.nix turns it into the variant's disk floor. An entry without one fails checks.release-plan.
#   config        a NixOS module taking { config, lib, pkgs }, applied only while rime.desktops.<id>.enable is true
#
# Adding a desktop is one entry here plus its measured delta (the Xfce example in desktops.md §2).
let
  # COSMIC's session file with its Exec wrapped (one word: rime-greet runs `sh -lc <Exec>`, nix/modules/desktop.nix
  # rimeSessionWrapper), everything else in it as COSMIC ships it. COSMIC ships no logo in any of its packages or
  # repositories, so its glyph is COSMIC's own start-here icon (cosmic-icons' four rounded squares, the launcher's
  # symbol), filled white like the other desktops' marks and framed to 2..14 of its 16-unit canvas so it is drawn at
  # the size of the others. The build fails if the icon gains a colour, a class or a style the swap would miss.
  cosmicSession =
    pkgs:
    let
      # Rime's cursor (look.nix) unless the user's own profile already names one: COSMIC has no cursor setting of its
      # own and draws the theme XCURSOR_THEME names, for itself and every app it starts.
      # Qt's xdgdesktopportal theme, which follows the portal's colour scheme (COSMIC's mode: dark by default, light
      # when the user picks light). Not qt5ct, start-cosmic's fallback when CuteCosmic is missing (nixpkgs has none):
      # at every login cosmic-settings-daemon resets its Qt export and, doing so, creates an empty
      # ~/.config/qt6ct/qt6ct.conf, after which qt6ct never reads a system default and Qt apps were light (measured,
      # docs/nixos/desktops.md §12.17).
      start = pkgs.writeShellScript "rime-session-cosmic" ''
        export QT_QPA_PLATFORMTHEME=xdgdesktopportal
        export XCURSOR_THEME="''${XCURSOR_THEME:-${look.cursor.theme}}" XCURSOR_SIZE="''${XCURSOR_SIZE:-${toString look.cursor.size}}"
        exec ${pkgs.cosmic-session}/bin/start-cosmic "$@"
      '';
      glyph = "${pkgs.cosmic-icons}/share/icons/Cosmic/scalable/places/start-here-symbolic.svg";
    in
    pkgs.runCommand "rime-cosmic-session" { passthru.providedSessions = [ "cosmic" ]; passthru.sessionWrappers = [ start ]; } (''
      mkdir -p $out/share/wayland-sessions
      sed 's|^Exec=${pkgs.cosmic-session}/bin/start-cosmic$|Exec=${start}|' \
        ${pkgs.cosmic-session}/share/wayland-sessions/cosmic.desktop > $out/share/wayland-sessions/cosmic.desktop
      grep -qx 'Exec=${start}' $out/share/wayland-sessions/cosmic.desktop
      grep -qx 'DesktopNames=COSMIC' $out/share/wayland-sessions/cosmic.desktop
      [ "$(grep -c 'fill="#232323"' ${glyph})" = 4 ]
      [ "$(grep -o 'fill="[^"]*"' ${glyph} | sort -u | tr '\n' ' ')" = 'fill="#232323" fill="#808080" fill="none" fill="white" ' ]
      [ "$(grep -c 'viewBox="0 0 16 16"' ${glyph})" = 1 ]
      if grep -qE 'fill:|class=|style=|stroke' ${glyph}; then echo "${glyph} is no longer one flat colour" >&2; exit 1; fi
    '' + withSessionIcon "cosmic"
      "sed -e 's|fill=\"#232323\"|fill=\"#ffffff\"|g' -e 's|viewBox=\"0 0 16 16\"|viewBox=\"2 2 12 12\"|' ${glyph}");

  # A desktop's session file gets the logo the login screen draws beside its name: the file is copied into the session
  # package and named by Icon= (an absolute path; the greeter does no icon-theme lookup). Only the logo is copied,
  # never a reference to the package it came from, so a machine without the desktop carries neither. The entry must
  # have one group, so the appended Icon= lands in [Desktop Entry]. files/desktop/rime-greet/session-icons/README.md
  # lists the sources and licences. `logo` is a shell command printing the SVG.
  withSessionIcon = id: logo: ''
    f=$out/share/wayland-sessions/${id}.desktop
    [ "$(grep -c '^\[' $f)" = 1 ]
    grep -qx '\[Desktop Entry\]' $f
    if grep -q '^Icon=' $f; then echo "${id}.desktop already has an Icon=" >&2; exit 1; fi
    mkdir -p $out/share/rime-greet/session-icons
    ${logo} > $out/share/rime-greet/session-icons/${id}.svg
    grep -q '<svg' $out/share/rime-greet/session-icons/${id}.svg
    if grep -q /nix/store $out/share/rime-greet/session-icons/${id}.svg; then exit 1; fi
    sed -i "\$a Icon=$out/share/rime-greet/session-icons/${id}.svg" $f
    grep -qx "Icon=$out/share/rime-greet/session-icons/${id}.svg" $f
  '';

  # GNOME's entry as GNOME ships it, with its Exec wrapped, and GNOME's foot beside it: Adwaita's symbolic start-here
  # icon, a single-colour glyph drawn in Adwaita's dark grey for light backgrounds, filled white instead (the foot's
  # colour in GNOME's logo for dark backgrounds, gnome-control-center's gnome-logo-text-dark.svg). The build fails if
  # the icon ever uses any other colour, or a class or style a theme would colour, so the swap cannot leave part of it
  # dark.
  #
  # The wrapper waits for the user's systemd manager to own org.freedesktop.systemd1 on the session bus before GNOME
  # starts. gnome-session 50.1's init worker (gnome-session/leader-systemd.c) asks that name to StartUnit
  # gnome-session@gnome.target with G_DBUS_CALL_FLAGS_NO_AUTO_START, and g_error()s, aborting the session, when the
  # call fails. The worker's message never reaches the journal, so which g_error fired is read from that source, not
  # logged. On a first login the session's own connection is what socket-activates the user's dbus-broker, and the
  # broker answers that queued connection as soon as it is ready, while the manager attaches to the bus only after it
  # has processed dbus.service's readiness. When the manager was busy with the login's other user units the worker
  # won: the session aborted (SIGABRT in .gnome-session-init-worker-wrapped) and rime-greet came back
  # (CI 2026-12-15, checks desktop-lock-gnome and desktops-screen-reader-gnome: systemd-coredump logged the abort
  # 2.7 ms and 0.5 ms after `dbus-broker-launch: Ready`, and the manager's "Started D-Bus User Message Bus" came
  # 2.3 ms and 110 ms after that; in each of the 6 GNOME logins that started in those runs and their passing reruns,
  # the manager logged it 1.2 to 5.4 ms BEFORE the broker's Ready). GDM is not in this path.
  # gdbus wait watches the name (no race with its appearance); if it never comes, GNOME is started anyway and fails as
  # it would have, rather than the login hanging, and the fallback is logged to the journal (tag rime-session-gnome).
  # TryExec stays GNOME's own. checks.gnome-first-login delays the manager and holds all of
  # this. gnome-session 51.0 no longer lost that race when it was tried, but its worker still aborts on the same call.
  gnomeSession =
    pkgs:
    let
      foot = "${pkgs.adwaita-icon-theme}/share/icons/Adwaita/symbolic/places/start-here-symbolic.svg";
      start = pkgs.writeShellScript "rime-session-gnome" ''
        if ! ${pkgs.glib.bin}/bin/gdbus wait --session --timeout 30 org.freedesktop.systemd1; then
          msg="the user's systemd manager is not on the session bus after 30 s; starting GNOME anyway"
          echo "rime-session-gnome: $msg" >&2
          # greetd points the session's stdout and stderr at its VT, not the journal: without this a machine that hits
          # the fallback leaves no trace. The script has no errexit: a logger that cannot reach the journal does not
          # stop the login.
          ${pkgs.util-linux}/bin/logger -t rime-session-gnome -p user.warning -- "$msg"
        fi
        exec ${pkgs.gnome-session}/bin/gnome-session "$@"
      '';
    in
    pkgs.runCommand "rime-gnome-session" { passthru.providedSessions = [ "gnome" ]; passthru.sessionWrappers = [ start ]; } (''
      mkdir -p $out/share/wayland-sessions
      src=${pkgs.gnome-session.sessions}/share/wayland-sessions/gnome.desktop
      grep -qx 'Exec=${pkgs.gnome-session}/bin/gnome-session' $src
      sed 's|^Exec=${pkgs.gnome-session}/bin/gnome-session$|Exec=${start}|' $src > $out/share/wayland-sessions/gnome.desktop
      grep -qx 'Exec=${start}' $out/share/wayland-sessions/gnome.desktop
      [ "$(grep -c '^Exec=' $out/share/wayland-sessions/gnome.desktop)" = 1 ]
      grep -qx 'TryExec=${pkgs.gnome-session}/bin/gnome-session' $out/share/wayland-sessions/gnome.desktop
      grep -qx 'Name=GNOME' $out/share/wayland-sessions/gnome.desktop
      [ "$(grep -o 'fill="[^"]*"' ${foot} | sort -u)" = 'fill="#2e3436"' ]
      if grep -qE 'fill:|class=|style=|stroke' ${foot}; then echo "${foot} is no longer one flat colour" >&2; exit 1; fi
    '' + withSessionIcon "gnome" "sed 's|fill=\"#2e3436\"|fill=\"#ffffff\"|g' ${foot}");

  # Plasma's session file under the name the login screen shows, "KDE Plasma" (Plasma ships "Plasma (Wayland)"), and
  # without the translations of that wording (Name[xx]=); everything else in it as Plasma ships it. Its logo is
  # Breeze Dark's symbolic Plasma mark (start-here-kde-plasma-symbolic, 22 px): the chevron and dots in the one text
  # colour Breeze sets through a stylesheet, made white like the other desktops' marks. The artwork spans 3..19 of
  # its 22-unit canvas, so it is framed to 2..20 to be drawn at the size of the others; the 64 px artwork's coloured
  # dots shrink to a pixel or two at the picker's size. The build fails if the colour or the frame moves.
  plasmaSession =
    pkgs:
    let
      mark = "${pkgs.kdePackages.breeze-icons}/share/icons/breeze-dark/places/22/start-here-kde-plasma-symbolic.svg";
    in
    pkgs.runCommand "rime-plasma-session" { passthru.providedSessions = [ "plasma" ]; } (''
      src=${pkgs.kdePackages.plasma-workspace.sessions}/share/wayland-sessions/plasma.desktop
      [ "$(grep -c '^Name=' $src)" = 1 ]
      mkdir -p $out/share/wayland-sessions
      sed -e 's/^Name=.*/Name=KDE Plasma/' -e '/^Name\[/d' $src > $out/share/wayland-sessions/plasma.desktop
      grep -qx 'Name=KDE Plasma' $out/share/wayland-sessions/plasma.desktop
      grep -qx 'DesktopNames=KDE' $out/share/wayland-sessions/plasma.desktop
      grep -q '^Exec=.*/bin/startplasma-wayland$' $out/share/wayland-sessions/plasma.desktop
      [ "$(grep -c 'color: #fcfcfc;' ${mark})" = 1 ]
      [ "$(grep -c 'viewBox="0 0 22 22"' ${mark})" = 1 ]
      [ "$(grep -o 'style="[^"]*"' ${mark} | sort -u)" = 'style="fill:currentColor"' ]
      if grep -qE 'fill="|stroke|#[0-9a-fA-F]{3,6}' <(grep -v 'color: #fcfcfc;' ${mark}); then
        echo "${mark} is no longer one stylesheet colour" >&2; exit 1
      fi
    '' + withSessionIcon "plasma"
      "sed -e 's|color: #fcfcfc;|color: #ffffff;|' -e 's|viewBox=\"0 0 22 22\"|viewBox=\"2 2 18 18\"|' ${mark}");

  # Rime's look (look.nix: the accent, the colour scheme, the cursor and the wallpaper Rime's own sessions use). There is
  # one wallpaper, so a desktop's light and dark defaults both name it.
  look = import ./look.nix;
  inherit (look) wallpaper;

  # Plasma's global theme for Rime (docs/nixos/desktops.md §12.17): Breeze Dark's own defaults as this Plasma ships them,
  # with Rime's wallpaper and cursor, and Rime's wallpaper as a Plasma wallpaper package. Plasma applies a global
  # theme's defaults into the user's ~/.config/kdedefaults at the first login (startplasma), and that directory comes
  # before /etc/xdg, so a colour scheme or cursor in /etc/xdg alone would lose to Breeze's. The package has only its
  # defaults and preview; everything else (layouts, splash, lock and logout screens) falls back to Breeze, as every
  # global theme's missing files do (plasma-workspace's look-and-feel package structure). The build fails if Breeze
  # Dark's defaults stop saying what this replaces. The wallpaper package names the image Rime Shell shows by its
  # runtime path (Plasma's image packages may point outside themselves), so nothing is copied.
  plasmaLook =
    pkgs:
    let
      dark = "${pkgs.kdePackages.plasma-workspace}/share/plasma/look-and-feel/org.kde.breezedark.desktop";
      size = "3840x2543";
      citySize = "3258x2160";
    in
    pkgs.runCommand "rime-plasma-look" { nativeBuildInputs = [ pkgs.file ]; } ''
      p=$out/share/plasma/look-and-feel/org.rimeos.desktop
      mkdir -p $p/contents/previews
      grep -qx 'ColorScheme=BreezeDark' ${dark}/contents/defaults
      [ "$(grep -c '^Image=Next$' ${dark}/contents/defaults)" = 1 ]
      [ "$(grep -c '^cursorTheme=breeze_cursors$' ${dark}/contents/defaults)" = 1 ]
      sed -e 's/^Image=Next$/Image=Rime/' -e 's/^cursorTheme=breeze_cursors$/cursorTheme=${look.cursor.theme}/' \
        ${dark}/contents/defaults > $p/contents/defaults
      [ "$(diff ${dark}/contents/defaults $p/contents/defaults | grep -c '^>')" = 2 ]
      cp ${dark}/contents/previews/preview.png $p/contents/previews/preview.png
      cat > $p/metadata.json <<'EOF'
      {
        "KPackageStructure": "Plasma/LookAndFeel",
        "KPlugin": {
          "Authors": [ { "Name": "Rime OS" } ],
          "Category": "",
          "Description": "Breeze Dark with Rime Blue, Rime's wallpaper and Rime's cursor",
          "Id": "org.rimeos.desktop",
          "License": "GPLv2+",
          "Name": "Rime",
          "Website": "https://rimeos.com"
        }
      }
      EOF

      # $1 package directory and Id, $2 shown name, $3 picture size, $4 picture
      wallpaperPackage() {
        w=$out/share/wallpapers/$1
        mkdir -p $w/contents/images
        ln -s "$4" $w/contents/images/$3.jpg
        cat > $w/metadata.json <<EOF
      {
        "KPackageStructure": "Wallpaper/Images",
        "KPlugin": {
          "Authors": [ { "Name": "Rime OS" } ],
          "Id": "$1",
          "Name": "$2"
        }
      }
      EOF
      }
      file ${../../files/branding/wallpapers/rime-wallpaper-default.jpg} | grep -q ', ${size},'
      file ${../../files/branding/wallpapers/rime-wallpaper-city.jpg} | grep -q ', ${citySize},'
      wallpaperPackage Rime Rime ${size} ${wallpaper}
      wallpaperPackage RimeCity "Rime City" ${citySize} ${builtins.dirOf wallpaper}/city.jpg
    '';
in
{
  gnome = {
    title = "GNOME";
    summary = "The GNOME 50 desktop (GNOME Shell, Files, Settings), at the login screen beside Rime's sessions";
    aliases = [ ];
    sessions = pkgs: [ (gnomeSession pkgs) ];
    sessionIds = [ "gnome" ];
    desktopNames = [ "GNOME" ];
    delta = 1110685288;
    config =
      { pkgs, lib, ... }@args:
      let
        # kimpanel as extensions.gnome.org built it for THIS GNOME Shell. pkgs.gnomeExtensions is the newest build of
        # each extension across the last three GNOME releases: kimpanel 94 names shell-version 51 only, so GNOME 50
        # refused it (gnome-extensions info: OUT OF DATE), nothing owned org.kde.impanel, and fcitx5's candidate and
        # mode windows were never drawn: with Pinyin on, the letters went into a composition whose candidates nobody
        # could see. The per-version sets are keyed by UUID; evaluation fails when nixpkgs has none for the shell's
        # major version.
        kimpanel = pkgs."gnome${lib.versions.major pkgs.gnome-shell.version}Extensions"."kimpanel@kde.org";
      in
      lib.mkMerge [
        # The screen lock under rime-greet (desktops.md §12.4).
        (import ./gnome-lock.nix args)
        {
          services.desktopManager.gnome.enable = true;
          # D15: no network sharing surfaces on a rime-firewall machine; Rime is the app store; no first-run wizard
          # (the Rime installer already made the account).
          services.gnome.gnome-initial-setup.enable = false;
          services.gnome.gnome-remote-desktop.enable = false;
          services.gnome.rygel.enable = false;
          services.gnome.gnome-user-share.enable = false;
          environment.gnome.excludePackages = with pkgs; [ gnome-tour epiphany gnome-software ];
          # fcitx5 is Rime's one input method (i18n.inputMethod); GNOME shows its candidates through kimpanel.
          environment.systemPackages = [ kimpanel ];
          programs.dconf.profiles.user.databases = [
            {
              # rime@rimeos.org: Gaming and Update in Quick Settings (nix/integrations/gnome, nix/modules/integrations.nix).
              settings."org/gnome/shell".enabled-extensions = [
                kimpanel.extensionUuid
                pkgs.rime.rime-gnome-extension.passthru.uuid
              ];
              # Rime's wallpaper on the desktop and the lock screen, where nixpkgs' GNOME module would show the NixOS
              # artwork (its zz-nixos-defaults.gschema.override). A system dconf default, not a lock: the user's own
              # dconf database comes first in the profile, so a wallpaper picked in Settings still wins.
              settings."org/gnome/desktop/background" = {
                picture-uri = "file://${wallpaper}";
                picture-uri-dark = "file://${wallpaper}";
              };
              settings."org/gnome/desktop/screensaver".picture-uri = "file://${wallpaper}";
              # Rime's look (look.nix, docs/nixos/desktops.md §12.17): dark, as Rime's sessions already default to for every
              # GTK app (nix/modules/desktop.nix); GNOME's accent is one of a fixed set, so the one libadwaita itself
              # picks for Rime Blue; Rime's cursor. Each equals the value every session already reads from this
              # profile (Rime's default or GNOME's schema), so stating it here changes nothing outside GNOME.
              settings."org/gnome/desktop/interface" = {
                color-scheme = look.colorScheme;
                accent-color = look.gnomeAccent;
                cursor-theme = look.cursor.theme;
                cursor-size = lib.gvariant.mkInt32 look.cursor.size;
              };
              # Num Lock on when GNOME starts (docs/nixos/desktops.md §12.18): mutter starts with it off whatever the
              # keyboard's light says, so after a greeter that left the light on the keypad moved the cursor and a
              # password typed on it failed at the lock screen. With remember-numlock-state (GNOME's default, true)
              # mutter restores numlock-state at start and writes every change to the user's database, so a user who
              # turns it off keeps it off.
              settings."org/gnome/desktop/peripherals/keyboard".numlock-state = true;
            }
          ];
        }
      ];
  };

  kde = {
    title = "KDE Plasma";
    summary = "The KDE Plasma 6 desktop, at the login screen beside Rime's sessions";
    aliases = [ "plasma" ];
    sessions = pkgs: [ (plasmaSession pkgs) ];
    sessionIds = [ "plasma" ];
    desktopNames = [ "KDE" ];
    delta = 2424402376;
    config =
      { config, lib, pkgs, ... }:
      {
        services.desktopManager.plasma6.enable = true;
        environment.plasma6.excludePackages = [ pkgs.kdePackages.discover ];
        # Rime's look (look.nix, docs/nixos/desktops.md §12.17): Rime's global theme (plasmaLook: Breeze Dark, Rime's
        # wallpaper and cursor) and Rime Blue as the accent, which Plasma applies to the colour scheme at the first
        # login (startplasma: the scheme's hash is not yet in the user's kdeglobals). Defaults: System Settings writes a
        # user's own choice into ~/.config, which wins. Without colour groups this file changes nothing for a KDE app
        # in another session (KColorScheme reads only the colours).
        environment.systemPackages = [ (plasmaLook pkgs) ];
        # Num Lock on when KWin starts (docs/nixos/desktops.md §12.18): KWin reads [Keyboard] NumLock once at start
        # (0 on, 1 off, 2 leave; xkb.cpp), and with Plasma's default, 2, it starts with it off whatever the keyboard's
        # light says. System Settings > Keyboard writes a user's own choice to ~/.config/kcminputrc, which wins.
        environment.etc."xdg/kcminputrc".text = ''
          [Keyboard]
          NumLock=0
        '';
        environment.etc."xdg/kdeglobals".text = ''
          [General]
          AccentColor=${lib.concatMapStringsSep "," toString look.accentRgb}
          accentColorFromWallpaper=false

          [KDE]
          LookAndFeelPackage=org.rimeos.desktop
        '';
        # fcitx5 (Rime's i18n.inputMethod) as KWin's Wayland input method: KWin starts it, and Plasma's
        # Virtual Keyboard settings show it as chosen. A user's own ~/.config/kwinrc still wins.
        environment.etc."xdg/kwinrc".text = ''
          [Wayland]
          InputMethod=${config.i18n.inputMethod.package}/share/applications/org.fcitx.Fcitx5.desktop
        '';
        # D12: gnome-keyring is the one org.freedesktop.secrets; KWallet keeps its own API only.
        environment.etc."xdg/kwalletrc".text = ''
          [org.freedesktop.secrets]
          apiEnabled=false
        '';
        # D12: no pam_kwallet at the greeter. plasma6 puts it in `login`, and greetd's PAM substacks `login`, so it
        # started KWallet's daemon (ksecretd --pam-login) in every greetd login, Hyprland included. Plasma's own
        # screen locker (`kde`) keeps it.
        security.pam.services.login.kwallet.enable = lib.mkForce false;
        # KUnifiedPush's distributor is a user unit WantedBy graphical-session.target (its autostart entry says
        # X-systemd-skip), so it started in every graphical session once KDE was installed: GNOME, COSMIC and Rime's
        # Hyprland included (checks.desktops-together-login). Plasma imports XDG_CURRENT_DESKTOP=KDE into the user
        # manager before that target; other sessions import their own value. asDropin: the unit comes from the
        # package through the profile's share/systemd/user, not systemd.packages, so NixOS would otherwise write a
        # whole unit with no ExecStart over it (measured: "Service has no ExecStart=. Refusing.").
        systemd.user.services.kunifiedpush-distributor = {
          overrideStrategy = "asDropin";
          unitConfig.ConditionEnvironment = "XDG_CURRENT_DESKTOP=KDE";
        };
        # No file-content indexing until the user asks for it (desktops.md §12.14). Baloo indexed the whole home at
        # the first Plasma login (measured on a laptop: 809,481 files, a 548 MB index after 4 minutes, its two
        # processes at 728 and 604 MB RSS). kde-baloo.service starts only when this key is true
        # (kde-systemd-start-condition "baloofilerc:Basic Settings:Indexing-Enabled:true"); System Settings > Search
        # > File Search writes the user's own ~/.config/baloofilerc, which wins over this default.
        environment.etc."xdg/baloofilerc".text = ''
          [Basic Settings]
          Indexing-Enabled=false
        '';
        # Merkuro's contact widget started Akonadi at every Plasma login. nixpkgs' plasma6 turns programs.kde-pim on
        # (mkDefault), which installs Merkuro; its contact widget is a system tray item (X-Plasma-NotificationArea),
        # so Plasma's tray loads it, and it starts Akonadi with its own MariaDB (measured in the VM: plasmashell had
        # the widget and Akonadi's libraries mapped, then 17 processes, 1.3 GB RSS and most of the first minute's
        # journal warnings). Without Merkuro nothing started Akonadi in three minutes, nor did a KRunner search.
        # KMail, Kontact and Akonadi stay installed; opening one of them starts Akonadi.
        programs.kde-pim.merkuro = false;
        # Folders in Dolphin, as plasma-desktop's own kde-mimeapps.list says. That list sits in the system profile's
        # share/applications, a data dir, and nixpkgs' GNOME module puts a plain mimeapps.list naming Nautilus on every
        # session's XDG_DATA_DIRS, ahead of it: with GNOME installed too, xdg-mime and GLib (which read each data dir's
        # lists in turn) answered Nautilus inside Plasma. A config dir outranks every data dir
        # (checks.desktops-together-login).
        environment.etc."xdg/kde-mimeapps.list".text = ''
          [Default Applications]
          inode/directory=org.kde.dolphin.desktop
        '';
      };
  };

  cosmic = {
    title = "COSMIC";
    summary = "The COSMIC desktop from System76, at the login screen beside Rime's sessions";
    aliases = [ ];
    # COSMIC's own entry with its Exec wrapped: the wrapper exports the Qt platform theme COSMIC's module would set
    # globally (below), so it reaches COSMIC's session and nobody else's.
    sessions = pkgs: [ (cosmicSession pkgs) ];
    sessionIds = [ "cosmic" ];
    desktopNames = [ "COSMIC" ];
    delta = 2519964376;
    config =
      { lib, pkgs, ... }:
      {
        services.desktopManager.cosmic.enable = true;
        # Folders in COSMIC Files, as cosmic-session's own cosmic-mimeapps.list says, from a config dir: the same
        # reason as KDE's kde-mimeapps.list above (GNOME's Nautilus list precedes it on XDG_DATA_DIRS).
        environment.etc."xdg/cosmic-mimeapps.list".text = ''
          [Default Applications]
          inode/directory=com.system76.CosmicFiles.desktop
        '';
        # D15: Rime installs apps; the COSMIC module adds its store only because Flatpak is on (not a core package).
        environment.cosmic.excludePackages = [ pkgs.cosmic-store ];
        # COSMIC Initial Setup (one of the module's core packages: kept, desktops.md §12.4) turned the screen reader
        # ON at every start: when its accessibility subscription connects (src/page/a11y.rs, `Response::Init`) it
        # sends `ScreenReaderEnabled(true)` whatever the current state, at-spi-bus-launcher stores that in the user's
        # dconf (org.gnome.desktop.a11y.applications screen-reader-enabled) and cosmic-session starts orca for it
        # (src/a11y.rs), in this login and every later one. Patched to send the state it found: its page still shows
        # and toggles the screen reader, and a user who had it on keeps it on (desktops.md §12.9).
        nixpkgs.overlays = [
          (_final: prev: {
            cosmic-initial-setup = prev.cosmic-initial-setup.overrideAttrs (o: {
              postPatch = (o.postPatch or "") + ''
                substituteInPlace src/page/a11y.rs --replace-fail \
                  'return cosmic::Task::done(Message::ScreenReaderEnabled(true).into());' \
                  'return cosmic::Task::done(Message::ScreenReaderEnabled(enabled).into());'
              '';
              passthru = (o.passthru or { }) // {
                rimeScreenReaderPatch = true;
                unpatched = prev.cosmic-initial-setup;
              };
            });
            # cosmic-settings-daemon restarts itself on SIGHUP. A logout sends it SIGHUP (the session's terminal hangs
            # up) and SIGTERM, milliseconds apart in either order, and about one logout in five it outlived the session
            # until systemd killed it 90 s later; that it took the SIGHUP, re-executed itself and missed the SIGTERM is
            # inferred (docs/nixos/desktops.md §12.19). Patched so SIGTERM and SIGINT win, and a SIGHUP restarts it
            # only if neither follows within a second.
            cosmic-settings-daemon = prev.cosmic-settings-daemon.overrideAttrs (o: {
              patches = (o.patches or [ ]) ++ [ ./cosmic-settings-daemon-logout.patch ];
              passthru = (o.passthru or { }) // {
                rimeLogoutPatch = true;
                unpatched = prev.cosmic-settings-daemon;
              };
            });
          })
        ];
        # COSMIC's screen reader switch works through org.a11y.Status ScreenReaderEnabled alone, which at-spi2-core
        # 2.62 dropped: cosmic-session never started Orca and the switch did nothing. The accessibility bus launcher
        # COSMIC systems run has it back; everything else keeps nixpkgs' at-spi2-core. Drop this when COSMIC reads the
        # setting another way.
        systemd.user.services.at-spi-dbus-bus.serviceConfig.ExecStart = [
          ""
          "${
            pkgs.at-spi2-core.overrideAttrs (o: {
              pname = "rime-at-spi-bus-launcher";
              patches = (o.patches or [ ]) ++ [ ./at-spi-screen-reader-enabled.patch ];
            })
          }/libexec/at-spi-bus-launcher"
        ];
        # rimed owns the CPU policy (scx, cpusets, tiers); system76-scheduler would fight it.
        services.system76-scheduler.enable = lib.mkForce false;
        # COSMIC's module sets qt.platformTheme = "qt5ct" (mkDefault), which puts QT_QPA_PLATFORMTHEME=qt5ct into
        # /etc/set-environment, and rime-greet starts every session with `sh -lc`: Plasma and GNOME on the same
        # machine were themed with qt5ct (desktops.md §4, "Several desktops"). The theme goes in COSMIC's session wrapper instead
        # (cosmicSession); its plugins stay installed.
        qt.platformTheme = null;
        # Rime's wallpaper on the desktop: cosmic-bg's system default entries (share/cosmic/
        # com.system76.CosmicBackground.{Dark,Light}/v1/all since 1.12, one for each mode, found through XDG_DATA_DIRS),
        # ahead of cosmic-bg's own in the system profile. Written out whole rather than edited from cosmic-bg's copy:
        # that copy says `filter_by_theme: #true`,
        # which cosmic-bg 1.11.0 does not parse, so it falls back to the image compiled into it (the COSMIC nebula)
        # (measured: the same entry with `true` shows Rime's wallpaper, with `#true` the nebula). A wallpaper the user picks is written to ~/.config/cosmic and still wins.
        environment.systemPackages = [
          # qt5ct and qt6ct, which COSMIC's own Qt export (its "apply theme to all apps" setting) writes for.
          pkgs.libsForQt5.qt5ct
          pkgs.qt6Packages.qt6ct
          # Rime's look (look.nix, docs/nixos/desktops.md §12.17): COSMIC's dark and light themes with Rime Blue (Rime Blue
          # Deep on the light one, the brand's accent on a light ground), built by libcosmic's own theme builder
          # (nix/integrations/cosmic theme). COSMIC is dark by default already. hiPrio: the builder's accent replaces
          # cosmic-settings' (None); a theme the user picks in COSMIC Settings goes to ~/.config/cosmic and wins.
          (lib.hiPrio (pkgs.rime.rime-cosmic-applet.theme { dark = look.accent; light = look.accentLight; }))
          # Num Lock on when cosmic-comp starts (docs/nixos/desktops.md §12.18): its keyboard_config defaults to
          # BootOff (cosmic-comp-config), which starts it off whatever the keyboard's light says. COSMIC Settings >
          # Keyboard writes a user's own choice to ~/.config/cosmic, which wins. cosmic-settings ships no such file.
          # Not enough for the keypad: with fcitx5 the first key typed turns Num Lock off again (measured, §12.18).
          (pkgs.writeTextDir "share/cosmic/com.system76.CosmicComp/v1/keyboard_config" "(numlock_state: BootOn)")
        ]
        ++ map (
          mode:
          lib.hiPrio (
            pkgs.writeTextDir "share/cosmic/com.system76.CosmicBackground.${mode}/v1/all" ''
              (
                  output: "all",
                  source: Path("${wallpaper}"),
                  filter_by_theme: true,
                  rotation_frequency: 3600,
                  filter_method: Lanczos,
                  scaling_mode: Zoom,
                  sampling_method: Alphanumeric,
              )
            ''
          )
        ) [ "Dark" "Light" ];
      };
  };
}
