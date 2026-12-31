#!/usr/bin/env python3
"""window-drive.py CASE: go through the installer's window as a person would, with a real mouse or only the keyboard.

What to press is never read off the picture: window-watch.py, inside the window, says which page it is, where each
control is and what has the focus. Every step is checked by what the window says after it. Pictures are kept for people.

  gaming    whole disk, gaming, not encrypted, by mouse, to the end
  enc       whole disk, encrypted, by keyboard alone, to the recovery key
  part      beside Windows, by mouse: the disk without an EFI partition for Rime, then the install; Windows unchanged
  CASE start  the disk that case installed, to its login screen

  choices   beside Windows, by keyboard and mouse: nothing is chosen by itself and what Windows needs cannot be
"""
import base64
import hashlib
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
PASSWORD, MOKPW, DISKPW = "labpass7", "labmok12", "rimelab42x"


class Problem(RuntimeError):
    pass


class Window:
    """backend: at(x, y), wheel(x, y), key(*names), type(text), picture(path), slow, alive()"""

    def __init__(self, backend, out):
        self.b, self.out, self.n, self.log = backend, out, 0, []
        self.state, self.count, self.lock, self.other = None, 0, threading.Lock(), "nothing was reported"

    def feed(self, line):
        try:
            state = json.loads(line)
        except ValueError:
            return
        if "page" not in state:
            self.other = state
            return
        with self.lock:
            self.state, self.count, self.b.size = state, self.count + 1, state["size"]

    def now(self):
        with self.lock:
            return self.state

    def until(self, what, test, timeout=20):
        """The first state, reported after this call, for which test(state) holds. Never one from before the input."""
        seen = self.count + 1
        for _ in range(int(timeout * self.b.slow * 20)):   # counted, so that a paused test machine does not time out
            if self.count > seen and not self.state["moving"] and test(self.state):
                return self.state
            if not self.b.alive():
                raise Problem("the machine ended while waiting for " + what)
            time.sleep(0.05)
        raise Problem("%s did not happen; the window shows %s" % (what, self.brief()))

    def brief(self):
        s = self.now()
        return str(self.other) if s is None else json.dumps({"page": s["page"], "items": [{k: v for k, v in i.items() if k not in ("x", "y")} for i in s["items"]]})

    def page(self, name, timeout=20, shot=None):
        s = self.until("page " + name, lambda s: s["page"] == name, timeout)
        self.shot(shot or name)
        self.log.append({"page": name, "text": self.text()})
        return s

    def text(self):
        return " ".join(i["text"] for i in self.now()["items"] if i.get("text"))

    def shot(self, name):
        self.n += 1
        time.sleep(0.4)
        self.b.picture(os.path.join(self.out, "w%02d-%s.png" % (self.n, name)))

    def item(self, want, kinds=("button", "check", "entry", "password", "dropdown")):
        """By the installer's own name for it, else by its whole text, else by how the text begins. One and only one."""
        have = [i for i in self.now()["items"] if i["kind"] in kinds]
        for test in (lambda i: i["name"] == want, lambda i: i.get("text") == want, lambda i: i.get("text", "").startswith(want + " ")):
            hits = [i for i in have if test(i)]
            if len(hits) == 1:
                return hits[0]
            if hits:
                raise Problem("%d controls are %r: %s" % (len(hits), want, self.brief()))
        raise Problem("no control %r: %s" % (want, self.brief()))

    def reach(self, want):
        """The control where a click lands on it, turning the wheel when it is further down."""
        for _ in range(25):
            i = self.item(want)
            if i["hit"]:
                return i
            self.b.wheel(self.now()["size"][0] // 2, self.now()["size"][1] // 2)
            self.until("scrolling", lambda s: True)
        raise Problem("%r cannot be reached with the mouse: %s" % (want, self.brief()))


class Mouse(Window):
    def focus(self, want):
        i = self.reach(want)
        self.b.at(i["x"], i["y"])
        self.until("the focus on %r" % want, lambda s: self.item(want)["focus"])

    def press(self, want):
        i = self.reach(want)
        if not i["on"]:
            raise Problem("%r is off: %s" % (want, self.brief()))
        self.b.at(i["x"], i["y"])


class Keys(Window):
    def focus(self, want):
        for _ in range(40):
            if self.item(want)["focus"]:
                return
            self.b.key("tab")
            self.until("the next control", lambda s: True)
        raise Problem("Tab does not reach %r: %s" % (want, self.brief()))

    def press(self, want):
        if not self.item(want)["on"]:
            raise Problem("%r is off: %s" % (want, self.brief()))
        self.focus(want)
        self.b.key("spc")


def fill(w, field, text):
    w.focus(field)
    w.b.key("ctrl", "a")
    w.b.type(text)
    w.until("%s holding what was typed" % field, lambda s: (lambda i: i.get("length") == len(text) if i["kind"] == "password"
                                                            else i["text"] == text)(w.item(field)))


def choose(w, row):
    w.press(row)
    w.until("%s chosen" % row, lambda s: w.item(row, ("check",))["chosen"])


def chosen(w):
    return [i["text"] for i in w.now()["items"] if i["kind"] == "check" and i["chosen"] and i["text"].startswith("/dev/")]


def nothing_chosen(w):
    if chosen(w) or w.item("Continue")["on"]:
        raise Problem("something is chosen without the user: %s" % w.brief())


def to_disks(w):
    w.page("welcome", 400)
    if "no internet connection" not in w.text():
        raise Problem("the welcome page does not say that no internet is used")
    w.press("Begin")
    w.page("keyboard")
    w.press("Continue")
    w.page("wifi", 120)
    w.press("Continue")
    w.page("disk")
    nothing_chosen(w)


def account(w, host):
    w.page("account")
    w.press("Continue")
    w.until("the refusal of an empty name", lambda s: "Username must" in w.text())
    w.shot("account-empty")
    for field, text in (("e_user", "alex"), ("e_pw1", PASSWORD), ("e_pw2", PASSWORD), ("e_host", host)):
        fill(w, field, text)
    w.shot("account-filled")
    w.press("Continue")


def enrol(w):
    w.page("secureboot")
    fill(w, "e_mok1", MOKPW)
    fill(w, "e_mok2", MOKPW)
    w.shot("secureboot-filled")
    w.press("Enrol and continue")


def confirm(w, target, expect):
    w.page("confirm")
    text = w.text()
    for phrase in (target + " WILL BE ERASED",) + expect:
        if phrase not in text:
            raise Problem("the confirm page does not say %r: %s" % (phrase, text))
    if w.item("Erase and install")["on"]:
        raise Problem("the install can be started before ERASE is typed")
    fill(w, "e_erase", "ERASE")
    w.shot("confirm-typed")
    w.press("Erase and install")


def finish(w, facts, timeout=3600):
    w.page("run", 60)
    w.page("done", timeout)
    facts["last_page"] = w.text()
    if "Rime OS is installed." not in facts["last_page"]:
        raise Problem("the install did not finish: " + facts["last_page"])


def case_gaming(w, facts):
    to_disks(w)
    choose(w, "/dev/vda")
    w.press("cb_gaming")
    w.until("gaming ticked", lambda s: w.item("cb_gaming")["chosen"])
    w.shot("disk-chosen")
    w.press("Continue")
    w.page("mode")
    w.press("Use the entire disk")
    account(w, "rime-lab-gui")
    w.page("encrypt")
    if not w.item("cb_encrypt")["chosen"]:
        raise Problem("encryption is not on by default")
    w.press("cb_encrypt")
    w.until("encryption off", lambda s: not w.item("cb_encrypt")["chosen"])
    w.shot("encrypt-off")
    w.press("Continue")
    enrol(w)
    confirm(w, "EVERYTHING ON /dev/vda", ("gaming (Steam)", "NOT ENCRYPTED"))
    finish(w, facts)
    restarts(w, facts, lambda: w.press("Reboot now"))


def save_key(w, facts):
    """The person asks for a copy on the small stick, and the page names the file. main() reads it from the stick."""
    facts["key_sha256"] = w.now().get("key_sha256")
    drop = lambda: next(i for i in w.now()["items"] if i["kind"] == "dropdown")
    facts["sticks"] = [drop()["text"]]
    for _ in range(3):
        if re.search(r"\(([^,]+), /dev/", drop()["text"]).group(1).strip() == "64M":
            break
        w.focus(drop()["text"])
        for name in ("spc", "down", "ret"):
            w.b.key(name)
            time.sleep(1)
        w.until("the page again", lambda s: True)
        facts["sticks"].append(drop()["text"])
    else:
        raise Problem("the small stick cannot be chosen: %s" % facts["sticks"])
    w.press("Save the key")
    w.until("the copy to be named", lambda s: re.search(r"(Saved as|Not saved)", w.text()), 60)
    facts["saved"] = re.search(r"(Saved as|Not saved).{0,120}", w.text()).group(0)
    w.shot("key-saved")
    if not re.match(r"Saved as rime-recovery-key-rime-lab-enc\.txt on /dev/sd[a-z]", facts["saved"]):
        raise Problem("the copy was not saved: " + facts["saved"])


def case_enc(w, facts):
    to_disks(w)
    choose(w, "/dev/vda")
    w.shot("disk-chosen")
    w.press("Continue")
    w.page("mode")
    w.press("Use the entire disk")
    account(w, "rime-lab-enc")
    w.page("encrypt")
    w.press("Continue")
    w.until("the refusal of no passphrase", lambda s: "Choose a passphrase" in w.text())
    w.shot("encrypt-empty")
    fill(w, "e_luks1", DISKPW)
    fill(w, "e_luks2", DISKPW)
    w.shot("encrypt-filled")
    w.press("Continue")
    enrol(w)
    confirm(w, "EVERYTHING ON /dev/vda", ("ENCRYPTED — a passphrase",))
    finish(w, facts)
    if "WRITE THIS DOWN" not in facts["last_page"]:
        raise Problem("no recovery key is shown")
    save_key(w, facts)
    for name in ("pgdn",) * 6:
        w.b.key(name)
    w.shot("done-below")


REFUSED = (("/dev/vda1", "an EFI partition"), ("/dev/vda2", "reserved by Windows"), ("/dev/vda3", "too small"))


def to_partitions(w, facts):
    to_disks(w)
    choose(w, "/dev/vdb")
    w.shot("disk-b-chosen")
    w.press("Continue")
    w.page("mode")
    w.press("Install into one partition")
    w.page("part", shot="part-no-efi")
    if "Rime OS needs an EFI partition of its own here." not in w.text():
        raise Problem("the disk with only Windows' EFI partition is not refused")
    w.press("Back")
    w.page("mode")
    w.press("Back")
    w.page("disk")
    nothing_chosen(w)
    choose(w, "/dev/vda")
    w.press("Continue")
    w.page("mode")
    w.press("Install into one partition")
    w.page("part")
    nothing_chosen(w)
    for dev, why in REFUSED:
        i = w.item(dev)
        if i["on"] or why not in i["text"]:
            raise Problem("%s can be chosen or does not say %r: %s" % (dev, why, i))
    facts["partitions"] = [[i["text"], i["on"]] for i in w.now()["items"] if i["kind"] == "check"]


def case_part(w, facts):
    to_partitions(w, facts)
    choose(w, "/dev/vda5")
    w.shot("part-chosen")
    w.press("Continue")
    account(w, "rime-lab-part")
    enrol(w)
    confirm(w, "/dev/vda5", ("KEPT", "SHARED", "NOT ENCRYPTED"))
    finish(w, facts)


def case_choices(w, facts):
    to_partitions(w, facts)
    for dev, _ in REFUSED:   # a click on a row that is off
        i = w.item(dev)
        w.b.at(i["x"], i["y"])
        w.until("a look after the click", lambda s: True)
        nothing_chosen(w)
    i = w.item("Continue")
    w.b.at(i["x"], i["y"])
    w.until("still the partition page", lambda s: s["page"] == "part")
    stops = []
    for _ in range(12):   # the focus alone chooses nothing, wherever it goes
        w.b.key("tab")
        w.until("the next control", lambda s: True)
        nothing_chosen(w)
        stops += [i.get("text") or i["name"] for i in w.now()["items"] if i.get("focus")]
    facts["focus_went_to"] = stops
    if not any(s.startswith("/dev/vda5") for s in stops):
        raise Problem("Tab went to the wrong rows: %s" % stops)
    w.shot("part-after-tab")
    k = Keys(w.b, w.out)
    k.__dict__ = w.__dict__
    choose(k, "/dev/vda5")
    w.shot("part-chosen-by-key")


def case_small(w, facts):
    """The Secure Boot page, the one with the most text, on the smallest screen: all of it can be read and used."""
    to_disks(w)
    choose(w, "/dev/vda")
    w.press("Continue")
    w.page("mode")
    w.press("Use the entire disk")
    account(w, "rime-lab-small")
    w.page("encrypt")
    w.press("cb_encrypt")
    w.until("encryption off", lambda s: not w.item("cb_encrypt")["chosen"])
    w.press("Continue")
    s = w.page("secureboot")
    facts["size"], facts["reach_at_once"] = s["size"], {i["name"] or i.get("text"): i["hit"] for i in s["items"] if i["kind"] != "text"}
    if "after about five minutes" not in w.text():
        raise Problem("the page does not say how long the blue screen stays")
    for want in ("e_mok1", "e_mok2", "Enrol and continue"):
        w.reach(want)
    for _ in range(4):
        w.b.wheel(s["size"][0] // 2, s["size"][1] // 2)
    w.shot("secureboot-below")
    out = [i for i in w.now()["items"] if i["kind"] == "text" and (i["cut"] or i["left"] < 0 or i["right"] > s["size"][0])]
    if out:
        raise Problem("text is wider than the window: %s" % out)


def screen_text(w, name, *phrases):
    """What the text screen holds after the window was killed: read by the machine itself (/dev/vcs1), and a picture."""
    for _ in range(int(3600 * w.b.slow)):
        m = re.search("LAB-SCREEN-%s\\r?\\n(.*?)LAB-SCREEN-END" % name, w.b.ser.text(), re.S)
        if m:
            break
        if not w.b.alive():
            raise Problem("the machine ended before the message " + name)
        time.sleep(1)
    else:
        raise Problem("no message " + name)
    w.shot("message-" + name)
    text = " ".join(m.group(1).split())
    for p in phrases:
        if p not in text:
            raise Problem("the message %s does not say %r: %s" % (name, p, text))
    return text


def restarts(w, facts, key):
    """The machine must go down by itself, and soon: nothing of the installer may hold it."""
    t = time.time()
    key()
    while w.b.alive() and time.time() - t < 60 * w.b.slow:
        time.sleep(0.2)
    facts["seconds_to_restart"] = round(time.time() - t, 1)
    if w.b.alive():
        w.shot("not-restarting")
        raise Problem("the machine did not restart")
    if facts["seconds_to_restart"] > 60:
        raise Problem("the restart was held up: %s s" % facts["seconds_to_restart"])


def whole_disk(w, facts, host):
    to_disks(w)
    choose(w, "/dev/vda")
    w.press("Continue")
    w.page("mode")
    w.press("Use the entire disk")
    account(w, host)
    w.page("encrypt")
    fill(w, "e_luks1", DISKPW)
    fill(w, "e_luks2", DISKPW)
    w.press("Continue")
    enrol(w)
    confirm(w, "EVERYTHING ON /dev/vda", ("ENCRYPTED — a passphrase",))


CRASH = r"""S=/run/rime-installer; exec >/dev/ttyS0 2>&1
screen() { sleep 8; echo "LAB-SCREEN-$1"; tr -d "\0" </dev/vcs1 | sed "s/  \+/\n/g" | sed "/^ *$/d"; echo LAB-SCREEN-END
  systemctl show rime-installer rime-installer-ended -p Id -p ActiveState -p Result -p NRestarts --no-pager; ls -l $S; }
until [ -e $S/writing ]; do sleep 0.5; done; sleep 15
echo LAB-KILL-DURING; systemctl kill -s KILL rime-installer.service; screen during
until grep -qx status=ok $S/result; do sleep 1; done; sleep 20
K=$(mktemp -p /dev/shm); sed -n "s/^recovery_key=//p" $S/result >$K
mkdir -p /mnt; HITS=$(grep -rlFf $K /var /tmp /root /etc /home /run 2>/dev/null | grep -vx $S/result; grep -lFf $K /proc/[0-9]*/cmdline 2>/dev/null)
eval "$(sed -n "/^write_report() {/,/^}/p" /usr/bin/rime-installer-launch)"; LOG=/var/log/rime-installer-launch.log start_failures=0 relaunches=0
write_report 1 >/dev/shm/report; REPORT=$(wc -l </dev/shm/report)/$(grep -cFf $K /dev/shm/report)
sync; DISK=$(for p in $(lsblk -lnpo NAME,FSTYPE /dev/vda | awk "\$2 == \"vfat\" {print \$1}"); do echo $p:$(tr "\\0" "\\n" <$p | grep -cFf $K); done | tr "\n" " ")
STICK=$(blkid -L RIMEEFI); mount -o ro $STICK /mnt && COPY=$(cd /mnt && ls -l >&2; grep -rlFf $K . | tr "\n" " "); umount /mnt
echo "LAB-KEY length $(($(wc -c <$K) - 1)), record $(stat -c "%a %U" $S/result) on $(findmnt -no FSTYPE -T $S/result); also in: $HITS; \
report lines/hits $REPORT; disk EFI hits: $DISK; stick $STICK: $COPY; journal lines: $(journalctl -b --no-pager | grep -cFf $K) end"
rm $K; echo LAB-KILL-AFTER; systemctl kill -s KILL rime-installer.service; screen after
until pgrep -f "^python3 /usr/bin/rime-installer-gui" >/dev/null; do sleep 1; done; sleep 90
echo "LAB-LIMIT $(for p in $(pgrep -f "^python3 /usr/bin/rime-installer-gui"); do awk '/^Max core file size/ {print $5 "/" $6}' /proc/$p/limits; done | sort -u | tr "\n" " ")end"
pkill -SEGV -f "^python3 /usr/bin/rime-installer-gui"; sleep 10
echo "LAB-DUMPS $(find /var/lib/systemd/coredump /root /tmp /run /var/tmp -xdev -type f \( -name "core*" -o -path "*/coredump/*" \) 2>/dev/null | wc -l) end"
systemctl kill -s KILL rime-installer.service; screen again
"""


def case_crash(w, facts):
    """The installer is killed 15 s into the install and once more after it finished: no window opens by itself, the
    message says what is on the disk, Enter opens the window, a second install over the half one works, the last page
    comes back with the same recovery key, r restarts."""
    whole_disk(w, facts, "rime-lab-crash")
    seen = w.count
    facts["during"] = screen_text(w, "during", "The installation did not finish.", "/dev/vda is not usable yet", "Press Enter to open the installer and start again")
    seen = w.count
    time.sleep(5 * w.b.slow)
    if w.count > seen + 1:
        raise Problem("the window came back by itself during an install")
    w.b.key("ret")
    whole_disk(w, facts, "rime-lab-crash")
    finish(w, facts)
    facts["after"] = screen_text(w, "after", "Rime OS is installed. Do not install it again.", "type r and press Enter")
    key, text = w.now().get("key_sha256"), w.text()
    m = re.search(r"LAB-KEY length (\d+), record (\S+ \S+) on (\S+); also in: (.*?); report lines/hits (\d+)/(\d+); disk EFI hits: (.*?); "
                  r"stick (\S*): (.*?); journal lines: (\d+) end", w.b.ser.text(), re.S)
    facts["key"] = m.groups() if m else None
    efi = re.findall(r"(\S+):(\d+)", m.group(7)) if m else []
    if (not key or not m or int(m.group(1)) < 60 or m.group(2, 3) != ("600 root", "tmpfs") or m.group(4).strip() or int(m.group(5)) < 10
            or m.group(6) != "0" or not efi or any(n != "0" for _, n in efi) or m.group(10) != "0"):
        raise Problem("the recovery key is not kept as it should be: %s" % (facts["key"],))
    # Nobody asked for a copy, so there is none on the stick the machine started from, which can be written here. Told at
    # the end: the rest of this case is worth seeing either way.
    late = []
    if m.group(9).split():
        late.append("the key is on the stick and nobody asked for it: " + m.group(9))
    if "is not stored anywhere else" not in " ".join(text.split()):
        late.append("the page does not say that the key is stored nowhere else")
    seen = w.count
    w.b.key("ret")
    w.until("a new window", lambda s: w.count > seen + 3, 100)
    w.page("done", 100, shot="done-again")
    if w.now().get("key_sha256") != key or "WRITE THIS DOWN" not in w.text() or "Rime OS is installed." not in w.text():
        raise Problem("the last page does not come back with the same key: " + w.text())
    facts["again"] = screen_text(w, "again", "Rime OS is installed. Do not install it again.")
    out = w.b.ser.text()
    facts["core_limit"], facts["dumps"] = re.findall(r"LAB-LIMIT (.*?)end", out)[-1:], re.findall(r"LAB-DUMPS (\d+) end", out)[-1:]
    if facts["core_limit"] != ["0/0 "] or facts["dumps"] != ["0"]:
        late.append("a crash dump is possible: limits %s, files %s" % (facts["core_limit"], facts["dumps"]))
    w.b.key("r")
    restarts(w, facts, lambda: w.b.key("ret"))
    if late:
        raise Problem("; ".join(late))


CASES = {"crash": (Mouse, case_crash), "small": (Mouse, case_small), "gaming": (Mouse, case_gaming), "enc": (Keys, case_enc), "part": (Mouse, case_part), "choices": (Mouse, case_choices)}


# ── the VM ──────────────────────────────────────────────────────────────────
class Machine:
    def __init__(self, qmp, proc, slow, drv):
        self.qmp, self.proc, self.slow, self.drv, self.size, self.ser = qmp, proc, slow, drv, (1280, 800), drv.ser

    def alive(self):
        return self.proc.poll() is None

    def send(self, *events):
        r = self.qmp.cmd("input-send-event", events=list(events))
        if "error" in r:
            raise Problem("the machine took no input: %s" % r)

    def move(self, x, y):
        self.send({"type": "abs", "data": {"axis": "x", "value": x * 32767 // self.size[0]}},
                  {"type": "abs", "data": {"axis": "y", "value": y * 32767 // self.size[1]}})
        time.sleep(0.2)

    def at(self, x, y):
        self.move(x, y)
        for down in (True, False):
            self.send({"type": "btn", "data": {"down": down, "button": "left"}})
            time.sleep(0.1)

    def wheel(self, x, y):
        self.move(x, y)
        for down in (True, False):
            self.send({"type": "btn", "data": {"down": down, "button": "wheel-down"}})

    def key(self, *names):
        self.qmp.cmd("send-key", keys=[{"type": "qcode", "data": n} for n in names])
        time.sleep(0.15)

    def type(self, text):
        self.drv.type_text(self.qmp, text)

    def picture(self, path):
        self.qmp.screendump(path)


def sh(cmd):
    return subprocess.run(["bash", "-euc", cmd], check=True, stdout=subprocess.PIPE, text=True).stdout


def digest(path, start=0, size=None):
    h, left = hashlib.sha256(), size
    with open(path, "rb") as f:
        f.seek(start)
        while left is None or left > 0:
            b = f.read(1 << 22 if left is None else min(1 << 22, left))
            if not b:
                break
            h.update(b)
            left = None if left is None else left - len(b)
    return h.hexdigest()


def windows(path):
    """Windows' three partitions, by content."""
    out = []
    for n in (1, 2, 3):
        t = sh("sgdisk -i %d %s" % (n, path))
        first, last = (int(re.search(k + r" sector: (\d+)", t).group(1)) for k in ("First", "Last"))
        out.append(digest(path, first * 512, (last - first + 1) * 512))
    return out


def pixels(png, area=None):
    crop = ["-crop", area, "+repage"] if area else ["-resize", "160x100!"]
    return subprocess.run(["magick", png, "-alpha", "off", "-colorspace", "sRGB"] + crop + ["-depth", "8", "rgb:-"],
                          check=True, stdout=subprocess.PIPE).stdout


def apart(a, b):
    """The mean difference of two pictures of one size, 0 to 255."""
    return sum(abs(x - y) for x, y in zip(a, b)) / max(1, len(a)) if len(a) == len(b) else 255


def is_login(png, mark):
    """Rime's mark where the login screen has it, against an accepted picture of that screen (login-mark.png)."""
    return apart(pixels(png, "240x60+520+375"), pixels(mark, "240x60+0+0")) < 4


def first_start(case, work, drv):
    """The disk the window installed, started untouched to its login screen. Only the disk's passphrase is typed, when the
    screen shows something, is not the login screen and stands still. No text is read."""
    if not os.path.exists(work + "/installed"):
        sys.exit("%s holds no finished install: nothing to start" % work)
    iq, name, mark = drv.iq, "start-" + case, os.path.join(HERE, "round/login-mark.png")
    a = types.SimpleNamespace(work=work, mem=4096, smp=4, accel="kvm", no_network=True)
    proc, ser, qmp = iq.start(a, name, iq.qemu_cmd(a, name, disk=work + "/disk.raw", firmware="uefi-sb",
                                                   vars_template=os.environ["RIME_OVMF"] + "/vars-mok.fd"))
    # The comparison must refuse a flat area of the mark's own brightness, and the mark upside down.
    good = pixels(mark, "240x60+0+0")
    mean = [sum(good[i::3]) // (len(good) // 3) for i in range(3)]
    wrong = {"flat": round(apart(good, bytes(mean) * (len(good) // 3))), "upside_down": round(apart(good, good[::-1]))}
    prompts = []
    t0, typed, still, last, png = time.time(), 0, 0, b"", work + "/w90-now.png"
    try:
        while time.time() - t0 < 300 * iq.SLOW and proc.poll() is None:
            time.sleep(5)
            qmp.screendump(png)
            if is_login(png, mark):
                time.sleep(20)   # it must stay
                qmp.screendump(work + "/w99-login.png")
                if is_login(work + "/w99-login.png", mark):
                    ok = min(list(wrong.values()) + prompts) >= 12   # far from the limit of 4, or it proves nothing
                    return iq.report(a, name, "pass" if ok else "fail", wrong_screens=wrong, prompts=prompts, seconds=round(time.time() - t0), passphrase_typed=typed)
            now = pixels(png)
            still = still + 1 if max(now) > 60 and apart(now, last) < 0.5 else 0
            last = now
            if case in ("enc", "crash") and still >= 3 and typed < 5:
                typed, still = typed + 1, 0
                prompts.append(round(apart(pixels(png, "240x60+520+375"), good)))
                os.replace(png, work + "/w9%d-disk-passphrase.png" % typed)
                drv.type_text(qmp, DISKPW + "\n")
        return iq.report(a, name, "fail", reason="no login screen", passphrase_typed=typed, qemu_exit=proc.poll())
    finally:
        iq.stop(proc, qmp)


def main():
    case, root = sys.argv[1], os.environ["LABROOT"]
    spec = importlib.util.spec_from_file_location("drv", os.path.join(HERE, "install-drive.py"))
    drv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(drv)
    iq = drv.iq
    work = os.path.join(os.environ["LAB"], "run-" + case)
    if sys.argv[2:] == ["start"]:
        return first_start(case, work, drv)
    subprocess.run(["rm", "-rf", work], check=True)
    os.makedirs(work)
    beside = case in ("part", "choices")
    if beside:
        sh('''source <(sed -n '/^windows_disk()/,/^}/p' %s/offline.sh); cd %s; windows_disk "$PWD/disk.raw"
              cp --reflink=auto disk.raw b.raw; truncate -s 45G b.raw; sgdisk -e -d 4 -d 5 b.raw >/dev/null
              sgdisk -n 4:0:0 -t 4:8304 b.raw >/dev/null; sgdisk -G b.raw >/dev/null''' % (HERE, work))
    else:
        sh("truncate -s 24G %s/disk.raw" % work)
    disks = [os.path.join(work, d) for d in (("disk.raw", "b.raw") if beside else ("disk.raw",))]
    before, win = [digest(d) for d in disks] if beside else None, windows(disks[0]) if beside else None

    b64 = lambda t: base64.b64encode(t.encode()).decode()
    with open(os.path.join(HERE, "window-watch.py")) as f:
        watch = f.read()
    dropin = ("[Service]\nEnvironment=PYTHONPATH=/run/lab RIME_LAB_WATCH=/dev/virtio-ports/lab.window\n"
              "ExecStartPre=/bin/sh -c 'mkdir -p /run/lab; echo %s | base64 -d > /run/lab/sitecustomize.py'\n" % b64(watch))
    new = []
    if os.environ.get("LAB_REHEARSE"):   # a newer window and engine than the ISO's: a rehearsal of this script, no result
        dropin += "TimeoutStartSec=infinity\n"   # the files come in slowly on some runners, past the 45 s a start may take
        for name, to in (("gui", "rime-installer-gui"), ("engine", "rime-install")):
            new += ["-fw_cfg", "name=opt/lab/%s,file=%s/new-%s" % (name, root, name)]
            dropin += ("ExecStartPre=/bin/sh -c 'echo LAB-HAND-IN $(cat /proc/uptime) > /dev/ttyS0; modprobe qemu_fw_cfg; cat /sys/firmware/qemu_fw_cfg/by_name/opt/lab/%s/raw "
                       "> /run/lab/%s && install -m 755 /run/lab/%s /usr/bin/%s; echo LAB-HAND-IN-DONE $(cat /proc/uptime) > /dev/ttyS0'\n" % (name, name, name, to))
    cred = os.path.join(work, "watch.cred")
    with open(cred, "w") as f:
        f.write("io.systemd.credential.binary:systemd.unit-dropin.rime-installer.service=" + b64(dropin))
    creds = [cred]
    if case == "crash":
        unit = ("[Unit]\nDefaultDependencies=no\nAfter=local-fs.target\n[Service]\nType=exec\n"
                "ExecStart=/bin/bash -c 'echo %s | base64 -d | bash'\n" % b64(CRASH))
        for k, t in (("systemd.extra-unit.labcrash.service", unit), ("systemd.unit-dropin.multi-user.target", "[Unit]\nWants=labcrash.service\n")):
            creds.append(os.path.join(work, k + ".cred"))
            with open(creds[-1], "w") as f:
                f.write("io.systemd.credential.binary:%s=%s" % (k, b64(t)))
    a = types.SimpleNamespace(work=work, iso=os.environ["ISO"], mem=4096, smp=4, accel="kvm", no_network=True)
    cmd = iq.qemu_cmd(a, case, iso=a.iso, media="usb", firmware="uefi-sb") + [
        "-device", "usb-tablet,bus=xhci.0", "-device", "virtio-serial-pci",
        "-chardev", "socket,id=win,path=%s/window.sock,server=on,wait=off" % work,
        "-device", "virtserialport,chardev=win,name=lab.window"] + new
    for c in creds:
        cmd += ["-smbios", "type=11,path=" + c]
    if case in ("crash", "gaming"):   # these end with a restart, which ends the machine
        cmd.append("-no-reboot")
    if case == "crash":   # a stick that can be written, as a real one: into a temporary file, never into the ISO
        cmd = [c.replace("id=stick,format=raw,readonly=on", "id=stick,format=raw,snapshot=on") for c in cmd]
    keys = os.path.join(work, "keys.raw")
    if case == "enc":   # the person's own stick, for the copy of the recovery key
        sh("truncate -s 64M %s; mformat -i %s -v KEYS ::" % (keys, keys))
        cmd += ["-drive", "if=none,id=keys,format=raw,file=" + keys, "-device", "usb-storage,bus=xhci.0,drive=keys,removable=on"]
    if case == "small":
        cmd = [c.replace("yres=800", "yres=720") for c in cmd]
    for i, d in enumerate(disks):
        cmd += ["-drive", "if=none,id=t%d,format=raw,file=%s" % (i, d), "-device", "virtio-blk-pci,drive=t%d,serial=lab%d" % (i, i)]
    proc, ser, qmp = iq.start(a, case, cmd)
    kind, steps = CASES[case]
    drv.ser = ser
    w, facts, ok, t0 = kind(Machine(qmp, proc, iq.SLOW, drv), work), {}, False, time.time()

    def listen():
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(work + "/window.sock")
        with open(work + "/window.jsonl", "wb") as keep:
            for line in s.makefile("rb"):
                if line.strip():
                    keep.write(line)
                    keep.flush()
                    w.feed(line)
    threading.Thread(target=listen, daemon=True).start()
    try:
        w.until("the window to report", lambda s: True, 100)
        steps(w, facts)
        ok = True
    except (Problem, RuntimeError, OSError) as e:
        facts["reason"] = str(e)
        try:
            w.shot("problem")
        except (Problem, RuntimeError, OSError):
            pass
    finally:
        facts["window_seconds"] = round(time.time() - t0)
        iq.stop(proc, qmp)
    if case == "enc" and ok:
        files = subprocess.run(["mdir", "-b", "-i", keys, "::"], stdout=subprocess.PIPE, text=True).stdout.split()
        copy = subprocess.run(["mcopy", "-n", "-i", keys, "::/rime-recovery-key-rime-lab-enc.txt", "-"], stdout=subprocess.PIPE, text=True).stdout
        found = re.findall(r"^    ([a-z]{8}(?:-[a-z]{8}){7})$", copy, re.M)
        facts["copy"] = {"files": files, "same_key": [hashlib.sha256(k.encode()).hexdigest() for k in found] == [facts["key_sha256"]],
                         "says_who_can_read_it": "Anyone who has this stick can read the key" in copy}
        if len(files) != 1 or not facts["copy"]["same_key"] or not facts["copy"]["says_who_can_read_it"]:
            ok, facts["reason"] = False, "the saved copy is not right: %s" % facts["copy"]
    if beside:
        facts["windows_unchanged"] = windows(disks[0]) == win
        after = [digest(d) for d in disks]
        facts["sha256"] = {"before": before, "after": after}
        ok = ok and facts["windows_unchanged"] and after[1] == before[1] and (case == "part" or after == before)
    if ok and case not in ("choices", "small"):
        c = subprocess.run(["bash", root + "/syscheck.sh", disks[0], "plain-gaming" if case == "gaming" else "plain"],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        facts["installed_system"], ok = c.stdout, c.returncode == 0
        if ok:
            open(work + "/installed", "w").close()
    for d in disks[1:]:
        os.unlink(d)
    return iq.report(a, case, "pass" if ok else "fail", pages=w.log, **facts)


if __name__ == "__main__":
    sys.exit(main())
