# The phone's starting apps, the services they call and what opens which file. docs/nixos/mobile.md.
#
# Existing Linux apps, and Rime's own Camera. nix/mobile/tests/apps.nix opens every entry of rime.mobile.apps at the
# phone's size, so an app added to the list is checked with no further work.
{ config, lib, pkgs, withMediaPlugins, ... }:

let
  cfg = config.rime.mobile;
  firefoxPolicies = (lib.importJSON ../../files/system/firefox/policies.json).policies;
  app = name: package: desktop: { inherit name package desktop; };
  # GNOME's dialogs close on Escape and ignore Alt+Left; their pages answer both.
  gnome = name: package: desktop: app name package desktop // { backKey = "Escape"; };

  # KDE's phone apps take their colours from kdeglobals (look.nix) anywhere, but their font only where the desktop says
  # it is KDE.
  kde = name: package: desktop: app name
    (pkgs.symlinkJoin {
      inherit (package) name;
      paths = [ package ];
      nativeBuildInputs = [ pkgs.makeBinaryWrapper ];
      postBuild = "wrapProgram $out/bin/${package.pname} --set XDG_CURRENT_DESKTOP KDE --set KDE_SESSION_VERSION 6";
    })
    desktop;

  # nixpkgs leaves its programs unwrapped, so the file picker aborts for want of its GSettings schema. It must not ask
  # the portal for its own settings either: the portal is waiting for it to start, and both sit out a 25 s timeout.
  portalPhosh = pkgs.xdg-desktop-portal-phosh.overrideAttrs (old: {
    patches = (old.patches or [ ]) ++ [ ./file-picker.patch ];
    nativeBuildInputs = old.nativeBuildInputs ++ [ pkgs.wrapGAppsHook4 ];
    preFixup = (old.preFixup or "") + "gappsWrapperArgs+=(--set GDK_DEBUG no-portals)\n";
  });

  # Each launcher under the app's name here. Its maker's name still finds it in a search, and its About page keeps it.
  launchers = pkgs.runCommand "rime-mobile-launchers" { } (''
    mkdir -p $out/share/applications
  '' + lib.concatMapStrings (a: ''
    awk -v name=${lib.escapeShellArg a.name} '
      /^\[/ { main = $0 == "[Desktop Entry]" }
      main && /^Name\[/ { next }
      main && /^Name=/ { old = substr($0, 6); print "Name=" name; next }
      main && /^Keywords/ { next }
      { print }
      END { if (old == "") exit 1 }
    ' ${a.package}/share/applications/${a.desktop}.desktop > launcher
    old=$(sed -n '/^\[Desktop Entry\]/,/^\[Desktop Action/s/^Name=//p' ${a.package}/share/applications/${a.desktop}.desktop | head -1)
    words=$(sed -n 's/^Keywords=//p' ${a.package}/share/applications/${a.desktop}.desktop | head -1)
    sed "0,/^Name=.*/s//&\nKeywords=$old;$words/" launcher > $out/share/applications/${a.desktop}.desktop
  '') (lib.attrValues cfg.apps));
in
{
  options.rime.mobile.apps = lib.mkOption {
    description = "The apps the phone starts with, by the job each one does.";
    type = lib.types.attrsOf (lib.types.submodule {
      options = {
        name = lib.mkOption { type = lib.types.str; description = "What the phone calls it."; };
        package = lib.mkOption { type = lib.types.package; description = "The package."; };
        desktop = lib.mkOption { type = lib.types.str; description = "Its launcher's name, without .desktop."; };
        backKey = lib.mkOption {
          type = lib.types.nullOr lib.types.str;
          default = null;
          description = "What Rime Shell's back swipe sends it, for an app that wants something other than Alt+Left.";
        };
      };
    });
  };

  config = {
    rime.mobile.apps = {
      phone = gnome "Phone" (withMediaPlugins pkgs.calls) "org.gnome.Calls";
      messages = gnome "Messages" (withMediaPlugins pkgs.chatty) "sm.puri.Chatty";
      browser = app "Firefox" config.programs.firefox.finalPackage "firefox";
      camera = app "Camera" (pkgs.rime.rime-camera.app config.rime.desktop.shell.package) "org.rimeos.Camera";
      photos = kde "Photos" pkgs.kdePackages.koko "org.kde.koko";
      clock = app "Clock" config.rime.desktop.shell.package "org.rimeos.Clock";
      calendar = gnome "Calendar" pkgs.gnome-calendar "org.gnome.Calendar";
      contacts = gnome "Contacts" (withMediaPlugins pkgs.rime.mobile-contacts) "org.gnome.Contacts";
      mail = app "Mail" pkgs.rime.mobile-geary "org.gnome.Geary";
      music = gnome "Music" (withMediaPlugins pkgs.gapless) "com.github.neithern.g4music";
      videos = gnome "Videos" (withMediaPlugins pkgs.showtime) "org.gnome.Showtime";
      # Escape closes its dialogs too, but only Alt+Left goes up out of a folder.
      files = app "Files" (withMediaPlugins pkgs.nautilus) "org.gnome.Nautilus";
      notes = gnome "Notes" pkgs.folio "com.toolstack.Folio";
      documents = gnome "Documents" pkgs.papers "org.gnome.Papers";
      # A program in the terminal needs Escape for itself.
      terminal = app "Terminal" pkgs.gnome-console "org.gnome.Console";
      passwords = gnome "Passwords" pkgs.rime.mobile-secrets "org.gnome.World.Secrets";
      weather = gnome "Weather" pkgs.gnome-weather "org.gnome.Weather";
      calculator = gnome "Calculator" pkgs.gnome-calculator "org.gnome.Calculator";
      recorder = kde "Recorder" pkgs.kdePackages.krecorder "org.kde.krecorder";
    };

    # Rime Shell merges every file here: window's app id to key. The launcher's name is that id for each app with a
    # backKey; nix/mobile/tests/apps.py checks it. "GTK Application" is the file picker, which sets no id of its own,
    # and xdg-desktop-portal-gtk asks the permission questions, such as Camera's: Escape closes one without granting it.
    environment.etc."xdg/rime-shell/mobile-back.d/10-rime-apps.json".text = builtins.toJSON (
      { "GTK Application" = "Escape"; "xdg-desktop-portal-gtk" = "Escape"; }
      // lib.mapAttrs' (_: a: lib.nameValuePair a.desktop a.backKey) (lib.filterAttrs (_: a: a.backKey != null) cfg.apps)
    );

    environment.systemPackages = lib.mapAttrsToList (_: a: a.package) cfg.apps ++ [
      (lib.hiPrio launchers)
      pkgs.rime.mobile-icons
      pkgs.adwaita-icon-theme
      pkgs.kdePackages.breeze-icons # Photos and Recorder name their icons after it
      pkgs.kdePackages.kio-extras # Photos' thumbnails
      pkgs.glib.bin # gapplication, which Weather's launcher runs
    ];

    # Chatty links libolm for Matrix, and libolm is unmaintained with known side-channel flaws. SMS never reaches that
    # code; a Matrix account added in Chatty would.
    nixpkgs.config.permittedInsecurePackages = [ "olm-3.2.16" ];

    programs.firefox = {
      enable = true;
      # The first-run tour is laid out for a desktop and runs off the screen's right edge.
      policies = firefoxPolicies // {
        OverrideFirstRunPage = "";
        UserMessaging.SkipOnboarding = true;
        # No paid shortcuts or stories on the start page. The user can still turn them on.
        FirefoxHome = { SponsoredTopSites = false; SponsoredStories = false; SponsoredPocket = false; };
      };
      autoConfigFiles = [ pkgs.rime.mobile-config-firefox.autoconfig ];
      # A phone closes apps without asking, and Firefox takes that for a crash when it comes soon after the start. After a
      # few it opens on a question instead: start in Safe Mode, or "Refresh Firefox", which removes the user's add-ons
      # and settings. So it never asks, and it brings the open pages back without a question too.
      autoConfig = ''
        defaultPref("toolkit.startup.max_resumed_crashes", -1);
        defaultPref("browser.sessionstore.max_resumed_crashes", 5);
      '';
      # The file picker comes from the portal below; Firefox's own is wider than the phone.
      preferences."widget.use-xdg-desktop-portal.file-picker" = 1;
      preferencesStatus = "default";
    };
    # The folders that the apps look in: without Pictures, Photos opens on an error. No Desktop, Templates or Public.
    environment.etc."xdg/user-dirs.defaults".text = ''
      DOWNLOAD=Downloads
      DOCUMENTS=Documents
      MUSIC=Music
      PICTURES=Pictures
      VIDEOS=Videos
    '';
    systemd.user.services.rime-user-dirs = {
      description = "The owner's folders";
      wantedBy = [ "default.target" ];
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${pkgs.xdg-user-dirs}/bin/xdg-user-dirs-update";
      };
    };

    services.dbus.packages = [ pkgs.callaudiod ]; # Phone's sound; programs.calls would add its own copy of Phone too
    programs.dconf.enable = true;

    services = {
      pipewire = { # sound, and the camera
        enable = lib.mkDefault true;
        pulse.enable = lib.mkDefault true;
        alsa.enable = lib.mkDefault true;
      };
      gnome.evolution-data-server.enable = true; # Calendar, Contacts, Calls and Chatty keep their data in it
      gnome.gnome-keyring.enable = true; # Geary's passwords
      gvfs.enable = true; # Files' bin and removable storage
      geoclue2.enable = true; # Maps and Weather
    };

    # File pickers. GTK's own needs a desktop's width; the one from Phosh is built for a phone.
    xdg.portal = {
      enable = true;
      extraPortals = [ portalPhosh pkgs.xdg-desktop-portal-gtk ];
      config.common = {
        default = [ "gtk" ];
        "org.freedesktop.impl.portal.FileChooser" = [ "phrosh" ]; # Phosh's second portal, spelt this way
        "org.freedesktop.impl.portal.AppChooser" = [ "phrosh" ];
        "org.freedesktop.impl.portal.Secret" = [ "gnome-keyring" ];
      };
    };
    environment.sessionVariables = {
      GDK_DEBUG = "portals"; # GTK 4 asks the portal only in a sandbox, or when told to
      QT_QPA_PLATFORMTHEME = "xdgdesktopportal";
      QT_QUICK_CONTROLS_MOBILE = "1"; # Kirigami's phone layout
    };

    xdg.mime.defaultApplications =
      let
        opens = job: types: lib.genAttrs types (_: "${cfg.apps.${job}.desktop}.desktop");
      in
      opens "browser" [ "text/html" "application/xhtml+xml" "x-scheme-handler/http" "x-scheme-handler/https" ]
      // opens "phone" [ "x-scheme-handler/tel" ]
      // opens "messages" [ "x-scheme-handler/sms" ]
      // opens "mail" [ "x-scheme-handler/mailto" ]
      // opens "maps" [ "x-scheme-handler/geo" ]
      // opens "photos" [ "image/png" "image/jpeg" "image/gif" "image/webp" ]
      // opens "videos" [ "video/mp4" "video/webm" "video/matroska" ]
      // opens "music" [ "audio/mpeg" "audio/flac" "audio/ogg" "audio/mp4" ]
      // opens "files" [ "inode/directory" ]
      // opens "documents" [ "application/pdf" ]
      // opens "calendar" [ "text/calendar" ]
      // opens "contacts" [ "text/vcard" ];
  };
}
