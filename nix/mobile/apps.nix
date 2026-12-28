# The phone's starting apps, the services they call and what opens which file. docs/nixos/mobile.md.
#
# Only existing Linux apps are here. nix/mobile/tests/apps.nix opens every entry of rime.mobile.apps at the phone's
# size, so an app added to the list is checked with no further work.
{ config, lib, pkgs, ... }:

let
  cfg = config.rime.mobile;
  firefoxPolicies = (lib.importJSON ../../files/system/firefox/policies.json).policies;
  app = package: desktop: { inherit package desktop; };

  # nixpkgs leaves its programs unwrapped, so the file picker aborts for want of its GSettings schema. It must not ask
  # the portal for its own settings either: the portal is waiting for it to start, and both sit out a 25 s timeout.
  portalPhosh = pkgs.xdg-desktop-portal-phosh.overrideAttrs (old: {
    nativeBuildInputs = old.nativeBuildInputs ++ [ pkgs.wrapGAppsHook4 ];
    preFixup = (old.preFixup or "") + "gappsWrapperArgs+=(--set GDK_DEBUG no-portals)\n";
  });
in
{
  options.rime.mobile.apps = lib.mkOption {
    description = "The apps the phone starts with, by the job each one does.";
    type = lib.types.attrsOf (lib.types.submodule {
      options = {
        package = lib.mkOption { type = lib.types.package; description = "The package."; };
        desktop = lib.mkOption { type = lib.types.str; description = "Its launcher's name, without .desktop."; };
      };
    });
  };

  config = {
    rime.mobile.apps = {
      phone = app pkgs.calls "org.gnome.Calls";
      messages = app pkgs.chatty "sm.puri.Chatty";
      browser = app config.programs.firefox.finalPackage "firefox";
      camera = app pkgs.snapshot "org.gnome.Snapshot";
      photos = app pkgs.kdePackages.koko "org.kde.koko";
      clock = app pkgs.gnome-clocks "org.gnome.clocks";
      maps = app pkgs.gnome-maps "org.gnome.Maps";
      calendar = app pkgs.gnome-calendar "org.gnome.Calendar";
      contacts = app pkgs.gnome-contacts "org.gnome.Contacts";
      mail = app pkgs.geary "org.gnome.Geary";
      music = app pkgs.gapless "com.github.neithern.g4music";
      videos = app pkgs.showtime "org.gnome.Showtime";
      files = app pkgs.nautilus "org.gnome.Nautilus";
      notes = app pkgs.folio "com.toolstack.Folio";
      documents = app pkgs.papers "org.gnome.Papers";
      terminal = app pkgs.gnome-console "org.gnome.Console";
      passwords = app pkgs.gnome-secrets "org.gnome.World.Secrets";
      weather = app pkgs.gnome-weather "org.gnome.Weather";
      calculator = app pkgs.gnome-calculator "org.gnome.Calculator";
      recorder = app pkgs.kdePackages.krecorder "org.kde.krecorder";
    };

    environment.systemPackages = lib.mapAttrsToList (_: a: a.package) cfg.apps ++ [
      pkgs.adwaita-icon-theme
      pkgs.kdePackages.breeze-icons # Photos and Recorder name their icons after it
      pkgs.kdePackages.kio-extras # Photos' thumbnails
    ];
    fonts.packages = [ pkgs.noto-fonts pkgs.noto-fonts-color-emoji ];

    # Chatty links libolm for Matrix, and libolm is unmaintained with known side-channel flaws. SMS never reaches that
    # code; a Matrix account added in Chatty would.
    nixpkgs.config.permittedInsecurePackages = [ "olm-3.2.16" ];

    programs.firefox = {
      enable = true;
      # The first-run tour is laid out for a desktop and runs off the screen's right edge.
      policies = firefoxPolicies // {
        OverrideFirstRunPage = "";
        UserMessaging.SkipOnboarding = true;
      };
      autoConfigFiles = [ pkgs.rime.mobile-config-firefox.autoconfig ];
      # The file picker comes from the portal below; Firefox's own is wider than the phone.
      preferences."widget.use-xdg-desktop-portal.file-picker" = 1;
      preferencesStatus = "default";
    };
    programs.calls.enable = true;
    programs.dconf.enable = true;
    programs.dconf.profiles.user.databases = [
      {
        settings = {
          "org/gnome/desktop/interface".color-scheme = "prefer-dark";
          # No close button: the switcher closes apps, and the button sits where a thumb reaches for the menu.
          "org/gnome/desktop/wm/preferences".button-layout = "appmenu:";
        };
      }
    ];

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

    # Mail is GTK 3, which has no colour scheme to follow.
    environment.etc."xdg/gtk-3.0/settings.ini".text = ''
      [Settings]
      gtk-application-prefer-dark-theme=1
    '';
    # KDE's apps take their colours from this file, not from the colour scheme above.
    environment.etc."xdg/kdeglobals".source = pkgs.runCommand "kdeglobals-breeze-dark" { } ''
      cp ${pkgs.kdePackages.breeze}/share/color-schemes/BreezeDark.colors $out
    '';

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
