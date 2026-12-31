#!/usr/bin/env python3
"""The disk and partition pages, run as shipped with made-up disks: nothing is chosen until the user chooses.

Needs a display and python3-gi with GTK 4 (CI runs it on Xvfb). lsblk is a stand-in, so no real disk is read or shown.
RIME_INSTALLER_GUI names another copy of the installer to test.
"""
import importlib.machinery
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
GUI = os.environ.get("RIME_INSTALLER_GUI", os.path.join(HERE, "rime-installer-gui"))
ENGINE = os.path.join(HERE, "rime-install")
EFI, MSR = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b", "e3c9e316-0b5c-4db8-817d-f92df00215ae"
DATA, RECOVERY = "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7", "de94bba4-06d1-4d40-a16a-bfd50179d6ac"
LINUX, GB = "0fc63daf-8483-4772-8e79-3d69d8477de4", 1000 ** 3

# name: (bytes, type, filesystem, label, attribute bits, mounted at)
WINDOWS = {
    "xa1": (260 << 20, EFI, "vfat", "SYSTEM", "", ""),
    "xa2": (16 << 20, MSR, "", "", "", ""),
    "xa3": (200 * GB, DATA, "ntfs", "Windows", "", ""),
    "xa4": (20 * GB, RECOVERY, "ntfs", "Recovery", "0x8000000000000001", ""),
    "xa5": (2 * GB, EFI, "vfat", "RIMEESP", "", ""),
    "xa6": (60 * GB, LINUX, "", "", "", ""),
    "xa7": (60 * GB, LINUX, "ext4", "mounted", "", "/mnt/x"),
    "xa8": (60 * GB, DATA, "ntfs", "Factory", "0x1", ""),
    "xa9": (60 * GB, LINUX, "crypto_LUKS", "", "", ""),
}
DATA_FIRST = {"xb1": (500 * GB, DATA, "ntfs", "Data", "", ""), "xb2": (2 * GB, EFI, "vfat", "RIMEESP", "", ""),
              "xb3": (60 * GB, LINUX, "", "", "", "")}
# Rime OS is on it already, and an earlier try of this installer that was killed still has it mounted.
RETRY = {"xe1": (2 * GB, EFI, "vfat", "RIME-ESP", "", "/run/rime-target/boot"),
         "xe2": (90 * GB, "4f68bce3-e8cd-4db1-96e7-fbcaf984b709", "btrfs", "rime-root", "", "/run/rime-target")}
ONE = {"xf1": (2 * GB, EFI, "vfat", "RIMEESP", "", ""), "xf2": (60 * GB, LINUX, "", "", "", ""),
       "xf3": (60 * GB, "", "", "", "", "")}
DISKS = {"xf": (200 * GB, ONE), "xa": (700 * GB, WINDOWS), "xb": (600 * GB, DATA_FIRST), "xc": (8 * GB, {}), "xe": (100 * GB, RETRY),
         "xd": (600 * GB, {})}

FAKE = r'''#!%s
import json, sys
disks = json.loads(%r)
a = sys.argv[1:]
cols = a[a.index(next(x for x in a if x.startswith("-") and x.endswith("o"))) + 1].split(",")
flags = "".join(x for x in a if x.startswith("-"))
dev = next((x[5:] for x in a if x.startswith("/dev/")), None)
rows = []
for d, (size, parts) in disks.items():
    if dev in (None, d):
        rows.append(dict(NAME=d, TYPE="disk", SIZE=size, MODEL="Model " + d, TRAN="sata", RM="0", SERIAL=d))
    if "d" not in flags.split("o")[0] or dev in parts:
        for p, (s, t, fs, label, bits, at) in parts.items():
            if dev in (None, d, p):
                rows.append(dict(NAME=p, TYPE="part", SIZE=s, FSTYPE=fs, LABEL=label, PARTTYPE=t, PARTFLAGS=bits,
                                 MOUNTPOINT=at, PKNAME=d))
for r in rows:
    if "b" not in flags and "SIZE" in r:
        r["SIZE"] = "%%dG" %% (r["SIZE"] // 1000 ** 3)
    if "p" in flags and "/" not in r["NAME"]:
        r["NAME"] = "/dev/" + r["NAME"]
    if "P" in flags:
        print(" ".join('%%s="%%s"' %% (c, r.get(c, "")) for c in cols))
    else:
        print(" ".join(str(r[c]) for c in cols if r.get(c, "") != ""))
'''

