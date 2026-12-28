"""Android apps, for a phone that has Rime's Android layer (nix/mobile/android): what is installed, what repositories in
F-Droid's form offer, and app files a person opens.

Every repository's list is signed, and which key may sign it is known before anything is fetched: Rime's own are pinned
in its configuration, and one that is added comes with its key's fingerprint. Every step down to the app's file is
checked against that key, and an app that does not match is never handed to Android.

rime-android-pm hands files to Android and says what it answered.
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
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zipfile
import zlib
from pathlib import Path

import rime_apps_apk as apk
from rime_apps_catalogue import CATEGORIES as KINDS
from rime_apps_catalogue import desktop_entry, starts, write

FORMAT = 3
DAY = 86400
ABI = {"aarch64": "arm64-v8a", "x86_64": "x86_64"}.get(platform.machine(), "")
PACKAGE = apk.PACKAGE
PLAY = "com.android.vending"
VERSIONS = {24: "7", 25: "7.1", 26: "8", 27: "8.1", 28: "9", 29: "10", 30: "11", 31: "12", 32: "12", 33: "13", 34: "14", 35: "15", 36: "16", 37: "17"}


class Wrong(Exception):
    """What arrived is not what its repository signed, or Android did not take it. In words for the person."""


# What Android, or the command that asks it, says when it does not install or remove something.
REASONS = {
    "NOT_SET_UP": "Android isn’t set up yet.",
    "START_FAILED": "Android didn’t start. Try again.",
    "NO_ANSWER": "Android took too long to answer. Try again.",
    "NOT_ALLOWED": "That is part of Android itself, so it stays.",
    "NOT_INSTALLED": "It isn’t installed.",
    "NO_SPACE": "There isn’t enough room on this phone.",
    "BAD_FILE": "The file can’t be read.",
    "INSTALL_FAILED_INSUFFICIENT_STORAGE": "There isn’t enough room on this phone.",
    "INSTALL_FAILED_UPDATE_INCOMPATIBLE": "The version on this phone was signed by someone else, so Android won’t put this one over it.",
    "INSTALL_FAILED_SHARED_USER_INCOMPATIBLE": "It belongs with another app on this phone that someone else signed.",
    "INSTALL_FAILED_DUPLICATE_PERMISSION": "Another app on this phone already has something only one app may have.",
    "INSTALL_FAILED_CONFLICTING_PROVIDER": "Another app on this phone already has something only one app may have.",
    "INSTALL_FAILED_VERSION_DOWNGRADE": "A newer version is on this phone already.",
    "INSTALL_FAILED_OLDER_SDK": "It needs a newer Android than this phone has.",
    "INSTALL_FAILED_NEWER_SDK": "It is made for an older Android than this phone has.",
    "INSTALL_FAILED_DEPRECATED_SDK_VERSION": "It is made for an Android so old that this one won’t run it.",
    "INSTALL_FAILED_NO_MATCHING_ABIS": "It is made for another kind of processor than this phone’s.",
    "INSTALL_FAILED_CPU_ABI_INCOMPATIBLE": "It is made for another kind of processor than this phone’s.",
    "INSTALL_FAILED_MISSING_SPLIT": "A part of this app is missing from the file.",
    "INSTALL_FAILED_MISSING_SHARED_LIBRARY": "It needs something that Rime’s Android doesn’t have.",
    "INSTALL_FAILED_MISSING_FEATURE": "It needs something this phone doesn’t have.",
    "INSTALL_FAILED_TEST_ONLY": "This is a test version that its maker never meant to hand out.",
    "INSTALL_FAILED_INVALID_APK": "Android can’t read this app. The file may be damaged.",
    "INSTALL_FAILED_VERIFICATION_FAILURE": "Google’s Play Protect stopped it.",
    "INSTALL_FAILED_VERIFICATION_TIMEOUT": "Google’s Play Protect didn’t answer in time.",
    "INSTALL_FAILED_ALREADY_EXISTS": "It is on this phone already.",
    "INSTALL_FAILED_ABORTED": "Android stopped before it was done.",
    "INSTALL_FAILED_USER_RESTRICTED": "Android doesn’t let this account install apps.",
    "INSTALL_PARSE_FAILED_NO_CERTIFICATES": "Its signature is missing or wrong, so Android won’t take it.",
    "INSTALL_PARSE_FAILED_INCONSISTENT_CERTIFICATES": "Its signature is wrong, so Android won’t take it.",
    "DELETE_FAILED_DEVICE_POLICY_MANAGER": "It manages Android as its administrator. Turn that off in Android Settings first.",
}


def reason(answer, act):
    code = answer.get("code", "")
    known = REASONS.get(code)
    if known:
        return known
    if code.startswith("INSTALL_PARSE_FAILED"):
        return "Android can’t read this app. The file may be damaged."
    return ("Android didn’t remove it" if act == "remove" else "Android didn’t take it") + (f" ({code})." if code else ".")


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
    try:
        with zipfile.ZipFile(jar) as z, tempfile.TemporaryDirectory() as d:
            blocks = [n for n in z.namelist() if re.fullmatch(r"META-INF/[^/]+\.(RSA|EC)", n)]
            if len(blocks) != 1:
                raise Wrong("Its list isn’t signed the way it should be.")
            sf = z.read(blocks[0].rsplit(".", 1)[0] + ".SF")
            Path(d, "block").write_bytes(z.read(blocks[0]))
            Path(d, "sf").write_bytes(sf)
            # -noverify: the certificate is its own authority. Which certificate it is gets checked next.
            check = subprocess.run(["openssl", "cms", "-verify", "-noverify", "-binary", "-inform", "DER", "-in", f"{d}/block",
                                    "-content", f"{d}/sf", "-out", "/dev/null", "-signer", f"{d}/signer"], capture_output=True)
            if check.returncode != 0:
                raise Wrong("The signature on its list is wrong.")
            der = subprocess.run(["openssl", "x509", "-in", f"{d}/signer", "-outform", "DER"], capture_output=True, check=True).stdout
            if hashlib.sha256(der).hexdigest() != cert:
                raise Wrong("Its list is signed by someone else: the fingerprint doesn’t match.")
            manifest = z.read("META-INF/MANIFEST.MF")
            if section(sf.decode()).get("SHA-256-Digest-Manifest") != digest(manifest):
                raise Wrong("Its list was changed after it was signed.")
            data = z.read(name)
            if section(manifest.decode(), name).get("SHA-256-Digest") != digest(data):
                raise Wrong("Its list was changed after it was signed.")
            return data
    except (zipfile.BadZipFile, KeyError):
        raise Wrong("There is no F-Droid repository at that address, or only one of the oldest kind.") from None


def request(url, **headers):
    return urllib.request.Request(url, headers={"User-Agent": "rime-apps", **headers})


class Slow(OSError):
    """It comes, but so slowly that another place is worth a try."""


CHANGED = "What it sent isn’t what was signed, so it was left alone."
PATIENCE, CRAWL = 6, 60_000      # seconds, bytes a second


def stream(url, patient, **headers):
    """What is at an address, piece by piece, unpacked when it was sent packed."""
    with urllib.request.urlopen(request(url, **headers), timeout=30) as r:
        unpack = zlib.decompressobj(31) if r.headers.get("Content-Encoding") == "gzip" else None
        begin, came = time.monotonic(), 0
        while chunk := r.read1(1 << 18):
            came += len(chunk)
            yield unpack.decompress(chunk) if unpack else chunk
            passed = time.monotonic() - begin
            if not patient and passed > PATIENCE and came < CRAWL * passed:
                raise Slow(f"{came} bytes in {passed:.0f} s")
        if r.length:
            raise OSError("the connection ended early")
        if unpack:
            yield unpack.flush()


def get(url, patient=True, sha256="", **headers):
    data = b"".join(stream(url, patient, **headers))
    if sha256 and hashlib.sha256(data).hexdigest() != sha256:
        raise Wrong(CHANGED)
    return data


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


def usable(version, sdk, abis):
    m = version["manifest"]
    return m.get("usesSdk", {}).get("minSdkVersion", 1) <= sdk and (not m.get("nativecode") or set(abis) & set(m["nativecode"])) \
        and "Beta" not in version.get("releaseChannels", [])


def compact(index, sdk, abis):
    """What the store needs of a repository's list, without what this Android cannot run."""
    out = {}
    for package, p in index["packages"].items():
        m, best = p["metadata"], {}
        # The newest of each signer: Android refuses an update from another than the one it has the app from.
        for v in sorted((v for v in p["versions"].values() if usable(v, sdk, abis)), key=lambda v: -v["manifest"]["versionCode"]):
            best.setdefault(tuple(v["manifest"].get("signer", {}).get("sha256", [])), v)
        if not best or not PACKAGE.fullmatch(package):
            continue
        order = sorted(best.items(), key=lambda b: (m.get("preferredSigner") not in b[0], -b[1]["manifest"]["versionCode"]))
        text = re.sub(r"<[^>]+>", "", re.sub(r"<(br|/p|/li)\s*/?>", "\n", local(m.get("description"))))
        out[package] = {
            "name": local(m.get("name")) or package, "summary": local(m.get("summary")), "description": re.sub(r"\n{3,}", "\n\n", text).strip(),
            "developer": m.get("authorName", ""), "categories": m.get("categories", []),
            "icon": (local(m.get("icon")) or {}).get("name", ""), "updated": m.get("lastUpdated", 0), "homepage": m.get("webSite") or m.get("sourceCode", ""),
            "shots": [s["name"] for s in local((m.get("screenshots") or {}).get("phone")) or []][:6],
            "versions": [{
                "signers": list(signers), "version": v["manifest"].get("versionName", ""), "code": v["manifest"]["versionCode"],
                "file": v["file"]["name"], "sha256": v["file"]["sha256"], "size": v["file"]["size"], "warnings": sorted(v.get("antiFeatures", {})),
                "reach": [q["what"] for q in apk.powers(q["name"] for q in v["manifest"].get("usesPermission", []))],
            } for signers, v in order],
        }
    return out


