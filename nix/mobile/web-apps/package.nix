# The web apps: one launcher, and a menu entry and an icon for each app. docs/nixos/web-apps.md.
{ lib, runCommand, writeShellScript, makeDesktopItem, fetchurl, resvg, imagemagick, stdenv, chromium, papirus-icon-theme, apps }:

let
  # Chromium's own user agent with the "Mobile" that a phone's browser adds, which is what makes a service send its
  # phone layout. The browser and its version stay what they are, and it names this processor (Chromium itself says x86_64
  # on every Linux).
  userAgent = "Mozilla/5.0 (X11; Linux ${stdenv.hostPlatform.parsed.cpu.name}) AppleWebKit/537.36 (KHTML, like Gecko) "
    + "Chrome/${lib.versions.major chromium.version}.0.0.0 Mobile Safari/537.36";

  launcher = writeShellScript "rime-web-app" ''
    set -eu
    usage() { echo "usage: rime-web-app <app> | --background" >&2; exit 2; }
    [ $# = 1 ] || usage

    # One profile for every app, so there is one browser process, one push connection and one sign-in per company.
    profile="''${XDG_DATA_HOME:-$HOME/.local/share}/rime-web-apps"

    ${import ./push.nix}

    case "$1" in
      # No window: Chromium keeps only its push connection until an app is opened.
      --background)
        subscribed || { echo "rime-web-app: no web app may send notifications yet, nothing to run"; exit 0; }
        set -- --no-startup-window ;;
    ${lib.concatStrings (lib.mapAttrsToList (id: app: ''
      ${id}) set -- --app=${lib.escapeShellArg app.url} ;;
    '') apps)}
      *) usage ;;
    esac

    umask 077
    browser() { $instead ${lib.getExe chromium} \
      --user-data-dir="$profile" \
      --user-agent=${lib.escapeShellArg userAgent} \
      --ozone-platform=wayland \
      --enable-wayland-ime \
      --wayland-text-input-version=3 \
      --enable-features=WebRtcPipeWireCamera,OverlayScrollbar \
      --password-store=basic \
      --no-first-run \
      --no-default-browser-check \
      "$@"; }

    run_browser ${./extension} "" rime-web-apps.service "$@"
  '';

  # The app id Chromium gives an --app window: the host, "_", and the path with "/" as "_".
  appId = url:
    let
      parts = lib.splitString "/" (lib.removePrefix "https://" url);
    in
    "chrome-${lib.head parts}__${lib.concatStringsSep "_" (lib.tail parts)}-Default";

  icons = import ./icons.nix;

  # Drawn as a picture at build time: the services' SVGs use more of the format than the shell's icon loader (Qt) draws.
  # 224 of 256 is the room Papirus gives its own icons.
  fetched = id: { url, hash, ink ? null, plate ? null, round ? false }:
    let
      file = fetchurl { inherit url hash; name = "rime-web-${id}-${baseNameOf url}"; };
      square = colour: "\\( -size 224x224 xc:none -fill '${colour}' -draw 'roundrectangle 0,0 223,223 50,50' \\)";
    in
    ''
      ${if lib.hasSuffix ".svg" url then "resvg -w 512 ${file} icon.png" else "cp ${file} icon.png"}
      magick icon.png ${lib.optionalString (ink != null) "-fill '${ink}' -colorize 100"} \
        -background none -gravity center -resize ${if plate != null then "168x168" else "224x224"} -extent 224x224 \
        ${lib.optionalString round "${square "white"} -compose DstIn -composite -compose Over"} \
        ${lib.optionalString (plate != null) "${square plate} +swap -compose Over -composite"} \
        -extent 256x256 -strip PNG32:$out/share/icons/hicolor/256x256/apps/rime-web-${id}.png
    '';

  install = id: app:
    let
      item = makeDesktopItem {
        name = "rime-web-${id}";
        desktopName = app.name;
        exec = "rime-web-app ${id}";
        icon = "rime-web-${id}";
        categories = [ app.category ] ++ {
          InstantMessaging = [ "Network" ];
          VideoConference = [ "Network" ];
          Email = [ "Office" "Network" ];
          Calendar = [ "Office" ];
          Presentation = [ "Office" ];
          News = [ "Network" ];
          Audio = [ "AudioVideo" ];
          Video = [ "AudioVideo" ];
          Maps = [ "Utility" ];
          Literature = [ "Education" ];
          Engineering = [ "Education" "Science" ];
        }.${app.category} or [ ];
        keywords = lib.splitString " " app.keywords;
        startupWMClass = appId app.url;
      };
    in
    ''
      install -Dm644 ${item}/share/applications/rime-web-${id}.desktop -t $out/share/applications
      ${if app ? icon then ''
        # -L: Papirus names most brands through symlinks.
        cp -L ${papirus-icon-theme}/share/icons/Papirus/64x64/apps/${app.icon}.svg $out/share/icons/hicolor/scalable/apps/rime-web-${id}.svg
      '' else fetched id icons.${id}}
    '';
in
runCommand "rime-web-apps"
{
  nativeBuildInputs = [ resvg imagemagick ];
  meta.mainProgram = "rime-web-app";
} ''
  install -Dm755 ${launcher} $out/bin/rime-web-app
  mkdir -p $out/share/icons/hicolor/{scalable,256x256}/apps
  ${lib.concatStrings (lib.mapAttrsToList install apps)}
''
