"""Rime's changes to Waydroid, called as Waydroid calls them. Nothing here starts Android: its services are stand-ins."""
import struct
import sys
import tempfile
import threading
import types
from pathlib import Path
from unittest import mock

import dbus
import tools.config
from tools import helpers
from tools.actions import app_manager
from tools.helpers import battery, gpu, images, mali_g710
from tools.services import notification_manager, user_manager

work = Path(tempfile.mkdtemp())
args = types.SimpleNamespace(work=str(work), config=str(work / "waydroid.cfg"), log=str(work / "log"))


def table(product, bits):
    pointers = b"\x11" * (8 if bits == 32 else 4 + 16)
    return struct.pack("<III", product << 16, 0xFF0F0000, 0) + pointers + struct.pack("<6I", 0, 32768, 16384, 4, 8, 64)


def image(*parts):
    path = work / "vendor.img"
    path.write_bytes((b"\0" * 5000).join((b"", *parts, b"")))
    return path


# The GPU's entry, in every copy and in both word sizes, and nothing else in the file.
old = image(table(0xA807, 32), b"\0Mali-G610\0", table(0xA807, 64), b"\0Mali-G610\0")
before = old.read_bytes()
assert mali_g710.add(old) == 2
after = old.read_bytes()
assert after.count(table(0xA802, 32)) == after.count(table(0xA802, 64)) == 1
assert after.count(b"\0Mali-G710\0") == 2 and b"G610" not in after
assert len(after) == len(before) and sum(a != b for a, b in zip(before, after)) == 4
assert mali_g710.add(old) == 0 and old.read_bytes() == after, "changed twice"
# An image it does not know is left as it was: another layout, or a table without its name.
for parts in ([b"\0Mali-G610\0"], [table(0xA807, 64)],
              [table(0xA807, 64).replace(struct.pack("<I", 64), struct.pack("<I", 65)), b"\0Mali-G610\0"]):
    other = image(*parts)
    before = other.read_bytes()
    assert mali_g710.add(other) == 0 and other.read_bytes() == before, parts
print("the Android image's Mesa knows the Mali-G710, and an unknown image is untouched")

# Android's battery service without its last step, which makes a level up. Only the function's first two instructions change.
charge = struct.pack("<2I", 0x529FBC09, 0x72A00389)
made_up = (struct.pack("<2I", 0xA9BF7BFD, 0x910003FD) + b"\x11" * 36 + charge + b"\x22" * 44 +
           struct.pack("<3I", 0x2A1F03E0, 0xA8C17BFD, 0xD65F03C0))
values = struct.pack("<4i", 85, 3600, 350, 400000)
another = struct.pack("<3I", 0xA9BF7BFD, 0x910003FD, 0xD65F03C0)     # the one before it, which is not to be touched
program = values + another + made_up + another
honest = battery.honest(program)
at = len(values + another)
assert honest == program[:at] + struct.pack("<2I", 0x52800020, 0xD65F03C0) + program[at + 8:]
for other in (honest, values + made_up * 2, made_up, values + made_up.replace(charge, b"\x11" * 8), b"", b"\x7fELF"):
    assert battery.honest(other) is None, "a program it does not know was changed"

rootfs, copy = work / "vendor", work / "battery"
service = rootfs / battery.SERVICE
service.parent.mkdir(parents=True)
supply = work / "power_supply/gauge"
supply.mkdir(parents=True)
with mock.patch.object(battery.has_battery, "__defaults__", (str(supply.parent),)):
    (supply / "type").write_text("Battery\n")
    assert battery.layer(rootfs, copy) == [], "an image without the service"
    for _ in range(2):          # each start of Android writes it again
        service.write_bytes(program)
        assert battery.layer(rootfs, copy) == [copy]
        assert (copy / battery.SERVICE).read_bytes() == honest and service.read_bytes() == program
        assert (copy / battery.SERVICE).stat().st_mode & 0o777 == 0o755, "Android could not start it"
    service.write_bytes(b"new")
    assert battery.layer(rootfs, copy) == [], "an unknown image got the old copy"
    service.write_bytes(program)
    (supply / "type").write_text("USB\n")
    assert battery.layer(rootfs, copy) == [], "a machine without a battery would show an empty one"
print("Android reads the phone's own battery")

with mock.patch.object(gpu, "getKernelDriver", return_value="panthor"):
    assert gpu.getVulkanDriver(args, "renderD128") == "panfrost"
print("Vulkan is on for panthor")

# The phone's settings replace Waydroid's, and the owner's own replace both.
cfg = tools.config.load(args)
cfg["properties"] = {"persist.waydroid.use_subsurface": "false"}
tools.config.save(args, cfg)
(work / "waydroid_base.prop").write_text("ro.opengles.version=196610\npersist.waydroid.use_subsurface=false\nkeep=1\n")
session = dict.fromkeys(("user_name", "user_id", "group_id", "waydroid_data", "background_start"), "x")
phone = sys.argv[1]
with mock.patch.object(images.add_phone_props, "__defaults__", (phone,)):
    images.make_prop(args, {**session, "lcd_density": "0"}, str(work / "waydroid.prop"))