FINGERPRINT = re.compile(r"[0-9a-f]{64}")


def address(text, cert=""):
    """Where a repository is and its key's fingerprint, out of what a person pasted: the address, or a link that has both."""
    text = text.strip()
    if "#" in text and re.match(r"https?://fdroid\.link/", text):
        text = text.split("#", 1)[1]
    text = re.sub(r"^fdroidrepos?://", "https://", text, flags=re.I)
    if "://" not in text:
        text = "https://" + text
    url = urllib.parse.urlsplit(text)
    if url.scheme != "https" or not url.hostname or "." not in url.hostname:
        raise Wrong("That isn’t the address of a repository. It starts with https.")
    cert = cert or urllib.parse.parse_qs(url.query).get("fingerprint", [""])[0]
    cert = re.sub(r"[\s:]", "", cert).lower()
    if not cert:
        raise Wrong("It needs the fingerprint of its key too. The page you have the address from should show it.")
    if not FINGERPRINT.fullmatch(cert):
        raise Wrong("That isn’t a whole fingerprint. It has 64 letters and digits.")
    return urllib.parse.urlunsplit(("https", url.netloc, url.path.rstrip("/"), "", "")), cert


class Repo:
    """One repository: where it is, whose signature its list must have, and that list."""

    def __init__(self, cache, id, name, url, cert, on=False, own=False, about="", size=0, mirrors=()):
        self.id, self.name, self.url, self.cert = id, name, url.rstrip("/"), cert.lower().replace(":", "")
        self.on, self.own, self.about, self.most, self.stamp = on, own, about, size, 0
        self.cache = cache
        self.kept, self.raw = cache / f"repo-{id}.json", cache / f"repo-{id}.index.gz"
        self.apps, self.mirrors, self.quick = {}, list(mirrors), ""      # quick: the place that was, when its own was slow
        self.list, self.why = "loading" if on else "off", ""    # off, loading, ready, ask (it costs mobile data), offline

    def state(self):
        return {"id": self.id, "name": self.name, "address": self.url, "on": self.on, "own": self.own, "about": self.about,
                "size": self.most, "list": self.list, "why": self.why, "count": len(self.apps)}

    def load(self, shape):
        """The list as it was last time. Its age, or None when there is none."""
        try:
            old = json.loads(self.kept.read_text())
            if old["shape"] != shape:
                return None
            self.apps, self.mirrors, self.quick, self.list = old["apps"], old["mirrors"], old["quick"], "ready"
            self.name = old["name"] if self.own else self.name
            self.stamp = old["timestamp"]
            return time.time() - self.kept.stat().st_mtime
        except (OSError, ValueError, KeyError):
            self.stamp = 0
            return None

    def forget(self):
        self.apps, self.list, self.why = {}, "off", ""
        self.stamp = 0
        self.kept.unlink(missing_ok=True)
        self.raw.unlink(missing_ok=True)

    def places(self):
        # Its own address first, as long as that is any quick. A mirror sees no more than that would, and what it sends
        # is checked the same way.
        return [*dict.fromkeys(p for p in (self.quick, self.url, *self.mirrors) if p)][:4]

    def anywhere(self, name, take):
        """`take` what is at `name`, from the first place that has it, as signed, and is quick. When two are slow it is the
        phone's own connection, and the second gets all the time it needs."""
        errors, slow = [], False
        for place in self.places():
            try:
                found = take(place + name, slow)
                if slow:
                    self.quick = place
                return found
            except Slow:
                slow = True
            except (OSError, Wrong) as e:
                errors.append(e)
        if slow:
            return take(self.url + name, True)
        raise errors[0]

    def fetch(self, shape):
        """Get the newest list, in a process of its own: a big one takes hundreds of megabytes to read and a tenth of that to keep."""
        job = {"cache": str(self.cache), "id": self.id, "name": self.name, "url": self.url, "cert": self.cert, "own": self.own,
               "stamp": self.stamp, "mirrors": self.mirrors, "quick": self.quick, "shape": shape}
        child = subprocess.run([sys.executable, __file__, "fetch"], input=json.dumps(job), stdout=subprocess.PIPE, text=True, errors="replace")
        try:
            answer = json.loads(child.stdout)
        except ValueError:
            answer = {"kind": "nonsense"}       # it says why on standard error
        if answer["kind"] == "wrong":
            raise Wrong(answer["why"])
        if answer["kind"] == "offline":
            raise OSError(answer["why"])
        if answer["kind"] != "ready" or self.load(shape) is None:
            raise ValueError("no list came of it")

    def fetch_here(self, shape):
        got = self.anywhere("", self.whole)
        if not got:
            self.kept.touch()
            return
        stamp, index = got
        self.apps = compact(index, shape[1], shape[2])
        about = index.get("repo", {})
        self.mirrors = [m["url"].rstrip("/") for m in about.get("mirrors", []) if m.get("url", "").startswith("https://")] or self.mirrors
        if self.own:
            self.name = local(about.get("name")) or self.name
        self.raw.write_bytes(gzip.compress(json.dumps(index).encode(), 4))
        write(self.kept, {"shape": shape, "timestamp": stamp, "name": self.name, "mirrors": self.mirrors, "quick": self.quick, "apps": self.apps})

    def whole(self, place, patient):
        """The list one place has and when it was made, or None when it is the one here. All of it from that place: a copy can
        be a day behind, and is as good as signed then too."""
        with tempfile.TemporaryDirectory(dir=self.cache) as d:
            jar = Path(d, "entry.jar")
            jar.write_bytes(get(place + "/entry.jar", patient))
            entry = json.loads(signed(jar, "entry.json", self.cert))
        if entry["timestamp"] < self.stamp:
            raise Wrong("It sent an older list than the one here, so that was left alone.")
        if entry["timestamp"] == self.stamp:
            return None

        def part(file):
            return json.loads(get(place + file["name"], patient, file["sha256"], **{"Accept-Encoding": "gzip"}))
        change = entry.get("diffs", {}).get(str(self.stamp))
        if change and self.raw.exists():
            return entry["timestamp"], merge(json.loads(gzip.decompress(self.raw.read_bytes())), part(change))
        return entry["timestamp"], part(entry["index"])

    def update(self, shape, force, metered):
        age = self.load(shape)
        if not force and (metered or age is not None and age < DAY):
            if age is None:
                self.list = "ask"
            return
        try:
            self.fetch(shape)
            self.list, self.why = "ready", ""
        except Wrong as e:
            self.why = str(e)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            self.why = f"Can’t reach {self.name}. Check the connection and try again." if isinstance(e, OSError) else f"{self.name} sent a list that makes no sense."
        if self.why and self.list != "ready":
            self.list = "offline"


