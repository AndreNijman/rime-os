# Roblox's own Android app, run by a cut-down Cordial (GPL-3.0-or-later). docs/nixos/roblox.md says what is left out
# and why. No Roblox code is in here: rime-roblox takes the user's copy and checks who signed it.
{ lib, rustPlatform, clangStdenv, fetchFromGitHub, makeDesktopItem, copyDesktopItems
, clang, cmake, pkg-config, wrapGAppsHook4
, alsa-lib, cairo, gdk-pixbuf, glib, glib-networking, graphene, gsettings-desktop-schemas, gtk4, libadwaita
, libpulseaudio, libxkbcommon, pango, pipewire, vulkan-loader, wayland, webkitgtk_6_0, zenity, zlib }:

let
  linker = fetchFromGitHub {
    owner = "minecraft-linux";
    repo = "mcpelauncher-linker";
    rev = "1ac3ea6c1cf4f73a84d73f0bff510fba94a7d0f2";
    hash = "sha256-Wr/i6Q01m+OpoSrL0cfFalmG3RfuyJp29663wE7ZBNQ=";
  };
  # The linker's own two submodules.
  bionic = fetchFromGitHub {
    owner = "minecraft-linux";
    repo = "android_bionic";
    rev = "081b55b1f45745b1e6f93c49b3831107542a426d";
    hash = "sha256-Cq1IKlNWtIUR5Ug4M3YgZ9wY9bCCyRi06NXyyH2Z7e0=";
  };
  core = fetchFromGitHub {
    owner = "minecraft-linux";
    repo = "android_core";
    rev = "0235714fbf5593df145e8f991f82c5926c2df2df";
    hash = "sha256-kok2WDYskmTMPsgX3F9MgwlRxdq0CZdPA1mOxCCKtRc=";
  };
  jnivm = fetchFromGitHub {
    owner = "ChristopherHX";
    repo = "libjnivm";
    rev = "f24b98c198fcc5c59a68d1efadd3f5791eb01c2e";
    hash = "sha256-K4+1Zo7AJIouIqnHn2ZE4GyrNrYOczmWYblLAnGYA5w=";
  };
in
rustPlatform.buildRustPackage.override { stdenv = clangStdenv; } {
  pname = "rime-roblox";
  version = "0.37.6";

  src = fetchFromGitHub {
    owner = "luohoa97";
    repo = "cordial";
    rev = "d92405ee278865a35c34fba1e6027dcf6d70cb40"; # v0.37.6
    hash = "sha256-+z224hJdVy6kLPyyTNlF1pS50BXdmzFsbnpNdM6iaVE=";
  };
  cargoHash = "sha256-9+7p+DZI1dU8Qcnv46KxqutB+HRWN3p1EJBFOt6mUY8=";

  patches = [ ./cut-down.patch ];
  postPatch = ''
    rm -rf third_party/mcpelauncher-linker third_party/libjnivm
    cp -r --no-preserve=mode ${linker} third_party/mcpelauncher-linker
    rmdir third_party/mcpelauncher-linker/{bionic,core}
    cp -r --no-preserve=mode ${bionic} third_party/mcpelauncher-linker/bionic
    cp -r --no-preserve=mode ${core} third_party/mcpelauncher-linker/core
    cp -r --no-preserve=mode ${jnivm} third_party/libjnivm
    # arm64's signal header uses __u128 since Linux 7.3, and the linker has its own, shorter linux/types.h.
    printf '\ntypedef unsigned __int128 __u128 __attribute__((aligned(16)));\n' \
      >> third_party/mcpelauncher-linker/include/linux/types.h
    install -Dm644 ${./rime-roblox.rs} crates/cordial-update/src/bin/rime-roblox.rs
  '';

  nativeBuildInputs = [ clang cmake copyDesktopItems pkg-config wrapGAppsHook4 ];
  dontUseCmakeConfigure = true;
  buildInputs = [
    alsa-lib cairo gdk-pixbuf glib glib-networking graphene gsettings-desktop-schemas gtk4 libadwaita libpulseaudio
    libxkbcommon pango pipewire wayland webkitgtk_6_0 zlib
  ];

  # Not cordial-shell: the profiles, settings, plugins and downloads are there.
  cargoBuildFlags = [ "-p" "cordial-runtime" "--bin" "cordial-run" "-p" "cordial-update" "--bin" "rime-roblox" ];
  buildFeatures = [ "cordial-runtime/webview" ];
  # Upstream's tests want a display, a network and its own settings.
  doCheck = false;

  desktopItems = [
    (makeDesktopItem {
      name = "rime-roblox";
      desktopName = "Roblox";
      comment = "Play Roblox from your own copy of its Android app";
      exec = "rime-roblox %u";
      icon = "applications-games";
      categories = [ "Game" ];
      mimeTypes = [ "x-scheme-handler/roblox" "x-scheme-handler/roblox-player" ];
    })
  ];

  postInstall = ''
    mkdir -p $out/libexec
    mv $out/bin/cordial-run $out/libexec/
    # Without WebKit the client builds and then has no sign-in page.
    readelf -d $out/libexec/cordial-run | grep -i webkit > /dev/null
  '';
  preFixup = ''
    gappsWrapperArgs+=(
      --prefix LD_LIBRARY_PATH : ${lib.makeLibraryPath [ alsa-lib libpulseaudio pipewire vulkan-loader ]}
      --prefix PATH : ${lib.makeBinPath [ zenity ]}
    )
  '';

  meta = {
    description = "Runs the user's own copy of Roblox's Android app";
    homepage = "https://github.com/luohoa97/cordial";
    license = lib.licenses.gpl3Plus;
    mainProgram = "rime-roblox";
    platforms = [ "aarch64-linux" "x86_64-linux" ];
  };
}