props = (work / "waydroid.prop").read_text().splitlines()
assert props.count("ro.opengles.version=196609") == 1 and "ro.opengles.version=196610" not in props, props
assert "ro.sf.lcd_density=400" in props and "keep=1" in props
assert [p for p in props if "use_subsurface" in p] == ["persist.waydroid.use_subsurface=false"]
assert "persist.waydroid.multi_windows=false" in props, "Android would float its apps in small windows"
assert "persist.waydroid.suspend=false" in props, "Android would pause itself under a trip being recorded"
assert "ro.hardware.hwcomposer=rime" in props
print("the phone's Android settings apply")

# The phone's files lie over the image's /vendor and under the owner's, and a phone without any starts all the same.
for vendor, layers in ((sys.argv[2], 3), (str(work / "none"), 2)):
    with mock.patch.object(battery, "layer", lambda under, folder: ["honest"] if under.endswith("/rootfs/vendor") else []), \
         mock.patch.object(helpers.mount, "mount"), mock.patch.object(helpers.mount, "bind"), \
         mock.patch.object(helpers.mount, "bind_file"), mock.patch.object(helpers.mount, "ismount", return_value=False), \
         mock.patch.object(images, "make_prop"), mock.patch.object(helpers.mount, "mount_overlay") as overlay:
        images.mount_rootfs(args, "images", session, vendor)
    lower = overlay.call_args.args[1]
    assert lower.pop(-2) == "honest", lower
    assert len(lower) == layers and lower[0].endswith("/overlay/vendor") and lower[-1].endswith("/rootfs/vendor"), lower
    assert layers == 2 or lower[1] == vendor, lower
print("the phone's files are laid over Android's")


# Every start of the container brings the service that pauses it.
with mock.patch.object(helpers.run, "user") as run, mock.patch.object(helpers.lxc, "status", return_value="RUNNING"):
    helpers.lxc.start(args)
assert run.call_args.args[1] == ["systemctl", "restart", "--no-block", "rime-android-rest.service"], run.call_args


class Android:
    def __init__(self, answer, new):
        self.answer, self.new, self.calls = answer, new, []
        self.apps = [{"packageName": "org.example.old", "name": "Old"}]

    def getAppsInfo(self):
        return self.apps

    def getprop(self, name, other):
        return "1" if name == "sys.boot_completed" else other

    def installApp(self, path):
        self.calls.append((data / "waydroid_tmp/base.apk").read_bytes())
        if self.new:
            self.apps = self.apps + [{"packageName": "org.example.new", "name": "New"}]
        return self.answer


def install(android, running, frozen=False):
    """Returns what the user is told, whether a session was started, and whether Android was put back to sleep."""
    container, started, said = mock.Mock(), [], []
    container.GetSession.return_value = {"state": "FROZEN" if frozen else "RUNNING"} if running else {}
    session_service = mock.Mock(side_effect=None if running else dbus.DBusException("no session"))

    def start(args, ready, background):
        assert background, "Android's own screen would open"
        started.append(True)
        ready()

    def run(args, command, **_):
        said.append(command[-1])

    with mock.patch.object(helpers.ipc, "DBusContainerService", return_value=container), \
         mock.patch.object(helpers.ipc, "DBusSessionService", session_service), \
         mock.patch.object(app_manager.IPlatform, "get_service", return_value=android), \
         mock.patch.object(tools.actions.session_manager, "start", start), \
         mock.patch.object(app_manager, "which", return_value="notify-send"), \
         mock.patch.object(helpers.run, "user", run), \
         mock.patch.object(app_manager.time, "sleep"), \
         mock.patch.dict(tools.config.session_defaults, waydroid_data=str(data)):
        app_manager.install(types.SimpleNamespace(PACKAGE=str(apk)))
        for t in threading.enumerate():
            if t is not threading.current_thread():
                t.join()
    assert not (data / "waydroid_tmp/base.apk").exists(), "the copy was left behind"
    return said, bool(started), container.Freeze.called


data, apk = work / "data", work / "app.apk"
data.mkdir()
apk.write_bytes(b"an app")
android = Android(0, new=True)
assert install(android, running=False) == (["New is installed."], True, False)
assert android.calls == [b"an app"]
assert install(Android(0, new=True), running=True, frozen=True) == (["New is installed."], False, True)
said, *_ = install(Android(None, new=False), running=True)
assert said == ["Android refused the file, so nothing was installed."], said
said, *_ = install(Android(0, new=False), running=True)
assert said[0].startswith("No new app appeared."), said
# A tap on an app while Android is off: its own window is the first to open, not Waydroid's.
starts = []
with mock.patch.object(tools.helpers.ipc, "DBusSessionService", side_effect=dbus.DBusException()), \
        mock.patch.object(tools.actions.session_manager, "start", lambda args, ready, background: starts.append(background)):
    app_manager.launch(types.SimpleNamespace(PACKAGE="org.example.app"))
    app_manager.showFullUI(types.SimpleNamespace())
