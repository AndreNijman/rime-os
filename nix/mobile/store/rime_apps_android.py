"""Android apps, for a phone that has Rime's Android layer (nix/mobile/android): what is installed, and F-Droid's list.

F-Droid is off until the person turns it on. Its list is signed; the key is pinned in Rime, every step down to the
app's own file is checked against it, and an app that does not match is never handed to Android.
"""
import base64
import gzip
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from rime_apps_catalogue import desktop_entry, starts, write

FORMAT = 1
DAY = 86400
ABI = {"aarch64": "arm64-v8a", "x86_64": "x86_64"}.get(platform.machine(), "")
PACKAGE = re.compile(r"[A-Za-z]\w*(\.\w+)+")
PLAY = "com.android.vending"


class Wrong(Exception):
    """What arrived is not what F-Droid signed, or Android did not take it. In words for the person."""


def digest(data):
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


def section(text, name=None):
    """The SHA-256 lines of a JAR manifest: its head, or the section of one file."""
    for block in text.replace("\r\n", "\n").replace("\n ", "").split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.split("\n") if ": " in line)
        if fields.get("Name") == name:
            return fields
    return {}


def signed(jar, name, cert):
    """The file `name` out of a JAR, if the holder of `cert` (SHA-256 of the certificate) signed it."""
    with zipfile.ZipFile(jar) as z, tempfile.TemporaryDirectory() as d:
        blocks = [n for n in z.namelist() if re.fullmatch(r"META-INF/[^/]+\.(RSA|EC)", n)]
        if len(blocks) != 1:
            raise Wrong("F-Droid’s list isn’t signed the way it should be.")
        sf = z.read(blocks[0].rsplit(".", 1)[0] + ".SF")
        Path(d, "block").write_bytes(z.read(blocks[0]))
        Path(d, "sf").write_bytes(sf)
        # -noverify: the certificate is its own authority. Which certificate it is gets checked next.
        check = subprocess.run(["openssl", "cms", "-verify", "-noverify", "-binary", "-inform", "DER", "-in", f"{d}/block",
                                "-content", f"{d}/sf", "-out", "/dev/null", "-signer", f"{d}/signer"], capture_output=True)
        if check.returncode != 0:
            raise Wrong("The signature on F-Droid’s list is wrong.")
        der = subprocess.run(["openssl", "x509", "-in", f"{d}/signer", "-outform", "DER"], capture_output=True, check=True).stdout
        if hashlib.sha256(der).hexdigest() != cert.lower().replace(":", ""):
            raise Wrong("F-Droid’s list is signed by someone else.")
        manifest = z.read("META-INF/MANIFEST.MF")
        if section(sf.decode()).get("SHA-256-Digest-Manifest") != digest(manifest):
            raise Wrong("F-Droid’s list was changed after it was signed.")
        data = z.read(name)
        if section(manifest.decode(), name).get("SHA-256-Digest") != digest(data):
            raise Wrong("F-Droid’s list was changed after it was signed.")
        return data


def get(url, unzip=False):
    request = urllib.request.Request(url, headers={"User-Agent": "rime-apps", **({"Accept-Encoding": "gzip"} if unzip else {})})
    with urllib.request.urlopen(request, timeout=30) as r:
        body = r.read()
        return gzip.decompress(body) if r.headers.get("Content-Encoding") == "gzip" else body


def merge(old, new):
    """RFC 7396, how F-Droid says what changed."""
    if not isinstance(new, dict):
        return new
    out = dict(old) if isinstance(old, dict) else {}
    for k, v in new.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = merge(out.get(k), v)
    return out


def local(value, languages=("en-US", "en-GB", "en")):
    """F-Droid's text in English, or in whatever there is."""
    value = value or {}
    return next((value[n] for n in languages if n in value), next(iter(value.values()), ""))


def usable(version, sdk):
    m = version["manifest"]
    return m.get("usesSdk", {}).get("minSdkVersion", 1) <= sdk and (not m.get("nativecode") or ABI in m["nativecode"]) \
        and "Beta" not in version.get("releaseChannels", [])


