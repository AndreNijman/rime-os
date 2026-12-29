greeters_seen = 0


def greeter_ready(machine):
    """Wait until a greeter that was not there at the last call has loaded: from then on it takes what is typed.

    Its process is not enough. Everything a VM test's guest logs also goes to the serial console, some 290 lines a
    second, and a program that logs waits while that is behind. COSMIC's first-login assistant and its portal write
    thousands of lines when their compositor goes away, so the greeter after a COSMIC logout loaded in 0.3 to 14.8 s
    (ten rounds of Nix run 52561619502). The ninth took 14.2 s, the password was typed 8 s in, and nobody logged in.

    Each greeter logs its sessions once. The line has to be a new one, and from after greetd's last start: an update
    can start a greeter that a restart of greetd replaces at once.
    """
    global greeters_seen
    lines = []
    for _ in range(180):
        started = int(machine.succeed("systemctl show -P ActiveEnterTimestampMonotonic greetd.service")) / 1e6
        lines = machine.succeed(
            "journalctl -b -q -t rime-greet -o short-monotonic --no-pager | grep -F 'rime-greet: sessions ' || true"
        ).splitlines()
        if len(lines) > greeters_seen and float(lines[-1].lstrip("[").split("]")[0]) > started:
            break
        machine.sleep(1)
    else:
        raise AssertionError(f"no new greeter loaded in 180 s; {greeters_seen} before, and now: {lines}")
    greeters_seen = len(lines)
    # The surface on screen, with the keyboard.
    machine.sleep(8)
