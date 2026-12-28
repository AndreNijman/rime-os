"""A notification server that writes down what it is asked, for tests without a desktop. Lines on FIFO press buttons.

usage: fake-desktop.py FIFO LOG      "press ID ACTION" or "dismiss ID"
"""
import json
import os
import sys

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

NOTES = "org.freedesktop.Notifications"
fifo, log = sys.argv[1:]


def write(**what):
    with open(log, "a") as f:
        f.write(json.dumps(what) + "\n")


class Desktop(dbus.service.Object):
    last = 0

    @dbus.service.method(NOTES, in_signature="susssasa{sv}i", out_signature="u")
    def Notify(self, app, replaces, icon, title, body, actions, hints, expire):
        if not replaces:
            self.last += 1
        write(what="notify", id=int(replaces or self.last), title=title, actions=list(actions), urgency=int(hints.get("urgency", 1)))
        return dbus.UInt32(replaces or self.last)

    @dbus.service.method(NOTES, in_signature="u")
    def CloseNotification(self, i):
        write(what="close", id=int(i))
        self.NotificationClosed(i, dbus.UInt32(3))

    @dbus.service.signal(NOTES, signature="us")
    def ActionInvoked(self, i, action): ...

    @dbus.service.signal(NOTES, signature="uu")
    def NotificationClosed(self, i, reason): ...


dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
bus = dbus.SessionBus()
name = dbus.service.BusName(NOTES, bus)
desktop = Desktop(bus, "/org/freedesktop/Notifications")


def said(fd, _):
    for line in os.read(fd, 4096).decode().splitlines():
        verb, i, *rest = line.split()
        if verb == "press":
            desktop.ActionInvoked(dbus.UInt32(int(i)), rest[0])
        else:
            desktop.NotificationClosed(dbus.UInt32(int(i)), dbus.UInt32(2))
    return True


GLib.io_add_watch(os.open(fifo, os.O_RDWR | os.O_NONBLOCK), GLib.IO_IN, said)
write(what="ready")
GLib.MainLoop().run()
