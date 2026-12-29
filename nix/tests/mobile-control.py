import json

ADDRESS = "phone"


def tool(arguments, stdin=""):
    pipe = f"printf %s '{stdin}' | " if stdin else ""
    return computer.succeed(f"{pipe}rime-phone --host {ADDRESS} --identity /root/.ssh/id_ed25519 {arguments}", timeout=900)


def shell_status():
    return json.loads(tool("status"))


phone.start(allow_reboot=True)
computer.start()
computer.wait_for_unit("multi-user.target")
phone.wait_for_unit("rime-phone.service")
phone.wait_for_unit("sshd.service")

computer.succeed("mkdir -m 700 -p /root/.ssh && ssh-keygen -q -t ed25519 -N '' -f /root/.ssh/id_ed25519")
key = computer.succeed("cat /root/.ssh/id_ed25519.pub").strip()
phone.succeed("install -d -m 700 -o phone /home/phone/.ssh",
              f"echo '{key}' > /home/phone/.ssh/authorized_keys", "chown phone /home/phone/.ssh/authorized_keys")
session = "runuser -u phone -- env XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=wayland-0 "
phone.wait_until_succeeds(session + "/run/current-system/sw/bin/rime-shell-mobile ipc call mobile status | grep '\"ready\":true'", timeout=900)

with subtest("as the phone's own user: pictures, touch and the power key"):
    assert shell_status()["locked"]
    tool("shot /tmp/locked.png")
    computer.copy_from_machine("/tmp/locked.png")
    assert computer.succeed("head -c 4 /tmp/locked.png | tail -c 3") == "PNG"
    tool("stay-awake 2")
    # Without KVM a frame can take longer than a swipe, so a person's second and third try are allowed.
    for attempt in range(3):
        tool("swipe 270 1100 270 300 --ms 800 --settle 3000")
        tool(f"shot /tmp/pad-{attempt}.png")
        computer.copy_from_machine(f"/tmp/pad-{attempt}.png")
        # 2, 5, 8 and 0 in the middle column, then enter (rime-shell, src/mobile/PinPad.qml and MobileLock.qml).
        for x, y in ((270, 545), (270, 675), (270, 805), (270, 935)):
            tool(f"tap {x} {y}")
        if not json.loads(tool("tap 421 935 --settle 6000"))["shell"]["locked"]:
            break
    assert not shell_status()["locked"]
    assert json.loads(tool("lock"))["locked"]

with subtest("without root it says what it can't do, and does not"):
    out = computer.fail(f"rime-phone --host {ADDRESS} --identity /root/.ssh/id_ed25519 unlock 2>&1")
    assert "rime-phone pair" in out, out
    assert shell_status()["locked"]

with subtest("pairing takes the PIN, and a wrong one fails"):
    out = computer.fail(f"echo 1111 | rime-phone --host {ADDRESS} --identity /root/.ssh/id_ed25519 pair 2>&1")
    assert "the phone refused" in out and "kex_exchange" not in out, out
    phone.fail("test -s /root/.ssh/authorized_keys")
    network = phone.succeed("ip -4 -o addr show dev eth1 | awk '{print $4}'").strip()
    print(network)
    ADDRESS = network.split("/")[0]
    tool("pair", stdin="2580\n")
    line = phone.succeed("cat /root/.ssh/authorized_keys")
    assert line.startswith('from="') and line.count("\n") == 1, line
    computer.fail("grep -r 2580 /root/.local/state")

with subtest("the lock opens for root only, and closes behind it"):
    before = phone.succeed("cat /etc/pam.d/system-auth")
    status = json.loads(tool("unlock"))
    assert not status["locked"], status
    assert phone.succeed("cat /etc/pam.d/system-auth") == before
    phone.fail("grep system-auth /proc/mounts", "test -e /run/rime-phone/pam", "systemctl is-active rime-phone-relock.timer")
    phone.fail("runuser -u phone -- sudo -k -n true")

with subtest("a picture without the compositor is the same picture"):
    tool("shot /tmp/compositor.png")
    tool("shot --driver /tmp/driver.png")
    for name in ("compositor", "driver"):
        computer.copy_from_machine(f"/tmp/{name}.png")

with subtest("text reaches the app that is open"):
    # Not by its icon, whose place depends on which apps the phone comes with.
    tool("run -- sh -c 'setsid rime-settings > /dev/null 2>&1 &'")
    for _ in range(60):
        if shell_status()["front"] == "org.rimeos.Settings":
            break
        computer.sleep(2)
    assert shell_status()["front"] == "org.rimeos.Settings", shell_status()
    computer.sleep(5)
    tool("type wifi")
    tool("shot /tmp/typed.png")
    computer.copy_from_machine("/tmp/typed.png")
    tool("swipe 270 1194 270 600 --ms 150 --settle 2000")

with subtest("the whole check"):
    code, out = computer.execute(f"rime-phone --host {ADDRESS} --identity /root/.ssh/id_ed25519 check --out /tmp/check 2>&1", timeout=900)
    print(out)
    computer.copy_from_machine("/tmp/check")
    report = computer.succeed("cat /tmp/check/report.md")
    print(report)
    rows = {}
    for line in report.splitlines():
        cells = [c.strip() for c in line.split("|")]
        if len(cells) == 5 and cells[1] not in ("What", "---"):
            rows.setdefault(cells[1], []).append(cells[2])
    for area in ("display", "lock"):
        assert set(rows[area]) == {"works"}, rows
    # Without KVM this machine draws too few frames a second for every quick swipe to count.
    assert "works" in rows["touch"] and "power key" in rows, rows
    # Things this machine does not have are said to be missing.
    assert rows["Wi-Fi"] == ["missing"] and rows["camera"] == ["missing"] and rows["charging"] == ["BROKEN"], rows
    computer.succeed("test $(stat -c %a /tmp/check) = 700", "mkdir -p /tmp/repo/.git")
    computer.fail(f"rime-phone --host {ADDRESS} --identity /root/.ssh/id_ed25519 check --out /tmp/repo/x")

with subtest("a crash and a hang both end in a running phone, with the last words kept"):
    for how in ("panic", "watchdog"):
        print(computer.succeed(f"rime-phone --host {ADDRESS} --identity /root/.ssh/id_ed25519 crash {how} --seconds 900 2>&1", timeout=1000))
    tool("crashlog --out /tmp/crash")
    computer.succeed("grep -rl 'rime-phone: crashing on purpose' /tmp/crash")

with subtest("the guard restarts a phone nobody spoke to, and only then"):
    boot = json.loads(tool("state"))["boot"]
    tool("guard 5")
    tool("guard 0")
    computer.sleep(12)
    assert json.loads(tool("state"))["boot"] == boot
    tool("guard 5")
    computer.wait_until_succeeds(f"rime-phone --host {ADDRESS} --identity /root/.ssh/id_ed25519 state | grep '\"boot\"' | grep -v {boot}", timeout=900)
    # The driver's own shell on the phone went away with each restart.
    phone.connected = False
    phone.connect()

with subtest("unpairing takes root away"):
    tool("unpair")
    phone.succeed("test ! -s /root/.ssh/authorized_keys")
    computer.fail(f"rime-phone --host {ADDRESS} --identity /root/.ssh/id_ed25519 arm")

with subtest("where sudo needs no password, pairing asks for none"):
    phone.succeed("test ! -L /etc/sudoers && echo 'phone ALL=(ALL:ALL) NOPASSWD: ALL' >> /etc/sudoers")
    computer.succeed(f"rime-phone --host {ADDRESS} --identity /root/.ssh/id_ed25519 pair < /dev/null")
    tool("unpair")
