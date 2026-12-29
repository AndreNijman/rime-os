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
import rime_memory
import rime_mend

rest.AFTER_CLOSE, rest.AFTER_LEAVE, rest.AFTER_WAKE, rest.AFTER_START, rest.BUSY_AGAIN = 0.2, 0.6, 1.0, 1.0, 0.3
rest.AFTER_PUSH = 0.8
rest.NO_WINDOW, rest.GONE, rest.GIVE_UP = 0.4, 0.05, 2
APP, NATIVE = "waydroid.org.example.app", "org.gnome.Calculator"
work = Path(tempfile.mkdtemp())
held = work / "awake"
rest.let_go.__wrapped__.__defaults__ = (str(held),)
# The kernel announces the battery when "change" is written there, and the charger has a file of the same name.
supplies = work / "power_supply"
for name, kind in ("gauge", "Battery"), ("charger", "USB"):
    (supplies / name).mkdir(parents=True)
    (supplies / name / "type").write_text(kind + "\n")
    (supplies / name / "uevent").write_text("")
told = rest.tell_battery
rest.tell_battery = lambda: told(str(supplies))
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


class Push:
    """What rime_push keeps, with this test as the network and the clock."""
    def __init__(self):
        self.packets, self.network = socket.socketpair()
        beat, self.clock = socket.socketpair()
        self.packets.setblocking(False)
        beat.setblocking(False)
        self.beat, self.timer = beat, beat.fileno()

    def forget(self):
        for source in self.packets, self.beat:
            try:
                source.recv(100)
            except BlockingIOError:
                pass


class Awake:
    held = False

    def hold(self, wanted):
        self.held = wanted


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


def run(says, messages=(), push=None, awake=None, memory=None):
    """Starts it as Android's start does, with a shell that says what is in front, or with one that doesn't."""
    services.clear()
    kernel(frozen=0, populated=1)
    front.unlink(missing_ok=True)
    if says:
        shell("")
    windows = Windows()
    service = rest.Rest(str(work), windows, rest.Front(str(front.parent)), str(work / "base.apk"),
                        messages, push, awake, memory)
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
health, mended = [False], []
rime_mend.lost, really_lost = lambda folder: health[0], rime_mend.lost
rime_mend.mend, really_mend = lambda *what: mended.append(what), rime_mend.mend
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
assert not (supplies / "gauge/uevent").read_text(), "the battery was announced to an Android that sleeps"
stays(1, 0.5)               # another app is none of Android's business
shell(APP)
becomes(0, 0.3)             # back to it
windows.now(APP, NATIVE)    # stands for the kernel's word that Android runs again, which a plain file can't give
time.sleep(0.1)
assert (supplies / "gauge/uevent").read_text() == "change", "Android woke with the battery level from before its sleep"
assert not (supplies / "charger/uevent").read_text(), "only the battery is announced"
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

# Messages, for a frozen Android with an app installed that receives them.
CHAT = "org.example.chat"
installed.append(CHAT)
push, phone = Push(), Awake()
windows, off = run(says=True, messages=[CHAT], push=push, awake=phone)
assert phone.held, "the phone could sleep while Android starts"
becomes(1, 2)
stays(1, 0.4)
assert not phone.held, "Android sleeps and still keeps the phone awake"
(supplies / "gauge/uevent").write_text("")
push.network.send(b"!")
becomes(0, 0.3)
time.sleep(0.1)
assert phone.held, "the phone could sleep before the message is there"
assert (supplies / "gauge/uevent").read_text() == "change", "a message woke Android with an old battery level"
stays(0, 0.4)
becomes(1, 1)
push.clock.send(b"!")           # still there
becomes(0, 0.3)
becomes(1, 0.6)
push.network.send(b"!")         # a call: it rings and runs as a foreground service
becomes(0, 0.3)
services[:] = [(CHAT, True)]
stays(0, 1.6)
assert phone.held, "the phone could sleep during a call"
shell(APP)
windows.now(APP)
time.sleep(0.1)
assert not phone.held, "an app in front is the screen's business"
services.clear()
shell("")
windows.now()
becomes(1, 1.5)
answer, frozen = rest.waydroid, []


def late(*command, wait=30):
    if command[:2] == ("container", "freeze"):
        frozen.append(time.monotonic())
        if len(frozen) == 1:
            push.network.send(b"!")
    return answer(*command, wait=wait)


rest.waydroid = late            # it comes at the very moment that Android is being frozen
kernel(frozen=0)
windows.now(NATIVE)
time.sleep(3)
rest.waydroid = answer
assert len(frozen) == 2 and frozen[1] - frozen[0] > 0.7, "missed what came while Android was being frozen"
becomes(1, 0.1)
off()
print("a message, a call and the push service's clock wake Android, and the phone stays awake for them")

