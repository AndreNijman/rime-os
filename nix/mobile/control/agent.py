# The half of rime-phone that runs on the phone. rime_phone.py sends it over ssh and nothing of it stays there, so it
# works on any Rime Mobile that has python3, and an image without it is an image without this way in.
#
# One JSON object a line on standard input, one JSON answer a line on standard output. Standard library only.
#
# Touch and the side keys are written to the phone's own input devices, so they take the kernel's path from there up,
# as a finger's do: evdev, libinput, labwc, the app. Only the panel and its driver are left out.
import base64
import ctypes
import fcntl
import glob
import json
import mmap
import os
import pwd
import re
import shutil
import signal
import struct
import subprocess
import sys
import time
import zlib

UID = 1000
PATH = "/run/wrappers/bin:/run/current-system/sw/bin:/usr/bin:/bin"
os.environ["PATH"] = PATH


class Problem(Exception):
    pass


# --- ioctl numbers, as <asm-generic/ioctl.h> makes them ---
def ioc(direction, kind, number, size):
    return direction << 30 | size << 16 | ord(kind) << 8 | number


def ior(kind, number, size):
    return ioc(2, kind, number, size)


def iowr(kind, number, size):
    return ioc(3, kind, number, size)


# --- Input ---
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
BTN_TOUCH = 0x14A
ABS_X, ABS_Y = 0, 1
MT_SLOT, MT_MAJOR, MT_X, MT_Y, MT_ID, MT_PRESSURE = 0x2F, 0x30, 0x35, 0x36, 0x39, 0x3A
PROP_DIRECT = 1
KEYS = {
    "power": 116, "volumeup": 115, "volumedown": 114, "back": 158, "home": 102, "enter": 28, "escape": 1,
    "backspace": 14, "tab": 15, "up": 103, "down": 108, "left": 105, "right": 106, "delete": 111,
}
SHIFT = 42
ROWS = [(2, "1234567890-="), (16, "qwertyuiop[]"), (30, "asdfghjkl;'`"), (43, "\\zxcvbnm,./")]
SHIFTED = [(2, "!@#$%^&*()_+"), (16, "QWERTYUIOP{}"), (30, "ASDFGHJKL:\"~"), (43, "|ZXCVBNM<>?")]
CHARACTERS = {" ": (57, False), "\n": (28, False), "\t": (15, False)}
for table, shifted in ((ROWS, False), (SHIFTED, True)):
    for first, characters in table:
        CHARACTERS.update({c: (first + i, shifted) for i, c in enumerate(characters)})


def bits(fd, number):
    data = bytearray(96)
    try:
        fcntl.ioctl(fd, ior("E", number, len(data)), data)
    except OSError:
        return set()
    return {i * 8 + b for i, byte in enumerate(data) for b in range(8) if byte >> b & 1}


class Device:
    def __init__(self, path):
        self.path = path
        self.fd = os.open(path, os.O_RDWR | os.O_CLOEXEC)
        name = bytearray(256)
        fcntl.ioctl(self.fd, ior("E", 0x06, len(name)), name)
        self.name = name.split(b"\0")[0].decode(errors="replace")
        self.keys = bits(self.fd, 0x20 + EV_KEY)
        self.axes = bits(self.fd, 0x20 + EV_ABS)
        self.props = bits(self.fd, 0x09)

    def span(self, axis):
        data = bytearray(24)
        fcntl.ioctl(self.fd, ior("E", 0x40 + axis, len(data)), data)
        return struct.unpack("6i", data)[1:3]

    def write(self, events):
        os.write(self.fd, b"".join(struct.pack("llHHi", 0, 0, *e) for e in [*events, (EV_SYN, 0, 0)]))


def devices():
    found, refused = [], []
    for path in sorted(glob.glob("/dev/input/event*"), key=lambda p: int(re.sub(r"\D", "", p))):
        try:
            found.append(Device(path))
        except PermissionError:
            refused.append(path)
        except OSError:
            continue
    return found, refused


