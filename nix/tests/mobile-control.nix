# rime-phone (nix/mobile/control, docs/mobile/control.md).
#
#   mobile-control-refuses  no VM: with a stand-in fastboot it refuses another phone, two phones, a damaged image and
#                           anything outside slot B's boot partitions, and writes nothing then.
#   mobile-control          a computer and Rime's phone system in two VMs: pictures from the compositor and from the
#                           display driver, touch, keys, text, the lock, a panic, a hang and the whole check. The
#                           phone's system runs as x86 here, with QEMU's touchscreen, display and watchdog.
{ pkgs, self }:

let
  rime-phone = import ../mobile/control { inherit pkgs; };
in
{
  mobile-control-refuses = pkgs.runCommand "rime-mobile-control-refuses" { nativeBuildInputs = [ pkgs.python3 ]; } ''
    python3 ${./mobile-control-refuses.py} ${rime-phone}/lib/rime-phone/rime_phone.py
    touch $out
  '';

  mobile-control = pkgs.testers.runNixOSTest {
    name = "rime-mobile-control";
    node.pkgsReadOnly = false;

    nodes.computer = {
      environment.systemPackages = [ rime-phone ];
      virtualisation.memorySize = 512;
    };

    nodes.phone = { lib, pkgs, ... }: {
      imports = [ self.nixosModules.default ../mobile ];
      nixpkgs.hostPlatform = lib.mkForce "x86_64-linux";
      boot.initrd.enable = lib.mkForce true;
      # Memory that survives a restart, for the last words, as the 7a's bootloader leaves some.
      boot.kernelParams = [ "nokaslr" "reserve_mem=2M:4096:oops" "ramoops.mem_name=oops" "ramoops.console_size=0x40000" ];
      # An emulated processor is many times slower with Mesa's wide vectors.
      systemd.services.rime-phone.environment.LP_NATIVE_VECTOR_WIDTH = "128";
      boot.kernelModules = [ "ramoops" "i6300esb" ];
      virtualisation = {
        cores = 4;
        memorySize = 3072;
        qemu.options = [
          # The one display, as on the phone, at half its size: the processor draws everything here. With QEMU's own card beside it, labwc draws on the wrong one.
          "-vga none"
          "-device virtio-gpu-pci,xres=540,yres=1200"
          "-device virtio-multitouch-pci"
          "-device i6300esb -action watchdog=reset"
        ];
      };
      # The harder case for pairing. The test turns it on again at the end.
      rime.security.passwordlessSudo = false;
      # sshd shuts out a computer it refuses too often. Here the third refusal does it however slow this machine is, not
      # only when they come quickly: before pairing, root is refused twice in this test.
      services.openssh.settings.PerSourcePenalties = "authfail:1000s min:2500s max:3600s";
      users.users.phone = {
        isNormalUser = true;
        uid = 1000;
        password = "2580";
        extraGroups = [ "wheel" "video" "input" ];
      };
    };

    testScript = builtins.readFile ./mobile-control.py;
  };
}
