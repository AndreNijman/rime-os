# mobile-boot: the rime-mobile system boots on an emulated ARM CPU and Rime's services answer.
#
# The guest is always aarch64. `pkgs` is the machine running QEMU: an ARM one for checks.aarch64-linux, an x86 one
# for legacyPackages.x86_64-linux.mobile-boot, which still needs an aarch64 builder for the guest's own packages.
# No KVM: GitHub's ARM runners offer none, and an x86 machine cannot accelerate an ARM guest.
{ pkgs, self }:

let
  # qemu_test emulates only its own architecture.
  qemu = if pkgs.stdenv.hostPlatform.isAarch64 then pkgs.qemu_test else pkgs.qemu;
in
pkgs.testers.runNixOSTest {
  name = "rime-mobile-boot";

  # nixosModules.default sets nixpkgs.overlays (pkgs.rime.*), so nodes evaluate their own nixpkgs.
  node.pkgsReadOnly = false;
  requiredFeatures.kvm = false;
  qemu.package = pkgs.callPackage ../../tests/lib/rime-qemu.nix {
    inherit qemu;
    guest = "aarch64";
  };

  nodes.machine = {
    imports = [
      self.nixosModules.default
      ../default.nix
    ];
    virtualisation = {
      cores = 4;
      memorySize = 3072;
      # An ARMv8.2 core, what the Tensor G2's are, instead of `max`: an instruction only a newer core has would trap
      # here. Later arguments win, so this also turns KVM off where it exists (it accepts no named CPU model).
      qemu.options = [
        "-machine accel=tcg"
        "-cpu cortex-a76"
      ];
    };
    # Its user manager runs from boot, so the user units start without a login.
    users.users.alice = {
      isNormalUser = true;
      uid = 1000;
      linger = true;
    };
  };

  testScript = ''
    machine.start()
    machine.wait_for_unit("multi-user.target", timeout=1800)

    with subtest("this is Rime on ARM"):
        assert machine.succeed("uname -m").strip() == "aarch64"
        print(machine.succeed("cat /etc/os-release"))
        assert "Rime" in machine.succeed("grep ^NAME= /etc/os-release")
        elf = machine.succeed("file -L $(command -v rimed)")
        assert "ARM aarch64" in elf, elf

    with subtest("rimed answers root and an ordinary user"):
        machine.wait_for_unit("rimed.service", timeout=600)
        machine.succeed("busctl introspect org.rimeos.Rimed1 /org/rimeos/Rimed1 | grep org.rimeos.Rimed1")
        machine.succeed("su - alice -c 'busctl --system introspect org.rimeos.Rimed1 /org/rimeos/Rimed1' | grep org.rimeos.Rimed1")
        print(machine.succeed("rime --version"))
        print(machine.succeed("rime status"))

    with subtest("the helper daemons run"):
        machine.wait_for_unit("rime-secretd.service", timeout=600)
        machine.wait_for_unit("rime-remoted.service", "alice", timeout=600)

    with subtest("network, ssh and firewall are Rime's"):
        machine.wait_for_unit("NetworkManager.service", timeout=600)
        machine.wait_for_unit("sshd.service", timeout=600)
        cfg = machine.succeed("sshd -T | grep -Ei '^(passwordauthentication|kbdinteractiveauthentication) '").lower()
        assert "passwordauthentication no" in cfg and "kbdinteractiveauthentication no" in cfg, cfg
        machine.wait_for_unit("rime-firewall.service", timeout=600)
        machine.succeed("nft list table inet rime | grep 'policy drop'")

    with subtest("nothing failed on the way up"):
        machine.wait_until_succeeds("! systemctl is-system-running | grep starting", timeout=900)
        failed = machine.succeed("systemctl list-units --failed --plain --no-legend")
        assert failed.strip() == "", failed
        machine.succeed("journalctl -b --no-pager | grep -c .")
        machine.fail("journalctl -b --no-pager | grep -iE 'exec format error|illegal instruction'")
  '';
}
