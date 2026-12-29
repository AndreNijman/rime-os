#!/usr/bin/env python3
"""rime-apps-helper: what Rime Apps, the phone's app store, knows and does. docs/nixos/rime-apps.md.

The screens (rime-shell, src/apps/store) start this and talk to it in lines of JSON: {"do": ...} in, {"ev": ...} out.
It installs into the system's Flatpak installation, the one `rime install` uses, so either sees what the other did.
Flatpak's own helper and polkit decide who may; this never runs as root.

It lives as long as the app is open. Nothing here runs in the background or on a timer.
"""
import argparse
import json
import math
import os
import re
import shutil
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gi

gi.require_version("Flatpak", "1.0")
from gi.repository import Flatpak, Gio, GLib  # noqa: E402

import rime_apps_android as droid  # noqa: E402
import rime_apps_catalogue as catalogue  # noqa: E402

DAY = 86400
CACHE = Path(GLib.get_user_cache_dir()) / "rime-apps"
APP_ID = re.compile(r"[A-Za-z_][\w-]*(\.[\w-]+){2,}")


class Refused(Exception):
    """Something that cannot be done, in words for the person."""


def words(error):
    """An error as a person would want it."""
    if isinstance(error, (Refused, droid.Wrong)):
        return str(error)
    if isinstance(error, GLib.Error):
        def is_(domain, code):
            return error.matches(domain, code)
        if is_(Flatpak.Error.quark(), Flatpak.Error.OUT_OF_SPACE) or is_(Gio.io_error_quark(), Gio.IOErrorEnum.NO_SPACE):
            return "There isn’t enough room on this phone."
        if is_(Flatpak.Error.quark(), Flatpak.Error.NOT_AUTHORIZED) or is_(Flatpak.Error.quark(), Flatpak.Error.PERMISSION_DENIED) \
                or "org.freedesktop.DBus.Error.AccessDenied" in error.message or "not allowed for user" in error.message.lower():
            return "This account may not install or remove apps."
        if error.domain in ("g-resolver-error-quark",) or any(
                is_(Gio.io_error_quark(), c) for c in (
                    Gio.IOErrorEnum.HOST_NOT_FOUND, Gio.IOErrorEnum.HOST_UNREACHABLE, Gio.IOErrorEnum.NETWORK_UNREACHABLE,
                    Gio.IOErrorEnum.CONNECTION_REFUSED, Gio.IOErrorEnum.TIMED_OUT)) \
                or re.search(r"resolve host|connect to server|timed? ?out|network is unreachable", error.message, re.I):
            return "Can’t reach Flathub. Check the connection and try again."
        return error.message
    if isinstance(error, OSError) and not isinstance(error, (FileNotFoundError, PermissionError)):
        return "Can’t reach the internet. Check the connection and try again."
    return str(error) or type(error).__name__


