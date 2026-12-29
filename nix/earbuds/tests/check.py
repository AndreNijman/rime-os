"""End to end: the rime-buds binary, its daemon and a simulated WF-1000XM6. Run through tests/run.sh."""

import json
import os
import subprocess
import time

from simulated_xm6 import LAPTOP, PHONE, TABLET, Bluez

BUDS = os.environ["RIME_BUDS"]
IDLE = 3


def run(*args):
    return subprocess.run([BUDS, *args], capture_output=True, text=True, timeout=60)


def status():
    return json.loads(run("status", "--json").stdout)


def until(what, seen, timeout=15):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if seen():
            return
        time.sleep(0.05)
    raise AssertionError(f"timed out: {what}; {status()}")


def ok(*args):
    r = run(*args)
    assert r.returncode == 0, (args, r.stderr)


def refused(words, *args):
    r = run(*args)
    assert r.returncode == 1 and words in r.stderr, (args, r.returncode, r.stderr)


def step(name):
    print(f"-- {name}", flush=True)


daemon = subprocess.Popen([BUDS, "daemon", "--idle-secs", str(IDLE)])
until("the daemon to answer", lambda: run("status").returncode == 0)
step("Bluetooth that starts after the daemon is found at once")
assert status()["device"] is None
time.sleep(1)
bluez = Bluez()
buds = bluez.buds
watcher = subprocess.Popen([BUDS, "watch"], stdout=subprocess.PIPE, text=True)

step("not connected: nothing is opened, and a change says why it failed")
until("the earbuds to be found", lambda: status()["device"])
refused("not connected", "set", "noise", "nc")
assert buds.opened == 0

step("on connecting, everything is read without being asked for")
bluez.connect()
until("the first read", lambda: status()["synced_at"])
s = status()
want = {
    "model": "WF-1000XM6",
    "firmware": "2.0.5",
    "noise": {"mode": "ambient", "ambient_level": 20, "focus_on_voice": False, "auto_ambient": True},
    "speak_to_chat": False,
    "speak_to_chat_sensitivity": "auto",
    "speak_to_chat_timeout": "standard",
    "equaliser": {"preset": "off", "bands": [0] * 10},
    "connection_mode": "stable",
    "dsee": False,
    "pause_when_removed": True,
    "touch": {"left": "noise", "right": "playback"},
    "auto_power_off": "when-removed",
    "multipoint": True,
    "sidetone": False,
    "one_bud_noise": False,
    "voice_volume": 0,
    "codec": "AAC",
    "wearing": {"left": True, "right": True},
}
for key, value in want.items():
    assert s[key] == value, (key, s[key], value)
assert s["battery"]["left"] == {"level": 85, "charging": False}, s["battery"]
assert s["battery"]["case"] == {"level": 48, "charging": False}, s["battery"]
assert s["caps"]["equaliser_presets"] == [
    "off", "heavy", "clear", "hard", "soft", "custom", "user-1", "user-2", "game"], s["caps"]
assert [(d["address"], d["connected"], d["playing"], d["kind"]) for d in s["devices"]] == [
    (PHONE, True, True, "phone"), (LAPTOP, True, False, "computer"), (TABLET, False, False, "computer")], s["devices"]
assert buds.unknown == [], buds.unknown

step("the control channel closes when idle, and the values stay")
until("the channel to close", lambda: buds.sock is None and status()["link"] == "closed", IDLE + 5)
assert status()["noise"]["mode"] == "ambient"

step("every setting reaches the earbuds")
start = time.monotonic()
ok("set", "noise", "nc")
print(f"   first change on a closed channel: {time.monotonic() - start:.2f} s")
assert bytes(buds.noise) == bytes.fromhex("01010000140100"), buds.noise.hex()
for args, seen in [
    (("ambient-level", "7"), lambda: buds.noise[4] == 7),
    (("auto-ambient", "off"), lambda: buds.noise[5] == 0),
    (("focus-on-voice", "on"), lambda: buds.noise[3] == 1),
    (("speak-to-chat", "on"), lambda: buds.stc == 0),
    (("speak-to-chat-sensitivity", "low"), lambda: bytes(buds.stc_detail) == b"\x02\x01"),
    (("speak-to-chat-timeout", "never"), lambda: bytes(buds.stc_detail) == b"\x02\x03"),
    (("equaliser", "heavy"), lambda: buds.preset == 0x30),
    (("equaliser-bands", "6", "3", "0", "0", "0", "0", "0", "-1", "-3", "-6"),
     lambda: buds.preset == 0xA1 and buds.bands[0xA1].hex() == "0c090606060606050300"),
    (("dsee", "on"), lambda: buds.dsee == 1),
    (("pause-when-removed", "off"), lambda: buds.pause == 1),
    (("touch-left", "none"), lambda: buds.touch.hex() == "ff20"),
    (("auto-power-off", "1-hour"), lambda: buds.auto_off.hex() == "0202"),
    (("auto-power-off", "never"), lambda: buds.auto_off.hex() == "1102"),
    (("sidetone", "on"), lambda: buds.general[0xD1] == 0),
    (("one-bud-noise", "on"), lambda: buds.general[0xD4] == 0),
    (("voice-volume", "-2"), lambda: buds.voice == -2),
    (("play-from", LAPTOP), lambda: buds.playing == 2),
    (("connect-device", TABLET), lambda: buds.devices[TABLET][0] == 3),
    (("disconnect-device", TABLET), lambda: buds.devices[TABLET][0] == 0),
]:
    ok("set", *args)
    assert seen(), args