class Keyboard:
    """A keyboard that exists while this program runs: for text, and for keys the phone has no button for."""

    def __init__(self):
        try:
            self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_CLOEXEC)
        except OSError as error:
            raise Problem(f"typing needs /dev/uinput, which needs root ({error.strerror}); see rime-phone pair") from error
        fcntl.ioctl(self.fd, ioc(1, "U", 100, 4), EV_KEY)
        for code in {*range(1, 84), *KEYS.values()}:
            fcntl.ioctl(self.fd, ioc(1, "U", 101, 4), code)
        fcntl.ioctl(self.fd, ioc(1, "U", 3, 92), struct.pack("4H80sI", 3, 0x1D6B, 0x0104, 1, b"rime-phone keyboard", 0))
        fcntl.ioctl(self.fd, ioc(0, "U", 1, 0))
        self.wait_for_reader()

    def wait_for_reader(self):
        """Until the compositor reads it: keys pressed before that are lost without a word."""
        name = bytearray(64)
        fcntl.ioctl(self.fd, ioc(2, "U", 44, len(name)), name)
        events = glob.glob("/sys/devices/virtual/input/" + name.split(b"\0")[0].decode() + "/event*")
        node = "/dev/input/" + os.path.basename(events[0])
        end = time.monotonic() + 10
        while time.monotonic() < end:
            for link in glob.glob("/proc/[0-9]*/fd/*"):
                try:
                    if os.readlink(link) == node:
                        time.sleep(0.2)  # opened, and told to the programs on the screen
                        return
                except OSError:
                    continue
            time.sleep(0.1)
        raise Problem("the compositor did not pick up the keyboard made for it")

    write = Device.write


class Input:
    def __init__(self):
        self.found, self.refused = devices()
        self.keyboard = None
        self.next_id = 1000

    def touch(self):
        for d in self.found:
            if {MT_SLOT, MT_X, MT_Y, MT_ID} <= d.axes and PROP_DIRECT in d.props:
                return d
        raise Problem("no touchscreen" + (f" (no permission for {', '.join(self.refused)})" if self.refused else ""))

    def with_key(self, code):
        for d in self.found:
            if code in d.keys:
                return d
        if not self.keyboard:
            self.keyboard = Keyboard()
        return self.keyboard

    def key(self, code, hold=0.06):
        device = self.with_key(code)
        device.write([(EV_KEY, code, 1)])
        time.sleep(hold)
        device.write([(EV_KEY, code, 0)])

    def type(self, text):
        unknown = sorted({c for c in text if c not in CHARACTERS})
        if unknown:
            raise Problem(f"cannot type {''.join(unknown)!r}: only what a US keyboard has")
        self.keyboard = self.keyboard or Keyboard()
        for c in text:
            code, shifted = CHARACTERS[c]
            if shifted:
                self.keyboard.write([(EV_KEY, SHIFT, 1)])
            self.keyboard.write([(EV_KEY, code, 1)])
            time.sleep(0.012)
            self.keyboard.write([(EV_KEY, code, 0)])
            if shifted:
                self.keyboard.write([(EV_KEY, SHIFT, 0)])
            time.sleep(0.012)

    def gesture(self, fingers, width, height, rate=120):
        """fingers: for each, its points [ms, x, y] in screen pixels. It lands at the first and leaves at the last."""
        device = self.touch()
        (x0, x1), (y0, y1) = device.span(MT_X), device.span(MT_Y)
        slots = device.span(MT_SLOT)[1] + 1
        if not 0 < len(fingers) <= slots:
            raise Problem(f"{len(fingers)} fingers, and this touchscreen reports up to {slots}")
        for points in fingers:
            if not points or any(b[0] < a[0] for a, b in zip(points, points[1:])):
                raise Problem("a finger's points have to be in order of time")
            if any(not (0 <= x < width and 0 <= y < height) for _, x, y in points):
                raise Problem(f"a point is off the {width}x{height} screen")

        def at(points, ms):
            for (t0, xa, ya), (t1, xb, yb) in zip(points, points[1:]):
                if ms <= t1:
                    part = (ms - t0) / (t1 - t0) if t1 > t0 else 1
                    return xa + (xb - xa) * part, ya + (yb - ya) * part
            return points[-1][1:]

        def place(point):
            x = x0 + round(point[0] * (x1 - x0) / (width - 1))
            y = y0 + round(point[1] * (y1 - y0) / (height - 1))
            extra = [(EV_ABS, axis, value) for axis, value in ((MT_MAJOR, 12), (MT_PRESSURE, 60)) if axis in device.axes]
            return x, y, [(EV_ABS, MT_X, x), (EV_ABS, MT_Y, y), *extra]

        down, done = set(), set()
        start = time.monotonic()
        try:
            while len(done) < len(fingers):
                ms = (time.monotonic() - start) * 1000
                events, first, was_down = [], None, bool(down)
                for slot, points in enumerate(fingers):
                    if slot in done or ms < points[0][0]:
                        continue
                    if slot in down and ms >= points[-1][0]:
                        # The last point is reported before the finger leaves, or a fast swipe ends short.
                        if len(points) > 1:
                            device.write([(EV_ABS, MT_SLOT, slot), *place(points[-1][1:])[2]])
                        events += [(EV_ABS, MT_SLOT, slot), (EV_ABS, MT_ID, -1)]
                        down.discard(slot)
                        done.add(slot)
                        continue
                    x, y, position = place(at(points, ms) if slot in down else points[0][1:])
                    events.append((EV_ABS, MT_SLOT, slot))
                    if slot not in down:
                        self.next_id += 1
                        events.append((EV_ABS, MT_ID, self.next_id))
                        down.add(slot)
                    events += position
                    first = first or (x, y)
                if BTN_TOUCH in device.keys and bool(down) != was_down:
                    events.append((EV_KEY, BTN_TOUCH, int(bool(down))))
                if first and ABS_X in device.axes:
                    events += [(EV_ABS, ABS_X, first[0]), (EV_ABS, ABS_Y, first[1])]
                if events:
                    device.write(events)
                time.sleep(1 / rate)
        finally:
            # Never leave a finger on the glass.
            left = [e for slot in down for e in ((EV_ABS, MT_SLOT, slot), (EV_ABS, MT_ID, -1))]
            if left:
                device.write([*left, *([(EV_KEY, BTN_TOUCH, 0)] if BTN_TOUCH in device.keys else [])])


