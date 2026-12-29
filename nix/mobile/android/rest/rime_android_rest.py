"""Pauses Android whenever nobody is using it, and wakes it when somebody is.

Waydroid leaves this to Android's own screen timer: a minute or two of running after the last app has closed, whatever that
app still does in the background, and never a pause while an app is open, not even at Rime's home screen or with the phone
locked in a pocket. That is off here (persist.waydroid.suspend). Android runs while one of its apps is in front on a lit
screen, and is frozen seconds after that ends. An app at work in the background, such as one that plays music or records a
trip, has to show a lasting notice (Android calls it a foreground service), and keeps Android awake until it is done.

What is in front comes from Rime's shell, in $XDG_RUNTIME_DIR/rime-mobile/front: an app id, from the tap on its icon
on, or nothing at home, in the switcher, behind the lock and with the screen off. Without that file any open Android window counts as in front.

With an app installed that receives messages (rime.android.messages), a frozen Android also wakes for what Google's push
service sends it, long enough to show a notification (rime_push.py). While Android is awake with none of its apps in front,
the phone itself may not go to sleep: a message is being fetched, a call rings or a trip is being recorded.

When a tap on an app brings no window because Android's screen programs died under it, or they die under the app in front, it
starts Android again and opens that app (rime_mend.py).

A paused Android's memory is squeezed, and given up altogether when the phone needs it (rime_memory.py).

Waydroid starts it with Android's container, and it ends with that. It waits on the kernel and never polls, except while an
app is at work.
"""
import contextlib
import ctypes
import fcntl
import glob
import math
import os
import pwd
import re
import select
import subprocess
import sys
import time

import rime_memory
import rime_mend
import rime_push
import rime_windows

AFTER_CLOSE = 5     # the last window has gone
AFTER_LEAVE = 15    # home, the switcher or a dark screen, with an app still open: time to change one's mind
AFTER_WAKE = 20     # a tap wakes Android first, and the window comes later
AFTER_START = 60    # the same, for the tap that started Android
AFTER_PUSH = 15     # something came: time to fetch a message and say so, or for a call's foreground service to appear
BUSY_AGAIN = 30     # how often to ask again while an app is at work
GIVE_UP = 60        # Android's screen programs have not come back by themselves
GONE = 1            # the app in front has lost its last window: closed, or Android's screen with it
NO_WINDOW = 3       # a tapped app has its window within a second; later than this, look whether Android can show one at all
HELD = "/run/rime-android-awake"
IN_CLOSE_WRITE, IN_MOVED_TO = 0x8, 0x80


def waydroid(*command, wait=30):
    """What it printed, or None when it failed or did not answer."""
    try:
        done = subprocess.run(["waydroid", *command], capture_output=True, text=True, timeout=wait, check=False)
    except subprocess.TimeoutExpired:
        return None
    if done.returncode:
        print("waydroid", *command[:2], "failed:", done.stderr[-300:], file=sys.stderr, flush=True)
    return done.stdout.replace("\r", "") if done.returncode == 0 else None


def cgroup():
    found = glob.glob("/sys/fs/cgroup/lxc.payload.waydroid*") + glob.glob("/sys/fs/cgroup/**/lxc.payload.waydroid*",
                                                                         recursive=True)
    return found[0] if found else None


def working(messages=()):
    """Who is at work, and whether an app that receives messages is installed. At work are installed apps with a foreground
    service, and Play Store, which installs with one. Android's own parts don't count: some could hold one for good. No answer counts as at work, because a lost trip is worse than some power."""
    installed = waydroid("shell", "--", "pm", "list", "packages", "-3")
    services = waydroid("shell", "--", "dumpsys", "activity", "services")
    if installed is None or services is None or "ACTIVITY MANAGER SERVICES" not in services:
        return ["an unknown app"], False
    installed = {line.removeprefix("package:").strip() for line in installed.splitlines()}
    count = installed | {"com.android.vending"}
    apps = set()
    for record in services.split("* ServiceRecord{")[1:]:
        app = re.match(r"\S+ u\d+ ([\w.]+)/", record)
        if app and app[1] in count and "isForeground=true" in record:
            apps.add(app[1])
    return sorted(apps), not installed.isdisjoint(messages)


def installing(apk):
    """An APK opened in Rime lies here until Android has taken it. An hour later it is one that was left behind."""
    try:
        return time.time() - os.lstat(apk).st_mtime < 3600
    except OSError:
        return False