bad = 0


def check(name, ok, detail=""):
    global bad
    bad += not ok
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, "" if ok else "  (%s)" % (detail,)), flush=True)


def walk(w):
    yield w
    c = w.get_first_child()
    while c:
        yield from walk(c)
        c = c.get_next_sibling()


def one_page(page, disk):
    """In a process of its own: open the page, look, press Continue, focus every row, choose one. Prints JSON."""
    loader = importlib.machinery.SourceFileLoader("gui", GUI)
    spec = importlib.util.spec_from_loader("gui", loader)
    gui = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gui)
    from gi.repository import GLib, Gtk
    esp = {"xa": "/dev/xa5", "xb": "/dev/xb2", "xf": "/dev/xf1"}.get(disk, "")
    gui.rime_esp = lambda d: (esp, "")
    gui.live_disks = lambda: set()
    app, out = gui.Installer(), {}

    def row_name(w):
        return next((x.get_text() for x in walk(w) if isinstance(x, Gtk.Label) and x.get_text().startswith("/dev/")), "")

    def rows():
        shown = [w for w in walk(app.stack.get_visible_child()) if isinstance(w, (Gtk.ListBoxRow, Gtk.CheckButton))]
        return [w for w in shown if row_name(w)]

    def chosen():
        return [row_name(w) for w in rows()
                if (w.is_selected() if isinstance(w, Gtk.ListBoxRow) else w.get_active())]

    def button():
        return next(w for w in walk(app.stack.get_visible_child())
                    if isinstance(w, Gtk.Button) and w.get_label() == "Continue")

    def steps():
        yield 1500
        out["opens"], out["continue_opens"] = chosen(), button().get_sensitive()
        out["rows"] = {row_name(w): w.is_sensitive() for w in rows()}
        out["said"] = {row_name(w): " ".join(x.get_text() for x in walk(w) if isinstance(x, Gtk.Label)) for w in rows()}
        button().emit("clicked")
        yield 500
        out["after_continue"], out["target"] = app.stack.get_visible_child_name(), app.target or app.disk
        if out["after_continue"] == page:
            for w in rows():
                w.grab_focus()
                yield 100
            out["after_focus"], out["continue_after_focus"] = chosen(), button().get_sensitive()
            # As the keys do it: every arrow key and Tab step through the page, from the first row.
            win, reached = app.win, set()
            for way in (Gtk.DirectionType.DOWN, Gtk.DirectionType.TAB_FORWARD, Gtk.DirectionType.UP):
                (rows()[0] if rows()[0].is_sensitive() else rows()[0].get_parent()).grab_focus()
                for _ in range(len(rows()) + 3):
                    win.child_focus(way)
                    yield 50
                    f = win.get_focus()
                    reached.add(row_name(f) if f is not None else "")
                    if chosen() or button().get_sensitive():
                        out.setdefault("key_chose", []).append([way.value_nick, chosen()])
            out["reached"] = sorted(reached - {""})
            last = [w for w in rows() if w.is_sensitive()][-1]
            last.activate()
            yield 300
            last.activate()  # pressing the choice again must not leave Continue on with nothing chosen
            yield 300
            out["picked"], out["continue_picked"] = chosen(), button().get_sensitive()
            want = row_name(last)
            button().emit("clicked")
            yield 500
            out["want"], out["got"] = want, app.target if page == "part" else app.disk
            out["page"] = app.stack.get_visible_child_name()
        print("RESULT " + json.dumps(out), flush=True)
        app.quit()

    run = steps()

    def step():
        ms = next(run, None)
        if ms is not None:
            GLib.timeout_add(ms, step)
        return False
    GLib.idle_add(step)
    app.run([])


