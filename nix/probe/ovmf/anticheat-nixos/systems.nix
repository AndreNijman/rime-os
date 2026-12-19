# The anti-cheat NixOS lab's system (README.md here). Built with --impure from the rime-os flake:
#   nix build --impure --expr '(import ./systems.nix { flake = builtins.getFlake "path:<worktree>";
#                                signature = /path/to/kernel.sig; }).toplevel'
#
# One NixOS system with Rime's modules (nixosModules.default), rime-boot (bls layout: the FAT ESP is /boot) and the
# anti-cheat game entry forced on (rime.anticheat.enable follows gaming && Rime's kernel, both off here so nothing
# Rime builds has to be compiled; the entry itself does not depend on them). The DEFAULT entry's <toplevel>/kernel is
# nixpkgs' bzImage with a detached signature by the lab's THROWAWAY TEST db key attached (run.sh signs it; the key
# never enters the store or the repository), linked the way boothook/systems.nix links its TEST-MOK image. The game
# entry's kernel is Universal Blue's image, untouched, so the mkIf below keeps the TEST-signed link out of it.
#
# A stage-2 service prints RIME-ACN markers on ttyS0 (what booted, the checker's verdict as root, the TPM event log),
# then does what QEMU's fw_cfg opt/rime/action says (none | boot-once | boot-once-cancel | force-oneshot |
# force-oneshot-nofallback | stale-hook) and powers off. The force-* and stale-hook actions write rime_oneshot with
# grub-editenv, past rime-anticheat's key gate: they put a pending one-shot where the key is missing, which is the
# state blockers 2 and 3 are about (README.md "Fallback and the stale one-shot").
{ flake, signature ? null }:

