"""gui-drive.py: install Rime OS through the installer's own window, with a mouse and a keyboard and nothing else.

Every page is read off the screen (OCR), clicked where the words are, and screenshotted: gui-NN-<page>.png. The machine
has Secure Boot on and no network card. Gaming is ticked, encryption is turned off, the MOK password is set.
"""
import argparse
import csv
import difflib
import importlib.util
import io
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("install_drive", os.path.join(HERE, "install-drive.py"))
drv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drv)
iq = drv.iq
W, H = 1280, 800
# Letters the text recognition takes for one another in the installer's fonts ("45G" read as "456").
ALIKE = str.maketrans("GOolI|SB", "60011158")


class Screen:
    def __init__(self, qmp, work):
        self.qmp, self.work, self.n, self.words, self.zoom = qmp, work, 0, [], 2

    def read(self, keep=None):
        ZOOM = self.zoom
        png = os.path.join(self.work, "gui-now.png")
        self.qmp.screendump(png)
        big = os.path.join(self.work, "gui-now-big.png")
        subprocess.run(["magick", png, "-colorspace", "Gray", "-level", "0%,50%", "-negate", "-resize", "%d%%" % (ZOOM * 100), big], check=True)
        out = subprocess.run(["tesseract", big, "-", "--psm", "11", "tsv"], capture_output=True, text=True).stdout
        self.words = [(r["text"], int(r["left"]) // ZOOM, int(r["top"]) // ZOOM, int(r["width"]) // ZOOM, int(r["height"]) // ZOOM)
                      for r in csv.DictReader(io.StringIO(out), delimiter="\t", quoting=csv.QUOTE_NONE)
                      if (r["text"] or "").strip()]
        if keep:
            self.n += 1
            os.replace(png, os.path.join(self.work, "gui-%02d-%s.png" % (self.n, keep)))
        return " ".join(w[0] for w in self.words)

    def wait(self, pattern, timeout, never=None):
        end = time.time() + timeout * iq.SLOW
        while time.time() < end:
            text = self.read()
            if never and re.search(never, text):
                raise RuntimeError("the window says: " + text)
            if re.search(pattern, text):
                time.sleep(1)
                return self.read()
            self.zoom = 5 - self.zoom   # the same still picture is read the same way again: look at another size
            time.sleep(2)
        raise RuntimeError("never saw /%s/; the screen says: %s" % (pattern, self.read(keep="stuck")))

    def find(self, phrase):
        want = phrase.split()
        for zoom in (self.zoom, 5 - self.zoom):
            if zoom != self.zoom:
                self.zoom = zoom
                self.read()
            for same in (self.exact, self.alike):
                for i in range(len(self.words) - len(want) + 1):
                    if all(same(w, self.words[i + k][0]) for k, w in enumerate(want)):
                        _, x, y, w, h = self.words[i]
                        return x + w // 2, y + h // 2
        raise RuntimeError("no /%s/ on the screen: %s" % (phrase, " ".join(w[0] for w in self.words)))

    @staticmethod
    def exact(want, seen):
        return re.fullmatch(want, seen.strip(".,:"))

    @staticmethod
    def alike(want, seen):
        want, seen = (re.sub(r"[^A-Za-z0-9|-]", "", t.replace(",?", "")).translate(ALIKE) for t in (want, seen))
        return seen == want or len(want) > 5 and difflib.SequenceMatcher(None, want, seen).ratio() >= 0.8

    def at(self, x, y):
        self.qmp.cmd("input-send-event", events=[
            {"type": "abs", "data": {"axis": "x", "value": x * 32767 // W}},
            {"type": "abs", "data": {"axis": "y", "value": y * 32767 // H}}])
        time.sleep(0.3)
        for down in (True, False):
            self.qmp.cmd("input-send-event", events=[{"type": "btn", "data": {"down": down, "button": "left"}}])
            time.sleep(0.15)
        # The pointer must not stay on the button: the next page has its own button there, and the text under the
        # pointer is then misread ("Contirue").
        self.qmp.cmd("input-send-event", events=[{"type": "abs", "data": {"axis": "x", "value": 200}},
                                                 {"type": "abs", "data": {"axis": "y", "value": 200}}])
        time.sleep(0.8)

    def click(self, phrase, dx=0):
        x, y = self.find(phrase)
        self.at(x + dx, y)

    def reach(self, pattern, name):
        """The text further down a page that scrolls: turn the mouse wheel over its middle until it is there."""
        for _ in range(8):
            text = self.read()
            if re.search(pattern, text):
                text = self.read(keep=name)
                self.read()
                return " " + text
            self.qmp.cmd("input-send-event", events=[{"type": "abs", "data": {"axis": "x", "value": 16384}},
                                                     {"type": "abs", "data": {"axis": "y", "value": 18000}}])
            for down in (True, False) * 3:
                self.qmp.cmd("input-send-event", events=[{"type": "btn", "data": {"down": down, "button": "wheel-down"}}])
                time.sleep(0.05)
            self.qmp.cmd("input-send-event", events=[{"type": "abs", "data": {"axis": "x", "value": 200}},
                                                     {"type": "abs", "data": {"axis": "y", "value": 200}}])
            time.sleep(0.8)
        raise RuntimeError("no /%s/ further down: %s" % (pattern, text))

    def key(self, *names):
        self.qmp.cmd("send-key", keys=[{"type": "qcode", "data": k} for k in names])
        time.sleep(0.3)


def main():
    ap = argparse.ArgumentParser()
    for o in ("work", "iso", "disk", "password"):
        ap.add_argument("--" + o, required=True)
    ap.add_argument("--timeout", type=int, default=3600)
    ap.add_argument("--start", metavar="VARSTORE", help="start the installed disk to its login screen instead")
    a = ap.parse_args()
    a.mem, a.smp, a.accel, a.no_network = 4096, 4, "kvm", True
    if a.start:
        cmd = iq.qemu_cmd(a, "gui-start", disk=a.disk, firmware="uefi-sb", vars_template=a.start)
        proc, ser, qmp = iq.start(a, "gui-start", cmd)
        s = Screen(qmp, a.work)
        s.n = 90
        try:
            text = s.wait(r"alex|Alex|Username|Enter password", 420)
            s.read(keep="login")
            return iq.report(a, "gui-start", "pass", text=text)
        except RuntimeError as e:
            return iq.report(a, "gui-start", "fail", reason=str(e))
        finally:
            iq.stop(proc, qmp)
    cmd = iq.qemu_cmd(a, "gui", iso=a.iso, media="usb", firmware="uefi-sb")
    cmd += ["-device", "usb-tablet,bus=xhci.0", "-drive", "if=none,id=tgt,format=raw,file=" + a.disk,
            "-device", "virtio-blk-pci,drive=tgt,serial=rimetarget,bootindex=1"]
    proc, ser, qmp = iq.start(a, "gui", cmd)
    s, facts = Screen(qmp, a.work), {"pages": []}

    def page(name, pattern, timeout=60):
        s.wait(pattern, timeout)
        text = s.read(keep=name)
        s.read()
        facts["pages"].append({"page": name, "text": text})
        if re.search(r"(?i)download(?!ed ISO)|connect to the internet", text):
            raise RuntimeError("the %s page speaks of a download: %s" % (name, text))
        return text

    try:
        page("welcome", r"no internet connection", 360)
        s.click("Begin")
        page("keyboard", r"Keyboard and time")
        s.click("Continue")
        # The session restarts itself when the layout changes; either way the next page is the network's.
        page("network", r"Network|Wi-Fi", 120)
        s.click("Continue")
        t = page("disk", r"Select a disk")
        facts["gaming_offered"] = bool(re.search(r"Include gaming", t))
        s.click("Include")
        s.read(keep="disk-gaming")
        s.read()
        s.click("Continue")
        page("mode", r"How should this disk")
        s.click("Use the entire")
        page("account", r"Create your account")
        s.click("Lowercase,?")
        for text in ("alex", a.password, a.password, "rime-lab-gui"):   # the page's own order
            s.key("ctrl", "a")
            drv.type_text(qmp, text)
            s.key("tab")
        s.read(keep="account-filled")
        s.read()
        s.click("Continue")
        page("encrypt", r"Encrypt this disk")
        s.click("Encrypt this disk \\(recommended\\)")
        s.read(keep="encrypt-off")
        s.read()
        s.click("Continue")
        page("secureboot", r"Secure Boot")
        x, y = s.find("One-time")
        s.at(x, y)
        drv.type_text(qmp, "labmok12")
        x, y = s.find("Repeat")
        s.at(x, y)
        drv.type_text(qmp, "labmok12")
        s.read()
        s.click("Enrol and continue")
        t = page("confirm", r"WILL BE ERASED")
        t += s.reach(r"(?i)Type ERASE", "confirm-below")
        facts["confirm_names_gaming"] = "gaming" in t
        x, y = s.find("Type ERASE to confirm")
        s.at(x + 60, y + 34)
        for c in "erase":
            s.key("shift", c)
        s.read(keep="confirm-typed")
        s.read()
        s.click("Erase and install")
        time.sleep(20)
        page("installing", r".")
        t = s.wait(r"(?i)OS is installed|installation failed|did not finish", a.timeout)
        s.read(keep="finished")
        facts["last_page"] = t
        ok = facts["gaming_offered"] and facts["confirm_names_gaming"] and not re.search(r"(?i)failed", t)
        return iq.report(a, "gui", "pass" if ok else "fail", **facts)
    except RuntimeError as e:
        s.read(keep="error")
        return iq.report(a, "gui", "fail", reason=str(e), **facts)
    finally:
        iq.stop(proc, qmp)


if __name__ == "__main__":
    sys.exit(main())
