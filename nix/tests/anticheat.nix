# The anti-cheat game kernel (nix/modules/anticheat.nix, docs/nixos/anticheat.md):
#
#   anticheat-artifacts  nix/tests/anticheat-artifacts.py on the SHIPPED system's game entry (nixosConfigurations.rime,
#                        specialisation anticheat): the image is the vendor's (RPM header digest, pin, sbverify against
#                        Universal Blue's certificate), every module is the RPM's bytes, signers read out of the
#                        modules (in-tree: the build-time key; NVIDIA/xone/xpadneo: "ublue kernel"; non-zero each),
#                        vermagic, NVIDIA kmod version == userspace, and the module tree and initrd the entry loads
#                        hold those same bytes.
#   anticheat-checker    nix/tests/anticheat-checker.py: `rime-anticheat check` on fake machines; ready when every
#                        requirement holds, and each way of missing one fails exactly that line.
#   anticheat-entry      VM, direct kernel boot (no firmware, so Secure Boot, the MOK list and the boot loader's
#                        measurements are nix/probe/ovmf/anticheat's): the game entry runs Universal Blue's kernel with
#                        lockdown [integrity], sig_enforce, kexec disabled, the BPF LSM and an IOMMU without
#                        passthrough, refuses an unsigned module, has no failed unit, and the checker passes those
#                        lines; the DEFAULT entry has none of those parameters and lockdown [none].
#
# Mutants (mutants.<name>, built by hand). The artifacts and checker mutants run their check on a tampered input
# and build only if that check FAILS; the entry mutant is the VM test itself on a tampered entry, and must fail to
# build:
#   anticheat-artifacts.mutants
#     image-byte       one byte of bzImage changed                 -> digest and sbverify
#     kmod-unsigned    nvidia.ko's appended signatures cut off     -> signer and RPM bytes
#     nvidia-skew      the default entry's NVIDIA userspace (615)  -> kmod != userspace
#     rime-initrd      the default entry's initrd                  -> initrd modules are not the vendor's
#   anticheat-checker.mutants
#     lockdown-state-only  the checker stops requiring lockdown= on the command line
#     moks-ignored         the checker treats every MOK as well-known
#     moks-by-subject      the checker passes a MOK whose subject names a well-known organisation
#     cmdline-not-compared the checker stops comparing the measured command line with /proc/cmdline
#   anticheat-entry.mutants
#     no-lockdown      the game entry without lockdown=integrity   -> lockdown [none]
{ pkgs, self }:

