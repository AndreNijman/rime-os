"""Android's app files, read without Android: what an .apk is, what it may do, who signed it, and which parts of a split
app (.apks, .apkm, .xapk) this phone needs.

What it reads comes from anywhere, so a file that makes no sense is refused with Unreadable and nothing in it is run.
Android checks everything again when it installs; this is so that a person knows beforehand.
https://source.android.com/docs/security/features/apksigning
"""
import base64
import hashlib
import io
import json
import os
import re
import struct
import subprocess
import tempfile
import zipfile
import zlib
from pathlib import Path
from xml.sax.saxutils import quoteattr

BUNDLES = (".apks", ".apkm", ".xapk")
LARGEST = 32 << 20      # of a manifest, a table or a picture: far beyond any real one
DENSITIES = {"ldpi": 120, "mdpi": 160, "tvdpi": 213, "hdpi": 240, "xhdpi": 320, "xxhdpi": 480, "xxxhdpi": 640}
ABIS = {"arm64_v8a": "arm64-v8a", "armeabi_v7a": "armeabi-v7a", "armeabi": "armeabi", "x86": "x86", "x86_64": "x86_64"}
PACKAGE = re.compile(r"[A-Za-z]\w*(\.[A-Za-z]\w*)+", re.ASCII)

# Android's own numbers for the attributes used here. An app may have any names for them in its file.
ATTR = {0x01010001: "label", 0x01010002: "icon", 0x01010003: "name", 0x0101020c: "minSdk", 0x0101021b: "versionCode",
        0x0101021c: "versionName", 0x01010270: "targetSdk", 0x01010271: "maxSdk", 0x01010272: "testOnly", 0x0101028e: "required",
        0x0101052c: "roundIcon", 0x01010576: "versionCodeMajor", 0x01010591: "isSplitRequired", 0x01010199: "drawable",
        0x01010402: "viewportWidth", 0x01010403: "viewportHeight", 0x01010404: "fillColor", 0x01010405: "pathData",
        0x010101a5: "color", 0x0101019d: "startColor", 0x01010324: "scaleX", 0x01010325: "scaleY", 0x01010326: "rotation",
        0x010101b5: "pivotX", 0x010101b6: "pivotY", 0x0101045a: "translateX", 0x0101045b: "translateY",
        0x01010406: "strokeColor", 0x01010407: "strokeWidth", 0x010104cc: "fillAlpha", 0x0101031f: "alpha",
        0x010101b7: "insetLeft", 0x010101b8: "insetRight", 0x010101b9: "insetTop", 0x010101ba: "insetBottom", 0x01010497: "inset",
        0x0101051e: "fillType"}


class Unreadable(Exception):
    """Not an app file, or a broken one. In words for the person."""


# ── the format under the manifest, the table of resources and the drawings ───────────────────────────────────────────


def chunks(data, at, end):
    while at + 8 <= end:
        kind, head, size = struct.unpack_from("<HHI", data, at)
        if size < 8 or head < 8 or head > size or at + size > end:
            raise Unreadable("The file is damaged.")
        yield kind, at, head, size
        at += size


def strings(data, at):
    count, _, flags, first, _ = struct.unpack_from("<5I", data, at + 8)
    size = struct.unpack_from("<I", data, at + 4)[0]
    if count * 4 > size:
        raise Unreadable("The file is damaged.")
    return [text(data, at + first + o, flags & 0x100, at + size) for o in struct.unpack_from(f"<{count}I", data, at + 28)]


def text(data, at, utf8, end):
    try:
        if utf8:
            for _ in range(2):      # its length in characters, then in bytes
                n = data[at]
                at += 1
                if n & 0x80:
                    n = (n & 0x7f) << 8 | data[at]
                    at += 1
            return data[at:min(at + n, end)].decode(errors="replace")
        n = struct.unpack_from("<H", data, at)[0]
        at += 2
        if n & 0x8000:
            n = (n & 0x7fff) << 16 | struct.unpack_from("<H", data, at)[0]
            at += 2
        return data[at:min(at + 2 * n, end)].decode("utf-16-le", errors="replace")
    except (IndexError, struct.error):
        return ""


class Ref(int):
    """The number of a resource."""


class Colour(int):
    """ARGB."""


def value(kind, raw, pool):
    if kind == 0x03:
        return pool[raw] if raw < len(pool) else ""
    if kind in (0x01, 0x07):
        return Ref(raw)
    if kind == 0x04:
        return struct.unpack("<f", struct.pack("<I", raw))[0]
    if kind in (0x05, 0x06):        # a length or a fraction: 24 bits, and where its point is
        mantissa = struct.unpack("<i", struct.pack("<I", raw & 0xffffff00))[0]
        return mantissa * (1 / (1 << 8), 1 / (1 << 15), 1 / (1 << 23), 1 / (1 << 31))[raw >> 4 & 3]
    if kind == 0x12:
        return raw != 0
    if 0x1c <= kind <= 0x1f:
        return Colour(raw)
    return struct.unpack("<i", struct.pack("<I", raw))[0] if kind == 0x10 else raw


