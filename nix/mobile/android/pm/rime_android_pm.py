"""rime-android-pm: Android's package manager for Rime. docs/nixos/android-apps.md has the commands and their answers.

Two halves in one file. The command runs as the phone's user: it opens the files, starts Android when it is off, and hands
everything over a socket. "serve" is root's half, one process for each connection, because only root can run a command inside
Android. It is never given a path: it gets bytes, and passes them on without keeping them.
"""
import contextlib
import fcntl
import glob
import hashlib
import json
import os
import re
import socket
import struct
import subprocess
import sys
import time

SOCKET = "/run/rime-android-pm.sock"
AWAKE = "/run/rime-android-awake"       # rime-android-rest does not pause Android while this is locked
TURN = "/run/rime-android-pm.lock"      # one change at a time
CACHE = "/var/lib/rime-android-pm/apps.json"
WAYDROID = "/var/lib/waydroid"
START = 240                             # the first start of all takes a minute or more
ANSWER = 60
INSTALL = 600                           # a big app is compiled on the way in
PACKAGE = re.compile(r"[A-Za-z]\w*(\.\w+)+", re.ASCII)
PLAY_ID = "select value from main where name = 'android_id'"


class Failed(Exception):
    def __init__(self, code, detail=""):
        super().__init__(code)
        self.answer = {"ok": False, "code": code, "detail": detail.strip()[-500:]}


# --- root's half ---
def cgroup():
    """Android's container, or None when Android is off."""
    for folder in glob.glob("/sys/fs/cgroup/lxc.payload.waydroid*") + glob.glob("/sys/fs/cgroup/**/lxc.payload.waydroid*",
                                                                                recursive=True):
        with contextlib.suppress(OSError), open(folder + "/cgroup.events") as file:
            events = dict(line.split() for line in file)
            if events["populated"] == "1":
                return folder, events["frozen"] == "1"
    return None


def state():
    if not os.path.exists(WAYDROID + "/waydroid.cfg") or not os.path.isdir(WAYDROID + "/lxc/waydroid"):
        return "not-set-up"
    found = cgroup()
    return "off" if not found else "paused" if found[1] else "awake"


def android(*command, wait=ANSWER, stdin=subprocess.DEVNULL):
    """What a command inside Android printed. Its exit code does not come through "waydroid shell"."""
    try:
        done = subprocess.run(["waydroid", "shell", "--", *command], stdin=stdin, capture_output=True, text=True,
                              errors="replace", timeout=wait, check=False)
    except subprocess.TimeoutExpired as error:
        raise Failed("NO_ANSWER", f"nothing after {wait} s from: {' '.join(command[:2])}") from error
    return (done.stdout + done.stderr).replace("\r", "")


@contextlib.contextmanager
def locked(path, how):
    with open(os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600), "w") as file:
        fcntl.flock(file, how)
        yield


@contextlib.contextmanager
def awake(say):
    """Android running and answering, and kept from pausing until the end."""
    if state() == "not-set-up":
        raise Failed("NOT_SET_UP", "Android is not set up on this phone")
    with locked(AWAKE, fcntl.LOCK_SH):
        if state() == "off":
            say(step="starting")
        end = time.monotonic() + START
        while not (found := cgroup()):
            if time.monotonic() > end:
                raise Failed("START_FAILED", "Android did not start")
            time.sleep(0.5)
        if found[1]:
            with open(found[0] + "/cgroup.freeze", "w") as file:
                file.write("0")
            subprocess.run(["waydroid", "container", "unfreeze"], capture_output=True, timeout=30, check=False)
        while android("getprop", "sys.boot_completed").strip() != "1" or "package:" not in android("pm", "path", "android"):
            if time.monotonic() > end:
                raise Failed("START_FAILED", "Android started and never became ready")
            time.sleep(1)
        yield


def places(*options):
    """Where each app's main file is. Every install puts it somewhere new, an update too."""
    text = android("pm", "list", "packages", "-f", *options)
    return {name: path for path, name in re.findall(r"^package:(\S+\.apk)=([\w.]+)", text, re.MULTILINE)}


