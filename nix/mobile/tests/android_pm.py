"""rime-android-pm, both halves over a real socket, with a stand-in for Android's package manager."""
import hashlib
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import rime_android_pm as pm

work = Path(tempfile.mkdtemp())
tools, group, inside = work / "bin", work / "cgroup", work / "inside"
for folder in (tools, group, inside, work / "waydroid/lxc/waydroid", work / "share/applications"):
    folder.mkdir(parents=True)
world = work / "world.json"

# What "waydroid" does, as a program of its own: files really go through its standard input.
(tools / "waydroid").write_text(f"#!{sys.executable}\n" + r'''
import json, os, sys, time
from pathlib import Path
path = Path(os.environ["WORLD"])
world = json.loads(path.read_text())
root, group = Path(world["root"]), Path(world["group"])
def keep():
    path.write_text(json.dumps(world))
    folder = root / "data/system"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "packages.list").write_text(json.dumps(world["apps"]))
def off_or_on(on, frozen):
    (group / "cgroup.events").write_text(f"populated {on}\nfrozen {frozen}\n")
words = sys.argv[1:]
if words == ["session", "start"]:
    world["starts"] += 1
    keep()
    off_or_on(1, 0)
    sys.exit()
if words == ["container", "unfreeze"]:
    off_or_on(1, 0)
    sys.exit()
assert words[:2] == ["shell", "--"], words
assert "frozen 0" in (group / "cgroup.events").read_text(), "a command inside a frozen Android never answers"
words = words[2:]
world["calls"].append(words)
match words:
    case ["getprop", name]:
        print({"sys.boot_completed": "1", "ro.build.version.sdk": "33", "ro.product.cpu.abilist": "arm64-v8a,armeabi-v7a"}[name])
    case ["pm", "path", "android"]:
        print("package:/system/framework/framework-res.apk")
    case ["pm", "list", "packages", "-f", *own]:
        for name, app in world["apps"].items():
            if not own or not app["system"]:
                print(f"package:{app['path']}={name}")
    case ["dumpsys", "package", "packages"]:
        print("Packages:")
        for name, app in world["apps"].items():
            print(f"  Package [{name}] (1a2b):\n    userId=10100\n    versionCode={app['code']} minSdk=21\n    versionName={app['name']}")
        print("\nHidden system packages:\n  Package [com.android.vending] (3c):\n    versionCode=1 minSdk=21\n    versionName=old")
    case ["pm", "install-create", *options]:
        world["session"] = {"replace": "-R" not in options, "size": int(options[-1]), "files": []}
        print("Success: created install session [77]")
    case ["pm", "install-write", "-S", size, "77", name, "-"]:
        if world["fail"] == "write":
            print("Error: failed to write; not enough space")
            sys.exit(1)
        data = sys.stdin.buffer.read()
        assert len(data) == int(size), "bytes went missing"
        folder = root / "tmp"
        folder.mkdir(exist_ok=True)
        (folder / name).write_bytes(data)
        world["session"]["files"].append(name)
        print(f"Success: streamed {size} bytes")
    case ["pm", "install-commit", "77"]:
        files = [(root / "tmp" / name).read_bytes() for name in world["session"]["files"]]
        assert sum(map(len, files)) == world["session"]["size"]
        name = "org.example.app"
        if world["fail"] == "commit":
            print("Failure [INSTALL_FAILED_NO_MATCHING_ABIS: Failed to extract native libraries, res=-113]")
        elif name in world["apps"] and not world["session"]["replace"]:
            print("Failure [INSTALL_FAILED_ALREADY_EXISTS: Attempt to re-install org.example.app without first uninstalling.]")
        else:
            world["installs"] += 1
            place = f"/data/app/~~r{world['installs']}==/{name}-x==/base.apk"
            (root / place[1:]).parent.mkdir(parents=True)
            (root / place[1:]).write_bytes(files[0])
            world["apps"][name] = {"path": place, "system": False, "code": world["installs"], "name": f"1.{world['installs']} beta"}
            Path(world["launchers"], f"waydroid.{name}.desktop").write_text("[Desktop Entry]\nName=Example\n")
            print("Success")
    case ["pm", "install-abandon", "77"]:
        world["session"] = None
        print("Success")
    case ["cmd", "package", "resolve-activity", *_, name]:
        print("priority=0 preferredOrder=0\n" + name + "/.Main")
    case ["pm", "uninstall", name]:
        del world["apps"][name]
        print("Success")
    case ["sqlite3", _, _]:
        print(world["play"])
    case _:
        sys.exit(f"unexpected: {words}")
keep()
''')
(tools / "waydroid").chmod(0o755)
os.environ.update(PATH=f"{tools}:{os.environ['PATH']}", WORLD=str(world), XDG_DATA_HOME=str(work / "share"), WAYLAND_DISPLAY="none")
PLAY = {"path": "/product/priv-app/Phonesky/Phonesky.apk", "system": True, "code": 84, "name": "48.1"}
world.write_text(json.dumps({"root": str(inside), "group": str(group), "launchers": str(work / "share/applications"), "fail": "",
                             "starts": 0, "installs": 0, "calls": [], "session": None, "play": "",
                             "apps": {"com.android.vending": PLAY}}))
