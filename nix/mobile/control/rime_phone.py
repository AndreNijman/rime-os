#!/usr/bin/env python3
"""Drive and test a Rime phone from the computer it is plugged in to. docs/mobile/control.md.

It logs in over ssh on the USB cable and sends agent.py along, so the phone needs nothing installed. Everything here
works for the phone's own user except what says "needs root"; `rime-phone pair` sets root up once.
"""
import argparse
import base64
import datetime
import glob
import hashlib
import ipaddress
import json
import os
import pathlib
import re
import select
import shutil
import socket
import statistics
import subprocess
import sys
import termios
import time
import tty

AGENT = pathlib.Path(__file__).with_name("agent.py")
SYS = os.environ.get("RIME_PHONE_SYS", "/sys")
PRODUCT = "lynx"
RIME_USB = ("1d6b", "0104")
FASTBOOT_USB = ("18d1", "4ee0")
KEY_COMMENT = "rime-phone"
# What a change of kernel for a test may write. Slot A, the radio's partitions and devinfo are not this program's.
SLOT_B = {name: f"{name}_b" for name in ("boot", "init_boot", "vendor_boot", "vendor_kernel_boot", "dtbo")}


class Failed(Exception):
    pass


def say(text):
    print(text, file=sys.stderr, flush=True)


# --- The cable ---
def usb_devices():
    found = []
    for path in glob.glob(SYS + "/bus/usb/devices/*"):
        try:
            values = [pathlib.Path(path, name).read_text(encoding="utf-8").strip() for name in ("idVendor", "idProduct")]
        except OSError:
            continue
        found.append((path, tuple(values)))
    return found


def cable():
    """fastboot, rime (Rime, or its rescue), other (a Google device that is neither), or nothing."""
    ids = [ids for _, ids in usb_devices()]
    if FASTBOOT_USB in ids:
        return "fastboot"
    if RIME_USB in ids:
        return "rime"
    return "other" if any(vendor == "18d1" for vendor, _ in ids) else "nothing"


def under_phone(pattern):
    return [hit for path, ids in usb_devices() if ids == RIME_USB for hit in glob.glob(path + pattern)]


def ensure_address(host):
    """This computer's own address on the cable. Its network interface is new after every restart of the phone and has
    none, so each login looks first. Says what is wrong, or None."""
    try:
        phone = ipaddress.ip_address(host)
    except ValueError:
        return None  # a name, so not the cable's fixed address
    interfaces = [os.path.basename(path) for path in under_phone("/*/net/*")]
    if phone.version != 4 or len(interfaces) != 1:
        return None
    interface, network = interfaces[0], ipaddress.ip_network(f"{host}/24", strict=False)
    asked = subprocess.run(["ip", "-j", "-4", "addr", "show", "dev", interface], capture_output=True, text=True, check=False, timeout=10)
    if asked.returncode:
        return f"{interface} went away"
    shown = [a for link in json.loads(asked.stdout or "[]") for a in link.get("addr_info", [])]
    if any(ipaddress.ip_address(a["local"]) in network for a in shown if "local" in a):
        return None
    mine = next(a for a in network.hosts() if a.packed[-1] >= 2 and a != phone)
    root = [] if os.geteuid() == 0 else ["sudo", "-n"]
    # NetworkManager would ask the phone for an address, get none, and take ours away again.
    for command, needed in ((["nmcli", "device", "set", interface, "managed", "no"], False),
                            (["ip", "link", "set", interface, "up"], True),
                            (["ip", "addr", "replace", f"{mine}/24", "dev", interface], True)):
        try:
            # In full, as sudo may look somewhere else.
            done = subprocess.run([*root, shutil.which(command[0]) or command[0], *command[1:]], stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False, timeout=15)
            error = done.stderr.strip() if done.returncode else ""
        except (OSError, subprocess.TimeoutExpired) as failure:
            error = str(failure)
        if error and needed:
            return f"this computer has no address on the cable, and `{' '.join(command)}` failed: {error}"
    say(f"gave {interface} the address {mine}")
    return None


