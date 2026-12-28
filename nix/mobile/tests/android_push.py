"""rime_push.py on a real link. A stopped process with a real connection stands in for a frozen Android."""
import os
import select
import signal
import socket
import subprocess
import sys

sys.path.insert(0, sys.argv[1])
import rime_push

HERE = "192.168.240.1"
android = """
import socket
push, other = (socket.create_connection(("192.168.240.1", port)) for port in (5228, 443))
print("ready", flush=True)
while text := push.recv(100):
    print(text.decode(), flush=True)
"""
servers = [socket.create_server((HERE, port)) for port in (5228, 443)]
process = subprocess.Popen(["nsenter", "--target", sys.argv[2], "--net", sys.executable, "-c", android],
                           stdout=subprocess.PIPE, text=True)
push, other = (server.accept()[0] for server in servers)
assert process.stdout.readline() == "ready\n"
arrivals = rime_push.Push()


def comes(source, seconds):
    return bool(select.select([source], [], [], seconds)[0])


os.kill(process.pid, signal.SIGSTOP)
arrivals.forget()
assert not comes(arrivals.packets, 1), "woken by nothing"
other.send(b"an advert")
assert not comes(arrivals.packets, 0.5), "woken by something that is not the push service"
push.send(b"a message")
assert comes(arrivals.packets, 1), "slept through a message"
arrivals.forget()
assert not comes(arrivals.packets, 1), "woken twice by one message: the kernel did not answer for Android"
os.kill(process.pid, signal.SIGCONT)
assert process.stdout.readline() == "a message\n", "the message was lost"
print("a frozen Android keeps its push connection, wakes for a message only, and still gets it")

os.kill(process.pid, signal.SIGSTOP)
arrivals.forget()
push.close()
assert comes(arrivals.packets, 1), "slept through the end of its connection"
process.kill()
rime_push.STILL_THERE = 0.5
arrivals.forget()
assert not comes(arrivals.timer, 0.2) and comes(arrivals.timer, 1)
arrivals.forget()
assert not comes(arrivals.timer, 0.2), "the clock was not set again"
print("the end of the connection and the clock wake it too")
