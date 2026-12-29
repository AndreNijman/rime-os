# mobile-boot: the rime-mobile system boots on an emulated ARM CPU, Rime's services answer, and the phone's shell comes
# up locked.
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
        "-device virtio-gpu-pci,xres=1080,yres=2400"
      ];
    };
    # The phone's user. No linger: the session is what starts the user manager, as on a phone.
    users.users.alice = {
      isNormalUser = true;
      uid = 1000;
      password = "2580";
    };
    # What an earlier version left there, and a file the user wrote.
    systemd.tmpfiles.rules = [
      "d /home/alice/.config 0755 alice users"
      "d /home/alice/.config/gtk-4.0 0755 alice users"
      "d /home/alice/.config/gtk-3.0 0755 alice users"
      "L /home/alice/.config/gtk-4.0/gtk.css - - - - /nix/store/00000000000000000000000000000000-rime-gtk4.css"
      "f /home/alice/.config/gtk-3.0/gtk.css 0644 alice users - mine"
    ];
    # Root's own manager runs beside the user's, as when someone logs in over the cable. It must take nothing of theirs.
    users.users.root.linger = true;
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

    with subtest("the helper daemons run"):
        machine.wait_for_unit("rime-secretd.service", timeout=slow)
        # Asked again and again: until udev has set up the screen, which takes minutes here, the session starts and ends a few
        # times, and between two tries there is no user manager to answer.
        machine.wait_until_succeeds("systemctl --user --machine=alice@ is-active rime-remoted.service", timeout=slow)

    with subtest("the earbud service answers from inside its sandbox, with no Bluetooth"):
        machine.wait_until_succeeds("su - alice -c 'XDG_RUNTIME_DIR=/run/user/1000 rime-buds status --json' | grep '\"daemon\":true'", timeout=slow)

    with subtest("the owner has the folders that the apps look in"):
        machine.wait_until_succeeds("cd /home/alice && ls -d Documents Downloads Music Pictures Videos", timeout=slow)
        machine.succeed("grep ^XDG_PICTURES_DIR=.*/Pictures /home/alice/.config/user-dirs.dirs")
        machine.fail("ls -d /home/alice/Desktop")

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

    with subtest("GTK apps have this version's look, unless the user wrote their own"):
        assert machine.succeed("readlink -e ~alice/.config/gtk-4.0/gtk.css") == machine.succeed("readlink -e /etc/xdg/rime-gtk/gtk4.css")
        assert machine.succeed("cat ~alice/.config/gtk-3.0/gtk.css").strip() == "mine"

    with subtest("the user's units know there is a screen"):
        user = "systemctl --user --machine=alice@ "
        machine.wait_until_succeeds(user + "is-active graphical-session.target", timeout=slow)
        machine.succeed(user + "show-environment | grep -x WAYLAND_DISPLAY=wayland-0")

    with subtest("the portal answers what the session starts"):
        # It looks into the caller's /proc, which the kernel allows only for a program with no capability it lacks.
        for name in ("labwc", "quickshell"):
            held = machine.succeed(f"grep -h ^CapPrm /proc/$(pgrep -o -u alice {name})/status").split()[1]
            assert int(held, 16) == 0, f"{name} holds {held}"
        machine.fail("journalctl -b --no-pager | grep -E 'Unable to open /proc/[0-9]+/root'")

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
        for family, font in {"Figtree": "Figtree", "sans-serif": "Noto Sans", "monospace": "JetBrains Mono", "emoji": "Noto Color Emoji"}.items():
            assert machine.succeed(f"fc-match -f '%{{family[0]}}' {family}") == font, family

    with subtest("nothing failed on the way up"):
        machine.wait_until_succeeds("! systemctl is-system-running | grep starting", timeout=slow)
        failed = machine.succeed("systemctl list-units --failed --plain --no-legend")
        assert failed.strip() == "", failed
        machine.fail("coredumpctl list --no-pager pipewire")
        machine.fail("journalctl -b --no-pager | grep -iE 'exec format error|illegal instruction'")
        # The shell says so when it could not load Rime.Frames and draws a refresh late.
        machine.fail("journalctl -b --no-pager | grep -F 'no Rime.Frames here'")
  '';
}
