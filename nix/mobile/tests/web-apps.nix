# mobile-web-apps: the launcher, the menu entries and the browser policy of the web apps, and the shipped Chromium's
# Widevine module. No network, so it cannot see a service change its page.
{ pkgs, self }:

let
  phone = self.nixosConfigurations.rime-mobile;
  apps = import ../web-apps/apps.nix;
  chromium = pkgs.chromium.override { enableWideVine = true; };
  package = pkgs.callPackage ../web-apps/package.nix { inherit apps chromium; };
  # The launcher with a stand-in for Chromium that prints its arguments.
  probe = pkgs.callPackage ../web-apps/package.nix {
    inherit apps;
    chromium = pkgs.writeShellScriptBin "chromium" ''
      printf '%s\n' "$@"
      if [ -n "''${SUBSCRIBE-}" ]; then
        mkdir -p "$HOME/.local/share/rime-web-apps/Default"
        echo '{"gcm":{"push_messaging_application_id_map":{"wp:https://example.org/#a":"https://example.org/#0"}}}' \
          > "$HOME/.local/share/rime-web-apps/Default/Preferences"
      fi
    '' // {
      inherit (chromium) version;
      meta.mainProgram = "chromium";
    };
  };
in
pkgs.runCommand "rime-mobile-web-apps"
  {
    nativeBuildInputs = [ (pkgs.python3.withPackages (p: [ p.playwright ])) pkgs.jq pkgs.desktop-file-utils pkgs.libxml2 pkgs.imagemagick ];
    policy = builtins.toJSON phone.config.programs.chromium.extraOpts;
    apps = builtins.toJSON apps;
    # The phone's own Chromium, not the one this check builds: with the module, and only one of them.
    phoneChromium = pkgs.lib.boolToString (phone.pkgs.chromium.meta.license == pkgs.lib.licenses.unfree);
    passAsFile = [ "policy" "apps" ];
    FONTCONFIG_FILE = pkgs.makeFontsConf { fontDirectories = [ pkgs.dejavu_fonts ]; };
  }
  ''
    export HOME=$PWD/home; mkdir home
    unset XDG_DATA_HOME
    run=${pkgs.lib.getExe probe}
    profile="$HOME/.local/share/rime-web-apps"

    # Nobody has opened an app: the background service must not start a browser.
    $run --background > log
    grep -F 'nothing to run' log; if grep -F -- '--user-data-dir' log; then exit 1; fi
    # Opened, but no site may send notifications: Chromium ends with its last window, and still nothing starts.
    $run instagram > log; if grep -F -- '--load-extension' log; then exit 1; fi
    mkdir -p "$profile"; $run --background > log; grep -F 'nothing to run' log
    # A site subscribes while its window is open, as Chromium writes it down: from then on the browser stays.
    mkdir bin; printf '#!${pkgs.runtimeShell}\necho "$@" >> systemctl.log\n' > bin/systemctl; chmod +x bin/systemctl; PATH=$PWD/bin:$PATH
    SUBSCRIBE=1 $run instagram > log
    grep -Fx -- '--user start --no-block rime-web-apps.service' systemctl.log
    [ "$(wc -l < systemctl.log)" = 1 ]
    $run --background > log
    grep -Fx -- '--no-startup-window' log; if grep -F -- '--app=' log; then exit 1; fi
    for bad in "" --surprise 'instagram --no-sandbox' https://example.org/; do
      if $run $bad > log 2>&1; then echo "FAIL: accepted '$bad'"; exit 1; fi
      grep -F usage log
    done

    n=0
    for id in $(jq -r 'keys[]' "$appsPath"); do
      url=$(jq -r --arg id "$id" '.[$id].url' "$appsPath")
      case "$url" in https://*) ;; *) echo "FAIL: $id is not https"; exit 1 ;; esac
      entry=${package}/share/applications/rime-web-$id.desktop
      desktop-file-validate "$entry"
      grep -Fx "Exec=rime-web-app $id" "$entry" > /dev/null
      # The drawer's search reads these; an app without them is found by its name only.
      grep -E '^Keywords=.+' "$entry" > /dev/null || { echo "FAIL: $id has no keywords"; exit 1; }
      # One icon each, and none that is empty or dark, which would vanish on the shell's dark tile.
      icons=(${package}/share/icons/hicolor/*/apps/rime-web-$id.*)
      [ ''${#icons[@]} = 1 ] || { echo "FAIL: $id has ''${#icons[@]} icons"; exit 1; }
      case "''${icons[0]}" in
        *.svg) xmllint --noout "''${icons[0]}" ;;
        *) light=$(magick "''${icons[0]}" -background '#272727' -flatten -format '%[fx:max(maxima.r,max(maxima.g,maxima.b))>0.5]' info:)
          [ "$light" = 1 ] || { echo "FAIL: $id's icon cannot be seen on a dark tile"; exit 1; } ;;
      esac
      $run "$id" > log
      grep -Fx -- "--app=$url" log > /dev/null
      # One profile, so one browser and one sign-in for all of them.
      grep -Fx -- "--user-data-dir=$profile" log > /dev/null
      n=$((n + 1))
    done
    [ "$n" -gt 40 ] || { echo "FAIL: only $n apps"; exit 1; }
    echo "$n apps"

    # Policy covers every Chromium on the phone: no site is granted anything here, each has to ask.
    jq -e '.BackgroundModeEnabled' "$policyPath"
    ${pkgs.lib.getExe pkgs.jq} -e '.permissions == ["background"] and (has("host_permissions") | not) and (has("content_scripts") | not)' \
      ${../web-apps/extension/manifest.json}
    [ "$phoneChromium" = true ] || { echo "FAIL: the phone's Chromium has no Widevine module"; exit 1; }

    $run instagram | grep '^--user-agent=' | cut -d= -f2- > ua
    python3 ${./web-apps.py} ${pkgs.lib.getExe chromium} ${pkgs.lib.getExe pkgs.chromium} "$(cat ua)"
    touch $out
  ''
