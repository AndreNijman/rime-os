"""rime-calendar: the calendar's data and reminders, for Rime Calendar and for Rime Shell. docs/nixos/calendar.md.

    rime-calendar               what is on in the next seven days
    rime-calendar open FILE     an .ics file, or the address a sign-in ends at
    rime-calendar event ID      bring the app up on one event
    rime-calendar daemon        the user service

The service answers on $XDG_RUNTIME_DIR/rime-calendar.sock, one JSON object to a line.
"""
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import time
import traceback


def socket_path():
    return os.path.join(os.environ.get("XDG_RUNTIME_DIR", "."), "rime-calendar.sock")


def client(argv):
    s = socket.socket(socket.AF_UNIX)
    try:
        s.connect(socket_path())
    except OSError as e:
        sys.exit(f"rime-calendar: the service isn't running ({e.strerror})")
    lines = s.makefile("rw", encoding="utf-8")

    def ask(**m):
        lines.write(json.dumps({"n": 1, **m}) + "\n")
        lines.flush()
        for line in lines:
            m = json.loads(line)
            if m.get("t") == "answer" and m["n"] == 1:
                return m if m["ok"] else sys.exit(f"rime-calendar: {m['why']}")
        sys.exit("rime-calendar: the service went away")

    if argv[:1] == ["open"] and len(argv) == 2:
        what = argv[1]
        if ":/" in what and not what.startswith("file:"):
            ask(t="google_end", address=what)
        else:
            from urllib.parse import unquote, urlsplit
            path = os.path.abspath(unquote(urlsplit(what).path) if what.startswith("file:") else what)
            ask(t="offer", path=path)
        return
    if argv[:1] == ["event"] and len(argv) == 2:
        ask(t="open", id=argv[1])
        return
    if argv:
        sys.exit(__doc__)
    day = time.strptime(time.strftime("%Y-%m-%d"), "%Y-%m-%d")
    start = int(time.mktime(day))
    for e in ask(t="between", start=start * 1000, end=(start + 7 * 86400) * 1000)["events"]:
        t = time.localtime(e["start"] / 1000)
        print(time.strftime("%a %d %b", t), "all day" if e["allDay"] else time.strftime("%H:%M  ", t), e["title"], sep="  ")


def daemon():
    import gi
    gi.require_version("EDataServer", "1.2")
    from gi.repository import EDataServer, Gio, GLib

    from .accounts import Accounts
    from .calendars import Calendars, log
    from .events import Wrong
    from .reminders import Reminders

    if os.environ.get("LISTEN_FDS") != "1":
        sys.exit("rime-calendar daemon is started by its systemd socket")
    Hub(Accounts, Calendars, Reminders, Wrong, log, EDataServer, Gio, GLib).run()