# --- The display driver, for pictures the compositor can't give and for frame times ---
FORMATS = {  # little-endian, so blue comes first in XR24
    b"XR24": (2, 1, 0), b"AR24": (2, 1, 0), b"XB24": (0, 1, 2), b"AB24": (0, 1, 2),
    b"RX24": (3, 2, 1), b"RA24": (3, 2, 1), b"BX24": (1, 2, 3), b"BA24": (1, 2, 3),
}


class Screen:
    """The controller that is showing something, asked without taking the display from the compositor."""

    def __init__(self):
        for path in sorted(glob.glob("/dev/dri/card*")):
            try:
                fd = os.open(path, os.O_RDWR | os.O_CLOEXEC)
            except OSError:
                continue
            try:
                # Whoever opens a display nobody is using becomes its master; give that back.
                fcntl.ioctl(fd, ioc(0, "d", 0x1F, 0))
            except OSError:
                pass
            self.fd = fd
            for self.crtc in self.crtcs():
                state = self.state()
                if state and state["fb"]:
                    self.path = path
                    return
            os.close(fd)
        raise Problem("no display is showing anything (the screen is off, or /dev/dri is not readable)")

    def crtcs(self):
        try:
            res = bytearray(64)
            fcntl.ioctl(self.fd, iowr("d", 0xA0, 64), res)
            count = struct.unpack_from("I", res, 36)[0]
            ids = (ctypes.c_uint32 * max(count, 1))()
            struct.pack_into("4Q4I", res, 0, 0, ctypes.addressof(ids), 0, 0, 0, count, 0, 0)
            fcntl.ioctl(self.fd, iowr("d", 0xA0, 64), res)
            return list(ids[:count])
        except OSError:
            return []

    def state(self):
        data = bytearray(104)
        struct.pack_into("I", data, 12, self.crtc)
        try:
            fcntl.ioctl(self.fd, iowr("d", 0xA1, 104), data)
        except OSError:
            return None
        fb, valid = struct.unpack_from("I", data, 16)[0], struct.unpack_from("I", data, 32)[0]
        clock, width = struct.unpack_from("IH", data, 36)
        htotal, height = struct.unpack_from("H", data, 46)[0], struct.unpack_from("H", data, 50)[0]
        vtotal = struct.unpack_from("H", data, 56)[0]
        rate = clock * 1000 / (htotal * vtotal) if htotal and vtotal else 0
        return {"fb": fb if valid else 0, "width": width, "height": height, "rate": round(rate, 2)}

    def picture(self):
        """What the panel is being sent, as a PNG. Needs root."""
        fb = self.state()["fb"]
        data = bytearray(104)
        struct.pack_into("I", data, 0, fb)
        try:
            fcntl.ioctl(self.fd, iowr("d", 0xCE, 104), data)
        except OSError as error:
            raise Problem(f"the display driver has no picture to give: {error.strerror}") from error
        _, width, height, fourcc, _ = struct.unpack_from("5I", data)
        handles = struct.unpack_from("4I", data, 20)
        pitch, offset = struct.unpack_from("I", data, 36)[0], struct.unpack_from("I", data, 52)[0]
        modifier = struct.unpack_from("Q", data, 72)[0]
        try:
            name = struct.pack("I", fourcc)
            if not handles[0]:
                raise Problem("reading the picture from the display driver needs root")
            if name not in FORMATS or modifier not in (0, 0x00FFFFFFFFFFFFFF):
                raise Problem(f"the screen's picture is {name!r}, layout {modifier:#x}, which this can't read")
            pixels = self.read(handles[0], offset, pitch * height)
        finally:
            for handle in {h for h in handles if h}:
                fcntl.ioctl(self.fd, ioc(1, "d", 0x09, 8), struct.pack("II", handle, 0))
        return png(pixels, width, height, pitch, FORMATS[name])

    def read(self, handle, offset, size):
        try:
            asked = bytearray(struct.pack("IIQ", handle, 0, 0))
            fcntl.ioctl(self.fd, iowr("d", 0xB3, 16), asked)
            with mmap.mmap(self.fd, offset + size, mmap.MAP_SHARED, mmap.PROT_READ,
                           offset=struct.unpack_from("Q", asked, 8)[0]) as view:
                return view[offset:offset + size]
        except OSError:
            # Not made by the display driver itself, so from the GPU: borrow it as a dma-buf.
            asked = bytearray(struct.pack("IIi", handle, os.O_CLOEXEC, -1))
            fcntl.ioctl(self.fd, iowr("d", 0x2D, 12), asked)
            fd = struct.unpack_from("i", asked, 8)[0]
            try:
                with mmap.mmap(fd, offset + size, mmap.MAP_SHARED, mmap.PROT_READ) as view:
                    fcntl.ioctl(fd, ioc(1, "b", 0, 8), struct.pack("Q", 1))
                    try:
                        return view[offset:offset + size]
                    finally:
                        fcntl.ioctl(fd, ioc(1, "b", 0, 8), struct.pack("Q", 5))
            finally:
                os.close(fd)


