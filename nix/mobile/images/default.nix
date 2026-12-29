# Rime Mobile's image set for one Pixel 7a: the five slot B boot images and the root image, checked, in one directory
# the flasher (nix/mobile/provision) takes. docs/mobile/images.md describes the format and the recipe.
#
# pkgs builds, hostPkgs is what runs on the phone (aarch64-linux). An x86 builder needs no emulator for anything here.
{ pkgs, hostPkgs }:

let
  inherit (pkgs) lib;
  device = lib.importJSON ./lynx.json;

  sources = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [ ./lynx.json ./lynx-board.dts ./overlays ./rime_mobile_images.py ./build_images.py ];
  };

  # AOSP's public test key. An unlocked Pixel takes a footer signed with any key but refuses one with no footer, so
  # this proves nothing about who built an image. A locked phone needs Rime's own key, which is never in a build.
  testKey = pkgs.fetchurl {
    name = "avb-testkey-rsa4096.b64";
    url = "https://android.googlesource.com/platform/external/avb/+/ba2dec4b035b0a3b61c5f8f8a74d86bcd450b1ee/test/data/testkey_rsa4096.pem?format=TEXT";
    hash = "sha256-5qt2JnvmWaLN1QclfuLxm4oKynyxPAjnBp2tiirUaiA=";
  };
