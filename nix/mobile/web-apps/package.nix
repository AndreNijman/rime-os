# The web apps: one launcher, and a menu entry and an icon for each app. docs/nixos/web-apps.md.
{ lib, runCommand, writeShellScript, writeText, makeDesktopItem, stdenv, chromium, papirus-icon-theme, apps }:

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

    case "$1" in
      # No window: Chromium keeps only its push connection until an app is opened.
      --background)
        [ -d "$profile" ] || { echo "rime-web-app: no web app opened on this phone yet, nothing to run"; exit 0; }
        set -- --no-startup-window ;;
    ${lib.concatStrings (lib.mapAttrsToList (id: app: ''
      ${id}) set -- --app=${lib.escapeShellArg app.url} ;;
    '') apps)}
      *) usage ;;
    esac

    umask 077
    exec ${lib.getExe chromium} \
      --user-data-dir="$profile" \
      --user-agent=${lib.escapeShellArg userAgent} \
      --load-extension=${./extension} \
      --ozone-platform=wayland \
      --enable-wayland-ime \
      --wayland-text-input-version=3 \
      --enable-features=WebRtcPipeWireCamera,OverlayScrollbar \
      --password-store=basic \
      --no-first-run \
      --no-default-browser-check \
      "$@"
  '';

  # The app id Chromium gives an --app window: the host, "_", and the path with "/" as "_".
  appId = url:
    let
      parts = lib.splitString "/" (lib.removePrefix "https://" url);
    in
    "chrome-${lib.head parts}__${lib.concatStringsSep "_" (lib.tail parts)}-Default";

  letter = app: writeText "icon.svg" ''
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect x="4" y="4" width="56" height="56" rx="14" fill="${app.colour}"/><text x="32" y="44" font-family="Noto Sans, sans-serif" font-size="34" font-weight="600" text-anchor="middle" fill="#fff">${lib.substring 0 1 app.name}</text></svg>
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
      icon =
        if app ? icon then "${papirus-icon-theme}/share/icons/Papirus/64x64/apps/${app.icon}.svg" else letter app;
    in
    ''
      install -Dm644 ${item}/share/applications/rime-web-${id}.desktop -t $out/share/applications
      # -L: Papirus names most brands through symlinks.
      cp -L ${icon} $out/share/icons/hicolor/scalable/apps/rime-web-${id}.svg
    '';
in
runCommand "rime-web-apps" { meta.mainProgram = "rime-web-app"; } ''
  install -Dm755 ${launcher} $out/bin/rime-web-app
  mkdir -p $out/share/icons/hicolor/scalable/apps
  ${lib.concatStrings (lib.mapAttrsToList install apps)}
''
