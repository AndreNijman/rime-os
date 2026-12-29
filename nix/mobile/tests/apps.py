"""Open each of the phone's apps at the phone's size, measure its window and take its picture.

apps.py <apps.json: job -> launcher> <files to open> <output directory>

An app gets the space between Rime Shell's status bar and its bottom strip, then the space left when the on-screen
keyboard is up. It fits when the window it draws is no bigger than the one it was given: GTK, Qt and Firefox all draw
past the screen's edge when their contents need more room. The sizes come from the app's own Wayland messages.
"""
import concurrent.futures
import json
import os
import pathlib
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from PIL import Image

SCALE, WIDTH, HEIGHT = 2.5, 1080, 2400
# Rime Shell's bars and on-screen keyboard, in logical pixels.
TOP, BOTTOM, KEYBOARD = 42, 30, 234

# Rime Shell's list of what its back swipe sends each app, by window id (apps.nix). Anything else gets Alt+Left.
BACK = {}
for f in sorted(pathlib.Path("/etc/xdg/rime-shell/mobile-back.d").glob("*.json")):
    BACK |= json.loads(f.read_text())
# Every window id that turned up. The permission question comes late or not at all, so nothing waits for it.
SEEN = {"xdg-desktop-portal-gtk"}

# Files opened by type, which also proves the type goes to the app of that job.
OPENS = {"photos": "photo.png", "videos": "clip.webm", "music": "song.flac", "documents": "page.pdf", "browser": "page.html"}

RC = """<?xml version="1.0"?>
<labwc_config>
  <core><decoration>server</decoration><gap>0</gap></core>
  <margin top="{top}" bottom="{bottom}" left="0" right="0"/>
  <windowRules>
    <windowRule identifier="*" type="normal" serverDecoration="no"><action name="Maximize"/></windowRule>
  </windowRules>
</labwc_config>
"""

PAGE = """<!doctype html><meta name=viewport content="width=device-width"><title>Rime</title>
<h1>Rime Mobile</h1><p>A page with <a href="#">a link</a> and a field.</p><input placeholder="Type here">"""


def pdf(text):
    stream = f"BT /F1 36 Tf 72 700 Td ({text}) Tj ET".encode()
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>stream\n%s\nendstream" % (len(stream), stream),
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj%s endobj\n" % (n, body)
    xref = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer<</Size 6/Root 1 0 R>>startxref\n%d\n%%%%EOF" % xref


def launch(path):
    """The command Rime Shell runs for a launcher: its Exec line without the %-codes."""
    line = next(l for l in pathlib.Path(path).read_text().splitlines() if l.startswith("Exec="))
    return [w for w in shlex.split(line[5:]) if not re.fullmatch("%[a-zA-Z]", w)]


def tool(name):
    """One of the check's own programs, which the phone may not have."""
    return shutil.which(name) or name


def windows(log):
    """The app's windows from its Wayland messages: app id, size asked of it, size drawn, smallest size it accepts."""
    surfaces, found = {}, {}
    for line in log.splitlines():
        if m := re.search(r"-> xdg_surface[#@](\d+)\.get_toplevel\(new id xdg_toplevel[#@](\d+)\)", line):
            w = {"id": "", "asked": (0, 0), "drawn": (0, 0), "min": (0, 0), "open": True}
            surfaces[m[1]] = found[m[2]] = w
            found[f"{m[2]}/{len(found)}"] = w
        elif m := re.search(r"xdg_toplevel[#@](\d+)\.(\w+)\((.*)\)", line):
            w = found.get(m[1])
            if w is None:
                continue
            numbers = [int(n) for n in re.findall(r"-?\d+", m[3])[:2]]
            if m[2] == "set_app_id":
                w["id"] = m[3].strip('"')
            elif m[2] == "configure":
                w["asked"] = tuple(numbers)
            elif m[2] == "set_min_size":
                w["min"] = tuple(numbers)
            elif m[2] == "destroy":
                w["open"] = False
        elif m := re.search(r"-> xdg_surface[#@](\d+)\.set_window_geometry\((-?\d+), (-?\d+), (\d+), (\d+)\)", line):
            if m[1] in surfaces:
                surfaces[m[1]]["drawn"] = (int(m[4]), int(m[5]))
    return [w for w in {id(w): w for w in found.values()}.values() if w["open"]]