assert starts == [True, False], starts
print("an APK installs whether Android is off, asleep or awake, and a refusal is reported")

# An app opened from Rime shows none of Android's own bars.
# Android was started by somebody else a moment ago: the app waits for the end of that.
android = mock.Mock()
android.getprop.side_effect = ["0", None, "1"]
with mock.patch.object(helpers.ipc, "DBusContainerService"), mock.patch.object(helpers.ipc, "DBusSessionService"), \
     mock.patch.object(app_manager.time, "sleep", lambda _: android.launchApp.assert_not_called()), \
     mock.patch.object(app_manager.IPlatform, "get_service", return_value=android):
    app_manager.launch(types.SimpleNamespace(PACKAGE="org.example.new"))
assert android.getprop.call_count == 3
android.launchApp.assert_called_once_with("org.example.new")
android.settingsPutString.assert_called_once_with(2, "policy_control", "immersive.full=*")
print("an app opens without Android's bars")

# What Rime's app list gets: the apps, and not the ones that Rime has its own of. The folder may not be there yet.
home = work / "home"
launchers = home / "applications"
LAUNCHER = ["android.intent.category.LAUNCHER"]
android.getAppsInfo.return_value = [
    {"packageName": "com.android.vending", "name": "Play Store", "categories": LAUNCHER},
    {"packageName": "com.android.settings", "name": "Settings", "categories": LAUNCHER},
    {"packageName": "com.android.calculator2", "name": "Calculator", "categories": LAUNCHER},
    {"packageName": "com.google.android.dialer", "name": "Phone", "categories": LAUNCHER},
    {"packageName": "com.google.android.contacts", "name": "Contacts", "categories": LAUNCHER},
    {"packageName": "com.google.android.apps.messaging", "name": "Messages", "categories": LAUNCHER},
    {"packageName": "org.example.service", "name": "Service", "categories": []}]


def ready(_, unlocked, changed):
    user_manager.stopping = True
    unlocked(0)


def listed():
    with mock.patch.object(user_manager.IUserMonitor, "add_service", ready), \
         mock.patch.object(user_manager.IPlatform, "get_service", return_value=android):
        thread = types.SimpleNamespace(**vars(args))
        user_manager.start(thread, {"xdg_data_home": str(home), "waydroid_user_state": str(work), "waydroid_data": str(data)})
        thread.user_manager.join()
    texts = [path.read_text() for path in launchers.glob("waydroid.*.desktop")]
    assert len(texts) == 6, texts
    return sorted(text.split("Name=", 1)[1].split("\n", 1)[0] for text in texts if "NoDisplay=true" not in text)


assert listed() == ["Android Settings", "Play Store"], listed()
# Android Settings as Waydroid itself left it, hidden.
hidden = launchers / "waydroid.com.android.settings.desktop"
hidden.write_text(hidden.read_text().replace("[Desktop Entry]\n", "[Desktop Entry]\nNoDisplay=true\n"))
# And Messages as an earlier Rime left it, shown.
shown = launchers / "waydroid.com.google.android.apps.messaging.desktop"
shown.write_text(shown.read_text().replace("NoDisplay=true\n", ""))
assert listed() == ["Android Settings", "Play Store"], listed()
print("Rime's app list gets Android's apps, without a second calculator or phone")

# A tap on a notification of Android's wakes it before it is told. Other apps' notifications are none of its business.
desktop, listener, order, given = mock.Mock(), mock.Mock(), [], {}
desktop.Notify.side_effect = [7]
desktop.connect_to_signal.side_effect = lambda name, call: given.setdefault(name, call)
listener.onActionInvoked.side_effect = lambda *what: order.append(what)
container = mock.Mock()
container.Unfreeze.side_effect = lambda: order.append("awake")


def serve(_, register, notify, close):
    notification_manager.stopping = True
    register(listener)
    assert notify(0, "Chat", "org.example.chat", "Someone", "Hello", [], None, "", False, -1, False, False, 1) == 7


with mock.patch.object(dbus, "SessionBus"), mock.patch.object(dbus, "Interface", return_value=desktop), \
     mock.patch.object(notification_manager.INotifications, "add_service", serve), \
     mock.patch.object(helpers.ipc, "DBusContainerService", return_value=container):
    thread = types.SimpleNamespace()
    notification_manager.start(thread, {})
    thread.notification_manager.join()
    given["ActionInvoked"](8, "default")
    assert not order, order
    given["ActionInvoked"](7, "default")
assert order == ["awake", (7, "default", "")], order
print("a tap on an Android notification wakes a paused Android first")
