# mobile-clock: alarms and timers with no app open and no watch. They ring through a speaker, wake the machine from
# sleep (on ARM), and survive the clock being set. It says nothing about the phone's own clock chip.
{ pkgs }:

let
  inherit (pkgs) lib;
  python = pkgs.python3.withPackages (p: [ p.dbus-python p.pygobject3 ]);
in
pkgs.testers.runNixOSTest {
  name = "rime-mobile-clock";
  # GitHub's hosted ARM runners have no KVM.
  requiredFeatures.kvm = false;

  nodes.machine = { ... }: {
    imports = [ ../clock ];
    rime.clock.enable = true;
    # A sound card made of nothing.
    boot.kernelModules = [ "snd-dummy" ];
    services.pipewire = {
      enable = true;
      alsa.enable = true;
      pulse.enable = true;
    };
    security.polkit.enable = true;
    time.timeZone = null;
    environment.systemPackages = [ pkgs.jq ];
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
      extraGroups = [ "audio" ];
    };
  };

  testScript = ''
    import json
    from datetime import timedelta

    slow = timedelta(minutes=5)


    def alice(cmd):
        return f"su - alice -c 'XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus {cmd}'"


    def clock(cmd=""):
        return machine.succeed(alice(f"rime-clock {cmd}")).strip()


    def desktop(what, timeout=slow):
        machine.wait_until_succeeds(f"grep -F '{what}' /run/desktop.log", timeout=timeout)


    def fresh():
        machine.succeed(": > /run/desktop.log")


    def last_note():
        return json.loads(machine.succeed("grep notify /run/desktop.log | tail -1"))


    def quiet():
        machine.wait_until_fails("pgrep -f [a]larm-clock-elapsed", timeout=slow)


    machine.wait_for_unit("multi-user.target", timeout=slow)
    machine.wait_for_unit("user@1000.service", timeout=slow)
    machine.wait_until_succeeds(alice("systemctl --user is-active rime-clock.service"), timeout=slow)
    machine.fail("journalctl _UID=1000 | grep CAP_WAKE_ALARM")
    machine.succeed("mkfifo -m 666 /run/press; install -m 666 /dev/null /run/desktop.log")

    with subtest("a timer makes a noise before there is any desktop"):
        clock("timer 3s Eggs")
        machine.wait_until_succeeds("pgrep -f [p]w-play.*alarm-clock-elapsed", timeout=slow)
        assert "Eggs" in clock() and "ringing" in clock(), clock()
        machine.succeed("systemd-inhibit --list | grep 'Rime Clock'")
        clock("stop")
        quiet()
        assert clock() == "", clock()
        machine.fail("systemd-inhibit --list | grep 'Rime Clock'")

    machine.succeed("systemd-run --unit desktop --uid 1000 -E DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus ${python}/bin/python3 ${./fake-desktop.py} /run/press /run/desktop.log")
    desktop("ready")

    with subtest("its buttons work, and the volume goes back"):
        level = alice("${pkgs.wireplumber}/bin/wpctl get-volume @DEFAULT_AUDIO_SINK@")
        before = machine.succeed(level)
        clock("timer 2s Tea")
        desktop('"title": "Tea"')
        machine.wait_until_succeeds("pgrep -f [p]w-play.*alarm-clock-elapsed", timeout=slow)
        n = last_note()
        assert "snooze" in n["actions"] and n["urgency"] == 2, n
        machine.succeed(f"echo press {n['id']} snooze > /run/press")
        desktop('"close"')
        quiet()
        left = clock()
        assert "Tea" in left and "ringing" not in left, left
        assert machine.succeed(level) == before, machine.succeed(level)
        clock("remove " + left.split()[0])

    with subtest("throwing the notification away stops it"):
        fresh()
        clock("timer 1s Bus")
        desktop('"title": "Bus"')
        machine.succeed(f"echo dismiss {last_note()['id']} > /run/press")
        quiet()
        assert clock() == "", clock()

    with subtest("its timer is one that ends a sleep"):
        clock("timer 1h Later")
        machine.succeed("grep -h 'clockid: 8' /proc/$(pgrep -f '[r]ime-clock daemon')/fdinfo/*")
        clock("remove " + clock().split()[0])

  '' + lib.optionalString pkgs.stdenv.hostPlatform.isAarch64 ''
    # Not on a PC: QEMU's one never wakes, not even for rtcwake.
    with subtest("it wakes the machine"):
        fresh()
        clock("timer 20s Wake")
        slept = int(machine.succeed("date +%s"))
        # Every other wake-up is minutes away, so only the timer can end this.
        machine.succeed("echo freeze > /sys/power/state")
        woke = int(machine.succeed("date +%s"))
        print(f"asleep for {woke - slept} s")
        assert 10 <= woke - slept <= 60, (slept, woke)
        desktop('"title": "Wake"')
        clock("stop")
        quiet()

  '' + ''
    with subtest("an alarm keeps its time on the wall when the zone changes, and is there after a restart"):
        machine.succeed("timedatectl set-timezone Australia/Perth")
        clock("alarm 7:30 mon-fri Work")
        saved = "jq -r '.[] | select(.gone | not) | .next' /home/alice/.local/share/rime/clock.json"
        at = machine.succeed(f"date -d @$(( $({saved}) / 1000 )) '+%H:%M %u'").split()
        assert at[0] == "07:30" and int(at[1]) <= 5, at
        perth = int(machine.succeed(saved))
        machine.succeed("timedatectl set-timezone Australia/Sydney")
        machine.wait_until_succeeds(f"[ $({saved}) != {perth} ]", timeout=slow)
        at = machine.succeed(f"date -d @$(( $({saved}) / 1000 )) '+%H:%M %u'").split()
        assert at[0] == "07:30" and int(at[1]) <= 5, at
        machine.succeed(alice("systemctl --user restart rime-clock.service"))
        assert "07:30 mon,tue,wed,thu,fri  Work" in clock(), clock()

    with subtest("setting the clock past an alarm rings it"):
        fresh()
        machine.succeed("systemctl stop systemd-timesyncd || true")
        machine.succeed(f"date -s @$(( $({saved}) / 1000 + 2 ))")
        desktop('"title": "Work"')
        clock("stop")
        assert "Work" in clock() and "ringing" not in clock(), clock()

    with subtest("nobody answers"):
        fresh()
        machine.succeed(f"date -s @$(( $({saved}) / 1000 + 2 ))")
        desktop('"title": "Work"')
        machine.succeed(f"date -s @$(( $({saved}) / 1000 + 301 ))")
        desktop("Missed: Work")
        quiet()
  '';
}
