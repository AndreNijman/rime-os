#!/usr/bin/env python3
"""mok-drive.py: the first start of an installed disk on a machine that has never seen the Rime key. The varstore is
the installer's own (Microsoft's keys, plus the request the installer queued); nothing is enrolled by the lab.

shim must stop at MokManager; the driver then does what the installer told the user to do, with the password given to
the installer, and MokManager resets the machine. A screenshot of every screen is kept. The varstore this run leaves
(<work>/<name>.vars.fd) is what the next start uses.
"""
import argparse
import importlib.util
import os
import json
import re
import socket
import subprocess
import sys
import threading
import time
import types

spec = importlib.util.spec_from_file_location("drv", os.path.join(os.path.dirname(os.path.abspath(__file__)), "install-drive.py"))
drv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drv)
iq = drv.iq
BAD = r"bad shim\s+signature"   # the serial console breaks the line there
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[()][A-Z0-9]|\r")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for o in ("--work", "--name", "--disk", "--vars", "--password"):
        ap.add_argument(o, required=True)
    ap.add_argument("--idle", action="store_true", help="press nothing and record what the machine does")
    ap.add_argument("--miss", action="store_true", help="let the countdown of a later start run out, then take the boot menu's own way back")
    ap.add_argument("--late", action="store_true", help="a later start: press a key in the countdown, then enrol")
    a = ap.parse_args()
    a.mem, a.smp, a.accel, a.no_network = 2048, 2, "kvm", True
    cmd = iq.qemu_cmd(a, a.name, disk=a.disk, firmware="uefi-sb", vars_template=a.vars) + ["-no-reboot"]
    ev = os.path.join(a.work, a.name + ".events.sock")
    proc, ser, qmp = iq.start(a, a.name, cmd + ["-qmp", "unix:%s,server=on,wait=off" % ev])
    seen, pos, shots, events, began = [], 0, 0, [], time.time()

    def listen():   # why the machine ended, in QEMU's own words
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(ev)
        f = s.makefile("rwb")
        f.readline()
        f.write(b'{"execute": "qmp_capabilities"}\n')
        f.flush()
        for line in f:
            d = json.loads(line)
            if d.get("event") in ("SHUTDOWN", "RESET", "WATCHDOG", "GUEST_PANICKED"):
                events.append({"event": d["event"], "seconds": round(time.time() - began), **d.get("data", {})})
    threading.Thread(target=listen, daemon=True).start()

    def shot(label):
        nonlocal shots
        shots += 1
        qmp.screendump(os.path.join(a.work, "%s-%02d-%s.png" % (a.name, shots, label)))

    def screen(pattern, label, timeout=60, settle=1.5):
        """Wait for a screen's text after the one before it (MokManager redraws, so old screens stay in the log)."""
        nonlocal pos
        end = time.time() + timeout * iq.SLOW
        while time.time() < end and proc.poll() is None:
            text = ANSI.sub("", ser.text())
            m = re.compile(pattern).search(text, pos)
            if m:
                pos = m.end()
                time.sleep(settle * iq.SLOW)
                shot(label)
                seen.append(label)
                return
            time.sleep(0.3)
        shot("missing-" + label)
        raise RuntimeError("the %s screen never came" % label)

    def choose(label):
        qmp.key("down")
        time.sleep(0.5 * iq.SLOW)
        shot(label)
        qmp.key("ret")

    me = types.SimpleNamespace(log=[], _since=0)

    def way_back():
        """The entry "Enrol the Rime OS Secure Boot key", as the installer's last page describes it: no password."""
        spec = importlib.util.spec_from_file_location("hook", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                                           "../../probe/ovmf/boothook/drive.py"))
        hook = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook)
        text = lambda: ANSI.sub("", ser.text())

        def wait_for(test, timeout):
            end = time.time() + timeout * iq.SLOW
            while time.time() < end and proc.poll() is None:
                t = text()
                if test(t):
                    return t
                time.sleep(0.3)
            return None
        b = types.SimpleNamespace(base=os.path.join(a.work, a.name), text=text, wait_for=wait_for,
                                  qmp=types.SimpleNamespace(key=qmp.key, shot=qmp.screendump))
        since = pos   # GRUB goes back to the menu by itself after a while; that counts too
        for _ in range(3):
            qmp.key("spc")
            if wait_for(lambda t: "to select which entry" in t[since:], 2):
                break
        else:
            raise RuntimeError("the boot menu did not come back")
        time.sleep(1)
        qmp.key("end")
        time.sleep(1)
        shot("boot-menu-entry")
        since = len(text())
        qmp.key("ret")
        if not wait_for(lambda t: "Opening in 20 seconds" in t[since:], 30):
            raise RuntimeError("the entry's text never showed")
        shot("entry-text")
        if not wait_for(lambda t: "Press any key to perform MOK management" in t[since:], 60):
            raise RuntimeError("the entry did not open the key manager")
        me._since = len(text())
        qmp.key("spc")
        for label, title, want in (("way-main", "Perform MOK management", "Enroll key from disk"),
                                   ("way-volumes", "Select Key", lambda n: n[0] if len(n) == 1 else next(x for x in n if "RIME" in x.upper())),
                                   ("way-root", "Select Key", "EFI/"), ("way-efi", "Select Key", "rime/"),
                                   ("way-rime", "Select Key", "rime-mok.der"), ("way-enroll", "[Enroll MOK]", "Continue"),
                                   ("way-confirm", "Enroll the key(s)?", "Yes"), ("way-reboot", "Perform MOK management", "Reboot")):
            hook.SbRecovery.choose(me, b, label, title, want)
        try:
            proc.wait(60 * iq.SLOW)
        except subprocess.TimeoutExpired:
            raise RuntimeError("the machine did not restart after the enrolment")

    try:
        # The installer sets MokTimeout to -1: MokManager then shows its menu at once, with no countdown before it.
        screen(r"Press any key to perform MOK management|Perform MOK management", "menu", 180, 0.3 if a.late else 1.5)
        began_at = pos
        if a.idle:   # nobody comes: what the machine does then (the next start must offer the menu again)
            menu = time.time()
            while proc.poll() is None and time.time() - menu < 900:
                time.sleep(2)
            time.sleep(1)
            waited, ended = round(time.time() - menu), proc.poll() is not None
            by_itself = any(e.get("reason") == "guest-reset" for e in events)
            ok = not re.search(r"Linux version", ser.text()) and (not ended or by_itself)
            return iq.report(a, a.name, "pass" if ok else "fail", screens=seen, ended=ended, qemu_events=events,
                             seconds_at_the_menu=waited, qemu_exit=proc.poll(), outside=iq.ended_from_outside(a, a.name),
                             tail=ANSI.sub("", ser.text())[-1500:])
        if a.miss:
            screen(BAD, "rime-does-not-start", 120)
            way_back()
            return iq.report(a, a.name, "pass", screens=seen, steps=me.log, qemu_events=events)
        if a.late:   # MokManager drops the request as soon as it opens, so the five idle minutes used it up: no "Enroll MOK"
            qmp.key("ret")
            screen(r"Enroll hash from disk", "menu-after-key")
            now = ANSI.sub("", ser.text())[began_at:]
            if "Enroll MOK" in now or "Continue boot" not in now or "Reset MOK" not in now:
                raise RuntimeError("the menu after the key is not the one the installer's text describes")
            qmp.key("ret")   # "Continue boot" is the first line
            screen(BAD, "rime-does-not-start", 120)
            way_back()
            return iq.report(a, a.name, "pass", screens=seen, steps=me.log, qemu_events=events)
        time.sleep(15)  # longer than MokManager's own countdown: the installer promised that it waits
        if re.search(r"Linux version|" + BAD, ANSI.sub("", ser.text())):
            raise RuntimeError("the blue screen did not wait")
        shot("still-waiting")
        if "Press any key to perform MOK management" in ANSI.sub("", ser.text()):
            raise RuntimeError("the countdown screen came although the installer turned it off")
        choose("menu-enroll")
        screen(r"\[Enroll MOK\]|View key 0", "enroll-mok")
        choose("enroll-continue")
        screen(r"Enroll the key\(s\)\?", "confirm")
        choose("confirm-yes")
        screen(r"Password:", "password")
        drv.type_text(qmp, a.password + "\n")
        screen(r"Reboot", "reboot")
        qmp.key("ret")
        try:
            proc.wait(60 * iq.SLOW)
        except Exception:
            raise RuntimeError("the machine did not restart after the enrolment")
        time.sleep(1)
        return iq.report(a, a.name, "pass", screens=seen, qemu_events=events)
    except (RuntimeError, OSError) as e:
        return iq.report(a, a.name, "fail", reason=str(e), screens=seen, qemu_events=events, tail=ANSI.sub("", ser.text())[-1500:])
    finally:
        iq.stop(proc, qmp)


if __name__ == "__main__":
    sys.exit(main())