assert buds.bands[0x30][0] == 9, "a fixed preset was overwritten"
s = status()
assert s["equaliser"] == {"preset": "user-1", "bands": [6, 3, 0, 0, 0, 0, 0, -1, -3, -6]}, s["equaliser"]
assert [d["address"] for d in s["devices"] if d["playing"]] == [LAPTOP]

step("a pair of touch actions the earbuds ask about is confirmed")
ok("set", "touch-right", "noise")
assert buds.touch.hex() == "ff35", buds.touch.hex()
assert not buds.alerts, "questions were left on"

step("a question rime-buds does not know is answered no")
buds.question = 0x1D
refused("only Sony's app", "set", "touch-right", "none")
assert buds.touch.hex() == "ff35" and buds.pending is None and not buds.alerts
buds.question = None

step("changes that restart the earbuds are confirmed after they come back")
for args, seen in [(("connection-mode", "quality"), lambda: buds.mode == 0), (("multipoint", "off"), lambda: buds.general[0xD2] == 1)]:
    opened = buds.opened
    ok("set", *args)
    assert seen() and buds.opened > opened, args
assert status()["connection_mode"] == "quality" and status()["multipoint"] is False

step("changes the earbuds cannot or will not make are reported, not assumed")
buds.worn = 4
refused("no earbud is worn", "set", "noise", "off")
assert status()["noise"]["mode"] == "nc"
buds.worn = 0
refused("between 1 and 20", "set", "ambient-level", "21")
refused("between -6 and 6", "set", "equaliser-bands", "7", *"000000000")
refused("not connected", "set", "play-from", TABLET)
refused("not paired", "set", "play-from", "AA:BB:CC:00:00:09")

step("a change the earbuds acknowledge and drop is never reported as made")
buds.deaf = True
before = status()
for args in [("dsee", "off"), ("equaliser", "soft"), ("touch-left", "playback"), ("sidetone", "off"),
             ("speak-to-chat", "off"), ("voice-volume", "1"), ("connection-mode", "stable")]:
    refused("did not apply it", "set", *args)
after = status()
assert all(after[k] == before[k] for k in ("dsee", "equaliser", "touch", "sidetone", "speak_to_chat", "connection_mode"))
buds.deaf = False

step("lost acknowledgements and repeated frames do no harm")
buds.drop_acks, buds.repeat_replies = 2, True
ok("set", "noise", "ambient")
ok("refresh")
assert buds.noise[1:3].hex() == "0101" and buds.drop_acks == 0
buds.repeat_replies = False

step("while another device's app holds the channel, that is what it says")
until("the channel to close", lambda: buds.sock is None, IDLE + 5)
bluez.busy = True
refused("in use by another device", "set", "noise", "nc")
assert status()["link"] == "busy"
bluez.busy = False
ok("set", "noise", "nc")

step("turned off, it leaves the channel alone")
ok("disable")
until("the channel to close", lambda: buds.sock is None)
opened = buds.opened
refused("turned off", "set", "noise", "off")
bluez.disconnect()
bluez.connect()
time.sleep(4)
assert buds.opened == opened
ok("enable")

step("asked to let go, it frees the channel at once and opens it again for the next change")
ok("set", "noise", "nc")
assert buds.sock
ok("let-go")
until("the channel to close", lambda: buds.sock is None, 1)
assert status()["device"]["connected"]
ok("set", "noise", "ambient")

step("the earbuds disconnect and connect when asked, and say so when they do not answer")
ok("disconnect")
until("the disconnect to show", lambda: not status()["device"]["connected"])
assert buds.sock is None
ok("disconnect")
bluez.asleep = True
refused("out of their case", "connect")
bluez.asleep = False
ok("connect")
until("the connection to show", lambda: status()["device"]["connected"])
ok("connect")

step("the earbuds can be turned off")
ok("power-off")
until("the earbuds to turn off", lambda: buds.off)
until("the disconnect to show", lambda: not status()["device"]["connected"])
assert status()["battery"]["left"] is None

assert buds.unknown == [], buds.unknown
daemon.terminate()
assert daemon.wait(10) == 0
for line in watcher.stdout:
    offline = json.loads(line)
    if not offline["daemon"]:
        break
assert offline.keys() == s.keys(), "watch must print every key, always"
watcher.kill()
print("ok")