# F-Droid's many kinds of app, and the lists of the store they belong in.
CATEGORIES = {
    "Chat": "Messaging|Phone & SMS|Social Network|Voice & Video Chat|Forum|Email|Contact|AI Chat|Push",
    "Games": "Games|Puzzle Game|Board Game|Casual Game|Action Game|Strategy Game|Card Game|Role-Playing Game|Word Game|Party Game|Shooter Game|"
             "Sport Game|Platformer Game|Visual Novel|Emulator|Game Helper",
    "Media": "Multimedia|Local Media Player|Online Media Player|Radio|Podcast|Recorder|Audiobook|Lyrics|Cast|Music Practice Tool|Ambient Sound",
    "Photos": "Graphics|Camera|Gallery|Draw|Wallpaper|Icon Pack|Theming",
    "News": "Reading|News|Ebook Reader|Religion",
    "Learn": "Science & Education|Translation & Dictionary|Educational Game",
    "Internet": "Internet|Browser|Download|Bookmark|Cloud Storage & File Sync|File Transfer|VPN & Proxy|DNS & Hosts|Weather",
    "Work": "Writing|Office|Note|Task|Calendar & Agenda|Text Editor|Money|Finance Manager|Time|Timer|Time Tracker|Schedule|Habit Tracker|Wallet",
    "Code": "Development|Code & Forge",
    "Tools": "System|Connectivity|Security|Navigation|Launcher|Keyboard & IME|App Manager|File Manager|Calculator|Clock|Alarm Clock|"
             "Sports & Health|Automation|Password & 2FA|Location Tracker & Sharer|Public Transport|Workout|Health Manager",
}
CATEGORIES = {c: set(kinds.split("|")) for c, kinds in CATEGORIES.items()}
TITLES = {c: title for c, title, _ in KINDS}


