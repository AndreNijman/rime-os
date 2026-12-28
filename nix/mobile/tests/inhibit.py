"""rime-inhibit-bridge under real Chromium: a connected call holds one logind idle inhibitor, and nothing else does.

Run on a private session bus. logind is a stand-in on a second one; it hands out a pipe, as the real one does, so a
released inhibitor shows as the end of that pipe. Chromium needs a window: headless, it asks for nothing.
"""
import asyncio
import os
import subprocess
import sys

from dbus_next import BusType, DBusError
from dbus_next.aio import MessageBus
from dbus_next.service import ServiceInterface, method

chromium, bridge = sys.argv[1:3]
CALL = """data:text/html,<script>
const a = new RTCPeerConnection(), b = new RTCPeerConnection();
a.onicecandidate = (e) => b.addIceCandidate(e.candidate); b.onicecandidate = (e) => a.addIceCandidate(e.candidate);
a.onconnectionstatechange = () => { if (a.connectionState == 'connected') setTimeout(() => { a.close(); b.close() }, 4000) };
a.createDataChannel('x');
(async () => { await a.setLocalDescription(); await b.setRemoteDescription(a.localDescription);
  await b.setLocalDescription(); await a.setRemoteDescription(b.localDescription) })()</script>"""


class Logind(ServiceInterface):
    def __init__(self):
        super().__init__("org.freedesktop.login1.Manager")
        self.held = []  # (arguments, our end of the pipe)

    @method()
    def Inhibit(self, what: "s", who: "s", why: "s", mode: "s") -> "h":
        ours, theirs = os.pipe()
        os.set_blocking(ours, False)
        self.held.append(((what, who, why, mode), ours))
        asyncio.get_running_loop().call_later(1, os.close, theirs)
        return theirs

    def active(self):
        def open_(fd):
            try:
                return os.read(fd, 1) != b""
            except BlockingIOError:
                return True

        # Chromium also asks logind itself, to delay a shutdown while it saves. That holds off no sleep.
        return [arguments for arguments, fd in self.held if arguments[0] == "idle" and open_(fd)]


async def until(what, condition, seconds=30):
    for _ in range(seconds * 10):
        if condition():
            return
        await asyncio.sleep(0.1)
    raise AssertionError(f"timed out: {what}")


async def client():
    bus = await MessageBus(bus_type=BusType.SESSION).connect()
    path = "/org/freedesktop/PowerManagement/Inhibit"
    proxy = bus.get_proxy_object("org.freedesktop.PowerManagement", path,
                                 await bus.introspect("org.freedesktop.PowerManagement", path))
    return bus, proxy.get_interface("org.freedesktop.PowerManagement.Inhibit")


async def main():
    system = await MessageBus(bus_type=BusType.SYSTEM, negotiate_unix_fd=True).connect()
    logind = Logind()
    system.export("/org/freedesktop/login1", logind)
    await system.request_name("org.freedesktop.login1")

    process = subprocess.Popen([bridge])
    for _ in range(100):
        try:
            one, first = await client()
            break
        except DBusError:
            await asyncio.sleep(0.1)

    cookie = await first.call_inhibit("app", "a reason")
    assert logind.active() == [("idle", "app", "a reason", "block")], logind.active()
    other, second = await client()
    try:
        await second.call_un_inhibit(cookie)
    except DBusError:
        pass
    else:
        raise AssertionError("one app released another's inhibitor")
    await first.call_un_inhibit(cookie)
    await asyncio.sleep(1.5)
    assert logind.active() == [], "released, but still held"
    await second.call_inhibit("app", "then it crashed")
    other.disconnect()
    await asyncio.sleep(1.5)
    assert logind.active() == [], "an app that left the bus keeps the phone awake"
    print("the bridge holds, releases and cleans up")

    browser = subprocess.Popen([chromium, "--ozone-platform=wayland", "--no-sandbox", "--user-data-dir=" + os.environ["HOME"] + "/call",
                                "--no-first-run", "--disable-features=WebRtcHideLocalIpsWithMdns", CALL],
                               stderr=subprocess.DEVNULL)
    try:
        await until("Chromium asks to stay awake for a call", logind.active)
        print("in a call:", logind.active())
        await until("Chromium lets go when the call ends", lambda: not logind.active())
        print("call over: nothing held")
    finally:
        browser.terminate()
        browser.wait()
        process.terminate()


asyncio.run(main())