class Phone:
    """One app on a phone of its own: a compositor, a session bus and a home directory."""

    def __init__(self, name, files):
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix=f"{name}-"))
        home, run, rc = self.dir / "home", self.dir / "run", self.dir / "labwc"
        for d in (home, rc):
            d.mkdir()
        run.mkdir(mode=0o700)
        for name, folder in (("photo.png", "Pictures"), ("clip.webm", "Videos"), ("song.flac", "Music"), ("page.pdf", "Documents")):
            (home / folder).mkdir()
            shutil.copy(files / name, home / folder)
        # As a login makes them, so that Files gives each folder its sign.
        (home / "Downloads").mkdir()
        (home / ".config").mkdir()
        dirs = {"DOCUMENTS": "Documents", "DOWNLOAD": "Downloads", "MUSIC": "Music", "PICTURES": "Pictures", "VIDEOS": "Videos"}
        (home / ".config/user-dirs.dirs").write_text("".join(f'XDG_{k}_DIR="$HOME/{v}"\n' for k, v in dirs.items()))
        for name in ("list.txt", "backup.sh", "budget.ods", "archive.zip"):
            (home / name).write_text("#!/bin/sh\n")
        self.rc, self.log = rc / "rc.xml", self.dir / "app.log"
        self.rc.write_text(RC.format(top=TOP, bottom=BOTTOM))
        base = {"HOME": str(home), "USER": "alice", "PATH": os.environ["PATH"], "XDG_RUNTIME_DIR": str(run)}
        # What a login on the phone exports, then what the phone's labwc session adds (rime-shell dots-extra/mobile).
        login = subprocess.run(["bash", "-c", ". /etc/set-environment; env -0"], env=base, capture_output=True, check=True).stdout
        self.env = dict(v.split("=", 1) for v in login.decode().split("\0") if "=" in v)
        self.env |= {
            # Only what the phone has, so that an app whose launcher needs more fails here too. tool() finds the check's own.
            "PATH": "/run/wrappers/bin:/run/current-system/sw/bin",
            "XDG_DATA_DIRS": "/run/current-system/sw/share",
            "XDG_CURRENT_DESKTOP": "labwc:wlroots",
            "XDG_SESSION_TYPE": "wayland",
            "QT_QPA_PLATFORM": "wayland",
            "MOZ_ENABLE_WAYLAND": "1",
            "LANG": "C.UTF-8",
            "WLR_BACKENDS": "headless",
            "WLR_RENDERER": "pixman",
            "WLR_LIBINPUT_NO_DEVICES": "1",
            # GTK picks Vulkan here, and Mesa's software Vulkan hung on Videos' first frame. OpenGL did not.
            "GSK_RENDERER": "gl",
        }
        # The user's own systemd does this at login: Rime's colours for GTK (look.nix).
        done = subprocess.run(["systemd-tmpfiles", "--user", "--create"], env=self.env, capture_output=True, text=True)
        if not (home / ".config/gtk-4.0/gtk.css").exists():
            raise RuntimeError(f"no GTK colours after login: {done.stderr}")
        self.started = []
        self.start([tool("labwc"), "-C", str(rc)], self.dir / "labwc.log")
        sockets = lambda: next((p.name for p in run.glob("wayland-*") if p.suffix != ".lock"), None)
        self.env["WAYLAND_DISPLAY"] = self.until(sockets, 20)
        self.until(lambda: self.screen(HEIGHT), 20)
        # An app the bus starts writes to the bus's log, so both share one.
        self.env["WAYLAND_DEBUG"] = "client"
        bus = f"unix:path={run}/bus"
        self.start([tool("dbus-daemon"), "--config-file=/etc/dbus-1/session.conf", "--nofork", f"--address={bus}", "--print-address"], self.log)
        self.env["DBUS_SESSION_BUS_ADDRESS"] = bus
        # It names its address once it listens. The socket's file is there a moment before that.
        self.until(lambda: f"{bus},guid=" in self.log.read_text(errors="replace"), 10)
        # A login unlocks the keyring; Mail will not start without one.
        subprocess.run(["/run/wrappers/bin/gnome-keyring-daemon", "--unlock"], env=self.env, input=b"rime", capture_output=True, timeout=30)

    def screen(self, height):
        self.space = (int(WIDTH / SCALE), int(height / SCALE) - TOP - BOTTOM)
        return self.run("wlr-randr", "--output", "HEADLESS-1", "--custom-mode", f"{WIDTH}x{height}", "--scale", str(SCALE)).returncode == 0

    def keyboard(self):
        """The keyboard takes its height off the app. A screen that much shorter asks the app for the same size."""
        if not self.screen(HEIGHT - int(KEYBOARD * SCALE)):
            raise RuntimeError("the screen did not change size")

    def back(self, app):
        """The back swipe. The first key a new keyboard sends is lost if the app has not seen that keyboard yet."""
        *held, key = BACK.get(app, "Alt+Left").split("+")
        press = [a for m in held for a in ("-M", m.lower())] + ["-k", key] + [a for m in held for a in ("-m", m.lower())]
        if self.run("wtype", "-s", "300", *press).returncode:
            raise RuntimeError(f"could not press {key}")

    def start(self, command, log):
        p = subprocess.Popen(command, env=self.env, stdout=open(log, "ab"), stderr=subprocess.STDOUT, start_new_session=True)
        self.started.append(p)
        return p

    def run(self, *command):
        quiet = {k: v for k, v in self.env.items() if k != "WAYLAND_DEBUG"}
        return subprocess.run([tool(command[0]), *command[1:]], env=quiet, capture_output=True, timeout=30)

    @staticmethod
    def until(what, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if value := what():
                return value
            time.sleep(0.1)
        raise TimeoutError(f"nothing after {seconds} s")

    def windows(self):
        return windows(self.log.read_text(errors="replace"))

    def picture(self, path):
        """The screen once it has stopped changing, or after 10 s of moving (a video does not stop)."""
        last = None
        for _ in range(10):
            time.sleep(1)
            self.run("grim", "-l", "1", str(path))
            now = path.read_bytes()
            if now == last:
                break
            last = now
        return Image.open(path).convert("RGB")

    def close(self):
        for p in reversed(self.started):
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            p.wait()
        shutil.rmtree(self.dir, ignore_errors=True)


def blank(picture):
    """Nothing drawn between the shell's bars."""
    app = picture.crop((0, int(TOP * SCALE), WIDTH, picture.height - int(BOTTOM * SCALE)))
    return len(app.resize((270, 500)).getcolors(1 << 20)) < 4


def check(name, command, files, out, launcher=None):
    problems, sizes = [], {}
    phone = Phone(name, files)
    try:
        try:
            phone.start(command, phone.log)
            phone.until(lambda: any(w["drawn"][0] for w in phone.windows()), 60)
        except TimeoutError:
            problems.append("no window in 60 s")
        except FileNotFoundError:
            problems.append(f"the phone has no {command[0]}, which its launcher runs")
        for state in ("open", "keyboard"):
            if problems:
                break
            if state == "keyboard":
                phone.keyboard()
            # Maps shows an empty window while it loads, which on a busy machine outlasts one picture.
            for _ in range(5):
                picture = phone.picture(out / f"{name}-{state}.png")
                if not blank(picture):
                    break
            left = phone.windows()
            if not left:
                problems.append(f"{state}: the window closed by itself")
                break
            SEEN.update(w["id"] for w in left)
            # The shell finds an open app's name and icon by looking for a launcher called what its window is.
            if launcher and state == "open" and launcher not in [w["id"] for w in left]:
                problems.append(f"its window is called {left[0]['id']}, and its launcher {launcher}")
            # The smallest size is what the app says it needs; the drawn one is what it did.
            for w in left:
                sizes[state] = {"id": w["id"], "given": w["asked"], "drawn": w["drawn"], "min": w["min"]}
                need = [max(a, b) for a, b in zip(w["drawn"], w["min"])]
                if need[0] > phone.space[0] or need[1] > phone.space[1]:
                    problems.append(f"{state}: needs {need[0]}x{need[1]}, has {phone.space[0]}x{phone.space[1]}")
            if blank(picture):
                problems.append(f"{state}: the window is blank")
            # Back on an app's first page must leave the app open. A file picker is a page further on, so it closes.
            if state == "open" and name != "file-picker":
                phone.back(left[-1]["id"])
                time.sleep(1.5)
                if left[0]["id"] not in [w["id"] for w in phone.windows()]:
                    problems.append("back closed the app from its first page")
                    break
        shutil.copy(phone.log, out / f"{name}.log")
    finally:
        phone.close()
    return name, sizes, problems


def buttons(files):
    """GTK's window buttons, of which the phone has none, also for an app that gets no settings from the portal."""
    phone = Phone("buttons", files)
    try:
        problems = []
        for program in ("gtk4-query-settings", "gtk-query-settings"):
            for portals in ("portals", "no-portals"):
                phone.env["GDK_DEBUG"] = portals
                said = phone.run(program, "gtk-decoration-layout").stdout.decode().strip()
                if said.split(":", 1)[-1].strip() != '"appmenu:"':
                    problems.append(f"{program} with {portals}: {said or 'no answer'}")
        return "buttons", {}, problems
    finally:
        phone.close()


def reopened(files):
    """Firefox after it was closed abruptly many times, which it takes for crashes."""
    phone = Phone("reopened", files)
    try:
        for count in (0, 20):
            before = phone.log.read_text(errors="replace").count(".get_toplevel(") if phone.log.exists() else 0
            firefox = phone.start(["firefox"], phone.log)
            try:
                phone.until(lambda: phone.log.read_text(errors="replace").count(".get_toplevel(") > before, 60)
            except TimeoutError:
                return "reopened", {}, [f"no window after {count} abrupt ends"]
            time.sleep(3)
            # To ask about Safe Mode it starts itself again, and the first process ends.
            if firefox.poll() is not None:
                return "reopened", {}, [f"asks about Safe Mode after {count} abrupt ends"]
            os.killpg(firefox.pid, signal.SIGTERM)
            firefox.wait(20)
            # Firefox reads the count only where it also finds when it last stayed open.
            for profile in pathlib.Path(phone.env["HOME"]).glob(".config/mozilla/firefox/*.default*"):
                with (profile / "prefs.js").open("a") as f:
                    f.write('user_pref("toolkit.startup.recent_crashes", 20);\n')
                    f.write(f'user_pref("toolkit.startup.last_success", {int(time.time()) - 3600});\n')
        return "reopened", {}, []
    finally:
        phone.close()


def settings(files):
    """The first app on a new session's bus asks for the settings, and waits for every portal to start. A portal that
    is on the bus before it listens costs it 25 s, but only now and then: 2 in 100 on a busy machine."""
    phone = Phone("settings", files)
    ask = ["dbus-send", "--session", "--print-reply", "--reply-timeout=5000", "--dest=org.freedesktop.portal.Desktop",
           "/org/freedesktop/portal/desktop", "org.freedesktop.portal.Settings.Read",
           "string:org.gnome.desktop.interface", "string:font-name"]

    def first(n):
        address = f"unix:path={phone.dir}/bus{n}"
        env = phone.env | {"DBUS_SESSION_BUS_ADDRESS": address}
        env.pop("WAYLAND_DEBUG")
        bus = subprocess.Popen([tool("dbus-daemon"), "--config-file=/etc/dbus-1/session.conf", "--nofork", f"--address={address}",
                                "--print-address"], env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            # As above: the socket's file is there too early.
            bus.stdout.readline()
            answer = subprocess.run([tool(ask[0]), *ask[1:]], env=env, capture_output=True, text=True)
            return "" if "Figtree" in answer.stdout else answer.stderr.strip() or answer.stdout
        finally:
            os.killpg(bus.pid, signal.SIGKILL)
            bus.wait()
            bus.stdout.close()

    try:
        with concurrent.futures.ThreadPoolExecutor(2 * (os.cpu_count() or 2)) as pool:
            wrong = [a for a in pool.map(first, range(400)) if a]
        return "settings", {}, [f"{len(wrong)} of 400 first questions failed: {wrong[0]}"] if wrong else []
    finally:
        phone.close()


def index(files):
    """The media plugins' index, made as after a login, and still the same one once each kind of media app has been open."""
    phone = Phone("index", files)
    try:
        unit = pathlib.Path("/etc/systemd/user/rime-media-index.service").read_text()
        phone.run(*re.search(r"^ExecStart=(.*)$", unit, re.M)[1].split())
        kept = lambda: [(f.name, f.stat().st_ino) for f in pathlib.Path(phone.env["HOME"]).glob(".cache/gstreamer-1.0/*")]
        made = kept()
        if not made:
            return "index", {}, ["the login makes no index of the media plugins"]
        for command in ("showtime", "g4music", "gnome-calls"):
            phone.log.write_text("")
            app = phone.start([command], phone.log)
            phone.until(lambda: any(w["drawn"][0] for w in phone.windows()), 60)
            time.sleep(1)
            os.killpg(app.pid, signal.SIGKILL)
            if kept() != made:
                return "index", {}, [f"{command} makes the media plugins' index again"]
        return "index", {}, []
    finally:
        phone.close()


def main():
    apps = json.loads(pathlib.Path(sys.argv[1]).read_text())
    files, out = pathlib.Path(sys.argv[2]).resolve(), pathlib.Path(sys.argv[3])
    (files / "page.html").write_text(PAGE)
    (files / "page.pdf").write_bytes(pdf("Rime Mobile"))
    jobs = [(job, launch(f"/run/current-system/sw/share/applications/{name}.desktop"), name) for job, name in apps.items()]
    jobs += [(f"{job}-file", ["gio", "open", str(files / f)]) for job, f in OPENS.items()]
    # What an app gets when it asks for a file (zenity only asks).
    jobs.append(("file-picker", [tool("zenity"), "--file-selection"]))
    # GTK's own picker, which is wider than the phone. If this one is let through, no other result means anything.
    jobs.append(("too-wide", ["env", "GDK_DEBUG=no-portals", tool("zenity"), "--file-selection"]))
    only = os.environ.get("ONLY", "").split()
    jobs = [j for j in jobs if not only or j[0] in only]
    with concurrent.futures.ThreadPoolExecutor(max(2, (os.cpu_count() or 2) - 1)) as pool:
        results = list(pool.map(lambda j: check(*j[:2], files, out, *j[2:]), jobs))
    refused = next((p for n, _, p in results if n == "too-wide"), None)
    results = [r for r in results if r[0] != "too-wide"]
    if not only:
        results += [buttons(files), reopened(files), settings(files), index(files)]
        results += [("back keys", {}, [f"no app's window is called {i}"]) for i in sorted(BACK.keys() - SEEN)]
    lines = []
    for name, sizes, problems in results:
        size = "  ".join(f"{s}: {v['drawn'][0]}x{v['drawn'][1]} (min {v['min'][0]}x{v['min'][1]})" for s, v in sizes.items())
        lines.append(f"{'FAIL' if problems else 'fits'}  {name:16} {size}" + "".join(f"\n      {p}" for p in problems))
    if refused is not None:
        lines.append(f"refused, as it must be: GTK's own file picker ({'; '.join(refused)})")
    if refused is not None and not any("needs" in p for p in refused):
        lines[-1] = "the check is broken: it did not refuse GTK's own file picker"
    elif any(p for _, _, p in results):
        lines.append("some apps do not fit")
    else:
        lines.append("every app fits")
    (out / "report.txt").write_text("\n".join(lines) + "\n")
    (out / "report.json").write_text(json.dumps({n: {"sizes": s, "problems": p} for n, s, p in results}, indent=1))
    print("\n".join(lines))


if __name__ == "__main__":
    main()
