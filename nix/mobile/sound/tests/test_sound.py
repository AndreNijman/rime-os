import re
import struct
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import rime_sound  # noqa: E402
from rime_sound import Speakers, Stop, parse_calibration  # noqa: E402

RESISTANCE = {"Top": 5000, "Bottom": 6000}


def record(resistance, status=1, checksum=None, ambient=25):
    return struct.pack("<6I", resistance, status, resistance + status if checksum is None else checksum, ambient, 0, 0)


class Card:
    """The amplifiers' controls, with DSP controls that appear once the firmware is loaded."""

    def __init__(self):
        self.values = {}
        self.limits = {}
        self.refuse = set()
        self.writes = []
        self.beating = True
        self.started = False  # the DSPs, with the first sound
        for amp in rime_sound.NODES:
            self.values.update({
                f"{amp} Digital PCM Volume": 657, f"{amp} Analog PCM Volume": 0, f"{amp} PCM Source": "ASP",
                f"{amp} DSP1 Firmware": "Calibration", f"{amp} DSP1 Preload Switch": 0, f"{amp} DSP RX1 Source": "None",
                f"{amp} DSP RX2 Source": "None", f"{amp} HW Noise Gate Enable": 0, f"{amp} DRE Switch": 0,
            })
        self.values.update({name: None for name in (rime_sound.ROUTE, *rime_sound.LINK)})
        for amp in rime_sound.NODES:
            self.limits.update({f"{amp} Digital PCM Volume": 817, f"{amp} Analog PCM Volume": 10})

    def dsp(self, amp, key):
        # As the kernel does it: no more than 43 characters, and the start of the key goes.
        start = f"{amp} DSP1 Protection cd "
        return start + key[-(43 - len(start)):]

    def names(self):
        return list(self.values)

    def maximum(self, name):
        return self.limits.get(name)

    def read(self, name):
        if not self.started and re.search("HALO|CSPL|SET_STATUS|BDLOG", name):
            return None
        if name.endswith("HEARTBEAT") and self.beating and name in self.values:
            self.values[name] += 1
        return self.values.get(name)

    def write(self, name, value):
        if name not in self.values or name in self.refuse:
            return False
        self.values[name] = value
        self.writes.append((name, value))
        amp = name.split()[0]
        if name.endswith("Preload Switch") and self.values[f"{amp} DSP1 Firmware"] == "Protection":
            for key, start in {
                "CAL_R": 0, "CAL_STATUS": 0, "CAL_CHECKSUM": 0, "CAL_AMBIENT": 0, "CAL_SET_STATUS": 2, "HALO_STATE": 2,
                "CSPL_STATE": 0, "CSPL_ERRORNO": 0, "CSPL_TEMPERATURE": 30 << 14, "HALO_HEARTBEAT": 0,
                "BDLOG_ABNORMAL_MUTE": 0,
            }.items():
                self.values[self.dsp(amp, key)] = start
        return True


class Silence:
    """20 ms of a made-up clock at a time. The DSPs start with the tenth."""

    def __init__(self, phone):
        self.phone, self.played = phone, 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.phone.opened.append(self.played)

    def play(self):
        self.played += 1
        self.phone.now += 0.02
        assert self.phone.mixer.values[rime_sound.ROUTE] == 1
        assert not any(self.phone.mixer.values[f"{amp} Digital PCM Volume"] for amp in rime_sound.NODES)
        if self.played == 10 and self.phone.starts:
            self.phone.mixer.started = True


class FakePhone:
    def __init__(self):
        self.now = 100.0
        self.starts = True
        self.opened = []
        self.mixer = Card()
        self.online = True
        self.missing = []
        self.lines = []
        self.state = "closed"
        self.data = b"".join(map(record, RESISTANCE.values()))

    def wait(self, _seconds, ready):
        return ready()

    def aoc_online(self):
        return self.online

    def open_log(self):
        pass

    def reset_amplifiers(self):
        pass

    def card(self):
        return 0

    def controls(self, _card):
        return self.mixer

    def silence(self, _card, _pcm):
        return Silence(self)

    def speaker_pcm(self, _card):
        return "5"

    def pcm_state(self, _card, _pcm):
        return self.state

    def missing_firmware(self):
        return self.missing

    def calibration(self):
        return parse_calibration(self.data)

    def broken_lines(self):
        lines, self.lines = self.lines, []
        return lines