def tree(data):
    """Android's binary XML, as (tag, attributes, children)."""
    if len(data) < 8 or struct.unpack_from("<H", data)[0] != 3:
        raise Unreadable("The file is damaged.")
    pool, ids, top = [], (), ("", {}, [])
    stack = [top]
    try:
        for kind, at, head, size in chunks(data, struct.unpack_from("<H", data, 2)[0], len(data)):
            if kind == 0x0001:
                pool = strings(data, at)
            elif kind == 0x0180:
                ids = struct.unpack_from(f"<{(size - head) // 4}I", data, at + head)
            elif kind == 0x0102:
                body = at + head
                name, start, each, count = struct.unpack_from("<4xIHHH", data, body)
                found = {}
                for i in range(count):
                    key, raw, vtype, v = struct.unpack_from("<4xII3xBI", data, body + start + i * each)
                    known = ids[key] if key < len(ids) else 0
                    # A name of Android's counts only by its number. Anything else could be there to mislead.
                    label = ATTR.get(known) if known else pool[key] if key < len(pool) else None
                    if label:
                        found.setdefault(label, pool[raw] if vtype == 0x03 and raw < len(pool) else value(vtype, v, pool))
                node = (pool[name] if name < len(pool) else "", found, [])
                stack[-1][2].append(node)
                stack.append(node)
                if len(stack) > 200:
                    raise Unreadable("The file is damaged.")
            elif kind == 0x0103 and len(stack) > 1:
                stack.pop()
    except struct.error:
        raise Unreadable("The file is damaged.") from None
    return top[2][0] if top[2] else top


def children(node, tag):
    return [c for c in node[2] if c[0] == tag]


class Table:
    """resources.arsc: what a resource is in each language and for each sharpness."""

    def __init__(self, data):
        self.found = {}
        if not data:
            return
        try:
            head = struct.unpack_from("<H", data, 2)[0]
            pool = []
            for kind, at, h, size in chunks(data, head, len(data)):
                if kind == 0x0001:
                    pool = strings(data, at)
                elif kind == 0x0200:
                    package = struct.unpack_from("<I", data, at + 8)[0]
                    for k, t, th, _ in chunks(data, at + h, at + size):
                        if k == 0x0201:
                            self.type(data, t, th, package, pool)
        except struct.error:
            raise Unreadable("The file is damaged.") from None

    def type(self, data, at, head, package, pool):
        number, flags, count, start = struct.unpack_from("<BBxxII", data, at + 8)
        size, language, country, density, sdk = struct.unpack_from("<I4x2s2s2xH8xH", data, at + 20)
        night = data[at + 20 + 33] & 0x30 == 0x20 if size > 33 else False
        if language and language[0] & 0x80:     # three letters in two bytes
            a, b = language
            language = bytes((97 + (b & 31), 97 + ((b >> 5) | (a & 3) << 3), 97 + (a >> 2 & 31)))
        config = (language.strip(b"\0").decode(errors="replace"), country.strip(b"\0").decode(errors="replace"), density, sdk, night)
        table = at + head
        if flags & 1:
            places = [(i, o * 4) for i, o in struct.iter_unpack("<HH", data[table:table + 4 * count])]
        elif flags & 2:
            places = [(i, o * 4) for i, (o,) in enumerate(struct.iter_unpack("<H", data[table:table + 2 * count])) if o != 0xffff]
        else:
            places = [(i, o) for i, (o,) in enumerate(struct.iter_unpack("<I", data[table:table + 4 * count])) if o != 0xffffffff]
        for i, offset in places:
            entry = at + start + offset
            esize, eflags = struct.unpack_from("<HH", data, entry)
            if eflags & 8:          # a short entry: its kind is in the flags, its value where the key's name would be
                kind, raw = eflags >> 8, struct.unpack_from("<I", data, entry + 4)[0]
            elif eflags & 1:        # a style or a list
                continue
            else:
                kind, raw = struct.unpack_from("<3xBI", data, entry + esize)
            self.found.setdefault(package << 24 | number << 16 | i, []).append((config, value(kind, raw, pool)))

    def all(self, v, depth=0):
        """Every form of a value, references followed."""
        if not isinstance(v, Ref):
            return [(None, v)]
        if depth > 8:
            return []
        return [(c, w) for config, form in self.found.get(int(v), ()) for c0, w in self.all(form, depth + 1) for c in (c0 or config,)]

    def words(self, v, languages):
        forms = [(c, w) for c, w in self.all(v) if isinstance(w, str)]
        for want in [*languages, ""]:
            language, _, country = want.partition("_")
            for exact in (country, ""):
                for c, w in forms:
                    if (c[:2] if c else ("", "")) == (language, exact):
                        return w
            for c, w in forms:
                if c and c[0] == language and language:
                    return w
        return forms[0][1] if forms else ""

    def picture(self, v):
        """The files of a drawing, the best first: a drawing in lines, then the sharpest picture."""
        def rank(form):
            c, w = form
            density = c[2] if c else 0
            return (c is not None and c[4], not w.endswith(".xml"), -(density if density <= 640 else 0), -(c[3] if c else 0))
        return [w for _, w in sorted(((c, w) for c, w in self.all(v) if isinstance(w, str)), key=rank)]

    def colour(self, v):
        return next((w for c, w in self.all(v) if isinstance(w, Colour) and not (c and c[4])), None)


