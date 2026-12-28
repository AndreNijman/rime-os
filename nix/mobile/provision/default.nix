# rime-mobile-provision: takes the Pixel 7a's firmware out of the owner's factory image, backs up the phone's radio
# and calibration partitions, and writes an image set to slot B by fastboot or from a rescue system (a dry run unless
# --write). README.md has the rules.
#
# It runs on the owner's computer, not on the phone. checkPhase runs tests/ against a stand-in fastboot and the real
# e2fsprogs, erofs-utils and android-tools below, so what is tested is what the wrapper puts on PATH.
{
  lib,
  stdenvNoCC,
  fetchurl,
  python3,
  makeWrapper,
  runCommand,
  android-tools,
  e2fsprogs,
  erofs-utils,
  openssh,
  busybox,
  dtc,
  lz4,
  openssl,
}:

let
  # The camera settings extractor, one MIT-licensed file. It needs an ARM emulator and an ELF reader.
  # The patch lets it read December 2026's camera software, where some of the main sensor's modes don't pass its checks.
  # The mode Rime uses still has to match to the register.
  cameraExtractor = runCommand "extract-camera-data" {
    src = fetchurl {
      url = "https://raw.githubusercontent.com/omamobile/omamobile/076dd8cf4b34422b65f761f1c19601bff4c16c7d/tools/extract-camera-data";
      hash = "sha256-Wtg6aiAsqCHwV34z45u3tCF5AK3XjHD8wfiXvuk25Cc=";
    };
  } "patch --fuzz=0 -o $out $src ${./camera-extractor.patch}";
  python = python3.withPackages (p: [
    p.pyelftools
    p.unicorn
  ]);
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

  # The image set's checker comes from the builder's directory, so the two can't disagree about what a good set is. The
  # tests also run the builder itself.
  src = lib.fileset.toSource {
    root = ../..;
    fileset = lib.fileset.unions [
      ./rime_provision
      ./tests
      ../images/rime_mobile_images.py
      ../images/build_images.py
      ../images/lynx.json
      ../images/lynx-board.dts
      ../images/overlays
      ../../tests/mobile-images-board.dts
    ];
  };
  sourceRoot = "source/mobile/provision";

  nativeBuildInputs = [
    python3
    makeWrapper
  ];
  nativeCheckInputs = tools ++ [
    dtc
    lz4
    openssl
  ];
  doCheck = true;
  dontBuild = true;

  postPatch = ''
    patchShebangs tests
  '';

  checkPhase = ''
    runHook preCheck
    # busybox goes last, so its applets never stand in for the build's own tools: the suite calls it by name.
    PATH=$PATH:${busybox}/bin PYTHONPATH=$PWD:$PWD/../images python3 -m unittest discover -s tests -v
    runHook postCheck
  '';

  installPhase = ''
    runHook preInstall
    install -d $out/share/rime-mobile-provision
    cp -r rime_provision ../images/rime_mobile_images.py ../images/lynx.json $out/share/rime-mobile-provision/
    makeWrapper ${python.interpreter} $out/bin/rime-mobile-provision \
      --add-flags "-P -m rime_provision" \
      --set PYTHONPATH $out/share/rime-mobile-provision \
      --set RIME_CAMERA_EXTRACTOR ${cameraExtractor} \
      --prefix PATH : ${lib.makeBinPath tools}
    runHook postInstall
  '';

  doInstallCheck = true;
  installCheckPhase = ''
    runHook preInstallCheck
    $out/bin/rime-mobile-provision flash --help | grep -F -- --write >/dev/null
    # It imports the emulator first, and still knows the 7a's sensors.
    ${python.interpreter} -I ${cameraExtractor} --help | grep -F lynx-imx787 >/dev/null
    runHook postInstallCheck
  '';

  meta = {
    description = "Firmware extraction, partition backup and slot B flashing for Rime Mobile on the Pixel 7a";
    mainProgram = "rime-mobile-provision";
    platforms = lib.platforms.linux;
  };
}