def versions(text):
    """From "dumpsys package packages". An updated system app is there twice; the second is the one it hides."""
    found = {}
    for part in re.split(r"^  Package \[", text.split("\nHidden system packages:")[0], flags=re.MULTILINE)[1:]:
        code, name = re.search(r"\bversionCode=(\d+)", part), re.search(r"\bversionName=(.*)", part)
        found[part.split("]")[0]] = int(code[1]) if code else None, name[1].strip() if name else None
    return found


def signers(file):
    """SHA-256 of the certificates that signed an APK, from its signing block (scheme v3, else v2). [] when it has only the
    old JAR signature. Android has checked the signature itself; this only says whose it is."""
    size = file.seek(0, os.SEEK_END)
    file.seek(max(0, size - 65557))
    tail = file.read()
    end = tail.rfind(b"PK\x05\x06")
    if end < 0:
        return []
    directory = struct.unpack_from("<I", tail, end + 16)[0]
    if directory < 32:
        return []
    file.seek(directory - 24)
    length, magic = struct.unpack("<Q16s", file.read(24))
    if magic != b"APK Sig Block 42" or not 24 <= length <= min(directory, 1 << 24):
        return []
    file.seek(directory - length)
    block, at, schemes = file.read(length - 24), 0, {}
    while at + 12 <= len(block):
        pair, scheme = struct.unpack_from("<QI", block, at)
        schemes[scheme] = block[at + 12:at + 8 + pair]
        at += 8 + pair

    def parts(data):
        at = 0
        while at + 4 <= len(data):
            count = struct.unpack_from("<I", data, at)[0]
            yield data[at + 4:at + 4 + count]
            at += 4 + count

    for scheme in (0xf05368c0, 0x7109871a):
        if scheme in schemes:
            found = []
            for signer in parts(next(parts(schemes[scheme]), b"")):
                signed = list(parts(next(parts(signer), b"")))
                certificate = next(parts(signed[1]), None) if len(signed) > 1 else None
                if certificate:
                    found.append(hashlib.sha256(certificate).hexdigest())
            return found
    return []


def read_inside(path):
    """A file as Android sees it, opened from here."""
    with open(cgroup()[0] + "/cgroup.procs") as file:
        inside = f"/proc/{file.readline().strip()}/root"
    return open(os.open(inside + path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC), "rb")


def package_list():
    """Changes whenever an app is installed, updated or removed. Read from here, so a paused Android stays paused."""
    with read_inside("/data/system/packages.list") as file:
        return hashlib.sha256(file.read()).hexdigest()


def look():
    """Asks Android for everything, and keeps the answer for when it is off."""
    mark, own, known = package_list(), places("-3"), versions(android("dumpsys", "package", "packages"))
    apps = []
    for package, path in sorted(places().items()):
        code, name = known.get(package, (None, None))
        app = {"package": package, "versionCode": code, "versionName": name, "system": package not in own}
        if package in own:
            try:
                with read_inside(path) as file:
                    app["signers"] = signers(file)
            except (OSError, struct.error):
                app["signers"] = []
        apps.append(app)
    if not apps:
        raise Failed("NO_ANSWER", "Android listed no apps")
    seen = {"mark": mark, "sdk": int(android("getprop", "ro.build.version.sdk").strip() or 0),
            "abis": android("getprop", "ro.product.cpu.abilist").strip().split(","), "apps": apps}
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    new = f"{CACHE}.{os.getpid()}"
    with open(new, "w") as file:
        json.dump(seen, file)
    os.replace(new, CACHE)
    return seen


def kept():
    try:
        with open(CACHE) as file:
            return json.load(file)
    except (OSError, ValueError):
        return {}


def do_facts(_request, _link, _say):
    now, seen = state(), kept()
    return {"state": now, "sdk": seen.get("sdk"), "abis": seen.get("abis")}


def do_list(_request, _link, say):
    seen = kept()
    # What Play changed just before Android was turned off shows once it has run again.
    if seen and (state() == "off" or cgroup() and package_list() == seen["mark"]):
        return {"apps": seen["apps"]}
    with awake(say):
        return {"apps": look()["apps"]}


