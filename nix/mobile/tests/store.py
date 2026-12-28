"""Drives rime-apps-helper through an app's whole life, as the person holding the phone. For store.nix.

store.py <first|second>: `first` finds and gets the test app; `second`, once the repository has a newer build, updates
and removes it.
"""
import json
import subprocess
import sys
import threading

APP = "org.rime.TestHello"


class Store:
    def __init__(self):
        self.p = subprocess.Popen(["rime-apps-helper"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.state, self.tag, self.seen = None, 0, []
        self.until(lambda s: s["catalog"] == "ready", "the list of apps")

    def hear(self):
        # A helper that has given up says nothing more, and reading would wait for ever.
        silence = threading.Timer(600, self.p.kill)
        silence.start()
        line = self.p.stdout.readline()
        silence.cancel()
        assert line, f"the helper stopped, or said nothing for ten minutes. Last heard: {self.state}"
        e = json.loads(line)
        if e["ev"] == "state":
            self.state = e
        elif e["ev"] == "job":
            self.seen.append(e["job"]["step"])
        return e

    def until(self, true, what):
        while not (self.state and true(self.state)):
            self.hear()
        print("ok:", what, flush=True)

    def ask(self, do, **args):
        self.tag += 1
        self.p.stdin.write(json.dumps({"do": do, "tag": self.tag, **args}) + "\n")
        self.p.stdin.flush()
        while (e := self.hear())["ev"] != "done" or e["tag"] != self.tag:
            pass
        assert e["ok"], (do, e)
        return e

    def job(self, act, **args):
        self.seen = []
        self.ask(act, id=APP, kind="flathub", name="Test Hello", **args)
        while (e := self.hear())["ev"] != "ended":
            pass
        assert e["ok"], e
        print("ok:", act, self.seen, flush=True)


def says():
    return subprocess.run(["flatpak", "run", APP], capture_output=True, text=True, check=True).stdout.strip()


store = Store()
if sys.argv[1] == "first":
    found = store.ask("search", text="hello")["apps"]
    assert [(a["id"], a["fit"]) for a in found] == [(APP, "phone")], found
    assert found[0]["icon"].endswith(".png"), found
    cost = store.ask("cost", id=APP)
    assert cost["space"] > 0 and {"The internet", "Your Music"} <= {r["what"] for r in cost["reach"]}, cost
    store.job("install")
    store.until(lambda s: APP in s["installed"], "it is installed")
    assert says() == "hello from build 1", says()
else:
    store.ask("check")
    store.until(lambda s: any(u["id"] == APP for u in s["updates"]), "the update is seen")
    store.job("update")
    store.until(lambda s: not s["updates"], "nothing is left to update")
    assert says() == "hello from build 2", says()
    store.job("remove", data=True)
    store.until(lambda s: APP not in s["installed"], "it is gone")
    left = subprocess.run(["flatpak", "list", "--system", "--columns=application"], capture_output=True, text=True, check=True).stdout.split()
    assert "org.rime.TestPlatform" not in left, left
