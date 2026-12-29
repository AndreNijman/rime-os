# Waydroid for the phone. waydroid.patch: Vulkan on Mali GPUs driven by panthor, Android's own Mesa taught the Mali-G710
# (mali_g710.py), the phone's own battery level (battery.py), the phone's settings from /etc/rime/android.prop and files from /etc/rime/android-vendor, an APK install
# that starts Android when it is off and says how it went, and a tap on a notification that wakes a paused Android.
{ waydroid-nftables, libnotify, zenity, makeWrapper }:

waydroid-nftables.overrideAttrs (old: {
  patches = (old.patches or [ ]) ++ [ ./waydroid.patch ];
  nativeBuildInputs = old.nativeBuildInputs ++ [ makeWrapper ];
  postPatch = (old.postPatch or "") + ''
    cp ${./mali_g710.py} tools/helpers/mali_g710.py
    cp ${./battery.py} tools/helpers/battery.py
  '';
  postInstall = (old.postInstall or "") + ''
    install -Dm755 ${./install-apk.sh} $out/libexec/rime-install-apk
    patchShebangs --host $out/libexec/rime-install-apk
    wrapProgram $out/libexec/rime-install-apk --prefix PATH : "$out/bin:${libnotify}/bin:${zenity}/bin"
    entry=$(grep -rl 'Exec=waydroid app install' $out/share/applications)
    substituteInPlace $entry \
      --replace-fail 'Exec=waydroid app install %f' "Exec=$out/libexec/rime-install-apk %f" \
      --replace-fail 'Name=Install in Waydroid' 'Name=Install Android app'
  '';
})