def png(pixels, width, height, pitch, order):
    out = bytearray()
    for y in range(height):
        row = pixels[y * pitch:y * pitch + width * 4]
        line = bytearray(width * 3)
        for i, source in enumerate(order):
            line[i::3] = row[source::4]
        out += b"\0" + line

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(bytes(out), 3)) + chunk(b"IEND", b"")


class FrameWatch:
    """When the screen showed a new frame. A compositor hands the driver another buffer for each one, so watching which
    buffer is shown gives the times at which frames really changed, whatever drew them. A process of its own, so that
    it does not disturb the gesture's timing."""

    def __init__(self):
        self.reader, writer = os.pipe()
        self.child = os.fork()
        if self.child == 0:
            code = 1
            try:
                os.close(self.reader)
                running = [True]
                signal.signal(signal.SIGTERM, lambda *_: running.clear())
                screen = Screen()
                state = screen.state()
                last, times = state["fb"], []
                while running:
                    fb = screen.state()["fb"]
                    if fb != last:
                        times.append(round(time.monotonic() * 1000, 2))
                        last = fb
                    time.sleep(0.0007)
                os.write(writer, json.dumps({"rate": state["rate"], "times": times}).encode())
                code = 0
            finally:
                os._exit(code)
        os.close(writer)
        time.sleep(0.3)

    def stop(self):
        os.kill(self.child, signal.SIGTERM)
        with os.fdopen(self.reader, "rb") as f:
            data = f.read()
        os.waitpid(self.child, 0)
        if not data:
            raise Problem("could not watch the screen's frames")
        return json.loads(data)


# --- The session ---
def sh(command, **more):
    return subprocess.run(command, capture_output=True, text=True, check=False, **{"timeout": 20, **more})


