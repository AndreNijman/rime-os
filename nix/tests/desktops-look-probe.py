"""checks.desktops-look-*: what an app of one toolkit sees, run inside a desktop session (nix/tests/desktops-look.nix).

argv[1] is the toolkit: `qt` (PyQt6: the platform theme the session's environment selects), `gtk3` or `gtk4` (PyGObject;
gtk4 also asks libadwaita). Prints one JSON object. Every colour is the toolkit's own resolved value, as an app would
draw it, never a configuration key.

`field <path>` instead opens a GTK 4 window with one focused text field and runs until killed: it writes the field's
text to <path> on every change, one line per key press it receives to <path>.keys ("keyval-name keycode
num-lock-modifier"), and <path>.ready once the field has focus. What the keypad sends in the session, as an app gets it.
"""
import json
import sys


def luminance(r, g, b):
    """WCAG relative luminance of an sRGB colour in 0..1."""
    def lin(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def qt():
    from PyQt6.QtGui import QGuiApplication, QPalette
    from PyQt6.QtWidgets import QApplication

    app = QApplication(sys.argv[:1])
    pal = QGuiApplication.palette()
    win = pal.color(QPalette.ColorRole.Window)
    hl = pal.color(QPalette.ColorRole.Highlight)
    return {
        "platform": QGuiApplication.platformName(),
        "style": app.style().name(),
        "colorScheme": QGuiApplication.styleHints().colorScheme().name,
        "window": win.name(),
        "windowLuminance": luminance(win.redF(), win.greenF(), win.blueF()),
        "highlight": hl.name(),
    }


def gtk3():
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    s = Gtk.Settings.get_default()
    w = Gtk.Window()
    ctx = w.get_style_context()
    ok, bg = ctx.lookup_color("theme_bg_color")
    ok2, sel = ctx.lookup_color("theme_selected_bg_color")
    return {
        "theme": s.get_property("gtk-theme-name"),
        "preferDark": s.get_property("gtk-application-prefer-dark-theme"),
        "cursorTheme": s.get_property("gtk-cursor-theme-name"),
        "cursorSize": s.get_property("gtk-cursor-theme-size"),
        "iconTheme": s.get_property("gtk-icon-theme-name"),
        "window": bg.to_string() if ok else None,
        "windowLuminance": luminance(bg.red, bg.green, bg.blue) if ok else None,
        "selected": sel.to_string() if ok2 else None,
    }


def gtk4():
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gtk

    Adw.init()
    sm = Adw.StyleManager.get_default()
    accent = sm.get_accent_color_rgba()
    s = Gtk.Settings.get_default()
    return {
        "dark": sm.get_dark(),
        "systemSupportsColorSchemes": sm.get_system_supports_color_schemes(),
        "systemSupportsAccentColors": sm.get_system_supports_accent_colors(),
        "accent": Adw.AccentColor(sm.get_accent_color()).value_nick,
        "accentRgba": accent.to_string(),
        "cursorTheme": s.get_property("gtk-cursor-theme-name"),
        "cursorSize": s.get_property("gtk-cursor-theme-size"),
    }


def field(out):
    import os
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, Gio, Gtk

    keys = open(out + ".keys", "w", buffering=1)

    def write(path, text):
        with open(path + ".tmp", "w") as f:
            f.write(text)
        os.replace(path + ".tmp", path)

    def activate(app):
        win = Gtk.ApplicationWindow(application=app, title="rime-look-field")
        win.set_default_size(700, 120)
        entry = Gtk.Entry()
        win.set_child(entry)
        ctl = Gtk.EventControllerKey()
        ctl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        def pressed(_c, kv, code, state):
            # Mod2 is Num Lock (GDK has no named mask for it in GTK 4; the bit is 1 << 4).
            keys.write(f"{Gdk.keyval_name(kv)} {code} {int(bool(int(state) & (1 << 4)))}\n")
            return False

        ctl.connect("key-pressed", pressed)
        win.add_controller(ctl)
        entry.connect("changed", lambda e: write(out, e.get_text()))
        win.present()
        entry.grab_focus()
        write(out + ".pid", f"{os.getpid()}\n")
        write(out + ".ready", "ready\n")

    app = Gtk.Application(application_id="org.rimeos.LookField", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("activate", activate)
    app.run([])


if sys.argv[1] == "field":
    field(sys.argv[2])
else:
    print(json.dumps({"qt": qt, "gtk3": gtk3, "gtk4": gtk4}[sys.argv[1]]()))