def outcome(text, otherwise):
    """Android's own word for what went wrong."""
    if re.search(r"^Success", text, re.MULTILINE):
        return
    found = re.search(r"\b((?:INSTALL|DELETE)_[A-Z_]+)\b:?\s*([^\]]*)", text)
    raise Failed(found[1] if found else otherwise, found[2] if found else text)


def pass_on(link, size, session, number, report):
    """One file, from the caller straight into Android."""
    child = subprocess.Popen(["waydroid", "shell", "--", "pm", "install-write", "-S", str(size), session, f"{number}.apk", "-"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        left, broken = size, False
        while left:
            data = link.read(min(left, 1 << 18))
            if not data:
                raise Failed("BAD_FILE", "the file ended early")
            left -= len(data)
            if not broken:
                try:
                    child.stdin.write(data)
                except BrokenPipeError:
                    broken = True       # Android gave up on it; its reason is in what it printed
            report(len(data))
        with contextlib.suppress(BrokenPipeError):
            child.stdin.close()
        child.stdin = None
        try:
            text = child.communicate(timeout=ANSWER)[0].decode(errors="replace")
        except subprocess.TimeoutExpired as error:
            raise Failed("NO_ANSWER", "Android did not take the file") from error
        if "Success" not in text:
            low = re.search(r"space|storage", text, re.IGNORECASE)
            outcome(text, "NO_SPACE" if low else "BAD_FILE")
    finally:
        child.kill()
        child.wait()


def do_install(request, link, say):
    sizes = request.get("sizes")
    if not isinstance(sizes, list) or not sizes or not all(type(size) is int and size > 0 for size in sizes):
        raise Failed("BAD_FILE", "no file, or an empty one")
    total, copied, told = sum(sizes), 0, -1

    def report(count):
        nonlocal copied, told
        copied += count
        if (percent := copied * 100 // total) != told:
            told = percent
            say(step="copying", percent=percent)

    with awake(say):
        before = places()
        text = android("pm", "install-create", *([] if request.get("replace") else ["-R"]), "-S", str(total))
        if not (opened := re.search(r"\[(\d+)\]", text)):
            raise Failed("NO_SPACE" if re.search(r"space|storage", text, re.IGNORECASE) else "INSTALL_FAILED_INTERNAL_ERROR", text)
        session = opened[1]
        try:
            say(step="send")
            for number, size in enumerate(sizes):
                pass_on(link, size, session, number, report)
            say(step="installing")
        except BaseException as problem:
            with contextlib.suppress(Failed):
                android("pm", "install-abandon", session)
            # What is still to come has to be taken: a socket closed on unread bytes loses the answer too.
            while isinstance(problem, Failed) and copied < total and (data := link.read(min(total - copied, 1 << 18))):
                copied += len(data)
            raise
        outcome(android("pm", "install-commit", session, wait=INSTALL), "INSTALL_FAILED_INTERNAL_ERROR")
        # An app that was not there before comes first: Play can have updated another one meanwhile.
        new = sorted((name for name, path in places().items() if before.get(name) != path), key=lambda name: name in before)
        if not new:
            raise Failed("NO_ANSWER", "Android said it was installed, and no app changed")
        icon = android("cmd", "package", "resolve-activity", "--brief", "-a", "android.intent.action.MAIN", "-c",
                       "android.intent.category.LAUNCHER", new[0])
        look()
    return {"package": new[0], "launcher": f"{new[0]}/" in icon}


def do_remove(request, _link, say):
    package = request.get("package")
    if not isinstance(package, str) or not PACKAGE.fullmatch(package):
        raise Failed("NOT_ALLOWED", "not an app's name")
    with awake(say):
        if package not in places("-3"):
            raise Failed("NOT_ALLOWED" if package in places() else "NOT_INSTALLED", package)
        outcome(android("pm", "uninstall", package, wait=INSTALL), "DELETE_FAILED_INTERNAL_ERROR")
        look()
    return {"package": package}


def do_play_id(_request, _link, say):
    with awake(say):
        text = android("sqlite3", "/data/data/com.google.android.gsf/databases/gservices.db", PLAY_ID).strip()
    if not re.fullmatch(r"\d{10,20}", text):
        raise Failed("NO_ID_YET", "Google gives Android its number once Android has been online for a few minutes. " + text)
    return {"id": text}


WORK = {"facts": do_facts, "list": do_list, "install": do_install, "remove": do_remove, "play-id": do_play_id}
CHANGES = ("install", "remove")


def serve(caller):
    def say(**line):
        caller.sendall(json.dumps(line).encode() + b"\n")

    with contextlib.suppress(BrokenPipeError, ConnectionResetError), caller.makefile("rb") as link:     # when it goes away
        say(**answer_to(link, say))


def answer_to(link, say):
    try:
        try:
            request = json.loads(link.readline(1 << 16))
            work = WORK[request["do"]]
        except (ValueError, KeyError, TypeError) as error:
            raise Failed("BAD_REQUEST") from error
        with locked(TURN, fcntl.LOCK_EX) if request["do"] in CHANGES else contextlib.nullcontext():
            return {"ok": True, **work(request, link, say)}
    except Failed as problem:
        return problem.answer


# --- the user's half ---
def start_android():
    """As a tap on an Android app does, without a window. It has to outlive this command."""
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={env['XDG_RUNTIME_DIR']}/bus")
    if "WAYLAND_DISPLAY" not in env:
        found = [path for path in glob.glob(env["XDG_RUNTIME_DIR"] + "/wayland-*") if not path.endswith(".lock")]
        if not found:
            return
        env["WAYLAND_DISPLAY"] = os.path.basename(max(found, key=os.path.getmtime))
    subprocess.Popen(["waydroid", "session", "start"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def launcher(package):
    data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return f"{data}/applications/waydroid.{package}.desktop"


def label(package):
    """The app's own name, which Android gives its launcher entry."""
    try:
        with open(launcher(package)) as file:
            return next((line[5:].strip() for line in file if line.startswith("Name=")), package)
    except OSError:
        return package


def ask(request, files=(), say=lambda line: None):
    try:
        link = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        link.connect(SOCKET)
    except OSError as error:
        raise Failed("NO_ANSWER", f"{SOCKET}: {error.strerror}") from error
    with link, link.makefile("rb") as answers:
        link.sendall(json.dumps(request).encode() + b"\n")
        for text in answers:
            line = json.loads(text)
            if "ok" in line:
                return line
            if line["step"] != "send":
                say(line)
            if line["step"] == "starting":
                start_android()
            if line.get("step") == "send":
                for file in files:
                    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                        link.sendfile(file)
    raise Failed("NO_ANSWER", "the connection ended without an answer")


def command(words, say):
    match words:
        case ["facts" | "play-id"]:
            return ask({"do": words[0]}, say=say)
        case ["list"]:
            answer = ask({"do": "list"}, say=say)
            for app in answer.get("apps", []):
                app["name"] = label(app["package"])
            return answer
        case ["remove", package]:
            return ask({"do": "remove", "package": package}, say=say)
        case ["install", *files] if files:
            replace = "--replace" in files
            files = [file for file in files if file != "--replace"]
            with contextlib.ExitStack() as stack:
                try:
                    opened = [stack.enter_context(open(file, "rb")) for file in files]
                except OSError as error:
                    raise Failed("BAD_FILE", f"{error.filename}: {error.strerror}") from error
                answer = ask({"do": "install", "replace": replace, "sizes": [os.fstat(file.fileno()).st_size for file in opened]},
                             opened, say)
            # Waydroid writes the entry as soon as Android tells it about the app.
            end = time.monotonic() + 10
            while answer.get("launcher") and not os.path.exists(launcher(answer["package"])) and time.monotonic() < end:
                time.sleep(0.1)
            return answer
    sys.exit("usage: rime-android-pm facts | list | install [--replace] FILE... | remove PACKAGE | play-id")


def main():
    if sys.argv[1:] == ["serve"]:
        with socket.socket(fileno=0) as caller:
            serve(caller)
        return
    try:
        answer = command(sys.argv[1:], lambda line: print(json.dumps(line), flush=True))
    except Failed as problem:
        answer = problem.answer
    print(json.dumps(answer), flush=True)
    sys.exit(0 if answer["ok"] else 1)


if __name__ == "__main__":
    main()
