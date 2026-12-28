# earbuds (rime-vm) and mobile-earbuds (rime-mobile): Bluetooth audio as it would ship, read from the built system.
# rime-buds itself is tested against a simulated pair while it builds (nix/earbuds/tests), and moving the earbuds
# between two computers in rimed/rime-remoted/tests/end_to_end.rs.
{ pkgs, system }:

let
  top = system.system.build.toplevel;
in
pkgs.runCommand "rime-earbuds"
  {
    nativeBuildInputs = [ pkgs.jq pkgs.systemd system.services.pipewire.package ];
  }
  ''
    # The codecs these earbuds and Linux share, from the PipeWire that runs.
    plugins=${system.services.pipewire.package}/lib/spa-0.2/bluez5
    codecs() { for codec in ldac aac sbc; do test -s "$1/libspa-codec-bluez5-$codec.so" || { echo "no $codec"; return 1; }; done; }
    codecs $plugins
    mkdir less; cp $plugins/*.so less; rm less/*-ldac.so
    if codecs less > log; then echo "FAIL: a PipeWire without LDAC passed"; exit 1; fi
    grep -Fx 'no ldac' log

    # Calls switch the earbuds to the headset profile and back by themselves.
    wp=${system.services.pipewire.wireplumber.package}/share/wireplumber/wireplumber.conf
    spa-json-dump $wp | jq -e '."wireplumber.settings.schema"."bluetooth.autoswitch-to-headset-profile".default == true'

    units=${top}/etc/systemd/user
    # Both profiles come up, whichever the earbuds open first.
    dirs=$(sed -n 's/^Environment="XDG_DATA_DIRS=\(.*\)"$/\1/p' $units/wireplumber.service $units/wireplumber.service.d/*.conf 2> /dev/null)
    rules=$(IFS=:; for d in $dirs; do ls $d/wireplumber/wireplumber.conf.d/51-rime-earbuds.conf 2> /dev/null || :; done)
    test -n "$rules"
    spa-json-dump "$rules" | jq -e '."monitor.bluez.rules"[0].actions."update-props"."bluez5.auto-connect" == ["a2dp_sink", "hfp_hf"]'
    spa-json-dump "$rules" | jq -e '[."monitor.bluez.rules"[].matches[] | keys] == [["device.form-factor"], ["device.alias"]]'

    for unit in rime-buds mpris-proxy; do test -e $units/default.target.wants/$unit.service; done
    exe=$(sed -n 's/^ExecStart=\([^ ]*\) daemon$/\1/p' $units/rime-buds.service)
    test -x "$exe"; "$exe" --version
    grep -Fx 'ConditionUser=!@system' $units/rime-buds.service
    # What rime-remoted pauses with, on the PATH its unit gets.
    for tool in playerctl wpctl; do test -x ${top}/sw/bin/$tool; done
    test -e ${top}/etc/systemd/system/bluetooth.service
    touch $out
  ''
