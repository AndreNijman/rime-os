"""A stand-in for the watch app, on the second of two simulated radios.

It does over BlueZ what the app does over Android's API: advertises the service, answers the PSM read on an encrypted
link only, and listens on an L2CAP channel. Commands are lines on a FIFO; everything received is a line in a log.
"""

import ctypes
import os
import socket
import sys
import threading

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

ADAPTER, FIFO, LOG = sys.argv[1:4]
SERVICE = "7269d001-6f73-4d6f-6269-6c6557617463"
PSM = "7269d002-6f73-4d6f-6269-6c6557617463"
PROPS = "org.freedesktop.DBus.Properties"


def log(line):
    with open(LOG, "a") as f:
        f.write(line + "\n")


# struct sockaddr_l2 by hand: Python only knows the LE address type when built against BlueZ's headers.
libc = ctypes.CDLL(None, use_errno=True)
server = socket.socket(31, socket.SOCK_SEQPACKET, 0)
addr = (31).to_bytes(2, "little") + bytes(2) + bytes(6) + bytes(2) + bytes([1, 0])
if libc.bind(server.fileno(), addr, len(addr)) != 0:
    raise OSError(ctypes.get_errno(), "bind")
server.setsockopt(274, 4, bytes([3, 0]))  # BT_SECURITY_HIGH, as listenUsingL2capChannel() asks for
server.listen(1)
got, size = ctypes.create_string_buffer(14), ctypes.c_uint32(14)
libc.getsockname(server.fileno(), got, ctypes.byref(size))
psm = got.raw[2:4]
link = None


def serve():
    global link
    while True:
        fd = libc.accept(server.fileno(), None, None)
        link = socket.socket(fileno=fd, family=31, type=socket.SOCK_SEQPACKET)
        log("LINK up")
        link.send(b'{"t":"hello","v":1,"name":"Test Watch"}\n')
        while True:
            try:
                data = link.recv(65536)
            except OSError:
                data = b""
            if not data:
                break
            with open(LOG, "ab") as f:
                f.write(data)
        log("LINK down")
        link.close()


class Object(dbus.service.Object):
    def __init__(self, bus, path, iface, props):
        super().__init__(bus, path)
        self.path, self.iface, self.props = path, iface, props

    @dbus.service.method(PROPS, in_signature="s", out_signature="a{sv}")
    def GetAll(self, _iface):
        return self.props

    @dbus.service.method("org.bluez.GattCharacteristic1", in_signature="a{sv}", out_signature="ay")
    def ReadValue(self, _options):
        log("PSM read")
        return dbus.ByteArray(psm)

    @dbus.service.method("org.bluez.LEAdvertisement1")
    def Release(self):
        pass


class Root(dbus.service.Object):
    @dbus.service.method("org.freedesktop.DBus.ObjectManager", out_signature="a{oa{sa{sv}}}")
    def GetManagedObjects(self):
        return {o.path: {o.iface: o.props} for o in (service, char)}


class Agent(dbus.service.Object):
    @dbus.service.method("org.bluez.Agent1", in_signature="ou")
    def RequestConfirmation(self, _device, passkey):
        log(f"CODE {passkey:06d}")

    @dbus.service.method("org.bluez.Agent1", in_signature="os")
    def AuthorizeService(self, _device, _uuid):
        pass

    @dbus.service.method("org.bluez.Agent1")
    def Cancel(self):
        log("CANCEL")

    @dbus.service.method("org.bluez.Agent1")
    def Release(self):
        pass


dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
bus = dbus.SystemBus()
root = Root(bus, "/fake")
service = Object(bus, "/fake/s", "org.bluez.GattService1", {"UUID": SERVICE, "Primary": True})
char = Object(bus, "/fake/s/c", "org.bluez.GattCharacteristic1",
              {"UUID": PSM, "Service": dbus.ObjectPath("/fake/s"), "Flags": ["encrypt-authenticated-read"]})
advert = Object(bus, "/fake/ad", "org.bluez.LEAdvertisement1",
                {"Type": "peripheral", "ServiceUUIDs": [SERVICE], "LocalName": "Test Watch"})
agent = Agent(bus, "/fake/agent")
adapter = bus.get_object("org.bluez", ADAPTER)
none = dbus.Dictionary({}, signature="sv")


def advertise(on):
    m = dbus.Interface(adapter, "org.bluez.LEAdvertisingManager1")
    if on:
        m.RegisterAdvertisement("/fake/ad", none, reply_handler=lambda: log("ADVERTISING"),
                                error_handler=lambda e: log(f"ERROR {e}"))
    else:
        m.UnregisterAdvertisement("/fake/ad")


def command(source, _condition):
    line = source.readline().strip()
    if line == "away":
        # Out of range: gone, and not to be found.
        advertise(False)
        for path, ifaces in dbus.Interface(bus.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager").GetManagedObjects().items():
            if path.startswith(ADAPTER + "/") and ifaces.get("org.bluez.Device1", {}).get("Connected"):
                dbus.Interface(bus.get_object("org.bluez", path), "org.bluez.Device1").Disconnect()
    elif line == "back":
        advertise(True)
    elif line:
        link.send(line.encode() + b"\n")
    return True


m = dbus.Interface(bus.get_object("org.bluez", "/org/bluez"), "org.bluez.AgentManager1")
m.RegisterAgent("/fake/agent", "DisplayYesNo")
m.RequestDefaultAgent("/fake/agent")
dbus.Interface(adapter, "org.bluez.GattManager1").RegisterApplication(
    "/fake", none, reply_handler=lambda: advertise(True), error_handler=lambda e: log(f"ERROR {e}"))
threading.Thread(target=serve, daemon=True).start()
GLib.io_add_watch(os.fdopen(os.open(FIFO, os.O_RDWR), "r", buffering=1), GLib.IO_IN, command)
GLib.MainLoop().run()
