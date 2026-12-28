# Rime Apps, the phone's app store, and `rime install` on the phone. docs/nixos/rime-apps.md.
#
# Both install Flathub's apps into the system's Flatpak installation, so either sees what the other did. The screens
# are Rime Shell's (src/apps/store there); this gives them their helper, their configuration and their launcher.
{ config, lib, pkgs, ... }:

let
  cfg = config.rime.mobile.store;
  shell = config.rime.desktop.shell.package;
  helper = pkgs.callPackage ./package.nix { };

  app = pkgs.runCommand "rime-apps" { nativeBuildInputs = [ pkgs.makeWrapper pkgs.desktop-file-utils ]; } ''
    src=${shell}/share/rime-shell
    makeWrapper $src/bin/rime-apps $out/bin/rime-apps \
      --set RIME_SHELL_DIR $src \
      --set RIME_APPS_HELPER ${lib.getExe helper} \
      --set RIME_APPS_QUICKSHELL ${lib.getExe pkgs.quickshell} \
      --prefix QML_IMPORT_PATH : ${shell}/lib/qt-6/qml \
      --prefix QML2_IMPORT_PATH : ${shell}/lib/qt-6/qml \
      --prefix QT_PLUGIN_PATH : ${pkgs.qt6.qtimageformats}/${pkgs.qt6.qtbase.qtPluginPrefix}
    install -Dm644 -t $out/share/applications $src/dots-extra/store-app/org.rimeos.Apps.desktop
    install -Dm644 -t $out/share/icons/hicolor/scalable/apps $src/dots-extra/store-app/org.rimeos.Apps.svg
    install -Dm644 ${./app-files.xml} $out/share/mime/packages/rime-apps.xml
    desktop-file-validate $out/share/applications/org.rimeos.Apps.desktop
    test -f $src/app-store.qml
  '';

  # What nix/catalogue/catalogue.nix offers a PC and the phone cannot have, each with the reason `rime install` gives.
  catalogue = (import ../../catalogue/catalogue.nix).entries;
  refuse = reason: { kind = "refuse"; inherit reason; };
  noArm = title: refuse "${title} has no ARM build on Flathub, so it does not run on this phone";
  instead = lib.mapAttrs (_: e: {
    toggle = refuse "it is part of a system for PCs, and the phone's system does not have it";
    nix = refuse "Rime builds it for PCs only so far; look for an app like it in Apps";
    user-npm = refuse "the phone has no npm; Rime Computers works with Claude Code on your computers";
  }.${e.kind}) (lib.filterAttrs (_: e: builtins.elem e.kind [ "toggle" "nix" "user-npm" ]) catalogue)
  // {
    discord = noArm "Discord";
    spotify = noArm "Spotify";
    blender = noArm "Blender";
    obs-studio = noArm "OBS Studio";
  }
  // lib.optionalAttrs config.virtualisation.waydroid.enable {
    waydroid = refuse "it is on this phone already; Apps sets Android up and gets its apps";
  };
