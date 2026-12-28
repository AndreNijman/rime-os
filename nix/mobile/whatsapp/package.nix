# WhatsApp for the phone: WhatsApp's own web client, in Chromium, in its own profile. docs/nixos/whatsapp.md.
{ lib, runCommand, writeShellScript, makeDesktopItem, chromium }:

let
  extension = ./extension;

  launcher = writeShellScript "rime-whatsapp" ''
    set -eu
    # The linked account lives here, apart from any other Chromium profile.
    profile="''${XDG_DATA_HOME:-$HOME/.local/share}/rime-whatsapp"

    case "''${1-}" in
      "") set -- --app=https://web.whatsapp.com/ ;;
      # No window: Chromium keeps only its push connection until the app is opened.
      --background)
        [ -d "$profile" ] || { echo "rime-whatsapp: not opened on this phone yet, nothing to run"; exit 0; }
        set -- --no-startup-window ;;
      *) echo "usage: rime-whatsapp [--background]" >&2; exit 2 ;;
    esac

    umask 077
    exec ${lib.getExe chromium} \
      --user-data-dir="$profile" \
      --load-extension=${extension} \
      --ozone-platform=wayland \
      --enable-wayland-ime \
      --wayland-text-input-version=3 \
      --enable-features=WebRtcPipeWireCamera,OverlayScrollbar \
      --password-store=basic \
      --no-first-run \
      --no-default-browser-check \
      "$@"
  '';

  desktop = makeDesktopItem {
    name = "rime-whatsapp";
    desktopName = "WhatsApp";
    genericName = "Messages and calls";
    exec = "rime-whatsapp";
    icon = "rime-whatsapp";
    categories = [ "Network" "InstantMessaging" ];
    # The app id Chromium gives an --app window.
    startupWMClass = "chrome-web.whatsapp.com__-Default";
  };
in
runCommand "rime-whatsapp" { meta.mainProgram = "rime-whatsapp"; } ''
  install -Dm755 ${launcher} $out/bin/rime-whatsapp
  install -Dm644 ${desktop}/share/applications/rime-whatsapp.desktop -t $out/share/applications
  install -Dm644 ${./icon.svg} $out/share/icons/hicolor/scalable/apps/rime-whatsapp.svg
''
