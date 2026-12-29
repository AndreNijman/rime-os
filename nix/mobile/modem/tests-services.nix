# checks.x86_64-linux.mobile-modem-services: the module on a machine without a modem, then with upstream's simulated one in
# the modem's place. The real sitd and the real D-Bus bridge run, and ModemManager's own client talks to them.
{ pkgs, source }:

let
  # With slot.patch it has an eSIM chip too.
  simulator = pkgs.applyPatches { name = "sit-sim"; src = source; patches = [ ./slot.patch ]; };
in
pkgs.testers.runNixOSTest {
  name = "rime-mobile-modem-services";
  requiredFeatures.kvm = false;

  nodes.machine = { lib, pkgs, ... }: {
    imports = [ ./module.nix ];
    rime.modem.enable = true;
    networking.networkmanager.enable = true;
    environment.systemPackages = [ pkgs.modemmanager ];
    # `mmcli` is all that is wanted of it. Its service would take the bridge's name.
    systemd.services.ModemManager.enable = false;
    users.users.alice = {
      isNormalUser = true;
      extraGroups = [ "wheel" ];
    };

    # The simulator for the test's second half, and what points sitd at it.
    systemd.services.simulated-modem = {
      serviceConfig.ExecStart = "${pkgs.python3}/bin/python3 ${simulator}/tools/sit-sim --esim on --ipc /run/sim/ipc --router /run/sim/router --control /run/sim/control --transcript /run/sim/transcript --imsi-plmn 50501";
      serviceConfig.RuntimeDirectory = "sim";
    };
  };

  testScript = ''
    import json

    machine.wait_for_unit("multi-user.target")

    with subtest("a phone that isn't prepared starts nothing and may sleep"):
        machine.wait_for_unit("omamobile-mmd.service")
        for unit in ("rime-modem", "rime-modem-inhibit", "omamobile-sitd", "omamobile-sit-data"):
            machine.succeed(f"systemctl show -p ActiveState --value {unit} | grep -x inactive")
        machine.fail("systemctl --failed --plain --no-legend | grep -E 'modem|omamobile'")
        machine.fail("systemd-inhibit --list | grep rime-modem")
        machine.succeed("mmcli -L | grep -i 'no modems'")
        machine.succeed("modprobe -c | grep -x 'blacklist cpif'")
        machine.succeed("modprobe -c | grep -x 'blacklist pcie_gs201_cp'")
        machine.succeed("grep -R 'interface-name:rmnet' /etc/NetworkManager/")

    with subtest("a stop reaches the programs in the container"):
        # The real container script, with a stand-in for Google's programs.
        machine.succeed(
            "mkdir -p /run/idle/root/{vendor,system/etc,apex/com.android.runtime} /run/idle/profiles",
            "printf 'IMAGE=/run/idle/root\nSTATE=/run/idle/state\nprofile_start() { sleep 1000 & }\n' > /run/idle/profiles/idle.conf",
        )
        chroot = machine.succeed("systemctl cat rime-modem | sed -n 's/^ExecStop=\\(.*omamobile-vendor-chroot\\) .*/\\1/p'").strip()
        machine.succeed(
            "systemd-run --unit=idle -p KillMode=mixed -p TimeoutStopSec=40 -p RemainAfterExit=yes"
            f" -E OMAMOBILE_VENDOR_PROFILES=/run/idle/profiles {chroot} idle start"
        )
        machine.wait_until_succeeds("journalctl -u idle | grep 'omamobile-vendor.idle.: running'", timeout=60)
        machine.succeed("systemctl stop idle")
        journal = machine.succeed("journalctl -u idle")
        assert "omamobile-vendor[idle]: stopping" in journal and "SIGKILL" not in journal, journal

    with subtest("sitd registers and the phone's apps see a modem"):
        machine.succeed(
            "systemctl start simulated-modem",
            "mkdir -p /run/systemd/system/omamobile-sitd.service.d /run/systemd/system/rime-modem.service.d",
            "printf '[Unit]\\nConditionPathExists=\\nRequires=\\n[Service]\\nExecStartPre=\\nEnvironment="
            "OMAMOBILE_SIT_DEVICE=unix:/run/sim/ipc OMAMOBILE_SIT_ROUTER=unix:/run/sim/router OMAMOBILE_SIT_BOOT=none\\n'"
            " > /run/systemd/system/omamobile-sitd.service.d/sim.conf",
            "printf '[Unit]\\nConditionPathExists=\\n[Service]\\nType=oneshot\\nRemainAfterExit=yes\\nExecStart=\\nExecStart="
            "/run/current-system/sw/bin/true\\nExecStop=\\nExecStopPost=\\n' > /run/systemd/system/rime-modem.service.d/sim.conf",
            "systemctl daemon-reload",
        )
        machine.wait_until_succeeds("test -S /run/sim/router")
        sim = "OMAMOBILE_SIT_DEVICE=unix:/run/sim/ipc OMAMOBILE_SIT_ROUTER=unix:/run/sim/router OMAMOBILE_SIT_BOOT=none "
        seen = machine.succeed(sim + "rime-modem-look")
        assert "radio: off" in seen and "SIM: ready" in seen, seen
        # Only questions so far, and none that turns the radio on.
        asked = {e["id"] for e in map(json.loads, machine.succeed("cat /run/sim/transcript").splitlines()) if e.get("type") == "req"}
        assert asked <= {0x0200, 0x0701, 0x0801}, asked
        # The eSIM chip in the tray's place: one change, and the radio stays off.
        seen = machine.succeed(sim + "rime-modem-look --esim")
        assert "switched to the eSIM" in seen and "radio: off" in seen and "SIM: ready" in seen, seen
        asked = [e["id"] for e in map(json.loads, machine.succeed("cat /run/sim/transcript").splitlines()) if e.get("type") == "req"]
        assert asked.count(0x0250) == 1, asked
        machine.fail("grep CFUN /run/sim/transcript")
        machine.succeed("systemctl start omamobile-sitd", timeout=300)
        machine.wait_until_succeeds("mmcli -m any | grep -i connected", timeout=60)
        status = json.loads(machine.succeed("omamobile-sit status --json"))
        assert "000" in status["modem"]["emergency_numbers"], status

    with subtest("texts, both ways"):
        sms = machine.succeed("mmcli -m any --messaging-create-sms=\"number=0491570006,text='Hello'\"")
        path = sms.split()[-1]
        machine.succeed(f"mmcli -s {path} --send")
        machine.succeed("${pkgs.python3}/bin/python3 -c \"import socket; socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM).sendto(b'sms', '/run/sim/control')\"")
        machine.wait_until_succeeds("omamobile-sit sms list | grep -i hello", timeout=30)

    with subtest("a call goes out, and an emergency number never does"):
        def dialled():
            entries = map(json.loads, machine.succeed("cat /run/sim/transcript").splitlines())
            return [e for e in entries if e.get("type") == "req" and e["id"] == 0x0d00]

        for number in ("000", "106", "112"):
            refusal = machine.fail(f"omamobile-sit dial {number} 2>&1")
            assert "cannot place emergency calls" in refusal, refusal
        machine.fail("mmcli -m any --voice-create-call=number=000")
        assert dialled() == []
        machine.succeed("omamobile-sit dial 0491570006")
        machine.wait_until_succeeds("omamobile-sit status | grep -E 'outgoing active'", timeout=30)
        machine.succeed("omamobile-sit hangup")
        assert len(dialled()) == 1

    with subtest("nothing the modem refuses, and no number in the journal"):
        machine.fail("grep violation /run/sim/transcript")
        machine.fail("journalctl -b -u omamobile-sitd -u omamobile-mmd | grep -E '491570006|2025550123'")
  '';
}
