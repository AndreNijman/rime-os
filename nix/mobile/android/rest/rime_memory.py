"""What a paused Android holds in memory, and how it gives that up.

A frozen program keeps all its memory, about 2 GB for the whole of Android. A minute after the pause most of Android's own
memory goes into the phone's compressed swap, coldest first; what a waking app needs comes back page by page. When the phone
runs short, the rest follows, and if that is not enough, Android is stopped: it is what nobody is looking at. Unused for long
and without an open app, it is stopped anyway. The kernel says when memory is short, so nothing polls. Standard library only."""
import contextlib
import math
import os
import select
import time

import rime_mend

SQUEEZE_AFTER = 60      # seconds paused: going back to an app soon after leaving it is common, and costs nothing until then
SQUEEZE = 0.75          # how much of Android's own memory goes then. On the 7a more only comes back at the next tap
STEP = 8 << 20          # bytes at a time, about 50 ms on the 7a: a tap has to get through in between
SHORT, SCARCE = 1000, 750       # MB still to be had: squeeze all of it, stop Android. Well before an open app has to go
LET_GO_AFTER = 3600     # seconds paused with no app open
PRESSURE = "some 200000 2000000"        # programs waited for memory for 0.2 s within 2 s


def table(path):
    with open(path) as file:
        return {line.split()[0].rstrip(":"): int(line.split()[1]) for line in file if len(line.split()) > 1}


def pressure(path="/proc/pressure/memory"):
    """A descriptor that polls with POLLPRI when programs have to wait for memory, or None."""
    try:
        source = os.open(path, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
        os.write(source, PRESSURE.encode() + b"\0")
        return source
    except OSError as problem:
        print("no word from the kernel about short memory:", problem, flush=True)
        return None


def clock():
    """Counts on while the phone sleeps."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


class Memory:
    def __init__(self, folder, short=None, meminfo="/proc/meminfo"):
        self.folder, self.short, self.meminfo = folder, short, meminfo
        self.squeeze_at = self.let_go_at = math.inf
        self.ran_short = False

    def paused(self, poll):
        self.squeeze_at, self.let_go_at, self.ran_short = clock() + SQUEEZE_AFTER, clock() + LET_GO_AFTER, False
        if self.short is not None:
            poll.register(self.short, select.POLLPRI)

    def awake(self, poll):
        self.squeeze_at = self.let_go_at = math.inf
        if self.short is not None:
            with contextlib.suppress(KeyError):
                poll.unregister(self.short)

    def wait(self, keep):
        """Seconds until there is something to do. keep: Android has to stay, for messages or for an open app."""
        return min(self.squeeze_at, math.inf if keep else self.let_go_at) - clock()

    def free(self):
        return table(self.meminfo)["MemAvailable"] // 1024

    def squeeze(self, share, poll):
        """Until that share of Android's own memory is in swap, or something else happens."""
        self.squeeze_at = math.inf
        try:
            with open(self.folder + "/memory.swap.current") as file:
                gone = int(file.read())
            left = int((table(self.folder + "/memory.stat")["anon"] + gone) * share) - gone
            while left > 0 and not [source for source, _ in poll.poll(0) if source != self.short]:
                # Only programs' own memory: the cache of Android's files is free for the taking already, and quickens a tap.
                with open(self.folder + "/memory.reclaim", "w") as file:
                    file.write(f"{min(left, STEP)} swappiness=max")
                left -= STEP
        except (OSError, KeyError):     # no more to be had, no swap, or a kernel that does not count memory
            pass

    def turn(self, keep, receives, poll):
        """Called at every turn while Android is paused. True when Android was stopped."""
        if self.ran_short:
            self.ran_short = False
            if self.free() < SHORT:
                self.squeeze(1, poll)
                if self.free() < SCARCE:
                    print("the phone is short of memory: Android stops", flush=True)
                    # At once. What tidies up after it needs memory itself.
                    with contextlib.suppress(OSError):
                        with open(self.folder + "/cgroup.kill", "w") as file:
                            file.write("1")
                    rime_mend.stop()
                    if receives:
                        rime_mend.tell("Android was stopped because the phone ran short of memory. Messages for Android apps "
                                       "arrive again once you open one.")
                    return True
        elif clock() >= self.squeeze_at:
            self.squeeze(SQUEEZE, poll)
        elif not keep and clock() >= self.let_go_at:
            print("nobody has used Android for a while: it stops", flush=True)
            rime_mend.stop()
            return True
        return False