class Sound(unittest.TestCase):
    def setUp(self):
        quiet = mock.patch("rime_sound.log")
        self.log = quiet.start()
        self.addCleanup(quiet.stop)
        self.phone = FakePhone()
        self.mixer = self.phone.mixer
        clock = mock.patch("rime_sound.time.monotonic", lambda: self.phone.now)
        clock.start()
        self.addCleanup(clock.stop)

    def start(self, level="quiet"):
        speakers = Speakers(self.phone, level)
        speakers.start()
        return speakers

    def digital(self):
        return [self.mixer.values[f"{amp} Digital PCM Volume"] for amp in rime_sound.NODES]

    def assertSilent(self, speakers, reason):
        self.assertEqual(self.digital(), [0, 0])
        self.assertIn(reason, speakers.muted_for)

    def test_off_only_mutes(self):
        self.start("off")
        self.assertEqual({name for name, _ in self.mixer.writes},
                         {"Top Digital PCM Volume", "Bottom Digital PCM Volume"})
        self.assertEqual(self.digital(), [0, 0])

    def test_protection_first_level_last(self):
        speakers = self.start("quiet")
        self.assertIsNone(speakers.muted_for)
        self.assertEqual(self.digital(), [657, 657])
        loud = [i for i, (name, value) in enumerate(self.mixer.writes) if "Digital" in name and value]
        self.assertEqual(loud, [len(self.mixer.writes) - 2, len(self.mixer.writes) - 1])
        for amp, resistance in RESISTANCE.items():
            self.assertEqual(self.mixer.values[self.mixer.dsp(amp, "CAL_R")], resistance)
            self.assertEqual(self.mixer.values[f"{amp} PCM Source"], "DSP")

    def test_the_dsps_prove_themselves_while_muted(self):
        speakers = self.start()  # Silence checks that both are muted
        self.assertEqual(speakers.report().count("protection 2/0/0"), 2)
        self.assertGreaterEqual(self.phone.now, 100 + rime_sound.SETTLE)
        self.assertEqual((len(self.phone.opened), self.mixer.values[rime_sound.ROUTE]), (1, 0))

    def test_dsps_that_do_not_prove_themselves(self):
        def never_start():
            self.phone.starts = False

        def stop_beating():
            self.mixer.beating = False

        def fail_later():
            real = self.phone.broken_lines
            self.phone.broken_lines = lambda: ["cs35l41 spi0.0: Wake failed"] if self.phone.now > 101 else real()

        def busy():
            self.phone.silence = mock.Mock(side_effect=OSError("the speakers' PCM: open: busy"))

        for change, reason in (
            (never_start, "Top HALO_STATE is unreadable"), (stop_beating, "Top heartbeat is 0"), (fail_later, "Wake failed"),
            (busy, "busy"), (lambda: self.mixer.refuse.add(rime_sound.ROUTE), "could not be set"),
        ):
            with self.subTest(reason):
                self.setUp()
                change()
                self.assertSilent(self.start(), reason)
                self.assertFalse(self.mixer.values[rime_sound.ROUTE])

    def test_every_level_is_inside_what_needs_no_protection(self):
        before = (0, 0)
        for level in rime_sound.LEVELS.values():
            for digital, analog in level.values():
                self.assertTrue(digital <= 737 and analog <= 10)
            # Digital counts in eighths of a dB. No step is more than 5 dB louder.
            loudness = level["Top"][0] / 8 + level["Top"][1]
            self.assertTrue(before == (0, 0) or 0 < loudness - before <= 5)
            before = loudness
        self.assertEqual(rime_sound.EARPIECE, (657, 6))

    def test_calibration_is_never_logged(self):
        self.mixer.refuse.add(self.mixer.dsp("Top", "CAL_R"))
        speakers = self.start()
        self.assertSilent(speakers, "CAL_R could not be set")
        self.assertNotIn("5000", str(self.log.mock_calls) + speakers.report())

    def test_what_keeps_the_speakers_muted(self):
        def no_limit():
            self.mixer.limits["Top Analog PCM Volume"] = 20

        def no_firmware():
            self.phone.missing = ["x.wmfw"]

        def bad_calibration():
            self.phone.data = record(5000) + record(6000, checksum=1)

        def broken():
            self.phone.lines = ["cs35l41 spi0.0: CSPL Error Detected"]

        for change, reason in (
            (no_limit, "does not limit"), (no_firmware, "x.wmfw"), (bad_calibration, "Bottom speaker's factory"),
            (broken, "CSPL Error"),
        ):
            with self.subTest(reason):
                self.setUp()
                change()
                self.assertSilent(self.start(), reason)

    def test_no_audio_processor(self):
        self.phone.online = False
        with self.assertRaises(Stop):
            self.start()
        self.assertEqual(self.mixer.writes, [])

    def test_a_card_that_cannot_be_muted_is_fatal(self):
        self.mixer.refuse.add("Top Digital PCM Volume")
        with self.assertRaises(Stop):
            self.start("off")
        self.assertEqual(self.mixer.values["Bottom Digital PCM Volume"], 0)

    def test_routes(self):
        speakers = self.start("everyday")
        self.assertEqual(self.digital(), [737, 737])
        self.mixer.writes.clear()
        speakers.switch("earpiece")
        self.assertEqual(self.digital(), [657, 0])
        self.assertEqual(self.mixer.values["Top PCM Source"], "ASP")
        self.assertEqual(self.mixer.values["Top Analog PCM Volume"], 6)
        # Nothing changes while it could be heard.
        self.assertEqual(self.mixer.writes[:2], [("Top Digital PCM Volume", 0), ("Bottom Digital PCM Volume", 0)])
        self.phone.state = "running"
        for now in range(6):
            speakers.check(now)
        speakers.switch("speaker")
        self.assertEqual(self.digital(), [737, 737])
        self.assertEqual(self.mixer.values["Top PCM Source"], "DSP")

    def test_a_failed_switch_mutes(self):
        speakers = self.start()
        self.mixer.refuse.add("Top PCM Source")
        speakers.switch("earpiece")
        self.assertSilent(speakers, "switching from speaker to earpiece")
        speakers.switch("speaker")
        self.assertEqual(self.digital(), [0, 0])

    def test_routes_while_off(self):
        speakers = self.start("off")
        speakers.switch("earpiece")
        self.assertEqual(self.digital(), [0, 0])

    def test_healthy_playback(self):
        speakers = self.start()
        for state in ("open", "running", "open", "running"):
            self.phone.state = state
            for now in range(10):
                speakers.check(now)

    def test_what_stops_playback(self):
        def dsp(key, value):
            return lambda: self.mixer.values.update({self.mixer.dsp("Top", key): value})

        def stop_beating():
            self.mixer.beating = False

        for name, change in {
            "HALO_STATE": dsp("HALO_STATE", 1), "CSPL_STATE": dsp("CSPL_STATE", 1), "CSPL_ERRORNO": dsp("CSPL_ERRORNO", 3),
            "CAL_SET_STATUS": dsp("CAL_SET_STATUS", 1), "temperature": dsp("CSPL_TEMPERATURE", 81 << 14),
            "BDLOG_ABNORMAL_MUTE": dsp("BDLOG_ABNORMAL_MUTE", 1), "heartbeat": stop_beating,
            "Digital PCM Volume": lambda: self.mixer.values.update({"Bottom Digital PCM Volume": 700}),
            "Analog PCM Volume": lambda: self.mixer.values.update({"Bottom Analog PCM Volume": 10}),
            "PCM Source": lambda: self.mixer.values.update({"Top PCM Source": "ASP"}),
            "Wake failed": lambda: self.phone.lines.append("cs35l41 spi0.1: Wake failed"),
        }.items():
            with self.subTest(name):
                self.setUp()
                speakers = self.start()
                self.phone.state = "running"
                for now in range(5):
                    speakers.check(now)
                change()
                with self.assertRaisesRegex(Stop, name):
                    for now in range(5, 9):
                        speakers.check(now)

    def test_unreadable_three_times(self):
        speakers = self.start()
        self.phone.state = "running"
        for now in range(4):
            speakers.check(now)
        name = self.mixer.dsp("Top", "CSPL_STATE")
        self.mixer.values[name] = None
        speakers.check(4)
        speakers.check(5)
        self.mixer.values[name] = 0
        speakers.check(6)
        self.mixer.values[name] = None
        speakers.check(7)
        speakers.check(8)
        with self.assertRaisesRegex(Stop, "unreadable"):
            speakers.check(9)


