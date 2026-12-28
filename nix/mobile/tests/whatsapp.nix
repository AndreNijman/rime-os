# mobile-whatsapp: the launcher, the policy and the phone layout of the WhatsApp app. No account and no network, so it
# cannot see WhatsApp change its page.
{ pkgs, self }:

let
  phone = self.nixosConfigurations.rime-mobile.config;
  package = pkgs.callPackage ../whatsapp/package.nix { };
  # The launcher with a stand-in for Chromium that prints its arguments.
  probe = pkgs.callPackage ../whatsapp/package.nix {
    chromium = pkgs.writeShellScriptBin "chromium" ''printf '%s\n' "$@"'' // { meta.mainProgram = "chromium"; };
  };
in
pkgs.runCommand "rime-mobile-whatsapp"
  {
    nativeBuildInputs = [ (pkgs.python3.withPackages (p: [ p.playwright ])) pkgs.jq pkgs.desktop-file-utils ];
    policy = builtins.toJSON phone.programs.chromium.extraOpts;
    passAsFile = [ "policy" ];
    FONTCONFIG_FILE = pkgs.makeFontsConf { fontDirectories = [ pkgs.dejavu_fonts ]; };
  }
  ''
    export HOME=$PWD/home; mkdir home
    unset XDG_DATA_HOME
    run=${pkgs.lib.getExe probe}

    # Nobody has linked an account: the background service must not start a browser.
    $run --background > log
    grep -F 'nothing to run' log; if grep -F -- '--load-extension' log; then exit 1; fi
    $run > log
    grep -Fx -- '--app=https://web.whatsapp.com/' log
    grep -Fx -- "--user-data-dir=$HOME/.local/share/rime-whatsapp" log
    mkdir -p "$HOME/.local/share/rime-whatsapp"
    $run --background > log
    grep -Fx -- '--no-startup-window' log; if grep -F -- '--app=' log; then exit 1; fi
    if $run --surprise 2> log; then echo "FAIL: an unknown argument was accepted"; exit 1; fi
    grep -F usage log
    # The page must see Chromium as it is. A borrowed user agent is what an unofficial client does.
    if grep -rF -- '--user-agent' ${package}/bin; then exit 1; fi

    desktop-file-validate ${package}/share/applications/rime-whatsapp.desktop
    test -s ${package}/share/icons/hicolor/scalable/apps/rime-whatsapp.svg

    # Policy is for every Chromium on the phone: WhatsApp's origin and no other.
    jq -e '.BackgroundModeEnabled and ([.NotificationsAllowedForUrls, .AudioCaptureAllowedUrls, .VideoCaptureAllowedUrls]
      | all(. == ["https://web.whatsapp.com"]))' "$policyPath"

    extension=$(grep -o -- '--load-extension=[^ ]*' ${package}/bin/rime-whatsapp | cut -d= -f2)
    jq -e '.permissions == ["background"] and (has("host_permissions") | not)
      and .content_scripts[0].matches == ["https://web.whatsapp.com/*"]' "$extension/manifest.json"
    python3 ${./whatsapp.py} ${pkgs.lib.getExe pkgs.chromium} "$extension"
    touch $out
  ''