def session_environment():
    user = pwd.getpwuid(UID)
    runtime = f"/run/user/{UID}"
    sockets = [s for s in glob.glob(runtime + "/wayland-*") if not s.endswith(".lock")]
    if not sockets:
        raise Problem("the phone's session has no compositor running")
    newest = max(sockets, key=os.path.getmtime)
    return user, {
        "PATH": PATH, "HOME": user.pw_dir, "USER": user.pw_name, "LANG": "C.UTF-8", "XDG_RUNTIME_DIR": runtime,
        "WAYLAND_DISPLAY": os.path.basename(newest), "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/bus",
        "XDG_CURRENT_DESKTOP": "labwc:wlroots",
    }


def as_user():
    """Arguments that start a program as the phone's user, in the phone's session."""
    user, env = session_environment()
    more = {"env": env, "cwd": user.pw_dir}
    if os.geteuid() == 0:
        more.update(user=UID, group=user.pw_gid, extra_groups=os.getgrouplist(user.pw_name, user.pw_gid))
    elif os.geteuid() != UID:
        raise Problem("log in as root or as the phone's user")
    return more


def shell(*call):
    done = sh(["rime-shell-mobile", "ipc", "call", *call], **as_user())
    if done.returncode:
        raise Problem("Rime's shell does not answer: " + (done.stderr or done.stdout).strip()[-300:])
    return done.stdout.strip()


def status():
    return json.loads(shell("mobile", "status"))


def until(test, seconds):
    end = time.monotonic() + seconds
    while True:
        now = status()
        if test(now) or time.monotonic() > end:
            return now
        time.sleep(0.15)


def need_root(what):
    if os.geteuid() != 0:
        raise Problem(f"{what} needs root; see rime-phone pair")


def read(path, default=None):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip("\0\n ")
    except OSError:
        return default


def kept_crashes(folder="/var/lib/systemd/pstore"):
    """Kept records that tell of a crash. The kernel's console is kept across a restart asked for, too, so that one
    counts only with a crash in it."""
    found = []
    for base, _, names in os.walk(folder):
        for name in names:
            path = os.path.join(base, name)
            if name.startswith("dmesg") or re.search(r"Kernel panic|Internal error: |Oops|\bBUG: |Unable to handle kernel", read(path, "")):
                found.append(path)
    return sorted(found)


def boot_reason(path="/proc/bootconfig"):
    """Why the bootloader says it started: "reboot" for a restart asked for. The rest of the file holds serial numbers."""
    found = re.search(r"^androidboot\.bootreason\s*=\s*(.+)$", read(path, ""), re.M)
    return ",".join(re.findall(r'[^",\s]+', found[1])) if found else None


