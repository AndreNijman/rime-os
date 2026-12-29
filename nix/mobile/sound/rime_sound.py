"""rime-sound: brings up the Pixel 7a's sound and stands guard over its speakers.

The phone has two CS35L41 amplifiers: Top, which is also the earpiece, and Bottom. Their protection firmware models the
speakers' heat and movement and holds them inside their limits. Without it, music at an ordinary level can burn them
out, so both amplifiers stay muted until that firmware runs with this phone's own factory calibration, and are muted
again whenever a check fails.

The order of the start and the checks follow OmaMobile's omamobile-speaker-protection (MIT, Derek Ross and OmaMobile
contributors), which found them on the Pixel 7 and 7 Pro with the same amplifiers.
"""

import argparse
import ctypes
import math
import os
import re
import select
import signal
import socket
import struct
import subprocess
import sys
import time
import wave
from pathlib import Path

from alsa import Controls, Silence

NODES = {"Top": "amplifier@0", "Bottom": "amplifier@1"}
FIRMWARE = "cs35l41-dsp1-spk-prot-lynx"
CARD_DRIVER = "aoc-snd-card"
SPEAKER_PCM = "EP6 playback"

# Digital 817 is 0 dB in steps of 0.125 dB, and 0 is mute. Analog is 0.5 dB plus the number. These limits are what keeps
# the speakers safe: Google plays at 817 and 17. Up to analog 10 the firmware does not measure the voice coils (seen on the
# Pixel 7, 7 Pro and 6 Pro). It guesses their heat from the music, and that guess starts at the calibration's 25 C.
DIGITAL_LIMIT, ANALOG_LIMIT = 817, 10
LEVELS = {
    "quiet": {"Top": (657, 6), "Bottom": (657, 6)},
    "low": {"Top": (657, 10), "Bottom": (657, 10)},
    "medium": {"Top": (697, 10), "Bottom": (697, 10)},
    "everyday": {"Top": (737, 10), "Bottom": (737, 10)},
}
# Google's own earpiece route on the 7a: the top amplifier alone, past its DSP, which stands still meanwhile. Google does it
# at 817 and 6. This is 20 dB below that, a hundredth of the power, and it is the same at every level above.
EARPIECE = (657, 6)

HOTTEST = 80  # degrees C at the voice coil, by the firmware's own guess
SETTLE = 2.0  # seconds the DSP gets at the start of a stream before it is judged
STUCK = 2.0
PATIENCE = 8.0  # seconds the DSP gets at the start to show that it works
CHECK = 1.0  # seconds between checks while something plays

# What the speakers' PCM needs before it opens, as in the UCM profile, which does this again for PipeWire.
ROUTE = "TDM_0_RX Mixer EP6"
LINK = {"TDM_0_RX Chan": "Four", "TDM_0_RX Format": "S32_LE", "TDM_0_RX Sample Rate": "SR_48K"}

PERSIST_FILE = "/audio/speaker.cal"

# The amplifier's DSP is broken until its next reset.
BROKEN = re.compile(
    r"cs35l41 \S+: (CSPL Error Detected|Wake failed|Timed out waking device|Firmware status is invalid"
    r"|Failed to restore register cache|Failed to set mailbox cmd [02-9])"
    r"|(PRE_PMU|POST_PMU): (Top|Bottom) DSP1 event failed|snd_soc_pcm_component_pm_runtime_get"
)


class Stop(Exception):
    """Why the speakers have to stay quiet."""

    EXIT = 3  # which systemd does not answer with another try


def log(text):
    print(f"rime-sound: {text}", flush=True)