in
rec {
  inherit device sources testKey;
  rime-mobile-image-check = checker;
  rime-mobile-stage1 = stage1;
  rime-mobile-set-owner = setOwner;
  rime-mobile-update = updater;

  # The checker as a command, and as a Python module at share/rime-mobile/rime_mobile_images.py.
  checker = pkgs.runCommand "rime-mobile-image-check" {
    nativeBuildInputs = [ pkgs.makeWrapper ];
    meta.mainProgram = "rime-mobile-image-check";
  } ''
    install -Dm644 ${sources}/rime_mobile_images.py ${sources}/lynx.json -t $out/share/rime-mobile
    makeWrapper ${lib.getExe pkgs.python3} $out/bin/rime-mobile-image-check \
      --add-flags "-B $out/share/rime-mobile/rime_mobile_images.py"
  '';

  # Puts the owner's account into a set on their own computer (nix/mobile/first-start).
  setOwner = pkgs.runCommand "rime-mobile-set-owner" {
    nativeBuildInputs = [ pkgs.makeWrapper ];
    meta.mainProgram = "rime-mobile-set-owner";
  } ''
    install -Dm644 ${../first-start/set_owner.py} $out/share/rime-mobile/set_owner.py
    install -m644 ${sources}/rime_mobile_images.py ${sources}/lynx.json -t $out/share/rime-mobile
    makeWrapper ${lib.getExe pkgs.python3} $out/bin/rime-mobile-set-owner \
      --add-flags "-B $out/share/rime-mobile/set_owner.py" \
      --prefix PATH : ${lib.makeBinPath [ pkgs.e2fsprogs pkgs.mkpasswd ]}
  '';

  # Updates a phone over ssh (nix/mobile/update).
  updater = pkgs.runCommand "rime-mobile-update" {
    nativeBuildInputs = [ pkgs.makeWrapper pkgs.shellcheck-minimal ];
    meta.mainProgram = "rime-mobile-update";
  } ''
    shellcheck -s bash ${../update/phone.sh}
    install -Dm644 ${../update/rime_mobile_update.py} $out/share/rime-mobile/rime_mobile_update.py
    install -m644 ${../update/phone.sh} $out/share/rime-mobile/phone.sh
    install -m644 ${sources}/rime_mobile_images.py ${sources}/lynx.json -t $out/share/rime-mobile
    makeWrapper ${lib.getExe pkgs.python3} $out/bin/rime-mobile-update \
      --add-flags "-B $out/share/rime-mobile/rime_mobile_update.py" \
      --prefix PATH : ${lib.makeBinPath [ pkgs.openssh pkgs.zstd ]}
  '';

  stage1 = import ../stage1 { inherit pkgs hostPkgs; };

  # A raw ext4 image of a NixOS system: its closure, and the profile the ramdisk starts. No bootloader and no secrets.
  # Blocks are 4096 bytes whatever the image's size: the phone's storage has 4096-byte sectors, and the kernel cannot
  # mount a file system with smaller blocks on it.
  mkRootImage = { toplevel }:
    (pkgs.callPackage "${pkgs.path}/nixos/lib/make-ext4-fs.nix" {
      storePaths = [ toplevel ];
      volumeLabel = device.root_label;
      populateImageCommands = ''
        mkdir -p files/etc files/nix/var/nix/profiles
        touch files/etc/NIXOS
        ln -s ${toplevel} files/nix/var/nix/profiles/system-1-link
        ln -s system-1-link files/nix/var/nix/profiles/system
      '';
    }).overrideAttrs {
      name = "rime-mobile-rootfs.img";
      env.MKE2FS_CONFIG = pkgs.runCommand "mke2fs.conf" { } ''
        sed 's/blocksize = 1024/blocksize = 4096/' ${pkgs.e2fsprogs.out}/etc/mke2fs.conf > $out
        grep -q 'blocksize = 4096' $out
      '';
    };

  # sourceRevision is the rime-os commit, 40 digits; a build from uncommitted files has none and passes null.
  mkImageSet = { rootfs, ... }@args: build "images" "--rootfs ${rootfs}" (removeAttrs args [ "rootfs" ]);

  # Boot images that only ever open the rescue shell, whatever is on userdata, and leave every partition read-only. For
  # tests that need nothing mounted. tools are files for the ramdisk's /tools.
  mkRescueSet = { tools ? [ ], ... }@args: build "rescue" "--rescue ${lib.concatStringsSep " " tools}" (removeAttrs args [ "tools" ]);

  # Boot images only, for a phone that runs Rime already (nix/mobile/update).
  mkBootSet = build "boot" "--boot";

  build = kind: contents: { kernelImage, dtb, overlays ? [ ], ramdisk ? "${stage1}/initrd", sourceRevision ? null }:
    pkgs.runCommand "rime-mobile-${kind}-${device.codename}" {
      nativeBuildInputs = [ pkgs.python3 pkgs.android-tools pkgs.dtc pkgs.lz4 pkgs.openssl ];
      # Reading a root image into the store twice is the cost; scanning it for references would only add to that.
      unsafeDiscardReferences.out = true;
      __structuredAttrs = true;
    } ''
      base64 -d ${testKey} > key.pem
      python3 -B ${sources}/build_images.py --kernel ${kernelImage} --dtb ${dtb} --ramdisk ${ramdisk} \
        ${contents} \
        ${lib.concatMapStringsSep " " (name: "--overlay ${name}") overlays} --avb-key key.pem \
        --source-revision ${if sourceRevision == null then lib.fixedWidthString 40 "0" "" else sourceRevision} \
        --out set
      mv set $out
    '';

  # A system as rime-mobile-update takes it. bases are systems the phone has already; their paths are left out.
  mkSystemBundle = { toplevel, kernelRelease, bases ? [ ] }:
    pkgs.runCommand "rime-mobile-system" { nativeBuildInputs = [ pkgs.nix pkgs.zstd pkgs.jq ]; } ''
      export NIX_STATE_DIR=$PWD/state NIX_REMOTE=
      nix-store --load-db < ${pkgs.closureInfo { rootPaths = [ toplevel ]; }}/registration
      sort ${pkgs.closureInfo { rootPaths = [ toplevel ]; }}/store-paths > all
      sort ${pkgs.closureInfo { rootPaths = bases; }}/store-paths > there
      mkdir $out
      comm -23 all there | xargs nix-store --export | zstd -T0 -10 -q -o $out/system.nar.zst
      jq -n --arg system ${toplevel} --arg kernel ${kernelRelease} \
        --arg sha256 "$(sha256sum < $out/system.nar.zst | cut -d ' ' -f 1)" \
        '{ format: "rime-mobile-system", version: 1, system: $system, kernel: $kernel, sha256: $sha256 }' > $out/system.json
    '';

  # What changes a phone from any earlier version to this one: the system, the boot images, and a second pair of boot
  # images that start the 7a's own display driver instead of the bootloader's framebuffer.
  forUpdate = { nixosSystem, kernel, sourceRevision ? null, bases ? [ ] }:
    let
      boot = {
        kernelImage = "${kernel}/Image";
        dtb = "${kernel}/dtbs/${device.dtb}";
        inherit sourceRevision;
      };
    in
    {
      system = mkSystemBundle {
        inherit ((withRoot { inherit nixosSystem kernel; }).config.system.build) toplevel;
        kernelRelease = kernel.modDirVersion;
        inherit bases;
      };
      boot = mkBootSet boot;
      bootDisplay = mkBootSet (boot // { overlays = [ "display" ]; });
      # The same with the modem described, for a system whose modem drivers wait for a person (nix/mobile/modem).
      bootModem = mkBootSet (boot // { overlays = [ "display" "modem" ]; });
    };

  # The set for a NixOS configuration (nixosConfigurations.rime-mobile) and the phone kernel (nix/mobile/kernel). The
  # system gets that kernel's modules, so both sides come from one build.
  forSystem = { nixosSystem, kernel, sourceRevision ? null }:
    mkImageSet {
      kernelImage = "${kernel}/Image";
      dtb = "${kernel}/dtbs/${device.dtb}";
      rootfs = mkRootImage { toplevel = (withRoot { inherit nixosSystem kernel; }).config.system.build.toplevel; };
      inherit sourceRevision;
    };

  withRoot = { nixosSystem, kernel }: nixosSystem.extendModules {
    modules = [ ./root-module.nix ({ pkgs, ... }: { boot.kernelPackages = pkgs.linuxPackagesFor kernel; }) ];
  };
}
