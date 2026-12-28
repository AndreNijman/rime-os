# mobile-boot: the rime-mobile system boots on an emulated ARM CPU and Rime's services answer.
#
# No KVM: GitHub's hosted ARM runners offer none.
{ pkgs, self }:

pkgs.testers.runNixOSTest {
  name = "rime-mobile-boot";

  # nixosModules.default sets nixpkgs.overlays (pkgs.rime.*), so nodes evaluate their own nixpkgs.
  node.pkgsReadOnly = false;
  requiredFeatures.kvm = false;
  qemu.package = pkgs.callPackage ../../tests/lib/rime-qemu.nix {
    qemu = pkgs.qemu_test;
    guest = "aarch64";
  };

  nodes.machine = { lib, ... }: {
    imports = [
      self.nixosModules.default
      ../default.nix
    ];
    # QEMU starts the kernel with NixOS's own initrd in place of a phone's boot image.
    boot.initrd.enable = lib.mkForce true;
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
    from datetime import timedelta

    slow = timedelta(minutes=10)

    machine.start()
    # The first boot takes minutes in emulation: activation alone ran for 226 s. The driver gives the guest's shell
    # 300 s from the first command, so wait on the console before giving one.
    machine.wait_for_console_text("Reached target Multi-User System", timeout=timedelta(minutes=30))
    machine.wait_for_unit("multi-user.target", timeout=slow)

    with subtest("this is Rime on ARM"):
        assert machine.succeed("uname -m").strip() == "aarch64"
        print(machine.succeed("cat /etc/os-release"))
        assert "Rime" in machine.succeed("grep ^NAME= /etc/os-release")
        elf = machine.succeed("file -L $(command -v rimed)")
        assert "ARM aarch64" in elf, elf

    with subtest("rimed answers root and an ordinary user"):
        machine.wait_for_unit("rimed.service", timeout=slow)
        machine.succeed("busctl introspect org.rimeos.Rimed1 /org/rimeos/Rimed1 | grep org.rimeos.Rimed1")
        machine.succeed("su - alice -c 'busctl --system introspect org.rimeos.Rimed1 /org/rimeos/Rimed1' | grep org.rimeos.Rimed1")
        print(machine.succeed("rime --version"))
        print(machine.succeed("rime status"))

    with subtest("the helper daemons run"):
        machine.wait_for_unit("rime-secretd.service", timeout=slow)
        machine.wait_for_unit("rime-remoted.service", "alice", timeout=slow)

    with subtest("network, ssh and firewall are Rime's"):
        machine.wait_for_unit("NetworkManager.service", timeout=slow)
        machine.wait_for_unit("sshd.service", timeout=slow)
        cfg = machine.succeed("sshd -T | grep -Ei '^(passwordauthentication|kbdinteractiveauthentication) '").lower()
        assert "passwordauthentication no" in cfg and "kbdinteractiveauthentication no" in cfg, cfg
        machine.wait_for_unit("rime-firewall.service", timeout=slow)
        machine.succeed("nft list table inet rime | grep 'policy drop'")

    with subtest("the map server waits for a request, and goes on its own"):
        user = "systemctl --user --machine=alice@ "
        machine.wait_for_unit("osmscout-server.socket", "alice", timeout=slow)
        machine.fail(user + "is-active osmscout-server.service")
        machine.succeed("curl -sf --max-time 300 http://127.0.0.1:8553/v1/activate")
        machine.succeed(user + "is-active osmscout-server.service")
        # Longer than its first look around (12 s), when it leaves if systemd does not call its socket enabled.
        machine.sleep(30)
        machine.succeed(user + "is-active osmscout-server.service")
        machine.wait_until_fails(user + "is-active osmscout-server.service", timeout=slow)
        machine.succeed(user + "is-active osmscout-server.socket")

    with subtest("text is in Rime's fonts"):
        for family, font in {"sans-serif": "Noto Sans", "monospace": "JetBrains Mono", "emoji": "Noto Color Emoji"}.items():
            assert machine.succeed(f"fc-match -f '%{{family[0]}}' {family}") == font, family

    with subtest("nothing failed on the way up"):
        machine.wait_until_succeeds("! systemctl is-system-running | grep starting", timeout=slow)
        failed = machine.succeed("systemctl list-units --failed --plain --no-legend")
        assert failed.strip() == "", failed
        machine.fail("journalctl -b --no-pager | grep -iE 'exec format error|illegal instruction'")
  '';
}