def parse_calibration(data):
    """Per amplifier: what its DSP is told, from the record Google's factory left in the persist partition."""
    if len(data) < 48:
        raise Stop("the speakers' factory calibration is cut short")
    found = {}
    for index, amp in enumerate(NODES):
        resistance, status, checksum, ambient = struct.unpack_from("<4I", data, index * 24)
        if status != 1 or checksum != resistance + status or not 0 < resistance < 1 << 24 or ambient > 60:
            raise Stop(f"the {amp} speaker's factory calibration is not valid")
        found[amp] = {"CAL_AMBIENT": ambient, "CAL_R": resistance, "CAL_STATUS": status, "CAL_CHECKSUM": checksum}
    return found


class Phone:
    """Everything outside this program: files, modules, the kernel log and the card."""

    def __init__(self, root="/"):
        self.root = Path(root)
        self.run = self.root / "run/rime-sound"
        self.state = self.root / "var/lib/rime-sound"
        self.driver = self.root / "sys/bus/spi/drivers/cs35l41"
        self.log = None

    def wait(self, seconds, ready):
        end = time.monotonic() + seconds
        while not (found := ready()):
            if time.monotonic() > end:
                return found
            time.sleep(0.1)
        return found

    def aoc_online(self):
        try:
            text = (self.root / "sys/bus/platform/devices/181d0000.aoc/services").read_text()
        except OSError:
            return False
        return re.match(r"Services : [1-9]", text) is not None

    def card(self):
        try:
            text = (self.root / "proc/asound/cards").read_text()
        except OSError:
            return None
        found = re.search(rf"^\s*(\d+) \[[^]]*\]: {CARD_DRIVER} - ", text, re.M)
        return found and int(found[1])

    def controls(self, card):
        return Controls(card)

    def silence(self, card, pcm):
        return Silence(card, pcm)

    def speaker_pcm(self, card):
        for info in self.root.glob(f"proc/asound/card{card}/pcm*p/info"):
            if re.search(rf"^id: {SPEAKER_PCM}", info.read_text(), re.M):
                return info.parent.name.removeprefix("pcm").removesuffix("p")
        return None

    def pcm_state(self, card, pcm):
        """closed, open (the kernel's words for anything between) or running."""
        try:
            line = (self.root / f"proc/asound/card{card}/pcm{pcm}p/sub0/status").read_text().split("\n")[0]
        except OSError:
            return "closed"
        return {"closed": "closed", "state: RUNNING": "running"}.get(line, "open")

    def pcm_node(self, card, pcm):
        return self.root / f"dev/snd/pcmC{card}D{pcm}p"

    def missing_firmware(self):
        names = [f"{FIRMWARE}.wmfw", f"{FIRMWARE}-top.bin", f"{FIRMWARE}-bottom.bin"]
        return [name for name in names if not (self.root / "lib/firmware/updates/cirrus" / name).is_file()]

    def calibration(self):
        """The factory's record, read out of the unmounted partition. debugfs opens it read-only."""
        for uevent in self.root.glob("sys/class/block/*/uevent"):
            if "PARTNAME=persist" in uevent.read_text().split("\n"):
                break
        else:
            raise Stop("this phone has no persist partition")
        done = subprocess.run(
            ["debugfs", "-R", f"cat {PERSIST_FILE}", f"/dev/{uevent.parent.name}"],
            stdin=subprocess.DEVNULL, capture_output=True, env={**os.environ, "LC_ALL": "C"},
        )
        if not done.stdout:
            raise Stop("this phone's persist partition holds no speaker calibration")
        return parse_calibration(done.stdout)

    def amplifiers(self):
        devices = {}
        for device in self.root.glob("sys/bus/spi/devices/*"):
            node = (device / "of_node").resolve().name
            devices.update({amp: device.name for amp, wanted in NODES.items() if wanted == node})
        return [devices[amp] for amp in NODES if amp in devices]

    def modprobe(self, module):
        if subprocess.run(["modprobe", module]).returncode != 0:
            raise Stop(f"{module} did not load")

    def reset_amplifiers(self):
        """Probes both amplifiers afresh, which resets them, and brings the card with them."""
        self.modprobe("snd_soc_cs35l41")
        # The boost converter distorts at these levels, on both speakers. It is only good for far louder ones.
        boost = self.root / "sys/module/snd_soc_cs35l41/parameters/boost_en"
        try:
            boost.write_text("N")
        except OSError as error:
            raise Stop(f"the amplifiers' boost converter could not be turned off: {error}") from None
        bound = [name for name in self.amplifiers() if (self.driver / name).exists()]
        for name in bound:
            (self.driver / "unbind").write_text(name)
        if bound:
            self.wait(10, lambda: self.card() is None)
        self.modprobe("snd_soc_cs35l41_spi")
        for name in bound:
            (self.driver / "bind").write_text(name)

    def publish(self, card):
        """Lets PipeWire have the card, which its udev rule has kept back until now. PipeWire knows cards by their number
        and may still hold on to an earlier one with this number, so it hears first that that one has gone."""
        (self.run / "ready").touch()
        for action in "remove", "change":
            subprocess.run(["udevadm", "trigger", f"--action={action}", f"/sys/class/sound/card{card}"], check=True)

    def open_log(self):
        self.log = os.open(self.root / "dev/kmsg", os.O_RDONLY | os.O_NONBLOCK)
        os.lseek(self.log, 0, os.SEEK_END)

    def broken_lines(self):
        """New lines of the kernel log that say an amplifier has failed."""
        found = []
        while True:
            try:
                record = os.read(self.log, 8192)
            except BlockingIOError:
                return found
            except BrokenPipeError:  # overwritten before it was read
                continue
            if not record:
                return found
            text = record.decode(errors="replace").partition(";")[2].split("\n")[0]
            if BROKEN.search(text):
                found.append(text)


