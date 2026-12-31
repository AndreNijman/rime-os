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
import re
import sys
import time

spec = importlib.util.spec_from_file_location("drv", os.path.join(os.path.dirname(os.path.abspath(__file__)), "install-drive.py"))
drv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drv)
iq = drv.iq
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[()][A-Z0-9]|\r")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for o in ("--work", "--name", "--disk", "--vars", "--password"):
        ap.add_argument(o, required=True)
    ap.add_argument("--idle", action="store_true", help="press nothing and record what the machine does")
    a = ap.parse_args()
    a.mem, a.smp, a.accel, a.no_network = 2048, 2, "kvm", True
    cmd = iq.qemu_cmd(a, a.name, disk=a.disk, firmware="uefi-sb", vars_template=a.vars) + ["-no-reboot"]
    proc, ser, qmp = iq.start(a, a.name, cmd)
    seen, pos, shots = [], 0, 0

    def shot(label):
        nonlocal shots
        shots += 1
        qmp.screendump(os.path.join(a.work, "%s-%02d-%s.png" % (a.name, shots, label)))

    def screen(pattern, label, timeout=60):
        """Wait for a screen's text after the one before it (MokManager redraws, so old screens stay in the log)."""
        nonlocal pos
        end = time.time() + timeout * iq.SLOW
        while time.time() < end and proc.poll() is None:
            text = ANSI.sub("", ser.text())
            m = re.compile(pattern).search(text, pos)
            if m:
                pos = m.end()
                time.sleep(1.5 * iq.SLOW)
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

    try:
        # The installer sets MokTimeout to -1: MokManager then shows its menu at once, with no countdown before it.
        screen(r"Press any key to perform MOK management|Perform MOK management", "menu", 180)
        if a.idle:   # nobody comes: what the machine does then (the next start must offer the menu again)
            began = time.time()
            while proc.poll() is None and time.time() - began < 900:
                time.sleep(2)
            text = ser.text()
            ended = proc.poll() is not None
            return iq.report(a, a.name, "fail" if re.search(r"Linux version", text) else "pass", screens=seen,
                             restarted_by_itself=ended, seconds=round(time.time() - began))
        time.sleep(15)  # longer than MokManager's own countdown: the installer promised that it waits
        if re.search(r"Linux version|bad shim signature", ser.text()):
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
        return iq.report(a, a.name, "pass", screens=seen)
    except (RuntimeError, OSError) as e:
        return iq.report(a, a.name, "fail", reason=str(e), screens=seen, tail=ANSI.sub("", ser.text())[-1500:])
    finally:
        iq.stop(proc, qmp)


if __name__ == "__main__":
    sys.exit(main())
