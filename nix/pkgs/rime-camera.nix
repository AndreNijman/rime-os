# Rime's Camera app: the part of it that is not QML (rime-shell's src/native/camera), and its launcher.
#
#   $out/lib/qt-6/qml/Rime/Camera/       sensors, live picture, films and sound
#   $out/bin/rime-photo                  makes a photo out of a burst of raw frames
#
# rime-camera.app <Rime Shell> is the app. Its screens are app-camera.qml in that shell's tree (rime-shell.nix, the path
# contract), and it takes them compiled from there:
#
#   $out/bin/rime-camera-app             the app, or a call to the running one: rime-camera-app ipc call camera status
#   $out/share/applications/org.rimeos.Camera.desktop, share/icons/hicolor/scalable/apps/org.rimeos.Camera.svg
{
  lib,
  stdenv,
  runCommand,
  makeWrapper,
  desktop-file-utils,
  pkg-config,
  qt6,
  quickshell,
  pipewire,
  libjpeg,
  libheif,
  libjxl,
  ffmpeg-headless,
  glib,
  xdg-utils,
  rime-shell-src,
  shellDir ? "/run/current-system/sw/share/rime-shell",
}:

let
  qmlPrefix = qt6.qtbase.qtQmlPrefix;
  version = "0-unstable-${rime-shell-src.shortRev or "local"}";
  # Only the files it needs, so that a change elsewhere in the shell doesn't compile the camera again.
  from = name: path: builtins.path { inherit name; path = rime-shell-src + path; };
in
stdenv.mkDerivation (finalAttrs: {
  pname = "rime-camera";
  version = "0";
  src = from "rime-camera-src" "/src/native/camera";

  nativeBuildInputs = [ pkg-config qt6.qtshadertools ];
  # The Qt quickshell runs on, or the plugin does not load.
  buildInputs = [ qt6.qtbase qt6.qtdeclarative pipewire libjpeg libheif libjxl ];
  dontWrapQtApps = true; # rime-photo has no window

  buildPhase = ''
    runHook preBuild
    sh ./build-camera.sh "$PWD/qml" ${qt6.qtbase}/libexec/moc ${qt6.qtbase}/libexec/rcc qsb
    sh ./build-photo.sh "$PWD/rime-photo"
    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    mkdir -p $out/${qmlPrefix}
    cp -r qml/Rime $out/${qmlPrefix}/
    install -Dm0755 rime-photo $out/bin/rime-photo
    runHook postInstall
  '';

  # A real QML engine loads the plugin and gets lenses from it; a file test would pass one that cannot be loaded. ffmpeg
  # must have what films are written with.
  doInstallCheck = true;
  nativeInstallCheckInputs = [ qt6.qtdeclarative ];
  installCheckPhase = ''
    runHook preInstallCheck
    probe=$(mktemp -d); mkdir -m700 $probe/run
    printf '%s\n' 'import Rime.Camera' 'Camera { active: true; onTold: if (lenses.length === 3) Qt.exit(0) }' > $probe/probe.qml
    HOME=$probe XDG_RUNTIME_DIR=$probe/run LC_ALL=C.UTF-8 RIME_CAMERA_FAKE=scene QT_QPA_PLATFORM=offscreen \
      QT_FORCE_STDERR_LOGGING=1 QML_IMPORT_PATH=$out/${qmlPrefix}:${qt6.qtdeclarative}/${qmlPrefix} timeout 60 qml $probe/probe.qml
    for encoder in libx264 aac; do
      ${lib.getExe ffmpeg-headless} -v error -hide_banner -h encoder=$encoder | grep "Encoder $encoder"
    done
    $out/bin/rime-photo looks | grep '"id"' > /dev/null
    # Every kind of photo the app can offer.
    [ "$($out/bin/rime-photo formats)" = '["jpg","heic","avif","jxl"]' ]
    runHook postInstallCheck
  '';

  passthru.app = shell: runCommand "rime-camera-app-${version}" {
    nativeBuildInputs = [ makeWrapper desktop-file-utils ];
    meta = finalAttrs.meta // { mainProgram = "rime-camera-app"; };
  } ''
    test -s ${shell}/share/rime-shell/app-camera.qml
    install -Dm0755 ${from "rime-camera-app" "/bin/rime-camera-app"} $out/bin/rime-camera-app
    patchShebangs $out/bin
    substituteInPlace $out/bin/rime-camera-app --replace-fail /usr/share/rime-shell ${shellDir}
    install -Dm0644 -t $out/share/applications ${from "rime-camera-entry" "/dots-extra/camera-app"}/org.rimeos.Camera.desktop
    install -Dm0644 -t $out/share/icons/hicolor/scalable/apps ${from "rime-camera-entry" "/dots-extra/camera-app"}/org.rimeos.Camera.svg
    desktop-file-validate $out/share/applications/org.rimeos.Camera.desktop
    grep -x 'Exec=rime-camera-app' $out/share/applications/org.rimeos.Camera.desktop
    wrapProgram $out/bin/rime-camera-app \
      --prefix QML_IMPORT_PATH : ${finalAttrs.finalPackage}/${qmlPrefix} \
      --prefix QML2_IMPORT_PATH : ${finalAttrs.finalPackage}/${qmlPrefix} \
      --prefix QT_PLUGIN_PATH : ${shell}/lib/rime-shell-qml/plugins \
      --set RIME_PHOTO ${finalAttrs.finalPackage}/bin/rime-photo \
      --set RIME_FFMPEG ${lib.getExe ffmpeg-headless} \
      --prefix PATH : ${lib.makeBinPath [ quickshell glib.bin xdg-utils ]}
  '';

  meta = {
    description = "The camera behind Rime's Camera app";
    homepage = "https://github.com/AndreNijman/rime-shell";
    license = lib.licenses.mit;
    platforms = lib.platforms.linux;
  };
})