def compact(index, sdk):
    """What the store needs of F-Droid's list, without what this Android cannot run."""
    out = {}
    for package, p in index["packages"].items():
        m = p["metadata"]
        versions = [v for v in p["versions"].values() if usable(v, sdk)]
        # One signer: Android refuses an update from another.
        if m.get("preferredSigner"):
            versions = [v for v in versions if m["preferredSigner"] in v["manifest"].get("signer", {}).get("sha256", [])] or versions
        if not versions or not PACKAGE.fullmatch(package):
            continue
        best = max(versions, key=lambda v: v["manifest"]["versionCode"])
        text = re.sub(r"<[^>]+>", "", re.sub(r"<(br|/p|/li)\s*/?>", "\n", local(m.get("description"))))
        out[package] = {
            "name": local(m.get("name")) or package, "summary": local(m.get("summary")), "description": re.sub(r"\n{3,}", "\n\n", text).strip(),
            "developer": m.get("authorName", ""), "licence": m.get("license", ""), "categories": m.get("categories", []),
            "icon": (local(m.get("icon")) or {}).get("name", ""), "updated": m.get("lastUpdated", 0), "homepage": m.get("webSite") or m.get("sourceCode", ""),
            "shots": [s["name"] for s in local((m.get("screenshots") or {}).get("phone")) or []][:6],
            "warnings": sorted(best.get("antiFeatures", {})),
            "version": best["manifest"].get("versionName", ""), "code": best["manifest"]["versionCode"],
            "file": best["file"]["name"], "sha256": best["file"]["sha256"], "size": best["file"]["size"],
        }
    return out