class Speakers:
    def __init__(self, phone, level):
        self.phone = phone
        self.level = level  # off, or a name in LEVELS
        self.route = "speaker"
        self.muted_for = None
        self.controls = None
        self.card = None
        self.pcm = None
        self._names = {}
        self._playing_since = None
        self._beats = {}
        self._unread = 0

    # Controls

    def _dsp(self, amp, key):
        """The full name of a control of the DSP firmware: "<amp> DSP1 <firmware> <algorithm> <key>". The kernel cuts a
        name to 43 characters by dropping the start of its key. The protection's own algorithm is "cd"."""
        if (amp, key) not in self._names:
            fits = []
            for name in self.controls.names():
                last = name.rsplit(" ", 1)[-1]
                cut = len(name) == 43 and len(last) >= 4 and key.endswith(last)
                if name.startswith(f"{amp} DSP1 ") and (last == key or cut):
                    fits.append(name)
            if not fits:
                return None
            self._names[amp, key] = next((name for name in fits if " cd " in name), fits[0])
        return self._names[amp, key]

    def read_dsp(self, amp, key):
        name = self._dsp(amp, key)
        return self.controls.read(name) if name else None

    def _set(self, name, value):
        if not self.controls.write(name, value) or self.controls.read(name) != value:
            raise Stop(f"{name} could not be set")

    def _set_dsp(self, amp, key, value):
        name = self._dsp(amp, key)
        # The value is this phone's own calibration, so only its name is ever logged.
        if not name or not self.controls.write(name, value) or self.controls.read(name) != value:
            raise Stop(f"{amp}: {key} could not be set")

    def mute(self):
        """Tries both before it complains."""
        failed = []
        for amp in NODES:
            try:
                self._set(f"{amp} Digital PCM Volume", 0)
            except Stop as problem:
                failed.append(str(problem))
        if failed:
            raise Stop("; ".join(failed))

    # The start

    def start(self):
        """The card, muted, and then the speakers if they are wanted. Only a missing card is fatal: the microphones are
        on it too, so a problem with the speakers leaves those muted and the rest working."""
        if not self.phone.aoc_online():
            raise Stop("the audio processor is not running (rime-wifi.service starts it)")
        self.phone.open_log()
        self.phone.reset_amplifiers()
        if self.phone.wait(20, lambda: self.phone.card() is not None) is not True:
            raise Stop("no sound card after 20 s")
        self.card = self.phone.card()
        self.controls = self.phone.controls(self.card)
        self.mute()
        self.pcm = self.phone.speaker_pcm(self.card)
        if self.pcm is None:
            raise Stop("the sound card has no speaker PCM")
        if self.level == "off":
            return
        try:
            self._protect()
            self._prove()
            self._unmute()
        except Stop as problem:
            self.silence(str(problem))

    def _protect(self):
        for amp in NODES:
            for what, limit in ("Digital", DIGITAL_LIMIT), ("Analog", ANALOG_LIMIT):
                maximum = self.controls.maximum(f"{amp} {what} PCM Volume")
                if maximum is None or maximum > limit:
                    raise Stop(f"the kernel does not limit {amp} {what} PCM Volume")
        if missing := self.phone.missing_firmware():
            raise Stop(f"missing from /lib/firmware/updates/cirrus: {', '.join(missing)}")
        calibration = self.phone.calibration()

        for amp in NODES:
            self._set(f"{amp} DSP1 Firmware", "Protection")
            self._set(f"{amp} DSP1 Preload Switch", 1)
        for amp in NODES:
            if not self.phone.wait(10, lambda: self._dsp(amp, "CAL_R")):
                raise Stop(f"the {amp} amplifier did not load its protection firmware")
            for key, value in calibration[amp].items():
                self._set_dsp(amp, key, value)
            self._set(f"{amp} DSP RX1 Source", "ASPRX1")
            self._set(f"{amp} DSP RX2 Source", "ASPRX1")
            self._set(f"{amp} HW Noise Gate Enable", 63)
            self._set(f"{amp} DRE Switch", 1)
            self._set(f"{amp} PCM Source", "DSP")

    def _prove(self):
        """Plays silence, with both amplifiers still muted, until both DSPs show that they work. They only start with the
        first sound, and the kernel cannot read their state before that."""
        for name, value in *LINK.items(), (ROUTE, 1):
            if not self.controls.write(name, value):
                raise Stop(f"{name} could not be set")
        first, start = {}, time.monotonic()
        try:
            with self.phone.silence(self.card, self.pcm) as silence:
                while True:
                    silence.play()
                    now = time.monotonic()
                    if broken := self.phone.broken_lines():
                        raise Stop(broken[0])
                    bad = []
                    for amp in NODES:
                        beat = self.read_dsp(amp, "HALO_HEARTBEAT")
                        if beat is None or first.setdefault(amp, beat) == beat:
                            bad.append((f"{amp} heartbeat", beat))
                        bad += [(name, value) for name, value, good in self._check_dsp(amp, now, True) if not good]
                    if not bad and now - start >= SETTLE:
                        return
                    if now - start >= PATIENCE:
                        raise Stop(f"the protection did not start: {describe(bad)}")
        except OSError as error:
            raise Stop(str(error)) from None
        finally:
            self.controls.write(ROUTE, 0)

    def _unmute(self):
        """Sets the route's path and levels. Each amplifier is muted first and gets its level last."""
        self.mute()
        self._playing_since, self._beats = None, {}
        for amp in NODES:
            self._set(f"{amp} PCM Source", self._source(amp))
            self._set(f"{amp} Analog PCM Volume", self._levels(amp)[1])
        if broken := self.phone.broken_lines():
            raise Stop(broken[0])
        if self.route == "speaker":
            for amp in NODES:
                if self.read_dsp(amp, "CSPL_STATE") in (None, 1) or self.read_dsp(amp, "CSPL_ERRORNO") != 0:
                    raise Stop(f"the {amp} amplifier's protection reports an error")
        for amp in NODES:
            self._set(f"{amp} Digital PCM Volume", self._levels(amp)[0])

    def _source(self, amp):
        return "ASP" if self.route == "earpiece" and amp == "Top" else "DSP"

    def _levels(self, amp):
        if self.route == "earpiece":
            return EARPIECE if amp == "Top" else (0, EARPIECE[1])
        return LEVELS[self.level][amp]

    # While it runs

    def silence(self, reason):
        self.muted_for = reason
        log(f"speakers muted: {reason}")
        self.mute()

    def switch(self, route):
        """Between the loudspeakers and the earpiece."""
        if route != self.route and self.level != "off" and not self.muted_for:
            before, self.route = self.route, route
            try:
                self._unmute()
            except Stop as problem:
                self.silence(f"switching from {before} to {route}: {problem}")
        self.route = route

    def check(self, now):
        """One look at what is playing. Raises Stop for anything the speakers should not go on with."""
        if broken := self.phone.broken_lines():
            raise Stop(broken[0])
        problems = []
        for amp in NODES:
            digital, analog = self._levels(amp)
            for name, good in (
                ("PCM Source", lambda value: value == self._source(amp)),
                ("Digital PCM Volume", lambda value: value <= digital),
                ("Analog PCM Volume", lambda value: value <= analog),
            ):
                value = self.controls.read(f"{amp} {name}")
                problems.append((f"{amp} {name}", value, value is not None and good(value)))
        if self.phone.pcm_state(self.card, self.pcm) != "running":
            self._playing_since = None
        elif self.route == "speaker":
            if self._playing_since is None:
                self._playing_since, self._beats = now, {}
            settled = now - self._playing_since >= SETTLE
            for amp in NODES:
                problems += self._check_dsp(amp, now, settled)
        bad = [(name, value) for name, value, good in problems if not good]
        # One failed read says little, so it gets two more tries.
        self._unread = self._unread + 1 if bad and all(value is None for _, value in bad) else 0
        if bad and not 0 < self._unread < 3:
            raise Stop(describe(bad))

    def _check_dsp(self, amp, now, settled):
        beat = self.read_dsp(amp, "HALO_HEARTBEAT")
        last, since = self._beats.get(amp, (None, now))
        if beat != last:
            self._beats[amp] = beat, now
            since = now
        if not settled:
            return
        yield f"{amp} heartbeat", beat, beat is not None and now - since < STUCK
        for key, wanted in ("HALO_STATE", 2), ("CSPL_STATE", 0), ("CSPL_ERRORNO", 0), ("CAL_SET_STATUS", 2):
            value = self.read_dsp(amp, key)
            yield f"{amp} {key}", value, value == wanted
        if self._dsp(amp, "BDLOG_ABNORMAL_MUTE"):
            value = self.read_dsp(amp, "BDLOG_ABNORMAL_MUTE")
            yield f"{amp} BDLOG_ABNORMAL_MUTE", value, value == 0
        heat = self.read_dsp(amp, "CSPL_TEMPERATURE")
        heat = None if heat is None else heat / (1 << 14)
        yield f"{amp} temperature", heat, heat is not None and heat <= HOTTEST

    def report(self):
        if self.level == "off":
            lines = ["speakers off (microphones only)"]
        elif self.muted_for:
            lines = [f"speakers muted: {self.muted_for}"]
        else:
            lines = [f"speakers on: {self.level}, playing to the {self.route}"]
        lines.append(f"card {self.card}, playback {self.phone.pcm_state(self.card, self.pcm)}")
        for amp in NODES:
            read = lambda name: self.controls.read(f"{amp} {name}")
            line = f"{amp}: {read('PCM Source')}, digital {read('Digital PCM Volume')}, analog {read('Analog PCM Volume')}"
            if self.level != "off":
                heat = self.read_dsp(amp, "CSPL_TEMPERATURE")
                moved = self.read_dsp(amp, "BDLOG_MAX_EXC")
                sensed = {0: "measured", 1: "guessed"}.get(self.read_dsp(amp, "BDLOG_VMON_LOW_FLAG"), "?")
                line += (
                    f", protection {self.read_dsp(amp, 'HALO_STATE')}/{self.read_dsp(amp, 'CSPL_STATE')}"
                    f"/{self.read_dsp(amp, 'CSPL_ERRORNO')}, calibration {self.read_dsp(amp, 'CAL_SET_STATUS')}"
                    f", {'?' if heat is None else round(heat / (1 << 14), 2)} C ({sensed})"
                    f", moved up to {'?' if moved is None else round(moved / (1 << 19), 3)} mm"
                    f", heartbeat {self.read_dsp(amp, 'HALO_HEARTBEAT')}"
                )
            lines.append(line)
        return "\n".join(lines)


