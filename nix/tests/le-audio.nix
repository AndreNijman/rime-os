# rime-le-audio (nix/earbuds/le-audio): off as shipped, refused by a chip that cannot, on until it is switched off. While
# it is on, two Bluetooth controllers from BlueZ's own emulator pair with each other over LE, and the command and
# PipeWire both see a microphone with a left and a right channel. No sound is carried, and no real chip is involved.
{ pkgs }:

let
  btvirt = pkgs.bluez.overrideAttrs {
    pname = "btvirt";
    outputs = [ "out" ];
    doCheck = false;
    doInstallCheck = false;
    separateDebugInfo = false;
    configureFlags = [
      "--enable-testing"
      "--disable-systemd"
      "--disable-cups"
      "--disable-obex"
      "--disable-udev"
      "--disable-manpages"
      "--disable-mesh"
      "--disable-midi"
      "--disable-hid2hci"
      "--disable-datafiles"
    ];
    makeFlags = [ "emulator/btvirt" ];
    installPhase = "install -Dm755 emulator/btvirt $out/bin/btvirt";
    postInstall = "";
    postFixup = "";
  };
  # The kernel's own answer: an ISO socket (AF_BLUETOOTH, SOCK_SEQPACKET, BTPROTO_ISO) opens or does not.
  isoSocket = pkgs.writers.writePython3Bin "iso-socket" { } ''
    import socket
    socket.socket(31, 5, 8)
  '';
in
pkgs.testers.runNixOSTest {
  name = "le-audio";

  nodes.machine = {
    imports = [ ../earbuds ];
    rime.earbuds.enable = true;
    virtualisation = { memorySize = 2048; cores = 2; };
    environment.systemPackages = [ btvirt isoSocket ];
    services.getty.autologinUser = "alice";
    users.users.alice.isNormalUser = true;
  };

  testScript = ''
    near = "00:AA:01:00:00:00"
    far = "00:AA:01:01:00:01"
    dropin = "/run/systemd/system/bluetooth.service.d/zz-rime-le-audio.conf"


    def command_line():
        line = machine.succeed("systemctl show -p ExecStart --value bluetooth")
        return line.split("argv[]=")[1].split(" ;")[0]


    def expect_off():
        machine.wait_until_succeeds("rime-le-audio status | grep -Fx 'LE Audio: off'", timeout=60)
        machine.fail("iso-socket")
        machine.fail(f"test -e {dropin}")
        assert command_line() == shipped, command_line()


    machine.wait_for_unit("multi-user.target")
    machine.succeed("modprobe hci_vhci")
    shipped = command_line()

    with subtest("a chip without LE Audio is refused, and nothing changes"):
        machine.succeed("systemd-run --unit classic-only btvirt -B -l1")
        machine.wait_until_succeeds("btmgmt info </dev/null | grep -q 'current settings:.* br/edr'", timeout=60)
        machine.succeed("rime-le-audio status | grep -Fx 'chip: cannot carry LE Audio'")
        out = machine.fail("rime-le-audio on 2>&1")
        assert "no Bluetooth chip here can carry LE Audio" in out, out
        expect_off()
        machine.succeed("systemctl stop classic-only")
        machine.wait_until_fails("ls /sys/class/bluetooth/hci*", timeout=60)

    machine.succeed("systemd-run --unit two-chips btvirt -l2")
    machine.wait_until_succeeds("rime-le-audio status | grep -Fx 'chip: can carry LE Audio'", timeout=60)
    machine.wait_for_unit("user@1000.service")
    machine.succeed("systemctl --user -M alice@ start pipewire wireplumber")

    with subtest("off as shipped, and only root switches it"):
        expect_off()
        out = machine.fail("su alice -c 'rime-le-audio on' 2>&1")
        assert "needs root" in out, out
        expect_off()

    with subtest("on adds two options to the shipped command line"):
        machine.succeed("rime-le-audio on")
        machine.succeed("iso-socket")
        machine.succeed("rime-le-audio status | grep -Fx 'LE Audio: on until the next restart'")
        words = command_line().split()
        assert words[:-2] == shipped.split(), words
        assert words[-2] == "--experimental" and words[-1].startswith("--kernel="), words
        machine.succeed("rime-le-audio microphones | grep -F 'No connected device'")

    with subtest("a paired device's left and right microphones"):
        # PipeWire registers its LE Audio endpoints with the bluetoothd that has just started.
        machine.wait_until_succeeds("journalctl -b -u bluetooth | grep -q 'BAPSource/lc3'", timeout=60)
        machine.succeed(
            f"(echo 'select {far}'; sleep 1; echo 'pairable on'; echo 'advertise on'; sleep 5;"
            " for i in $(seq 120); do echo yes; sleep 1; done) | bluetoothctl >/dev/null 2>&1 &"
        )
        machine.succeed(
            f"(echo 'select {near}'; sleep 1; echo 'scan le'; sleep 8; echo 'bearer {far} le'; sleep 1;"
            f" echo 'pair {far}'; for i in $(seq 15); do sleep 1; echo yes; done) | bluetoothctl >&2"
        )
        machine.wait_until_succeeds("rime-le-audio microphones | grep -Fx '  position: left, right'", timeout=60)
        said = machine.succeed("rime-le-audio microphones")
        assert "codec: LC3" in said and "48 kHz" in said, said
        # The report may be passed on, so it holds no address, however it is written.
        for address in (near, far):
            assert address not in said and address.replace(":", "_") not in said, said
        machine.wait_until_succeeds(
            "su alice -c 'XDG_RUNTIME_DIR=/run/user/1000 pw-link -o' | grep -E '^bluez_input.*:capture_FL$'", timeout=60
        )
        machine.succeed(
            "su alice -c 'XDG_RUNTIME_DIR=/run/user/1000 pw-link -o' | grep -E '^bluez_input.*:capture_FR$'"
        )

    with subtest("off again is as shipped, and the sound service lives through it"):
        pid = "systemctl --user -M alice@ show -p MainPID -p NRestarts wireplumber"
        before = machine.succeed(pid)
        machine.succeed("rime-le-audio off")
        expect_off()
        machine.succeed("sleep 5")
        assert machine.succeed(pid) == before, "WirePlumber restarted"
  '';
}
