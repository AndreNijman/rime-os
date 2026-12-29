"""App files made from nothing, and what rime_apps_apk makes of them. Run in the package's build, with no network and no Android."""
import hashlib
import io
import struct
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

import rime_apps_apk as apk

NUMBER = {name: number for number, name in apk.ATTR.items()}
CONF = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2"]


def keys(place, *names):
    """A key and its certificate for each name."""
    for name in names:
        subprocess.run([*CONF, "-subj", f"/O={name}/CN=test", "-keyout", f"{place}/{name}.key", "-out", f"{place}/{name}.crt"], check=True, capture_output=True)


def certificate(key):
    return subprocess.run(["openssl", "x509", "-in", f"{key}.crt", "-outform", "DER"], capture_output=True, check=True).stdout


def lp(*pieces):
    """Each piece with its length in front."""
    return b"".join(struct.pack("<I", len(p)) + p for p in pieces)


def binary_xml(root):
    """(tag, {name: value}, [children]) in the form Android compiles it to."""
    known, plain = [], []

    def collect(node):
        for name in node[1]:
            place = known if name in NUMBER else plain
            if name not in place:
                place.append(name)
        for x in (node[0], *(v for v in node[1].values() if isinstance(v, str))):
            if x not in plain:
                plain.append(x)
        for c in node[2]:
            collect(c)
    collect(root)
    pool = known + [p for p in plain if p not in known]

    def element(node):
        tag, attributes, inside = node
        body = b""
        for name, v in attributes.items():
            kind, raw, at = (3, pool.index(v), pool.index(v)) if isinstance(v, str) else (0x12, 0xffffffff if v else 0, 0xffffffff) if isinstance(v, bool) \
                else (0x10, v, 0xffffffff)
            body += struct.pack("<iIIHBBI", -1, pool.index(name), at, 8, 0, kind, raw)
        start = struct.pack("<IIiIHHHHHH", 1, 0xffffffff, -1, pool.index(tag), 20, 20, len(attributes), 0, 0, 0) + body
        end = struct.pack("<IIiI", 1, 0xffffffff, -1, pool.index(tag))
        return struct.pack("<HHI", 0x0102, 16, 8 + len(start)) + start + b"".join(map(element, inside)) + struct.pack("<HHI", 0x0103, 16, 8 + len(end)) + end

    data, offsets = b"", []
    for s in pool:
        offsets.append(len(data))
        data += bytes((len(s), len(s.encode()))) + s.encode() + b"\0"
    data += b"\0" * (-len(data) % 4)
    first = 28 + 4 * len(pool)
    names = struct.pack("<HHIIIIII", 1, 28, first + len(data), len(pool), 0, 0x100, first, 0) + struct.pack(f"<{len(pool)}I", *offsets) + data
    ids = struct.pack("<HHI", 0x0180, 8, 8 + 4 * len(known)) + struct.pack(f"<{len(known)}I", *(NUMBER[k] for k in known))
    whole = names + ids + element(root)
    return struct.pack("<HHI", 3, 8, 8 + len(whole)) + whole


def make(package, code=1, name="Notes", sdk=21, may=(), abis=(), split="", test=False, body=b"code"):
    """An app file that nobody signed yet."""
    head = {"package": package, "versionCode": code, "versionName": f"{code}.0", **({"split": split} if split else {})}
    manifest = ("manifest", head, [("uses-sdk", {"minSdk": sdk, "targetSdk": 34}, []), *(("uses-permission", {"name": "android.permission." + p}, []) for p in may),
                                   ("application", {"label": name, **({"testOnly": True} if test else {})}, [])])
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("AndroidManifest.xml", binary_xml(manifest))
        z.writestr("classes.dex", body)
        for a in abis:
            z.writestr(f"lib/{a}/libx.so", b"x")
    return out.getvalue()


def sign(data, key):
    """Signed the way Android 7 and later want it (scheme 2), RSA with SHA-256."""
    end = data.rfind(b"PK\x05\x06")
    directory = struct.unpack_from("<I", data, end + 16)[0]
    pieces = [data[:directory], data[directory:end], data[end:]]
    whole = hashlib.sha256(b"\x5a" + struct.pack("<I", 3) + b"".join(
        hashlib.sha256(b"\xa5" + struct.pack("<I", len(p)) + p).digest() for p in pieces)).digest()
    way = struct.pack("<I", 0x0103)
    signed = lp(lp(way + lp(whole)), lp(certificate(key)), b"")
    signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", f"{key}.key"], input=signed, capture_output=True, check=True).stdout
    public = subprocess.run(["openssl", "pkey", "-in", f"{key}.key", "-pubout", "-outform", "DER"], capture_output=True, check=True).stdout
    value = lp(lp(lp(signed, lp(way + lp(signature)), public)))
    pair = struct.pack("<QI", len(value) + 4, 0x7109871a) + value
    size = struct.pack("<Q", len(pair) + 24)
    block = size + pair + size + b"APK Sig Block 42"
    return data[:directory] + block + data[directory:end + 16] + struct.pack("<I", directory + len(block)) + data[end + 20:]


