"""What reaches Android while it is frozen.

Google's push service holds one TCP connection per device, and every app's messages and calls come over it. The kernel
keeps that connection open for a frozen Android, answers for it and stores what arrives. So Android only has to wake when
something has arrived, and now and then to say it is still there, before the other end gives the connection up.
Standard library only. Waiting costs nothing: the kernel drops every other packet before this program sees it."""
import ctypes
import os
import socket
import struct
import time

LINK = "waydroid0"
PORTS = 5228, 5230              # the push service's, at its end
STILL_THERE = 19 * 60           # just under the phone's own wake-up for the same connection (rime.phone.sleep.wakeForPush)
ETH_P_ALL, SO_ATTACH_FILTER = 3, 26

# Classic BPF on an IPv4 packet, which is all Waydroid's link carries: (code, jump if true, jump if false, value).
FILTER = [
    (0x30, 0, 0, 9),            # the protocol
    (0x15, 0, 9, socket.IPPROTO_TCP),
    (0x28, 0, 0, 6),            # a later fragment has no TCP header
    (0x45, 7, 0, 0x1fff),
    (0xb1, 0, 0, 0),            # x = length of the IP header
    (0x48, 0, 0, 0),            # the sender's port
    (0x35, 0, 4, PORTS[0]),
    (0x25, 3, 0, PORTS[1]),
    (0x50, 0, 0, 13),           # the flags
    (0x45, 0, 1, 0x0d),         # data (PSH), or the connection's end (FIN, RST)
    (0x06, 0, 0, 1),            # keep one byte: that it came is all that matters here
    (0x06, 0, 0, 0),
]


class Push:
    """Two descriptors that become readable when a frozen Android has to wake."""

    def __init__(self, link=LINK):
        program = ctypes.create_string_buffer(b"".join(struct.pack("HBBI", *step) for step in FILTER))
        self.packets = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM | socket.SOCK_NONBLOCK, 0)
        self.packets.setsockopt(socket.SOL_SOCKET, SO_ATTACH_FILTER,
                                struct.pack("HL", len(FILTER), ctypes.addressof(program)))
        self.packets.bind((link, ETH_P_ALL))
        # Counts the time the phone itself was asleep, but does not wake the phone.
        self.timer = os.timerfd_create(time.CLOCK_BOOTTIME, flags=os.TFD_NONBLOCK | os.TFD_CLOEXEC)

    def forget(self):
        """Android has seen what came so far. What comes from here on counts, also while it is being frozen."""
        while True:
            try:
                self.packets.recv(1)
            except BlockingIOError:
                break
            except OSError:         # the link went down, which is said once
                continue
        os.timerfd_settime(self.timer, initial=STILL_THERE)
