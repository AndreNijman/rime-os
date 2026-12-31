"""window-watch.py: what the installer's window shows, written as JSON lines to $RIME_LAB_WATCH. The lab only.

Python loads it as sitecustomize next to the installer (window-drive.py puts it on PYTHONPATH in the VM; the ISO is not
changed). It reads the window four times a second and changes nothing: page, what has the focus, and every control on the
page with its text, state and position. `hit` says that a click at x, y would reach the control. The disk recovery key
and passwords are written as lengths only.
"""
import hashlib
import json
import os
import sys
import threading
import time
import traceback


def watch(path):
    latest, ready = [json.dumps({"waiting": "the window's program is loading"}).encode()], threading.Condition()

    def writer():   # its own thread: a port nobody reads must not stop the window
        last, at = None, 0
        while True:   # the port can appear after the window
            try:
                port = os.open(path, os.O_WRONLY)   # never made: a file of that name would swallow everything
                break
            except OSError:
                time.sleep(0.5)
        with os.fdopen(port, "wb", buffering=0) as f:
            while True:
                with ready:
                    ready.wait(1)
                    line = latest[0]
                if line and (line != last or time.time() - at > 1):
                    f.write(b"\n" + line + b"\n")
                    last, at = line, time.time()

    def tell(state):
        with ready:
            latest[0] = json.dumps(state).encode()
            ready.notify()

    threading.Thread(target=writer, daemon=True).start()
    while not hasattr(sys.modules["__main__"], "Installer"):   # every import of the window's program is done
        time.sleep(0.1)
    try:
        from gi.repository import Gio, GLib, Gtk
    except BaseException:
        tell({"error": traceback.format_exc()})
        return

    def walk(w):
        yield w
        c = w.get_first_child()
        while c is not None:
            if c.get_mapped():
                yield from walk(c)
            c = c.get_next_sibling()

    def words(w):
        return " ".join(x.get_text() for x in walk(w) if isinstance(x, Gtk.Label))

    def look():
        app = Gio.Application.get_default()
        win, stack = getattr(app, "win", None), getattr(app, "stack", None)
        page = stack.get_visible_child() if stack is not None else None
        if page is None or win is None or not win.get_mapped():
            tell({"waiting": "no page is shown yet"})
            return
        names = {id(v): k for k, v in list(vars(app).items()) if isinstance(v, Gtk.Widget)}
        focus, items = win.get_focus(), []
        for w in walk(page):
            kind = next((k for k, t in (("check", Gtk.CheckButton), ("button", Gtk.Button), ("password", Gtk.PasswordEntry),
                                        ("entry", Gtk.Entry), ("dropdown", Gtk.DropDown), ("text", Gtk.Label)) if isinstance(w, t)), None)
            ok, box = w.compute_bounds(win)
            if not kind or not ok:
                continue
            x, y = box.get_x() + box.get_width() / 2, box.get_y() + box.get_height() / 2
            under = win.pick(x, y, Gtk.PickFlags.DEFAULT) if kind != "text" else None
            item = {"kind": kind, "name": names.get(id(w), ""), "on": w.is_sensitive(), "x": round(x), "y": round(y),
                    "hit": under is not None and (under is w or under.is_ancestor(w)),
                    "focus": focus is not None and (focus is w or focus.is_ancestor(w))}
            if kind == "text":
                key = getattr(app, "recovery_key", "")
                item = {"kind": kind, "left": round(box.get_x()), "right": round(box.get_x() + box.get_width()),
                        "cut": w.get_layout().is_ellipsized(), "text": w.get_text().replace(key, "(recovery key)") if key else w.get_text()}
            elif kind == "password":
                item["length"] = len(w.get_text())
            elif kind == "entry":
                item["text"] = w.get_text()
            else:
                item["text"] = words(w)
                if kind == "check":
                    item["chosen"] = w.get_active()
            items.append(item)
        state = {"page": stack.get_visible_child_name(), "moving": stack.get_transition_running(), "active": win.is_active(),
                 "size": [win.get_width(), win.get_height()], "items": items}
        if getattr(app, "recovery_key", ""):   # to see that a later window shows the same one
            state["key_sha256"] = hashlib.sha256(app.recovery_key.strip().encode()).hexdigest()
        tell(state)

    def tick():
        try:
            look()
        except Exception:   # reported, and looked at again: a silent observer looks like a dead window
            tell({"error": traceback.format_exc()})
        return True
    GLib.timeout_add(250, tick)


if os.environ.get("RIME_LAB_WATCH"):
    try:
        with open("/proc/self/cmdline") as _f:
            _gui = "rime-installer-gui" in _f.read()
    except OSError:
        _gui = False
    if _gui:
        threading.Thread(target=watch, args=(os.environ["RIME_LAB_WATCH"],), daemon=True).start()
