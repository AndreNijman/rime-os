# mobile-whatsapp: the launcher, the policy, the phone layout and the call inhibitor of the WhatsApp app. No account and no network, so it
# cannot see WhatsApp change its page.
{ pkgs, self }:

let
  phone = self.nixosConfigurations.rime-mobile.config;
  package = pkgs.callPackage ../whatsapp/package.nix { };
  bridge = pkgs.callPackage ../whatsapp/inhibit-bridge.nix { };
  # The launcher with a stand-in for Chromium that prints its arguments.
  probe = pkgs.callPackage ../whatsapp/package.nix {
    chromium = pkgs.writeShellScriptBin "chromium" ''
      printf '%s\n' "$@"
      if [ -n "''${SUBSCRIBE-}" ]; then
        mkdir -p "$HOME/.local/share/rime-whatsapp/Default"
        echo '{"gcm":{"push_messaging_application_id_map":{"wp:https://example.org/#a":"https://example.org/#0"}}}' \
          > "$HOME/.local/share/rime-whatsapp/Default/Preferences"
      fi
    '' // { meta.mainProgram = "chromium"; };
  };
in
pkgs.runCommand "rime-mobile-whatsapp"
  {
    nativeBuildInputs = [ (pkgs.python3.withPackages (p: [ p.playwright p.dbus-next ])) pkgs.jq pkgs.desktop-file-utils pkgs.dbus pkgs.labwc pkgs.iproute2 pkgs.util-linux ];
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
    # Opened, but not linked: Chromium ends with its window, and still nothing starts.
    grep -F -- '-rime-whatsapp-extension' log
    mkdir -p "$HOME/.local/share/rime-whatsapp/Default"
    echo '{"gcm":{"push_messaging_application_id_map":{}}}' > "$HOME/.local/share/rime-whatsapp/Default/Preferences"
    $run --background > log; grep -F 'nothing to run' log
    # A site subscribes while its window is open, as Chromium writes it down: from then on the browser stays.
    mkdir bin; printf '#!${pkgs.runtimeShell}\necho "$@" >> systemctl.log\n' > bin/systemctl; chmod +x bin/systemctl; PATH=$PWD/bin:$PATH
    SUBSCRIBE=1 $run > log
    grep -Fx -- '--user start --no-block rime-whatsapp.service' systemctl.log
    [ "$(wc -l < systemctl.log)" = 1 ]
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

    extension=$(sed -n 's/^ *run_browser \([^ ]*\) .*/\1/p' ${package}/bin/rime-whatsapp)
    ending=$(sed -n 's/^ *run_browser [^ ]* \([^ ]*\) .*/\1/p' ${package}/bin/rime-whatsapp)
    jq -e 'has("permissions") | not' "$ending/manifest.json"
    jq -e '.permissions == ["background"] and (has("host_permissions") | not)
      and .content_scripts[0].matches == ["https://web.whatsapp.com/*"]' "$extension/manifest.json"
    python3 ${./whatsapp.py} ${pkgs.lib.getExe pkgs.chromium} "$extension"

    # A call keeps the phone awake. The outer bus is the system one.
    export XDG_RUNTIME_DIR=$PWD/run XDG_CURRENT_DESKTOP=labwc:wlroots
    mkdir -m 700 run
    WLR_BACKENDS=headless WLR_RENDERER=pixman labwc > labwc.log 2>&1 &
    for _ in $(seq 100); do [ -S run/wayland-0 ] && break; sleep 0.1; done
    [ -S run/wayland-0 ] || { cat labwc.log; exit 1; }
    # WebRTC wants an address that is not loopback and a default route. The build sandbox has neither, so the call
    # gets a network of its own.
    cat > in-session <<'EOF'
    set -e
    ip link add call type veth peer name far
    ip addr add 192.0.2.1/24 dev call
    ip link set lo up; ip link set call up; ip link set far up
    ip route add default via 192.0.2.2
    session="dbus-run-session --config-file=${pkgs.dbus}/share/dbus-1/session.conf --"
    exec $session sh -c "DBUS_SYSTEM_BUS_ADDRESS=\$DBUS_SESSION_BUS_ADDRESS exec $session \
      python3 ${./inhibit.py} ${pkgs.lib.getExe pkgs.chromium} ${pkgs.lib.getExe bridge}"
    EOF
    WAYLAND_DISPLAY=wayland-0 unshare --map-root-user --net sh in-session
    kill %1
    touch $out
  ''