@contextlib.contextmanager
def let_go(path=HELD):
    """Whether nothing keeps Android awake on purpose, as an install does (rime-android-pm). Until this ends nothing can start to."""
    with open(os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600), "w") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def wake(folder):
    """At once through the kernel, because a person is waiting; then through Waydroid, which keeps its own record of it."""
    with open(folder + "/cgroup.freeze", "w") as file:
        file.write("0")
    waydroid("container", "unfreeze")


def tell_battery(supplies="/sys/class/power_supply"):
    """Has the kernel announce the battery anew. Android reads it at each announcement, and while it was paused and the phone
    slept there was none: the gauge counts on in silence then."""
    for kind in glob.glob(supplies + "/*/type"):
        with contextlib.suppress(OSError):
            with open(kind) as file:
                if file.read().strip() != "Battery":
                    continue
            with open(os.path.dirname(kind) + "/uevent", "w") as file:
                file.write("change")


def of_android(name):
    return name.lower().startswith("waydroid")


class Front:
    """The shell's file, and a descriptor that becomes readable when it changes."""

    def __init__(self, folder):
        self.path, self.watch = folder + "/front", None
        libc = ctypes.CDLL(None, use_errno=True)
        watch = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if watch >= 0 and libc.inotify_add_watch(watch, folder.encode(), IN_CLOSE_WRITE | IN_MOVED_TO) >= 0:
            self.watch = watch

    def read(self):
        """The app id, "" for none, or None when the shell does not say."""
        if self.watch is None:
            return None
        try:
            os.read(self.watch, 1 << 16)
        except BlockingIOError:
            pass
        try:
            # The folder is the user's and this is root: no link is followed, and nothing but a plain file is opened.
            file = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return None
        try:
            return os.read(file, 256).decode(errors="replace").strip()
        except OSError:
            return None
        finally:
            os.close(file)


class Awake:
    """Holds off the phone's own sleep. logind lets go by itself when this program ends, because the pipe does."""

    def __init__(self):
        self.holder = None

    def hold(self, wanted):
        if wanted and self.holder is None:
            # "sleep" and not "idle", which would keep the screen on as well.
            self.holder = subprocess.Popen(["systemd-inhibit", "--what=sleep", "--mode=block", "--who=Android",
                                            "--why=An Android app is at work", "cat"], stdin=subprocess.PIPE)
        elif not wanted and self.holder is not None:
            self.holder.stdin.close()
            self.holder.wait()
            self.holder = None


