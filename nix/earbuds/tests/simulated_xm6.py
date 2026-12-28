"""A WF-1000XM6 and the BlueZ it is paired with, for the end-to-end check of rime-buds.

The earbuds' replies are the ones real units sent on firmware 2.0.5, and the rules they enforce are the ones seen on
them: they acknowledge everything, ignore noise changes while no earbud is worn, ignore the older equaliser record,
and refuse some changes silently unless questions are allowed. BlueZ is only as much of org.bluez as rime-buds uses,
on a private bus. The control channel is a socket pair, handed over as BlueZ hands over an RFCOMM socket.
"""

import os
import socket
import threading

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

MDR = "956c7b26-d49a-4ba8-b03f-b17d393cb6e2"
ADAPTER = "/org/bluez/hci0"
ADDRESS = "00:11:22:33:44:55"
DEVICE = ADAPTER + "/dev_" + ADDRESS.replace(":", "_")
PHONE = "AA:BB:CC:00:00:01"
LAPTOP = "AA:BB:CC:00:00:02"
TABLET = "AA:BB:CC:00:00:03"

T1, T2, ACK = 0x0C, 0x0E, 0x01
h = bytes.fromhex

SUPPORT1 = h(
    "0700 31 10FF 12FF 13FF 14FF 15FF 16FF 17FF 23FF 2538 11FF 27FF 29FF 2AFF 92FF 5713 56FF 6D0B 7102 90FF A114 C1FF"
    "C2FF E21D F13A FC0D F635 F943 D13D D43B 94FF 4030 423C 44FF FF2F 2B36 19FF F328 E60E E71C D222 EB10 B717 FD2D"
    "B61F B044 B245 B821 3441 F425"
)
SUPPORT2 = h("0700 11 423F 53FF 54FF F1FF 60FF 61FF F2FF 63FF F634 F527 2237 F933 34FF FDFF F832 3305 31FF")
GENERAL = {0xD1: b"SIDETONE_SETTING", 0xD2: b"MULTIPOINT_SETTING", 0xD4: b"TWS_ONE_SIDE_USE_NCASM_SETTING"}


def frame(kind, seq, payload=b""):
    body = bytes([kind, seq]) + len(payload).to_bytes(4, "big") + payload
    body += bytes([sum(body) & 0xFF])
    out = bytearray([0x3E])
    for b in body:
        out += bytes([0x3D, b & 0xEF]) if b in (0x3C, 0x3D, 0x3E) else bytes([b])
    return bytes(out + b"\x3c")