class Phone:
    def __init__(self):
        self._input = None
        self._size = None
        self.inhibitor = None
        self.question = None

    @property
    def input(self):
        self._input = self._input or Input()
        return self._input

    def size(self):
        if not self._size:
            try:
                state = Screen().state()
                self._size = state["width"], state["height"]
            except Problem:
                touch = self.input.touch()
                self._size = touch.span(MT_X)[1] + 1, touch.span(MT_Y)[1] + 1
        return self._size

    def reply(self, answer):
        print(json.dumps({**answer, "id": self.question}), flush=True)

    def do_hello(self):
        return {
            "root": os.geteuid() == 0, "boot": read("/proc/sys/kernel/random/boot_id"), "kernel": os.uname().release,
            "system": os.path.realpath("/run/current-system"), "uptime": float(read("/proc/uptime").split()[0]),
            "boot_reason": boot_reason(),
        }

    def do_status(self):
        return status()

    def do_devices(self):
        return {"devices": [{"path": d.path, "name": d.name,
                             "touch": sorted({MT_SLOT, MT_X, MT_Y, MT_ID} & d.axes) != [] and PROP_DIRECT in d.props,
                             "keys": [n for n, code in KEYS.items() if code in d.keys]} for d in self.input.found],
                "refused": self.input.refused, "size": self.size()}

    def do_gesture(self, fingers, frames=False, settle=0):
        width, height = self.size()
        watch = FrameWatch() if frames else None
        try:
            self.input.gesture(fingers, width, height)
            time.sleep(settle / 1000)
        finally:
            seen = watch.stop() if watch else {}
        return seen

    def do_key(self, name, hold=60):
        if name not in KEYS:
            raise Problem(f"no key {name}; there are {', '.join(KEYS)}")
        self.input.key(KEYS[name], hold / 1000)
        return {}

    def do_type(self, text):
        self.input.type(text)
        return {}

    def do_wake(self):
        now = status()
        for attempt in ("power", "touch"):
            if now["screen"] == "awake":
                break
            if attempt == "power" and now["screen"] == "off":
                self.input.key(KEYS["power"])
            else:
                # The first lock screens ignore the power key.
                width, height = self.size()
                self.input.gesture([[[0, width // 2, height // 3], [60, width // 2, height // 3]]], width, height)
            now = until(lambda s: s["screen"] == "awake", 8)
        if now["screen"] != "awake":
            raise Problem("the screen did not come on")
        # The size is unknown while the screen is off.
        self._size = None
        return now

    def do_stay_awake(self):
        """Until this program ends: hypridle, which turns the screen off, obeys logind's idle inhibitors."""
        if not self.inhibitor or self.inhibitor.poll() is not None:
            self.inhibitor = subprocess.Popen(
                ["systemd-inhibit", "--what=idle", "--who=rime-phone", "--why=A test is running", "cat"],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(0.3)
            if self.inhibitor.poll() is not None:
                raise Problem("logind did not let this keep the phone awake")
        return {}

    def do_shot(self, driver=False):
        """driver: straight from the display driver, for when the compositor hangs."""
        why = "asked to leave the compositor out"
        if not driver:
            try:
                done = subprocess.run(["grim", "-"], capture_output=True, check=False, timeout=8, **as_user())
                if done.returncode == 0 and done.stdout.startswith(b"\x89PNG"):
                    return {"png": base64.b64encode(done.stdout).decode(), "by": "the compositor"}
                why = done.stderr.decode(errors="replace").strip()[-300:]
            except (Problem, OSError, subprocess.TimeoutExpired) as error:
                why = str(error)
        try:
            picture = Screen().picture()
        except Problem as error:
            raise Problem(f"no picture. The compositor: {why}. The display driver: {error}") from error
        return {"png": base64.b64encode(picture).decode(), "by": "the display driver", "why": why}

    def do_unlock(self):
        """Through the lock screen itself, without knowing the PIN: for a few seconds the check it makes says yes to
        anybody, and a key press asks it. Root could do this on any Linux system; no Rime image has a part of it."""
        need_root("unlocking")
        now = self.do_wake()
        if not now["locked"]:
            return now
        rules = os.path.realpath("/etc/pam.d/system-auth")
        original = read(rules)
        if original is None:
            raise Problem("this system has no /etc/pam.d/system-auth")
        module = re.search(r"^auth\s.*?(\S*)pam_unix\.so", original, re.M)
        if not module:
            raise Problem("cannot read how this system checks a PIN")
        open_rules = [f"auth sufficient {module[1]}pam_permit.so"]
        open_rules += [line for line in original.splitlines() if not line.startswith("auth")]
        os.makedirs("/run/rime-phone", mode=0o700, exist_ok=True)
        with open("/run/rime-phone/pam", "w", encoding="utf-8") as f:
            f.write("\n".join(open_rules) + "\n")
        os.chmod("/run/rime-phone/pam", 0o644)
        keyboard = self.input.keyboard = self.input.keyboard or Keyboard()  # slow, so not while the lock is open
        umount = shutil.which("umount")
        # If this program dies half way, the lock still closes.
        sh(["systemctl", "stop", "rime-phone-relock.timer"])
        timer = sh(["systemd-run", "--collect", "--on-active=20", "--timer-property=AccuracySec=1", "--unit=rime-phone-relock", umount, rules])
        if timer.returncode:
            raise Problem("not unlocking: could not set the timer that closes the lock again: " + timer.stderr.strip())
        mounted = sh(["mount", "--bind", "/run/rime-phone/pam", rules])
        try:
            if mounted.returncode:
                raise Problem("not unlocking: " + mounted.stderr.strip())
            for code in (KEYS["backspace"], CHARACTERS["0"][0], KEYS["enter"]):
                keyboard.write([(EV_KEY, code, 1)])
                time.sleep(0.03)
                keyboard.write([(EV_KEY, code, 0)])
                time.sleep(0.1)
            now = until(lambda s: not s["locked"], 8)
        finally:
            if not mounted.returncode:
                closed = sh([umount, rules])
                if closed.returncode or read(rules) != original:
                    raise Problem("THE LOCK MAY STILL BE OPEN: could not put its rules back. Restart the phone")
            sh(["systemctl", "stop", "rime-phone-relock.timer"])
            os.unlink("/run/rime-phone/pam")
        if now["locked"]:
            raise Problem("the lock screen did not let go; after wrong PINs it waits before it checks another")
        return now

    def do_lock(self):
        shell("lockscreen", "lock")
        now = until(lambda s: s["locked"] and s["secure"], 5)
        if not now["secure"]:
            raise Problem("the phone did not lock")
        return now

    def do_run(self, command, root=False, timeout=60):
        if root:
            need_root("that")
        try:
            done = subprocess.run(command, capture_output=True, text=True, errors="replace", check=False, timeout=timeout,
                                  stdin=subprocess.DEVNULL, **({} if root else as_user()))
        except subprocess.TimeoutExpired as error:
            raise Problem(f"{command[0]} took longer than {timeout} s") from error
        except OSError as error:
            raise Problem(f"cannot run {command[0]}: {error.strerror}") from error
        return {"code": done.returncode, "out": done.stdout, "err": done.stderr}

    # --- Power, and what happens when things go wrong ---
    def do_restart(self, to=""):
        need_root("a restart")
        if to and not glob.glob("/sys/bus/platform/drivers/nvmem-reboot-mode/*/of_node"):
            # Without that driver the bootloader never sees the word, and this chip can hang.
            sh(["modprobe", "-a", "max77759", "nvmem_max77759", "nvmem_reboot_mode"])
            time.sleep(1)
            if not glob.glob("/sys/bus/platform/drivers/nvmem-reboot-mode/*/of_node"):
                raise Problem("this kernel can't tell the bootloader to start fastboot (no nvmem-reboot-mode)")
        os.sync()
        done = sh(["systemctl", "--no-block", "reboot", *([f"--reboot-argument={to}"] if to else [])])
        if done.returncode:
            raise Problem(done.stderr.strip())
        return {}

    def do_arm(self, on=True):
        """Until the next start: a panic restarts the phone after 10 s, and so does systemd not answering the hardware
        watchdog for 30 s."""
        need_root("the watchdog")
        with open("/proc/sys/kernel/panic", "w", encoding="ascii") as f:
            f.write("10" if on else "0")
        problems = []
        for name, seconds in (("RuntimeWatchdogUSec", 30 if on else 0), ("RebootWatchdogUSec", 60 if on else 600)):
            done = sh(["busctl", "set-property", "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                       "org.freedesktop.systemd1.Manager", name, "t", str(seconds * 1000000)])
            if done.returncode:
                problems.append(f"{name}: {done.stderr.strip()}")
        return {"panic": read("/proc/sys/kernel/panic"), "problems": problems, **self.watchdog()}

    def watchdog(self):
        shown = sh(["systemctl", "show", "-p", "RuntimeWatchdogUSec", "-p", "RebootWatchdogUSec", "-p", "WatchdogDevice"])
        return dict(line.split("=", 1) for line in shown.stdout.splitlines() if "=" in line)

    def do_crash(self, how):
        """On purpose, to see that the phone comes back and keeps its last words."""
        need_root("a crash")
        with open("/dev/kmsg", "w", encoding="ascii") as f:
            f.write(f"rime-phone: crashing on purpose, by {how}\n")
        os.sync()
        if how == "panic":
            if read("/proc/sys/kernel/panic") == "0":
                raise Problem("a panic would leave the phone hanging; run rime-phone arm first")
            self.reply({"ok": {}})
            time.sleep(1)
            with open("/proc/sysrq-trigger", "w", encoding="ascii") as f:
                f.write("c")
        elif how == "watchdog":
            if self.watchdog().get("RuntimeWatchdogUSec") not in ("0", None):
                self.do_arm(False)
            fd = os.open("/dev/watchdog0", os.O_WRONLY | os.O_CLOEXEC)
            seconds = bytearray(struct.pack("i", 20))
            fcntl.ioctl(fd, iowr("W", 6, 4), seconds)
            os.write(fd, b"\0")
            left = struct.unpack("i", seconds)[0]
            self.reply({"ok": {"seconds": left}})
            time.sleep(left + 40)
            os.write(fd, b"V")  # it did nothing: switch it off again
            os.close(fd)
        else:
            raise Problem("crash by panic or watchdog")
        return None

    def do_guard(self, seconds):
        """Restart the phone unless told otherwise in time, for a test that may cut the USB link."""
        need_root("the guard")
        sh(["systemctl", "stop", "rime-phone-guard.timer"])
        if seconds:
            done = sh(["systemd-run", "--collect", f"--on-active={int(seconds)}", "--timer-property=AccuracySec=1",
                       "--unit=rime-phone-guard", shutil.which("systemctl"), "reboot"])
            if done.returncode:
                raise Problem(done.stderr.strip())
        return {}

    def do_crashlog(self):
        need_root("the crash log")
        files = {}
        for folder in ("/sys/fs/pstore", "/var/lib/systemd/pstore"):
            for base, _, names in os.walk(folder):
                for name in names:
                    path = os.path.join(base, name)
                    try:
                        with open(path, "rb") as f:
                            files[path.lstrip("/")] = base64.b64encode(f.read()[-2_000_000:]).decode()
                    except OSError:
                        continue
        before = sh(["journalctl", "-b", "-1", "-n", "3000", "--no-pager", "-o", "short-monotonic"])
        if before.returncode == 0:
            files["journal-of-the-start-before.txt"] = base64.b64encode(before.stdout.encode()).decode()
        return {"files": files}

    def do_facts(self):
        """Everything a check reads rather than tries."""
        def tree(pattern, *names):
            return [{"name": os.path.basename(p), **{n: read(f"{p}/{n}") for n in names}} for p in sorted(glob.glob(pattern))]

        def out(*command):
            try:
                done = sh(list(command))
                return done.stdout.strip() if done.returncode == 0 else None
            except (OSError, subprocess.TimeoutExpired):
                return None

        try:
            screen = Screen().state()
        except Problem:
            screen = None
        # Mesa's software renderer has threads of that name in every program that draws with it.
        soft = any(read(p) == "llvmpipe-0" for p in glob.glob("/proc/[0-9]*/task/*/comm"))
        return {
            **self.do_hello(), "screen": screen, "software_drawn": soft,
            "connectors": tree("/sys/class/drm/card*-*", "status", "enabled"),
            "render_nodes": [os.path.basename(p) for p in glob.glob("/dev/dri/renderD*")],
            "backlight": tree("/sys/class/backlight/*", "brightness", "max_brightness"),
            "power": tree("/sys/class/power_supply/*", "type", "status", "online", "capacity", "current_now", "current_avg",
                          "voltage_now", "charge_counter", "temp"),
            "networks": [os.path.basename(p) for p in glob.glob("/sys/class/net/*")],
            "wireless": [os.path.basename(os.path.dirname(p)) for p in glob.glob("/sys/class/net/*/phy80211")],
            "bluetooth": [os.path.basename(p) for p in glob.glob("/sys/class/bluetooth/hci*") if ":" not in p],
            "bluetooth_powered": "Powered: yes" in (out("bluetoothctl", "show") or ""),
            "sound_cards": [line.strip() for line in (read("/proc/asound/cards") or "").splitlines() if "]:" in line],
            "sensors": tree("/sys/bus/iio/devices/iio:device*", "name"),
            "cameras": tree("/sys/class/video4linux/*", "name"),
            "vibration": [d.name for d in self.input.found if bits(d.fd, 0x20 + 0x15)],
            "temperatures": [int(t["temp"]) for t in tree("/sys/class/thermal/thermal_zone*", "temp") if t["temp"]],
            "failed_units": (out("systemctl", "list-units", "--failed", "--plain", "--no-legend") or "").splitlines(),
            "kernel_errors": (out("journalctl", "-b", "-k", "-p", "err", "--no-pager", "-o", "cat") or "").splitlines(),
            "last_crash": kept_crashes(),
            "panic": read("/proc/sys/kernel/panic"), "watchdog": self.watchdog(),
            "memory": dict(re.findall(r"^(MemTotal|MemAvailable):\s+(\d+)", read("/proc/meminfo") or "", re.M)),
        }


def main():
    phone = Phone()
    for line in sys.stdin.buffer:
        try:
            asked = json.loads(line)
            phone.question = asked.pop("id", None)
            answer = getattr(phone, "do_" + asked.pop("do"))(**asked)
            if answer is None:
                continue
            reply = {"ok": answer}
        except Problem as error:
            reply = {"error": str(error)}
        except Exception as error:  # noqa: BLE001 - the computer has to hear about it, whatever it is
            reply = {"error": f"{type(error).__name__}: {error}"}
        phone.reply(reply)
    if phone.inhibitor:
        phone.inhibitor.stdin.close()


main()