def describe(bad):
    return "; ".join(f"{name} is {'unreadable' if value is None else value}" for name, value in bad)


def notify(text):
    address = os.environ.get("NOTIFY_SOCKET")
    if address:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as out:
            out.sendto(text.encode(), address.replace("@", "\0", 1))


class Guard:
    """Sleeps until something opens the speakers, asks for a route or is written to the kernel log."""

    IN_CLOSE, IN_OPEN = 0x18, 0x20

    def __init__(self, phone, speakers):
        self.phone, self.speakers = phone, speakers
        address = phone.run / "socket"
        address.unlink(missing_ok=True)
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(address))
        # Anyone on the phone may choose between the earpiece and the speakers, and nothing else.
        address.chmod(0o666)
        self.server.listen(8)
        libc = ctypes.CDLL(None, use_errno=True)
        self.opened = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        node = phone.pcm_node(speakers.card, speakers.pcm)
        if self.opened < 0 or libc.inotify_add_watch(self.opened, os.fsencode(node), self.IN_OPEN | self.IN_CLOSE) < 0:
            raise Stop(f"cannot watch {node}")
        self.in_use = True  # until a look says otherwise

    def answer(self):
        connection, _ = self.server.accept()
        with connection:
            connection.settimeout(1)
            try:
                asked = connection.recv(64).decode(errors="replace").strip()
                if asked in ("speaker", "earpiece"):
                    self.speakers.switch(asked)
                    log(f"playing to the {asked}")
                    reply = "ok"
                elif asked == "status":
                    reply = self.speakers.report()
                else:
                    reply = "speaker, earpiece or status"
                connection.sendall(reply.encode() + b"\n")
            except OSError:
                pass  # whoever asked has gone

    def turn(self):
        """Waits for one thing and deals with it."""
        speakers = self.speakers
        ready, _, _ = select.select([self.server, self.opened, self.phone.log], [], [], CHECK if self.in_use else None)
        if self.opened in ready:
            os.read(self.opened, 4096)
            self.in_use = True
        # The kernel tells of a close just before it closes, so this may take another turn to be seen.
        if self.in_use and self.phone.pcm_state(speakers.card, speakers.pcm) == "closed":
            self.in_use = False
            # The call is over. An alarm after it must not come out of the earpiece.
            speakers.switch("speaker")
        if self.server in ready:
            self.answer()
        if speakers.level != "off" and not speakers.muted_for:
            try:
                speakers.check(time.monotonic())
            except Stop as problem:
                speakers.silence(str(problem))
        elif self.phone.log in ready:
            self.phone.broken_lines()