pm.SOCKET, pm.AWAKE, pm.TURN, pm.CACHE = (str(work / name) for name in ("sock", "awake", "turn", "cache/apps.json"))
pm.WAYDROID = str(work / "waydroid")


def cgroup():
    try:
        events = (group / "cgroup.events").read_text()
    except FileNotFoundError:
        return None
    return (str(group), "frozen 1" in events) if "populated 1" in events else None


pm.cgroup = cgroup
pm.read_inside = lambda path: (inside / path[1:]).open("rb")


def listen():
    """What systemd does for the socket unit."""
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(pm.SOCKET)
    server.listen()

    def one(link):
        with link:
            pm.serve(link)

    while True:
        threading.Thread(target=one, args=(server.accept()[0],), daemon=True).start()


threading.Thread(target=listen, daemon=True).start()
while not os.path.exists(pm.SOCKET):
    time.sleep(0.01)


def change(**new):
    world.write_text(json.dumps({**json.loads(world.read_text()), **new}))


def now(key):
    return json.loads(world.read_text())[key]


def paused():
    (group / "cgroup.events").write_text("populated 1\nfrozen 1\n")


def do(*words):
    said = []
    try:
        answer = pm.command(list(words), said.append)
    except pm.Failed as problem:
        answer = problem.answer
    return answer, said


def signed(certificate, size):
    """An APK as far as its signature goes: a scheme v2 block between the files and the directory of a zip."""
    def part(data):
        return struct.pack("<I", len(data)) + data

    signer = part(part(b"") + part(part(certificate)) + part(b""))
    value = part(part(signer))
    pair = struct.pack("<QI", 4 + len(value), 0x7109871a) + value
    length = len(pair) + 24
    block = struct.pack("<Q", length) + pair + struct.pack("<Q", length) + b"APK Sig Block 42"
    files = os.urandom(size)
    return files + block + b"PK\x05\x06" + struct.pack("<HHHHIIH", 0, 0, 0, 0, 0, len(files) + len(block), 0)


base, split = work / "base.apk", work / "config.arm64_v8a.apk"
base.write_bytes(signed(b"the maker", 3_000_000))
split.write_bytes(os.urandom(1_000_000))

# Not set up, and off with nothing known yet.
answer, _ = do("install", str(base))
assert answer["code"] == "NOT_SET_UP" and do("facts")[0]["state"] == "not-set-up", answer
(work / "waydroid/waydroid.cfg").touch()
assert do("facts")[0] == {"ok": True, "state": "off", "sdk": None, "abis": None}