# ── who signed it ────────────────────────────────────────────────────────────────────────────────────────────────────


def parts(data, most=None):
    """Pieces that each say their length first."""
    out, at = [], 0
    while at + 4 <= len(data) and len(out) != most:
        n = struct.unpack_from("<I", data, at)[0]
        if at + 4 + n > len(data):
            raise Unreadable("Its signature is damaged.")
        out.append(data[at + 4:at + 4 + n])
        at += 4 + n
    return out


# The number of a way to sign: digest, and whether openssl needs telling that it is RSA-PSS.
WAYS = {0x0101: ("sha256", True), 0x0102: ("sha512", True), 0x0103: ("sha256", False), 0x0104: ("sha512", False),
        0x0201: ("sha256", False), 0x0202: ("sha512", False), 0x0301: ("sha256", False)}


def sections(f, block, directory, tail):
    """The file's contents as its signer saw them: apps, directory, and the end with the directory where the block starts."""
    f.seek(0, os.SEEK_END)
    size = f.tell()
    f.seek(tail)
    ending = bytearray(f.read(size - tail))
    struct.pack_into("<I", ending, 16, block)
    return [(0, block), (directory, tail)], bytes(ending)


def contents(f, places, ending, algorithm):
    """The digest of digests, a megabyte at a time."""
    pieces = []
    for start, end in places:
        f.seek(start)
        while start < end:
            piece = f.read(min(1 << 20, end - start))
            if not piece:
                raise Unreadable("The file is damaged.")
            pieces.append(hashlib.new(algorithm, b"\xa5" + struct.pack("<I", len(piece)) + piece).digest())
            start += len(piece)
    for at in range(0, len(ending), 1 << 20):
        piece = ending[at:at + (1 << 20)]
        pieces.append(hashlib.new(algorithm, b"\xa5" + struct.pack("<I", len(piece)) + piece).digest())
    return hashlib.new(algorithm, b"\x5a" + struct.pack("<I", len(pieces)) + b"".join(pieces)).digest()


def openssl(*args, data=None):
    return subprocess.run(["openssl", *args], input=data, capture_output=True)


def signing_block(f):
    """The blocks Android's own way of signing puts before the zip's directory: number to contents, and where they are."""
    f.seek(0, os.SEEK_END)
    size = f.tell()
    f.seek(max(0, size - 65557))
    end = f.read()
    at = end.rfind(b"PK\x05\x06")
    if at < 0 or len(end) - at < 22:
        raise Unreadable("This isn’t an app file, or it is damaged.")
    tail = size - len(end) + at
    directory = struct.unpack_from("<I", end, at + 16)[0]
    if directory < 32 or directory > tail:
        return {}, 0, directory, tail
    f.seek(directory - 24)
    foot = f.read(24)
    if foot[8:] != b"APK Sig Block 42":
        return {}, 0, directory, tail
    length = struct.unpack_from("<Q", foot)[0]
    start = directory - length - 8
    if length < 24 or start < 0 or length > LARGEST:
        raise Unreadable("Its signature is damaged.")
    f.seek(start + 8)
    data, blocks, at = f.read(length - 24), {}, 0
    while at + 12 <= len(data):
        n, number = struct.unpack_from("<QI", data, at)
        if n < 4 or at + 8 + n > len(data):
            raise Unreadable("Its signature is damaged.")
        blocks.setdefault(number, data[at + 12:at + 8 + n])
        at += 8 + n
    return blocks, start, directory, tail


