"""What the store's helper makes of Flathub's and F-Droid's lists and of app files, with no network and no Android. Run in the package's build."""
import base64
import functools
import gzip
import hashlib
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

import rime_apps_android as droid
import rime_apps_catalogue as catalogue
import test_apk

XML = """<components>
<component type="desktop-application"><id>org.a.Phone</id><name>Tide Table</name><name xml:lang="de">Gezeiten</name><summary>When the water comes</summary>
 <description><p>One  two.</p><ul><li>three</li></ul></description><developer><name xml:lang="be">Не</name><name>Someone</name></developer>
 <categories><category>Utility</category></categories><keywords><keyword>sea</keyword></keywords><project_license>MIT</project_license>
 <requires><display_length compare="ge">360</display_length></requires><supports><control>touch</control></supports>
 <screenshots><screenshot><image width="1000" height="600">https://x/wide.png</image></screenshot><screenshot><image width="300" height="600">https://x/tall.png</image></screenshot></screenshots>
 <releases><release version="2.0" timestamp="1788220800"/><release version="1.0" timestamp="1"/></releases><bundle type="flatpak">app/org.a.Phone/aarch64/stable</bundle></component>
<component type="desktop-application"><id>org.a.Desk</id><name>Tidewater</name><summary>Ships</summary><categories><category>Game</category></categories>
 <requires><display_length compare="ge">1024</display_length></requires><bundle type="flatpak">app/org.a.Desk/aarch64/stable</bundle></component>
<component type="desktop-application"><id>org.a.Silent</id><name>Quiet</name><summary>Says nothing of its size</summary><bundle type="flatpak">app/org.a.Silent/aarch64/stable</bundle></component>
<component type="addon"><id>org.a.Addon</id><name>Tide add-on</name><bundle type="flatpak">runtime/org.a.Addon/aarch64/stable</bundle></component>
</components>"""