class Earbuds:
    def __init__(self, bluez):
        self.bluez = bluez
        self.lock = threading.Lock()
        self.sock = None
        self.opened = 0
        self.unknown = []
        self.worn = 0  # WearingStatusCode: 0 both, 4 none
        self.noise = bytearray(h("0101 01 00 14 01 00"))
        self.stc, self.stc_detail = 1, bytearray([0, 1])
        self.preset, self.bands = 0, {p: bytearray([6] * 10) for p in (0, 0x30, 0x31, 0x32, 0x33, 0xA0, 0xA1, 0xA2)}
        self.bands[0x30][:] = h("09 09 08 07 06 06 06 06 06 06")
        self.mode, self.dsee, self.pause = 1, 0, 0
        self.touch = bytearray([0x35, 0x20])
        self.auto_off = bytearray([0x10, 0x04])
        self.general = {0xD1: 1, 0xD2: 0, 0xD4: 1}
        self.voice = 0
        self.devices = {PHONE: [1, 0x5A020C, b"Phone"], LAPTOP: [2, 0x6C010C, b"Laptop"], TABLET: [0, 0x5A0110, b"T"]}
        self.playing = 1
        self.alerts = False
        self.pending = None
        self.off = False
        # Faults a test asks for.
        self.drop_acks = 0
        self.repeat_replies = False
        self.question = None
        self.deaf = False

    # The channel

    def attach(self, sock):
        self.sock, self.seq = sock, 0
        self.opened += 1
        threading.Thread(target=self.serve, args=(sock,), daemon=True).start()

    def detach(self):
        sock, self.sock = self.sock, None
        if sock:
            sock.close()

    def serve(self, sock):
        buf = b""
        last = None
        while True:
            try:
                data = sock.recv(4096)
            except OSError:
                return
            if not data:
                if self.sock is sock:
                    self.detach()
                return
            buf += data
            while b"\x3c" in buf:
                raw, buf = buf.split(b"\x3c", 1)
                kind, seq, payload = self.decode(raw)
                if kind == ACK:
                    continue
                if self.drop_acks:
                    self.drop_acks -= 1
                    continue
                self.send(sock, frame(ACK, 1 - seq))
                # A frame sent again is acknowledged and not acted on twice.
                if (seq, payload) == last:
                    continue
                last = (seq, payload)
                with self.lock:
                    replies = self.handle(kind, payload)
                for reply_kind, reply in replies:
                    data = frame(reply_kind, self.seq, reply)
                    self.send(sock, data * 2 if self.repeat_replies else data)
                    self.seq ^= 1

    @staticmethod
    def send(sock, data):
        try:
            sock.sendall(data)
        except OSError:
            pass

    @staticmethod
    def decode(raw):
        raw = raw[raw.index(0x3E) + 1:]
        out, i = bytearray(), 0
        while i < len(raw):
            if raw[i] == 0x3D:
                i += 1
                out.append(raw[i] | 0x10)
            else:
                out.append(raw[i])
            i += 1
        assert sum(out[:-1]) & 0xFF == out[-1], "bad checksum"
        assert int.from_bytes(out[2:6], "big") == len(out) - 7, "bad length"
        return out[0], out[1], bytes(out[6:-1])

    # The protocol

    def handle(self, kind, p):
        if self.deaf and p[0] in (0x28, 0x34, 0x3C, 0x48, 0x58, 0x68, 0xD8, 0xE8, 0xF8, 0xFC):
            return []
        reply = self.table1(p) if kind == T1 else self.table2(p)
        return [(kind, reply)] if reply else []

    def table1(self, p):
        fixed = {
            h("0000"): h("0100 03003033 0000"),
            h("0401"): h("05010A") + b"WF-1000XM6",
            h("0402"): h("050205") + b"2.0.5",
            h("0600"): SUPPORT1,
            h("2209"): h("23 09 55 00 54 00 64 64"),
            h("220A"): h("23 0A 30 00 1E"),
            h("1202"): h("13 02 02"),
            h("6019"): h("61 19 02 00 01 14 01 01 01 14 01"),
        }
        if p in fixed:
            return fixed[p]
        op, sub, args = p[0], p[1], p[2:]
        if (op, sub) == (0x66, 0x19):
            return h("6719") + bytes(self.noise)
        if (op, sub) == (0x68, 0x19):
            assert len(args) == 7, p.hex()
            if self.worn != 4:
                self.noise[:] = args
            return None
        if (op, sub) == (0xF6, 0x0C):
            return bytes([0xF7, 0x0C, self.stc, 1])
        if (op, sub) == (0xF8, 0x0C):
            self.stc = args[0]
            return None
        if (op, sub) == (0xFA, 0x0C):
            return h("FB0C") + bytes(self.stc_detail)
        if (op, sub) == (0xFC, 0x0C):
            self.stc_detail[:] = args
            return None
        if op == 0x50:
            # Only the ten-band record exists here.
            return h("5104 0A 0D 09 0000 3000 3100 3200 3300 A000 A100 A200 2000") if sub == 4 else None
        if (op, sub) == (0x56, 4):
            return bytes([0x57, 4, self.preset, 10]) + bytes(self.bands[self.preset])
        if op == 0x58:
            if sub == 4 and args[0] in self.bands and args[1] in (0, 10) and len(args) == 2 + args[1]:
                self.preset = args[0]
                if args[1] and self.preset >= 0xA0:
                    self.bands[self.preset][:] = args[2:]
            return None
        if (op, sub) == (0xE6, 5):
            return bytes([0xE7, 5, self.mode])
        if (op, sub) == (0xE8, 5):
            return self.ask(0x71, lambda: self.restart("mode", args[0]))
        if (op, sub) == (0xE6, 1):
            return bytes([0xE7, 1, self.dsee])
        if (op, sub) == (0xE8, 1):
            self.dsee = args[0]
            return None
        if (op, sub) == (0xF6, 1):
            return bytes([0xF7, 1, self.pause])
        if (op, sub) == (0xF8, 1):
            self.pause = args[0]
            return None
        if (op, sub) == (0xF6, 3):
            return h("F70302") + bytes(self.touch)
        if (op, sub) == (0xF8, 3):
            assert args[0] == 2, p.hex()
            pair = args[1:]

            def assign():
                self.touch[:] = pair

            if 0x20 in pair:
                return assign()
            return self.ask(0x0F, assign)
        if (op, sub) == (0x26, 5):
            return h("2705") + bytes(self.auto_off)
        if (op, sub) == (0x28, 5):
            self.auto_off[:] = args
            return None
        if (op, sub) == (0x24, 3):
            self.off = args == b"\x01"
            self.bluez.later(0.2, self.bluez.disconnect)
            return None
        if op == 0xD0:
            name = GENERAL[sub]
            return bytes([0xD1, sub, 0, 1, len(name)]) + name + b"\x01x"
        if op == 0xD6:
            return bytes([0xD7, sub, 0, self.general[sub]])
        if op == 0xD8:
            assert args[0] == 0, p.hex()
            if sub == 0xD2:
                return self.ask(0x07, lambda: self.restart("multipoint", args[1]))
            self.general[sub] = args[1]
            return None
        if (op, sub) == (0x94, 0):
            self.alerts = args[0] == 0
            return None
        if (op, sub) == (0x98, 0):
            message, change = self.pending or (None, None)
            self.pending = None
            if change and args[0] == message and args[1] == 1:
                change()
            return None
        self.unknown.append(p.hex())
        return None

    def table2(self, p):
        op, sub, args = p[0], p[1], p[2:]
        if p == h("0600"):
            return SUPPORT2
        if p == h("F200"):
            return bytes([0xF3, 0, self.worn])
        if (op, sub) == (0x36, 2):
            out = bytes([0x37, 2, len(self.devices)])
            for mac, (conn, cod, name) in self.devices.items():
                out += mac.encode() + bytes([conn]) + cod.to_bytes(3, "big") + bytes([len(name)]) + name
            return out + bytes([self.playing])
        if (op, sub) == (0x3C, 1):
            self.playing = self.devices[args.decode()][0]
            return None
        if (op, sub) == (0x3C, 2):
            device = self.devices[args[1:].decode()]
            if args[0] == 0:
                device[0] = 0
            else:
                self.bluez.later(1, lambda: device.__setitem__(0, 3))
            return None
        if (op, sub) == (0x46, 0x20):
            return bytes([0x47, 0x20, self.voice & 0xFF])
        if (op, sub) == (0x48, 0x20):
            self.voice = int.from_bytes(args[:1], "big", signed=True)
            return None
        self.unknown.append(p.hex())
        return None

    def ask(self, message, change):
        """Asks before a change, or drops it without a word when questions are off."""
        if self.alerts:
            message = self.question or message
            self.pending = (message, change)
            return bytes([0x99, 0, message, 1])
        return None

    def restart(self, what, value):
        """The buds drop their connections, apply the change and come back."""
        if what == "mode":
            self.mode = value
        else:
            self.general[0xD2] = value
        self.bluez.later(0.1, self.bluez.disconnect)
        self.bluez.later(1.5, self.bluez.connect)


