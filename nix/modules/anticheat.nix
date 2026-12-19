# The anti-cheat game kernel: a second boot entry that meets Easy Anti-Cheat Linux v2 (docs/nixos/anticheat.md).
#
# A NixOS specialisation of the running configuration, so it is the same system (users, desktop, Steam, every
# setting) started on a different kernel with a different command line:
#
#   kernel       Universal Blue's signed OGC kernel, its in-tree modules and its signed NVIDIA, xone and xpadneo
#                modules, unmodified (pkgs.rime.rime-anticheat, nix/pkgs/anticheat-kernel). Rime's own kernel and
#                every module Rime builds stay out: under module.sig_enforce=1 an unsigned module is refused.
#   cmdline      lockdown=integrity, module.sig_enforce=1, sysctl.kernel.kexec_load_disabled=1, intel_iommu=on,
#                iommu.passthrough=0; the BPF LSM is already in security.lsm. ONLY this entry: the default entry's
#                command line is not touched (checks.anticheat-entry asserts both).
#   NVIDIA       the userspace at the signed kmod's release (620.85.02), the same policy as the default entry
#                (nix/modules/kernel.nix, nvidia block).
#   EAC service  the units Epic's EasyAntiCheat_EOS_Setup installs on other distributions, declared here because
#                NixOS's systemd does not read /usr/lib/systemd/system; inert until the setup has put its binary at
#                /usr/local/bin/easyanticheat_eos. nix-ld gives that binary the FHS loader it was linked against.
#
# The entry is listed by rime-boot (it reads <toplevel>/rime-boot-entry) for the current and the booted generation,
# and `sudo rime anticheat boot-once` starts it once. Under Secure Boot rime-boot lists it only once Universal Blue's
# certificate is in the MOK list or db (<toplevel>/rime-boot-entry-keys): without it shim refuses this kernel.
#
# OFF unless a machine opts in. It is the catalogue feature `anticheat` (nix/catalogue/catalogue.nix, requires
# gaming): `sudo rime anticheat enable` switches it on and installs the release's variant built with it
# (nix/release/variants.nix: plain-anticheat-gaming and every desktop/virtualization combination of it). A machine
# that has not opted in runs a variant without this module's specialisation, cert or checker.
{
  config,
  lib,
  pkgs,
  ...
}:

let
  cfg = config.rime.anticheat;
  kc = config.rime.kernel;
  ac = pkgs.rime.rime-anticheat;
  checker = pkgs.rime.rime-anticheat-check.override {
    oneshot = config.system.build.rimeBootOneshot or "";
    hook = if config.system.build ? rimeBootHook then "${config.system.build.rimeBootHook}" else "";
  };
  title = "game kernel, anti-cheat";
  params = [
    "lockdown=integrity"
    "module.sig_enforce=1"
    "sysctl.kernel.kexec_load_disabled=1"
    "intel_iommu=on"
    "iommu.passthrough=0"
  ];
  # What Universal Blue's xone-kmod-common and xpadneo-kmod-common RPMs put in /usr/lib/modprobe.d (read from the
  # pinned akmods layer, 2026-12-18), so the game entry's controllers behave as on the systems those modules were
  # built for. xpad is not blacklisted there (nor on the bootc image running this kernel), and Rime's xpad-noone
  # is a Rime-built module that sig_enforce would refuse.
  vendorModprobe = ''
    blacklist mt76x2u
    alias hid:b0005g*v0000045Ep000002E0 hid_xpadneo
    alias hid:b0005g*v0000045Ep000002FD hid_xpadneo
    alias hid:b0005g*v0000045Ep00000B05 hid_xpadneo
    alias hid:b0005g*v0000045Ep00000B13 hid_xpadneo
    alias hid:b0005g*v0000045Ep00000B20 hid_xpadneo
    alias hid:b0005g*v0000045Ep00000B22 hid_xpadneo
    alias hid:b0005g*v00000B05p00001ABD hid_xpadneo
  '';
  eacBin = "/usr/local/bin/easyanticheat_eos";
  # nixpkgs' default initrd modules that Universal Blue's kernel does not build (measured 2026-12-19 with modprobe
  # --show-depends against the vendor tree: pcips2, a PCI PS/2 controller, CONFIG_SERIO_PCIPS2 is not set; and
  # xhci_pci_prom21). checks.anticheat-artifacts proves every OTHER requested initrd module is in the initrd.
  absentInitrdModules = [
    "pcips2"
    "xhci_pci_prom21"
  ];

  # The default entry's kernel choices, as the specialisation sees them (rime.kernel.enable is forced off there).
  parent = cfg.parent;
