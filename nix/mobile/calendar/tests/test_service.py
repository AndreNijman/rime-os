"""Rime Calendar's service against the real Evolution Data Server and a real CalDAV server (Radicale), with made-up
calendars. Run by package.nix; by hand, with the same things on PATH:

    dbus-run-session -- python3 test_service.py
"""
import configparser
import datetime
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

# A place where the clocks change, so that a repeat has something to survive.
os.environ["TZ"] = "Australia/Sydney"
time.tzset()

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.environ["HOME"]
RUN = os.environ["XDG_RUNTIME_DIR"]
DAY = 86400_000
ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//made up//EN
BEGIN:VEVENT
UID:{uid}
DTSTAMP:20261201T000000Z
DTSTART:{start}
DTEND:{end}
SUMMARY:{title}
{more}END:VEVENT
END:VCALENDAR
""".replace("\n", "\r\n")


def at(days, hour=0, minute=0):
    d = datetime.datetime.combine(datetime.date.today() + datetime.timedelta(days=days), datetime.time(hour, minute))
    return int(d.timestamp() * 1000)


class Notes(dbus.service.Object):
    """Stands in for the shell, which shows notifications."""
    def __init__(self, bus):
        super().__init__(bus, "/org/freedesktop/Notifications", dbus.service.BusName("org.freedesktop.Notifications", bus))
        self.got = []

    @dbus.service.method("org.freedesktop.Notifications", in_signature="susssasa{sv}i", out_signature="u")
    def Notify(self, app, replaces, icon, title, body, actions, hints, timeout):
        self.got.append({"title": str(title), "body": str(body), "actions": [str(a) for a in actions], "hints": hints, "id": len(self.got) + 1})
        return dbus.UInt32(len(self.got))

    @dbus.service.signal("org.freedesktop.Notifications", signature="us")
    def ActionInvoked(self, number, action):
        pass


class Login(dbus.service.Object):
    """Stands in for logind, which holds off sleep for as long as somebody has the pipe it gave open."""
    def __init__(self, bus):
        super().__init__(bus, "/org/freedesktop/login1", dbus.service.BusName("org.freedesktop.login1", bus))
        self.asked, self.pipes = [], []

    @dbus.service.method("org.freedesktop.login1.Manager", in_signature="ssss", out_signature="h")
    def Inhibit(self, what, who, why, mode):
        self.asked.append((str(what), str(mode), time.time()))
        r, w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        self.pipes.append(r)
        try:
            return dbus.types.UnixFd(w)
        finally:
            os.close(w)

    def held(self, i):
        try:
            return os.read(self.pipes[i], 1) != b""
        except BlockingIOError:
            return True


class Client:
    def __init__(self, service):
        self.service = service
        self.s = socket.socket(socket.AF_UNIX)
        self.s.connect(RUN + "/rime-calendar.sock")
        self.s.setblocking(False)
        self.rest, self.n, self.told, self.answers = b"", 0, [], {}

    def pump(self):
        while GLib.MainContext.default().iteration(False):
            pass
        try:
            data = self.s.recv(1 << 20)
            if not data:
                raise AssertionError("the service went away")
            self.rest += data
        except BlockingIOError:
            time.sleep(0.01)
        *lines, self.rest = self.rest.split(b"\n")
        for line in map(json.loads, lines):
            if line["t"] == "answer":
                self.answers[line["n"]] = line
            else:
                self.told.append(line)

    def until(self, what, seconds=20):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            got = what()
            if got:
                return got
            if self.service.poll() is not None:
                raise AssertionError("the service ended")
            self.pump()
        raise AssertionError(f"nothing in {seconds} s; last told: {json.dumps(self.told[-2:])[:1500]}")

    def send(self, t, **m):
        self.n += 1
        self.s.sendall(json.dumps({"t": t, "n": self.n, **m}).encode() + b"\n")
        return self.n

    def ask(self, t, **m):
        n = self.send(t, **m)
        a = self.until(lambda: self.answers.pop(n, None), 40)
        return a

    def ok(self, t, **m):
        a = self.ask(t, **m)
        if not a["ok"]:
            raise AssertionError(f"{t}: {a['why']}")
        return a

    def last(self, t):
        return next((m for m in reversed(self.told) if m["t"] == t), None)

    def between(self, a, b):
        return self.ok("between", start=a, end=b)["events"]


class Service(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
        cls.notes = Notes(dbus.SessionBus())
        cls.login = Login(dbus.SessionBus())        # the tests' system bus is the same one
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(RUN + "/rime-calendar.sock")
        listener.listen()

        def give():
            os.dup2(listener.fileno(), 3)
            os.set_inheritable(3, True)
        cls.log = open(HOME + "/log", "w+")
        cls.service = subprocess.Popen(
            os.environ.get("RIME_CALENDAR", f"{sys.executable} -m rime_calendar").split() + ["daemon"], preexec_fn=give, close_fds=False,
            env={**os.environ, "LISTEN_FDS": "1", "GSETTINGS_BACKEND": "keyfile", "PYTHONPATH": os.path.dirname(HERE) + ":" + os.environ.get("PYTHONPATH", "")}, stdout=cls.log, stderr=cls.log)
        cls.c = Client(cls.service)
        try:
            cls.c.until(lambda: cls.c.last("soon"), 20)
        except BaseException:
            print(open(HOME + "/log").read(), file=sys.stderr)
            raise

    @classmethod
    def tearDownClass(cls):
        cls.service.terminate()
        cls.service.wait(10)
        cls.log.seek(0)
        said = cls.log.read()
        print("--- the service's log ---\n" + said, file=sys.stderr)
        for bad in ("Traceback", "CRITICAL", "made no sense"):
            assert bad not in said, bad

    def make(self, **m):
        given = {"calendar": "system-calendar", "title": "x", "start": at(1, 9), "end": at(1, 10), "allDay": False, "reminders": [], **m}
        return self.c.ok("save", **given)["id"]

    def on(self, title, a=0, b=60):
        return [e for e in self.c.between(at(a), at(b)) if e["title"] == title]

    def event(self, id_):
        return self.c.ok("event", id=id_)["event"]

    def change(self, id_, which="all", **m):
        e = self.event(id_)
        given = {k: e[k] for k in ("calendar", "title", "place", "notes", "start", "end", "allDay", "repeat", "until", "reminders")}
        return self.c.ok("save", id=id_, which=which, **{**given, **m})["id"]

    def test_01_a_new_event(self):
        self.c.send("app")
        seen = len(self.c.told)
        id_ = self.make(title="Robotics workshop", place="Hall 2", notes="Bring the\nbattery; and, commas", start=at(1, 16), end=at(1, 18), reminders=[10, 60])
        e = self.event(id_)
        self.assertEqual((e["title"], e["place"], e["notes"], e["reminders"], e["repeat"], e["series"]),
                         ("Robotics workshop", "Hall 2", "Bring the\nbattery; and, commas", [60, 10], "", False))
        self.assertEqual((e["start"], e["end"], e["allDay"], e["writable"]), (at(1, 16), at(1, 18), False, True))
        soon = self.c.until(lambda: any("Robotics workshop" in json.dumps(m) for m in self.c.told[seen:] if m["t"] == "soon"))
        self.assertTrue(soon)

    def test_02_change_it(self):
        id_ = self.make(title="Moves", start=at(2, 9), end=at(2, 10))
        self.change(id_, title="Moved", start=at(3, 11), end=at(3, 12), place="There")
        self.assertEqual(self.on("Moves"), [])
        e, = self.on("Moved")
        self.assertEqual((e["start"], e["end"], e["place"]), (at(3, 11), at(3, 12), "There"))
        self.change(e["id"], start=at(3), end=at(5), allDay=True)
        e, = self.on("Moved")
        self.assertEqual((e["start"], e["end"], e["allDay"]), (at(3), at(5), True))
        self.assertEqual([len(self.on("Moved", d, d + 1)) for d in (2, 3, 4, 5)], [0, 1, 1, 0])
        self.c.ok("remove", id=e["id"], which="all")
        self.assertEqual(self.on("Moved"), [])
        self.assertFalse(self.c.ask("event", id=e["id"])["ok"])

    def test_03_a_series(self):
        self.make(title="Weekly", start=at(1, 9), end=at(1, 10), repeat="weekly")
        days = lambda: [round((e["start"] - at(0, 9)) / DAY, 2) for e in self.on("Weekly", 0, 36)]
        self.assertEqual(days(), [1, 8, 15, 22, 29])
        second = self.on("Weekly")[1]
        self.assertTrue(self.event(second["id"])["series"])
        # this one only
        self.change(second["id"], "this", start=at(9, 14), end=at(9, 15))
        self.assertEqual(days(), [1, 9.21, 15, 22, 29])
        again = self.on("Weekly")[1]
        self.assertEqual(self.event(again["id"])["repeat"], "")
        self.change(again["id"], "this", title="Weekly", start=at(10, 14), end=at(10, 15))
        self.assertEqual(days(), [1, 10.21, 15, 22, 29])
        # one gone
        self.c.ok("remove", id=self.on("Weekly")[2]["id"], which="this")
        self.assertEqual(days(), [1, 10.21, 22, 29])
        # this one and all after it
        self.change(self.on("Weekly")[2]["id"], "later", title="Later")
        self.assertEqual((days(), len(self.on("Later", 0, 36))), ([1, 10.21], 2))
        # all, seen from the second
        self.change(self.on("Later")[1]["id"], "all", start=at(30, 9, 30), end=at(30, 10, 30))
        self.assertEqual([e["start"] for e in self.on("Later", 0, 36)], [at(23, 9, 30), at(30, 9, 30)])
        self.c.ok("remove", id=self.on("Later")[1]["id"], which="later")
        self.assertEqual(len(self.on("Later")), 1)
        self.c.ok("remove", id=self.on("Weekly")[0]["id"], which="all")
        self.assertEqual(self.on("Weekly"), [])

    def test_03_b_the_clocks_change(self):
        self.make(title="Half the year", start=at(1, 9), end=at(1, 10), repeat="weekly")
        found = self.on("Half the year", 0, 366)
        self.assertGreater(len(found), 51)
        self.assertEqual({datetime.datetime.fromtimestamp(e["start"] / 1000).strftime("%a %H:%M") for e in found},
                         {datetime.datetime.fromtimestamp(at(1, 9) / 1000).strftime("%a %H:%M")})
        self.assertEqual(len({time.localtime(e["start"] / 1000).tm_isdst for e in found}), 2)
        self.c.ok("remove", id=found[0]["id"], which="all")

    def test_04_every_repeat_comes_back_as_it_was_set(self):
        for repeat in ("daily", "weekdays", "weekly", "fortnightly", "monthly", "yearly"):
            until = (datetime.date.today() + datetime.timedelta(days=20)).isoformat()
            e = self.event(self.make(title="R " + repeat, repeat=repeat, until=until))
            self.assertEqual((e["repeat"], e["until"]), (repeat, until))
        self.assertEqual(len(self.on("R daily")), 20)
        e = self.on("R daily")[4]
        self.change(e["id"], "all", repeat="", until="")
        self.assertEqual(len(self.on("R daily")), 1)

    def test_05_until_and_nonsense(self):
        for wrong in ({"end": at(1, 8)}, {"repeat": "daily", "until": "2020-01-01"}):
            a = self.c.ask("save", calendar="system-calendar", title="Never", start=at(1, 9), allDay=False, **{"end": at(1, 10), **wrong})
            self.assertFalse(a["ok"])
        self.assertEqual(self.on("Never"), [])
        self.assertFalse(self.c.ask("what")["ok"])

    def test_06_calendars(self):
        new = self.c.ok("new_calendar", name="School")["id"]
        listed = self.c.until(lambda: next((c for c in (self.c.last("calendars") or {}).get("calendars", []) if c["id"] == new and c["writable"]), None))
        self.assertEqual((listed["name"], listed["kind"], listed["removable"], listed["shown"]), ("School", "phone", True, True))
        id_ = self.make(title="Exam", start=at(4), end=at(5), allDay=True, repeat="yearly")
        self.change(id_, calendar=new)
        e, = self.on("Exam")
        self.assertEqual((e["calendar"], self.event(e["id"])["repeat"]), (new, "yearly"))
        self.c.ok("show", id=new, on=False)
        self.c.until(lambda: self.on("Exam") == [])
        self.c.ok("show", id=new, on=True)
        self.c.until(lambda: len(self.on("Exam")) == 1)
        self.c.ok("remove_calendar", id=new)
        self.c.until(lambda: self.on("Exam") == [])
        self.assertFalse(self.c.ask("remove_calendar", id="system-calendar")["ok"])

    def test_07_search(self):
        self.make(title="Dentist, at last", place="Main Street", start=at(12, 9), end=at(12, 10))
        for words in ("dentist", "main street", 'last "main'):
            self.assertIn("Dentist, at last", [e["title"] for e in self.c.ok("search", text=words)["events"]], words)
        self.assertEqual(self.c.ok("search", text="nothing like it")["events"], [])

    def test_08_a_file(self):
        path = HOME + "/a file.ics"
        with open(path, "w") as f:
            f.write(ICS.format(uid="file-1", start=time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(at(6, 12) / 1000)),
                               end=time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(at(6, 13) / 1000)), title="From a file", more=""))
        self.c.ok("offer", path=path)
        self.c.send("app")
        offer = self.c.until(lambda: self.c.last("open"))["offer"]
        self.assertEqual((offer["count"], offer["events"][0]["title"], offer["events"][0]["start"]), (1, "From a file", at(6, 12)))
        for _ in range(2):      # twice is still one
            self.assertEqual(self.c.ok("take", path=path, calendar="system-calendar")["count"], 1)
        self.assertEqual(len(self.on("From a file")), 1)
        # The home screen asks for an event by its id.
        id_ = self.on("From a file")[0]["id"]
        self.c.ok("open", id=id_)
        self.assertTrue(self.c.until(lambda: self.c.last("open")["id"] == id_))
        self.assertFalse(self.c.ask("open", id="nothing")["ok"])
        self.assertFalse(self.c.ask("take", path="/etc/passwd", calendar="system-calendar")["ok"])

    def test_09_reminders(self):
        """One is posted when it is due, from a timer that is set for it, and again after a snooze."""
        soon = int(time.time()) + 64
        id_ = self.make(title="Reminded", place="Room 3", start=soon * 1000, end=(soon + 3600) * 1000, reminders=[1])
        # One day of a series, moved to now.
        self.make(title="Every day", start=(soon - 86400 + 7200) * 1000, end=(soon - 86400 + 9000) * 1000, repeat="daily", reminders=[1])
        today = next(e for e in self.on("Every day", -1, 3) if e["start"] > soon * 1000)
        self.change(today["id"], "this", title="Moved", start=soon * 1000, end=(soon + 600) * 1000)
        posted = lambda title: [n for n in self.notes.got if n["title"] == title]
        note = self.c.until(lambda: next(iter(posted("Reminded")), None), 15)
        self.assertLess(abs(time.time() - (soon - 60)), 2.5)
        self.assertRegex(note["body"], r"^\d+:\d\d.*Room 3$")
        self.assertEqual(note["actions"][::2], ["default", "snooze"])
        self.c.until(lambda: posted("Moved"), 5)
        # Sleep was held off from before it was shown, and is let go again.
        self.assertEqual(self.login.asked[-1][:2], ("idle", "block"))
        self.c.until(lambda: not any(self.login.held(i) for i in range(len(self.login.pipes))), 8)
        self.assertEqual((len(posted("Reminded")), len(posted("Moved"))), (1, 1))
        self.c.send("app")
        seen = len(self.c.told)
        self.notes.ActionInvoked(note["id"], "default")
        self.c.until(lambda: any(m["t"] == "open" and self.event(m["id"])["title"] == "Reminded" for m in self.c.told[seen:]))

        def snoozed():      # what is kept of it, so that it survives a restart
            kept = configparser.ConfigParser(interpolation=None)
            kept.read(os.environ["XDG_CONFIG_HOME"] + "/glib-2.0/settings/keyfile")
            return "Reminded" in kept.get("org/gnome/evolution-data-server/calendar", "reminders-snoozed", fallback="")
        self.assertFalse(snoozed())
        self.notes.ActionInvoked(note["id"], "snooze")
        self.c.until(snoozed, 5)
        self.c.ok("remove", id=id_, which="all")

    def test_10_caldav(self):
        """An account on a server: found, read, written to, changed by somebody else, answered, and away again."""
        folder = tempfile.mkdtemp()
        with open(folder + "/users", "w") as f:
            f.write("sam@example.org:secret\n")
        with open(folder + "/config", "w") as f:
            f.write(f"[server]\nhosts = 127.0.0.1:5232\n[auth]\ntype = htpasswd\nhtpasswd_filename = {folder}/users\nhtpasswd_encryption = plain\ndelay = 0\n[storage]\nfilesystem_folder = {folder}/data\n")
        server = subprocess.Popen(["radicale", "-C", folder + "/config"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(server.kill)
        curl = lambda *a: subprocess.run(["curl", "-sf", "-u", "sam@example.org:secret", "--retry", "20", "--retry-connrefused", "--retry-delay", "1", *a], check=True, capture_output=True, text=True).stdout
        base = "http://127.0.0.1:5232/sam@example.org/work/"
        curl("-X", "MKCOL", "-H", "Content-Type: application/xml", "--data",
             '<?xml version="1.0"?><mkcol xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav"><set><prop><resourcetype><collection/><C:calendar/></resourcetype>'
             '<C:supported-calendar-component-set><C:comp name="VEVENT"/></C:supported-calendar-component-set><displayname>Work</displayname></prop></set></mkcol>', base)
        put = lambda uid, title, day, more="": subprocess.run(
            ["curl", "-sf", "-u", "sam@example.org:secret", "-X", "PUT", "-H", "Content-Type: text/calendar", "--data-binary", "@-", base + uid + ".ics"], check=True, text=True,
            input=ICS.format(uid=uid, title=title, more=more, start=time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(at(day, 10) / 1000)), end=time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(at(day, 11) / 1000))))
        put("s1", "Stand-up", 2, "ORGANIZER;CN=Kim:mailto:kim@example.org\r\nATTENDEE;CN=Kim;PARTSTAT=ACCEPTED:mailto:kim@example.org\r\nATTENDEE;CN=Sam;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:sam@example.org\r\n")

        a = self.c.ask("caldav", server="http://127.0.0.1:5232", user="sam@example.org", password="wrong")
        self.assertEqual((a["ok"], a["why"]), (False, "That name or password isn't right"))
        self.assertFalse(self.c.ask("caldav", server="not an address", user="a", password="b")["ok"])
        account = self.c.ok("caldav", server="http://127.0.0.1:5232", user="sam@example.org", password="secret")["id"]
        work = self.c.until(lambda: next((c for c in self.c.last("calendars")["calendars"] if c["account"] == account and c["writable"]), None), 40)
        self.assertEqual((work["name"], work["kind"], work["removable"]), ("Work", "online", False))
        e = self.c.until(lambda: next(iter(self.on("Stand-up")), None), 40)
        self.assertEqual((e["start"], e["end"]), (at(2, 10), at(2, 11)))
        self.assertEqual((e["answer"], [g["name"] for g in self.event(e["id"])["guests"]]), ("none", ["Kim", "Sam"]))
        self.c.ok("answer", id=e["id"], answer="yes", which="all")
        self.assertEqual(self.on("Stand-up")[0]["answer"], "yes")
        self.c.until(lambda: "PARTSTAT=ACCEPTED" in next(l for l in curl(base + "s1.ics").replace("\r\n ", "").splitlines() if "sam@example.org" in l), 20)
        self.make(calendar=work["id"], title="From the phone", start=at(3, 10), end=at(3, 11), repeat="weekly")
        self.c.until(lambda: "From the phone" in curl("-X", "REPORT", "-H", "Depth: 1", "-H", "Content-Type: application/xml", "--data",
                     '<?xml version="1.0"?><C:calendar-query xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav"><prop><C:calendar-data/></prop><C:filter><C:comp-filter name="VCALENDAR"/></C:filter></C:calendar-query>', base))
        put("s2", "Set elsewhere", 4)
        time.sleep(1)
        self.c.ok("refresh")
        self.c.until(lambda: self.on("Set elsewhere"), 90)
        # With the server gone it is all still there.
        server.kill()
        server.wait()
        self.assertEqual(len(self.on("Stand-up")), 1)
        self.c.ok("remove_calendar", id=account)
        self.c.until(lambda: self.on("Stand-up") == [])

    def test_11_google_page(self):
        """The page it would open. Nobody signs in here."""
        self.assertFalse(self.c.ask("google_start", user="nobody")["ok"])
        page = self.c.ok("google_start", user="someone@example.org")["address"]
        self.assertTrue(page.startswith("https://accounts.google.com/o/oauth2/v2/auth?response_type=code&client_id="), page)
        self.assertIn("scope=https%3A%2F%2Fwww.googleapis.com%2Fauth%2Fcalendar", page)
        self.assertNotIn("mail.google.com", page)
        came = "com.googleusercontent.apps.x:/oauth2redirect?error=access_denied"
        self.assertEqual(self.c.ask("google_end", address=came)["why"], "That isn't the sign-in this phone started")
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(page).query)["state"][0]
        a = self.c.ask("google_end", address=came + "&state=" + state)
        self.assertEqual((a["ok"], a["why"]), (False, "Google didn't let Calendar in"))
        self.c.send("app")
        self.c.until(lambda: self.c.last("open") and self.c.last("open")["offer"] == {"why": "Google didn't let Calendar in"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