def wanted_level(phone, default):
    """What `rime-sound speakers` last chose on this phone, or the system's own setting."""
    try:
        chosen = (phone.state / "speakers").read_text().strip()
    except OSError:
        return default
    return chosen if chosen in ("off", *LEVELS) else "off"


def to_disk(*paths):
    for path in paths:
        handle = os.open(path, os.O_RDONLY)
        os.fsync(handle)
        os.close(handle)


def run(phone, default):
    """A start that hangs the phone leaves its marker behind, and the next one then leaves the sound off."""
    marker = phone.state / "started"
    if marker.exists():
        raise Stop("the last start never finished, so sound stays off. Read that start's log (journalctl -b -1), then: "
                   "rime-sound retry")
    phone.state.mkdir(parents=True, exist_ok=True)
    phone.run.mkdir(parents=True, exist_ok=True)
    (phone.run / "ready").unlink(missing_ok=True)
    marker.touch()
    to_disk(marker, phone.state)
    speakers = Speakers(phone, wanted_level(phone, default))
    try:
        speakers.start()
        guard = Guard(phone, speakers)
    finally:
        # An error here is an ordinary failure, not a hang.
        marker.unlink()
        to_disk(phone.state)
    phone.publish(speakers.card)
    log(speakers.report())
    notify("READY=1")
    while True:
        guard.turn()