installed.remove(CHAT)
push = Push()
windows, off = run(says=True, messages=[CHAT], push=push)
becomes(1, 2)
push.network.send(b"!")
push.clock.send(b"!")
stays(1, 0.6)
off()
print("without such an app, nothing that comes wakes Android")

# A tapped app stays without a window. Only an Android that lost its screen is started again, and once.
windows, off = run(says=True)
shell(APP)
time.sleep(1)
assert not mended, "Android was started again under an app that is only slow"
health[0] = None            # its screen programs are being started again
shell("")
shell("waydroid.org.example.trip")
time.sleep(0.6)
health[0] = True
time.sleep(1.2)
assert mended == [("waydroid.org.example.trip", [])], mended
services[:] = [("org.example.trip", True)]
shell(APP)
time.sleep(0.8)
assert mended[1:] == [(APP, ["org.example.trip"])], mended
windows.now(APP)
shell("waydroid.org.example.trip")
time.sleep(0.8)
assert len(mended) == 2, "an app with a window was taken for a late one"
off()

# The app in front loses its window, and the shell goes home. It comes back only if Android's screen went with it.
health[0] = False
mended.clear()
rest.AFTER_CLOSE = 0.6      # later than the last look, as on the phone
windows, off = run(says=True)
windows.now(APP)
shell(APP)
time.sleep(0.2)
windows.now()
shell("")
time.sleep(0.5)
assert not mended, "an app that was closed came back"
becomes(1, 1)               # and Android sleeps as after any other
shell(APP)
windows.now(APP)
becomes(0, 0.3)
health[0] = None
windows.now()
shell("")
stays(0, 1)                 # its screen programs are on their way back
health[0] = True
time.sleep(0.6)
assert mended == [(APP, [])], mended
windows.now(APP)
shell(APP)
time.sleep(0.2)
windows.now()               # and once more, with the person in another app by then
shell(NATIVE)
time.sleep(0.8)
assert len(mended) == 1, "Android started again under another app"
shell(APP)
windows.now(APP)
becomes(0, 0.3)
health[0] = None
windows.now()
shell("")
becomes(1, 5)               # it stays without a screen, and is not kept awake for that
off()
rest.AFTER_CLOSE = 0.2

# A paused Android's memory: the kernel's files are stand-ins, and "asked" is what was written to them.
asked, stopped, told_of = [], [], []
really_stop, rime_mend.stop = rime_mend.stop, lambda: (stopped.append(1), kernel(populated=0))
rime_mend.tell, really_tell = told_of.append, rime_mend.tell
rime_memory.SQUEEZE_AFTER, rime_memory.LET_GO_AFTER = 0.4, 1.2
M = 1 << 20


def writes(path, mode="r"):
    if mode == "r":
        return open(path)
    name = Path(path).name
    assert name in ("memory.reclaim", "cgroup.kill"), path

    class File:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def write(self, text):
            asked.append(text if name == "memory.reclaim" else "kill")
            if name == "memory.reclaim":
                size, how = text.split(" ")
                assert how == "swappiness=max", "Android's cached files would go as well"
                holds(own[0] - int(size), own[1] + int(size))
            on_write()
    return File()


def holds(anon, swapped):
    own[:] = anon, swapped
    (work / "memory.stat").write_text(f"anon {anon}\nfile {900 * M}\n")
    (work / "memory.swap.current").write_text(f"{swapped}\n")


def phone_has(megabytes):
    (work / "meminfo").write_text(f"MemTotal: 7654321 kB\nMemFree: 1 kB\nMemAvailable: {megabytes * 1024} kB\n")


class Kernel(rime_memory.Memory):
    """A pressure notice that polls like a socket: the test's word for the kernel's."""
    def __init__(self):
        self.near, self.far = socket.socketpair()
        self.near.setblocking(False)
        super().__init__(str(work), self.near.fileno(), str(work / "meminfo"))

    def paused(self, poll):
        super().paused(poll)
        poll.modify(self.short, rest.select.POLLIN)

    def turn(self, *more):
        try:
            self.near.recv(100)
        except BlockingIOError:
            pass
        return super().turn(*more)