let
  inherit (pkgs) lib;
  ac = pkgs.rime.rime-anticheat;
  inherit (ac) pin;
  rel = pin.kernelRelease;
  # The generic system as a machine that opted in (`sudo rime anticheat enable`, the release's *-anticheat-* variants).
  shipped = (self.nixosConfigurations.rime.extendModules {
    modules = [ { rime.anticheat.enable = true; } ];
  }).config;
  game = shipped.specialisation.anticheat.configuration;

  artifacts =
    name:
    {
      kernel ? ac.kernel,
      kmods ? [ ac.nvidiaKmod ac.xone ac.xpadneo ],
      nvidiaVersion ? game.hardware.nvidia.package.version,
      initrd ? "${game.system.build.initialRamdisk}/${game.system.boot.loader.initrdFile}",
      modulesTree ? game.system.modulesTree,
      expectFail ? false,
    }:
    let
      args = pkgs.writeText "anticheat-artifacts.json" (builtins.toJSON {
        kernel = "${kernel}";
        kmods = map toString kmods;
        cert = "${ac.cert}/share/rime-anticheat/ub-kernel-signing.der";
        rpms = {
          akmods = "${ac.rpms.akmods}";
          nvidia = "${ac.rpms.nvidia}";
        };
        inherit rel nvidiaVersion initrd;
        initrdRequested = game.boot.initrd.availableKernelModules ++ game.boot.initrd.kernelModules;
        initrdAbsent = game.rime.anticheat.absentInitrdModules;
        modulesTree = "${modulesTree}";
        pin = {
          inherit (pin) vmlinuzSha256 certSha256 signer inTreeSigner;
          nvidiaDriverVersion = pin.nvidia.driverVersion;
        };
      });
    in
    pkgs.runCommand name
      {
        nativeBuildInputs = with pkgs; [ python3 rpm sbsigntool ac.kmodSigner openssl cpio zstd xz ];
      }
      (
        if expectFail then
          ''
            if python3 -I ${./anticheat-artifacts.py} ${args}; then
              echo "mutant ${name}: the check passed on a tampered input" >&2; exit 1
            fi
            touch $out
          ''
        else
          ''
            python3 -I ${./anticheat-artifacts.py} ${args} | tee $out
          ''
      );

  # nvidia.ko with its appended module signatures cut off (each: the PKCS#7 blob, its 12-byte module_signature trailer
  # and the "~Module signature appended~\n" marker; Universal Blue's carries two): an unsigned build of the module.
  unsignedNvidia = pkgs.runCommand "kmod-nvidia-unsigned" { nativeBuildInputs = [ pkgs.xz pkgs.python3 ]; } ''
    cp -r --no-preserve=mode ${ac.nvidiaKmod} $out
    ko=$out/lib/modules/${rel}/extra/nvidia/nvidia.ko
    xz -d $ko.xz
    python3 -I - "$ko" <<'EOF'
    import struct, sys
    p = sys.argv[1]
    d = open(p, "rb").read()
    magic = b"~Module signature appended~\n"
    assert d.endswith(magic)
    while d.endswith(magic):  # Universal Blue's nvidia.ko carries two appended signatures
        (sig_len,) = struct.unpack(">I", d[-len(magic) - 4:-len(magic)])
        d = d[:-len(magic) - 12 - sig_len]
    open(p, "wb").write(d)
    EOF
    xz --check=crc32 $ko
  '';

  checkerFixtures = pkgs.runCommand "anticheat-checker-fixtures" { nativeBuildInputs = [ pkgs.openssl ]; } ''
    mkdir $out
    for n in fedora rime; do
      case $n in
        fedora) subj="/O=Red Hat, Inc./OU=Fedora Secure Boot CA 20200709/CN=fedoraca TEST" ;;
        rime) subj="/CN=Rime OS Secure Boot TEST key" ;;
      esac
      openssl req -x509 -newkey rsa:2048 -nodes -keyout /dev/null -days 3650 -subj "$subj" -outform DER -out $out/$n.der
    done
  '';
  checker =
    name: prog:
    { expectFail ? false }:
    let
      fx = pkgs.writeText "anticheat-checker.json" (builtins.toJSON {
        kernel = "${ac.kernel}/bzImage";
        modules = "${game.system.modulesTree}";
        inherit rel;
        ub = "${ac.cert}/share/rime-anticheat/ub-kernel-signing.der";
        fedora = "${checkerFixtures}/fedora.der";
        rime = "${checkerFixtures}/rime.der";
      });
      run = "python3 -I ${./anticheat-checker.py} ${prog}/bin/rime-anticheat ${fx}";
    in
    pkgs.runCommand name { nativeBuildInputs = [ pkgs.python3 ]; } (
      if expectFail then
        ''
          if ${run}; then echo "mutant ${name}: the tests passed" >&2; exit 1; fi
          touch $out
        ''
      else
        "${run} > $out 2>&1 || { cat $out; exit 1; }; cat $out"
    );
  mutateChecker =
    name: from: to:
    pkgs.rime.rime-anticheat-check.overrideAttrs (old: {
      pname = "rime-anticheat-mutant-${name}";
      postInstall = (old.postInstall or "") + ''
        substituteInPlace $out/bin/rime-anticheat --replace-fail ${lib.escapeShellArg from} ${lib.escapeShellArg to}
      '';
    });

  # The VM: the same modules on both nodes; `game` IS the specialisation's configuration (rime.anticheat.active with
  # the parent's choices), booted directly. No NVIDIA hardware in a VM: the NVIDIA policy is off.
  # nixpkgs' kernel on the default node (Rime's is not in a binary cache yet: nix/ci/checks-not-in-ci.txt); what this
  # proves about it is that defining the game entry leaves the default entry's command line alone.
  common = {
    imports = [ self.nixosModules.default ];
    virtualisation.tpm.enable = true;
    virtualisation.memorySize = 2048;
    # An IOMMU for the guest (q35 with interrupt remapping, as nix/probe/ovmf/anticheat measures).
    virtualisation.qemu.options = [
      "-machine q35,kernel-irqchip=split"
      "-device intel-iommu,intremap=on"
    ];
  };
  # An unsigned module for sig_enforce to refuse: the vendor's ntsync.ko with its signature cut off.
  unsignedNtsync = pkgs.runCommand "ntsync-unsigned.ko" { nativeBuildInputs = [ pkgs.python3 ]; } ''
    python3 -I - ${ac.kernel}/lib/modules/${rel}/kernel/drivers/misc/ntsync.ko $out <<'EOF'
    import struct, sys
    d = open(sys.argv[1], "rb").read()
    magic = b"~Module signature appended~\n"
    assert d.endswith(magic)
    while d.endswith(magic):
        (sig_len,) = struct.unpack(">I", d[-len(magic) - 4:-len(magic)])
        d = d[:-len(magic) - 12 - sig_len]
    open(sys.argv[2], "wb").write(d)
    EOF
  '';
  entry =
    name: gameExtra:
    pkgs.testers.runNixOSTest {
      inherit name;
      # Rime's modules set nixpkgs.config (unfree NVIDIA, overlays), as in kernel-panic.nix.
      node.pkgsReadOnly = false;
      # The default entry with the anti-cheat entry defined: its own command line must not change.
      nodes.default = {
        imports = [ common ];
        rime.anticheat.enable = true;
      };
      nodes.game = {
        imports = [ common gameExtra ];
        rime.anticheat.active = true;
        rime.anticheat.parent = {
          nvidia = false;
          controllers = true;
          ntsync = true;
        };
      };
      testScript = ''
        import json
        start_all()
        params = ${builtins.toJSON [ "lockdown=integrity" "module.sig_enforce=1" "sysctl.kernel.kexec_load_disabled=1" "intel_iommu=on" "iommu.passthrough=0" ]}

        with subtest("the game entry runs Universal Blue's kernel with every EAC v2 setting"):
            game.wait_for_unit("multi-user.target")
            assert game.succeed("uname -r").strip() == "${rel}"
            cmdline = game.succeed("cat /proc/cmdline").split()
            for p in params:
                assert p in cmdline, (p, cmdline)
            assert "[integrity]" in game.succeed("cat /sys/kernel/security/lockdown"), "lockdown"
            assert game.succeed("cat /sys/module/module/parameters/sig_enforce").strip() == "Y"
            assert game.succeed("cat /proc/sys/kernel/kexec_load_disabled").strip() == "1"
            assert "bpf" in game.succeed("cat /sys/kernel/security/lsm").strip().split(","), "bpf lsm"
            game.succeed("ls /sys/class/iommu | grep -q .")
            game.succeed("test \"$(cat /run/booted-system/rime-boot-entry)\" = 'game kernel, anti-cheat'")
            game.succeed("grep -qx anticheat /etc/rime/boot-entry")
            game.succeed("test -e /sys/module/ntsync")
            # sig_enforce refuses a module without a signature.
            out = game.fail("insmod ${unsignedNtsync} 2>&1")
            assert "rejected" in out or "required key" in out.lower(), out
            failed = game.succeed("systemctl list-units --failed --no-legend --plain").strip()
            assert failed == "", failed

        with subtest("the checker passes every line a VM without firmware can show"):
            doc = json.loads(game.succeed("rime-anticheat check --json || true"))
            by = {c["key"]: c for c in doc["checks"]}
            for k in ["tpm", "kernel", "modules", "sig-enforce", "iommu", "lockdown", "kexec", "bpf-lsm"]:
                assert by[k]["result"] == "pass", (k, by[k])
            # Booted without UEFI: Secure Boot and the loader's measurements are the OVMF lab's to prove.
            assert by["secure-boot"]["result"] == "fail", by["secure-boot"]
            assert doc["ready"] is False

        with subtest("the default entry has none of it"):
            default.wait_for_unit("multi-user.target")
            assert default.succeed("uname -r").strip() != "${rel}"
            cmdline = default.succeed("cat /proc/cmdline").split()
            for p in params:
                assert p not in cmdline, (p, cmdline)
            assert "[none]" in default.succeed("cat /sys/kernel/security/lockdown")
            assert default.succeed("cat /proc/sys/kernel/kexec_load_disabled").strip() == "0"
            default.fail("test -e /etc/rime/boot-entry")
            doc = json.loads(default.succeed("rime-anticheat check --json || true"))
            by = {c["key"]: c for c in doc["checks"]}
            for k in ["kernel", "lockdown", "kexec"]:
                assert by[k]["result"] == "fail", (k, by[k])
      '';
    };