def one_signer(f, signer, block, directory, tail, ranged):
    """Check one signer of the newer kinds of signature. Its certificate, and the earlier ones it says it follows."""
    signed = parts(signer, 1)[0]
    rest = signer[4 + len(signed) + (8 if ranged else 0):]
    signatures, key = (parts(rest) + [b"", b""])[:2]
    inside = parts(signed, 2)
    # Which Androids it is for stands between the certificates and what follows.
    inside += parts(signed[sum(4 + len(p) for p in inside) + (8 if ranged else 0):], 1)
    digests = {struct.unpack_from("<I", d)[0]: parts(d[4:])[0] for d in parts(inside[0])}
    certificates = parts(inside[1])
    if not certificates:
        raise Unreadable("Its signature is damaged.")
    checked = False
    for s in parts(signatures):
        way = WAYS.get(struct.unpack_from("<I", s)[0])
        if not way or struct.unpack_from("<I", s)[0] not in digests:
            continue
        with tempfile.TemporaryDirectory() as d:
            Path(d, "key").write_bytes(key)
            Path(d, "signature").write_bytes(parts(s[4:])[0])
            pss = ["-sigopt", "rsa_padding_mode:pss", "-sigopt", "rsa_pss_saltlen:digest"] if way[1] else []
            if openssl("dgst", "-" + way[0], *pss, "-keyform", "DER", "-verify", f"{d}/key", "-signature", f"{d}/signature", data=signed).returncode != 0:
                raise Unreadable("Its signature is wrong, so it was changed after it was signed.")
        places, ending = sections(f, block, directory, tail)
        if contents(f, places, ending, way[0]) != digests[struct.unpack_from("<I", s)[0]]:
            raise Unreadable("It was changed after it was signed.")
        checked = True
        break
    if not checked:
        raise Unreadable("It is signed in a way Rime doesn’t know.")
    public = openssl("x509", "-inform", "DER", "-pubkey", "-noout", data=certificates[0]).stdout
    if openssl("pkey", "-pubin", "-outform", "DER", data=public).stdout != key:
        raise Unreadable("Its signature is wrong: the key isn’t the certificate’s.")
    before = []
    for a in parts(inside[2]) if len(inside) > 2 else []:
        if ranged and len(a) > 8 and struct.unpack_from("<I", a)[0] == 0x3ba06f8c:
            for level in parts(a[8:]):
                before.append(parts(parts(level)[0])[0])
    return certificates[0], [c for c in before if c != certificates[0]]


def signers(path, sdk=33):
    """The certificates (DER) an app is signed with, and earlier ones they replace. Raises when the signature is wrong."""
    try:
        with open(path, "rb") as f:
            blocks, block, directory, tail = signing_block(f)
            for number, ranged in ((0x1b93ad61, True), (0xf05368c0, True), (0x7109871a, False)):
                if number not in blocks:
                    continue
                now, before = [], []
                for signer in parts(parts(blocks[number])[0]):
                    if ranged:
                        low, high = struct.unpack_from("<II", signer, 4 + struct.unpack_from("<I", signer)[0])
                        if not low <= sdk <= high:
                            continue
                    certificate, earlier = one_signer(f, signer, block, directory, tail, ranged)
                    now.append(certificate)
                    before += earlier
                if now:
                    return now, before
    except (struct.error, IndexError):
        raise Unreadable("Its signature is damaged.") from None
    return old_signers(path), []


def old_signers(path):
    """The oldest way, as in any signed JAR. Android compares every file with it; this checks who vouches for the list."""
    out = []
    with zipfile.ZipFile(path) as z, tempfile.TemporaryDirectory() as d:
        for n in z.namelist():
            m = re.fullmatch(r"(META-INF/[^/]+)\.(RSA|DSA|EC)", n)
            if not m or m[1] + ".SF" not in z.NameToInfo:
                continue
            Path(d, "sf").write_bytes(member(z, m[1] + ".SF"))
            Path(d, "block").write_bytes(member(z, n))
            if openssl("cms", "-verify", "-noverify", "-binary", "-inform", "DER", "-in", f"{d}/block", "-content", f"{d}/sf",
                       "-out", "/dev/null", "-signer", f"{d}/signer").returncode != 0:
                raise Unreadable("Its signature is wrong, so it was changed after it was signed.")
            out.append(openssl("x509", "-in", f"{d}/signer", "-outform", "DER").stdout)
    return out


def who(certificate):
    """The name a certificate gives itself. Anyone can write any name there."""
    out = openssl("x509", "-inform", "DER", "-noout", "-subject", "-nameopt", "multiline,utf8,-esc_msb", data=certificate).stdout.decode(errors="replace")
    fields = dict(re.findall(r"^\s*(\w+)\s*= (.+)$", out, re.M))
    return next((fields[k] for k in ("organizationName", "commonName") if fields.get(k, "").strip().lower() not in ("", "unknown", "android")), "")


def fingerprint(certificate):
    return hashlib.sha256(certificate).hexdigest()


# ── an app's picture ─────────────────────────────────────────────────────────────────────────────────────────────────


def colour(c):
    return f"#{c & 0xffffff:06x}", round((c >> 24) / 255, 3)