def tone(path, seconds, level, channel, pitch):
    """Writes a soft tone that fades in and out. Without the fades it would click."""
    rate, peak = 48000, 32767 * 10 ** (level / 20)
    total, fade = int(rate * seconds), rate // 10
    frames = bytearray()
    for n in range(total):
        value = round(peak * min(1, n / fade, (total - n) / fade) * math.sin(2 * math.pi * pitch * n / rate))
        frames += struct.pack("<hh", value if channel != "right" else 0, value if channel != "left" else 0)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(frames)


def restart():
    # Asked for, so it doesn't count as one more crash.
    subprocess.run(["systemctl", "reset-failed", "rime-sound.service"])
    subprocess.run(["systemctl", "restart", "rime-sound.service"], check=True)


def ask(phone, word):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as out:
        out.connect(str(phone.run / "socket"))
        out.sendall(word.encode())
        return out.makefile().read().strip()


def main():
    parser = argparse.ArgumentParser(prog="rime-sound", description="The phone's speakers, earpiece and microphones.")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("run", help="bring up the sound and guard the speakers (the service)")
    serve.add_argument("--speakers", choices=("off", *LEVELS), default="off")
    commands.add_parser("status", help="what the speakers and their protection are doing")
    commands.add_parser("mute", help="mute both amplifiers now")
    commands.add_parser("retry", help="allow sound again after a start that never finished")
    choose = commands.add_parser("speakers", help="choose how loud the speakers may go, for this phone")
    choose.add_argument("level", choices=("off", *LEVELS, "default"))
    test = commands.add_parser("tone", help="write a soft test tone")
    test.add_argument("file")
    test.add_argument("--seconds", type=float, default=2)
    test.add_argument("--level", type=float, default=-30, help="dB below full scale, at most -10")
    test.add_argument("--pitch", type=float, default=440, help="Hz, at least 300: low notes move the speakers most")
    test.add_argument("--channel", choices=("both", "left", "right"), default="both")
    args = parser.parse_args()
    phone = Phone()

    try:
        if args.command == "run":
            signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
            run(phone, args.speakers)
        elif args.command == "status":
            print(ask(phone, "status"))
        elif args.command == "mute":
            if (card := phone.card()) is not None:
                speakers = Speakers(phone, "off")
                speakers.controls = phone.controls(card)
                speakers.mute()
        elif args.command == "retry":
            (phone.state / "started").unlink(missing_ok=True)
            restart()
        elif args.command == "speakers":
            phone.state.mkdir(parents=True, exist_ok=True)
            if args.level == "default":
                (phone.state / "speakers").unlink(missing_ok=True)
            else:
                (phone.state / "speakers").write_text(args.level + "\n")
            restart()
        elif args.command == "tone":
            tone(args.file, args.seconds, min(args.level, -10), args.channel, max(args.pitch, 300))
    except (Stop, OSError, subprocess.CalledProcessError) as problem:
        log(problem)
        return Stop.EXIT if isinstance(problem, Stop) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
