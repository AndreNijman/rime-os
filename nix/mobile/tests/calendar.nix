# mobile-calendar: a reminder arrives with no app open, wakes the machine from sleep (on ARM), survives a restart, and a
# press on it brings the app up without the service's own privilege. The service's rules are its package's own tests.
{ pkgs }:

let
  inherit (pkgs) lib;
  python = pkgs.python3.withPackages (p: [ p.dbus-python p.pygobject3 ]);
  # In the app's place: it says what it was started with.
  app = pkgs.writeTextDir "share/applications/org.rimeos.Calendar.desktop" ''
    [Desktop Entry]
    Type=Application
    Name=Calendar
    Exec=${pkgs.writeShellScript "app" "grep CapAmb /proc/self/status > /tmp/app"}
  '';
  ask = pkgs.writeText "ask.py" ''
    """ask.py JSON: one request to rime-calendar, and its answer."""
    import json, os, socket, sys
    s = socket.socket(socket.AF_UNIX)
    s.connect(os.environ["XDG_RUNTIME_DIR"] + "/rime-calendar.sock")
    f = s.makefile("rw")
    f.write(json.dumps({**json.loads(sys.argv[1]), "n": 1}) + "\n")
    f.flush()
    for line in f:
        m = json.loads(line)
        if m.get("t") == "answer":
            print(line.strip())
            sys.exit(not m["ok"])
  '';
in
pkgs.testers.runNixOSTest {
  name = "rime-mobile-calendar";
  # GitHub's hosted ARM runners have no KVM.
  requiredFeatures.kvm = false;

  nodes.machine = { ... }: {
    imports = [ ../calendar ];
    rime.calendar.enable = true;
    environment.systemPackages = [ app ];
    security.polkit.enable = true;
    time.timeZone = "Australia/Perth";
    virtualisation = {
      cores = 2;
      memorySize = 1024;
      # Folders shared from the host can't suspend, and would stop the machine sleeping.
      useNixStoreImage = true;
      sharedDirectories = lib.mkForce { };
    };
    users.users.alice = {
      isNormalUser = true;
      uid = 1000;
      linger = true;
    };
  };

  testScript = ''
    import json
    import shlex
    from datetime import timedelta

    slow = timedelta(minutes=5)


    def alice(cmd):
        return "su - alice -c " + shlex.quote("export XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus; " + cmd)


    def ask(**m):
        return json.loads(machine.succeed(alice("${python}/bin/python3 ${ask} " + shlex.quote(json.dumps(m)))))


    def event(title, seconds):
        """One whose reminder is due that many seconds from now."""
        start = (int(machine.succeed("date +%s")) + seconds + 60) * 1000
        return ask(t="save", calendar="system-calendar", title=title, place="", notes="", start=start, end=start + 3600000,
                   allDay=False, repeat="", until="", reminders=[1])["id"]


    def told(title):
        machine.wait_until_succeeds(f"grep -F '\"title\": \"{title}\"' /run/desktop.log", timeout=slow)
        return json.loads(machine.succeed(f"grep -F '\"title\": \"{title}\"' /run/desktop.log | tail -1"))


    machine.wait_for_unit("multi-user.target", timeout=slow)
    machine.wait_for_unit("user@1000.service", timeout=slow)
    machine.succeed("mkfifo -m 666 /run/press; install -m 666 /dev/null /run/desktop.log")
    machine.succeed("systemd-run --unit desktop --uid 1000 -E DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus ${python}/bin/python3 ${./fake-desktop.py} /run/press /run/desktop.log")
    machine.wait_until_succeeds("grep ready /run/desktop.log", timeout=slow)

    with subtest("it starts by itself, for the reminders already there"):
        machine.wait_until_succeeds(alice("systemctl --user is-active rime-calendar.service"), timeout=slow)

    with subtest("its timer is one that ends a sleep"):
        event("Later", 3000)
        pid = machine.succeed(alice("systemctl --user show -P MainPID rime-calendar.service")).strip()
        machine.wait_until_succeeds(f"grep -h 'clockid: 8' /proc/{pid}/fdinfo/*", timeout=timedelta(minutes=1))

    with subtest("a reminder comes, and a press on it brings the app up"):
        event("Tea", 5)
        note = told("Tea")
        machine.succeed(f"echo press {note['id']} default > /run/press")
        machine.wait_until_succeeds("grep -x 'CapAmb:.0*' /tmp/app", timeout=slow)
        machine.wait_until_fails("systemd-inhibit --list | grep -i calendar", timeout=slow)

    with subtest("it is still there after a restart"):
        event("Bus", 25)
        machine.succeed(alice("systemctl --user restart rime-calendar.service"))
        told("Bus")
        assert machine.succeed("grep -cF '\"title\": \"Bus\"' /run/desktop.log").strip() == "1"

  '' + lib.optionalString pkgs.stdenv.hostPlatform.isAarch64 ''
    # Not on a PC: QEMU's one never wakes, not even for rtcwake.
    with subtest("it wakes the machine"):
        event("Wake", 25)
        machine.wait_until_succeeds(alice("${python}/bin/python3 ${ask} '{\"t\":\"refresh\"}'"), timeout=slow)
        slept = int(machine.succeed("date +%s"))
        # The next one is most of an hour away, so only the reminder can end this.
        machine.succeed("echo freeze > /sys/power/state")
        woke = int(machine.succeed("date +%s"))
        print(f"asleep for {woke - slept} s")
        assert 5 <= woke - slept <= 60, (slept, woke)
        told("Wake")

  '' + ''
    machine.fail("journalctl _UID=1000 | grep -E 'Traceback|CAP_WAKE_ALARM'")
  '';
}