in
{
  options.rime.anticheat = {
    enable = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = ''
        The "game kernel, anti-cheat" boot entry (docs/nixos/anticheat.md). It adds Universal Blue's kernel stack
        and a second NVIDIA userspace to the system closure (docs/nixos/anticheat.md "Size"), so it is off unless a
        machine opts in: the release builds it as the catalogue feature `anticheat`, which needs rime.gaming.enable
        and Rime's kernel.
      '';
    };
    active = lib.mkOption {
      type = lib.types.bool;
      default = false;
      internal = true;
      description = "True in the anti-cheat specialisation itself (set by this module).";
    };
    kernelParams = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = params;
      internal = true;
      description = ''
        The game entry's own command line (Easy Anti-Cheat Linux v2's lockdown, module signature, kexec and IOMMU
        settings). An option only so checks.anticheat-entry's mutant can take one away.
      '';
    };
    absentInitrdModules = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = absentInitrdModules;
      readOnly = true;
      internal = true;
      description = "Requested initrd modules the vendor kernel does not have (read by checks.anticheat-artifacts).";
    };
    parent = lib.mkOption {
      type = lib.types.attrsOf lib.types.bool;
      default = { };
      internal = true;
      description = ''
        The default entry's rime.kernel.{nvidia,controllers,ntsync}.enable, handed to the specialisation. A
        specialisation re-evaluates every module with its own `config`, so it cannot read the parent's otherwise.
      '';
    };
    parentInitrd = lib.mkOption {
      type = lib.types.attrsOf (lib.types.listOf lib.types.str);
      default = { };
      internal = true;
      description = ''
        The default entry's boot.initrd.{availableKernelModules,kernelModules}, handed to the specialisation: it
        requests the same initrd modules less absentInitrdModules (see `config` below).
      '';
    };
  };

  config = lib.mkMerge [
    (lib.mkIf (cfg.enable || cfg.active) {
      # `rime anticheat check` in both entries: from the default entry it says what the game entry changes.
      environment.systemPackages = [ checker ];
      system.build.rimeAnticheatCheck = checker;
      # Universal Blue's kernel signing certificate (SHA-256 checked when built), for the owner's own
      # `mokutil --import` (docs/nixos/anticheat.md, "Keys"). Nothing here enrols it.
      environment.etc."rime/anticheat/ub-kernel-signing.der".source =
        "${ac.cert}/share/rime-anticheat/ub-kernel-signing.der";
    })

    (lib.mkIf (cfg.enable && !cfg.active) {
      specialisation.anticheat.configuration = {
        rime.anticheat.active = true;
        # Evaluated here, in the default entry's configuration.
        rime.anticheat.parent = {
          nvidia = kc.nvidia.enable;
          controllers = kc.controllers.enable;
          ntsync = kc.ntsync.enable;
        };
        rime.anticheat.parentInitrd = {
          available = config.boot.initrd.availableKernelModules;
          kernel = config.boot.initrd.kernelModules;
        };
        system.nixos.tags = [ "anticheat" ];
      };
    })

    (lib.mkIf cfg.active {
      # Rime's kernel, its signing and every module Rime builds are off; the NVIDIA policy stays (kernel.nix keeps it
      # outside rime.kernel.enable) and takes its driver from these kernel packages (kp.rimeNvidia).
      rime.kernel.enable = lib.mkForce false;
      rime.kernel.nvidia.enable = lib.mkForce (parent.nvidia or false);
      boot.kernelPackages = lib.mkForce ac.kernelPackages;
      boot.kernelParams = cfg.kernelParams;
      boot.extraModulePackages = lib.optionals (parent.controllers or false) [
        ac.xone
        ac.xpadneo
      ];
      boot.extraModprobeConfig = lib.optionalString (parent.controllers or false) vendorModprobe;
      boot.kernelModules = lib.optional (parent.ntsync or false) "ntsync";
      # The initrd requests exactly the default entry's modules less absentInitrdModules. nixpkgs' default list is
      # the only source of those two (nixos/modules/system/boot/kernel.nix, behind includeDefaultModules), so it is
      # turned off here and the default entry's full list, which contains it, is requested instead. Nothing is
      # allowed to be missing: a requested module the vendor kernel lacks fails the build.
      boot.initrd.includeDefaultModules = false;
      boot.initrd.availableKernelModules = lib.subtractLists absentInitrdModules (cfg.parentInitrd.available or [ ]);
      boot.initrd.kernelModules = lib.subtractLists absentInitrdModules (cfg.parentInitrd.kernel or [ ]);

      # NixOS skips system.requiredKernelConfig for a kernel that carries `features`; check the vendor config here,
      # at evaluation time, as kernel.nix does for Rime's (the committed config is the RPM's, byte for byte).
      assertions =
        map (a: {
          assertion = a.assertion ac.kernel.config;
          message = "anti-cheat kernel (nix/pkgs/anticheat-kernel/config): ${a.message}";
        }) config.system.requiredKernelConfig
        ++ [
          {
            assertion = config.boot.kernelPackages.kernel == ac.kernel;
            message = "the anti-cheat entry must boot Universal Blue's kernel unmodified (boot.kernelPackages was overridden)";
          }
          {
            assertion = config.boot.kernelPatches == [ ];
            message = "the anti-cheat entry's kernel is a signed vendor image: boot.kernelPatches cannot apply to it";
          }
          {
            assertion = lib.elem "bpf" config.security.lsm;
            message = "Easy Anti-Cheat Linux v2 needs the BPF LSM: security.lsm must list bpf";
          }
        ];

      # rime-boot lists this specialisation, with this title (nix/pkgs/rime-boot README "Specialisation entries").
      # rime-boot-entry-keys: under Secure Boot the entry can start only when one of these certificates (SHA-256 of
      # the DER) is in the MOK list or db, so rime-boot leaves it out of the menu until one is.
      system.systemBuilderCommands = ''
        echo ${lib.escapeShellArg title} > $out/rime-boot-entry
        echo ${lib.escapeShellArg "x509-sha256 ${ac.pin.certSha256}"} > $out/rime-boot-entry-keys
      '';
      # `rime update` reads this to keep a live switch from replacing this system with the default entry's while
      # this kernel runs (its NVIDIA module and userspace are a different release from the default entry's).
      environment.etc."rime/boot-entry".text = "anticheat\n";

      # Epic's service, as EasyAntiCheat_EOS_Setup installs it on other distributions (service v0.1.7, read from
      # its system extension 2026-12-18): socket-activated, a sequential-packet socket in the abstract namespace.
      systemd.sockets.easyanticheat_eos = {
        description = "Easy Anti-Cheat (Epic Online Services) socket";
        documentation = [ "https://easy.ac" ];
        wantedBy = [ "sockets.target" ];
        unitConfig.ConditionPathExists = eacBin;
        socketConfig.ListenSequentialPacket = "@easyanticheat_eos";
      };
      systemd.services.easyanticheat_eos = {
        description = "Easy Anti-Cheat (Epic Online Services)";
        documentation = [ "https://easy.ac" ];
        requires = [ "easyanticheat_eos.socket" ];
        unitConfig = {
          ConditionPathExists = eacBin;
          StartLimitIntervalSec = 10;
          StartLimitBurst = 20;
        };
        environment.EAC_MODE_SERVICE = "1";
        serviceConfig = {
          ExecStart = eacBin;
          Type = "notify";
          NotifyAccess = "main";
          NonBlocking = true;
          TimeoutStartSec = 10;
        };
      };
      # The service binary is linked against /lib64/ld-linux-x86-64.so.2, libsystemd, libgcc_s and libselinux
      # (readelf of service v0.1.7). nix-ld provides that loader and these libraries, in this entry only.
      programs.nix-ld = {
        enable = true;
        libraries = [
          pkgs.systemd
          pkgs.stdenv.cc.cc.lib
          pkgs.libselinux
        ];
      };
    })
  ];
}
