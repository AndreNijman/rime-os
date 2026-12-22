# Helium as Rime ships it (the catalogue's `helium`, D5). bootc installed `helium-bin` from the imput COPR; Helium is in
# neither nixpkgs nor Flathub, so Rime packages upstream's release tarball (github.com/imputnet/helium-linux):
#
#   - the bytes are pinned by sha256 (pins.nix), and the build checks upstream's detached OpenPGP signature on them
#     against the signing key kept beside the pins (helium/pubkey.asc), by fingerprint, so a pin that does not verify
#     fails the build, never a machine;
#   - the browser itself is packaged as nixpkgs packages Brave, another prebuilt Chromium (make-brave.nix): the
#     interpreter and rpath set on the binaries, the wrapGApps wrapper with the Chromium runtime libraries, the
#     Wayland flags NixOS sets through NIXOS_OZONE_WL, and the system's Vulkan loader instead of the bundled one.
{
  lib,
  stdenv,
  fetchurl,
  buildPackages,
  gnupg,
  alsa-lib,
  at-spi2-atk,
  at-spi2-core,
  atk,
  cairo,
  cups,
  dbus,
  expat,
  fontconfig,
  freetype,
  gdk-pixbuf,
  glib,
  adwaita-icon-theme,
  gsettings-desktop-schemas,
  gtk3,
  gtk4,
  qt6,
  libx11,
  libxscrnsaver,
  libxcomposite,
  libxcursor,
  libxdamage,
  libxext,
  libxfixes,
  libxi,
  libxrandr,
  libxrender,
  libxtst,
  libdrm,
  libkrb5,
  libuuid,
  libxkbcommon,
  libxshmfence,
  libgbm,
  nspr,
  nss,
  pango,
  pciutils,
  pipewire,
  snappy,
  speechd-minimal,
  udev,
  wayland,
  xdg-utils,
  coreutils,
  libxcb,
  vulkan-loader,
  zlib,
  libpulseaudio,
  libGL,
  libva,
}:

let
  pin = (import ./pins.nix).helium;

  deps = [
    alsa-lib
    at-spi2-atk
    at-spi2-core
    atk
    cairo
    cups
    dbus
    expat
    fontconfig
    freetype
    gdk-pixbuf
    glib
    gtk3
    gtk4
    libdrm
    libx11
    libGL
    libxkbcommon
    libxscrnsaver
    libxcomposite
    libxcursor
    libxdamage
    libxext
    libxfixes
    libxi
    libxrandr
    libxrender
    libxshmfence
    libxtst
    libuuid
    libgbm
    nspr
    nss
    pango
    pciutils
    pipewire
    udev
    wayland
    libxcb
    zlib
    snappy
    speechd-minimal
    libkrb5
    vulkan-loader
    qt6.qtbase
    libpulseaudio
    libva
  ];

  rpath = lib.makeLibraryPath deps + ":" + lib.makeSearchPathOutput "lib" "lib64" deps;

  tarball = fetchurl {
    url = "${pin.repo}/releases/download/${pin.version}/${pin.file}";
    inherit (pin) sha256;
  };

  # Upstream's signature over the pinned bytes, checked against the kept key, which must be the pinned fingerprint.
  verified = stdenv.mkDerivation {
    name = "rime-helium-verified-${pin.version}";
    nativeBuildInputs = [ gnupg ];
    dontUnpack = true;
    buildPhase = ''
      export GNUPGHOME=$(mktemp -d)
      gpg --batch --quiet --import ${pin.key}
      fpr=$(gpg --batch --with-colons --fingerprint | awk -F: '$1 == "fpr" { print $10; exit }')
      [ "$fpr" = "${pin.fingerprint}" ] || { echo "helium/pubkey.asc is $fpr, not the pinned ${pin.fingerprint}" >&2; exit 1; }
      gpg --batch --export ${pin.fingerprint} > key.gpg
      gpgv --keyring ./key.gpg ${pin.signature} ${tarball}
    '';
    installPhase = ''
      mkdir $out
      ln -s ${tarball} $out/helium.tar.xz
    '';
    dontFixup = true;
  };
in
stdenv.mkDerivation {
  pname = "rime-helium";
  inherit (pin) version;

  __structuredAttrs = true;
  strictDeps = true;

  src = "${verified}/helium.tar.xz";
  sourceRoot = "helium-${pin.version}-x86_64_linux";
  unpackCmd = "tar -xJf $curSrc";

  dontConfigure = true;
  dontBuild = true;
  dontPatchELF = true;
  doInstallCheck = true;

  nativeBuildInputs = [
    (buildPackages.wrapGAppsHook3.override { makeWrapper = buildPackages.makeShellWrapper; })
  ];

  buildInputs = [
    glib
    gsettings-desktop-schemas
    gtk3
    gtk4
    adwaita-icon-theme
  ];

  installPhase = ''
    runHook preInstall

    dir=$out/opt/helium
    mkdir -p $dir $out/bin $out/share/applications $out/share/icons/hicolor/256x256/apps
    cp -a . $dir
    # Neither is used: Rime starts the binary through its own wrapper, and confines nothing with AppArmor.
    rm -f $dir/helium-wrapper $dir/apparmor.cfg

    for exe in $dir/helium $dir/helium_crashpad_handler $dir/chromedriver; do
      patchelf --set-interpreter "$(cat $NIX_CC/nix-support/dynamic-linker)" --set-rpath "${rpath}:$dir" $exe
    done

    # The bundled loader does not look in /run/opengl-driver for the drivers' ICDs; nixpkgs' does.
    rm $dir/libvulkan.so.1
    ln -s ${lib.getLib vulkan-loader}/lib/libvulkan.so.1 $dir/libvulkan.so.1

    ln -s $dir/helium $out/bin/helium
    ln -s $dir/product_logo_256.png $out/share/icons/hicolor/256x256/apps/helium.png
    install -m 644 $dir/helium.desktop $out/share/applications/helium.desktop
    substituteInPlace $out/share/applications/helium.desktop --replace-quiet "Exec=helium" "Exec=$out/bin/helium"

    runHook postInstall
  '';

  preFixup = ''
    gappsWrapperArgs+=(
      --prefix LD_LIBRARY_PATH : "${rpath}:$out/opt/helium"
      --suffix PATH : ${lib.makeBinPath [ xdg-utils coreutils ]}
      --set CHROME_WRAPPER helium
      --set CHROME_VERSION_EXTRA rime
      --add-flags "--enable-features=AcceleratedVideoDecodeLinuxGL,AcceleratedVideoEncoder\''${NIXOS_OZONE_WL:+\''${WAYLAND_DISPLAY:+,WaylandWindowDecorations --enable-wayland-ime=true}}"
      --add-flags "--disable-features=UseChromeOSDirectVideoDecoder"
      --add-flags "\''${NIXOS_OZONE_WL:+\''${WAYLAND_DISPLAY:+--ozone-platform-hint=auto}}"
    )
  '';

  installCheckPhase = ''
    $out/opt/helium/helium --version
  '';

  passthru = {
    inherit pin verified;
  };

  meta = {
    description = "Helium browser from upstream's signed release tarball, as Rime ships it";
    homepage = "https://helium.computer/";
    sourceProvenance = [ lib.sourceTypes.binaryNativeCode ];
    license = lib.licenses.gpl3Only;
    platforms = [ "x86_64-linux" ];
    mainProgram = "helium";
  };
}
