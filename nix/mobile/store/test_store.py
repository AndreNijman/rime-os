"""What the store's helper makes of Flathub's and F-Droid's lists, with no network and no Android. Run in the package's build."""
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
import time
import unittest
import zipfile
from pathlib import Path

import rime_apps_android as droid
import rime_apps_catalogue as catalogue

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


CONF = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=test"]
WAYDROID = f"#!{sys.executable}\n" + """
import os, sys, zipfile
launchers = os.environ["XDG_DATA_HOME"] + "/applications/"
if sys.argv[1:3] == ["app", "install"]:
    package = open(sys.argv[3]).read().split()[0]
    if package == "org.b.refused":
        print("Android refused the file, so nothing was installed.")
    elif os.path.exists(launchers + f"waydroid.{package}.desktop"):
        print("No new app appeared. An update shows no other sign.", flush=True)
        import time; time.sleep(3)
    else:
        open(launchers + f"waydroid.{package}.desktop", "w").write("[Desktop Entry]\\nName=Notes\\nIcon=/x.png\\n")
elif sys.argv[1:3] == ["app", "remove"]:
    os.remove(launchers + f"waydroid.{sys.argv[3]}.desktop")
"""


def sha(data):
    return hashlib.sha256(data).hexdigest()


class FDroid(unittest.TestCase):
    """A repository signed the way F-Droid's is, served from this machine, and a Waydroid that only writes launchers."""

    @classmethod
    def setUpClass(cls):
        cls.keys = tempfile.TemporaryDirectory()
        for name in ("ours", "theirs"):
            subprocess.run([*CONF, "-keyout", f"{cls.keys.name}/{name}.key", "-out", f"{cls.keys.name}/{name}.crt"], check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        cls.keys.cleanup()

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.repo, self.home = Path(d.name, "repo"), Path(d.name, "home")
        (self.repo / "org.b").mkdir(parents=True)
        for sub in ("cache", "data/applications", "bin", "rootfs"):
            (self.home / sub).mkdir(parents=True)
        (self.home / "bin/waydroid").write_text(WAYDROID)
        (self.home / "bin/waydroid").chmod(0o755)
        before = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(before)))
        os.environ.update(XDG_DATA_HOME=str(self.home / "data"), PATH=f"{self.home}/bin:{os.environ['PATH']}")

        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *_):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(self.repo)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        self.url = f"http://127.0.0.1:{server.server_port}"
        self.apps = {"org.b.notes": 1, "org.b.refused": 1}
        self.publish(100)

    def index(self):
        packages = {}
        for package, code in self.apps.items():
            body = f"{package} {code}".encode()
            (self.repo / f"{package}_{code}.apk").write_bytes(body)

            def version(number, **manifest):
                return {"file": {"name": f"/{package}_{code}.apk", "sha256": sha(body), "size": len(body)},
                        "manifest": {"versionCode": number, "versionName": str(number), **manifest}}
            packages[package] = {"metadata": {"name": {"en-US": "Notes " + package[-3:]}, "summary": {"en-US": "Writes"}, "categories": ["Writing"], "lastUpdated": code},
                                 "versions": {"a": version(code), "b": version(90, usesSdk={"minSdkVersion": 99}), "c": version(91, nativecode=["mips"])}}
        return json.dumps({"packages": packages}).encode()

    def publish(self, stamp, key="ours", index=None, tamper=None):
        data = index or self.index()
        (self.repo / "index-v2.json").write_bytes(data)
        entry = json.dumps({"timestamp": stamp, "index": {"name": "/index-v2.json", "sha256": sha(data)}, "diffs": {}}).encode()

        def b64(x):
            return base64.b64encode(hashlib.sha256(x).digest()).decode()
        manifest = f"Manifest-Version: 1.0\r\n\r\nName: entry.json\r\nSHA-256-Digest: {b64(entry)}\r\n\r\n".encode()
        sf = f"Signature-Version: 1.0\r\nSHA-256-Digest-Manifest: {b64(manifest)}\r\n\r\n".encode()
        k = f"{self.keys.name}/{key}"
        block = subprocess.run(["openssl", "cms", "-sign", "-binary", "-noattr", "-signer", k + ".crt", "-inkey", k + ".key", "-outform", "DER"],
                               input=sf, capture_output=True, check=True).stdout
        files = {"META-INF/MANIFEST.MF": manifest, "META-INF/1.SF": sf, "META-INF/1.RSA": block, "entry.json": entry}
        files.update(tamper(files) if tamper else {})
        with zipfile.ZipFile(self.repo / "entry.jar", "w") as z:
            for name, body in files.items():
                z.writestr(name, body)

    def android(self):
        der = subprocess.run(["openssl", "x509", "-in", f"{self.keys.name}/ours.crt", "-outform", "DER"], capture_output=True, check=True).stdout
        return droid.Android({"url": self.url, "cert": sha(der), "sdk": 33, "root": str(self.home / "rootfs")}, self.home / "cache", lambda: None)

    def run_job(self, android, act, package):
        job = {"id": package, "cancel": type("C", (), {"is_cancelled": staticmethod(lambda: False)})}
        getattr(android, "do_" + act)(job, lambda *_: None)

    def test_off_until_asked(self):
        a = self.android()
        a.check()
        self.assertEqual((a.list, a.apps), ("off", {}))

    def test_a_signed_list(self):
        a = self.android()
        a.use_fdroid(True)
        self.assertEqual((a.list, a.why), ("ready", ""))
        # Not the newer versions this Android or this processor cannot run.
        self.assertEqual(a.apps["org.b.notes"]["code"], 1)
        self.assertEqual([c["id"] for c in a.search("notes tes")], ["org.b.notes"])
        again = self.android()      # the choice is remembered, and the list kept
        again.check()
        self.assertEqual(again.list, "ready")

    def refused(self, words, **how):
        self.publish(100, **how)
        a = self.android()
        a.use_fdroid(True)
        self.assertEqual((a.list, a.apps), ("offline", {}))
        self.assertIn(words, a.why)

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
        self.publish(100)
        (self.repo / "index-v2.json").write_bytes(self.index() + b" ")
        a = self.android()
        a.use_fdroid(True)
        self.assertEqual(a.list, "offline")
        self.assertIn("doesn’t match", a.why)

    def test_an_older_list(self):
        a = self.android()
        a.use_fdroid(True)
        self.publish(99)
        a.check(force=True)
        self.assertIn("older", a.why)
        self.assertIn("org.b.notes", a.apps)

    def test_get_update_remove(self):
        a = self.android()
        a.use_fdroid(True)
        self.run_job(a, "install", "org.b.notes")
        self.assertEqual(a.state()["installed"]["org.b.notes"]["name"], "Notes")
        self.assertEqual(a.state()["updates"], [])
        self.apps["org.b.notes"] = 2
        self.publish(200)
        a.check(force=True)
        self.assertEqual([u["id"] for u in a.state()["updates"]], ["org.b.notes"])
        start = time.monotonic()
        self.run_job(a, "update", "org.b.notes")
        self.assertLess(time.monotonic() - start, 2)        # it does not wait for the process, which may be Android itself
        self.assertEqual(a.state()["updates"], [])
        self.run_job(a, "remove", "org.b.notes")
        self.assertEqual(a.state()["installed"], {})

    def test_not_what_was_signed(self):
        a = self.android()
        a.use_fdroid(True)
        (self.repo / "org.b.notes_1.apk").write_bytes(b"org.b.notes 6")
        with self.assertRaisesRegex(droid.Wrong, "isn’t the file"):
            self.run_job(a, "install", "org.b.notes")
        self.assertEqual(a.state()["installed"], {})

    def test_android_refuses(self):
        a = self.android()
        a.use_fdroid(True)
        with self.assertRaisesRegex(droid.Wrong, "refused"):
            self.run_job(a, "install", "org.b.refused")


if __name__ == "__main__":
    unittest.main()