# A split app, with Android off: it starts, and everything arrives.
answer, said = do("install", str(base), str(split))
assert answer == {"ok": True, "package": "org.example.app", "launcher": True}, answer
assert said[0] == {"step": "starting"} and now("starts") == 1, said
assert {"step": "copying", "percent": 100} in said and said[-1] == {"step": "installing"}, said
app = {"package": "org.example.app", "versionCode": 1, "versionName": "1.1 beta", "system": False, "name": "Example",
       "signers": [hashlib.sha256(b"the maker").hexdigest()]}
listing = do("list")[0]["apps"]
assert listing[1] == app and listing[0]["system"] and listing[0]["versionCode"] == 84, listing
assert do("facts")[0] == {"ok": True, "state": "awake", "sdk": 33, "abis": ["arm64-v8a", "armeabi-v7a"]}
print("a split app installs with Android off, and is listed with its version and signer")

# Refusals, in Android's own words, and the answer arrives though not every byte was wanted.
answer, _ = do("install", str(base))
assert answer["code"] == "INSTALL_FAILED_ALREADY_EXISTS" and answer["detail"].startswith("Attempt to re-install"), answer
change(fail="commit")
answer, _ = do("install", "--replace", str(base))
assert answer == {"ok": False, "code": "INSTALL_FAILED_NO_MATCHING_ABIS",
                  "detail": "Failed to extract native libraries, res=-113"}, answer
change(fail="write")
for _ in range(5):
    answer, _ = do("install", "--replace", str(base), str(split))
    assert answer["code"] == "NO_SPACE" and now("session") is None, answer
change(fail="")
assert do("install", str(work / "none.apk"))[0]["code"] == "BAD_FILE"
print("a refusal comes with Android's own reason")

# From a paused Android, which must not wake for a list or for facts.
paused()
assert do("facts")[0]["state"] == "paused" and do("list")[0]["apps"][1] == app and cgroup()[1], "woken for nothing"
answer, said = do("install", "--replace", str(base))
assert answer["ok"] and not cgroup()[1] and now("starts") == 1, answer
assert do("list")[0]["apps"][1]["versionCode"] == 2
# Play installs something behind our back.
change(apps={**now("apps"), "org.example.other": {**PLAY, "path": "/data/app/~~p==/o/base.apk", "system": False}})
(inside / "data/system/packages.list").write_text("changed")
paused()
assert [a["package"] for a in do("list")[0]["apps"]] == ["com.android.vending", "org.example.app", "org.example.other"]
print("a paused Android wakes for an install, and for a list only when its apps changed")

for name, code in (("com.android.vending", "NOT_ALLOWED"), ("org.example.none", "NOT_INSTALLED"), ("-k;x", "NOT_ALLOWED")):
    assert do("remove", name)[0]["code"] == code, name
assert do("remove", "org.example.app")[0] == {"ok": True, "package": "org.example.app"}
assert "org.example.app" not in now("apps") and "org.example.app" not in str(do("list"))
assert do("play-id")[0]["code"] == "NO_ID_YET"
change(play="3812345678901234567")
assert do("play-id")[0] == {"ok": True, "id": "3812345678901234567"}
print("an app is removed, Android's own are not, and Google's number is read")

# The caller goes away in the middle: nothing half done is left, and the next one gets its turn.
link = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
link.connect(pm.SOCKET)
link.sendall(b'{"do": "install", "sizes": [5000000]}\n')
assert re.search(rb'"send"', link.makefile("rb").readline())
link.sendall(b"x" * 100_000)
link.close()
answer, _ = do("install", str(base))
assert answer["ok"] and now("installs") == 3, answer
assert ["pm", "install-abandon", "77"] == now("calls")[now("calls").index(["pm", "install-create", "-R", "-S", "5000000"]) + 1]
# The program itself, as systemd and Rime Apps run it.
mine, theirs = socket.socketpair()
child = subprocess.Popen([sys.executable, "-B", pm.__file__, "serve"], stdin=theirs)
theirs.close()
mine.sendall(b"nonsense\n")
assert json.loads(mine.makefile("rb").readline())["code"] == "BAD_REQUEST" and child.wait(10) == 0
print("a caller that disappears leaves nothing behind")