class Android:
    def __init__(self, config, cache, changed, metered=lambda: False, languages=("en",)):
        self.config = config or {}
        self.cache, self.changed, self.metered = cache, changed, metered
        self.languages = [*dict.fromkeys([re.split(r"[_.@]", n)[0] for n in languages if n[:1].islower()] + ["en"])]
        self.lock = threading.Lock()
        self.kept = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
        self.memory = self.kept / "rime-apps/android.json"
        self.root = Path(self.config.get("root", "/var/lib/waydroid/rootfs"))
        self.known = {}                 # installed from here: package to version code and signers
        self.have = {}                  # what Android says it has, by package
        self.sdk, self.abis = self.config.get("sdk", 33), [ABI]
        self.opened = None              # the app file a person is looking at
        old = {}
        try:
            old = json.loads(self.memory.read_text())
            self.known = {p: {"code": k["code"], "signers": k["signers"]} for p, k in old["known"].items()}
        except (OSError, ValueError, KeyError, TypeError):
            pass
        choices = old.get("repos", {})
        self.repos = [Repo(cache, **{**r, "on": choices.get(r["id"], r.get("on", False))}) for r in self.config.get("repos", [])]
        self.repos += [Repo(cache, r["id"], r["name"], r["url"], r["cert"], on=choices.get(r["id"], True), own=True) for r in old.get("added", [])]

    def remember(self):
        self.memory.parent.mkdir(parents=True, exist_ok=True)
        write(self.memory, {"known": self.known, "repos": {r.id: r.on for r in self.repos},
                            "added": [{"id": r.id, "name": r.name, "url": r.url, "cert": r.cert} for r in self.repos if r.own]})

    # ── Android itself ───────────────────────────────────────────────────────────────────────────────────────────

    def there(self):
        """absent, setup (Android itself is not on the phone yet) or ready."""
        return "absent" if not shutil.which("rime-android-pm") else "ready" if self.root.is_dir() else "setup"

    @staticmethod
    def ask(*args, heard=lambda line: None):
        """Ask Android something. Its last line is the answer, and those before it say how far it is."""
        p = subprocess.Popen(["rime-android-pm", *map(str, args)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, errors="replace")
        last = {}
        for line in p.stdout:
            try:
                said = json.loads(line)
            except ValueError:
                continue
            if isinstance(said, dict):
                last = said
                heard(said)
        p.wait()
        return last if "ok" in last else {"ok": False, "code": "NO_ANSWER"}

    def look(self):
        """What Android is and has. It is woken only when its apps changed since the last time."""
        if self.there() != "ready":
            return
        apps = self.ask("list")
        if apps["ok"]:
            self.have = {a["package"]: a for a in apps.get("apps", [])}
        facts = self.ask("facts")
        if facts["ok"]:
            self.sdk, self.abis = facts.get("sdk") or self.sdk, facts.get("abis") or self.abis

    def launcher(self, package):
        """Waydroid writes one for each app that has a window, as soon as Android has it."""
        return self.kept / "applications" / f"waydroid.{package}.desktop"

    def installed(self):
        out = {}
        for f in self.launcher("*").parent.glob("waydroid.*.desktop"):
            entry, package = desktop_entry(f), f.name[len("waydroid."):-len(".desktop")]
            if entry.get("NoDisplay") != "true" and entry.get("Name") and not self.have.get(package, {}).get("system"):
                out[package] = {"name": entry["Name"], "icon": entry.get("Icon", ""), "version": self.have.get(package, {}).get("versionName", "")}
        for package, a in self.have.items():
            if not a.get("system") and package not in out:
                out[package] = {"name": a.get("name") or package, "icon": "", "version": a.get("versionName", "")}
        return out

    def set_up(self):
        # Waydroid's own way in: it asks which Android to download, and opens it afterwards.
        subprocess.Popen(["waydroid", "first-launch"], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)

    def state(self):
        there = self.there()
        if there == "absent":
            return {"there": there}
        installed = self.installed()
        return {"there": there, "installed": installed, "play": self.launcher(PLAY).exists(), "repos": [r.state() for r in self.repos],
                "count": len({p for r in self.repos for p in r.apps}), "updates": self.updates(installed), "categories": self.categories()}

    # ── repositories ─────────────────────────────────────────────────────────────────────────────────────────────

    def shape(self):
        return [FORMAT, self.sdk, self.abis]

    def check(self, force=False, only=None):
        """Fetch the lists that are a day old. Only once Android is there to use them, and on mobile data only when asked."""
        if self.there() != "ready":
            return
        for repo in list(self.repos):
            if repo.on and only in (None, repo.id):
                with self.lock:
                    repo.update(self.shape(), force, self.metered())
                self.changed()

    def repo(self, id):
        found = next((r for r in self.repos if r.id == id), None)
        if not found:
            raise Wrong("There is no such repository.")
        return found

    def use(self, id, on):
        repo = self.repo(id)
        repo.on = on
        if on:
            repo.list, repo.why = "loading" if repo.list != "ready" else "ready", ""
        else:
            repo.forget()
        self.remember()
        self.changed()
        if on:
            self.check(force=True, only=id)

    def add(self, text, cert=""):
        """Add a repository by its address and its key's fingerprint, once its list has come and is signed by that key."""
        url, cert = address(text, cert)
        with self.lock:
            there = next((r for r in self.repos if r.cert == cert), None)
            if there:
                raise Wrong(f"{there.name} is in the list already.")
            error = None
            for place in dict.fromkeys((url, *([url + "/repo"] if not url.endswith("/repo") else []))):
                repo = Repo(self.cache, hashlib.sha256(cert.encode()).hexdigest()[:12], urllib.parse.urlsplit(url).hostname, place, cert, on=True, own=True)
                try:
                    repo.fetch(self.shape())
                    repo.list = "ready"
                    self.repos.append(repo)
                    break
                except Wrong as e:
                    error = e
                except OSError:
                    error = error or Wrong("There is no F-Droid repository at that address, or the connection is down.")
                except (ValueError, KeyError, TypeError, AttributeError):
                    error = Wrong("What is at that address isn’t a list of apps.")
                repo.forget()
            else:
                raise error
        self.remember()
        self.changed()
        return repo

    def drop(self, id):
        repo = self.repo(id)
        if not repo.own:
            raise Wrong(f"{repo.name} comes with Rime. Turn it off instead.")
        self.repos.remove(repo)
        repo.forget()
        self.remember()
        self.changed()

    # ── what they offer ──────────────────────────────────────────────────────────────────────────────────────────

    def signers(self, package):
        """Whose signature the version on this phone has. Empty: there is none, or Android does not say."""
        return self.have.get(package, {}).get("signers") or (self.known.get(package, {}).get("signers", []) if package in self.have else [])

    def offer(self, package):
        """The repository and the version of an app that goes on this phone: the first that has it, or, over one that is
        here, the newest its signer made."""
        found = [(r, a, v) for r in self.repos if (a := r.apps.get(package)) for v in a["versions"]]
        mine = set(self.signers(package))
        same = [f for f in found if mine & set(f[2]["signers"])]
        if same:
            return max(same, key=lambda f: f[2]["code"])
        return found[0] if found else None

    def updates(self, installed):
        """For the apps that came from here. Google Play looks after its own."""
        out = []
        for package, known in self.known.items():
            offer = self.offer(package) if package in installed else None
            if offer and offer[2]["code"] > self.have.get(package, known).get("versionCode", known["code"]) \
                    and (not self.signers(package) or set(self.signers(package)) & set(offer[2]["signers"])):
                out.append({"id": package, "name": offer[1]["name"], "icon": installed[package]["icon"], "version": offer[2]["version"]})
        return out

    def packages(self):
        """Every app there is, each from the first repository that has it."""
        out = {}
        for r in self.repos:
            for p, a in r.apps.items():
                out.setdefault(p, (r, a))
        return out

    def categories(self):
        count = dict.fromkeys(CATEGORIES, 0)
        for _, a in self.packages().values():
            for c in self.belongs(a):
                count[c] += 1
        return [{"id": c, "title": TITLES[c], "count": n} for c, n in count.items() if n]

    @staticmethod
    def belongs(a):
        return [c for c, kinds in CATEGORIES.items() if kinds.intersection(a["categories"])] or ["Tools"]

    @staticmethod
    def card(package, repo, a):
        return {"kind": "android", "id": package, "name": a["name"], "summary": a["summary"], "icon": repo.places()[0] + a["icon"] if a["icon"] else "",
                "fit": "phone", "with": "", "from": repo.name, "download": a["versions"][0]["size"]}

    def app(self, package):
        offer = self.offer(package)
        if not offer:
            there = self.installed().get(package, {"name": package, "icon": "", "version": ""})
            return {"kind": "android", "id": package, "name": there["name"], "summary": "", "icon": there["icon"], "version": there["version"], "fit": "", "with": ""}
        repo, a, v = offer
        return {**self.card(package, repo, a), "download": v["size"], **{k: a[k] for k in ("description", "developer", "homepage")},
                **{k: v[k] for k in ("version", "warnings")}, "reach": [{"what": w} for w in v["reach"]], "date": a["updated"] // 1000, "free": True, "verified": False,
                "shots": [{"url": repo.places()[0] + s, "width": 0, "height": 0} for s in a["shots"]]}

    def listed(self, category):
        """The newest first: these repositories count nobody, so they cannot say what people use."""
        if self.there() != "ready":
            return []
        found = [(p, r, a) for p, (r, a) in self.packages().items() if category in self.belongs(a)]
        return [self.card(*f) for f in sorted(found, key=lambda f: -f[2]["updated"])]

    def search(self, text):
        """How well each app fits what was typed, best first: (0 its very name, 1 how its name starts, 2 a word of its name,
        3 what it does, its card)."""
        if self.there() != "ready":
            return []
        low, out = " ".join(text.lower().split()), []
        for p, (r, a) in self.packages().items():
            name = a["name"].lower()
            tier = 0 if name == low else 1 if name.startswith(low) else 2 if starts(text, a["name"]) else 3 if len(low) > 2 and starts(text, a["summary"]) else 4
            if tier < 4 and low:
                out.append((tier, -a["updated"], self.card(p, r, a)))
        return [(tier, card) for tier, _, card in sorted(out, key=lambda x: x[:2])]

    # ── a file a person opened ───────────────────────────────────────────────────────────────────────────────────

    def version_of(self, sdk):
        return "Android " + VERSIONS[sdk] if sdk in VERSIONS else "a newer Android"

    def open(self, path):
        """What an app file is, and whether it can go on this phone. Nothing is installed here."""
        path = Path(path)
        self.close()
        place = tempfile.TemporaryDirectory(dir=self.cache, prefix="opened-")
        try:
            self.look()
            file = apk.File(path, place.name, self.abis, self.languages, shutil.disk_usage(self.cache).free)
            now, before = file.signed(self.sdk)
        except apk.Unreadable as e:
            place.cleanup()
            raise Wrong(str(e)) from None
        except Exception:
            place.cleanup()
            raise
        facts, prints = file.facts(), [apk.fingerprint(c) for c in now]
        picture, kind = file.base.icon()
        icon = Path(place.name, "icon" + kind) if picture else ""
        if picture:
            icon.write_bytes(picture)
        here = self.have.get(facts["id"])
        other = bool(here and self.signers(facts["id"]) and not set(self.signers(facts["id"])) & {*prints, *map(apk.fingerprint, before)})
        listed = next((r.name for r in self.repos if (a := r.apps.get(facts["id"])) and any(set(prints) & set(v["signers"]) for v in a["versions"])), "")
        free = shutil.disk_usage(self.cache).free
        problem = ""
        if file.abis() and not set(file.abis()) & set(self.abis):
            problem = str(apk.WrongProcessor(file.abis()))
        elif facts["minSdk"] > self.sdk:
            problem = f"It needs {self.version_of(facts['minSdk'])}, and this phone has {self.version_of(self.sdk)}."
        elif file.base.test:
            problem = REASONS["INSTALL_FAILED_TEST_ONLY"]
        elif other:
            problem = "The version on this phone was signed by someone else, so this may not be from the same maker. Android won’t put it over that one."
        elif here and here["versionCode"] > facts["code"]:
            problem = f"A newer version, {here.get('versionName') or here['versionCode']}, is on this phone already."
        elif facts["size"] * 2 > free:
            problem = REASONS["NO_SPACE"]
        stat = path.stat()
        self.opened = {"place": place, "file": file, "token": os.path.basename(place.name), "id": facts["id"], "code": facts["code"], "signers": prints,
                       "problem": problem, "stat": (stat.st_ino, stat.st_size, stat.st_mtime_ns)}
        return {"kind": "android", "file": self.opened["token"], "from": path.name, "id": facts["id"], "name": facts["name"], "version": facts["version"],
                "icon": str(icon), "size": facts["size"], "reach": facts["reach"], "signer": apk.who(now[0]), "fingerprint": prints[0], "listed": listed,
                "here": {"version": here.get("versionName", ""), "same": here["versionCode"] == facts["code"]} if here else None,
                "problem": problem, "clash": other, "data": facts["extra"], "summary": "", "fit": "phone", "with": ""}

    def token(self):
        return self.opened and self.opened["token"]

    def close(self):
        if self.opened:
            self.opened["place"].cleanup()
            self.opened = None

    # ── installing ───────────────────────────────────────────────────────────────────────────────────────────────

    def hand_over(self, files, package, code, signers, step):
        def heard(line):
            word = line.get("step")
            if word:
                part = {"starting": 0.9, "copying": 0.92 + 0.05 * line.get("percent", 0) / 100, "installing": 0.97}.get(word)
                if part:
                    step("installing", part)
        step("installing", 0.9)
        answer = self.ask("install", *(["--replace"] if package in self.have or self.launcher(package).exists() else []), *files, heard=heard)
        if not answer["ok"]:
            raise Wrong(reason(answer, "install"))
        self.known[package] = {"code": code, "signers": signers}
        self.remember()
        self.look()

    def do_install(self, job, step):
        if self.there() != "ready":
            raise Wrong(REASONS["NOT_SET_UP"])
        if job.get("file"):
            return self.install_opened(job, step)
        offer = self.offer(job["id"])
        if not offer:
            raise Wrong("That app isn’t in any list that is turned on.")
        repo, _, v = offer
        if self.signers(job["id"]) and not set(self.signers(job["id"])) & set(v["signers"]):
            raise Wrong(REASONS["INSTALL_FAILED_UPDATE_INCOMPATIBLE"])
        with tempfile.TemporaryDirectory(dir=self.cache) as d:
            to = Path(d, f"{job['id']}.apk")

            def take(url, patient):
                seen, done = hashlib.sha256(), 0
                with open(to, "wb") as f:
                    for chunk in stream(url, patient):
                        if job["cancel"].is_cancelled():
                            return False
                        f.write(chunk)
                        seen.update(chunk)
                        done += len(chunk)
                        step("downloading", 0.9 * min(1, done / max(1, v["size"])))
                if seen.hexdigest() != v["sha256"]:
                    raise Wrong(CHANGED)
                return True
            if repo.anywhere(v["file"], take):
                self.hand_over([to], job["id"], v["code"], v["signers"], step)

    do_update = do_install

    def install_opened(self, job, step):
        o = self.opened
        if not o or o["token"] != job["file"] or o["id"] != job["id"]:
            raise Wrong("That file isn’t open any more. Open it again.")
        if o["problem"]:
            raise Wrong(o["problem"])
        # The one that was looked at, and not what took its place since.
        try:
            stat = o["file"].path.stat()
        except OSError:
            raise Wrong("The file is gone.") from None
        if (stat.st_ino, stat.st_size, stat.st_mtime_ns) != o["stat"]:
            raise Wrong("The file changed after it was opened. Open it again.")
        self.hand_over(o["file"].files, o["id"], o["code"], o["signers"], step)

    def do_remove(self, job, step):
        if not PACKAGE.fullmatch(job["id"]):
            raise Wrong(REASONS["NOT_INSTALLED"])
        step("removing", 0.5)
        answer = self.ask("remove", job["id"])
        if not answer["ok"]:
            raise Wrong(reason(answer, "remove"))
        self.known.pop(job["id"], None)
        self.have.pop(job["id"], None)
        self.remember()
        self.look()


def main():
    """The other end of Repo.fetch."""
    job = json.load(sys.stdin)
    repo = Repo(Path(job["cache"]), job["id"], job["name"], job["url"], job["cert"], own=job["own"])
    repo.stamp, repo.mirrors, repo.quick = job["stamp"], job["mirrors"], job["quick"]
    try:
        repo.fetch_here(job["shape"])
        answer = {"kind": "ready"}
    except Wrong as e:
        answer = {"kind": "wrong", "why": str(e)}
    except OSError as e:
        answer = {"kind": "offline", "why": str(e)}
    print(json.dumps(answer))


if __name__ == "__main__":
    main()
