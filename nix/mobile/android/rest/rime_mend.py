"""Brings Android back when it can't show windows any more.

Two programs in Android draw: the composer, which is the compositor's client, and surfaceflinger. Android starts both again
when they die, but system_server and the apps keep their connection to the old ones, and from then on no app gets a window.
Only a new start of Android helps. Nothing here runs until a tapped app stays without a window, or the app in front loses its.
Standard library only."""
import glob
import os
import pwd
import shutil
import subprocess
import sys
import time

SCREEN = "surfaceflinger", "composer@2.1-se"    # as the kernel cuts them, at 15 characters
AGAIN = 300                                     # seconds; an app that breaks Android each time is not opened for ever
LAST = "/run/rime-android-mended"


def started(folder, proc="/proc"):
    """When each of Android's own programs started, by name, in the kernel's ticks. The latest, if there are several."""
    found = {}
    for path in glob.glob(proc + "/[0-9]*"):
        try:
            with open(path + "/stat") as file:
                name, rest = file.read().split("(", 1)[1].rsplit(")", 1)
            if name in (*SCREEN, "system_server"):
                with open(path + "/cgroup") as file:
                    if "/" + os.path.basename(folder) in file.read():
                        found[name] = max(found.get(name, 0), int(rest.split()[19]))
        except OSError:     # it ended meanwhile
            continue
    return found


def lost(folder, proc="/proc"):
    """Whether a program that draws is newer than system_server, which starts long after them. None while one is missing."""
    times = started(folder, proc)
    if len(times) < 3:
        return None
    return max(times[name] for name in SCREEN) > times["system_server"]


def run(command):
    """What it printed."""
    try:
        return subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, timeout=60, check=False).stdout
    except subprocess.TimeoutExpired:
        print("no answer after a minute:", *command, file=sys.stderr, flush=True)
        return ""


def as_user(uid, *command, wait=True):
    """As the phone's user, and apart from this service, which ends with Android."""
    user, folder = pwd.getpwuid(uid), f"/run/user/{uid}"
    sockets = [path for path in glob.glob(folder + "/wayland-*") if not path.endswith(".lock")]
    if not sockets:
        return ""
    env = {"PATH": "/run/wrappers/bin:/run/current-system/sw/bin", "HOME": user.pw_dir, "USER": user.pw_name,
           "LANG": "C.UTF-8", "XDG_RUNTIME_DIR": folder, "DBUS_SESSION_BUS_ADDRESS": f"unix:path={folder}/bus",
           "WAYLAND_DISPLAY": os.path.basename(max(sockets, key=os.path.getmtime))}
    return run(["systemd-run", "--quiet", "--collect", *(["--wait", "--pipe"] if wait else []), f"--uid={uid}",
                    f"--gid={user.pw_gid}", *(f"--setenv={key}={value}" for key, value in env.items()),
                    shutil.which(command[0]) or shutil.which(command[0], path=env["PATH"]) or command[0], *command[1:]])


def tell(text):
    print(text, file=sys.stderr, flush=True)
    as_user(int(sys.argv[1]), "notify-send", "--app-name=Android", "Android", text)


def stop():
    # The session first: it is what a new start would find and take for a running Android.
    as_user(int(sys.argv[1]), "waydroid", "session", "stop")
    run(["waydroid", "container", "stop"])


def mend(app, working):
    """app: the desktop id that was tapped, or was in front. working: apps with something under way, such as a trip, that this would end."""
    if working:
        tell("Android can't show its apps until it starts again, but one is still at work: " + ", ".join(working))
        return
    try:
        again = time.time() - os.stat(LAST).st_mtime < AGAIN
    except FileNotFoundError:
        again = False
    with open(LAST, "w"):
        pass
    print("Android lost its screen and starts again", file=sys.stderr, flush=True)
    uid = int(sys.argv[1])
    # The shell keeps the app's opening card up, or puts it back, unless the person has gone on to something else. Then
    # nothing opens. A shell that doesn't know the question opens the late window itself, if it is still waited for.
    wanted = not again and "." in app and "false" not in as_user(uid, "rime-shell-mobile", "ipc", "call", "mobile", "waitFor", app)
    stop()
    if again:
        tell("Android stopped twice in a few minutes. It starts again when an Android app is opened.")
    elif wanted:
        as_user(uid, "waydroid", "app", "launch", app.split(".", 1)[1], wait=False)