class Turns(unittest.TestCase):
    """The guard's loop, with what wakes it given by hand."""

    def setUp(self):
        self.phone = FakePhone()
        for patch in (mock.patch("rime_sound.log"), mock.patch("rime_sound.os.read"),
                      mock.patch("rime_sound.time.monotonic", lambda: self.phone.now)):
            patch.start()
            self.addCleanup(patch.stop)
        self.phone.log = "log"
        self.speakers = Speakers(self.phone, "quiet")
        self.speakers.start()
        self.guard = object.__new__(rime_sound.Guard)
        self.guard.__dict__.update(phone=self.phone, speakers=self.speakers, server="server", opened="opened", in_use=False)

    def turn(self, *ready, asked=None):
        self.guard.answer = lambda: self.speakers.switch(asked)
        with mock.patch("rime_sound.select.select", return_value=(ready, [], [])) as select:
            self.guard.turn()
        return select.call_args.args[3]

    def test_the_earpiece_ends_with_the_call(self):
        self.assertIsNone(self.turn("server", asked="earpiece"))
        self.phone.state = "running"
        self.turn("opened")
        self.assertEqual(self.turn(), rime_sound.CHECK)
        # The kernel tells of the close before it closes.
        self.turn("opened")
        self.assertEqual(self.speakers.route, "earpiece")
        self.phone.state = "closed"
        self.turn()
        self.assertEqual(self.speakers.route, "speaker")
        self.assertIsNone(self.turn())

    def test_the_next_call_keeps_its_earpiece(self):
        self.phone.state = "running"
        self.turn("opened")
        self.phone.state = "closed"
        self.turn("server", asked="earpiece")
        self.turn("log")
        self.assertEqual(self.speakers.route, "earpiece")