in
{
  options.rime.mobile.store = {
    enable = lib.mkEnableOption "Rime Apps, and `rime install` for the phone" // { default = true; };

    picks = lib.mkOption {
      type = lib.types.listOf (lib.types.submodule {
        options = {
          title = lib.mkOption { type = lib.types.str; description = "What the shelf is called."; };
          apps = lib.mkOption { type = lib.types.listOf lib.types.str; description = "Flathub application ids."; };
        };
      });
      description = "The shelves on the first page. An app the phone has already, or Flathub no longer has, is left out.";
    };

    comesWith = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      default = { };
      description = ''
        Flathub ids of apps Rime carries under a launcher of another name, and that name. The store opens Rime's copy
        and offers no second one. Launchers named after the id need no entry.
      '';
    };

    hide = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      description = "Flathub ids left out of the lists because they are no use on Rime's phone. Search still finds them.";
    };
  };

  options.rime.mobile.store.repos = lib.mkOption {
    type = lib.types.listOf (lib.types.submodule {
      options = {
        id = lib.mkOption { type = lib.types.strMatching "[a-z]+"; description = "A name for files. It stays the same for good."; };
        name = lib.mkOption { type = lib.types.str; description = "What the person sees."; };
        about = lib.mkOption { type = lib.types.str; default = ""; description = "One line on what is in it."; };
        url = lib.mkOption { type = lib.types.strMatching "https://.*"; description = "Its address."; };
        cert = lib.mkOption { type = lib.types.strMatching "[0-9a-f]{64}"; description = "SHA-256 of the certificate that signs its list."; };
        mirrors = lib.mkOption { type = lib.types.listOf (lib.types.strMatching "https://.*"); default = [ ]; description = "Other places with the same lists, for when that one is slow or away. The lists name more."; };
        on = lib.mkOption { type = lib.types.bool; default = false; description = "Whether it is on before the person chose."; };
        size = lib.mkOption { type = lib.types.int; default = 0; description = "About how many bytes its list is to download."; };
      };
    });
    description = "Repositories of Android apps in F-Droid's form, in the order they are asked. The person can add more in the store.";
  };

  config = lib.mkIf cfg.enable {
    rime.flathub.enable = true;
    rime.catalogue = {
      enable = true;
      # An AppImage is nearly always for a PC, and running one takes a second Linux in the closure.
      appimage.enable = false;
      extraEntries = instead;
    };
    # The same, for the programs from outside Nix that it is there for.
    programs.nix-ld.enable = lib.mkForce false;

    rime.mobile.store = {
      picks = lib.mkDefault [
        { title = "Talk and share"; apps = [ "de.schmidhuberj.Flare" "org.gnome.Fractal" "dev.geopjr.Tuba" ]; }
        { title = "Listen and read"; apps = [ "org.gnome.Podcasts" "de.haeckerfelix.Shortwave" "com.github.johnfactotum.Foliate" "io.gitlab.news_flash.NewsFlash" ]; }
        { title = "Handy"; apps = [ "app.drey.Dialect" "com.belmoussaoui.Authenticator" "com.belmoussaoui.Decoder" "com.github.hugolabe.Wike" ]; }
        { title = "Play"; apps = [ "org.gnome.Sudoku" "org.gnome.Chess" "org.gnome.TwentyFortyEight" ]; }
      ];
      # The first key: https://f-droid.org/docs/Release_Channels_and_Signing_Keys/. The second: https://apt.izzysoft.de/fdroid/index/info.
      repos = lib.mkDefault [
        {
          id = "fdroid";
          name = "F-Droid";
          about = "Free, open-source apps that F-Droid builds itself";
          url = "https://f-droid.org/repo";
          cert = "43238d512c1e5eb2d6569f4a3afbf5523418b82e0a3ed1552770abb9a9c9ccab";
          on = true;
          size = 26000000;
        }
        {
          id = "izzy";
          name = "IzzyOnDroid";
          about = "More open-source apps, as their makers built them";
          url = "https://apt.izzysoft.de/fdroid/repo";
          cert = "3bf0d6abfeae2f401707b6d966be743bf0eee49c2561b9ba39073711f628937a";
          size = 16000000;
          mirrors = [ "https://packages.codeberg.org/~izzy/fdroid/repo" "https://izzy.zw.is/fdroid/repo" ]; # its own server is often slow
        }
      ];
      comesWith = {
        "org.mozilla.firefox" = "firefox";
        "org.signal.Signal" = "signal";
        "org.localsend.localsend_app" = "LocalSend";
        "me.proton.Authenticator" = "Proton Authenticator";
      };
      hide = [
        # They run or change a GNOME desktop, containers or a PC.
        "com.mattjakeman.ExtensionManager"
        "org.gnome.Extensions"
        "page.tesk.Refine"
        "com.ranfdev.DistroShelf"
        "org.gnome.Boxes"
        "io.gitlab.adhami3310.Impression"
        # Another store for the same apps.
        "io.github.kolunmi.Bazaar"
      ];
    };

    environment.etc."rime/store.json".text = builtins.toJSON {
      width = 432; # the room an app has, at the shell's scale (docs/nixos/mobile.md, mobile-apps)
      remote = "flathub";
      inherit (cfg) picks hide;
      same = cfg.comesWith;
      # How many people installed what last month: the order of the lists.
      popular = [
        "https://flathub.org/api/v2/collection/mobile?page=1&per_page=250"
        "https://flathub.org/api/v2/collection/mobile?page=2&per_page=250"
        "https://flathub.org/api/v2/collection/popular?page=1&per_page=250"
      ];
      android = {
        sdk = 33; # until Android says what it is: 13, the newest image Waydroid publishes for ARM
        inherit (cfg) repos;
      };
    };

    environment.systemPackages = [ app helper ];

    # Files, Firefox and whatever else opens a file bring an Android app here, and not to Waydroid's own installer.
    xdg.mime.defaultApplications = lib.genAttrs [ "application/vnd.android.package-archive" "application/x-rime-android-bundle" ]
      (_: "org.rimeos.Apps.desktop");

    # Rime Shell watches the folders of launchers there are when it starts. Flatpak makes its own with the first app.
    systemd.tmpfiles.rules = map (d: "d /var/lib/flatpak${d} 0755 root root -") [ "" "/exports" "/exports/share" "/exports/share/applications" ];
  };
}
