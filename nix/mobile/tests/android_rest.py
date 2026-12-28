"""rime-android-rest, with stand-ins for Android and for the list of windows. The shell's file and the waiting are real."""
import fcntl
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import rime_android_rest as rest

rest.AFTER_CLOSE, rest.AFTER_LEAVE, rest.AFTER_WAKE, rest.AFTER_START, rest.BUSY_AGAIN = 0.2, 0.6, 1.0, 1.0, 0.3
APP, NATIVE = "waydroid.org.example.app", "org.gnome.Calculator"
work = Path(tempfile.mkdtemp())
held = work / "awake"
rest.let_go.__wrapped__.__defaults__ = (str(held),)
events, front = work / "cgroup.events", work / "rime-mobile/front"
front.parent.mkdir()
events.touch()
writing = threading.Lock()
android = {"frozen": 0, "populated": 1}
services, installed = [], ["org.example.app", "org.example.trip"]


def kernel(**change):
    # Never half written, and in step with what is noted here: the service writes from its own thread.
    with writing:
        android.update(change)
        with events.open("r+") as file:
            file.write("".join(f"{key} {value}\n" for key, value in android.items()))


def waydroid(*command, wait=30):
    if command[0] == "container":
        kernel(frozen=int(command[1] == "freeze"))
        return ""
    assert not android["frozen"], "a command inside a frozen Android never answers"
    if "packages" in command:
        return "".join(f"package:{name}\n" for name in installed)
    return "ACTIVITY MANAGER SERVICES (dumpsys activity services)\n" + "".join(
        f"  * ServiceRecord{{1a2b u0 {app}/.Work}}\n    isForeground={str(lasting).lower()} foregroundId=1\n"
        for app, lasting in services)


class Windows:
    """What rime_windows keeps. "link" is what the compositor would write to."""
    def __init__(self):
        self.link, self.compositor = socket.socketpair()
        self.open = {}

    def take(self):
        self.link.recv(1 << 16)

    def named(self, test):
        return [window for window, name in self.open.items() if test(name)]

    def now(self, *names):
        self.open = dict(enumerate(names))
        self.compositor.send(b"!")


def shell(name):
    new = front.with_name("front.new")
    new.write_text(name)
    new.replace(front)


def stays(frozen, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        assert android["frozen"] == frozen, f"{'froze' if android['frozen'] else 'woke'} by itself"
        time.sleep(0.02)


def becomes(frozen, seconds):
    end = time.monotonic() + seconds
    while android["frozen"] != frozen:
        assert time.monotonic() < end, f"still {'frozen' if android['frozen'] else 'awake'} after {seconds} s"
        time.sleep(0.02)


def run(says):
    """Starts it as Android's start does, with a shell that says what is in front, or with one that doesn't."""
    services.clear()
    kernel(frozen=0, populated=1)
    front.unlink(missing_ok=True)
    if says:
        shell("")
    windows = Windows()
    service = rest.Rest(str(work), windows, rest.Front(str(front.parent)), str(work / "base.apk"))
    problem = []
    threading.excepthook = lambda failure: problem.append(failure.exc_value)

    def turns():
        while service.turn():
            pass

    thread = threading.Thread(target=turns, daemon=True)
    thread.start()

    def off():
        kernel(populated=0)
        windows.now()
        thread.join(5)
        assert not thread.is_alive() and not problem, problem or "outlived Android"
    return windows, off


rest.waydroid = waydroid
windows, off = run(says=True)
stays(0, 0.8)               # the tap that started Android: its window is on the way
windows.now(APP)
shell(APP)
stays(0, 1.5)               # in front, and nobody touches it
shell("")                   # home, the switcher, the lock or a dark screen
stays(0, 0.4)
becomes(1, 1)
shell(NATIVE)
windows.now(APP, NATIVE)
stays(1, 0.5)               # another app is none of Android's business
shell(APP)
becomes(0, 0.3)             # back to it
stays(0, 1.2)
shell("")
windows.now()               # closed: sooner than after going home
becomes(1, 0.5)
kernel(frozen=0)            # a tap wakes Android before the app has a window
windows.now(NATIVE)
stays(0, 0.8)
becomes(1, 1)
shell(APP)                  # a tap on its icon: Android wakes before there is a window, and waits for a slow one
becomes(0, 0.3)
stays(0, 1.5)
shell("")                   # the start was given up
becomes(1, 1)
print("Android sleeps after its app closes, at home and in the dark, and wakes for it")

shell(APP)
windows.now(APP)
becomes(0, 0.3)
services[:] = [("org.example.trip", True), ("org.example.app", False)]
shell("")
windows.now()
stays(0, 1.2)               # a trip is being recorded
services[:] = [("org.example.trip", False), ("com.android.systemui", True)]
becomes(1, 1)
apk = work / "base.apk"
apk.write_bytes(b"an app")
kernel(frozen=0)
windows.now(NATIVE)
stays(0, 1.8)               # an APK is being installed, which opens no window
apk.unlink()
becomes(1, 1)
kernel(frozen=0)
with held.open("w") as file:
    fcntl.flock(file, fcntl.LOCK_SH)
    windows.now(NATIVE)
    stays(0, 1.8)           # rime-android-pm is at work
becomes(1, 1)
off()
print("an app at work in the background keeps Android awake, and only for so long")

# Not knowing is not the same as nothing at work.
rest.waydroid = lambda *_, **__: None
assert rest.working(), "no answer passed for an idle Android"
rest.waydroid = waydroid

windows, off = run(says=False)
windows.now(APP)
stays(0, 1.5)
windows.now()
becomes(1, 0.6)
windows.now(APP)
becomes(0, 0.3)
off()
print("with a shell that does not say what is in front, an open window keeps Android awake")

# Nobody uses Android and nobody touches the phone: not one turn of the loop.
windows, off = run(says=True)
becomes(1, 2)
turns, count = [], rest.Rest.in_use
rest.Rest.in_use = lambda self: turns.append(1) or count(self)
time.sleep(1.5)
assert not turns, f"{len(turns)} turns while Android slept"
off()
print("nothing runs while Android sleeps")