class Calibration(unittest.TestCase):
    def test_good(self):
        found = parse_calibration(record(5000) + record(6000, ambient=31))
        self.assertEqual(found["Bottom"], {"CAL_AMBIENT": 31, "CAL_R": 6000, "CAL_STATUS": 1, "CAL_CHECKSUM": 6001})

    def test_bad(self):
        for bad in (b"", record(5000), record(5000) + record(6000)[:23], record(0) + record(1), record(1 << 24) * 2,
                    record(5000, status=2) * 2, record(5000, checksum=5000) * 2, record(5000, ambient=61) * 2):
            with self.subTest(bad), self.assertRaises(Stop):
                parse_calibration(bad)


class Outside(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.phone = rime_sound.Phone(self.root)

    def put(self, path, text):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def test_card(self):
        self.assertIsNone(self.phone.card())
        self.put("proc/asound/cards", " 0 [Headset        ]: USB-Audio - Headset\n                      A headset\n"
                                      " 1 [aocsndcard     ]: aoc-snd-card - google,aoc-snd-card\n")
        self.assertEqual(self.phone.card(), 1)
        self.put("proc/asound/card1/pcm0p/info", "card: 1\ndevice: 0\nid: EP1 playback (*)\n")
        self.put("proc/asound/card1/pcm5p/info", "card: 1\ndevice: 5\nid: EP6 playback (*)\n")
        self.assertEqual(self.phone.speaker_pcm(1), "5")
        for text, state in ("closed\n", "closed"), ("state: RUNNING\nowner_pid   : 1\n", "running"), ("state: SETUP\n", "open"):
            self.put("proc/asound/card1/pcm5p/sub0/status", text)
            self.assertEqual(self.phone.pcm_state(1, "5"), state)

    def test_audio_processor(self):
        self.assertFalse(self.phone.aoc_online())
        for text, online in ("Services : 0\n", False), ("Services : 73\n", True):
            self.put("sys/bus/platform/devices/181d0000.aoc/services", text)
            self.assertEqual(self.phone.aoc_online(), online)

    def test_missing_firmware(self):
        self.assertEqual(len(self.phone.missing_firmware()), 3)
        for name in ("lynx.wmfw", "lynx-top.bin", "lynx-bottom.bin"):
            self.put(f"lib/firmware/updates/cirrus/cs35l41-dsp1-spk-prot-{name}", "x")
        self.assertEqual(self.phone.missing_firmware(), [])

    def test_publish(self):
        (self.root / "run/rime-sound").mkdir(parents=True)
        with mock.patch("rime_sound.subprocess.run") as run:
            self.phone.publish(1)
        self.assertEqual([call.args[0][2] for call in run.mock_calls], ["--action=remove", "--action=change"])
        self.assertTrue((self.root / "run/rime-sound/ready").exists())

    def test_level(self):
        self.assertEqual(rime_sound.wanted_level(self.phone, "quiet"), "quiet")
        self.put("var/lib/rime-sound/speakers", "everyday\n")
        self.assertEqual(rime_sound.wanted_level(self.phone, "off"), "everyday")
        self.put("var/lib/rime-sound/speakers", "louder\n")
        self.assertEqual(rime_sound.wanted_level(self.phone, "everyday"), "off")

    def test_an_unfinished_start_stays_off(self):
        self.put("var/lib/rime-sound/started", "")
        with self.assertRaisesRegex(Stop, "never finished"):
            rime_sound.run(self.phone, "quiet")

    def test_tone(self):
        file = self.root / "tone.wav"
        rime_sound.tone(file, 0.5, -30, "left", 440)
        with wave.open(str(file)) as sound:
            samples = struct.unpack("<48000h", sound.readframes(24000))
        self.assertEqual(set(samples[1::2]), {0})
        self.assertAlmostEqual(max(samples), 1036, delta=2)
        self.assertEqual((samples[0], abs(samples[-2]) < 5), (0, True))


if __name__ == "__main__":
    unittest.main()
