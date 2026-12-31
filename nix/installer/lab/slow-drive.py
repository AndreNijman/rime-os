#!/usr/bin/env python3
"""slow-drive.py CASE: how long the live stick takes to reach the installer's window, and what a person sees meanwhile.

The ISO is not changed: a probe unit handed in as a credential prints the journal's times on the serial port. CASE sets
the stick's speed and faults. A picture every 10 s; the case passes when the window's program runs and stays."""
import base64, importlib.util, json, os, re, signal, subprocess, sys, threading, time, types

HERE = os.path.dirname(os.path.abspath(__file__))
CASES = {  # stick MB/s, reads/s, share of one processor (0: four whole ones), fault, seconds to wait for the window
    "full": (0, 0, 0, "", 400), "usb20": (20, 1500, 0, "", 600), "usb5": (5, 300, 0, "", 1500),
    "usb2cpu": (2, 150, 0.35, "", 2700),
    "splash": (0, 0, 0, "splash", 500), "seat": (0, 0, 0, "seat", 90), "start": (0, 0, 0, "start", 500),
    "ended": (0, 0, 0, "ended", 500)}
KILLS = r"""
gui() { pgrep -f '^python3 /usr/bin/rime-installer-gui' >/dev/null; }
for i in 1 2 3; do
  until gui; do sleep 1; done; sleep 10; echo "LAB-KILL-$i $(cat /proc/uptime)" >/dev/ttyS0
  systemctl kill -s KILL rime-installer.service; while gui; do sleep 0.2; done
done
sleep 12; gui && echo LAB-NO-MESSAGE >/dev/ttyS0; echo LAB-MESSAGE-SHOWN >/dev/ttyS0
"""
CLOSE = r"""
systemctl stop rime-installer.service; sleep 6; echo LAB-CLOSED
"""
PROBE = r"""
n=0; while [ $n -lt %d ] && ! pgrep -f /usr/bin/rime-installer-gui >/dev/null; do sleep 1; n=$((n+1)); done
W=$(cat /proc/uptime); sleep 40; exec >/dev/ttyS0 2>&1; echo; echo __Q_A__; echo "window program first seen at uptime $W, after $n s of looking"
systemctl show rime-installer seatd plymouth-quit plymouth-quit-wait --property=Id,ActiveState,SubState,Result,NRestarts,InactiveExitTimestampMonotonic,ActiveEnterTimestampMonotonic,ExecMainStartTimestampMonotonic,TimeoutStartUSec,ExecStartPre --no-pager
echo JOBS; systemctl list-jobs --no-pager; echo BLAME; systemd-analyze blame --no-pager 2>&1 | head -15
echo LOG; cat /var/log/rime-installer-launch.log; echo JOURNAL
journalctl -b -o short-monotonic --no-pager | grep -iE 'plymouth|seatd|rime-installer|cage|user-sessions|Reached target|timed out|Dependency' | cut -c1-190 | tail -60
ps -eo pid,etimes,stat,args | grep -E 'plymouth|cage|installer|seatd' | cut -c1-150; echo __Q_B__
"""


