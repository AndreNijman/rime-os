"""Flathub's list of apps, as Flatpak keeps it on the phone: read, searched and sorted, with no request to anyone."""
import gzip
import json
import math
import os
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

LANG = "{http://www.w3.org/XML/1998/namespace}lang"
FORMAT = 4          # of the cache

# The menu's categories in plain words, in the order they are shown. The first that an app names is its own.
CATEGORIES = [
    ("Phone", "Made for phones", ()),
    ("Chat", "Chat and social", ("InstantMessaging", "Chat", "IRCClient", "Telephony", "VideoConference", "Email", "ContactManagement")),
    ("Games", "Games", ("Game",)),
    ("Media", "Music and video", ("AudioVideo", "Audio", "Video", "Player", "Music")),
    ("Photos", "Photos and drawing", ("Graphics", "Photography")),
    ("News", "News and reading", ("News", "Feed", "Literature", "Viewer")),
    ("Learn", "Learning", ("Education", "Science")),
    ("Internet", "Internet", ("Network", "WebBrowser")),
    ("Work", "Work and notes", ("Office", "Finance", "Calendar", "ProjectManagement")),
    ("Code", "For developers", ("Development",)),
    ("Tools", "Tools", ("Utility", "System", "Settings")),
]


def pick(elements, languages):
    """The element in the person's language; the untranslated one otherwise."""
    best, rank = None, math.inf
    for e in elements:
        lang = (e.get(LANG) or "C").replace("-", "_")
        if lang in languages and languages.index(lang) < rank:
            best, rank = e, languages.index(lang)
    return best


def prose(description):
    """AppStream's paragraphs and lists as plain text."""
    if description is None:
        return ""
    out = []
    for block in description:
        def flat(e):
            return " ".join("".join(e.itertext()).split())
        if block.tag == "p":
            out.append(flat(block))
        elif block.tag in ("ul", "ol"):
            out.append("\n".join(("• " if block.tag == "ul" else f"{n}. ") + flat(li) for n, li in enumerate(block, 1)))
    return "\n\n".join(x for x in out if x)


def fit(component, width):
    """phone, wide or unknown, from the smallest screen and the controls that the app's own metadata names."""
    bounds, controls = {"requires": [], "recommends": []}, {"requires": set(), "recommends": set(), "supports": set()}
    for relation in component:
        if relation.tag not in controls:
            continue
        for item in relation:
            text = (item.text or "").strip()
            if item.tag == "control":
                controls[relation.tag].add(text)
            elif item.tag == "display_length" and relation.tag in bounds and item.get("compare", "ge") in ("ge", "gt", "eq") and text.isdigit():
                bounds[relation.tag].append(int(text))
    touch = "touch" in set().union(*controls.values())
    if max(bounds["requires"], default=0) > width or (not touch and controls["requires"] & {"keyboard", "pointing"}):
        return "wide"
    if bounds["requires"]:
        return "phone" if touch else "unknown"
    if bounds["recommends"]:
        return "wide" if max(bounds["recommends"]) > width else "phone" if touch else "unknown"
    return "unknown"


def shots(component):
    """A picture of each screenshot, near the phone's own width."""
    out = []
    for shot in component.iterfind("screenshots/screenshot"):
        images = [(abs(int(i.get("width") or 0) - 624), i.text.strip(), int(i.get("width") or 0), int(i.get("height") or 0))
                  for i in shot.iterfind("image") if i.text]
        if images:
            _, url, w, h = min(images)
            out.append({"url": url, "width": w, "height": h})
    # The ones taken on a phone first.
    return sorted(out, key=lambda s: s["width"] > s["height"])[:8]


def category(names):
    for key, _, members in CATEGORIES:
        if any(n in members for n in names):
            return key
    return "Tools"


def record(c, languages, width):
    def text(tag):
        e = pick(c.iterfind(tag), languages)
        return " ".join((e.text or "").split()) if e is not None else ""
    release = c.find("releases/release")
    custom = {v.get("key"): v.text for v in c.iterfind("custom/value")}
    licence = c.findtext("project_license") or ""
    words = pick(c.iterfind("keywords"), languages)
    plain = c.find("keywords")
    developer = pick(c.iterfind("developer/name"), languages)
    return {
        "name": text("name"), "summary": text("summary"), "description": prose(pick(c.iterfind("description"), languages)),
        "keywords": sorted({k.text.lower() for e in (words, plain) if e is not None for k in e if k.text}),
        "developer": developer.text if developer is not None else c.findtext("developer_name") or "",
        "verified": custom.get("flathub::verification::verified") == "true",
        "licence": licence, "free": bool(licence) and not licence.startswith("LicenseRef-proprietary"),
        "category": category([k.text for k in c.iterfind("categories/category")]),
        "fit": fit(c, width), "shots": shots(c), "ref": c.findtext("bundle") or "",
        "homepage": next((u.text for u in c.iterfind("url") if u.get("type") == "homepage"), "") or "",
        "version": release.get("version", "") if release is not None else "",
        "date": int(release.get("timestamp", 0)) if release is not None else 0,
    }


def load(place, cache, languages, width):
    """Every app, by id. The XML takes seconds on a phone, so what was read is kept until Flathub's list changes."""
    languages = [n.split(".")[0] for n in languages]
    key = [FORMAT, os.path.realpath(place), os.stat(place / "appstream.xml.gz").st_size, languages, width]
    kept = cache / "flathub.json"
    try:
        old = json.loads(kept.read_text())
        if old["key"] == key:
            return old["apps"]
    except (OSError, ValueError, KeyError):
        pass
    apps = {}
    with gzip.open(place / "appstream.xml.gz") as f:
        root = None
        for event, c in ET.iterparse(f, events=("start", "end")):
            if root is None:
                root = c
            if event == "end" and c.tag == "component":
                if c.get("type") in ("desktop-application", "desktop") and (ref := c.findtext("bundle") or "").startswith("app/"):
                    r = record(c, languages, width)
                    if r["name"]:
                        apps[ref.split("/")[1]] = r
                root.clear()
    write(kept, {"key": key, "apps": apps})
    return apps