class Helper:
    def __init__(self, config):
        self.config = config
        self.arch = Flatpak.get_default_arch()
        self.say_lock = threading.Lock()
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(3)
        self.jobs = []
        self.wake = threading.Condition(self.lock)
        self.installed = {}
        self.updates = []
        self.checked = 0
        self.catalog = "loading"      # loading, ready, ask (it costs mobile data), offline
        self.apps = {}
        self.android = droid.Android(config.get("android"), CACHE, self.pushed, self.metered, GLib.get_language_names())
        self.system = Flatpak.Installation.new_system(None)
        self.monitor = self.system.create_monitor(None)
        self.monitor.connect("changed", lambda *_: self.changed())
        self.watched = [self.watch(p) for p in (self.android.root.parent, self.android.launcher("x").parent)]

    def watch(self, folder):
        """Android was set up, or Google Play put an app on the phone or took one away."""
        try:
            monitor = Gio.File.new_for_path(str(folder)).monitor_directory(Gio.FileMonitorFlags.NONE, None)
        except GLib.Error:
            return None
        monitor.set_rate_limit(1000)
        monitor.connect("changed", lambda *_: self.changed(self.look_at_android))
        return monitor

    def look_at_android(self):
        first = not self.android.have
        self.android.look()
        self.pushed()
        if first:
            self.android.check()

    def changed(self, then=None):
        """`rime install`, or anyone else, did something. What a job of this one's does is looked at when it ends."""
        if all(j["step"] in ("waiting", "failed") for j in self.jobs):
            self.pool.submit(self.guard, then or self.look)

    # ── talking ──────────────────────────────────────────────────────────────────────────────────────────────────

    def say(self, event):
        with self.say_lock:
            sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    def pushed(self):
        """Tell the screens how everything stands."""
        with self.lock:
            self.say({
                "ev": "state", "catalog": self.catalog, "count": len(self.apps), "installed": self.installed,
                "updates": self.updates, "checked": self.checked, "jobs": [self.shown(j) for j in self.jobs],
                "free": shutil.disk_usage(self.disk()).free, "android": self.android.state(),
            })

    @staticmethod
    def shown(job):
        return {k: v for k, v in job.items() if k not in ("cancel", "run")}

    @staticmethod
    def disk():
        here = Path(os.environ.get("FLATPAK_SYSTEM_DIR", "/var/lib/flatpak"))
        while not here.exists():
            here = here.parent
        return here

    def guard(self, f, *args):
        try:
            f(*args)
        except Exception:
            traceback.print_exc()

    # ── what there is ────────────────────────────────────────────────────────────────────────────────────────────

    def remote(self):
        name = self.config.get("remote", "flathub")
        try:
            return self.system.get_remote_by_name(name, None)
        except GLib.Error:
            raise Refused("Flathub isn’t set up on this phone yet. That happens the first time it is online.") from None

    def look(self):
        """What is installed. Quick: it reads the disk and asks nobody."""
        self.system.drop_caches(None)
        found = {}
        for ref in self.system.list_installed_refs_by_kind(Flatpak.RefKind.APP, None):
            known = self.apps.get(ref.get_name(), {})
            found[ref.get_name()] = {
                "name": known.get("name") or ref.get_appdata_name() or ref.get_name(),
                "version": ref.get_appdata_version() or "", "size": ref.get_installed_size(), "icon": self.icon(ref.get_name()),
            }
        with self.lock:
            self.installed = found
            self.updates = [u for u in self.updates if u["id"] in found or u["id"] == ""]
        self.pushed()

    def appstream(self):
        try:
            place = self.remote().get_appstream_dir(self.arch)
        except Refused:
            return None
        return Path(place.get_path()) if place and Path(place.get_path(), "appstream.xml.gz").exists() else None

    def icon(self, app):
        place = getattr(self, "icons", None)
        for size in ("128x128", "64x64"):
            if place and (place / size / f"{app}.png").exists():
                return f"{place / size / app}.png"
        return ""

    def load(self):
        place = self.appstream()
        if not place:
            return False
        self.icons = place / "icons" if (place / "icons").exists() else None
        apps = catalogue.load(place, CACHE, GLib.get_language_names(), self.config.get("width", 432))
        popular = catalogue.popular(CACHE)
        for app, record in apps.items():
            record["installs"] = popular.get(app, 0)
        with self.lock:
            self.apps = apps
            self.catalog = "ready"
        return True

    @staticmethod
    def metered():
        return Gio.NetworkMonitor.get_default().get_network_metered()

    def refresh(self, asked=False):
        """Fetch the list of apps when it is old. On mobile data only when asked: the first one is tens of megabytes."""
        stamp = os.path.realpath(self.appstream() or "/nonexistent")
        try:
            age = time.time() - self.remote().get_appstream_timestamp(self.arch).query_info(
                "time::modified", Gio.FileQueryInfoFlags.NONE, None).get_attribute_uint64("time::modified")
        except (GLib.Error, Refused):
            age = math.inf
        if age < DAY and not asked:
            return
        if self.metered() and not asked:
            if self.catalog != "ready":
                self.catalog = "ask"
                self.pushed()
            return
        if self.catalog != "ready":
            self.catalog = "loading"
            self.pushed()
        try:
            self.system.update_appstream_full_sync(self.remote().get_name(), self.arch, None, None, None)
        except (GLib.Error, Refused) as e:
            if self.catalog != "ready":
                self.catalog = "offline"
                self.pushed()
            if asked:
                raise
            print(f"refresh: {e}", file=sys.stderr)
            return
        # The folder behind the link is named after its contents.
        if self.catalog != "ready" or stamp != os.path.realpath(self.appstream()):
            self.load()
        self.look()

    def rank(self):
        """Once a week, how many people installed what."""
        if self.metered() or catalogue.popular_age(CACHE) < 7 * DAY:
            return
        catalogue.fetch_popular(self.config.get("popular", []), CACHE)
        counts = catalogue.popular(CACHE)
        for app, record in self.apps.items():
            record["installs"] = counts.get(app, 0)

    def check(self, asked=False):
        """Which installed apps have a newer version."""
        if not asked and self.metered():
            return
        found, parts = [], 0
        for ref in self.system.list_installed_refs_for_update(None):
            name = ref.get_name()
            if ref.get_kind() == Flatpak.RefKind.APP:
                known = self.apps.get(name, {})
                found.append({"id": name, "name": known.get("name") or ref.get_appdata_name() or name,
                              "version": known.get("version", ""), "icon": self.icon(name)})
            else:
                parts += 1
        if parts:
            found.append({"id": "", "name": "Shared parts", "version": "", "icon": "", "parts": parts})
        with self.lock:
            self.updates, self.checked = found, time.time()
        self.android.check(force=asked)
        self.pushed()

    def comes_with(self, app):
        """The launcher of an app Rime itself carries, which then needs no second copy from Flathub."""
        same = self.config.get("same", {}).get(app, app)
        return same if same in self.own else ""

    def card(self, app):
        """What a list shows of an app."""
        a = self.apps.get(app)
        if not a:
            return None
        return {"kind": "flathub", "id": app, "name": a["name"], "summary": a["summary"], "icon": self.icon(app), "fit": a["fit"],
                "with": self.comes_with(app)}

    def hidden(self):
        """Left out of the lists: what is no use here, and what the phone has already. Search still finds both."""
        return {*self.config.get("hide", ()), *filter(self.comes_with, self.apps)}

    # ── questions ────────────────────────────────────────────────────────────────────────────────────────────────

    def ask_home(self, _):
        shelves = []
        for shelf in self.config.get("picks", []):
            cards = [c for c in map(self.card, shelf["apps"]) if c and not c["with"]]
            if cards:
                shelves.append({"title": shelf["title"], "apps": cards})
        kinds, android = catalogue.categories(self.apps, self.hidden()), {c["id"]: c for c in self.android.categories()}
        for c in kinds:
            c["count"] += android.pop(c["id"], {"count": 0})["count"]
        return {"shelves": shelves, "categories": kinds + list(android.values())}

    def ask_list(self, q):
        most, kind = q.get("limit", 200), q.get("category", "")
        ids = catalogue.listed(self.apps, kind, self.hidden())
        # Linux apps first: they start at once and share the phone's look and files.
        android = self.android.listed(kind)
        return {"apps": [self.card(i) for i in ids[:most]] + android[:most], "total": len(ids) + len(android)}

    def ask_search(self, q):
        text = q.get("text", "").strip()
        own = [{"kind": "own", "id": i, "name": n, "summary": "On this phone", "icon": "", "fit": "", "with": i}
               for i, n in self.own.items() if catalogue.starts(text, n)]
        there = {c["id"] for c in own}
        found = [c for c in map(self.card, catalogue.search(self.apps, text)[:40]) if not (c["with"] and c["with"] in there)]
        return {"text": text, "apps": own[:4] + self.together(text, found, self.android.search(text)[:40])}

    @staticmethod
    def together(text, linux, android):
        """Linux and Android apps in one list. The better a name fits, the higher; of two that fit alike, Linux first."""
        low = " ".join(text.lower().split())

        def tier(name):
            return 0 if name.lower() == low else 1 if name.lower().startswith(low) else 2 if catalogue.starts(text, name) else 3
        ranked = [(tier(c["name"]), 0, c) for c in linux] + [(t, 1, c) for t, c in android]
        return [c for _, _, c in sorted(ranked, key=lambda x: x[:2])]

    def ask_app(self, q):
        app = q["id"]
        if q.get("kind") == "android":
            return {"app": self.android.app(app)}
        a = self.apps.get(app)
        if not a:
            there = self.installed.get(app)
            if not there:
                raise Refused("That app isn’t on Flathub for this phone.")
            return {"app": {"kind": "flathub", "id": app, "name": there["name"], "summary": "", "icon": there["icon"], "fit": "", "with": ""}}
        extra = {k: a[k] for k in ("description", "developer", "verified", "licence", "free", "version", "date", "shots", "homepage", "installs")}
        return {"app": {**self.card(app), **extra}}

    def ask_cost(self, q):
        """What installing would download and take up, with the parts it needs, and what the app may reach."""
        found = {}

        def ready(t):
            found.update(self.sizes(t))
            for op in t.get_operations():
                if op.get_ref().startswith(f"app/{q['id']}/"):
                    found["reach"] = catalogue.reach(op.get_metadata())
            return False

        t = self.transaction(None, ready)
        t.add_install(self.remote().get_name(), self.ref(q["id"]), None)
        try:
            t.run(None)
        except GLib.Error:
            if not found:
                raise
        return found

    def ask_refresh(self, _):
        self.refresh(asked=True)
        self.check(asked=True)

    def ask_check(self, _):
        self.check(asked=True)

    def ask_repo(self, q):
        self.android.use(q["id"], bool(q.get("on")))

    def ask_repo_add(self, q):
        return {"repo": self.android.add(q.get("address", ""), q.get("fingerprint", "")).state()}

    def ask_repo_remove(self, q):
        self.android.drop(q["id"])

    def ask_open(self, q):
        return {"app": self.android.open(q["path"])}

    def ask_close(self, q):
        # Not one that was opened since, nor one that is being installed.
        if q.get("file") == self.android.token() and not any(j.get("file") and j["step"] != "failed" for j in self.jobs):
            self.android.close()

    def ask_android_setup(self, _):
        self.android.set_up()

    # ── installing ───────────────────────────────────────────────────────────────────────────────────────────────

    def ref(self, app):
        if not APP_ID.fullmatch(app):
            raise Refused("That isn’t an app’s name.")
        return self.apps.get(app, {}).get("ref") or f"app/{app}/{self.arch}/stable"

    @staticmethod
    def sizes(t):
        ops = [o for o in t.get_operations() if o.get_operation_type() != Flatpak.TransactionOperationType.UNINSTALL]
        return {"download": sum(o.get_download_size() for o in ops), "space": sum(o.get_installed_size() for o in ops)}

    def transaction(self, job, ready=None):
        t = Flatpak.Transaction.new_for_installation(self.system, None)
        t.set_no_interaction(True)
        progress = {"of": 1, "done": 0, "now": 0}

        def begin(t):
            size = self.sizes(t)
            free = shutil.disk_usage(self.disk()).free
            if size["space"] > free:
                job["why"] = f"It needs {GLib.format_size(size['space'])}, and {GLib.format_size(free)} is free."
                return False
            progress["of"] = max(1, sum(self.weight(o) for o in t.get_operations()))
            job["size"] = size["download"]
            return True

        def operation(_, op, status):
            removing = op.get_operation_type() == Flatpak.TransactionOperationType.UNINSTALL
            weight = self.weight(op)
            progress["done"] += progress["now"]
            progress["now"] = weight
            status.set_update_frequency(400)

            def moved(status):
                part = status.get_progress() / 100
                self.step(job, "removing" if removing else "installing" if part >= 1 else "downloading",
                          min(1, (progress["done"] + weight * part) / progress["of"]))
            status.connect("changed", moved)
            moved(status)

        def failed(_, op, error, details):
            print(f"{op.get_ref()}: {error.message}", file=sys.stderr)
            return bool(int(details) & 1)        # NON_FATAL, a name that does not survive the bindings

        t.connect("ready", ready or begin)
        t.connect("add-new-remote", lambda *_: False)       # Flathub, and nothing an app brings along
        t.connect("operation-error", failed)
        if job:
            t.connect("new-operation", operation)
        return t

    @staticmethod
    def weight(op):
        # Unpacking takes time too, so even what downloads nothing moves the bar.
        return op.get_download_size() + op.get_installed_size() // 8 + 1

    def step(self, job, step, done):
        if (step, round(done, 2)) == (job["step"], round(job["done"], 2)):
            return
        job["step"], job["done"] = step, done
        self.say({"ev": "job", "job": self.shown(job)})

    def do_install(self, job):
        t = self.transaction(job)
        t.add_install(self.remote().get_name(), self.ref(job["id"]), None)
        t.run(job["cancel"])

    def do_update(self, job):
        t = self.transaction(job)
        for ref in self.system.list_installed_refs_for_update(job["cancel"]):
            if not job["id"] or ref.get_name() == job["id"]:
                t.add_update(ref.format_ref(), None, None)
        if not t.is_empty():
            t.run(job["cancel"])
        self.check(asked=True)

    def do_remove(self, job):
        t = self.transaction(job)
        for ref in self.system.list_installed_refs_by_kind(Flatpak.RefKind.APP, None):
            if ref.get_name() == job["id"]:
                t.add_uninstall(ref.format_ref())
        if t.is_empty():
            raise Refused("It isn’t installed.")
        t.run(job["cancel"])
        if job["data"] and APP_ID.fullmatch(job["id"]):
            shutil.rmtree(Path.home() / ".var/app" / job["id"], ignore_errors=True)
        # What only it used. A failure here leaves some space taken, and the app is gone all the same.
        try:
            self.system.drop_caches(None)
            unused = self.transaction(None, lambda _: True)
            for ref in self.system.list_unused_refs(None, None):
                unused.add_uninstall(ref.format_ref())
            if not unused.is_empty():
                unused.run(None)
        except GLib.Error as e:
            print(f"unused parts: {e.message}", file=sys.stderr)

    def queue(self, act, q):
        app, kind = q.get("id", ""), q.get("kind", "flathub")
        with self.lock:
            if any(j["id"] == app and j["kind"] == kind and j["step"] not in ("failed",) for j in self.jobs):
                return
            self.jobs = [j for j in self.jobs if not (j["id"] == app and j["kind"] == kind)]
            job = {"id": app, "kind": kind, "act": act, "name": q.get("name", app), "step": "waiting", "done": 0, "size": 0, "error": "",
                   "data": bool(q.get("data")), "file": q.get("file", ""), "cancel": Gio.Cancellable()}
            job["run"] = getattr(self.android if kind == "android" else self, f"do_{act}")
            self.jobs.append(job)
            self.wake.notify()
        self.pushed()

    def ask_install(self, q):
        self.queue("install", q)

    def ask_remove(self, q):
        self.queue("remove", q)

    def ask_update(self, q):
        self.queue("update", q)

    def ask_cancel(self, q):
        with self.lock:
            for job in [j for j in self.jobs if j["id"] == q["id"] and j["kind"] == q.get("kind", "flathub")]:
                if job["step"] in ("waiting", "failed"):
                    self.jobs.remove(job)
                else:
                    job["cancel"].cancel()
        self.pushed()

    def work(self):
        """One job at a time, in the order asked for."""
        while True:
            with self.lock:
                while not (job := next((j for j in self.jobs if j["step"] == "waiting"), None)):
                    self.wake.wait()
                job["step"] = "starting"
            self.pushed()
            error = ""
            try:
                job["run"](job) if job["kind"] == "flathub" else job["run"](job, lambda step, done, job=job: self.step(job, step, done))
            except Exception as e:
                if not job["cancel"].is_cancelled():
                    error = job.pop("why", "") or words(e)
                    print(f"{job['act']} {job['id']}: {e}", file=sys.stderr)
            with self.lock:
                if error:
                    job["step"], job["error"] = "failed", error
                else:
                    self.jobs.remove(job)
            self.say({"ev": "ended", "job": self.shown(job), "ok": not error, "cancelled": job["cancel"].is_cancelled()})
            self.guard(self.look)

    # ── the loop ─────────────────────────────────────────────────────────────────────────────────────────────────

    def answer(self, q):
        try:
            handler = getattr(self, "ask_" + str(q.get("do")), None)
            if not handler:
                raise Refused(f"There is no “{q.get('do')}”.")
            result = handler(q) or {}
            ok, message = True, ""
        except Exception as e:
            result, ok, message = {}, False, words(e)
            if not isinstance(e, Refused):
                traceback.print_exc()
        if "tag" in q:
            self.say({"ev": "done", "tag": q["tag"], "ok": ok, "message": message, **result})

    def begin(self):
        self.own = catalogue.own_apps()
        self.look()
        self.guard(self.android.look)
        self.load()
        self.look()
        self.guard(self.refresh)
        self.guard(self.rank)
        try:
            self.check()
        except GLib.Error as e:
            print(f"check: {e.message}", file=sys.stderr)

    def listen(self, loop):
        for line in sys.stdin:
            try:
                q = json.loads(line)
            except ValueError:
                continue
            # In order for whatever is quick, so that a cancel never overtakes its install.
            if q.get("do") in ("install", "remove", "update", "cancel"):
                self.answer(q)
            else:
                self.pool.submit(self.answer, q)
        with self.lock:
            for job in self.jobs:
                job["cancel"].cancel()
        loop.quit()

    def run(self):
        self.own = {}
        loop = GLib.MainLoop()
        self.pool.submit(self.guard, self.begin)
        threading.Thread(target=self.work, daemon=True).start()
        threading.Thread(target=self.listen, args=(loop,), daemon=True).start()
        loop.run()


def main():
    p = argparse.ArgumentParser(description="The other half of Rime Apps. It speaks JSON on standard input and output.")
    p.add_argument("--config", default="/etc/rime/store.json")
    args = p.parse_args()
    CACHE.mkdir(parents=True, exist_ok=True)
    Helper(json.loads(Path(args.config).read_text())).run()
    os._exit(0)     # a request still waiting on the network must not keep the process


if __name__ == "__main__":
    main()