class Android:
    def __init__(self, fdroid, cache, changed):
        self.config = fdroid or {}
        self.cache = cache
        self.changed = changed
        self.lock = threading.Lock()
        self.kept = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
        self.memory = self.kept / "rime-apps/android.json"
        self.root = Path(self.config.get("root", "/var/lib/waydroid/rootfs"))
        self.apps, self.list = {}, "off"        # off, loading, ready, offline
        self.why = ""
        self.known = {}                         # installed from here: package to version code
        try:
            remembered = json.loads(self.memory.read_text())
            self.known = remembered["known"]
            if remembered["fdroid"] and self.config.get("url"):
                self.list = "loading"
        except (OSError, ValueError, KeyError):
            pass

    def remember(self):
        self.memory.parent.mkdir(parents=True, exist_ok=True)
        write(self.memory, {"fdroid": self.list != "off", "known": self.known})

    # ── how it stands ────────────────────────────────────────────────────────────────────────────────────────────

    def there(self):
        """absent, setup (Android itself is not on the phone yet) or ready."""
        return "absent" if not shutil.which("waydroid") else "ready" if self.root.is_dir() else "setup"

    def launcher(self, package):
        """Waydroid writes one for each app that has a window, as soon as Android has it."""
        return self.kept / "applications" / f"waydroid.{package}.desktop"

    def installed(self):
        out = {}
        for f in self.launcher("*").parent.glob("waydroid.*.desktop"):
            entry, package = desktop_entry(f), f.name[len("waydroid."):-len(".desktop")]
            if entry.get("NoDisplay") != "true" and entry.get("Name"):
                out[package] = {"name": entry["Name"], "icon": entry.get("Icon", ""), "ours": package in self.known}
        return out

    def state(self):
        there = self.there()
        if there == "absent":
            return {"there": there}
        installed = self.installed()
        return {"there": there, "installed": installed, "play": self.launcher(PLAY).exists(), "fdroid": self.list, "why": self.why,
                "count": len(self.apps), "offered": bool(self.config.get("url")), "updates": self.updates(installed),
                "categories": self.categories()}

    def updates(self, installed):
        return [{"id": p, "name": a["name"], "icon": installed[p]["icon"], "version": a["version"]}
                for p, code in self.known.items() if p in installed and (a := self.apps.get(p)) and a["code"] > code]

    def categories(self):
        count = {}
        for a in self.apps.values():
            for c in a["categories"]:
                count[c] = count.get(c, 0) + 1
        return [{"id": c, "title": c, "count": n} for c, n in sorted(count.items(), key=lambda x: (-x[1], x[0])) if n >= 10]

    def set_up(self):
        # Waydroid's own way in: it asks which Android to download, and opens it afterwards.
        subprocess.Popen(["waydroid", "first-launch"], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)

    # ── F-Droid's list ───────────────────────────────────────────────────────────────────────────────────────────

    def use_fdroid(self, on):
        if not on:
            self.apps, self.list, self.why = {}, "off", ""
            for name in ("fdroid.json", "fdroid-index.json.gz"):
                (self.cache / name).unlink(missing_ok=True)
        elif self.list != "ready":
            self.list, self.why = "loading", ""
        self.remember()
        self.changed()
        if on:
            self.check(force=True)

    def check(self, force=False):
        if self.list == "off" or self.there() == "absent":
            return
        with self.lock:
            kept = self.cache / "fdroid.json"
            try:
                old = json.loads(kept.read_text())
                if old["format"] == [FORMAT, ABI, self.config["sdk"]]:
                    self.apps, self.list = old["apps"], "ready"
                    if not force and time.time() - kept.stat().st_mtime < DAY:
                        return
                    stamp = old["timestamp"]
                else:
                    stamp = 0
            except (OSError, ValueError, KeyError):
                stamp = 0
            try:
                self.fetch(kept, stamp)
                self.list, self.why = "ready", ""
            except (OSError, ValueError, Wrong) as e:
                self.why = str(e) if isinstance(e, Wrong) else "Can’t reach F-Droid. Check the connection and try again."
                if self.list != "ready":
                    self.list = "offline"
        self.changed()

    def fetch(self, kept, stamp):
        url = self.config["url"]
        jar = self.cache / "entry.jar"
        jar.write_bytes(get(url + "/entry.jar"))
        entry = json.loads(signed(jar, "entry.json", self.config["cert"]))
        if entry["timestamp"] < stamp:
            raise Wrong("F-Droid sent an older list than the one here, so it was left alone.")
        if entry["timestamp"] == stamp:
            kept.touch()
            return
        raw = self.cache / "fdroid-index.json.gz"

        def part(file):
            data = get(url + file["name"], unzip=True)
            if hashlib.sha256(data).hexdigest() != file["sha256"]:
                raise Wrong("F-Droid’s list doesn’t match its signature.")
            return json.loads(data)
        change = entry.get("diffs", {}).get(str(stamp))
        if change and raw.exists():
            index = merge(json.loads(gzip.decompress(raw.read_bytes())), part(change))
        else:
            index = part(entry["index"])
        self.apps = compact(index, self.config["sdk"])
        raw.write_bytes(gzip.compress(json.dumps(index).encode(), 4))
        write(kept, {"format": [FORMAT, ABI, self.config["sdk"]], "timestamp": entry["timestamp"], "apps": self.apps})

    def card(self, package):
        a = self.apps[package]
        icon = self.config["url"] + a["icon"] if a["icon"] else ""
        return {"kind": "android", "id": package, "name": a["name"], "summary": a["summary"], "icon": icon, "fit": "phone", "with": ""}

    def app(self, package):
        a = self.apps.get(package)
        if not a:
            there = self.installed().get(package, {"name": package, "icon": ""})
            return {"kind": "android", "id": package, "name": there["name"], "summary": "", "icon": there["icon"], "fit": "", "with": ""}
        return {**self.card(package), **{k: a[k] for k in ("description", "developer", "licence", "homepage", "version", "warnings")},
                "date": a["updated"] // 1000, "download": a["size"], "free": True, "verified": False,
                "shots": [{"url": self.config["url"] + s, "width": 0, "height": 0} for s in a["shots"]]}

    def listed(self, category):
        found = [p for p, a in self.apps.items() if category in a["categories"]]
        return [self.card(p) for p in sorted(found, key=lambda p: -self.apps[p]["updated"])[:200]]

    def search(self, text):
        if self.there() != "ready":
            return []
        low = text.lower().strip()
        by_name = [p for p, a in self.apps.items() if starts(text, a["name"])]
        by_name.sort(key=lambda p: (self.apps[p]["name"].lower() != low, not self.apps[p]["name"].lower().startswith(low), -self.apps[p]["updated"]))
        rest = [p for p, a in self.apps.items() if starts(text, a["summary"])] if len(low) > 2 else []
        rest.sort(key=lambda p: -self.apps[p]["updated"])
        return [self.card(p) for p in dict.fromkeys(by_name + rest)]

    # ── installing ───────────────────────────────────────────────────────────────────────────────────────────────

    def do_install(self, job, step):
        a, package = self.apps.get(job["id"]), job["id"]
        if not a:
            raise Wrong("That app isn’t in F-Droid’s list.")
        if self.there() != "ready":
            raise Wrong("Android isn’t set up yet.")
        had = self.launcher(package).exists()
        with tempfile.TemporaryDirectory(dir=self.cache) as d:
            apk = Path(d, f"{package}.apk")
            seen, done = hashlib.sha256(), 0
            request = urllib.request.Request(self.config["url"] + a["file"], headers={"User-Agent": "rime-apps"})
            with urllib.request.urlopen(request, timeout=30) as r, open(apk, "wb") as f:
                while chunk := r.read(1 << 18):
                    if job["cancel"].is_cancelled():
                        return
                    f.write(chunk)
                    seen.update(chunk)
                    done += len(chunk)
                    step("downloading", 0.9 * min(1, done / max(1, a["size"])))
            if seen.hexdigest() != a["sha256"]:
                raise Wrong("The download isn’t the file F-Droid signed, so it wasn’t installed.")
            step("installing", 0.95)
            self.hand_over(["waydroid", "app", "install", str(apk)], Path(d, "said"),
                           lambda: self.launcher(package).exists() and not had, update=had)
        self.known[package] = a["code"]
        self.remember()

    do_update = do_install

    def do_remove(self, job, step):
        step("removing", 0.5)
        gone = lambda: not self.launcher(job["id"]).exists()    # noqa: E731
        if not PACKAGE.fullmatch(job["id"]) or gone():
            raise Wrong("It isn’t installed.")
        subprocess.run(["waydroid", "app", "remove", job["id"]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, timeout=120)
        if not self.until(gone, 5):
            # It does nothing while Android is off, and does not say so.
            subprocess.Popen(["waydroid", "session", "start"], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
            for _ in range(12):
                if self.until(gone, 5):
                    break
                subprocess.run(["waydroid", "app", "remove", job["id"]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, timeout=120)
            else:
                raise Wrong("Android didn’t remove it. Try again from Android’s own settings.")
        self.known.pop(job["id"], None)
        self.remember()

    @staticmethod
    def until(true, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if true():
                return True
            time.sleep(0.25)
        return true()

    def hand_over(self, command, said, arrived, update):
        """Run Waydroid's installer. When Android was off, the same process then stays on as Android's session, so this
        goes by what it says and by what appears, not by its end."""
        with open(said, "w") as out:
            p = subprocess.Popen(command, start_new_session=True, stdin=subprocess.DEVNULL, stdout=out, stderr=out)
        end = time.monotonic() + 240         # a first start of Android takes a while
        while time.monotonic() < end:
            text = said.read_text(errors="replace")
            if arrived():
                return
            if "refused the file" in text or "did not answer" in text:
                raise Wrong("Android refused this app.")
            ended = p.poll() is not None or "No new app appeared" in text
            if ended and update:
                return      # Android says nothing about an update that worked
            if ended and not self.until(arrived, 10):
                raise Wrong("Android didn’t install it.")
            time.sleep(0.25)
        raise Wrong("Android took too long to answer.")