class Properties(dbus.service.Object):
    def __init__(self, bus, path, interface, props):
        super().__init__(bus, path)
        self.interface, self.props = interface, props

    @dbus.service.method(dbus.PROPERTIES_IFACE, in_signature="s", out_signature="a{sv}")
    def GetAll(self, _interface):
        return self.props

    @dbus.service.method(dbus.PROPERTIES_IFACE, in_signature="ss", out_signature="v")
    def Get(self, _interface, name):
        if name not in self.props:
            raise dbus.DBusException("no such property", name="org.freedesktop.DBus.Error.InvalidArgs")
        return self.props[name]

    @dbus.service.signal(dbus.PROPERTIES_IFACE, signature="sa{sv}as")
    def PropertiesChanged(self, interface, changed, invalidated):
        pass

    def change(self, **values):
        self.props.update(values)
        self.PropertiesChanged(self.interface, values, [])


class Device(Properties):
    def __init__(self, bus, bluez):
        self.bluez = bluez
        super().__init__(bus, DEVICE, "org.bluez.Device1", {
            "Address": ADDRESS, "AddressType": "public", "Name": "WF-1000XM6", "Alias": "WF-1000XM6",
            "Paired": True, "Bonded": True, "Trusted": True, "Blocked": False, "Connected": False,
            "ServicesResolved": True, "Adapter": dbus.ObjectPath(ADAPTER), "LegacyPairing": False,
            "UUIDs": dbus.Array(["0000110b-0000-1000-8000-00805f9b34fb", MDR], signature="s"),
        })

    @dbus.service.method("org.bluez.Device1", in_signature="s", async_callbacks=("done", "fail"))
    def ConnectProfile(self, uuid, done, fail):
        assert uuid == MDR, uuid
        bluez = self.bluez
        if bluez.busy or bluez.buds.sock:
            fail(dbus.DBusException("Device or resource busy", name="org.bluez.Error.Failed"))
            return
        ours, theirs = socket.socketpair()
        done()
        profile = dbus.Interface(bluez.bus.get_object(*bluez.profile), "org.bluez.Profile1")
        bluez.buds.attach(ours)
        profile.NewConnection(
            dbus.ObjectPath(DEVICE), dbus.types.UnixFd(theirs.fileno()), dbus.Dictionary({}, signature="sv"),
            reply_handler=lambda: None, error_handler=print,
        )
        theirs.close()


    @dbus.service.method("org.bluez.Device1")
    def Connect(self):
        if self.bluez.asleep:
            raise dbus.DBusException("br-connection-page-timeout", name="org.bluez.Error.Failed")
        self.bluez.connect()

    @dbus.service.method("org.bluez.Device1")
    def Disconnect(self):
        self.bluez.disconnect()


