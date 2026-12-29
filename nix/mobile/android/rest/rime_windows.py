"""The windows open in the phone's session, as Rime's own app switcher learns of them (wlr-foreign-toplevel-management).
Standard library only. Waiting for a change costs nothing: it sleeps on the compositor's socket."""
import os
import select
import socket
import struct
import time

MANAGER = "zwlr_foreign_toplevel_manager_v1"
DISPLAY, REGISTRY, SYNC, LIST = 1, 2, 3, 4


class Windows:
    def __init__(self, path):
        self.link = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.link.connect(path)
        self.data, self.open, self.coming, self.found, self.synced = b"", {}, {}, None, False
        self.send(DISPLAY, 1, struct.pack("=I", REGISTRY))
        self.send(DISPLAY, 0, struct.pack("=I", SYNC))
        self.wait(lambda: self.synced, 5)
        if self.found is None:
            raise OSError("the compositor does not list its windows")
        number, version = self.found
        self.synced = False
        self.send(REGISTRY, 0, struct.pack("=I", number) + text(MANAGER) + struct.pack("=II", min(version, 3), LIST))
        self.next_sync = LIST + 1
        self.send(DISPLAY, 0, struct.pack("=I", self.next_sync))
        self.wait(lambda: self.synced, 5)

    def send(self, target, code, body=b""):
        self.link.sendall(struct.pack("=II", target, (8 + len(body)) << 16 | code) + body)

    def wait(self, test, seconds=None):
        """Until test() is true. False when the time runs out first."""
        end = None if seconds is None else time.monotonic() + seconds
        while not test():
            left = None if end is None else end - time.monotonic()
            if left is not None and left <= 0 or not select.select([self.link], [], [], left)[0]:
                return False
            self.take()
        return True

    def take(self):
        """Reads what the compositor has sent."""
        more = self.link.recv(1 << 16)
        if not more:
            raise OSError("the session ended")
        self.data += more
        while len(self.data) >= 8:
            target, head = struct.unpack_from("=II", self.data)
            size = head >> 16
            if len(self.data) < size:
                break
            body, self.data = self.data[8:size], self.data[size:]
            self.event(target, head & 0xffff, body)

    def event(self, target, code, body):
        if target == DISPLAY and code == 0:
            raise OSError("the compositor refused: " + body[12:].decode(errors="replace"))
        if target == REGISTRY and code == 0:
            number, size = struct.unpack_from("=II", body)
            if body[8:8 + size - 1].decode() == MANAGER:
                self.found = number, struct.unpack_from("=I", body, len(body) - 4)[0]
        elif target == LIST and code == 0:
            self.coming[struct.unpack("=I", body)[0]] = ""
        elif target in self.coming:
            if code == 1:
                size = struct.unpack_from("=I", body)[0]
                self.coming[target] = body[4:4 + size - 1].decode(errors="replace")
            elif code == 5 and self.coming[target]:
                self.open[target] = self.coming[target]
            elif code == 6:
                self.open.pop(target, None)
                del self.coming[target]
                self.send(target, 7)
        elif target in (SYNC, getattr(self, "next_sync", SYNC)) and code == 0:
            self.synced = True

    def named(self, test):
        return [window for window, name in self.open.items() if test(name)]


def text(value):
    data = value.encode() + b"\0"
    return struct.pack("=I", len(data)) + data + b"\0" * (-len(data) % 4)


def of_session(uid=1000):
    folder = f"/run/user/{uid}"
    names = [n for n in os.listdir(folder) if n.startswith("wayland-") and not n.endswith(".lock")]
    if not names:
        raise OSError("nobody's session is running")
    return Windows(f"{folder}/{max(names, key=lambda n: os.path.getmtime(f'{folder}/{n}'))}")
