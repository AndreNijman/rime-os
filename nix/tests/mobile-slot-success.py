#!/usr/bin/env python3
"""rime_slot_success.py on made-up devinfo partitions. usage: mobile-slot-success.py MODULE-DIR"""
import os
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, sys.argv.pop(1))
import rime_slot_success as tool

V319 = frozenset({(3, 19)})


def devinfo(a="020a0000", b="02040000", version=(3, 19)):
    """The slot bytes are a real 7a's on the first start after `fastboot --set-active=b`; the rest is filler."""
    data = bytearray(i * 7 % 251 for i in range(tool.SIZE))
    data[:4] = b"DEVI"
    struct.pack_into("<HH", data, 4, *version)
    data[0x30:0x38] = bytes.fromhex(a + b)
    return bytes(data)


class Mark(unittest.TestCase):
    def setUp(self):
        with tempfile.NamedTemporaryFile(delete=False) as f:
            self.path = f.name
        self.addCleanup(os.unlink, self.path)

    def put(self, data):
        with open(self.path, "wb") as f:
            f.write(data)
        return data

    def get(self):
        with open(self.path, "rb") as f:
            return f.read()

    def refuses(self, data, reason, slot="b", **kwargs):
        self.put(data)
        with self.assertRaisesRegex(tool.Refused, reason):
            tool.mark(slot, self.path, **kwargs)
        self.assertEqual(self.get(), data)

    def test_sets_one_bit(self):
        old = self.put(devinfo())
        self.assertTrue(tool.mark("b", self.path, confirmed=V319))
        new = self.get()
        self.assertEqual([(i, old[i], new[i]) for i in range(tool.SIZE) if old[i] != new[i]], [(0x35, 0x04, 0x06)])
        self.assertFalse(tool.mark("b", self.path, confirmed=V319))
        self.assertEqual(self.get(), new)

    def test_shipped_tool_writes_nothing(self):
        self.assertEqual(tool.CONFIRMED, frozenset())
        self.refuses(devinfo(), "3.19 is not confirmed")

    def test_unknown_versions(self):
        for version in ((3, 15), (3, 18), (3, 20), (4, 19), (3, 2)):
            with self.subTest(version):
                self.refuses(devinfo(version=version), "not confirmed", confirmed=V319)

    def test_not_devinfo(self):
        good = devinfo()
        for data in (b"", good[:-1], good + b"\0", b"DEVX" + good[4:]):
            with self.subTest(len(data)):
                self.refuses(data, "not a devinfo", confirmed=V319)

    def test_slot_that_is_not_starting(self):
        self.refuses(devinfo(b="02000000"), "flags 0x00", confirmed=V319)
        self.refuses(devinfo(b="02050000"), "flags 0x05", confirmed=V319)

    def test_only_a_slot_flag_byte(self):
        old = self.put(devinfo())
        for new in (b"X" + old[1:], old[:0x34] + b"\x03\x06" + old[0x36:]):
            with self.assertRaisesRegex(tool.Refused, "would change"):
                tool.write(self.path, old, new)
        self.assertEqual(self.get(), old)

    def test_changed_underneath(self):
        old = devinfo()
        now = self.put(devinfo(b="01040000"))
        with self.assertRaisesRegex(tool.Refused, "changed while"):
            tool.write(self.path, old, tool.plan(old, "b", V319))
        self.assertEqual(self.get(), now)


class Slot(unittest.TestCase):
    def test_slot(self):
        line = 'androidboot.slot_suffix = "{}"\n'
        self.assertEqual(tool.started_slot("x = 1\n" + line.format("_b")), "b")
        self.assertIsNone(tool.started_slot("x = 1\n"))
        for text in (line.format("_c"), line.format(""), line.format("_a") + line.format("_b")):
            with self.assertRaises(tool.Refused):
                tool.started_slot(text)


if __name__ == "__main__":
    unittest.main()