class Picture:
    """An app's icon as one SVG, whatever it is made of: pictures, drawings in lines, flat colours, or a pair of them."""

    def __init__(self, z, table):
        self.z, self.table = z, table

    def file(self, name):
        try:
            return member(self.z, name)
        except (KeyError, Unreadable):
            return b""

    def image(self, data, x, y, w, h):
        kind = "png" if data[:4] == b"\x89PNG" else "webp" if data[8:12] == b"WEBP" else "jpeg" if data[:2] == b"\xff\xd8" else ""
        return f'<image x="{x}" y="{y}" width="{w}" height="{h}" xlink:href="data:image/{kind};base64,{base64.b64encode(data).decode()}"/>' if kind else ""

    # Android's own: white, black and nothing.
    OWN = {0x0106000b: 0xffffffff, 0x0106000c: 0xff000000, 0x0106000d: 0}

    def paint(self, v):
        """A colour of a drawing. Of a blend, its middle."""
        if isinstance(v, Ref):
            if v in self.OWN:
                return self.OWN[v]
            c = self.table.colour(v)
            if c is not None:
                return c
            for name in self.table.picture(v):
                data = self.file(name)
                if name.endswith(".xml") and data:
                    node = tree(data)
                    stops = [i[1]["color"] for i in children(node, "item") if "color" in i[1]] or [node[1][k] for k in ("startColor",) if k in node[1]]
                    if stops:
                        return self.paint(stops[len(stops) // 2])
            return None
        return v if isinstance(v, Colour) else None

    def draw(self, v, box, depth=0):
        x, y, w, h = box
        if depth > 6 or v is None:
            return ""
        c = self.paint(v) if not isinstance(v, str) else None
        if c is not None:
            fill, alpha = colour(c)
            return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}" fill-opacity="{alpha}"/>'
        for name in [v] if isinstance(v, str) else self.table.picture(v):
            data = self.file(name)
            if not data:
                continue
            out = self.node(tree(data), box, depth) if data[:2] == b"\x03\0" else self.image(data, *box)
            if out:
                return out
        return ""

    def node(self, node, box, depth):
        tag, a, kids = node
        x, y, w, h = box
        if tag == "adaptive-icon":
            # Its layers are half as wide again as what shows.
            wide = (x - w / 4, y - h / 4, w * 1.5, h * 1.5)
            layers = [self.inner(k, wide, depth) for part in ("background", "foreground") for k in children(node, part)[:1]]
            return "".join(layers) if layers and layers[-1] else ""
        if tag in ("layer-list", "transition"):
            return "".join(self.inner(k, box, depth) for k in kids)
        if tag in ("bitmap", "inset", "scale", "rotate", "clip"):
            if tag == "inset":
                each = a.get("inset", 0)
                left, right, top, bottom = (self.share(a.get(k, each)) for k in ("insetLeft", "insetRight", "insetTop", "insetBottom"))
                box = (x + w * left, y + h * top, w * (1 - left - right), h * (1 - top - bottom))
            return self.inner(node, box, depth)
        if tag == "shape":
            fill = next((k[1][c] for part, c in (("gradient", "startColor"), ("solid", "color")) for k in children(node, part) if c in k[1]), None)
            return self.draw(fill, box, depth + 1) if fill is not None else ""
        if tag == "vector":
            vw, vh = (float(a.get(k) or 0) for k in ("viewportWidth", "viewportHeight"))
            if vw <= 0 or vh <= 0:
                return ""
            body = "".join(self.lines(k) for k in kids)
            return f'<g transform="translate({x} {y}) scale({w / vw} {h / vh})" opacity="{self.number(a.get("alpha", 1), 1)}">{body}</g>' if body else ""
        return ""

    def inner(self, node, box, depth):
        if "drawable" in node[1]:
            return self.draw(node[1]["drawable"], box, depth + 1)
        return next((s for k in node[2] if (s := self.node(k, box, depth + 1))), "")

    @staticmethod
    def share(v):
        # A fraction of the whole, or a length out of the 108 an icon's layer has.
        return min(0.45, max(0, v if isinstance(v, float) and v < 1 else v / 108)) if isinstance(v, (int, float)) and not isinstance(v, Ref) else 0

    @staticmethod
    def number(v, otherwise=0):
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, Ref) else otherwise

    def lines(self, node):
        tag, a, kids = node
        n = self.number
        if tag == "group":
            px, py = n(a.get("pivotX")), n(a.get("pivotY"))
            move = (f"translate({n(a.get('translateX')) + px} {n(a.get('translateY')) + py}) rotate({n(a.get('rotation'))}) "
                    f"scale({n(a.get('scaleX', 1), 1)} {n(a.get('scaleY', 1), 1)}) translate({-px} {-py})")
            body = "".join(self.lines(k) for k in kids)
            return f'<g transform="{move}">{body}</g>' if body else ""
        path = a.get("pathData")
        if isinstance(path, Ref):
            path = self.table.words(path, [])
        if tag != "path" or not isinstance(path, str) or not re.fullmatch(r"[\sMmZzLlHhVvCcSsQqTtAaEe0-9,.+-]+", path):
            return ""
        fill = a.get("fillColor")
        if fill is None:
            # A blend is written inside the drawing, or in a file of its own.
            fill = next((s[1]["color"] for g in walk(node) if g[0] == "gradient" for s in children(g, "item")[:1] if "color" in s[1]), None)
        f, s = self.paint(fill), self.paint(a.get("strokeColor"))
        if f is None and s is None:
            return ""
        out = f'<path d={quoteattr(" ".join(path.split()))} fill="none"' if f is None else \
            f'<path d={quoteattr(" ".join(path.split()))} fill="{colour(f)[0]}" fill-opacity="{colour(f)[1] * n(a.get("fillAlpha", 1), 1)}"'
        if a.get("fillType") == 1:
            out += ' fill-rule="evenodd"'
        if s is not None:
            out += f' stroke="{colour(s)[0]}" stroke-opacity="{colour(s)[1]}" stroke-width="{n(a.get("strokeWidth", 1), 1)}"'
        return out + "/>"

    def svg(self, v):
        """The icon's file and what it should be called, or nothing."""
        for name in [v] if isinstance(v, str) else self.table.picture(v):
            data = self.file(name)
            if data[:4] == b"\x89PNG":
                return data, ".png"
            if data[8:12] == b"WEBP":
                return data, ".webp"
            if data[:2] == b"\x03\0":
                body = self.node(tree(data), (0, 0, 192, 192), 0)
                if body:
                    return ('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="192" height="192" viewBox="0 0 192 192">'
                            + body + "</svg>").encode(), ".svg"
        return b"", ""