own, on_write = [0, 0], lambda: None
rime_memory.open = writes
phone_has(4000)
holds(800 * M, 0)
memory = Kernel()
windows, off = run(says=True, memory=memory)
windows.now(APP)
shell(APP)
time.sleep(0.2)
memory.far.send(b"!")           # short of memory with an app in front: not this one's to give
time.sleep(0.2)
shell("")
becomes(1, 1)
time.sleep(0.2)
assert not asked, "squeezed at once: going back soon after would be slower"
time.sleep(0.8)
assert own == [200 * M, 600 * M] and len(asked) == 75 and not stopped, (own, asked, stopped)
time.sleep(1)
assert not stopped, "an app was open, and Android went away under it"
shell(APP)
becomes(0, 0.3)
holds(500 * M, 300 * M)         # what it used came back
asked.clear()
shell("")
becomes(1, 1)
time.sleep(1)
assert own == [200 * M, 600 * M], own
memory.far.send(b"!")
time.sleep(0.3)
assert own == [200 * M, 600 * M] and not stopped, "programs waited, but there is memory to be had"
phone_has(900)
memory.far.send(b"!")
time.sleep(0.3)
assert own == [0, 800 * M] and not stopped, (own, stopped)
phone_has(300)
asked.clear()
memory.far.send(b"!")
time.sleep(0.5)
assert asked == ["kill"] and stopped == [1] and not told_of, (asked, stopped, told_of)
off()

# A tap comes through in the middle of it, and nobody using Android at all ends it.
phone_has(4000)
holds(800 * M, 0)
asked.clear()
stopped.clear()
windows, off = run(says=True, memory=Kernel())
windows.now(APP)
becomes(1, 2)
on_write = lambda: shell(APP) if len(asked) == 2 else None
becomes(0, 1)
assert len(asked) == 2, "the tap waited for the squeezing"
on_write = lambda: None
shell("")
windows.now()
becomes(1, 2)
time.sleep(1.6)
assert stopped == [1] and "kill" not in asked, (stopped, asked)
off()

# With an app that receives messages it stays, except when the phone needs its memory. That is said.
stopped.clear()
installed.append(CHAT)
memory = Kernel()
windows, off = run(says=True, messages=[CHAT], push=Push(), memory=memory)
becomes(1, 2)
time.sleep(1.6)
assert not stopped, "messages stopped arriving"
phone_has(300)
memory.far.send(b"!")
time.sleep(0.5)
assert stopped == [1] and len(told_of) == 1 and "Messages" in told_of[0], (stopped, told_of)
installed.remove(CHAT)
off()
rime_mend.tell, rime_mend.stop = really_tell, really_stop
print("a paused Android's memory is squeezed, and it goes before anything that is open")

# The order in which the kernel says they started. Another container's, or the phone's own, don't count.
proc = work / "proc"


def programs(*those):
    for number, (name, at, group) in enumerate(those, 100):
        folder = proc / str(number)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "stat").write_text(f"{number} ({name}) S " + " ".join(["0"] * 18 + [str(at)] + ["0"] * 30) + "\n")
        (folder / "cgroup").write_text(f"0::/{group}/init\n")


OURS = "lxc.payload.waydroid2"
programs(("composer@2.1-se", 100, OURS), ("surfaceflinger", 110, OURS), ("a) b (c", 5, OURS))
assert really_lost("/sys/fs/cgroup/" + OURS, str(proc)) is None, "system_server is missing"
programs(("composer@2.1-se", 100, OURS), ("surfaceflinger", 110, OURS), ("system_server", 500, OURS), ("surfaceflinger", 900, "x"))
assert really_lost("/sys/fs/cgroup/" + OURS, str(proc)) is False
programs(("composer@2.1-se", 800, OURS), ("surfaceflinger", 810, OURS), ("system_server", 500, OURS))
assert really_lost("/sys/fs/cgroup/" + OURS, str(proc)) is True

# What a new start does, and that it neither ends an app at work nor goes round for ever.
did = []
rime_mend.LAST, sys.argv[1:] = str(work / "mended"), ["1000"]
answer = ["true\n"]


def as_user(uid, *command, wait=True):
    did.append(command[:3])
    return answer[0] if command[0] == "rime-shell-mobile" else ""


rime_mend.as_user = as_user
rime_mend.run = lambda command: did.append(tuple(command))
really_mend(APP, ["org.example.trip"])
assert [command[0] for command in did] == ["notify-send"], did
did.clear()
really_mend(APP, [])
stop = [("waydroid", "session", "stop"), ("waydroid", "container", "stop")]
ask = ("rime-shell-mobile", "ipc", "call")
assert did == [ask, *stop, ("waydroid", "app", "launch")], did
Path(rime_mend.LAST).unlink()
did.clear()
answer[0] = "false\n"         # the person has gone on to something else
really_mend(APP, [])
assert did == [ask, *stop], did
did.clear()
really_mend(APP, [])
assert did[:2] == stop and [command[0] for command in did[2:]] == ["notify-send"], did
print("an Android that lost its screen is started again, but not under a trip and not over and over")