class Link:
    """One ssh login with the agent at the other end."""

    def __init__(self, options, user):
        self.user = user
        self.number = 0
        code = AGENT.read_bytes()
        loader = f"import sys;exec(compile(sys.stdin.buffer.read({len(code)}),'rime-phone','exec'))"
        self.errors = open(options.state / "ssh.log", "w+", encoding="utf-8", errors="replace")  # noqa: SIM115
        self.process = subprocess.Popen(
            [*ssh(options, user), f'PATH=/run/current-system/sw/bin:$PATH exec python3 -I -u -c "{loader}"'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.errors)
        try:
            self.process.stdin.write(code)
            self.hello = self("hello", wait=20)
        except (Failed, OSError) as error:
            self.close()
            self.errors.seek(0)
            if "host key" in self.errors.read().lower():
                raise Failed("the phone's own key has changed. That is right after a new root image, or when its rescue "
                             "answers instead of Rime. If one of those is so, run `rime-phone forget`") from error
            self.errors.seek(0)
            raise Failed(self.errors.read().strip()[-400:] or str(error)) from error

    def __call__(self, what, wait=90, **arguments):
        try:
            self.number += 1
            self.process.stdin.write(json.dumps({"do": what, "id": self.number, **arguments}).encode() + b"\n")
            self.process.stdin.flush()
        except OSError as error:
            raise Failed("the link to the phone is gone") from error
        end = time.monotonic() + wait
        answer = {}
        while answer.get("id") != self.number:  # an answer that came too late belongs to an earlier question
            ready, _, _ = select.select([self.process.stdout], [], [], max(0, end - time.monotonic()))
            if not ready:
                raise Failed(f"the phone gave no answer to '{what}' in {wait} s")
            line = self.process.stdout.readline()
            if not line:
                raise Failed("the link to the phone is gone")
            answer = json.loads(line)
        if "error" in answer:
            raise Failed(answer["error"])
        return answer["ok"]

    def close(self):
        try:
            self.process.stdin.close()
            self.process.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            self.process.kill()
            self.process.wait()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def ssh(options, user):
    command = ["ssh", "-T", "-p", str(options.port), "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
               "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3", "-o", "StrictHostKeyChecking=accept-new",
               "-o", f"UserKnownHostsFile={options.state / 'known_hosts'}", "-o", "LogLevel=ERROR"]
    if options.identity:
        command += ["-i", options.identity, "-o", "IdentitiesOnly=yes"]
    return [*command, f"{user}@{options.host}"]


def connect(options, root=False):
    """As root where that is set up, or as the phone's user. A refusal of root is remembered: sshd shuts out a computer
    that is refused a few times in a row (PerSourcePenalties)."""
    problem = ensure_address(options.host)
    why = [problem] if problem else []
    login = hashlib.sha256(f"{options.host} {options.port} {options.identity}".encode()).hexdigest()[:16]
    no_root = options.state / f"no-root-{login}"
    for user in ("root", options.user) if root or not (options.as_user or no_root.exists()) else (options.user,):
        try:
            link = Link(options, user)
        except Failed as error:
            why.append(f"{user}: {error}")
            if user == "root" and "Permission denied" in str(error):
                no_root.touch()
            continue
        if user == "root":
            no_root.unlink(missing_ok=True)
        if root and user != "root":
            link.close()
            raise Failed("this needs root on the phone. Run `rime-phone pair` once. " + "; ".join(why))
        return link
    raise Failed(f"no login on {options.host} ({'; '.join(why)}). The cable shows: {cable()}")


def wait_for(options, seconds, not_boot=None):
    end = time.monotonic() + seconds
    error = None
    while time.monotonic() < end:
        try:
            link = connect(options)
        except Failed as failure:
            error = failure
            time.sleep(3)
            continue
        if link.hello["boot"] != not_boot:
            return link
        link.close()
        time.sleep(3)
    raise Failed(f"Rime was not back after {seconds} s: {error or 'it never restarted'}")


# --- fastboot ---
def fastboot(*arguments, timeout=60):
    try:
        done = subprocess.run(["fastboot", *arguments], capture_output=True, text=True, check=False, timeout=timeout)
    except FileNotFoundError as error:
        raise Failed("there is no fastboot on this computer") from error
    except subprocess.TimeoutExpired as error:
        raise Failed(f"fastboot {arguments[-1]} took longer than {timeout} s") from error
    if done.returncode:
        raise Failed(f"fastboot {' '.join(arguments)}: {done.stderr.strip()[-300:]}")
    return done.stdout + done.stderr


def fastboot_phone(seconds=0):
    """The serial number of the one 7a in fastboot. Any doubt about which phone this is ends it."""
    end = time.monotonic() + seconds
    while True:
        rows = [line.split() for line in fastboot("devices").splitlines() if "fastboot" in line.split()[1:]]
        if rows or time.monotonic() > end:
            break
        time.sleep(1)
    if len(rows) != 1:
        raise Failed("no phone in fastboot" if not rows else "more than one phone in fastboot; unplug the others")
    serial = rows[0][0]
    product = re.search(r"^product:\s*(\S+)", fastboot("-s", serial, "getvar", "product"), re.M)
    if not product or product[1] != PRODUCT:
        raise Failed(f"the phone in fastboot is a {product[1] if product else '?'}, not a {PRODUCT}. Nothing was done")
    return serial


def leave_fastboot(serial):
    """Choosing the slot again gives it its three starts back."""
    fastboot("-s", serial, "--set-active=b")
    fastboot("-s", serial, "reboot")


def rescue_shell(command):
    """Say one line to the root shell that Rime's rescue has on the USB serial port."""
    ports = under_phone("/*/tty/ttyACM*")
    if not ports:
        raise Failed("the phone has no serial port on the cable")
    port = "/dev/" + os.path.basename(ports[0])
    try:
        fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError as error:
        raise Failed(f"cannot open {port}: {error.strerror}") from error
    try:
        tty.setraw(fd)
        termios.tcflush(fd, termios.TCIOFLUSH)

        def ask(line, seconds):
            os.write(fd, line.encode() + b"\n")
            heard, end = b"", time.monotonic() + seconds
            while time.monotonic() < end:
                if select.select([fd], [], [], 0.2)[0]:
                    heard += os.read(fd, 4096)
            return heard.decode(errors="replace")

        # The answer isn't in the question, or a login prompt's echo would pass for a shell.
        if "in-7-rescue" not in ask('echo "in-$((3+4))-rescue"', 2):
            raise Failed(f"{port} is not a rescue shell")
        return ask(command, 3)
    finally:
        os.close(fd)


def to_fastboot(options):
    now = cable()
    if now != "fastboot":
        try:
            with connect(options, root=True) as link:
                link("restart", to="bootloader")
        except Failed as failure:
            if now != "rime":
                raise
            say(f"Rime does not answer ({failure}); trying its rescue")
            rescue_shell("reboot-to bootloader")
    return fastboot_phone(90)


# --- What a person or a script asks for ---
def points(numbers):
    return [int(n) for n in numbers]


def cmd_state(options):
    state = {"cable": cable()}
    if state["cable"] != "fastboot":
        try:
            with connect(options) as link:
                state.update(link.hello)
                try:
                    state["shell"] = link("status")
                except Failed as error:
                    state["shell"] = str(error)
        except Failed as error:
            state["rime"] = str(error)
    print(json.dumps(state, indent=2))


def cmd_pair(options):
    """Lets this computer's key in as root, over the cable's network only. Where sudo wants the phone's PIN it is asked
    for once and handed over; it is not kept anywhere."""
    keys = [options.key] if options.key else sorted(glob.glob(os.path.expanduser("~/.ssh/id_*.pub")))
    if len(keys) != 1:
        raise Failed("say which public key with --key (the one that opens the phone)")
    try:
        key = pathlib.Path(keys[0]).read_text(encoding="utf-8").split()
    except OSError as error:
        raise Failed(f"cannot read {keys[0]}: {error.strerror}") from error
    if len(key) < 2 or not re.fullmatch(r"(ssh|ecdsa|sk)-[\w@.-]+", key[0]) or not re.fullmatch(r"[A-Za-z0-9+/=]+", key[1]):
        raise Failed(f"{keys[0]} is not a public key")
    try:
        network = ipaddress.ip_network(socket.gethostbyname(options.host) + "/24", strict=False)
    except OSError as error:
        raise Failed(f"{options.host} has no address: {error.strerror}") from error
    line = f'from="{network}",restrict,pty {key[0]} {key[1]} {KEY_COMMENT}'
    change_root_keys(options, f"printf '%s\\n' '{line}' >> /root/.ssh/authorized_keys")
    with connect(options, root=True) as link:
        say(f"paired: {link.hello['kernel']} answers as root")


def cmd_forget(options):
    (options.state / "known_hosts").unlink(missing_ok=True)
    say("the next phone that answers is taken as the phone")


def cmd_unpair(options):
    change_root_keys(options, "true")
    say("this computer's root key is off the phone")


def change_root_keys(options, then):
    # The file is replaced in one step, and a key somebody else put there stays.
    ensure_address(options.host)
    script = ("set -e; umask 077; mkdir -p /root/.ssh; f=/root/.ssh/authorized_keys; touch $f; "
              f"{{ grep -v ' {KEY_COMMENT}$' $f || test $? = 1; }} > $f.new; mv $f.new $f; {then}")
    try:
        link = Link(options, "root")
        link.close()
        command, pin = [*ssh(options, "root"), script], ""
    except Failed:
        # Rime's administrators need no password for sudo, unless rime.security.passwordlessSudo is off.
        free = subprocess.run([*ssh(options, options.user), "sudo -k -n true"], stdin=subprocess.DEVNULL,
                              capture_output=True, check=False, timeout=30).returncode == 0
        if free:
            pin = ""
        elif sys.stdin.isatty():
            import getpass
            pin = getpass.getpass("The phone's PIN: ")
        else:
            pin = sys.stdin.readline().rstrip("\n")
        quoted = script.replace("'", "'\\''")
        command = [*ssh(options, options.user), f"sudo -S -k -p '' sh -c '{quoted}'"]
    done = subprocess.run(command, input=pin + "\n", capture_output=True, text=True, check=False, timeout=60)
    if done.returncode:
        raise Failed("the phone refused: " + done.stderr.strip()[-300:])


def save_shot(link, path, **more):
    shot = link("shot", **more)
    data = base64.b64decode(shot["png"])
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return shot["by"]


def cmd_shot(options):
    with connect(options) as link:
        if not options.driver and not options.no_wake:
            link("wake")
        say(f"{options.file}, from {save_shot(link, options.file, driver=options.driver)}")


def cmd_gesture(options):
    n = getattr(options, "numbers", None)
    if options.command == "tap":
        fingers = [[[0, n[0], n[1]], [options.ms or 60, n[0], n[1]]]]
    elif options.command == "swipe":
        ms = options.ms or 200
        fingers = [[[0, n[0], n[1]], [ms, n[2], n[3]]]]
        if options.hold:
            fingers[0].append([ms + options.hold, n[2], n[3]])
    elif options.command == "pinch":
        x, y, start, end = n
        fingers = [[[0, x + side * start // 2, y], [options.ms or 400, x + side * end // 2, y]] for side in (-1, 1)]
    else:
        fingers = json.load(sys.stdin)
    with connect(options) as link:
        link("wake")
        seen = link("gesture", fingers=fingers, frames=options.frames, settle=options.settle)
        print(json.dumps({"shell": link("status"), **({"frames": frame_summary(seen)} if options.frames else {})}))


def cmd_key(options):
    with connect(options) as link:
        link("key", name=options.name, hold=options.ms)


def cmd_type(options):
    with connect(options, root=True) as link:
        link("wake")
        link("type", text=options.text)


def cmd_simple(options):
    with connect(options, root=options.command == "unlock") as link:
        print(json.dumps(link(options.command)))


def cmd_stay_awake(options):
    with connect(options) as link:
        link("wake")
        link("stay_awake")
        say("awake until this program ends")
        try:
            time.sleep(options.seconds or 10 ** 8)
        except KeyboardInterrupt:
            pass


def cmd_run(options):
    with connect(options, root=options.root) as link:
        done = link("run", command=options.words, root=options.root, timeout=options.seconds, wait=options.seconds + 30)
        sys.stdout.write(done["out"])
        sys.stderr.write(done["err"])
        return done["code"]


def cmd_restart(options):
    """Through fastboot, so that slot B has its three starts back every time."""
    started = time.monotonic()
    if options.plain:
        with connect(options, root=True) as link:
            boot = link.hello["boot"]
            link("restart")
        wait_for(options, options.seconds, boot).close()
    else:
        serial = to_fastboot(options)
        if options.command == "fastboot":
            say(f"{serial} is in fastboot; `rime-phone restart` starts Rime again")
            return
        leave_fastboot(serial)
        wait_for(options, options.seconds).close()
    say(f"Rime is back after {time.monotonic() - started:.0f} s")


def cmd_flash_boot(options):
    """Slot B's boot images from a finished set, to try a kernel or go into the rescue and back."""
    folder = pathlib.Path(options.set)
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    rescue = manifest.get("format") == "rime-mobile-rescue"
    images = []
    for image in manifest["images"]:
        name = image["file"].removesuffix(".img")
        if name == "rootfs":
            continue
        if SLOT_B.get(name) != image["partition"]:
            raise Failed(f"{image['file']} is for {image['partition']}, and this writes slot B's boot partitions only")
        with open(folder / image["file"], "rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != image["sha256"]:
                raise Failed(f"{image['file']} is damaged")
        images.append((image["partition"], folder / image["file"]))
    if {partition for partition, _ in images} != set(SLOT_B.values()):
        raise Failed("this set does not have all five of slot B's boot images")
    serial = to_fastboot(options)
    for partition, path in images:
        say(f"writing {partition}")
        fastboot("-s", serial, "flash", partition, str(path), timeout=180)
    leave_fastboot(serial)
    if rescue:
        end = time.monotonic() + options.seconds
        while time.monotonic() < end:
            try:
                rescue_shell("true")
                say("in the rescue")
                return
            except Failed:
                time.sleep(2)
        raise Failed("the rescue did not come up")
    wait_for(options, options.seconds).close()
    say("Rime is back")


def cmd_arm(options):
    with connect(options, root=True) as link:
        print(json.dumps(link("arm", on=not options.off), indent=2))


def kernel_logs(files):
    """Which of a crashlog's files are a kernel's log of a crash. A console record can hold the bootloader's log alone."""
    return sorted(name for name, data in files.items() if "pstore" in name and (
        os.path.basename(name).startswith("dmesg")
        or re.search(rb"Linux version |Kernel panic|rime-phone: crashing on purpose", base64.b64decode(data))))


def was_reset(reason):
    """Whether the chip reset itself. On the 7a a restart asked for is "reboot", and both a hang and a panic were
    "reboot,uvlo,pmic,if" (2026-12-28), which a battery that gave way might be too."""
    return bool({"uvlo", "watchdog", "kernel_panic"} & set((reason or "").split(",")))


def cmd_crash(options):
    """Costs one of slot B's starts, so give them back afterwards with `rime-phone restart`."""
    with connect(options, root=True) as link:
        boot = link.hello["boot"]
        if options.how == "panic":
            armed = link("arm")
            if armed["problems"]:
                say("; ".join(armed["problems"]))
        old = set(link("crashlog")["files"].values())
        answer = link("crash", how=options.how)
        say(f"crashing it: {options.how} {answer or ''}")
    started = time.monotonic()
    with wait_for(options, options.seconds, boot) as link:
        say(f"it came back by itself after {time.monotonic() - started:.0f} s")
        say(f"the bootloader's reason: {link.hello['boot_reason'] or 'not given'}")
        new = {name: data for name, data in link("crashlog")["files"].items() if "pstore" in name and data not in old}
    kept = kernel_logs(new)
    say(f"last words kept: {', '.join(kept) or 'no kernel log'}")
    if set(new) - set(kept):
        say(f"kept without a kernel log in it: {', '.join(sorted(set(new) - set(kept)))}")
    # A hang has nothing to say unless the kernel keeps its console too.
    return 0 if kept or options.how == "watchdog" else 1


def cmd_guard(options):
    with connect(options, root=True) as link:
        link("guard", seconds=options.seconds)
    say(f"the phone restarts in {options.seconds} s unless you run `rime-phone guard 0`" if options.seconds else "guard off")


def private_folder(path):
    """Pictures and logs of a phone are private: never where a git add would pick them up."""
    path = pathlib.Path(path).expanduser().resolve()
    if any((parent / ".git").exists() for parent in (path, *path.parents)):
        raise Failed(f"{path} is inside a git repository; choose another place")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)
    return path


def stamp():
    return datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S")


def cmd_crashlog(options):
    folder = private_folder(options.out or f"~/rime-phone/crash-{stamp()}")
    with connect(options, root=True) as link:
        files = link("crashlog")["files"]
    for name, data in files.items():
        (folder / name.replace("/", "-")).write_bytes(base64.b64decode(data))
    say(f"{len(files)} files in {folder}")


# --- The check ---
def charge_result(ma):
    if ma >= 25:
        return "works", ""
    if ma > -75:
        return "even", "the battery holds its level and hardly fills: "
    return "BROKEN", "the battery empties on the cable: "


def frame_summary(seen):
    """Frames while something moved: a gap of 150 ms or more is the screen standing still, not a slow frame."""
    times, rate = seen["times"], seen["rate"] or 60
    gaps = [b - a for a, b in zip(times, times[1:]) if b - a < 150]
    if len(gaps) < 5:
        return {"frames": len(times), "refresh": rate, "note": "too few to judge"}
    due = 1000 / rate
    return {
        "frames": len(times), "refresh": rate, "per_second": round(1000 / statistics.mean(gaps), 1),
        "median_ms": round(statistics.median(gaps), 1), "slowest_5_percent_ms": round(sorted(gaps)[int(len(gaps) * 0.95)], 1),
        "worst_ms": round(max(gaps), 1), "late_percent": round(100 * sum(g > due * 1.5 for g in gaps) / len(gaps)),
    }


class Check:
    def __init__(self, options, link, folder):
        self.options, self.link, self.folder, self.rows, self.pictures, self.frames = options, link, folder, [], [], []
        self.size = (1080, 2400)

    def row(self, area, result, text):
        self.rows.append((area, result, text))
        say(f"  {result:9} {area}: {text}")

    def picture(self, name):
        by = save_shot(self.link, self.folder / f"{name}.png")
        self.pictures.append(name)
        return by

    def at(self, x, y):
        return [round(x * (self.size[0] - 1)), round(y * (self.size[1] - 1))]

    def swipe(self, start, end, ms, frames=False, settle=900):
        fingers = [[[0, *self.at(*start)], [ms, *self.at(*end)]]]
        return self.link("gesture", fingers=fingers, frames=frames, settle=settle)

    def reached(self, test, seconds=4):
        end = time.monotonic() + seconds
        while not test(self.link("status")):
            if time.monotonic() > end:
                return False
            time.sleep(0.2)
        return True

    def attempt(self, area, step):
        try:
            step()
        except (Failed, KeyError, TypeError, ValueError) as error:
            self.row(area, "BROKEN", str(error))

    def display(self):
        self.link("wake")
        self.link("stay_awake")
        facts = self.facts = self.link("facts")
        if not facts["screen"]:
            raise Failed("no display controller is showing anything")
        self.size = facts["screen"]["width"], facts["screen"]["height"]
        by = self.picture("as-found")
        self.row("display", "works", "{width}x{height} at {rate} Hz, picture from ".format(**facts["screen"]) + by)
        light = [b for b in facts["backlight"] if b["max_brightness"]]
        self.row("brightness", *(("works", "a control is there; the light itself wasn't measured") if light else
                                 ("missing", "no brightness control")))
        soft = facts["software_drawn"] or not facts["render_nodes"]
        self.row("GPU", "missing" if soft else "works", "the processor draws everything" if soft else "it draws the screen")

    def lock(self):
        """Refuses a wrong PIN, and the power key turns the screen off and on."""
        self.link("lock")
        self.picture("locked")
        if not self.link.hello["root"]:
            self.row("lock", "skipped", "a wrong PIN and unlocking need root; see rime-phone pair")
            return
        self.link("type", text="0000000000000000\n")
        time.sleep(4)
        if not self.link("status")["locked"]:
            self.row("lock", "BROKEN", "a wrong PIN opened it")
            return
        self.link("key", name="power")
        time.sleep(1.5)
        off = self.link("status")["screen"]
        self.link("wake")
        self.link("unlock")
        self.row("lock", "works", "locks, refuses a wrong PIN, and opens")
        self.row("power key", "works" if off == "off" else "BROKEN", f"pressed while locked, the screen was {off}")

    def touch(self):
        if self.link("status")["locked"]:
            self.row("touch", "skipped", "the phone is locked, and opening it needs root")
            return
        moves = [
            ("up from home: every app", "apps", (0.5, 0.54), (0.5, 0.25), 180, lambda s: s["drawer"] == 1),
            ("down: home again", None, (0.5, 0.3), (0.5, 0.8), 700, lambda s: s["drawer"] == 0),
            ("down from home: the shade", "shade", (0.5, 0.375), (0.5, 0.71), 200, lambda s: s["shade"] == 1),
            ("up from the lower edge: home", "home", (0.5, 0.995), (0.5, 0.55), 150,
             lambda s: s["shade"] == 0 and s["view"] == "home"),
        ]
        self.swipe((0.5, 0.995), (0.5, 0.55), 120)
        for what, picture, start, end, ms, test in moves:
            for tries in range(2):
                seen = self.swipe(start, end, ms, frames=True)
                works = self.reached(test)
                if works:
                    break
            self.frames.append((what, frame_summary(seen)))
            if not works:
                self.row("touch", "BROKEN", f"{what}. The shell says {json.dumps(self.link('status'))}")
                self.swipe((0.5, 0.995), (0.5, 0.55), 120)  # so that the next one starts from home
                continue
            self.row("touch", "slow" if tries else "works", what + (", only at the second try" if tries else ""))
            if picture:
                self.picture(picture)

    def hardware(self):
        facts = self.facts
        wanted = [
            ("Wi-Fi", facts["wireless"], "interface"), ("Bluetooth", facts["bluetooth"], "controller"),
            ("sound", facts["sound_cards"], "card"), ("vibration", facts["vibration"], "motor"),
            ("sensors", [s["name"] for s in facts["sensors"]], "sensor"),
            ("camera", [c["name"] for c in facts["cameras"]], "camera"),
        ]
        for area, found, noun in wanted:
            if found:
                self.row(area, "present", f"{', '.join(map(str, found))}; not tried")
            else:
                self.row(area, "missing", f"no {noun}")
        if facts["wireless"]:
            seen = self.link("run", command=["nmcli", "-t", "-f", "BSSID", "device", "wifi", "list", "--rescan", "yes"], timeout=40)
            count = len(seen["out"].split())
            self.rows.remove(next(r for r in self.rows if r[0] == "Wi-Fi"))
            self.row("Wi-Fi", "works" if count else "BROKEN", f"hears {count} access points; joining one wasn't tried")
        if facts["bluetooth"] and not facts["bluetooth_powered"]:
            self.rows.remove(next(r for r in self.rows if r[0] == "Bluetooth"))
            self.row("Bluetooth", "BROKEN", "a controller is there, and it does not switch on")

    def charging(self):
        batteries, chargers = [], []
        for _ in range(5):
            power = self.link("facts")["power"]
            batteries += [p for p in power if p["type"] == "Battery" and (p["current_avg"] or p["current_now"])]
            chargers = [p["name"] for p in power if p["type"] != "Battery" and p["online"] == "1"]
            time.sleep(2)
        if not batteries:
            raise Failed("no battery gauge")
        # The gauge's own average where it has one: the current of a moment swings by more than a slow cable gives.
        ma = statistics.mean(int(b["current_avg"] or b["current_now"]) for b in batteries) / 1000
        result, text = charge_result(ma)
        by = ", ".join(chargers) or "no charger"
        self.row("charging", result, f"{text}{ma:+.0f} mA at {batteries[-1]['capacity']} %, screen on, {by} online")

    def sleep(self):
        """On the cable, so this proves only that the phone sleeps and comes back. rime-power measures the current."""
        count = ["cat", "/sys/power/suspend_stats/success"]
        before, boot = self.link("run", command=count)["out"].strip(), self.link.hello["boot"]
        # By a unit of its own, two seconds from now: the link goes down with the phone.
        asked = self.link("run", root=True, command=["systemd-run", "--collect", "--on-active=2", "--timer-property=AccuracySec=1",
                                                     "/run/current-system/sw/bin/rtcwake", "-m", "mem", "-s", "20"])
        if asked["code"]:
            raise Failed(asked["err"].strip())
        self.link.close()
        time.sleep(26)
        self.link = wait_for(self.options, 120)
        if self.link.hello["boot"] != boot:
            raise Failed("it restarted instead of waking up")
        if self.link("run", command=count)["out"].strip() == before:
            raise Failed("it did not sleep; the kernel's log says why")
        self.row("sleep", "works", "slept about 20 s and came back; the current in sleep needs the cable out")

    def recovery(self):
        facts = self.link("facts")
        armed = facts["panic"] != "0" and facts["watchdog"].get("RuntimeWatchdogUSec", "0") != "0"
        self.row("recovery", "works" if armed else "off", "restarts itself after a hang or a panic" if armed else
                 "a hang or a panic would leave it hanging; run rime-phone arm")
        failed = [line.split()[0] for line in facts["failed_units"]]
        self.row("services", "BROKEN" if failed else "works", "failed: " + ", ".join(failed) if failed else "none failed")
        if was_reset(facts["boot_reason"]):
            self.row("last start", "seen", f"the chip reset the phone after a hang, a crash or low power ({facts['boot_reason']})")
        if facts["last_crash"]:
            self.row("crashes", "seen", f"{len(facts['last_crash'])} kept on the phone; read them with rime-phone crashlog")
        (self.folder / "kernel-errors.txt").write_text("\n".join(facts["kernel_errors"]) + "\n", encoding="utf-8")
        (self.folder / "facts.json").write_text(json.dumps(facts, indent=2) + "\n", encoding="utf-8")
        self.row("kernel", "seen" if facts["kernel_errors"] else "works", f"{len(facts['kernel_errors'])} error lines, in kernel-errors.txt")

    def report(self):
        facts = getattr(self, "facts", self.link.hello)
        lines = [f"# Phone check, {datetime.datetime.now():%Y-%m-%d %H:%M}", "",
                 f"Kernel {facts['kernel']}, system `{facts['system']}`, up {facts['uptime'] / 60:.0f} min.", "",
                 "| What | Result | Seen |", "| --- | --- | --- |"]
        lines += [f"| {a} | {r} | {t.replace('|', '/')} |" for a, r, t in self.rows]
        if self.frames:
            lines += ["", "## Frames", "", "| Movement | Shown per second | Refresh | Median | Slowest 5% | Worst | Late |",
                      "| --- | --- | --- | --- | --- | --- | --- |"]
            for what, f in self.frames:
                if "note" in f:
                    lines.append(f"| {what} | {f['frames']} frames, {f['note']} | {f['refresh']} Hz | | | | |")
                else:
                    lines.append(f"| {what} | {f['per_second']} | {f['refresh']} Hz | {f['median_ms']} ms | "
                                 f"{f['slowest_5_percent_ms']} ms | {f['worst_ms']} ms | {f['late_percent']}% |")
        lines += ["", "## Pictures", "", *[f"![{name}]({name}.png)" for name in self.pictures], ""]
        (self.folder / "report.md").write_text("\n".join(lines), encoding="utf-8")


def cmd_check(options):
    folder = private_folder(options.out or f"~/rime-phone/check-{stamp()}")
    check = Check(options, connect(options), folder)
    steps = ["display", "lock", "touch", "hardware", "charging", *(["sleep"] if options.sleep else []), "recovery"]
    try:
        for step in steps:
            check.attempt(step, getattr(check, step))
    finally:
        check.report()
        check.link.close()
    broken = [area for area, result, _ in check.rows if result == "BROKEN"]
    say(f"{folder}/report.md")
    return 1 if broken else 0


def arguments():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default=os.environ.get("RIME_PHONE_HOST", "172.16.42.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("RIME_PHONE_PORT", "22")))
    parser.add_argument("--user", default=os.environ.get("RIME_PHONE_USER", "phone"))
    parser.add_argument("--identity", default=os.environ.get("RIME_PHONE_IDENTITY"), help="the private key that opens the phone")
    parser.add_argument("--as-user", action="store_true", help="don't use root even where it is set up")
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name, run, text):
        command = commands.add_parser(name, help=text, description=text)
        command.set_defaults(run=run)
        return command

    add("state", cmd_state, "what the phone is doing, and how it can be reached")
    pair = add("pair", cmd_pair, "let this computer in as root over the cable; asks for the phone's PIN if its sudo does")
    pair.add_argument("--key", help="public key file")
    add("unpair", cmd_unpair, "take that away again")

    add("forget", cmd_forget, "take the phone's new key after a new root image")

    shot = add("shot", cmd_shot, "a picture of the screen, woken first")
    shot.add_argument("file")
    shot.add_argument("--no-wake", action="store_true")
    shot.add_argument("--driver", action="store_true", help="past the compositor, from the display driver (needs root)")
    for name, count, text in (("tap", 2, "X Y"), ("swipe", 4, "X1 Y1 X2 Y2"), ("pinch", 4, "X Y FROM TO: two fingers that far apart"),
                              ("gesture", 0, "JSON on standard input: for each finger its [ms, x, y] points")):
        command = add(name, cmd_gesture, text + ", in screen pixels" if count else text)
        if count:
            command.add_argument("numbers", nargs=count, type=int, metavar="N")
        command.add_argument("--ms", type=int, help="how long it takes")
        command.add_argument("--hold", type=int, default=0, help="ms to rest before letting go")
        command.add_argument("--frames", action="store_true", help="time the frames it causes")
        command.add_argument("--settle", type=int, default=700, help="ms to keep watching afterwards")
    key = add("key", cmd_key, "press power, volumeup, volumedown, back, enter and others")
    key.add_argument("name")
    key.add_argument("--ms", type=int, default=60)
    add("type", cmd_type, "type text on a keyboard made for it (needs root)").add_argument("text")
    add("wake", cmd_simple, "turn the screen on")
    add("lock", cmd_simple, "lock the phone")
    add("unlock", cmd_simple, "open the lock screen without the PIN (needs root)")
    add("status", cmd_simple, "what the shell shows, as JSON")
    awake = add("stay-awake", cmd_stay_awake, "keep the screen on while this runs")
    awake.add_argument("seconds", type=int, nargs="?")
    run = add("run", cmd_run, "run a program in the phone's session: rime-phone run -- PROGRAM ARGUMENTS")
    run.add_argument("--root", action="store_true")
    run.add_argument("--seconds", type=int, default=60)
    run.add_argument("words", nargs="+")

    for name, text in (("restart", "restart Rime through fastboot, with slot B's three starts renewed (needs root)"),
                       ("fastboot", "restart into fastboot and stay there (needs root)")):
        command = add(name, cmd_restart, text)
        command.add_argument("--seconds", type=int, default=300)
        command.add_argument("--plain", action="store_true", help="without fastboot; spends one of slot B's starts")
    flash = add("flash-boot", cmd_flash_boot, "write slot B's five boot images from a set or a rescue set, and start them")
    flash.add_argument("set")
    flash.add_argument("--seconds", type=int, default=300)
    add("arm", cmd_arm, "until the next start, restart by itself after a panic or a hang (needs root)").add_argument("--off", action="store_true")
    crash = add("crash", cmd_crash, "crash the phone on purpose, and see that it comes back with its last words kept")
    crash.add_argument("how", choices=["panic", "watchdog"])
    crash.add_argument("--seconds", type=int, default=300)
    add("guard", cmd_guard, "restart the phone after SECONDS unless called again with 0 (needs root)").add_argument("seconds", type=int)
    add("crashlog", cmd_crashlog, "fetch what the last crash left (needs root)").add_argument("--out")
    check = add("check", cmd_check, "try everything and write a report with pictures")
    check.add_argument("--out")
    check.add_argument("--sleep", action="store_true", help="also sleep for 20 s, which drops the USB link for a while")
    return parser.parse_args()


def main():
    options = arguments()
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    options.state = pathlib.Path(base, "rime-phone")
    options.state.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not shutil.which("ssh"):
        raise Failed("there is no ssh on this computer")
    return options.run(options) or 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Failed as failure:
        sys.exit(f"rime-phone: {failure}")