def walk(node):
    yield node
    for k in node[2]:
        yield from walk(k)


# ── an app ───────────────────────────────────────────────────────────────────────────────────────────────────────────


def member(z, name, most=LARGEST):
    if z.getinfo(name).file_size > most:
        raise Unreadable("The file is damaged.")
    try:
        with z.open(name) as f:
            data = f.read(most + 1)
    except (zipfile.BadZipFile, zlib.error, NotImplementedError, RuntimeError, EOFError):
        raise Unreadable("The file is damaged.") from None
    if len(data) > most:
        raise Unreadable("The file is damaged.")
    return data


class Apk:
    """One .apk file. `where` is a path, or an open file."""

    def __init__(self, where):
        try:
            self.z = zipfile.ZipFile(where)
        except (zipfile.BadZipFile, OSError, ValueError):
            raise Unreadable("This isn’t an app file, or it is damaged.") from None
        try:
            self.manifest = tree(member(self.z, "AndroidManifest.xml"))
        except KeyError:
            raise Unreadable("This isn’t an Android app.") from None
        self.table = None
        a = self.manifest[1]
        self.package = a.get("package", "")
        if self.manifest[0] != "manifest" or not isinstance(self.package, str) or not PACKAGE.fullmatch(self.package):
            raise Unreadable("This isn’t an Android app.")
        self.split = a.get("split", "") if isinstance(a.get("split", ""), str) else ""
        self.of = a.get("configForSplit", "") if isinstance(a.get("configForSplit", ""), str) else ""
        self.code = (self.whole(a.get("versionCodeMajor")) << 32) + self.whole(a.get("versionCode"))
        self.app = next(iter(children(self.manifest, "application")), ("application", {}, []))
        self.needs_splits = self.app[1].get("isSplitRequired") is True or a.get("isSplitRequired") is True
        self.test = self.app[1].get("testOnly") is True
        sdk = [u[1] for u in children(self.manifest, "uses-sdk")]
        low = [u["minSdk"] for u in sdk if "minSdk" in u]
        # A word instead of a number is an Android that is not out yet.
        self.min_sdk = next((10000 if isinstance(v, str) and not v.isdigit() else self.whole(v) for v in low), 1)
        self.max_sdk = next((self.whole(u["maxSdk"]) for u in sdk if "maxSdk" in u), 0)
        self.target = next((self.whole(u["targetSdk"]) for u in sdk if "targetSdk" in u), self.min_sdk)
        self.abis = sorted({m[1] for n in self.z.namelist() if (m := re.fullmatch(r"lib/([\w-]+)/[^/]+\.so", n))})

    @staticmethod
    def whole(v):
        return int(v) if isinstance(v, int) and v >= 0 or isinstance(v, str) and v.isdigit() else 0

    def resources(self):
        if self.table is None:
            self.table = Table(member(self.z, "resources.arsc", 4 * LARGEST) if "resources.arsc" in self.z.NameToInfo else b"")
        return self.table

    def name(self, languages=("en",)):
        for v in (self.app[1].get("label"), *(k[1].get("label") for k in self.app[2] if k[0] in ("activity", "activity-alias"))):
            if v is not None and (words := v if isinstance(v, str) else self.resources().words(v, languages)):
                return " ".join(words.split())[:120]
        return self.package

    def version(self):
        v = self.manifest[1].get("versionName", "")
        return str(v if isinstance(v, (str, float)) else self.resources().words(v, ["en"]) if isinstance(v, Ref) else v)[:60]

    def permissions(self, sdk=33):
        return [p[1]["name"] for p in self.manifest[2] if p[0] in ("uses-permission", "uses-permission-sdk-23", "uses-permission-sdk-m")
                and isinstance(p[1].get("name"), str) and not (0 < self.whole(p[1].get("maxSdk")) < sdk)]

    def services(self):
        """Powers that are asked for by having a service for them."""
        return [v for s in children(self.app, "service") if isinstance(v := s[1].get("permission"), str)]

    def icon(self):
        try:
            draw = Picture(self.z, self.resources())
            for k in ("icon", "roundIcon"):
                if k in self.app[1] and (found := draw.svg(self.app[1][k]))[0]:
                    return found
        except (Unreadable, RecursionError, struct.error, IndexError):
            pass
        return b"", ""