let
  nixpkgs = flake.inputs.nixpkgs;
  inherit (nixpkgs) lib;

  system = { config, pkgs, modulesPath, ... }:
    let
      kernel = config.boot.kernelPackages.kernel;
      signedImage = pkgs.runCommand "linux-${kernel.version}-bzImage-TEST-db-signed"
        { nativeBuildInputs = [ pkgs.sbsigntool ]; } ''
          cp ${kernel}/${config.system.boot.loader.kernelFile} $out
          chmod u+w $out
          sbattach --attach ${signature} $out
          sbverify --list $out
        '';
      game = config.rime.anticheat.active;
    in
    {
      imports = [
        flake.nixosModules.default
        (modulesPath + "/profiles/qemu-guest.nix")
      ];
      nixpkgs.hostPlatform = "x86_64-linux";

      rime.boot.enable = true;
      rime.anticheat.enable = lib.mkIf (!game) true;
      # The shipped shape: Rime's kernel turns rime.kernel.controllers on, so the game entry carries Universal Blue's
      # xone and xpadneo (and the driver below loads hid_xpadneo, a module only "ublue kernel" signed). Before the
      # kernel package ran depmod, the vendor kernel ALONE had no modules.dep and modprobe found nothing (README.md).
      rime.anticheat.parent.controllers = lib.mkIf game (lib.mkForce true);

      boot.kernelPackages = pkgs.linuxPackages_latest;
      boot.initrd.availableKernelModules = [ "virtio_pci" "virtio_blk" "ahci" "sd_mod" ];
      boot.kernelModules = [ "qemu_fw_cfg" ];
      boot.kernelParams = [ "console=ttyS0,115200" ];

      system.systemBuilderCommands = lib.mkIf (signature != null && !game) (lib.mkAfter ''
        ln -sf -- ${signedImage} $out/kernel
      '');

      fileSystems."/" = { device = "/dev/disk/by-label/rime-lab-root"; fsType = "ext4"; };
      fileSystems."/boot" = { device = "/dev/disk/by-label/RIMEESP"; fsType = "vfat"; options = [ "umask=0077" ]; };

      networking.hostName = "rime-anticheat-lab";
      networking.useDHCP = false;
      documentation.enable = false;
      users.users.root.initialHashedPassword = "!";
      system.stateVersion = "26.05";

      systemd.services.rime-anticheat-lab = {
        description = "Rime anti-cheat NixOS lab: stage-2 markers and driver";
        wantedBy = [ "multi-user.target" ];
        after = [ "systemd-user-sessions.service" "multi-user.target" "rime-boot-good.service" ];
        path = [ pkgs.coreutils pkgs.util-linux pkgs.kmod pkgs.gnugrep pkgs.gnused pkgs.systemd pkgs.grub2 ];
        serviceConfig = { Type = "oneshot"; StandardOutput = "tty"; StandardError = "tty"; TTYPath = "/dev/ttyS0"; };
        script = ''
          say() { echo "RIME-ACN: $*"; }
          # The system's own rime-anticheat, as `rime anticheat` runs it (RIME_ANTICHEAT in nix/pkgs/rimed.nix).
          say "stage-2 reached: entry=[$(cat /run/booted-system/rime-boot-entry 2>/dev/null || echo default)] uname=$(uname -r)"
          say "system: $(readlink -f /run/booted-system)"
          say "cmdline: $(cat /proc/cmdline)"
          say "lockdown: $(cat /sys/kernel/security/lockdown)"
          say "sig_enforce: $(cat /sys/module/module/parameters/sig_enforce 2>/dev/null || echo absent)"
          say "kexec_load_disabled: $(cat /proc/sys/kernel/kexec_load_disabled)"
          say "lsm: $(cat /sys/kernel/security/lsm)"
          say "iommu: $(ls /sys/class/iommu | tr '\n' ' ') groups=$(ls /sys/kernel/iommu_groups | wc -l)"
          say "tpm: $(cat /sys/class/tpm/tpm0/tpm_version_major 2>/dev/null || echo none)"
          say "boot-good: $(systemctl show -p Result rime-boot-good.service | tr '\n' ' ')"
          say "boot.env: $(head -c 1024 /boot/EFI/rime/boot.env 2>/dev/null | grep -a -E '^rime_(oneshot|boot_ok)=' | tr '\n' ' ')"
          # An in-tree, vendor-signed module (CONFIG_NTSYNC=m in both kernels), so the checker has a loaded module
          # to read a signer from: this kernel builds virtio, the TPM and fw_cfg in, and loads none on its own here.
          say "modprobe ntsync rc=$(modprobe ntsync >/dev/null 2>&1; echo $?)"
          # Universal Blue's own module (signed "ublue kernel", trusted through the MOK list shim hands the kernel):
          # under module.sig_enforce=1 it loads only if that chain works. Absent from the default entry's kernel.
          say "modprobe hid_xpadneo rc=$(modprobe hid_xpadneo >/dev/null 2>&1; echo $?) loaded modules: $(cut -d' ' -f1 /proc/modules | tr '\n' ' ')"
          rc=0
          out=$(/run/current-system/sw/bin/rime-anticheat check --json 2>&1) || rc=$?
          say "check rc=$rc"
          printf '%s\n' "$out" | tr -d '\n' | sed 's/^/RIME-ACN-JSON: /'; echo
          /run/current-system/sw/bin/rime-anticheat check 2>&1 | sed 's/^/RIME-ACN: check| /' || true
          if [ -r /sys/kernel/security/tpm0/binary_bios_measurements ]; then
            say "EVENTLOG-BEGIN"; base64 -w 76 /sys/kernel/security/tpm0/binary_bios_measurements; say "EVENTLOG-END"
          fi
          modprobe qemu_fw_cfg || true
          A=/sys/firmware/qemu_fw_cfg/by_name/opt/rime/action/raw
          action=none
          [ -r "$A" ] && action=$(cat "$A")
          say "action: $action"
          case "$action" in
            boot-once)
              r=0; o=$(/run/current-system/sw/bin/rime-anticheat boot-once 2>&1) || r=$?
              printf '%s\n' "$o" | sed 's/^/RIME-ACN: boot-once| /'; say "boot-once rc=$r" ;;
            boot-once-cancel)
              r=0; o=$(/run/current-system/sw/bin/rime-anticheat boot-once 2>&1) || r=$?
              printf '%s\n' "$o" | sed 's/^/RIME-ACN: boot-once| /'; say "boot-once rc=$r"
              say "boot.env after boot-once: $(head -c 1024 /boot/EFI/rime/boot.env | grep -a '^rime_oneshot=' | tr '\n' ' ')"
              r=0; o=$(/run/current-system/sw/bin/rime-anticheat cancel 2>&1) || r=$?
              printf '%s\n' "$o" | sed 's/^/RIME-ACN: cancel| /'; say "cancel rc=$r" ;;
            force-oneshot|force-oneshot-nofallback)
              grub-editenv /boot/EFI/rime/boot.env set rime_oneshot=anticheat; say "forced rc=$?"
              if [ "$action" = force-oneshot-nofallback ]; then
                sed -i '/^ *set fallback=/d' /boot/grub2/rime-nixos.cfg
                say "fallback lines left: $(grep -c 'set fallback=' /boot/grub2/rime-nixos.cfg || true)"
              fi ;;
            stale-hook)
              grub-editenv /boot/EFI/rime/boot.env set rime_oneshot=anticheat; say "forced rc=$?"
              say "boot.env before the hook: $(head -c 1024 /boot/EFI/rime/boot.env | grep -a '^rime_oneshot=' | tr '\n' ' ')"
              r=0; o=$(/run/current-system/sw/bin/rime-boot install 2>&1) || r=$?
              printf '%s\n' "$o" | grep -E 'left out|cleared|ERROR|refus' | sed 's/^/RIME-ACN: hook| /'; say "hook rc=$r" ;;
          esac
          say "boot.env now: $(head -c 1024 /boot/EFI/rime/boot.env 2>/dev/null | grep -a -E '^rime_(oneshot|boot_ok)=' | tr '\n' ' ')"
          grep -E '^(menuentry|set default|set timeout|if \[|  *set (default|fallback))' /boot/grub2/rime-nixos.cfg | sed 's/^/RIME-ACN: menu| /' || true
          say "entries: $(ls /boot/loader/entries | tr '\n' ' ')"
          sync
          say "DONE, powering off"
          systemctl --no-block poweroff
        '';
      };
    };

  nixos = lib.nixosSystem { modules = [ system ]; };
  built = nixos.config;
in
{
  toplevel = built.system.build.toplevel;
  unsignedKernel = built.boot.kernelPackages.kernel;
  kernelFile = built.system.boot.loader.kernelFile;
  # Universal Blue's kernel certificate, the one MOK of the lab's varstore (SHA-256 checked when built).
  ubCert = nixos.pkgs.rime.rime-anticheat.cert;
}
