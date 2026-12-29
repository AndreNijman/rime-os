# mobile-android: Android stays off until it is opened, the firewall opens for it only while it runs, and Rime's changes
# to Waydroid do what they say (android.py). It starts no Android: the images are a download, and a build has no network.
{ pkgs, self }:

let
  phone = self.nixosConfigurations.rime-mobile.config;
  waydroid = phone.virtualisation.waydroid.package;
  python = pkgs.python3.withPackages (_: waydroid.propagatedBuildInputs);
  unit = phone.systemd.units."waydroid-container.service".unit;
  rest = phone.systemd.units."rime-android-rest.service".unit;
  vendor = phone.environment.etc."rime/android-vendor".source;
  pm = phone.systemd.units."rime-android-pm.socket".unit;
in
pkgs.runCommand "rime-mobile-android" { nativeBuildInputs = [ pkgs.iproute2 pkgs.nftables pkgs.util-linux pkgs.binutils ]; } ''
  unit=${unit}/waydroid-container.service
  units=${phone.system.build.etc}/etc/systemd/system
  test -e $units/waydroid-container.service
  if find $units/ -path '*.wants/*' -o -path '*.requires/*' | grep waydroid; then echo "FAIL: started at boot"; exit 1; fi

  # Opening Android is what starts it: D-Bus hands the container's name to the unit.
  grep -Fx 'SystemdService=waydroid-container.service' \
    ${waydroid}/share/dbus-1/system-services/id.waydro.Container.service

  # The unit's own firewall commands, on Rime's real policy, in a network namespace.
  add=$(sed -n 's/^ExecStartPre=//p' $unit); remove=$(sed -n 's/^ExecStopPost=//p' $unit)
  [ "''${add% waydroid0}" = "/run/current-system/sw/libexec/rime-firewall hotspot add" ]
  [ "''${remove% waydroid0}" = "/run/current-system/sw/libexec/rime-firewall hotspot remove" ]
  export add remove
  unshare --user --map-root-user --net ${pkgs.runtimeShell} -eu <<'EOF'
    firewall() { bash ${../../../files/system/libexec/rime-firewall} "''${@:2}"; }
    open() { nft list set inet rime hotspot_ifaces | grep -F '"waydroid0"' > /dev/null; }
    nft -f ${../../../files/system/nftables/rime.nft}
    if open; then echo "FAIL: open before Android runs"; exit 1; fi
    firewall $add; open || { echo "FAIL: Android gets no address"; exit 1; }
    firewall $remove; if open; then echo "FAIL: left open after Android stopped"; exit 1; fi
    echo "the firewall opened for waydroid0 and shut again"
  EOF

  HOME=$NIX_BUILD_TOP GI_TYPELIB_PATH=${pkgs.glib.out}/lib/girepository-1.0 PYTHONPATH=${waydroid}/lib/waydroid \
    ${python}/bin/python3 ${./android.py} ${phone.environment.etc."rime/android.prop".source} \
    ${vendor}

  # What replaces a function of Waydroid's screen library: Waydroid's is found through it, beside it, and its own copy of
  # the function is the one that is found first.
  library=${vendor}/lib64/hw/hwcomposer.rime.so
  readelf -hW $library | grep 'Machine: *AArch64'
  [ "$(readelf -dW $library | sed -n 's/.*(NEEDED).*\[\(.*\)\]/\1/p')" = hwcomposer.waydroid.so ]
  readelf -dW $library | grep -F '[$ORIGIN]'
  readelf --dyn-syms -W $library | grep -E 'FUNC +GLOBAL +DEFAULT +[0-9]+ _Z28snapshot_inactive_app_windowP7displayP6window$'

  # Android is paused by the program its own start brings, as root, for the phone's user.
  grep -E '^ExecStart=.*/python3 .*/rime_android_rest.py ${toString phone.rime.mobile.session.uid} com\.whatsapp$' ${rest}/rime-android-rest.service
  grep -Fx 'BindsTo=waydroid-container.service' ${rest}/rime-android-rest.service
  if grep '^User=' ${rest}/rime-android-rest.service; then echo "FAIL: only root can pause Android"; exit 1; fi
  ${pkgs.python3}/bin/python3 -B ${./android_rest.py} ${../android/rest}

  # Waydroid's link, with a network of its own at the far end.
  unshare --user --map-root-user --net ${pkgs.runtimeShell} -eu <<'EOF'
    ip link add waydroid0 type bridge
    ip addr add 192.168.240.1/24 dev waydroid0
    ip link set waydroid0 up
    unshare --net sleep 60 & far=$!
    until [ "$(readlink /proc/$far/ns/net)" != "$(readlink /proc/self/ns/net)" ]; do sleep 0.1; done
    ip link add near type veth peer name eth0 netns $far
    ip link set near master waydroid0 up
    nsenter --target $far --net ip addr add 192.168.240.2/24 dev eth0
    nsenter --target $far --net ip link set eth0 up
    ${pkgs.python3}/bin/python3 -B ${./android_push.py} ${../android/rest} $far
    kill $far
  EOF

  # Android starts with the phone only where an app that receives messages is installed.
  messages=${phone.systemd.user.units."rime-android-messages.service".unit}/rime-android-messages.service
  grep -Fx 'ConditionPathExists=|%h/.local/share/applications/waydroid.com.whatsapp.desktop' $messages
  grep -Fx 'ExecStart=${pkgs.lib.getExe waydroid} session start' $messages

  # Installing: only the phone's user may ask, and root's half gets the connection itself.
  grep -Fx 'ExecStartPost=${pkgs.coreutils}/bin/chown ${toString phone.rime.mobile.session.uid} /run/rime-android-pm.sock' ${pm}/rime-android-pm.socket
  grep -Fx 'SocketMode=0600' ${pm}/rime-android-pm.socket
  grep -Fx 'Accept=true' ${pm}/rime-android-pm.socket
  test -e $units/sockets.target.wants/rime-android-pm.socket
  grep -Fx 'StandardInput=socket' $units/rime-android-pm@.service
  test -x ${phone.system.path}/bin/rime-android-pm
  ${pkgs.python3}/bin/python3 -B ${./android_pm.py} ${../android/pm}

  # Opening an APK offers to install it. The program it names is there.
  installer=$(sed -n 's/^Exec=\(.*\) %f$/\1/p' ${waydroid}/share/applications/waydroid.app.install.desktop)
  grep -Fx 'MimeType=application/vnd.android.package-archive' ${waydroid}/share/applications/waydroid.app.install.desktop
  test -x "$installer"
  touch $out
''