# What a permission lets an app do, in words. Those that ask for nothing a person would mind are left out.
def P(names):
    return tuple("android.permission." + n for n in names.split())


POWERS = [
    ("Use the phone for you, and read what is on the screen", True, P("BIND_ACCESSIBILITY_SERVICE")),
    ("Read all your Android notifications", True, P("BIND_NOTIFICATION_LISTENER_SERVICE")),
    ("Manage Android as its administrator", True, P("BIND_DEVICE_ADMIN")),
    ("See everything Android sends over the internet", True, P("BIND_VPN_SERVICE")),
    ("Install other apps", True, P("REQUEST_INSTALL_PACKAGES INSTALL_PACKAGES")),
    ("Draw over other apps", True, P("SYSTEM_ALERT_WINDOW")),
    ("All of Android’s files", True, P("MANAGE_EXTERNAL_STORAGE")),
    ("Texts", True, P("SEND_SMS RECEIVE_SMS READ_SMS RECEIVE_MMS")),
    ("Phone calls", True, P("CALL_PHONE READ_CALL_LOG WRITE_CALL_LOG READ_PHONE_STATE READ_PHONE_NUMBERS PROCESS_OUTGOING_CALLS ANSWER_PHONE_CALLS")),
    ("Where you are, also while it is closed", False, P("ACCESS_BACKGROUND_LOCATION")),
    ("Where you are", False, P("ACCESS_FINE_LOCATION ACCESS_COARSE_LOCATION")),
    ("The camera", False, P("CAMERA")),
    ("The microphone", False, P("RECORD_AUDIO")),
    ("Your contacts", False, P("READ_CONTACTS WRITE_CONTACTS GET_ACCOUNTS")),
    ("Your calendar", False, P("READ_CALENDAR WRITE_CALENDAR")),
    ("Photos, music and files", False, P("READ_EXTERNAL_STORAGE WRITE_EXTERNAL_STORAGE READ_MEDIA_IMAGES READ_MEDIA_VIDEO READ_MEDIA_AUDIO READ_MEDIA_VISUAL_USER_SELECTED")),
    ("Steps, heart rate and other sensors", False, P("BODY_SENSORS ACTIVITY_RECOGNITION BODY_SENSORS_BACKGROUND")),
    ("Bluetooth and devices nearby", False, P("BLUETOOTH_CONNECT BLUETOOTH_SCAN BLUETOOTH_ADVERTISE NEARBY_WIFI_DEVICES UWB_RANGING")),
    ("See which other apps there are", False, P("QUERY_ALL_PACKAGES")),
    ("The internet", False, P("INTERNET")),
    ("Notifications", False, P("POST_NOTIFICATIONS")),
]


def powers(names):
    names = set(names)
    out = [{"what": what, "strong": strong} for what, strong, of in POWERS if names.intersection(of)]
    both = {"Where you are, also while it is closed", "Where you are"}
    return [p for p in out if not (p["what"] == "Where you are" and both <= {q["what"] for q in out})]


def is_bundle(path):
    return str(path).lower().endswith(BUNDLES)


def language_of(split):
    """The language a part is for, or nothing: `config.pt_br` or, for a part of a part, `feature.config.en`."""
    word = split.rsplit("config.", 1)[-1].lower() if "config." in split else ""
    return "" if word in ABIS or word in DENSITIES or not re.fullmatch(r"[a-z]{2,3}([_-]\w+)?", word) else re.split(r"[_-]", word)[0]


def chosen(found, abis, density=400, languages=("en",)):
    """Which parts of a split app this phone needs: (name in the bundle, Apk) in, the same out, the main part first."""
    base = [x for x in found if not x[1].split]
    if not base:
        raise Unreadable("The main part of this app is missing from the file.")
    # A bundle can have whole apps beside the parts, for Androids too old for parts.
    base.sort(key=lambda x: ("standalone" in x[0], -x[1].code))
    main = base[0]
    if len({a.package for _, a in found}) > 1:
        raise Unreadable("There is more than one app in this file.")
    rest = [x for x in found if x[1].split and x[1].code == main[1].code]
    out, kinds = [main], {}
    for x in rest:
        word = x[1].split.rsplit("config.", 1)[-1].lower() if "config." in x[1].split else ""
        if word in ABIS:
            kinds.setdefault(("abi", x[1].of), []).append((ABIS[word], x))
        elif word in DENSITIES:
            kinds.setdefault(("density", x[1].of), []).append((DENSITIES[word], x))
        elif language_of(x[1].split):
            if language_of(x[1].split) in languages:
                out.append(x)
        else:
            out.append(x)
    for (kind, _), choice in kinds.items():
        if kind == "abi":
            fits = [x for abi in abis for a, x in choice if a == abi]
            if not fits:
                raise WrongProcessor(sorted({a for a, _ in choice}))
            out.append(fits[0])
        else:
            out.append(min(choice, key=lambda c: (c[0] < density, abs(c[0] - density)))[1])
    unique = {}
    for x in out:
        unique.setdefault(x[1].split, x)
    return list(unique.values())