class Hub:
    AHEAD = 8       # days the shell's card and the service itself look ahead
    LONGEST = 1 << 20

    def __init__(self, Accounts, Calendars, Reminders, Wrong, log, EDataServer, Gio, GLib):
        self.Wrong, self.log, self.Gio, self.GLib = Wrong, log, Gio, GLib
        self.registry = EDataServer.SourceRegistry.new_sync(None)
        self.calendars = Calendars(self.registry, self.changed)
        self.accounts = Accounts(self.registry)
        self.clients = {}           # connection: {"range": (start, end) or None, "app": bool, "told": {}}
        self.opening = None         # what the app is to show when it comes
        self.waiting = set()        # what changed and has not been told yet
        self.soon = None
        self.loop = GLib.MainLoop()
        self.reminders = Reminders(self.registry, self.calendars, self.open_app, lambda: self.changed("day"))

    def run(self):
        Gio, GLib = self.Gio, self.GLib
        service = Gio.SocketService.new()
        service.add_socket(Gio.Socket.new_from_fd(3), None)
        service.connect("incoming", self.joined)
        service.start()
        system = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        system.signal_subscribe("org.freedesktop.timedate1", "org.freedesktop.DBus.Properties", "PropertiesChanged", None, None,
                                Gio.DBusSignalFlags.NONE, lambda *_: self.rezoned())
        system.signal_subscribe("org.freedesktop.login1", "org.freedesktop.login1.Manager", "PrepareForSleep", None, None,
                                Gio.DBusSignalFlags.NONE, self.slept)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, self.loop.quit)
        self.changed("calendars")
        self.loop.run()
        os._exit(0)     # not after a server that takes its time

    # ── What happens by itself ──────────────────────────────────────────────
    def changed(self, what):
        """From any thread. Many changes at once are told once."""
        def later():
            if not self.waiting:
                self.GLib.timeout_add(120, self.tell)
            self.waiting.add(what)
            return False
        self.GLib.idle_add(later)

    def rezoned(self):
        time.tzset()
        self.calendars.rezone()
        self.reminders.rezone()
        self.changed("day")

    def slept(self, _bus, _sender, _path, _interface, _signal, body):
        # The phone is up for something else: the time to ask the servers, if they were not asked for half an hour.
        if not body.unpack()[0]:
            self.GLib.timeout_add_seconds(4, lambda: self.calendars.writes.submit(self.calendars.refresh, 1800) and False)

    def tell(self):
        waiting, self.waiting = self.waiting, set()
        if "calendars" in waiting:
            listed = self.calendars.listed()
            for c in self.clients:
                self.send(c, {"t": "calendars", **listed})
        self.calendars.reads.submit(self.read)
        return False

    def read(self):
        """In the read thread: everything that somebody is looking at, once more."""
        try:
            day = time.localtime()
            today = int(time.mktime((day.tm_year, day.tm_mon, day.tm_mday, 0, 0, 0, 0, 0, -1)))
            ranges = {(today, today + self.AHEAD * 86400)}
            ranges |= {c["range"] for c in list(self.clients.values()) if c["range"]}
            self.calendars.watch(min(r[0] for r in ranges), max(r[1] for r in ranges))
            found = {r: self.calendars.between(*r) for r in ranges}
            soon = found[today, today + self.AHEAD * 86400]
        except Exception:       # noqa: BLE001  the service goes on
            self.log(f"rime-calendar: reading failed: {traceback.format_exc()}")
            return

        def out():
            self.soon = {"t": "soon", "events": [e for e in soon if not e["cancelled"] and e["answer"] != "no"][:40]}
            for c, state in list(self.clients.items()):
                self.once(c, "soon", self.soon)
                if state["range"] in found:
                    start, end = state["range"]
                    self.once(c, "events", {"t": "events", "start": start * 1000, "end": end * 1000, "events": found[state["range"]]})
            return False
        self.GLib.idle_add(out)

    def once(self, connection, name, message):
        """Only if it is not what that one was told last."""
        told = self.clients[connection]["told"]
        if told.get(name) != message:
            told[name] = message
            self.send(connection, message)

    def open_app(self, event="", offer=None):
        """Bring the app up, on one event or on what a file holds."""
        self.opening = {"t": "open", "id": event, "offer": offer}
        there = [c for c, s in self.clients.items() if s["app"]]
        for c in there:
            self.send(c, self.opening)
        if there:
            self.opening = None
        try:
            app = self.Gio.DesktopAppInfo.new("org.rimeos.Calendar.desktop")
        except TypeError:       # PyGObject's way of saying there is none
            self.log("rime-calendar: org.rimeos.Calendar.desktop is not installed")
            return
        # Not as a child: this was started before the session had a screen, and an app outlives a restart of it.
        try:
            subprocess.Popen(["systemd-run", "--user", "--quiet", "--collect", "--slice=app.slice", *shlex.split(app.get_commandline())])
        except OSError as e:
            self.log(f"rime-calendar: the app did not start: {e}")

    # ── The socket ──────────────────────────────────────────────────────────
    def joined(self, _service, connection, _source):
        self.clients[connection] = {"range": None, "app": False, "told": {}, "out": []}
        lines = self.Gio.DataInputStream.new(connection.get_input_stream())
        self.send(connection, {"t": "calendars", **self.calendars.listed()})
        if self.soon:
            self.once(connection, "soon", self.soon)
        self.listen(connection, lines)
        return True

    def listen(self, connection, lines):
        def got(stream, result):
            try:
                line, _ = stream.read_line_finish_utf8(result)
            except self.GLib.Error:
                line = None
            if line is None or len(line) > self.LONGEST:
                self.left(connection)
                return
            try:
                self.asked(connection, json.loads(line))
            except (ValueError, KeyError, TypeError) as e:
                self.log(f"rime-calendar: a message on the socket made no sense: {e!r}")
            self.listen(connection, lines)
        lines.read_line_async(self.GLib.PRIORITY_DEFAULT, None, got)

    def left(self, connection):
        if self.clients.pop(connection, None):
            connection.close_async(self.GLib.PRIORITY_DEFAULT, None, None)

    def send(self, connection, message):
        queue = self.clients[connection]["out"]
        queue.append(self.GLib.Bytes.new((json.dumps(message, ensure_ascii=False) + "\n").encode()))
        if len(queue) == 1:
            self.write(connection)

    def write(self, connection):
        def done(stream, result):
            try:
                wrote = stream.write_bytes_finish(result)
            except self.GLib.Error:
                self.left(connection)
                return
            if connection not in self.clients:
                return
            queue = self.clients[connection]["out"]
            first = queue[0]
            if wrote < first.get_size():
                queue[0] = self.GLib.Bytes.new(first.get_data()[wrote:])
            else:
                queue.pop(0)
            if queue:
                self.write(connection)
        connection.get_output_stream().write_bytes_async(self.clients[connection]["out"][0], self.GLib.PRIORITY_DEFAULT, None, done)

    def asked(self, connection, m):
        n, c, a = m.get("n", 0), self.calendars, self.accounts

        def answer(ok, why="", **more):
            def out():
                if connection in self.clients:
                    self.send(connection, {"t": "answer", "n": n, "ok": ok, "why": why, **more})
                return False
            self.GLib.idle_add(out)

        def do(pool, name, work):
            """`work` in a thread, its result as `name` in the answer."""
            def run():
                try:
                    result = work()
                    answer(True, **({name: result} if name else {}))
                except self.Wrong as e:
                    answer(False, str(e))
                except self.GLib.Error as e:
                    self.log(f"rime-calendar: {m['t']}: {e.message}")
                    answer(False, e.message)
                except Exception:       # noqa: BLE001  the asker is told, and the service goes on
                    self.log(f"rime-calendar: {m["t"]}: {traceback.format_exc()}")
                    answer(False, "Something went wrong in the calendar service")
            pool.submit(run)

        def new(work):
            """An added calendar or account is read from at once."""
            def run():
                uid = work()
                self.changed("calendars")
                return uid
            return run

        def aloud(work):
            """Asked for from outside the app, where nobody would read why it failed."""
            def run():
                try:
                    return work()
                except (self.Wrong, self.GLib.Error) as e:
                    why = str(e) if isinstance(e, self.Wrong) else e.message
                    self.GLib.idle_add(self.open_app, "", {"why": why})
                    raise
            return run

        state = self.clients[connection]
        match m["t"]:
            case "app":         # the app itself: it is told what to open
                state["app"] = True
                if self.opening:
                    self.send(connection, self.opening)
                    self.opening = None
                c.writes.submit(c.refresh, 300)
            case "watch":
                state["range"] = (int(m["start"]) // 1000, int(m["end"]) // 1000) if m.get("end") else None
                state["told"].pop("events", None)
                if state["range"]:
                    c.reads.submit(self.read)
            case "between":
                do(c.reads, "events", lambda: c.between(int(m["start"]) // 1000, int(m["end"]) // 1000))
            case "event":
                do(c.reads, "event", lambda: c.details(m["id"]))
            case "open":
                def show():
                    c.details(m["id"])      # or says that it is gone
                    self.GLib.idle_add(self.open_app, m["id"])
                do(c.reads, "", show)
            case "search":
                do(c.reads, "events", lambda: c.search(m["text"]))
            case "save":
                do(c.writes, "id", lambda: c.save(m))
            case "remove":
                do(c.writes, "", lambda: c.remove(m["id"], m["which"]))
            case "answer":
                do(c.writes, "", lambda: c.answer(m["id"], m["answer"], m["which"]))
            case "take":
                do(c.writes, "count", lambda: c.take(read_file(m["path"], self.Wrong), m["calendar"]))
            case "offer":
                do(c.reads, "", aloud(lambda: self.offer(m["path"])))
            case "refresh":
                do(c.writes, "", lambda: c.refresh(5))
            case "show":
                do(c.writes, "", lambda: c.show(m["id"], bool(m["on"])))
            case "prefer":
                do(c.writes, "", new(lambda: c.prefer(m["id"])))
            case "new_calendar":
                do(c.writes, "id", new(lambda: a.local(m["name"])))
            case "link":
                do(c.writes, "id", new(lambda: a.link(m["address"], m.get("name", ""))))
            case "caldav":
                do(c.writes, "id", new(lambda: a.caldav(m["server"], m["user"], m["password"])))
            case "google_start":
                do(c.writes, "address", lambda: a.google_start(m["user"]))
            case "google_end":
                def end():
                    uid = a.google_end(m["address"])
                    self.GLib.idle_add(self.open_app)
                    return uid
                do(c.writes, "id", aloud(new(end)))
            case "remove_calendar":
                do(c.writes, "", new(lambda: a.remove(m["id"])))
            case _:
                answer(False, "The calendar service doesn't know that")

    def offer(self, path):
        from .calendars import parse
        from .events import brief
        found, _zones = parse(read_file(path, self.Wrong))
        # Its times are read in the zones it brings.
        events = [brief("", p, p.get_dtstart(), p.get_dtend(), "") for p in found]
        self.GLib.idle_add(self.open_app, "", {"path": path, "events": sorted(events, key=lambda e: e["start"])[:200], "count": len(events)})


def read_file(path, Wrong):
    try:
        if os.path.getsize(path) > 20 << 20:
            raise Wrong("That file is too large")
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError as e:
        raise Wrong(f"That file can't be read: {e.strerror}") from e


def main():
    if sys.argv[1:] == ["daemon"]:
        daemon()
    else:
        client(sys.argv[1:])


if __name__ == "__main__":
    main()
