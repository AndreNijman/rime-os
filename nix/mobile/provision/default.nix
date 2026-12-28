# rime-mobile-provision: takes the Pixel 7a's firmware out of the owner's factory image, backs up the phone's radio
# and calibration partitions, and writes an image set to slot B by fastboot or from a rescue system (a dry run unless
# --write). README.md has the rules.
#
# It runs on the owner's computer, not on the phone. checkPhase runs tests/ against a stand-in fastboot and the real
# e2fsprogs, erofs-utils and android-tools below, so what is tested is what the wrapper puts on PATH.
{
  lib,
  stdenvNoCC,
  python3,
  makeWrapper,
  android-tools,
  e2fsprogs,
  erofs-utils,
  openssh,
  busybox,
}:

let
  tools = [
    android-tools
    e2fsprogs
    erofs-utils
    openssh
  ];
in
stdenvNoCC.mkDerivation {
  pname = "rime-mobile-provision";
  version = "0.1.0";

  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./rime_provision
      ./tests
    ];
  };

  nativeBuildInputs = [
    python3
    makeWrapper
  ];
  nativeCheckInputs = tools;
  doCheck = true;
  dontBuild = true;

  postPatch = ''
    patchShebangs tests
  '';

  checkPhase = ''
    runHook preCheck
    # busybox goes last, so its applets never stand in for the build's own tools: the suite calls it by name.
    PATH=$PATH:${busybox}/bin PYTHONPATH=$PWD python3 -m unittest discover -s tests -v
    runHook postCheck
  '';

  installPhase = ''
    runHook preInstall
    install -d $out/share/rime-mobile-provision
    cp -r rime_provision $out/share/rime-mobile-provision/
    makeWrapper ${python3.interpreter} $out/bin/rime-mobile-provision \
      --add-flags "-P -m rime_provision" \
      --set PYTHONPATH $out/share/rime-mobile-provision \
      --prefix PATH : ${lib.makeBinPath tools}
    runHook postInstall
  '';

  doInstallCheck = true;
  installCheckPhase = ''
    runHook preInstallCheck
    $out/bin/rime-mobile-provision flash --help | grep -F -- --write >/dev/null
    runHook postInstallCheck
  '';

  meta = {
    description = "Firmware extraction, partition backup and slot B flashing for Rime Mobile on the Pixel 7a";
    mainProgram = "rime-mobile-provision";
    platforms = lib.platforms.linux;
  };
}
