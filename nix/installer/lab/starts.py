"""starts.py QUALIFY ISO WORK MEDIA N FIRST: N starts, numbered from FIRST, of the ISO with Secure Boot on, one after another, each from a fresh
copy of the factory varstore, up to the live kernel's "Secure boot enabled". Every start is printed, with the seconds
to the menu and to the kernel's first line and what had been read from the medium by then; all must pass. A start that
gets no kernel is described (iso-qualify.py stalled()).

START_UNTIL=page  go on to the installer's own page        START_SMP=1  one CPU
START_ARGS="..."  more qemu arguments, for one change at a time while looking for a cause"""
import importlib.util
import json
import os
import shlex
import sys
import time
import types

qualify, iso, work, media = sys.argv[1:5]
n, first = int(sys.argv[5]), int(sys.argv[6])
spec = importlib.util.spec_from_file_location("iso_qualify", qualify)
iq = importlib.util.module_from_spec(spec)
spec.loader.exec_module(iq)
page = os.environ.get("START_UNTIL") == "page"
a = types.SimpleNamespace(work=work, mem=4096 if page else 2048, smp=int(os.environ.get("START_SMP", "2")), accel="kvm",
                          no_network=True)


def read_so_far(qmp):
    """(requests, bytes) read from the medium: the one drive that is neither firmware nor its variables."""
    got = [d["stats"] for d in qmp.cmd("query-blockstats").get("return", []) if d.get("device") in ("stick", "cd")]
    return [got[0]["rd_operations"], got[0]["rd_bytes"]] if got else None


rows = []
for i in range(first, first + n):
    name = "start-%s-%d" % (media, i)
    t = time.time()
    cmd = iq.qemu_cmd(a, name, iso=iso, media=media, firmware="uefi-sb") + shlex.split(os.environ.get("START_ARGS", ""))
    proc, ser, qmp = iq.start(a, name, cmd)
    ended, row = None, {"start": i}
    try:
        if ser.wait(r"Install Rime OS", 180, proc=proc):
            row.update(menu_s=round(time.time() - t, 1), menu_read=read_so_far(qmp))
        m = ser.wait(r"Security Violation|Linux version \S+", 180, proc=proc)
        row["said"] = m.group(0) if m else "nothing"
        if m:
            row.update(kernel_s=round(time.time() - t, 1), kernel_read=read_so_far(qmp))
        ok = row["said"].startswith("Linux") and bool(ser.wait(r"Secure boot enabled", 60, proc=proc))
        if ok and page:
            png, end, ok = os.path.join(work, name + ".png"), time.time() + 240 * iq.SLOW, False
            while not ok and time.time() < end and proc.poll() is None:
                time.sleep(3)
                ok = qmp.screendump(png) and iq.names_rime(iq.ocr(png) or "")
            row["page_s"] = round(time.time() - t, 1) if ok else None
        if not ok:
            ended = iq.ended_from_outside(a, name)
            if not ended:
                row["stalled"] = iq.stalled(a, name, proc, qmp)
    finally:
        iq.stop(proc, qmp)
        os.unlink(os.path.join(work, name + ".vars.fd"))
    row.update(ok=ok, seconds=round(time.time() - t))
    rows.append(row)
    print(json.dumps(row), flush=True)
    if ended:
        print("the VM was stopped from outside (%s): no count" % ended)
        sys.exit(3)
good = sum(r["ok"] for r in rows)
iq.report(a, "starts-%s-from-%d" % (media, first), "pass" if good == n else "fail", good=good, of=n, starts=rows)
sys.exit(good != n)
