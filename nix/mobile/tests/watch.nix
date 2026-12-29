# mobile-watch: rime-watch and a stand-in watch on two simulated Bluetooth radios (BlueZ's btvirt), through the real
# kernel stack, BlueZ, pairing and encryption. It says nothing about the phone's radio or about Android.
{ pkgs }:

let
  btvirt = pkgs.bluez.overrideAttrs (old: {
    pname = "btvirt";
    outputs = [ "out" ];
    configureFlags = (old.configureFlags or [ ]) ++ [ "--enable-testing" ];
    buildPhase = "make -j$NIX_BUILD_CORES lib/bluetooth/bluetooth.h 2>/dev/null || true; make -j$NIX_BUILD_CORES emulator/btvirt";
    doCheck = false;
    installPhase = "install -D emulator/btvirt $out/bin/btvirt";
    postInstall = "";
    postFixup = "";
  });
  python = pkgs.python3.withPackages (p: [ p.dbus-python p.pygobject3 ]);
in
pkgs.testers.runNixOSTest {
  name = "rime-mobile-watch";
  # GitHub's hosted ARM runners have no KVM.
  requiredFeatures.kvm = false;

  nodes.machine = { lib, ... }: {
    imports = [ ../clock ../watch ];
    rime.clock.enable = true;
    rime.watch.enable = true;
    boot.kernelModules = [ "hci_vhci" ];
    environment.systemPackages = [ btvirt python pkgs.jq pkgs.bluez ];
    virtualisation = {
      cores = 2;
      memorySize = 1024;
    };
    users.users.alice = {
      isNormalUser = true;
      uid = 1000;
      linger = true;
    };
  };

  testScript = ''
    import json
    from datetime import timedelta

    slow = timedelta(minutes=5)


    def alice(cmd):
        return f"su - alice -c 'XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus {cmd}'"


    def heard(what, since=0):
        """Wait for the watch to have received a line holding `what`."""
        machine.wait_until_succeeds(f"tail -n +{since + 1} /tmp/watch.log | grep -F '{what}'", timeout=slow)


    def lines():
        return int(machine.succeed("wc -l < /tmp/watch.log"))


    def tell(message):
        machine.succeed(f"cat > /run/watch-fifo <<'EOF'\n{message}\nEOF")


    def shell(message):
        """The held-open connection standing for Rime's shell."""
        machine.succeed(f"cat > /run/shell-in <<'EOF'\n{message}\nEOF")


    def shell_got(what):
        machine.wait_until_succeeds(f"grep -F '{what}' /tmp/shell.log", timeout=slow)


    def status():
        return json.loads(machine.succeed(alice("rime-watch status")))


    machine.wait_for_unit("multi-user.target", timeout=slow)
    machine.wait_for_unit("user@1000.service", timeout=slow)
    machine.succeed("systemd-run --unit btvirt btvirt -l2")
    machine.wait_until_succeeds("bluetoothctl list | wc -l | grep -x 2", timeout=slow)
    # btvirt numbers its radios by address; the phone's daemon takes the first.
    machine.succeed("for i in 0 1; do btmgmt --index $i power on; done")
    machine.wait_for_unit("rime-watch-radio.service", timeout=slow)
    machine.succeed("systemd-run --unit btmon -p StandardOutput=null btmon -i 0 -w /tmp/radio.snoop")

    machine.succeed("mkfifo /run/watch-fifo /run/shell-in; touch /tmp/watch.log /tmp/shell.log; chmod 666 /run/shell-in /tmp/shell.log")
    machine.succeed("systemd-run --unit fake-watch ${python}/bin/python3 ${./fake-watch.py} /org/bluez/hci1 /run/watch-fifo /tmp/watch.log")
    heard("ADVERTISING")
    machine.succeed("systemd-run --unit shell --uid 1000 sh -c 'exec 3<>/run/shell-in; exec ${pkgs.socat}/bin/socat - UNIX:/run/user/1000/rime-watch.sock <&3 >> /tmp/shell.log'")
    shell_got('"paired":false')

    def wakes(flags):
        """Bit 0 is Remote Wakeup."""
        return int(flags.split("Current Flags:")[1].split()[0], 16) & 1 == 1

    with subtest("a code the person rejects pairs nothing"):
        shell('{"t":"pair"}')
        shell_got('"state":"confirm"')
        shell('{"t":"confirm","ok":false}')
        shell_got('"state":"failed"')
        s = status()
        assert not s["paired"], s

    with subtest("pairing shows the same code at both ends"):
        machine.succeed(": > /tmp/shell.log; : > /tmp/watch.log")
        shell('{"t":"pair"}')
        shell_got('"state":"confirm"')
        code = json.loads(machine.succeed("grep '\"confirm\"' /tmp/shell.log"))["code"]
        heard(f"CODE {code}")
        shell('{"t":"notes","list":[{"t":"note","key":"s-1","app":"Signal","title":"Mia","text":"<b>hi</b>","time":1}]}')
        shell('{"t":"confirm","ok":true}')
        shell_got('"state":"done"')

    with subtest("the watch gets the present state"):
        heard("LINK up")
        heard('"text":"hi"')
        heard('{"t":"sync","keys":["s-1"]}')
        shell_got('"connected":true')
        assert status()["name"] == "Test Watch", status()

    with subtest("both ways"):
        shell('{"t":"note","key":"s-2","app":"Signal","title":"Mia","text":"coffee?","time":2,"actions":[{"id":"inline-reply","label":"Reply","reply":true}]}')
        heard("coffee?")
        tell('{"t":"act","key":"s-2","action":"inline-reply","text":"yes"}')
        shell_got('{"t":"act","key":"s-2","action":"inline-reply","text":"yes"}')
        tell('{"t":"dismiss","key":"s-1"}')
        shell_got('{"t":"dismiss","key":"s-1"}')
        tell('{"t":"battery","pct":64,"charging":true}')
        shell_got('"battery":64')
        shell('{"t":"find","on":true}')
        heard('{"t":"ring","on":true}')

    with subtest("health readings are on disk before they are acknowledged"):
        tell('{"t":"health","seq":3,"samples":[{"kind":"steps","start":1798440000000,"end":1798440060000,"value":84}]}')
        heard('{"t":"health_ack","seq":3}')
        saved = machine.succeed("cat /home/alice/.local/share/rime/health/2026-12-28.jsonl")
        assert json.loads(saved)["value"] == 84, saved

    with subtest("alarms and timers are the same at both ends"):
        machine.succeed(alice("rime-clock timer 1h Eggs"))
        heard('"label":"Eggs"')
        tell('{"t":"clock","items":[{"id":"w1","kind":"alarm","changed":1,"label":"From the watch","next":1,"hour":7,"minute":30,"days":31}]}')
        machine.wait_until_succeeds(alice("rime-clock") + " | grep '07:30 mon,tue,wed,thu,fri .* From the watch'", timeout=slow)
        before = lines()
        machine.succeed(alice("rime-clock off w1"))
        heard('"id":"w1"', before)

    with subtest("a watch face and a setting are chosen on the phone"):
        tell('{"t":"faces","list":[{"id":"line","name":"Rime Line"},{"id":"stack","name":"Rime Stack"}],"shown":false}')
        tell('{"t":"settings","list":[{"name":"always_on","value":0,"min":0,"max":1}]}')
        shell_got('"name":"always_on","value":0')
        shell('{"t":"face","id":"stack"}')
        heard('{"t":"face","id":"stack"}')
        shell('{"t":"set","name":"always_on","value":1}')
        heard('{"t":"set","name":"always_on","value":1}')
        assert status()["changing"], status()
        tell('{"t":"faces","list":[{"id":"stack","name":"Rime Stack"}],"current":"stack","shown":true}')
        machine.wait_until_succeeds(alice("rime-watch status") + " | jq -e '.faces.shown and .changing == false and .settings[0].value == 1'", timeout=slow)

    with subtest("calls and media can be kept off the watch, and stay so"):
        shell('{"t":"calls","on":false}')
        shell_got('"calls":false')
        machine.succeed("grep '\"calls\":false' /home/alice/.config/rime/watch.json")

    with subtest("a long message arrives whole"):
        text = "x" * 990
        shell(json.dumps({"t": "note", "key": "s-3", "app": "Mail", "title": "Long", "text": text, "time": 3}))
        heard(text)

    with subtest("the radio settles down, and the watch may wake the phone"):
        # By opcode: btmon shortens the name to fit the line.
        machine.wait_until_succeeds("btmon -r /tmp/radio.snoop | grep -A9 '(0x08|0x0013)' | grep 'latency: 2 '", timeout=90)
        watch = machine.succeed("btmgmt --index 1 info | grep -o 'addr [0-9A-F:]*' | cut -d' ' -f2").strip()
        flags = machine.succeed(f"btmgmt --index 0 get-flags -t 0 {watch}")
        assert wakes(flags), flags
        # The other end has opened a classic link by now, as a watch may. The LE link must stay the one to bring back.
        machine.succeed("btmon -r /tmp/radio.snoop | grep 'BR-ACL'")
        machine.succeed("grep -r '^PreferredBearer=le$' /var/lib/bluetooth")
        # LE must not wake it: the watch advertises whenever the phone is away.
        flags = machine.succeed(f"btmgmt --index 0 get-flags -t 1 {watch}")
        assert not wakes(flags), flags
        machine.fail("journalctl -u rime-watch-radio --no-pager | grep 'rime-watch radio:'")

    with subtest("the watch goes out of range and comes back without anybody asking"):
        machine.succeed(": > /tmp/shell.log")
        before = lines()
        tell("away")
        shell_got('"connected":false')
        shell('{"t":"note","key":"s-4","app":"Signal","title":"Mia","text":"while you were out","time":4}')
        shell('{"t":"gone","key":"s-2"}')
        tell("back")
        heard("while you were out", before)
        heard('"keys":["s-1","s-3","s-4"]', before)

    with subtest("it comes back after Bluetooth restarts too"):
        before = lines()
        machine.succeed("systemctl restart user@1000.service")
        machine.succeed("systemctl restart shell || true")
        machine.succeed(alice("rime-watch status"))
        heard("LINK up", before)

    with subtest("forgetting"):
        machine.succeed(alice("rime-watch forget"))
        heard('{"t":"unpair"}')
        machine.wait_until_succeeds(alice("rime-watch status") + " | jq -e '.paired == false'", timeout=slow)

    print(machine.succeed("systemd-analyze security rime-watch-radio.service --no-pager | tail -1"))
  '';
}