class Flathub(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.place, self.cache = Path(self.dir.name, "list"), Path(self.dir.name)
        self.place.mkdir()
        (self.place / "appstream.xml.gz").write_bytes(gzip.compress(XML.encode()))
        self.apps = self.load("en_AU")
        for a in self.apps.values():
            a["installs"] = 0

    def load(self, language):
        return catalogue.load(self.place, self.cache, [language + ".UTF-8", "C"], 432)

    def test_an_app(self):
        a = self.apps["org.a.Phone"]
        self.assertEqual((a["name"], a["version"], a["developer"], a["free"]), ("Tide Table", "2.0", "Someone", True))
        self.assertEqual(a["description"], "One two.\n\n• three")
        self.assertEqual([s["url"] for s in a["shots"]], ["https://x/tall.png", "https://x/wide.png"])
        self.assertEqual(self.load("de")["org.a.Phone"]["name"], "Gezeiten")
        self.assertNotIn("org.a.Addon", self.apps)

    def test_what_fits(self):
        self.assertEqual({i: a["fit"] for i, a in self.apps.items()}, {"org.a.Phone": "phone", "org.a.Desk": "wide", "org.a.Silent": "unknown"})

    def test_search(self):
        self.assertEqual(catalogue.search(self.apps, "tide"), ["org.a.Phone", "org.a.Desk"])
        self.assertEqual(catalogue.search(self.apps, "sea"), ["org.a.Phone"])
        self.assertEqual(catalogue.search(self.apps, "zebra"), [])
        self.assertEqual(catalogue.search(self.apps, "  "), [])

    def test_lists(self):
        self.assertEqual(catalogue.listed(self.apps, "Phone"), ["org.a.Phone"])
        self.assertEqual({c["id"]: c["count"] for c in catalogue.categories(self.apps)}, {"Phone": 1, "Games": 1, "Tools": 2})
        self.assertEqual({c["id"]: c["count"] for c in catalogue.categories(self.apps, {"org.a.Desk"})}, {"Phone": 1, "Tools": 2})


PM = f"#!{sys.executable}\n" + r"""
import json, os, sys
sys.path[:0] = [os.environ["MODULES"]]
import rime_apps_apk as apk
home = os.environ["XDG_DATA_HOME"]
kept, launchers = home + "/android.json", home + "/applications/"
have = json.load(open(kept)) if os.path.exists(kept) else {}
def end(**answer):
    json.dump(have, open(kept, "w"))
    print(json.dumps(answer))
    sys.exit(0 if answer["ok"] else 1)
def refuse(code):
    end(ok=False, code=code, detail="")
act, args = sys.argv[1], sys.argv[2:]
with open(home + "/asked", "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
if act == "facts":
    end(ok=True, state="awake", sdk=33, abis=["arm64-v8a", "armeabi-v7a"])
if act == "list":
    end(ok=True, apps=[{"package": "com.android.settings", "name": "Settings", "versionCode": 33, "versionName": "13", "system": True}, *have.values()])
if act == "remove":
    if args[0] not in have:
        refuse("NOT_INSTALLED")
    del have[args[0]]
    os.remove(launchers + f"waydroid.{args[0]}.desktop")
    end(ok=True, package=args[0])
print(json.dumps({"step": "copying", "percent": 50}), flush=True)
print("a line that is none of ours")
base = apk.Apk([a for a in args if a != "--replace"][0])
if base.package == "org.b.refused":
    refuse("INSTALL_FAILED_MISSING_SHARED_LIBRARY")
if base.package in have and "--replace" not in args:
    refuse("INSTALL_FAILED_ALREADY_EXISTS")
signers = [apk.fingerprint(c) for c in apk.signers([a for a in args if a != "--replace"][0])[0]]
have[base.package] = {"package": base.package, "name": base.name(), "versionCode": base.code, "versionName": base.version(), "system": False, "signers": signers}
open(launchers + f"waydroid.{base.package}.desktop", "w").write(f"[Desktop Entry]\nName={base.name()}\nIcon=/x.png\n")
end(ok=True, package=base.package, launcher=True)
"""


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Android(unittest.TestCase):
    """Repositories signed the way F-Droid's is, served from this machine, app files, and something that answers as Android would."""

    @classmethod
    def setUpClass(cls):
        cls.keys = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.keys.cleanup)
        test_apk.keys(cls.keys.name, "ours", "theirs", "other")
        cls.ours, cls.theirs, cls.other = (sha(test_apk.certificate(f"{cls.keys.name}/{k}")) for k in ("ours", "theirs", "other"))

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home, self.web = Path(d.name, "home"), Path(d.name, "web")
        for sub in ("cache", "data/applications", "bin", "rootfs"):
            (self.home / sub).mkdir(parents=True)
        (self.home / "bin/rime-android-pm").write_text(PM)
        (self.home / "bin/rime-android-pm").chmod(0o755)
        before = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(before)))
        os.environ.update(XDG_DATA_HOME=str(self.home / "data"), PATH=f"{self.home}/bin:{os.environ['PATH']}", MODULES=os.path.dirname(droid.__file__))
        self.fetched = fetched = []

        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *_):
                fetched.append(self.path)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(self.web)))
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        self.url = f"http://127.0.0.1:{server.server_port}"
        self.metered = False
        self.apps = {"org.b.notes": [(1, "ours")], "org.b.refused": [(1, "ours")]}
        self.publish(100)

    def apk(self, package, code=1, key="ours", **how):
        return test_apk.sign(test_apk.make(package, code, **how), f"{self.keys.name}/{key}")

    def index(self, where, apps):
        packages = {}
        for package, versions in apps.items():
            found = {}
            for code, key in versions:
                body = self.apk(package, code, key)
                (where / f"{package}_{code}.apk").write_bytes(body)

                def version(number, **manifest):
                    return {"file": {"name": f"/{package}_{code}.apk", "sha256": sha(body), "size": len(body)},
                            "manifest": {"versionCode": number, "versionName": f"{number}.0", "signer": {"sha256": [getattr(self, key)]}, **manifest}}
                found |= {f"{code}": version(code, usesPermission=[{"name": "android.permission.CAMERA"}]), "new": version(90, usesSdk={"minSdkVersion": 99}),
                          "mips": version(91, nativecode=["mips"])}
            packages[package] = {"metadata": {"name": {"en-US": "Notes " + package[-3:]}, "summary": {"en-US": "Writes"}, "categories": ["Writing"],
                                              "lastUpdated": versions[-1][0]}, "versions": found}
        return {"repo": {"name": {"en-US": "Ours"}, "mirrors": []}, "packages": packages}

    def publish(self, stamp, key="ours", place="repo", apps=None, tamper=None, change=None):
        where = self.web / place
        where.mkdir(parents=True, exist_ok=True)
        data = json.dumps(self.index(where, self.apps if apps is None else apps)).encode()
        (where / "index-v2.json").write_bytes(data)
        diffs = {}
        if change:
            (where / "diff.json").write_bytes(json.dumps(change[1]).encode())
            diffs = {str(change[0]): {"name": "/diff.json", "sha256": sha((where / "diff.json").read_bytes())}}
        entry = json.dumps({"timestamp": stamp, "index": {"name": "/index-v2.json", "sha256": sha(data)}, "diffs": diffs}).encode()

        def b64(x):
            return base64.b64encode(hashlib.sha256(x).digest()).decode()
        manifest = f"Manifest-Version: 1.0\r\n\r\nName: entry.json\r\nSHA-256-Digest: {b64(entry)}\r\n\r\n".encode()
        sf = f"Signature-Version: 1.0\r\nSHA-256-Digest-Manifest: {b64(manifest)}\r\n\r\n".encode()
        k = f"{self.keys.name}/{key}"
        block = subprocess.run(["openssl", "cms", "-sign", "-binary", "-noattr", "-signer", k + ".crt", "-inkey", k + ".key", "-outform", "DER"],
                               input=sf, capture_output=True, check=True).stdout
        files = {"META-INF/MANIFEST.MF": manifest, "META-INF/1.SF": sf, "META-INF/1.RSA": block, "entry.json": entry}
        files.update(tamper(files) if tamper else {})
        with zipfile.ZipFile(where / "entry.jar", "w") as z:
            for name, body in files.items():
                z.writestr(name, body)

    def android(self, check=True):
        repos = [{"id": "first", "name": "First", "url": self.url + "/repo", "cert": self.ours, "on": True, "about": "", "size": 1},
                 {"id": "second", "name": "Second", "url": self.url + "/more", "cert": self.theirs}]
        a = droid.Android({"sdk": 30, "root": str(self.home / "rootfs"), "repos": repos}, self.home / "cache", lambda: None, lambda: self.metered)
        a.look()
        if check:
            a.check()
        return a

    def run_job(self, android, act, package, **more):
        job = {"id": package, "file": "", "cancel": type("C", (), {"is_cancelled": staticmethod(lambda: False)}), **more}
        steps = []
        getattr(android, "do_" + act)(job, lambda *s: steps.append(s))
        return steps

    def asked(self):
        return [json.loads(line) for line in (self.home / "data/asked").read_text().splitlines()]

    # ── lists ──

    def test_the_lists_it_comes_with(self):
        a = self.android()
        first, second = a.repos
        self.assertEqual((first.list, first.why, second.list), ("ready", "", "off"))
        self.assertFalse([p for p in self.fetched if p.startswith("/more")])
        # Not the newer versions this Android or this processor cannot run.
        self.assertEqual(a.app("org.b.notes")["version"], "1.0")
        self.assertEqual([c["id"] for _, c in a.search("notes tes")], ["org.b.notes"])
        self.assertEqual(a.app("org.b.notes")["reach"], [{"what": "The camera"}])
        self.assertEqual((a.state()["count"], a.categories()), (2, [{"id": "Work", "title": "Work and notes", "count": 2}]))
        self.fetched.clear()
        self.assertEqual(self.android().repos[0].list, "ready")      # kept, and not a day old
        self.assertEqual(self.fetched, [])

    def test_nothing_before_android_is_there(self):
        (self.home / "rootfs").rmdir()
        a = self.android()
        self.assertEqual((a.state()["there"], self.fetched), ("setup", []))
        self.assertFalse((self.home / "data/asked").exists())
        with self.assertRaisesRegex(droid.Wrong, "isn’t set up"):
            self.run_job(a, "install", "org.b.notes")

    def test_mobile_data(self):
        self.metered = True
        a = self.android()
        self.assertEqual((a.repos[0].list, self.fetched), ("ask", []))
        a.check(force=True)
        self.assertEqual(a.repos[0].list, "ready")

    def refused(self, words, **how):
        self.publish(100, **how)
        a = self.android()
        self.assertEqual((a.repos[0].list, a.repos[0].apps), ("offline", {}))
        self.assertIn(words, a.repos[0].why)

    def test_someone_else_signed(self):
        self.refused("someone else", key="theirs")

    def test_entry_changed(self):
        self.refused("changed after", tamper=lambda f: {"entry.json": f["entry.json"].replace(b"100", b"101")})

    def test_manifest_changed(self):
        self.refused("changed after", tamper=lambda f: {"META-INF/MANIFEST.MF": f["META-INF/MANIFEST.MF"] + b"\r\n"})

    def test_signature_changed(self):
        self.refused("signature", tamper=lambda f: {"META-INF/1.SF": f["META-INF/1.SF"] + b"X: y\r\n"})

    def test_no_signature(self):
        self.refused("isn’t signed", tamper=lambda f: {"META-INF/2.RSA": b""})

    def test_index_changed(self):
        with open(self.web / "repo/index-v2.json", "ab") as f:
            f.write(b" ")
        repo = self.android().repos[0]
        self.assertEqual(repo.list, "offline")
        self.assertIn("isn’t what was signed", repo.why)

    def test_an_older_list(self):
        a = self.android()
        self.publish(99)
        a.check(force=True)
        self.assertIn("older", a.repos[0].why)
        self.assertIn("org.b.notes", a.repos[0].apps)

    def test_only_what_changed(self):
        a = self.android()
        self.publish(200, change=(100, {"packages": {"org.b.refused": None, "org.b.notes": {"metadata": {"summary": {"en-US": "Writes more"}}}}}))
        self.fetched.clear()
        a.check(force=True)
        self.assertEqual(self.fetched, ["/repo/entry.jar", "/repo/diff.json"])
        self.assertEqual({p: x["summary"] for p, x in a.repos[0].apps.items()}, {"org.b.notes": "Writes more"})

    def test_a_slow_place(self):
        """Another copy is used when the first crawls, and it is held to the same signature."""
        self.publish(100, place="copy")
        for name in ("PATIENCE", "CRAWL"):
            self.addCleanup(setattr, droid, name, getattr(droid, name))
        a = self.android(check=False)
        repo = a.repos[0]
        repo.mirrors = [self.url + "/copy"]
        droid.PATIENCE, droid.CRAWL = 0, 1 << 40        # everything crawls
        self.fetched.clear()
        repo.fetch_here(a.shape())
        self.assertEqual(self.fetched, ["/repo/entry.jar", "/copy/entry.jar", "/copy/index-v2.json"])
        self.assertEqual(repo.places(), [self.url + "/copy", self.url + "/repo"])
        droid.PATIENCE, droid.CRAWL = 6, 60_000
        repo.quick, repo.stamp, repo.apps = "", 0, {}
        (self.web / "repo/index-v2.json").write_bytes(b"{}")        # an old one
        repo.fetch_here(a.shape())
        self.assertIn("org.b.notes", repo.apps)

    # ── adding and choosing them ──

    def test_on_and_off(self):
        self.publish(5, "theirs", "more", {"org.c.maps": [(3, "theirs")]})
        a = self.android()
        a.use("second", True)
        self.assertEqual((a.repos[1].list, a.app("org.c.maps")["from"]), ("ready", "Second"))
        a.use("first", False)
        self.assertEqual((a.repos[0].list, set(a.packages())), ("off", {"org.c.maps"}))
        self.assertEqual([r.on for r in self.android().repos], [False, True])

    def test_one_of_your_own(self):
        self.publish(5, "other", "own/repo", {"org.c.maps": [(3, "other")]})
        a = self.android()
        real, droid.address = droid.address, lambda text, cert: (text, cert)      # this machine has no https
        self.addCleanup(setattr, droid, "address", real)
        with self.assertRaisesRegex(droid.Wrong, "First is in the list already"):
            a.add(self.url + "/repo", self.ours)
        with self.assertRaisesRegex(droid.Wrong, "someone else"):
            a.add(self.url + "/own/repo", "0" * 64)
        with self.assertRaisesRegex(droid.Wrong, "no F-Droid repository"):
            a.add(self.url + "/nothing", self.other)
        self.assertEqual(len(a.repos), 2)
        made = a.add(self.url + "/own", self.other)          # without the last part of its address, as people write it
        self.assertEqual((made.url, made.name, made.list), (self.url + "/own/repo", "Ours", "ready"))
        b = self.android()
        self.assertEqual((b.repos[2].own, b.app("org.c.maps")["version"]), (True, "3.0"))
        with self.assertRaisesRegex(droid.Wrong, "comes with Rime"):
            b.drop("first")
        b.drop(made.id)
        self.assertEqual((len(self.android().repos), [f.name for f in (self.home / "cache").glob(f"*{made.id}*")]), (2, []))

    def test_addresses(self):
        cert = "AB:" * 31 + "AB"
        want = ("https://x.org/fdroid/repo", "ab" * 32)
        for text in ("https://x.org/fdroid/repo?fingerprint=" + "AB" * 32, "fdroidrepos://x.org/fdroid/repo?fingerprint=" + "AB" * 32,
                     "https://fdroid.link/#https://x.org/fdroid/repo?fingerprint=" + "ab" * 32):
            self.assertEqual(droid.address(text), want)
        self.assertEqual(droid.address(" x.org/fdroid/repo/ ", cert), want)
        for text, cert, why in (("http://x.org/repo", cert, "https"), ("file:///etc", cert, "https"), ("hello", cert, "https"), ("https://x.org/repo", "", "fingerprint"),
                                ("https://x.org/repo", "abc", "whole fingerprint")):
            with self.assertRaisesRegex(droid.Wrong, why):
                droid.address(text, cert)

    # ── apps ──

    def test_get_update_remove(self):
        a = self.android()
        steps = self.run_job(a, "install", "org.b.notes")
        self.assertEqual({s for s, _ in steps}, {"downloading", "installing"})
        self.assertEqual([d for _, d in steps], sorted(d for _, d in steps))
        self.assertEqual({p: i["name"] for p, i in a.state()["installed"].items()}, {"org.b.notes": "Notes"})     # and not Android's own Settings
        self.assertEqual(a.state()["updates"], [])
        self.apps["org.b.notes"] = [(2, "ours")]
        self.publish(200)
        a.check(force=True)
        self.assertEqual([(u["id"], u["version"]) for u in a.state()["updates"]], [("org.b.notes", "2.0")])
        self.run_job(a, "update", "org.b.notes")
        self.assertEqual([x[:2] for x in self.asked() if x[0] == "install"][-1], ["install", "--replace"])
        self.assertEqual((a.state()["updates"], a.state()["installed"]["org.b.notes"]["version"]), ([], "2.0"))
        self.run_job(a, "remove", "org.b.notes")
        self.assertEqual(a.state()["installed"], {})

    def test_an_update_from_someone_else(self):
        a = self.android()
        self.run_job(a, "install", "org.b.notes")
        self.apps["org.b.notes"] = [(5, "theirs")]
        self.publish(200)
        a.check(force=True)
        self.assertEqual(a.state()["updates"], [])
        with self.assertRaisesRegex(droid.Wrong, "signed by someone else"):
            self.run_job(a, "install", "org.b.notes")
        self.apps["org.b.notes"] = [(5, "theirs"), (4, "ours")]       # one of each: the one that fits what is here
        self.publish(300)
        a.check(force=True)
        self.assertEqual([u["version"] for u in a.state()["updates"]], ["4.0"])

    def test_not_what_was_signed(self):
        a = self.android()
        (self.web / "repo/org.b.notes_1.apk").write_bytes(self.apk("org.b.notes", 6))
        with self.assertRaisesRegex(droid.Wrong, "isn’t what was signed"):
            self.run_job(a, "install", "org.b.notes")
        self.assertNotIn("install", [x[0] for x in self.asked()])

    def test_android_refuses(self):
        a = self.android()
        with self.assertRaisesRegex(droid.Wrong, "Rime’s Android doesn’t have"):
            self.run_job(a, "install", "org.b.refused")
        with self.assertRaisesRegex(droid.Wrong, "isn’t installed"):
            self.run_job(a, "remove", "org.b.nothing")
        self.assertEqual(a.state()["installed"], {})

    # ── app files ──

    def drop_file(self, data, name="Notes from the web.apk"):
        (self.home / name).write_bytes(data)
        return self.home / name

    def test_a_file(self):
        a = self.android()
        path = self.drop_file(self.apk("org.d.new", 3, name="New", may=["READ_SMS"]))
        app = a.open(str(path))
        self.assertEqual({k: app[k] for k in ("id", "name", "version", "from", "signer", "listed", "here", "problem", "clash")},
                         {"id": "org.d.new", "name": "New", "version": "3.0", "from": path.name, "signer": "ours", "listed": "", "here": None, "problem": "", "clash": False})
        self.assertNotIn("install", [x[0] for x in self.asked()])         # looking at it puts nothing on the phone
        with self.assertRaisesRegex(droid.Wrong, "isn’t open any more"):
            self.run_job(a, "install", "org.d.new", file="another")
        self.run_job(a, "install", "org.d.new", file=app["file"])
        self.assertEqual(a.state()["installed"]["org.d.new"]["version"], "3.0")
        again = a.open(str(path))
        self.assertEqual((again["here"], again["problem"]), ({"version": "3.0", "same": True}, ""))
        a.close()
        self.assertEqual(list((self.home / "cache").glob("opened-*")), [])

    def test_a_file_changed_after_it_was_opened(self):
        a = self.android()
        path = self.drop_file(self.apk("org.d.new", 3))
        app = a.open(str(path))
        path.write_bytes(self.apk("org.d.new", 4, "theirs"))
        with self.assertRaisesRegex(droid.Wrong, "changed after it was opened"):
            self.run_job(a, "install", "org.d.new", file=app["file"])
        self.assertNotIn("org.d.new", a.state()["installed"])

    def test_files_that_cannot_go_on(self):
        a = self.android()
        self.run_job(a, "install", "org.b.notes")
        for words, clash, how in (("needs Android 15", False, {"sdk": 35}), ("another kind of processor", False, {"abis": ["x86"]}), ("test version", False, {"test": True})):
            app = a.open(str(self.drop_file(self.apk("org.d.new", **how))))
            self.assertRegex(app["problem"], words)
            self.assertEqual(app["clash"], clash)
            with self.assertRaisesRegex(droid.Wrong, words):
                self.run_job(a, "install", "org.d.new", file=app["file"])
        app = a.open(str(self.drop_file(self.apk("org.b.notes", 9, "theirs"))))
        self.assertTrue(app["clash"])
        self.assertIn("signed by someone else", app["problem"])
        self.assertEqual(a.open(str(self.drop_file(self.apk("org.b.notes", 9))))["listed"], "First")
        app = a.open(str(self.drop_file(self.apk("org.b.notes", 0))))
        self.assertIn("newer version", app["problem"])
        self.assertEqual([x for x in self.asked() if x[0] == "install"][1:], [])
        with self.assertRaisesRegex(droid.Wrong, "Nobody signed"):
            a.open(str(self.drop_file(test_apk.make("org.d.new"))))
        with self.assertRaisesRegex(droid.Wrong, "isn’t an app file"):
            a.open(str(self.drop_file(b"hello")))
        self.assertIsNone(a.token())
        self.assertEqual(list((self.home / "cache").glob("opened-*")), [])

    def test_a_split_package(self):
        a = self.android()
        path = test_apk.bundle(self.home / "New.apks", base=self.apk("org.d.new", 2, name="New"), arm=self.apk("org.d.new", 2, split="config.arm64_v8a", abis=["arm64-v8a"]),
                               pc=self.apk("org.d.new", 2, split="config.x86", abis=["x86"]))
        app = a.open(str(path))
        self.assertEqual((app["name"], app["problem"]), ("New", ""))
        self.run_job(a, "install", "org.d.new", file=app["file"])
        self.assertEqual(len([x for x in self.asked() if x[0] == "install"][0]), 3)     # the word, and the two parts this phone needs


if __name__ == "__main__":
    unittest.main()