class WrongProcessor(Unreadable):
    def __init__(self, abis):
        super().__init__("This app is made for another kind of processor (" + ", ".join(abis) + ") than this phone’s.")


class File:
    """What a person opened: an .apk, or a bundle of them. Its parts end up as plain files in `place`."""

    def __init__(self, path, place, abis=("arm64-v8a",), languages=("en",), free=None):
        self.path, self.languages = Path(path), tuple(languages)
        self.extra = 0      # game data beside the app, which cannot be put in place yet
        try:
            size = self.path.stat().st_size
            with zipfile.ZipFile(self.path) as z:
                inside = [i for i in z.infolist() if i.filename.lower().endswith(".apk") and not i.is_dir() and "instant/" not in i.filename]
                whole = "AndroidManifest.xml" in z.NameToInfo
                if whole:
                    self.files = [self.path]
                elif not inside:
                    raise Unreadable("There is no Android app in this file.")
                else:
                    self.extra = sum(i.file_size for i in z.infolist() if i.filename.lower().endswith(".obb"))
                    self.files = self.unpack(z, inside, Path(place), abis, free)
        except (zipfile.BadZipFile, ValueError):
            raise Unreadable("This isn’t an app file, or it is damaged." if size else "The file is empty.") from None
        except FileNotFoundError:
            raise Unreadable("The file is gone.") from None
        except OSError as e:
            raise Unreadable(f"The file can’t be read: {e.strerror}.") from None
        self.apps = [Apk(f) for f in self.files]
        self.base = self.apps[0]
        if self.base.split:
            raise Unreadable("This is only a part of an app. Get the whole one, often called .apks, .apkm or .xapk.")
        if self.base.needs_splits and len(self.apps) == 1:
            raise Unreadable("This app comes in parts, and only one of them is here. Get the whole one, often called .apks, .apkm or .xapk.")

    def unpack(self, z, inside, place, abis, free):
        found = []
        for i in inside:
            if free is not None and i.file_size > free:
                raise Unreadable("There isn’t enough room on this phone to unpack it.")
            # Stored whole in the bundle, as they nearly always are, a part's manifest is read without unpacking the rest.
            f = z.open(i)
            try:
                found.append((i.filename, Apk(io.BufferedReader(f))))
            except (zipfile.BadZipFile, zlib.error, RuntimeError, NotImplementedError):
                raise Unreadable("The file is damaged, or locked by the site it came from.") from None
        want = chosen(found, abis, languages=self.languages)
        if free is not None and sum(z.getinfo(n).file_size for n, _ in want) > free:
            raise Unreadable("There isn’t enough room on this phone to unpack it.")
        out = []
        for number, (name, _) in enumerate(want):
            out.append(place / f"{number}.apk")
            left = z.getinfo(name).file_size
            with z.open(name) as f, open(out[-1], "wb") as to:
                while chunk := f.read(1 << 20):
                    left -= len(chunk)
                    if left < 0:
                        raise Unreadable("The file is damaged.")
                    to.write(chunk)
        return out

    def signed(self, sdk=33):
        """Who signed it: the certificates now and before. Every part must have the same."""
        all_ = [signers(f, sdk) for f in self.files]
        if not all_[0][0]:
            raise Unreadable("Nobody signed this app, and Android only takes signed ones.")
        if any(sorted(map(fingerprint, now)) != sorted(map(fingerprint, all_[0][0])) for now, _ in all_):
            raise Unreadable("Its parts are signed by different people, so they don’t belong together.")
        return all_[0]

    def size(self):
        return sum(f.stat().st_size for f in self.files)

    def abis(self):
        """The processors it has parts for, or nothing when any will do."""
        return sorted({a for app in self.apps for a in app.abis})

    def facts(self):
        names = [p for app in self.apps for p in app.permissions() + app.services()]
        return {"id": self.base.package, "name": self.base.name(self.languages), "version": self.base.version(), "code": self.base.code,
                "minSdk": self.base.min_sdk, "maxSdk": self.base.max_sdk, "targetSdk": self.base.target, "size": self.size(),
                "reach": powers(names), "parts": len(self.files), "extra": self.extra}


def main():
    """Say what a file is, for a person at a terminal."""
    import sys
    with tempfile.TemporaryDirectory() as d:
        f = File(sys.argv[1], d)
        now, before = f.signed()
        print(json.dumps({**f.facts(), "abis": f.abis(), "signers": [fingerprint(c) for c in now], "before": [fingerprint(c) for c in before],
                          "who": who(now[0])}, indent=1, ensure_ascii=False))
        data, kind = f.base.icon()
        if len(sys.argv) > 2 and data:
            Path(sys.argv[2] + kind).write_bytes(data)


if __name__ == "__main__":
    main()