in
{
  anticheat-artifacts = artifacts "anticheat-artifacts" { } // {
    mutants = {
      image-byte = artifacts "mutant-image-byte" {
        kernel = ac.kernel.overrideAttrs (o: {
          postInstall = (o.postInstall or "") + ''
            printf 'X' | dd of=$out/bzImage bs=1 seek=4096 conv=notrunc
          '';
        });
        expectFail = true;
      };
      kmod-unsigned = artifacts "mutant-kmod-unsigned" {
        kmods = [ unsignedNvidia ac.xone ac.xpadneo ];
        expectFail = true;
      };
      nvidia-skew = artifacts "mutant-nvidia-skew" {
        nvidiaVersion = shipped.hardware.nvidia.package.version;
        expectFail = true;
      };
      rime-initrd = artifacts "mutant-rime-initrd" {
        initrd = "${shipped.system.build.initialRamdisk}/${shipped.system.boot.loader.initrdFile}";
        expectFail = true;
      };
    };
  };

  anticheat-checker = checker "anticheat-checker" pkgs.rime.rime-anticheat-check { } // {
    mutants = {
      lockdown-state-only = checker "mutant-lockdown-state-only"
        (mutateChecker "lockdown" "ok = mode in (\"integrity\", \"confidentiality\") and at_boot"
          "ok = mode in (\"integrity\", \"confidentiality\")")
        { expectFail = true; };
      moks-ignored = checker "mutant-moks-ignored"
        (mutateChecker "moks" "return Result(\"mok\", req, False if foreign else (None if unconfirmed else True), detail)"
          "return Result(\"mok\", req, True, detail)")
        { expectFail = true; };
      moks-by-subject = checker "mutant-moks-by-subject"
        (mutateChecker "moks-subject" "subj, org = subject(c), well_known(c)"
          "subj, org = subject(c), (well_known(c) or (WELL_KNOWN_NAMES.search(subject(c)) and \"by name\"))")
        { expectFail = true; };
      cmdline-not-compared = checker "mutant-cmdline-not-compared"
        (mutateChecker "cmdline" "if cmd.split() != running.split():" "if False:")
        { expectFail = true; };
    };
  };

  anticheat-entry = entry "rime-anticheat-entry" { } // {
    mutants.no-lockdown = entry "rime-anticheat-entry-no-lockdown" {
      rime.anticheat.kernelParams = lib.mkForce [
        "module.sig_enforce=1"
        "sysctl.kernel.kexec_load_disabled=1"
        "intel_iommu=on"
        "iommu.passthrough=0"
      ];
    };
  };
}