def main(case):
    s = importlib.util.spec_from_file_location("drv", os.path.join(HERE, "install-drive.py"))
    drv = importlib.util.module_from_spec(s)
    s.loader.exec_module(drv)
    iq = drv.iq
    mbs, iops, share, fault, limit = CASES[case]
    work = os.path.join(os.environ["LAB"], "run-slow-" + case)
    subprocess.run(["rm", "-rf", work], check=True)
    os.makedirs(work)
    b64 = lambda t: base64.b64encode(t.encode()).decode()
    unit = lambda script, extra="": ("[Unit]\nDefaultDependencies=no\nAfter=local-fs.target\n%s[Service]\nType=exec\n"
                                     "ExecStart=/bin/bash -c 'echo %s | base64 -d | bash'\n" % (extra, b64(script)))
    wants = "labprobe.service"
    creds = {"systemd.extra-unit.labprobe.service": unit(KILLS + PROBE % limit + CLOSE if fault == "ended" else PROBE % limit)}
    if fault == "splash":   # the boot splash stops answering
        creds["systemd.extra-unit.labfault.service"] = unit("while ! pkill -STOP -x plymouthd; do sleep 0.1; done; echo LAB-SPLASH-STOPPED >/dev/ttyS0", "Before=plymouth-quit.service\n")
        wants += " labfault.service"
    elif fault == "seat":   # the seat service cannot start
        creds["systemd.unit-dropin.seatd.service"] = "[Service]\nExecStart=\nExecStart=/bin/false\nRestart=no\n"
    elif fault == "start":  # a step before the launcher takes longer than a start may
        creds["systemd.unit-dropin.rime-installer.service"] = "[Service]\nExecStartPre=/bin/sleep 120\n"
    creds["systemd.unit-dropin.multi-user.target"] = "[Unit]\nWants=%s\n" % wants
    more = ["-drive", "if=none,id=t0,format=raw,file=%s/disk.raw" % work, "-device", "virtio-blk-pci,drive=t0"]
    subprocess.run(["truncate", "-s", "24G", work + "/disk.raw"], check=True)
    for i, (k, t) in enumerate(creds.items()):
        p = "%s/%d.cred" % (work, i)
        with open(p, "w") as f:
            f.write("io.systemd.credential.binary:%s=%s" % (k, b64(t)))
        more += ["-smbios", "type=11,path=" + p]
    a = types.SimpleNamespace(work=work, iso=os.environ["ISO"], mem=4096, smp=1 if share else 4, accel="kvm", no_network=True)
    cmd = iq.qemu_cmd(a, case, iso=a.iso, media="usb", firmware="uefi-sb") + more + ["-no-reboot"]
    if mbs:
        stick = [i for i, c in enumerate(cmd) if c.startswith("if=none,id=stick,")]
        assert len(stick) == 1
        cmd[stick[0]] += ",throttling.bps-read=%d,throttling.iops-read=%d" % (mbs * 1000000, iops)
    proc, ser, qmp = iq.start(a, case, cmd)
    if share:
        def slow():   # the whole VM runs for a part of every 40 ms
            while proc.poll() is None:
                os.kill(proc.pid, signal.SIGSTOP)
                time.sleep(0.04 * (1 - share))
                os.kill(proc.pid, signal.SIGCONT)
                time.sleep(0.04 * share)
        threading.Thread(target=slow, daemon=True).start()
    t0, m, last, asked, down = time.time(), None, None, fault != "ended", None
    try:
        while not m and proc.poll() is None and time.time() - t0 < limit + 300:
            m = ser.wait(r"__Q_B__", 10 / iq.SLOW, proc=proc)
            if not asked and "LAB-MESSAGE-SHOWN" in ser.text():   # killed three times: the message, then Enter
                qmp.screendump(work + "/message.png")
                qmp.cmd("send-key", keys=[{"type": "qcode", "data": "ret"}])
                asked = True
            p = "%s/s%04d.png" % (work, time.time() - t0)
            qmp.screendump(p)
            with open(p, "rb") as f:
                now = f.read()
            if now == last:
                os.unlink(p)   # only the pictures that differ from the one before
            last = now
        if m and fault == "ended":   # closed for good; then a restart typed at the command line opened from the message
            if ser.wait(r"LAB-CLOSED", 60 / iq.SLOW, proc=proc):
                qmp.screendump(work + "/closed.png")
                drv.type_text(qmp, "c\n")
                time.sleep(3)
                qmp.screendump(work + "/command-line.png")
                t1 = time.time()
                drv.type_text(qmp, "systemctl reboot\n")
                while proc.poll() is None and time.time() - t1 < 120:
                    time.sleep(0.2)
                down = round(time.time() - t1, 1) if proc.poll() is not None else None
    finally:
        iq.stop(proc, qmp)
    t = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", ser.text()).replace("\r", "")
    t = t[t.rfind("__Q_A__"):] if m else ""
    print(t[-24000:])
    up = re.search(r"first seen at uptime ([\d.]+) .*after (\d+) s", t)
    ok = bool(up) and int(up.group(2)) < limit and asked and "LAB-NO-MESSAGE" not in ser.text()
    ok = ok and (fault != "ended" or (down is not None and down < 60))
    if fault == "seat":   # no window is possible then: the launcher must say so and offer a way on
        ok = "diagnostic written" in t and "To try again, type exit" in t
    facts = {"stick_MBps": mbs, "reads_per_s": iops, "processor": share or "4 whole", "fault": fault, "seconds_to_restart_from_the_command_line": down,
             "window_program_at_uptime_s": float(up.group(1)) if ok else None, "power_on_to_end_s": round(time.time() - t0)}
    with open("%s/%s.json" % (work, case), "w") as f:
        json.dump(facts, f, indent=1)
    print(json.dumps(facts))
    return 0 if ok else 1


sys.exit(main(sys.argv[1]))
