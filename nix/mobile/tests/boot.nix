# mobile-boot: the rime-mobile system boots on an emulated ARM CPU, Rime's services answer, and the phone's shell comes
# up locked.
#
# No KVM: GitHub's hosted ARM runners offer none.
{ pkgs, self }:

let
  # The test's user is in `video` (below). Nobody on the phone itself may be: udev gives that group the cameras too, so
  # every process of its members could open them without logind's say.
  phone = self.nixosConfigurations.rime-mobile.config;
  inVideo =
    pkgs.lib.attrNames (pkgs.lib.filterAttrs (_: u: pkgs.lib.elem "video" ([ u.group ] ++ u.extraGroups)) phone.users.users)
    ++ phone.users.groups.video.members
    ++ pkgs.lib.optional (pkgs.lib.elem "video" (
      let s = phone.systemd.services.rime-phone.serviceConfig; in pkgs.lib.toList (s.SupplementaryGroups or [ ]) ++ [ (s.Group or "") ]
    )) "rime-phone.service";
in
assert pkgs.lib.assertMsg (inVideo == [ ]) "rime-mobile puts ${toString inVideo} in the video group; only this test's user may be in it";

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
        "-device virtio-gpu-pci,xres=1080,yres=2400"
      ];
    };
    # The phone's user. No linger: the session is what starts the user manager, as on a phone.
    users.users.alice = {
      isNormalUser = true;
      uid = 1000;
      password = "2580";
      # Stands in for a GPU. The emulator has none, so labwc draws with Mesa's software renderer, which opens the display
      # node (/dev/dri/card*) itself, before the access logind asks udev for has been handed out: 303 s after it was
      # asked for in run 52618142545, with a restart of the session for every try in between. The render node, which a
      # GPU's driver uses, is open to everyone from the start.
      extraGroups = [ "video" ];
    };
    # pamtester asks PAM what the lock screen asks it; secret-tool asks the keyring what Mail asks it.
    environment.systemPackages = [ pkgs.pamtester pkgs.libsecret ];
  };

  testScript = ''
    import json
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

    with subtest("the screen was there before the session asked for it"):
        # session.nix triggers the screen's devices first. Without that the session ended and started again every 13 s,
        # 4 to 24 times a boot, and this test passed anyway. With the user in `video` this shows that the display is
        # there in time, not that logind's access to it is.
        machine.wait_for_unit("rime-phone.service", timeout=slow)
        restarts = machine.succeed("systemctl show -P NRestarts rime-phone.service").strip()
        assert restarts == "0", f"the phone's session restarted {restarts} times"
        # The first pass waits two minutes for an event that never comes before it gives up, at every start.
        gave_up = machine.succeed("journalctl -b -q --no-pager -o cat -u systemd-udev-trigger.service | grep 'did not settle' || true")
        assert not gave_up, gave_up

    with subtest("the helper daemons run"):
        machine.wait_for_unit("rime-secretd.service", timeout=slow)
        machine.wait_for_unit("rime-remoted.service", "alice", timeout=slow)

    with subtest("the earbud service answers from inside its sandbox, with no Bluetooth"):
        machine.wait_until_succeeds("su - alice -c 'XDG_RUNTIME_DIR=/run/user/1000 rime-buds status --json' | grep '\"daemon\":true'", timeout=slow)

    with subtest("network, ssh and firewall are Rime's"):
        machine.wait_for_unit("NetworkManager.service", timeout=slow)
        machine.wait_for_unit("sshd.service", timeout=slow)
        cfg = machine.succeed("sshd -T | grep -Ei '^(passwordauthentication|kbdinteractiveauthentication) '").lower()
        assert "passwordauthentication no" in cfg and "kbdinteractiveauthentication no" in cfg, cfg
        machine.wait_for_unit("rime-firewall.service", timeout=slow)
        machine.succeed("nft list table inet rime | grep 'policy drop'")

    def in_session(command):
        return (
            "runuser -u alice -- env XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=wayland-0 "
            f"/run/current-system/sw/bin/{command}"
        )

    with subtest("the phone's shell is up, and locked"):
        try:
            machine.wait_until_succeeds(
                in_session("rime-shell-mobile ipc call mobile status") + " | jq -e .ready", timeout=slow
            )
            status = json.loads(machine.succeed(in_session("rime-shell-mobile ipc call mobile status")))
            print(status)
            assert status["locked"] is True, status
            machine.wait_until_succeeds(
                in_session("rime-shell-mobile ipc call mobile status") + " | jq -e .secure", timeout=slow
            )
        finally:
            print(machine.execute("journalctl -b -u rime-phone --no-pager")[1])
        machine.screenshot("lock-screen")
        machine.succeed("echo 2580 | runuser -u alice -- pamtester system-auth alice authenticate")
        machine.fail("echo 1111 | runuser -u alice -- pamtester system-auth alice authenticate")
        machine.wait_until_succeeds("pgrep -u alice hypridle", timeout=slow)

    with subtest("Rime Computers opens and has its helper"):
        # Painted by Qt itself, as the shell has everything it starts do where there is no GPU.
        machine.execute(in_session("env QT_QUICK_BACKEND=software rime-computers") + " >/tmp/computers.log 2>&1 &")
        try:
            # "none": the helper answered, and no passcode has been chosen yet.
            machine.wait_until_succeeds(
                in_session("rime-computers ipc call computers status") + " | jq -e '.vault == \"none\"'", timeout=slow
            )
        finally:
            print(machine.execute("cat /tmp/computers.log")[1])
        machine.succeed("pkill -u alice -f app-computers.qml")

    with subtest("logind sees a screen session, and leaves the power key to the shell"):
        session = machine.succeed("loginctl show-seat seat0 -p ActiveSession --value").strip()
        shown = machine.succeed(f"loginctl show-session {session} -p Name -p Type -p Class")
        assert {"Name=alice", "Type=wayland", "Class=user"} == set(shown.split()), shown
        machine.succeed("busctl get-property org.freedesktop.login1 /org/freedesktop/login1 "
                        "org.freedesktop.login1.Manager HandlePowerKey | grep ignore")

    with subtest("the user's units know there is a screen"):
        user = "systemctl --user --machine=alice@ "
        machine.wait_until_succeeds(user + "is-active graphical-session.target", timeout=slow)
        machine.succeed(user + "show-environment | grep -x WAYLAND_DISPLAY=wayland-0")

    with subtest("the PIN typed at the lock screen opens the keyring, and a wrong one leaves it alone"):
        keyring = "/home/alice/.local/share/keyrings/login.keyring"
        # The timeout is for a question on the screen, which nobody is there to answer.
        secret = "runuser -u alice -- env DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus timeout 60 secret-tool "
        # Back to a phone that never had a PIN typed: the checks above gave it by hand. Something asks for a password first.
        machine.execute("pkill -x gnome-keyring-d")
        machine.wait_until_fails("pgrep -x gnome-keyring-d", timeout=slow)
        machine.succeed(f"rm -f {keyring}")
        machine.fail(f"{secret} lookup app test")
        machine.send_chars("1111\n")
        machine.sleep(20)
        machine.succeed(in_session("rime-shell-mobile ipc call mobile status") + " | jq -e .locked")
        machine.fail(f"test -e {keyring}")
        machine.send_chars("2580\n")
        machine.wait_until_succeeds(
            in_session("rime-shell-mobile ipc call mobile status") + " | jq -e '.locked | not'", timeout=slow
        )
        machine.succeed(f"test -e {keyring}")
        machine.succeed(f"echo -n hush | {secret} store --label=test app test")
        assert machine.succeed(f"{secret} lookup app test") == "hush"

    with subtest("the map server waits for a request, and goes on its own"):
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
        machine.fail("coredumpctl list --no-pager pipewire")
        machine.fail("journalctl -b --no-pager | grep -iE 'exec format error|illegal instruction'")
  '';
}