def write(path, value):
    new = path.with_suffix(".new")
    new.write_text(json.dumps(value, ensure_ascii=False))
    new.replace(path)


def fetch_popular(urls, cache):
    """How often each app was installed last month, for the order of lists. Nothing depends on having it."""
    counts = {}
    for url in urls:
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "rime-apps", "Accept-Encoding": "gzip"}), timeout=20) as r:
                body = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
            for hit in json.loads(body)["hits"]:
                counts[hit["app_id"]] = int(hit.get("installs_last_month") or 0)
        except (OSError, ValueError, KeyError, TypeError) as e:
            print(f"popular: {e}", file=sys.stderr)
    if counts:
        write(cache / "popular.json", counts)


def popular_age(cache):
    try:
        return time.time() - (cache / "popular.json").stat().st_mtime
    except OSError:
        return math.inf


def popular(cache):
    try:
        return json.loads((cache / "popular.json").read_text())
    except (OSError, ValueError):
        return {}


def order(record):
    """Lists put what fits the phone first, then what people use."""
    return {"phone": 0, "unknown": 1, "wide": 2}[record["fit"]], -record["installs"], record["name"].lower()


def listed(apps, category, hidden=()):
    return sorted((i for i, a in apps.items() if i not in hidden and (a["fit"] == "phone" if category == "Phone" else a["category"] == category)),
                  key=lambda i: order(apps[i]))


def categories(apps, hidden=()):
    return [{"id": key, "title": title, "count": n} for key, title, _ in CATEGORIES if (n := len(listed(apps, key, hidden)))]


def starts(text, name):
    """Every word typed begins a word of the name."""
    names = re.split(r"[\W_]+", name.lower())
    typed = [w for w in re.split(r"[\W_]+", text.lower()) if w]
    return bool(typed) and all(any(n.startswith(w) for n in names) for w in typed)


def score(a, app, text):
    name = a["name"].lower()
    if name == text:
        return 140
    total = 0
    for w in text.split():
        names = re.split(r"[\W_]+", name)
        if name.startswith(w):
            s = 80
        elif any(n.startswith(w) for n in names):
            s = 60
        elif w in name:
            s = 40
        elif w in a["keywords"] or any(w in re.split(r"[\W_]+", k) for k in a["keywords"]):
            s = 35
        elif re.search(rf"\b{re.escape(w)}", a["summary"].lower()):
            s = 25
        elif len(w) > 2 and w in app.lower():
            s = 20
        elif len(w) > 3 and any(k.startswith(w) for k in a["keywords"]):
            s = 15
        else:
            return 0
        total += s
    return total / len(text.split())


def search(apps, text):
    text = " ".join(text.lower().split())
    if not text:
        return []
    found = []
    for app, a in apps.items():
        s = score(a, app, text)
        if s:
            found.append((s + {"phone": 20, "unknown": 0, "wide": -15}[a["fit"]] + 5 * math.log10(1 + a["installs"]), app))
    return [app for s, app in sorted(found, key=lambda x: (-x[0], apps[x[1]]["name"]))]


FOLDERS = {"xdg-documents": "Documents", "xdg-download": "Downloads", "xdg-music": "Music", "xdg-pictures": "Pictures", "xdg-videos": "Videos"}


def reach(metadata):
    """What an app may touch outside its own space, from its Flatpak permissions. `strong` ones undo the sandbox."""
    def got(section, key):
        try:
            return [v for v in metadata.get_string_list(section, key) if not v.startswith("!")]
        except Exception:       # GLib.Error: not there
            return []
    shared, sockets, devices = (got("Context", k) for k in ("shared", "sockets", "devices"))
    files = {f.split(":")[0].rstrip("/") for f in got("Context", "filesystems")}
    out = []

    def add(what, strong=False):
        out.append({"what": what, "strong": strong})
    if any(got("Session Bus Policy", n) for n in ("org.freedesktop.Flatpak",)):
        add("Run anything on the phone, outside its sandbox", True)
    if "session-bus" in sockets or "system-bus" in sockets:
        add("Talk to every other program", True)
    if files & {"host", "home", "~"}:
        add("All your files", True)
    else:
        folders = sorted({FOLDERS[f.split("/")[0]] for f in files if f.split("/")[0] in FOLDERS})
        if folders:
            add("Your " + ", ".join(folders))
    if "network" in shared:
        add("The internet")
    if "pulseaudio" in sockets:
        add("Sound and the microphone")
    if "all" in devices:
        add("Cameras and other devices")
    return out


def own_apps():
    """The apps on this phone that came with Rime, by launcher: name."""
    out = {}
    for d in os.environ.get("XDG_DATA_DIRS", "/run/current-system/sw/share").split(":"):
        if not d or "/flatpak/exports" in d:
            continue
        for f in Path(d, "applications").glob("*.desktop"):
            entry = desktop_entry(f)
            if entry.get("Name") and entry.get("NoDisplay") != "true" and entry.get("Hidden") != "true":
                out.setdefault(f.stem, entry["Name"])
    return out


def desktop_entry(path):
    entry, inside = {}, False
    try:
        for line in path.read_text(errors="replace").splitlines():
            if line.startswith("["):
                inside = line.strip() == "[Desktop Entry]"
            elif inside and "=" in line:
                key, value = line.split("=", 1)
                entry.setdefault(key.strip(), value.strip())
    except OSError:
        pass
    return entry
