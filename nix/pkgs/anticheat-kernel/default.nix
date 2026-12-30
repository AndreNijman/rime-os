# The anti-cheat boot entry's kernel stack (docs/nixos/anticheat.md): Universal Blue's signed OGC kernel, its signed
# in-tree modules, and the NVIDIA, xone and xpadneo modules Universal Blue built and signed for that kernel, all
# consumed UNMODIFIED from the RPMs in the pinned OCI layers (./pin.nix). Nothing here compiles, strips, patches or
# re-signs a kernel image or a module: every derivation that touches them sets dontFixup (no strip, no patchelf, no
# patchShebangs) and copies files byte for byte; checks.anticheat-artifacts proves each file against the sha256 the
# vendor RPM's own header records for it.
#
# Not callPackage for the kernel: NixOS's boot.kernelPackages calls kernel.override { features, randstructSeed,
# kernelPatches }, so the kernel is lib.makeOverridable itself and refuses any patch or randstruct seed (a prebuilt,
# signed image cannot take either).
{ pkgs }:

let
  inherit (pkgs) lib stdenvNoCC;
  pin = import ./pin.nix;
  fetch = pkgs.callPackage ./fetch.nix { };
  rel = pin.kernelRelease;

  rpms = {
    akmods = fetch {
      name = "ublue-akmods-${rel}-rpms";
      inherit (pin.akmods) repository layer rpms;
      outputHash = "sha256-T4jEAH7P8pgAhvqeRIagthchz2vk4B1ZF7duITgY8CI=";
    };
    nvidia = fetch {
      name = "ublue-akmods-nvidia-open-${rel}-rpms";
      inherit (pin.nvidia) repository layer rpms;
      outputHash = "sha256-KpbMsZ6WZ2ICuzy+MpR2ot22AJ48S2mqOKipCrIOb9A=";
    };
  };
  rpm = dir: path: "${dir}/${builtins.baseNameOf path}";
  rpmNamed =
    set: prefix:
    let
      m = lib.filter (p: lib.hasPrefix prefix (builtins.baseNameOf p)) (builtins.attrNames pin.${set}.rpms);
    in
    assert lib.assertMsg (builtins.length m == 1) "anticheat-kernel: ${prefix}* matches ${toString (builtins.length m)} RPMs in pin.nix";
    rpm rpms.${set} (builtins.head m);

  # The committed vendor config, read at evaluation time (no import-from-derivation); the kernel's build refuses a
  # config that differs from the one in the RPM, so this can never describe another kernel.
  configfile = ./config;
  configLines = lib.splitString "\n" (builtins.readFile configfile);
  configAttrs = lib.listToAttrs (
    lib.concatMap (
      line:
      let
        m = lib.match "(CONFIG_[^=]+)=([ym])" line;
      in
      lib.optional (m != null) {
        name = lib.elemAt m 0;
        value = lib.elemAt m 1;
      }
    ) configLines
  );
  kconfig =
    let
      n = a: "CONFIG_" + a;
      self = {
        isSet = a: configAttrs ? ${n a};
        getValue = a: configAttrs.${n a} or null;
        isYes = a: self.getValue a == "y";
        isNo = a: self.getValue a == "n";
        isModule = a: self.getValue a == "m";
        isEnabled = a: self.isModule a || self.isYes a;
        isDisabled = a: !(self.isSet a) || self.isNo a;
      };
    in
    self // configAttrs;
  configHas = line: lib.elem line configLines;

  # Through a file, not a pipe: the payload carries 8-9 KiB after its cpio trailer (kernel-core, kernel-modules),
  # cpio exits at the trailer, and rpm2cpio's last write can then fail ("Error writing archive: Write error",
  # seen on a hosted run of checks.boot-esp-budget), which pipefail turns into a failed build.
  unpackRpms = files: ''
    mkdir -p rpmroot
    for r in ${lib.escapeShellArgs files}; do
      rpm2cpio "$r" > payload.cpio
      (cd rpmroot && cpio -idm --quiet --no-absolute-filenames) < payload.cpio
      rm payload.cpio
    done
  '';
  nativeBuildInputs = [
    pkgs.rpm
    pkgs.cpio
    pkgs.kmod
  ];

  kernel = lib.makeOverridable (
    {
      kernelPatches ? [ ],
      randstructSeed ? "",
      features ? { },
      ...
    }:
    assert lib.assertMsg (kernelPatches == [ ])
      "The anti-cheat kernel is Universal Blue's signed image: it cannot take boot.kernelPatches (got ${toString (map (p: p.name or "?") kernelPatches)}).";
    assert lib.assertMsg (randstructSeed == "")
      "The anti-cheat kernel is Universal Blue's signed image: it cannot take boot.kernel.randstructSeed.";
    stdenvNoCC.mkDerivation {
      pname = "linux-anticheat";
      inherit (pin) version;
      inherit nativeBuildInputs;
      dontUnpack = true;
      dontConfigure = true;
      dontBuild = true;
      # No strip (it would drop the modules' appended signatures), no patchelf, no patchShebangs.
      dontFixup = true;
      installPhase = ''
        runHook preInstall
        ${unpackRpms [
          (rpmNamed "akmods" "kernel-core-")
          (rpmNamed "akmods" "kernel-modules-")
        ]}
        m=rpmroot/lib/modules/${rel}
        cmp ${configfile} "$m/config" || {
          echo "nix/pkgs/anticheat-kernel/config is not the vendor kernel's config: run nix build .#rime-anticheat-kernel-config and commit it" >&2
          exit 1
        }
        mkdir -p $out/lib/modules
        cp "$m/vmlinuz" $out/bzImage
        cp "$m/System.map" "$m/config" $out/
        rm "$m/vmlinuz" "$m/.vmlinuz.hmac" "$m/System.map" "$m/config"
        mv "$m" $out/lib/modules/${rel}
        # The RPM ships no modules.dep or modules.alias (Fedora runs depmod in %posttrans). Without them a system
        # whose only module package is this kernel (aggregateModules then links this tree as it is) can modprobe
        # nothing: measured in nix/probe/ovmf/anticheat-nixos with the controllers off. depmod writes its index
        # files only; no .ko changes (checks.anticheat-artifacts).
        depmod -b $out -a ${rel}
        test -s $out/lib/modules/${rel}/modules.dep
        # nixpkgs' module aggregator (aggregateModules) concatenates the kmodigest certificates that Nix-built kernels
        # carry (modules.cer). This kernel has none: Universal Blue signed its modules with keys its signed image
        # already trusts. An empty file lets the aggregation run; nothing reads it for this kernel (it only feeds
        # nixpkgs' rebuildImage, which is never applied to a vendor image).
        touch $out/lib/modules/${rel}/modules.cer
        # aggregateModules treats every modules.dep line past modules.order's length as an external module and reads
        # its <module>.ko.cer. This tree's modules.dep is not in modules.order's order (depmod sorts it), so any
        # module can land there: every module gets an empty one. The .ko files themselves are not touched.
        find $out/lib/modules/${rel}/kernel -name '*.ko*' -exec sh -c 'for m; do : > "''${m%.ko*}.ko.cer"; done' sh {} +
        runHook postInstall
      '';
      passthru = {
        inherit (pin) version;
        modDirVersion = rel;
        config = kconfig;
        inherit configfile;
        target = "bzImage";
        kernelPatches = [ ];
        features = {
          ia32Emulation = configHas "CONFIG_IA32_EMULATION=y";
          efiBootStub = configHas "CONFIG_EFI_STUB=y";
          netfilterRPFilter = configHas "CONFIG_IP6_NF_MATCH_RPFILTER=m" || configHas "CONFIG_IP6_NF_MATCH_RPFILTER=y";
        }
        // features;
        # No device trees: an x86 image (NixOS's toplevel links dtbs only when this is true).
        buildDTBs = false;
        isZen = false;
        withRust = false;
        baseVersion = pin.version;
        kernelOlder = lib.versionOlder pin.version;
        kernelAtLeast = lib.versionAtLeast pin.version;
        inherit rpms pin;
      };
      meta = {
        description = "Universal Blue's signed OGC kernel ${rel}, unmodified (the anti-cheat boot entry)";
        platforms = [ "x86_64-linux" ];
        sourceProvenance = [ lib.sourceTypes.binaryNativeCode ];
        license = lib.licenses.gpl2Only;
      };
    }
  ) { };

  # One package per vendor kmod RPM: lib/modules/<release>/extra/... exactly as the RPM ships it, plus the empty
  # <module>.ko.cer each module needs for aggregateModules' certificate step (see modules.cer above).
  kmod =
    pname: set: prefix:
    stdenvNoCC.mkDerivation {
      inherit pname;
      version = rel;
      inherit nativeBuildInputs;
      dontUnpack = true;
      dontConfigure = true;
      dontBuild = true;
      dontFixup = true;
      installPhase = ''
        runHook preInstall
        ${unpackRpms [ (rpmNamed set prefix) ]}
        mkdir -p $out/lib/modules/${rel}
        mv rpmroot/lib/modules/${rel}/extra $out/lib/modules/${rel}/extra
        n=0
        while IFS= read -r -d "" ko; do
          : > "''${ko%.ko*}.ko.cer"; n=$((n + 1))
        done < <(find $out -name '*.ko*' ! -name '*.cer' -print0)
        [ "$n" -gt 0 ] || { echo "${pname}: no module in ${prefix}*" >&2; exit 1; }
        runHook postInstall
      '';
      meta.platforms = [ "x86_64-linux" ];
    };

  nvidiaKmod = kmod "kmod-nvidia-open-ublue" "nvidia" "kmod-nvidia-";
  xone = kmod "kmod-xone-ublue" "akmods" "kmod-xone-";
  xpadneo = kmod "kmod-xpadneo-ublue" "akmods" "kmod-xpadneo-";

  # Universal Blue's signing certificate, the MOK the game entry needs (docs/nixos/anticheat.md "Enrolling").
  cert = stdenvNoCC.mkDerivation {
    pname = "ublue-kernel-signing-cert";
    version = "0.8";
    inherit nativeBuildInputs;
    dontUnpack = true;
    dontFixup = true;
    installPhase = ''
      ${unpackRpms [ (rpmNamed "akmods" "ublue-os-akmods-addons-") ]}
      install -Dm644 rpmroot/etc/pki/akmods/certs/akmods-ublue.der $out/share/rime-anticheat/ub-kernel-signing.der
      echo "${pin.certSha256}  $out/share/rime-anticheat/ub-kernel-signing.der" | sha256sum -c
    '';
  };

  # The NVIDIA userspace that matches the vendor kmod (./nvidia.nix), with the vendor kmod as its `open` module.
  nvidia = import ./nvidia.nix { inherit pkgs pin nvidiaKmod; };

  # nixpkgs' kmod is built without OpenSSL, and its `modinfo -F signer` prints nothing for a PKCS#7 module signature
  # (measured: empty output, exit 0, on these modules). The checker and the tests read signers with this build. The
  # system's own kmod is not replaced.
  kmodSigner = pkgs.kmod.overrideAttrs (o: {
    pname = "kmod-with-openssl";
    buildInputs = o.buildInputs ++ [ pkgs.openssl ];
    # Meson builds kmod now; the last value of a repeated option wins.
    mesonFlags = o.mesonFlags ++ [ "-Dopenssl=enabled" ];
  });

  # linuxPackages for the vendor kernel. Nothing in it may be BUILT against this kernel (there are no headers, and a
  # module Rime compiled would be unsigned and refused under module.sig_enforce=1): the specialisation uses only
  # `kernel`, `rimeNvidia` and the vendor kmods above. A module that tries to build fails on the missing kernel.dev.
  kernelPackages = (pkgs.linuxPackagesFor kernel).extend (
    _self: _super: {
      rimeNvidia = nvidia;
      anticheatXone = xone;
      anticheatXpadneo = xpadneo;
    }
  );
in
{
  inherit
    kernel
    kernelPackages
    nvidiaKmod
    xone
    xpadneo
    cert
    nvidia
    rpms
    pin
    kmodSigner
    ;
  # `nix build .#rime-anticheat-kernel-config`: the config to commit as ./config after a bump.
  config = stdenvNoCC.mkDerivation {
    name = "anticheat-kernel-config";
    inherit nativeBuildInputs;
    dontUnpack = true;
    installPhase = ''
      ${unpackRpms [ (rpmNamed "akmods" "kernel-core-") ]}
      cp rpmroot/lib/modules/${rel}/config $out
    '';
  };
}