class Bluez(dbus.service.Object):
    """org.bluez with one adapter and one pair of earbuds."""

    def __init__(self):
        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
        dbus.mainloop.glib.threads_init()
        self.bus = dbus.SystemBus()
        self.name = dbus.service.BusName("org.bluez", self.bus)
        super().__init__(self.bus, "/")
        self.buds = Earbuds(self)
        self.busy = False
        self.asleep = False
        self.profile = None
        self.adapter = Properties(self.bus, ADAPTER, "org.bluez.Adapter1", {
            "Address": "00:00:00:00:00:01", "AddressType": "public", "Name": "phone", "Alias": "phone",
            "Powered": True, "Discovering": False, "UUIDs": dbus.Array([], signature="s"),
        })
        self.device = Device(self.bus, self)
        self.manager = ProfileManager(self.bus, self)
        self.InterfacesAdded(dbus.ObjectPath(ADAPTER), {self.adapter.interface: self.adapter.props})
        threading.Thread(target=GLib.MainLoop().run, daemon=True).start()

    @dbus.service.method("org.freedesktop.DBus.ObjectManager", out_signature="a{oa{sa{sv}}}")
    def GetManagedObjects(self):
        return {o._object_path: {o.interface: o.props} for o in (self.adapter, self.device)}

    @dbus.service.signal("org.freedesktop.DBus.ObjectManager", signature="oa{sa{sv}}")
    def InterfacesAdded(self, path, interfaces):
        pass

    @staticmethod
    def later(seconds, call):
        def once():
            call()
            return False

        GLib.timeout_add(int(seconds * 1000), once)

    def connect(self):
        self.device.change(Connected=True)

    def disconnect(self):
        self.buds.detach()
        self.device.change(Connected=False)


class ProfileManager(dbus.service.Object):
    def __init__(self, bus, bluez):
        super().__init__(bus, "/org/bluez")
        self.bluez = bluez

    @dbus.service.method("org.bluez.ProfileManager1", in_signature="osa{sv}", sender_keyword="sender")
    def RegisterProfile(self, path, uuid, options, sender=None):
        assert uuid == MDR and options["Role"] == "client", (uuid, options)
        self.bluez.profile = (sender, path)

    @dbus.service.method("org.bluez.ProfileManager1", in_signature="o")
    def UnregisterProfile(self, path):
        self.bluez.profile = None


assert os.environ.get("DBUS_SYSTEM_BUS_ADDRESS"), "run this on a private bus: tests/run.sh"