def look(page, disk, path):
    env = dict(os.environ, PATH=path + os.pathsep + os.environ["PATH"], RIME_GUI_PAGE=page, RIME_GUI_DISK="/dev/" + disk,
               RIME_GUI_MODE="partition" if page == "part" else "disk", GSK_RENDERER="cairo",
               RIME_NIXOS_STAMPS=path, RIME_NIXOS_CHOICES=os.path.join(path, "none"))
    p = subprocess.run([sys.executable, os.path.abspath(__file__), "--page", page, disk], env=env, capture_output=True,
                       text=True, timeout=90)
    m = re.search(r"^RESULT (.*)$", p.stdout, re.M)
    if not m:
        check("the %s page opens" % page, False, (p.stdout + p.stderr)[-1500:])
        return None
    return json.loads(m.group(1))


def common(name, r):
    check(name + ": opens with nothing chosen", r["opens"] == [], r["opens"])
    check(name + ": Continue is off until a choice is made", not r["continue_opens"])
    check(name + ": Continue without a choice does nothing", "after_focus" in r, "went to %s with %s" % (r["after_continue"], r["target"]))
    if "after_focus" in r:
        check(name + ": moving the focus over the rows chooses nothing", r["after_focus"] == [] and not r["continue_after_focus"], r["after_focus"])
        check(name + ": arrow keys and Tab choose nothing", "key_chose" not in r, r.get("key_chose"))
        check(name + ": every row can be reached by key, the refused ones too", r["reached"] == sorted(r["rows"]), r["reached"])
        check(name + ": a choice, also when pressed twice, turns Continue on and is the one used", r["continue_picked"] and r["picked"] == [r["want"]] and r["got"] == r["want"], r)


def same_list():
    gui, sh = open(GUI).read(), open(os.path.join(HERE, "rime-install")).read()
    m = re.search(r"^PROTECTED_TYPES = \{(.*?)^\}", gui, re.S | re.M)
    f = re.search(r"^protected_partition\(\) \{(.*?)^\}", sh, re.S | re.M)
    if not (m and f):
        return check("window and engine both know the protected partition types", False)
    a = dict(re.findall(r'"([^"]+)": "([^"]+)"', m.group(1)))
    b = {t: why for ts, why in re.findall(r'^\s+(\S+)\) echo "([^"]+)"; return', f.group(1), re.M) for t in ts.split("|")}
    check("window and engine protect the same partition types for the same reasons", a == b and len(a) > 10,
          sorted(set(a.items()) ^ set(b.items())))


def main():
    with tempfile.TemporaryDirectory() as d:
        fake = os.path.join(d, "lsblk")
        with open(fake, "w") as f:
            f.write(FAKE % (sys.executable, json.dumps(DISKS)))
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IXUSR)
        r = look("part", "xa", d)
        if r:
            common("beside Windows", r)
            usable = {k for k, v in r["rows"].items() if v}
            check("beside Windows: only partitions that can be a target are offered", usable == {"/dev/xa3", "/dev/xa6"}, r["rows"])
            for part, word in (("/dev/xa1", "EFI"), ("/dev/xa2", "reserved"), ("/dev/xa4", "recovery"), ("/dev/xa7", "in use"),
                               ("/dev/xa8", "needed by this computer"), ("/dev/xa9", "encrypted")):
                check("beside Windows: %s says why it cannot be used" % part, word in r["said"].get(part, ""), r["said"].get(part))
        r = look("part", "xb", d)
        if r:
            common("large data partition first", r)
        r = look("part", "xf", d)
        if r:
            common("one usable partition", r)
            check("one usable partition: one of unknown type cannot be chosen", r["rows"].get("/dev/xf3") is False, r["rows"])
        r = look("disk", "xd", d)
        if r:
            common("whole disk", r)
            usable = {k for k, v in r["rows"].items() if v}
            check("whole disk: a disk in use or too small cannot be chosen", usable == {"/dev/xb", "/dev/xd", "/dev/xe", "/dev/xf"}, r["rows"])
            check("whole disk: one with Rime OS, mounted by an earlier try, can be chosen again", r["rows"].get("/dev/xe"), r["rows"])
    same_list()
    print("installer-choices: %s" % ("FAILED (%d)" % bad if bad else "all passed"))
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--page"]:
        one_page(*sys.argv[2:4])
    else:
        sys.exit(main())