def bundle(place, **files):
    with zipfile.ZipFile(place, "w") as z:
        for name, data in files.items():
            z.writestr(name.replace("__", "/") + ("" if "." in name else ".apk"), data)
    return place


class AppFiles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.held = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.held.cleanup)
        keys(cls.held.name, "ours", "theirs")
        cls.ours, cls.theirs = f"{cls.held.name}/ours", f"{cls.held.name}/theirs"

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        (self.dir / "parts").mkdir()

    def file(self, data, name="a.apk"):
        (self.dir / name).write_bytes(data)
        return self.read(self.dir / name)

    def read(self, path, **how):
        return apk.File(path, self.dir / "parts", **how)

    def refused(self, words, do):
        with self.assertRaisesRegex(apk.Unreadable, words):
            do()

    def test_what_it_is(self):
        f = self.file(sign(make("org.b.notes", 7, "Notes", 26, ["CAMERA", "INTERNET", "VIBRATE"], ["arm64-v8a", "x86"]), self.ours))
        facts = f.facts()
        self.assertEqual([facts[k] for k in ("id", "name", "version", "code", "minSdk")], ["org.b.notes", "Notes", "7.0", 7, 26])
        self.assertEqual([p["what"] for p in facts["reach"]], ["The camera", "The internet"])
        self.assertEqual(f.abis(), ["arm64-v8a", "x86"])
        now, before = f.signed()
        self.assertEqual(([apk.fingerprint(c) for c in now], before), ([hashlib.sha256(certificate(self.ours)).hexdigest()], []))
        self.assertEqual(apk.who(now[0]), "ours")

    def test_changed_after(self):
        good = sign(make("org.b.notes", body=b"the code"), self.ours)
        for change in (lambda d: d.replace(b"the code", b"bad code"),                                   # what is in it
                       lambda d: d.replace(certificate(self.ours), b"\0" * len(certificate(self.ours))),    # whose it is
                       lambda d: d[:-22] + d[-22:-2] + b"\1\0" + b"!"):                                    # what stands after it
            bad = change(good)
            self.assertNotEqual(bad, good)
            self.refused("changed|wrong|damaged", lambda: self.file(bad).signed())

    def test_another_key_for_the_certificate(self):
        # Signed by one key, with someone else's certificate shown for it.
        mixed = f"{self.dir}/mixed"
        Path(mixed + ".key").write_bytes(Path(self.theirs + ".key").read_bytes())
        Path(mixed + ".crt").write_bytes(Path(self.ours + ".crt").read_bytes())
        self.refused("the key isn’t the certificate’s", lambda: self.file(sign(make("org.b.notes"), mixed)).signed())

    def test_nobody_signed(self):
        self.refused("Nobody signed", lambda: self.file(make("org.b.notes")).signed())

    def test_no_app(self):
        self.refused("isn’t an app file", lambda: self.file(b"hello"))
        self.refused("empty", lambda: self.file(b""))
        self.refused("no Android app", lambda: self.read(bundle(self.dir / "a.xapk", **{"notes.txt": b"x"})))
        self.refused("gone", lambda: self.read(self.dir / "nothing.apk"))

    def test_cut_short(self):
        good = sign(make("org.b.notes", body=b"x" * 5000), self.ours)
        for at in (10, len(good) // 2, len(good) - 5):
            self.refused(".", lambda: self.file(good[:at]).signed())

    def test_only_a_part(self):
        self.refused("only a part", lambda: self.file(sign(make("org.b.notes", split="config.arm64_v8a"), self.ours)))

    def parts(self, **more):
        def part(split="", key=self.ours, **how):
            return sign(make("org.b.notes", split=split, **how), key)
        files = {"base": part(), "a": part("config.arm64_v8a", abis=["arm64-v8a"]), "b": part("config.x86", abis=["x86"]), "c": part("config.xxhdpi"),
                 "d": part("config.mdpi"), "e": part("config.en"), "f": part("config.de"), "g": part("camera")}
        return bundle(self.dir / "a.apks", **{**files, **{k: part(**v) for k, v in more.items()}})

    def test_a_bundle(self):
        f = self.read(self.parts())
        self.assertEqual([a.split for a in f.apps][0], "")
        # For this processor, this screen and this language, and what every phone gets.
        self.assertEqual({a.split for a in f.apps}, {"", "config.arm64_v8a", "config.xxhdpi", "config.en", "camera"})
        f.signed()
        self.refused("another kind of processor", lambda: self.read(self.parts(), abis=("riscv64",)))
        self.refused("isn’t enough room", lambda: self.read(self.parts(), free=100))

    def test_a_bundle_that_is_not_one(self):
        self.refused("different people", lambda: self.read(self.parts(g={"split": "camera", "key": self.theirs})).signed())
        other = sign(make("org.c.other"), self.ours)
        self.refused("more than one app", lambda: self.read(bundle(self.dir / "b.apks", base=sign(make("org.b.notes"), self.ours), other=other)))
        self.refused("main part", lambda: self.read(bundle(self.dir / "c.apks", a=sign(make("org.b.notes", split="config.en"), self.ours))))


if __name__ == "__main__":
    unittest.main()