class Rest:
    def __init__(self, folder, windows, front, apk, messages=(), push=None, awake=None, memory=None):
        self.folder, self.windows, self.front, self.apk, self.apps = folder, windows, front, apk, []
        self.messages, self.push, self.awake = messages, push, awake
        self.memory, self.receives, self.squeezed = memory or rime_memory.Memory(folder), False, False
        self.events = os.open(folder + "/cgroup.events", os.O_RDONLY)
        self.poll = select.poll()
        self.poll.register(windows.link, select.POLLIN)
        self.poll.register(self.events, select.POLLPRI)
        if front.watch is not None:
            self.poll.register(front.watch, select.POLLIN)
        self.frozen = self.look()["frozen"] == "1"
        self.app, self.late = None, math.inf    # the app without a window, and when to look into it
        self.shown, self.gone = None, 0         # the app in front with one, and until when its end is looked into
        self.closed = 0                         # when that was
        self.used, self.opened = self.in_use()
        self.due = time.monotonic() + AFTER_START
        self.stay()

    def look(self):
        os.lseek(self.events, 0, os.SEEK_SET)
        return dict(line.split() for line in os.read(self.events, 200).decode().splitlines())

    def in_use(self):
        """Whether an Android app is in front, and whether one is open at all."""
        opened, front = bool(self.windows.named(of_android)), self.front.read()
        used, before, now = opened if front is None else of_android(front), self.app, time.monotonic()
        if self.shown and not opened:       # the shell goes home then, or is about to
            self.app, self.late, self.gone, self.closed = self.shown, now + GONE, now + NO_WINDOW, now
        elif not (self.app and not opened and now < self.gone and front in ("", self.app)):
            self.app = front if used and not opened else None       # tapped, and without a window so far
            if self.app != before:
                self.late, self.gone = now + NO_WINDOW if self.app else math.inf, 0
        self.shown = front if used and opened else None
        return used, opened

    def show(self):
        """The app has no window. Most often it is only slow, or was closed."""
        lost, now = rime_mend.lost(self.folder), time.monotonic()
        # Android's screen programs die one after the other, and take a moment to come back.
        self.late = now + NO_WINDOW if lost is None else self.gone if now < self.gone and not lost else math.inf
        if lost is None and self.gone:
            if now > self.closed + GIVE_UP:
                self.late = math.inf
            else:
                self.gone = self.late + 1
                self.due = max(self.due, self.gone)
        if lost:
            app, self.gone = self.app, 0
            rime_mend.mend(app, working()[0])

    def stay(self):
        if self.awake:
            self.awake.hold(not self.frozen and not self.used)

    def rest(self):
        """Tells the memory's keeper when Android falls asleep and when it wakes."""
        if self.frozen != self.squeezed:
            self.squeezed = self.frozen
            (self.memory.paused if self.frozen else self.memory.awake)(self.poll)

    def listen(self, on):
        for source in (self.push.packets, self.push.timer) if self.push else ():
            if on:
                self.poll.register(source, select.POLLIN)
            else:
                try:
                    self.poll.unregister(source)
                except KeyError:
                    pass

    def turn(self):
        """One wait and what follows from it. False once Android is off."""
        next_look = min(self.late, math.inf if self.used or self.frozen else self.due)
        wait = min(next_look - time.monotonic(), self.memory.wait(self.opened or self.receives))
        left = None if wait == math.inf else int(max(0, wait) * 1000) + 1
        arrived = None
        for source, _ in self.poll.poll(left):
            if source == self.windows.link.fileno():
                self.windows.take()
            elif source == self.memory.short:
                self.memory.ran_short = True
            elif self.push and source in (self.push.packets.fileno(), self.push.timer):
                arrived = AFTER_PUSH if source == self.push.packets.fileno() else arrived or AFTER_CLOSE
        now = self.look()
        if now["populated"] == "0":
            return False
        woken, self.frozen = self.frozen and now["frozen"] == "0", now["frozen"] == "1"
        (used, opened), before, had = self.in_use(), self.used, self.opened
        self.used, self.opened = used, opened
        if arrived and self.frozen and not used:
            wake(self.folder)
            tell_battery()
            self.frozen = False
            self.due = time.monotonic() + arrived
        if woken:
            tell_battery()
            self.due = time.monotonic() + AFTER_WAKE
        if not self.frozen:
            self.listen(False)
        if used:
            if self.frozen:
                wake(self.folder)
            elif time.monotonic() >= self.late:
                self.show()
        elif before or had and not opened:
            self.due = time.monotonic() + (AFTER_LEAVE if opened else AFTER_CLOSE)
        elif not self.frozen and time.monotonic() >= self.late:
            self.show()
        elif not self.frozen and time.monotonic() >= self.due:
            if self.push:
                self.push.forget()      # before asking, so that nothing that comes meanwhile is missed
            said, (self.apps, receives) = self.apps, working(self.messages)
            self.apps += ["an app being installed"] if installing(self.apk) else []
            if self.apps:
                if self.apps != said:
                    print("awake for", ", ".join(self.apps), flush=True)
                self.due = time.monotonic() + BUSY_AGAIN
            elif not self.poll.poll(0):     # asking took a moment, and the person may be back
                with let_go() as free:
                    # When it is awake at the next look, somebody woke it, and that starts the time again.
                    self.frozen = free and waydroid("container", "freeze") is not None
                self.due = time.monotonic() + (AFTER_CLOSE if self.frozen else BUSY_AGAIN)
                self.receives = receives
                self.listen(self.frozen and receives)
        self.rest()
        if self.frozen and not used and self.memory.turn(opened or self.receives, self.receives, self.poll):
            return False
        self.stay()
        return True


def main():
    end = time.monotonic() + 300
    while not (folder := cgroup()) or (waydroid("shell", "--", "getprop", "sys.boot_completed") or "").strip() != "1":
        if time.monotonic() > end:
            sys.exit("Android did not finish starting")
        time.sleep(2)
    uid = int(sys.argv[1])
    messages = sys.argv[2:]
    rest = Rest(folder, rime_windows.of_session(uid), Front(f"/run/user/{uid}/rime-mobile"),
                pwd.getpwuid(uid).pw_dir + "/.local/share/waydroid/data/waydroid_tmp/base.apk",
                messages, rime_push.Push() if messages else None, Awake(), rime_memory.Memory(folder, rime_memory.pressure()))
    while rest.turn():
        pass


if __name__ == "__main__":
    try:
        main()
    except OSError:
        # Android can be stopped at any moment, and what is being read here goes with it.
        if cgroup():
            raise
