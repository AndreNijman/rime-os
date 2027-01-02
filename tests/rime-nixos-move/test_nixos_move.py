"""Unit suite for files/system/libexec/rime-nixos-move (the automatic move `rime update` runs on bootc).

Runs the shipped program as a module with its paths pointed into a temporary root, a fake bridge (a script that
logs its argv and answers from a control file) and a fake registry (OPENER) that serves an OCI artifact the way GHCR
does: a Bearer challenge, the manifest by digest, blobs through a redirect to a blob store that honours Range.
Nothing here touches the network, the machine's disks or btrfs.
"""
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

PROG = os.environ.get("RIME_NIXOS_MOVE_PROG") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "files", "system", "libexec", "rime-nixos-move")
GATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "files", "system", "nixos-move",
                         "nixos-move.json")
SHIPPED_GATE = {"automatic": True,
                "payload": "ghcr.io/andrenijman/rime-os-nixos-payload@sha256:"
                           "735d3ab855433db4820d63f0b2f6f84deb8569ffe32acd0ab87c7c4f9a591e29",
                "bootc_until": "2027-02-01", "serial": 4}


def load():
    loader = importlib.machinery.SourceFileLoader("rime_nixos_move", PROG)
    spec = importlib.util.spec_from_loader("rime_nixos_move", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def jload(path):
    with open(path) as f:
        return json.load(f)


def sha(b):
    return "sha256:" + hashlib.sha256(b).hexdigest()


FILES = {
    "manifest.json": b'{"toplevel": "/nix/store/x"}',
    "manifest.json.sig": b"rime-bridge-payload-1:sig",
    "store.tar.zst": os.urandom(300_000),
    "registration": b"reg" * 1000,
    "preview.tar": b"p" * 5000,
}


def oci_manifest(files=FILES, extra=None):
    layers = [{"mediaType": "application/vnd.oci.image.layer.v1.tar", "digest": sha(b), "size": len(b),
               "annotations": {"org.opencontainers.image.title": t}} for t, b in files.items()]
    if extra:
        layers.append(extra)
    return json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                       "artifactType": "application/vnd.rimeos.bridge-payload.v1", "layers": layers}).encode()


UNTIL = "2027-01-14"


class Hdrs(dict):
    def get(self, k, d=None):
        for key, v in self.items():
            if key.lower() == k.lower():
                return v
        return d


class Cut(io.BytesIO):
    """A body that fails after `n` bytes, like a connection reset."""

    def __init__(self, data, n):
        super().__init__(data)
        self.n = n

    def read(self, size=-1):
        if self.tell() >= self.n:
            raise OSError("connection reset by peer")
        size = min(size if size and size > 0 else 1 << 30, self.n - self.tell())
        return super().read(size)


class FakeRegistry:
    def __init__(self, manifest=None, blobs=None):
        self.manifest = manifest if manifest is not None else oci_manifest()
        self.digest = sha(self.manifest)
        self.blobs = {sha(b): b for b in FILES.values()} if blobs is None else blobs
        self.calls = []
        self.cut = {}          # digest -> bytes served before a reset (once)
        self.ignore_range = False
        self.cdn_saw_auth = False

    def __call__(self, url, headers):
        self.calls.append((url, dict(headers)))
        auth = headers.get("Authorization")
        if url.startswith("https://reg.test/token"):
            return 200, Hdrs(), io.BytesIO(b'{"token": "T0K"}')
        if url.startswith("https://cdn.test/"):
            if auth:
                self.cdn_saw_auth = True
            d = url.rsplit("/", 1)[1]
            body = self.blobs[d]
            rng = headers.get("Range")
            start = 0
            status, h = 200, Hdrs()
            if rng and not self.ignore_range:
                start = int(rng.split("=")[1].rstrip("-"))
                status, h = 206, Hdrs({"Content-Range": f"bytes {start}-{len(body) - 1}/{len(body)}"})
            data = body[start:]
            if d in self.cut:
                n = self.cut.pop(d)
                return status, h, Cut(data, n)
            return status, h, io.BytesIO(data)
        if auth != "Bearer T0K":
            return 401, Hdrs({"WWW-Authenticate": 'Bearer realm="https://reg.test/token",service="reg.test",'
                                                  'scope="repository:rime/payload:pull"'}), io.BytesIO(b"")
        if url == f"https://reg.test/v2/rime/payload/manifests/{self.digest}":
            return 200, Hdrs(), io.BytesIO(self.manifest)
        if url.startswith("https://reg.test/v2/rime/payload/blobs/"):
            d = url.rsplit("/", 1)[1]
            return 307, Hdrs({"Location": f"https://cdn.test/{d}"}), io.BytesIO(b"")
        return 404, Hdrs(), io.BytesIO(b"")


FAKE_BRIDGE = r"""#!/usr/bin/env python3
import json, os, sys
ctl = json.load(open(os.environ["FAKE_BRIDGE_CTL"]))
with open(os.environ["FAKE_BRIDGE_LOG"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
if sys.argv[1] == "check":
    refusals = ctl.get("payload_refusals" if "--payload" in sys.argv else "refusals", [])
    print(json.dumps({"refusals": refusals, "space": ctl.get("space")}))
    sys.exit(3 if refusals else 0)
if sys.argv[1] == "start":
    d = sys.argv[sys.argv.index("--payload") + 1]
    with open(os.environ["FAKE_BRIDGE_LOG"] + ".files", "w") as f:
        json.dump(sorted(os.listdir(d)), f)
    if ctl.get("start_rc", 0) == 0:
        os.makedirs(os.path.dirname(ctl["record"]), exist_ok=True)
        json.dump({"done": "now", "steps": ["done"]}, open(ctl["record"], "w"))
    sys.exit(ctl.get("start_rc", 0))
sys.exit(2)
"""

GB = 10 ** 9


class Base(unittest.TestCase):
    def setUp(self):
        self.m = load()
        self.t = tempfile.mkdtemp()
        m, t = self.m, self.t
        m.GATE = os.path.join(t, "usr/share/rime-os/nixos-move.json")
        m.START_RECORD = os.path.join(t, "var/lib/rime/nixos-bridge/state.json")
        m.ATTEMPT_DIR = os.path.join(t, "var/lib/rime/nixos-move")
        m.DOWNLOAD = os.path.join(m.ATTEMPT_DIR, "download")
        m.DOWNLOAD_OWNER = os.getuid()
        m.POWER_SUPPLY = os.path.join(t, "sys/class/power_supply")
        m.MACHINE_ID = os.path.join(t, "etc/machine-id")   # absent unless a test writes it: never this host's
        m.BRIDGE = os.path.join(t, "bridge")
        self.real_start_unit = list(m.START_UNIT)
        m.START_UNIT = []   # the start runs directly here; Download.test_start_runs_as_its_own_unit checks the unit
        m.TRIES = 2
        m.time.sleep = lambda s: None
        m.is_root = lambda: True
        self.real_bootc_newer = m.bootc_newer
        self.real_make_download_dir = m.make_download_dir
        m.bootc_newer = lambda: None
        self.made = []

        def make():   # btrfs subvolume create, as a directory
            os.makedirs(m.DOWNLOAD, exist_ok=True)
            self.made.append(m.DOWNLOAD)
        m.make_download_dir = make
        m.remove_download_dir = lambda: shutil.rmtree(m.DOWNLOAD, ignore_errors=True)
        with open(m.BRIDGE, "w") as f:
            f.write(FAKE_BRIDGE)
        os.chmod(m.BRIDGE, 0o755)
        self.ctl = os.path.join(t, "ctl.json")
        self.log = os.path.join(t, "bridge.log")
        os.environ["FAKE_BRIDGE_CTL"], os.environ["FAKE_BRIDGE_LOG"] = self.ctl, self.log
        self.control(space={"data_avail": 100 * GB, "data_need": 20 * GB})
        self.reg = FakeRegistry()
        m.OPENER = self.reg

    def tearDown(self):
        shutil.rmtree(self.t)

    def control(self, **kw):
        kw.setdefault("record", self.m.START_RECORD)
        with open(self.ctl, "w") as f:
            json.dump(kw, f)

    def gate(self, automatic=True, payload=None, raw=None, serial="default"):
        os.makedirs(os.path.dirname(self.m.GATE), exist_ok=True)
        g = {"automatic": automatic, "payload": payload if payload is not None else
             f"reg.test/rime/payload@{self.reg.digest}", "bootc_until": UNTIL}
        if serial == "default":
            serial = 1 if automatic is True else None   # the shipped off gate has none
        if serial is not None:
            g["serial"] = serial
        with open(self.m.GATE, "w") as f:
            f.write(raw if raw is not None else json.dumps(g))

    def supply(self, name, **attrs):
        d = os.path.join(self.m.POWER_SUPPLY, name)
        os.makedirs(d, exist_ok=True)
        for k, v in attrs.items():
            with open(os.path.join(d, k), "w") as f:
                f.write(v + "\n")

    def bridge_calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [json.loads(ln) for ln in f]

    def run_move(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.m.main(["run"])
        self.out = out.getvalue()
        return rc

    def attempt(self):
        return jload(os.path.join(self.m.ATTEMPT_DIR, "attempt.json"))


class Gate(Base):
    def test_the_shipped_gate_is_on_for_every_machine(self):
        # This release ships the gate on for every machine: no machine list, the payload by digest, the end date.
        with open(GATE_FILE) as f:
            self.assertEqual(json.load(f), SHIPPED_GATE)
        self.assertFalse(self.m.gate_is_off(GATE_FILE)[0])
        self.m.GATE = GATE_FILE
        on, ref, why = self.m.read_gate()
        self.assertTrue(on, why)
        self.assertEqual(ref, SHIPPED_GATE["payload"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.m.main(["status"])
        self.assertEqual(rc, self.m.EXIT_MOVED, out.getvalue())
        self.assertIn("moves it to Rime OS on NixOS", out.getvalue())

    def test_off_does_nothing_at_all(self):
        self.gate(automatic=False, payload="")
        self.assertEqual(self.run_move(), self.m.EXIT_OFF)
        self.assertEqual(self.bridge_calls(), [])
        self.assertEqual(self.reg.calls, [])
        self.assertFalse(os.path.exists(self.m.ATTEMPT_DIR))
        self.assertEqual(self.out, "")

    def test_missing_or_malformed_gate_is_off(self):
        for raw in (None, "", "{", "[]", '{"automatic": "true", "payload": "reg.test/x@sha256:' + "0" * 64 + '"}',
                    '{"automatic": 1, "payload": ""}', '{"automatic": true, "payload": "", "force": true}',
                    # truthy but not true, with everything else an on gate needs
                    '{"automatic": "true", "serial": 9, "bootc_until": "2027-01-14", "payload": "reg.test/x@sha256:' + "0" * 64 + '"}',
                    '{"automatic": 1, "serial": 9, "bootc_until": "2027-01-14", "payload": "reg.test/x@sha256:' + "0" * 64 + '"}'):
            if raw is None:
                if os.path.exists(self.m.GATE):
                    os.unlink(self.m.GATE)
            else:
                self.gate(raw=raw)
            self.assertFalse(self.m.read_gate()[0], raw)
            self.assertEqual(self.run_move(), self.m.EXIT_OFF, raw)
        self.assertEqual(self.bridge_calls(), [])

    def test_a_tag_is_never_a_payload(self):
        for ref in ("ghcr.io/andrenijman/rime-os-nixos-payload:edge", "ghcr.io/x/y@sha256:abc",
                    "ghcr.io/x/y:edge@sha256:" + "0" * 64, "http://reg.test/x@sha256:" + "0" * 64, ""):
            self.gate(payload=ref)
            self.assertFalse(self.m.read_gate()[0], ref)
        self.gate(payload="ghcr.io/andrenijman/rime-os-nixos-payload@sha256:" + "a" * 64)
        self.assertTrue(self.m.read_gate()[0])

    def test_no_environment_variable_turns_it_on(self):
        self.gate(automatic=False, payload="")
        for k in ("RIME_NIXOS_MOVE", "RIME_NIXOS_MOVE_GATE", "RIME_AUTOMATIC_MOVE"):
            os.environ[k] = "1"
        try:
            self.assertFalse(self.m.read_gate()[0])
        finally:
            for k in ("RIME_NIXOS_MOVE", "RIME_NIXOS_MOVE_GATE", "RIME_AUTOMATIC_MOVE"):
                del os.environ[k]
        with open(PROG) as f:
            self.assertNotIn("os.environ", f.read())


class ShippableOff(Base):
    """Round 5 review 1: the gate that turns the move off again is the off gate with serial N+1, and it must build:
    the build (Containerfile.base) and tests/test-rime-migrate.sh accept any off gate with a serial, and nothing that
    could turn a machine on."""
    Z = "reg.test/x@sha256:" + "0" * 64

    def check(self, raw):
        self.gate(raw=raw)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.m.main(["gate-is-off", self.m.GATE])
        return rc, out.getvalue()

    def test_the_shipped_gate_and_every_off_gate_with_a_serial_ship(self):
        with open(GATE_FILE) as f:
            self.assertEqual(json.load(f), SHIPPED_GATE)
        for raw in ('{"automatic": false, "payload": ""}', '{"automatic": false, "payload": "", "serial": 0}',
                    '{"automatic": false, "payload": "", "serial": 2}',
                    '{"automatic": false, "payload": "", "serial": 7, "machines": []}'):
            rc, out = self.check(raw)
            self.assertEqual(rc, 0, (raw, out))
            self.assertFalse(self.m.read_gate()[0], raw)   # and a machine reads every one of them as off

    def test_nothing_that_can_turn_a_machine_on_ships(self):
        for raw in (f'{{"automatic": true, "payload": "{self.Z}", "serial": 2, "bootc_until": "{UNTIL}"}}',
                    f'{{"automatic": true, "payload": "{self.Z}", "serial": 2, "machines": ["{"a" * 32}"]}}',
                    f'{{"automatic": false, "payload": "{self.Z}"}}',
                    f'{{"automatic": false, "payload": "", "machines": ["{"a" * 32}"]}}',
                    '{"automatic": false, "payload": "", "serial": -1}', '{"automatic": false, "payload": "", "serial": true}',
                    '{"automatic": false, "payload": "", "serial": "2"}', '{"automatic": false, "payload": "", "serial": 1.5}',
                    '{"automatic": "false", "payload": ""}', '{"automatic": 0, "payload": ""}', '{"payload": ""}',
                    '{"automatic": false}', '{"automatic": false, "payload": null}',
                    f'{{"automatic": false, "payload": "", "bootc_until": "{UNTIL}"}}',
                    '{"automatic": false, "payload": "", "force": true}', '[]', '{', ''):
            rc, out = self.check(raw)
            self.assertEqual(rc, self.m.EXIT_FAILED, (raw, out))
        os.unlink(self.m.GATE)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.m.main(["gate-is-off", self.m.GATE]), self.m.EXIT_FAILED)

    def test_turning_it_off_again_with_serial_n_plus_1_keeps_the_on_image_off_after_a_rollback(self):
        # The on image (serial 1) moved nothing here; the off image (serial 2) boots, then the machine rolls back.
        self.gate(serial=1)
        self.assertEqual(self.m.main(["record-serial"]), 0)
        self.check('{"automatic": false, "payload": "", "serial": 2}')
        self.assertEqual(self.m.main(["record-serial"]), 0)
        self.gate(serial=1)
        on, _, why = self.m.read_gate()
        self.assertFalse(on)
        self.assertIn("older than serial 2", why)
        # what a revert would have shipped (no serial) leaves the floor at 1, and the on image reads on again
        self.tearDown()
        self.setUp()
        self.gate(serial=1)
        self.m.main(["record-serial"])
        self.check('{"automatic": false, "payload": ""}')
        self.m.main(["record-serial"])
        self.gate(serial=1)
        self.assertTrue(self.m.read_gate()[0], "the documented reason a revert is not the way off")

    def test_the_check_writes_nothing(self):
        self.check('{"automatic": false, "payload": "", "serial": 3}')
        self.assertFalse(os.path.exists(self.m.ATTEMPT_DIR))


class Refusals(Base):
    def test_not_root(self):
        self.gate()
        self.m.is_root = lambda: False
        self.assertEqual(self.run_move(), self.m.EXIT_USAGE)
        self.assertEqual(self.bridge_calls(), [])

    def test_on_battery_is_deferred_before_anything(self):
        self.gate()
        self.supply("BAT0", type="Battery", scope="System")
        self.supply("AC", type="Mains", online="0")
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertIn("REFUSED [on-battery]", self.out)
        self.assertIn("plug the computer in", self.out)
        self.assertEqual(self.bridge_calls(), [])
        self.assertEqual(self.reg.calls, [])
        self.assertEqual(self.attempt()["result"], "deferred")

    def test_mains_online_or_no_battery_is_not_on_battery(self):
        self.supply("BAT0", type="Battery", scope="System")
        self.supply("ucsi-source-psy-USBC000:001", type="USB", online="1")
        self.assertFalse(self.m.on_battery())
        shutil.rmtree(self.m.POWER_SUPPLY)
        self.supply("hidpp_battery_0", type="Battery", scope="Device")   # a mouse's battery
        self.assertFalse(self.m.on_battery())

    def test_a_low_battery_from_the_bridge_is_a_deferral_and_a_layout_refusal_is_not(self):
        # M8 (2026-12-16): the bridge's own power check; a deferral is tried again at the next update
        self.gate()
        self.control(refusals=[{"name": "battery-low", "text": "the battery is at 12%"}])
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertEqual(self.attempt()["result"], "deferred")
        self.assertIn("30% or more", self.out)
        for name in ("root-lvm", "root-multi-device", "esp-shared", "separate-filesystem"):
            self.control(refusals=[{"name": name, "text": "x"}])
            self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
            self.assertEqual(self.attempt()["result"], "refused", name)
            self.assertNotIn("sudo rime migrate check --explain", self.out, name)

    def test_the_secure_boot_key_refusal_tells_the_user_what_to_run(self):
        # 2026-12-19: refused before the download, and the user is told the two ways out, both their own
        self.gate()
        self.control(refusals=[{"name": "secureboot-key-not-enrolled", "text": "Secure Boot is on"}])
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertEqual(self.attempt()["result"], "refused")
        self.assertIn("mokutil --import /usr/share/rime-os/secureboot/rime-mok.der", self.out)
        self.assertIn("turn Secure Boot off", self.out)
        self.assertEqual(self.reg.calls, [])
        self.assertNotIn("start", [c[0] for c in self.bridge_calls()])

    def test_a_check_refusal_downloads_nothing(self):
        self.gate()
        self.control(refusals=[{"name": "topology-B", "text": "topology B is not bridged"}],
                     space={"data_avail": 100 * GB, "data_need": 20 * GB})
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertIn("REFUSED [topology-B]", self.out)
        self.assertIn("keeps working on this system", self.out)
        self.assertEqual([c[0] for c in self.bridge_calls()], ["check"])
        self.assertEqual(self.reg.calls, [])
        self.assertEqual(self.attempt()["result"], "refused")

    def test_the_download_counts_against_the_space(self):
        self.gate()
        total = sum(len(b) for b in FILES.values())
        # start's own need fits, the download on top of it does not
        self.control(space={"data_avail": 20 * GB + self.m.SPACE_MARGIN + total - 1, "data_need": 20 * GB})
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertIn("REFUSED [download-space]", self.out)
        self.assertFalse(os.path.exists(self.m.DOWNLOAD))
        self.assertNotIn("start", [c[0] for c in self.bridge_calls()])
        self.control(space={"data_avail": 20 * GB + self.m.SPACE_MARGIN + total, "data_need": 20 * GB})
        self.assertEqual(self.run_move(), self.m.EXIT_MOVED)

    def test_unmeasured_space_is_refused(self):
        self.gate()
        self.control(space={"unmeasured": True})
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertIn("REFUSED [download-space]", self.out)

    def test_a_started_move_is_left_to_the_guard(self):
        self.gate()
        os.makedirs(os.path.dirname(self.m.START_RECORD))
        for rec in ({"done": "x", "steps": ["done"]}, {"steps": ["old side"]}):
            with open(self.m.START_RECORD, "w") as f:
                json.dump(rec, f)
            self.assertEqual(self.run_move(), self.m.EXIT_OFF, rec)
        self.assertEqual(self.bridge_calls(), [])

    def test_a_rolled_back_start_may_move_again(self):
        self.gate()
        os.makedirs(os.path.dirname(self.m.START_RECORD))
        with open(self.m.START_RECORD, "w") as f:
            json.dump({"failed": "x", "steps": ["old side", "rolled back"]}, f)
        self.assertEqual(self.run_move(), self.m.EXIT_MOVED)



class RefusedPolicy(Base):
    """B4, the owner's policy: a machine that cannot move keeps getting bootc security releases until the gate's
    bootc_until (30 days after the move is turned on). It is told why, what to do and that day at every refusal and in
    the update notice (status --json, which rime-update-check writes for it); nothing cuts its updates off."""

    def test_an_on_gate_without_its_end_date_is_off(self):
        ref = f"reg.test/rime/payload@{self.reg.digest}"
        for until in (None, "", "2027-02-30", "2027-1-14", "14/01/2027", 20270114):
            raw = {"automatic": True, "payload": ref, "serial": 1}
            if until is not None:
                raw["bootc_until"] = until
            self.gate(raw=json.dumps(raw))
            on, _, why = self.m.read_gate()
            self.assertFalse(on, until)
            self.assertIn("bootc_until", why)
            self.assertEqual(self.run_move(), self.m.EXIT_OFF, until)
        self.assertEqual(self.bridge_calls(), [])
        self.gate()
        self.assertTrue(self.m.read_gate()[0])

    def test_a_refusal_names_the_last_day_of_bootc_updates(self):
        self.gate()
        self.control(refusals=[{"name": "topology-B", "text": "topology B is not bridged"}])
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertIn("REFUSED [topology-B]", self.out)
        self.assertIn("install Rime OS", self.out)
        self.assertIn(f"security updates until {UNTIL}", self.out)

    def test_past_the_date_the_machine_is_told_its_updates_ended(self):
        import datetime
        before = self.m.until_line(UNTIL, today=datetime.date(2027, 1, 14))
        after = self.m.until_line(UNTIL, today=datetime.date(2027, 1, 15))
        self.assertIn(f"keeps getting security updates until {UNTIL}", before)
        self.assertIn(f"security updates ended on {UNTIL}", after)
        self.assertNotIn("keeps getting", after)

    def test_a_deferral_does_not(self):
        self.gate()
        self.supply("BAT0", type="Battery", scope="System")
        self.supply("AC", type="Mains", online="0")
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertNotIn(UNTIL, self.out)

    def status_json(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.m.main(["status", "--json"]), 0)
        return json.loads(out.getvalue())

    def test_status_json_says_what_the_notice_needs(self):
        self.gate(automatic=False, payload="")
        self.assertEqual(self.status_json()["state"], "off")
        self.gate()
        st = self.status_json()
        self.assertEqual((st["state"], st["until"]), ("moves", UNTIL))
        self.assertIn("4.5 GB", st["text"])
        self.control(refusals=[{"name": "free-space", "text": "data: 3 GB free, 20 GB needed"}])
        self.run_move()
        st = self.status_json()
        self.assertEqual((st["state"], st["name"], st["until"]), ("refused", "free-space", UNTIL))
        self.assertIn("free some disk space", st["fix"])
        self.assertIn("3 GB free", st["text"])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(self.m.main(["status"]), self.m.EXIT_MOVED)
        self.assertIn(f"security updates until {UNTIL}", out.getvalue())
        self.control(start_rc=3, space={"data_avail": 100 * GB, "data_need": 20 * GB})
        self.run_move()
        st = self.status_json()
        self.assertEqual((st["state"], st["name"]), ("failed", "start-refused"))
        self.assertIn(f"security updates until {UNTIL}", self.out)

    def test_status_never_writes(self):
        self.gate()
        before = sorted(os.listdir(self.m.ATTEMPT_DIR)) if os.path.isdir(self.m.ATTEMPT_DIR) else None
        self.status_json()
        after = sorted(os.listdir(self.m.ATTEMPT_DIR)) if os.path.isdir(self.m.ATTEMPT_DIR) else None
        self.assertEqual(before, after)



class OneMachineFirst(Base):
    """The owner's first real machine before the fleet: the gate's "machines" list. Only a listed machine reads the
    gate as on; anything malformed, empty or unmatchable is off; the list lives only in the gate file."""

    MID = "0123456789abcdef0123456789abcdef"

    def setUp(self):
        super().setUp()
        self.m.MACHINE_ID = os.path.join(self.t, "machine-id")
        with open(self.m.MACHINE_ID, "w") as f:
            f.write(self.MID + "\n")

    def listed(self, machines, until=None):
        raw = {"automatic": True, "payload": f"reg.test/rime/payload@{self.reg.digest}", "machines": machines,
               "serial": 1}
        if until is not None:
            raw["bootc_until"] = until
        self.gate(raw=json.dumps(raw))

    def test_the_id_is_systemds_app_specific_id(self):
        # the same value `systemd-id128 machine-id --app-specific=MOVE_APP_ID` prints, computed independently here
        import hashlib
        import hmac
        d = bytearray(hmac.new(bytes.fromhex(self.MID), bytes.fromhex(self.m.MOVE_APP_ID), hashlib.sha256).digest()[:16])
        d[6] = (d[6] & 0x0F) | 0x40
        d[8] = (d[8] & 0x3F) | 0x80
        self.assertEqual(self.m.move_machine_id(), d.hex())
        self.assertNotEqual(self.m.move_machine_id(), self.MID)

    @unittest.skipUnless(shutil.which("systemd-id128"), "no systemd-id128")
    def test_it_agrees_with_systemd_id128_on_this_host(self):
        # reads this host's machine id (never writes or prints it); a container with no initialised id skips
        r = subprocess.run(["systemd-id128", "machine-id", f"--app-specific={self.m.MOVE_APP_ID}"],
                           capture_output=True, text=True)
        mine = self.m.move_machine_id("/etc/machine-id")
        if r.returncode != 0 or mine is None:
            self.skipTest("this host has no usable machine id")
        self.assertEqual(mine, r.stdout.strip())

    def test_a_listed_machine_moves_without_an_end_date(self):
        self.listed([self.m.move_machine_id()])
        on, ref, why = self.m.read_gate()
        self.assertTrue(on, why)
        self.assertIn("for this computer", why)
        st = self.m.move_state()
        self.assertEqual((st["state"], st["until"]), ("moves", None))

    def test_every_other_machine_reads_it_as_off(self):
        self.listed(["f" * 32])
        on, _, why = self.m.read_gate()
        self.assertFalse(on)
        self.assertIn("not on for this computer", why)
        self.assertEqual(self.m.move_state()["state"], "off")   # so its update notice says nothing about a move
        self.assertEqual(self.run_move(), self.m.EXIT_OFF)
        self.assertEqual(self.bridge_calls(), [])
        self.assertEqual(self.reg.calls, [])

    def test_malformed_lists_are_off(self):
        mine = self.m.move_machine_id()
        for machines in ([], "", mine, [mine.upper()], [mine, 1], [mine + "0"], [None], {"a": mine}):
            self.listed(machines)
            on, _, why = self.m.read_gate()
            self.assertFalse(on, machines)
            # the owner is told the list is wrong, not that this computer is simply not on it
            self.assertIn("is not a non-empty list of machine ids", why, machines)
            self.assertEqual(self.run_move(), self.m.EXIT_OFF, machines)
        self.listed([mine], until="2027-02-30")
        self.assertFalse(self.m.read_gate()[0])
        self.assertEqual(self.bridge_calls(), [])

    def test_no_machine_id_is_off(self):
        self.listed([self.m.move_machine_id()])
        for content in (None, "", "0" * 32, "not-an-id"):
            if content is None:
                os.unlink(self.m.MACHINE_ID)
            else:
                with open(self.m.MACHINE_ID, "w") as f:
                    f.write(content)
            on, _, why = self.m.read_gate()
            self.assertFalse(on, content)
            self.assertIn("cannot be read", why, content)
            self.assertIsNone(self.m.move_machine_id(), content)
        self.assertEqual(self.run_move(), self.m.EXIT_OFF)

    def test_off_still_wins(self):
        raw = {"automatic": False, "payload": "", "machines": [self.m.move_machine_id()]}
        self.gate(raw=json.dumps(raw))
        self.assertFalse(self.m.read_gate()[0])

    def test_a_listed_machine_runs_the_move_and_a_refusal_names_no_date(self):
        self.listed([self.m.move_machine_id()])
        self.control(refusals=[{"name": "topology-B", "text": "topology B is not bridged"}])
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertIn("REFUSED [topology-B]", self.out)
        self.assertIn("no last day for them has been set", self.out)

    def test_a_listed_machine_with_no_published_payload_reads_it_as_off(self):
        # being listed is not enough: the move still needs the payload by digest in the gate, as the fleet does
        mine = self.m.move_machine_id()
        for ref in ("", None, "ghcr.io/andrenijman/rime-os-nixos-payload:edge", "ghcr.io/x/y@sha256:abc"):
            raw = {"automatic": True, "machines": [mine], "serial": 1}
            if ref is not None:
                raw["payload"] = ref
            self.gate(raw=json.dumps(raw))
            on, _, why = self.m.read_gate()
            self.assertFalse(on, ref)
            self.assertIn("is not a digest reference", why, ref)
            self.assertEqual(self.run_move(), self.m.EXIT_OFF, ref)
        self.assertEqual(self.bridge_calls(), [])
        self.assertEqual(self.reg.calls, [])

    def test_a_listed_machine_refuses_a_payload_that_is_not_the_gates(self):
        # the one-machine path is the fleet's own download: the manifest must hash to the gate's digest
        self.gate(raw=json.dumps({"automatic": True, "payload": "reg.test/rime/payload@sha256:" + "1" * 64,
                                  "machines": [self.m.move_machine_id()], "serial": 1}))
        self.reg.digest = "sha256:" + "1" * 64          # the registry serves other bytes under that digest
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertIn("REFUSED [payload-corrupt]", self.out)
        self.assertNotIn("start", [c[0] for c in self.bridge_calls()])

    def test_a_listed_machine_refuses_a_payload_the_bridge_cannot_verify(self):
        self.listed([self.m.move_machine_id()])
        self.control(payload_refusals=[{"name": "payload-signature", "text": "untrusted key"}],
                     space={"data_avail": 100 * GB, "data_need": 20 * GB})
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertIn("REFUSED [payload-signature]", self.out)
        self.assertNotIn("start", [c[0] for c in self.bridge_calls()])

    def test_the_machine_id_verb_prints_the_id(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.m.main(["machine-id"]), 0)
        self.assertEqual(out.getvalue().strip(), self.m.move_machine_id())


class DownloadDir(Base):
    """H1 (2026-12-16): the download lived in a world-writable directory (/var/tmp), where any user could make it
    first and plant a link that root then wrote through or a file swapped after the digest check. It is now inside
    root's 0700 directory, refused unless both are directories only root can enter, and every file in it is opened
    without following a link."""

    def setUp(self):
        super().setUp()
        d = os.path.join(self.t, "bin")
        os.makedirs(d)
        with open(os.path.join(d, "btrfs"), "w") as f:   # `btrfs subvolume create DIR`, as a directory
            f.write('#!/bin/sh\n[ "$1 $2" = "subvolume create" ] && mkdir "$3"\n')
        os.chmod(os.path.join(d, "btrfs"), 0o755)
        self.path = os.environ["PATH"]
        os.environ["PATH"] = d + ":" + self.path
        self.m.make_download_dir = self.real_make_download_dir
        self.gate()

    def tearDown(self):
        os.environ["PATH"] = self.path
        super().tearDown()

    def test_the_product_downloads_under_root_only_directory(self):
        prod = load()
        self.assertEqual(prod.DOWNLOAD, "/var/lib/rime/nixos-move/download")
        self.assertEqual(os.path.dirname(prod.DOWNLOAD), prod.ATTEMPT_DIR)
        self.assertEqual(prod.DOWNLOAD_OWNER, 0)
        self.assertNotIn("/var/tmp", prod.DOWNLOAD)

    def test_a_clean_machine_makes_both_private_and_moves(self):
        self.assertEqual(self.run_move(), self.m.EXIT_MOVED, self.out)
        self.assertEqual(stat.S_IMODE(os.lstat(self.m.ATTEMPT_DIR).st_mode), 0o700)

    def refused(self):
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED, self.out)
        self.assertIn("REFUSED [download-unsafe]", self.out)
        self.assertNotIn("start", [c[0] for c in self.bridge_calls()])

    def test_a_pre_created_download_directory_is_refused(self):
        os.makedirs(self.m.ATTEMPT_DIR, mode=0o700)
        os.chmod(self.m.ATTEMPT_DIR, 0o700)
        os.makedirs(self.m.DOWNLOAD)
        os.chmod(self.m.DOWNLOAD, 0o777)             # someone else's, open to everyone
        self.refused()
        self.assertTrue(os.path.isdir(self.m.DOWNLOAD), "never removed: a person looks at it")

    def test_an_open_parent_is_refused(self):
        os.makedirs(self.m.ATTEMPT_DIR)
        os.chmod(self.m.ATTEMPT_DIR, 0o1777)
        self.refused()
        self.assertFalse(os.path.exists(self.m.DOWNLOAD))

    def test_a_download_directory_that_is_a_link_is_refused(self):
        os.makedirs(self.m.ATTEMPT_DIR, mode=0o700)
        os.chmod(self.m.ATTEMPT_DIR, 0o700)
        elsewhere = os.path.join(self.t, "elsewhere")
        os.makedirs(elsewhere, mode=0o700)
        os.symlink(elsewhere, self.m.DOWNLOAD)
        self.refused()
        self.assertEqual(os.listdir(elsewhere), [])

    def test_a_part_file_that_is_a_link_is_never_written_through(self):
        os.makedirs(self.m.DOWNLOAD, mode=0o700)
        for d in (self.m.ATTEMPT_DIR, self.m.DOWNLOAD):
            os.chmod(d, 0o700)
        victim = os.path.join(self.t, "etc-shadow")
        with open(victim, "w") as f:
            f.write("root:x:1::::::\n")
        os.symlink(victim, os.path.join(self.m.DOWNLOAD, "store.tar.zst.part"))
        self.refused()
        with open(victim) as f:
            self.assertEqual(f.read(), "root:x:1::::::\n")

    def test_open_part_never_follows_a_link(self):
        # the second line of defence, should a link appear between the size check and the open
        d = os.path.join(self.t, "dl")
        os.makedirs(d, mode=0o700)
        victim = os.path.join(self.t, "victim")
        with open(victim, "w") as f:
            f.write("keep\n")
        os.symlink(victim, os.path.join(d, "x.part"))
        dfd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with self.assertRaises(self.m.Stop) as cm:
                self.m.open_part("x.part", dfd)
            self.assertEqual(cm.exception.name, "download-unsafe")
            with self.m.open_part("new.part", dfd) as f:   # a new one is made exclusively, mode 0600
                f.write(b"x")
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(d, "new.part")).st_mode), 0o600)
        finally:
            os.close(dfd)
        with open(victim) as f:
            self.assertEqual(f.read(), "keep\n")

    def test_a_finished_file_that_is_a_link_is_refused(self):
        os.makedirs(self.m.DOWNLOAD, mode=0o700)
        for d in (self.m.ATTEMPT_DIR, self.m.DOWNLOAD):
            os.chmod(d, 0o700)
        real = os.path.join(self.t, "store")
        with open(real, "wb") as f:
            f.write(FILES["store.tar.zst"])
        os.symlink(real, os.path.join(self.m.DOWNLOAD, "store.tar.zst"))
        self.refused()


class Bootc(Base):
    def fake_bootc(self, status, check_rc=0):
        d = os.path.join(self.t, "bin")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "bootc"), "w") as f:
            f.write("#!/bin/sh\n"
                    f'[ "$1" = upgrade ] && {{ echo "$*" >> {self.t}/bootc.calls; exit {check_rc}; }}\n'
                    f"cat <<'J'\n{json.dumps(status)}\nJ\n")
        os.chmod(os.path.join(d, "bootc"), 0o755)
        self.path = os.environ["PATH"]
        os.environ["PATH"] = d + ":" + self.path
        self.m.bootc_newer = self.real_bootc_newer

    def tearDown(self):
        if hasattr(self, "path"):
            os.environ["PATH"] = self.path
        super().tearDown()

    PUBLISHED = {"image": "ghcr.io/andrenijman/rime-os:rime", "transport": "registry"}

    def booted(self, current, cached=None, staged=None, origin=PUBLISHED):
        # bootc status --json as bootc writes it: status.booted.image = {image: {image, transport}, imageDigest}
        b = {"image": {"image": origin, "imageDigest": current}}
        if cached:
            b["cachedUpdate"] = {"imageDigest": cached}
        return {"status": {"booted": b, "staged": staged}}

    def test_a_staged_update_comes_first(self):
        self.gate()
        self.fake_bootc(self.booted("sha256:a", staged={"image": {"imageDigest": "sha256:b"}}))
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertIn("REFUSED [bootc-first]", self.out)
        self.assertEqual(self.bridge_calls(), [])
        self.assertEqual(self.reg.calls, [])
        self.assertEqual(self.attempt()["result"], "deferred")

    def test_a_newer_image_comes_first(self):
        self.gate()
        self.fake_bootc(self.booted("sha256:a", cached="sha256:b"))
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertIn("a newer Rime OS image", self.out)
        self.assertEqual(self.bridge_calls(), [])
        with open(os.path.join(self.t, "bootc.calls")) as f:
            self.assertIn("upgrade --check", f.read())

    def test_a_current_image_lets_the_move_run(self):
        self.gate()
        self.fake_bootc(self.booted("sha256:a", cached="sha256:a"))
        self.assertEqual(self.run_move(), self.m.EXIT_MOVED, self.out)

    def test_bootc_that_cannot_answer_defers_the_move(self):
        # M6 (2026-12-16): "nothing is known to be newer" used to read as "nothing is newer", so a machine whose bootc
        # could not reach its registry moved even when the published image had switched the gate off.
        cases = [({"not": "bootc"}, 0), (self.booted("sha256:a"), 1), ({"status": {"booted": None}}, 0),
                 ({"status": {"booted": {"image": {"image": self.PUBLISHED}}}}, 0)]
        for status, rc in cases:
            self.gate()
            self.fake_bootc(status, check_rc=rc)
            self.assertEqual(self.run_move(), self.m.EXIT_REFUSED, (status, rc))
            self.assertIn("REFUSED [bootc-unanswered]", self.out)
            self.assertEqual(self.bridge_calls(), [])
            self.assertEqual(self.reg.calls, [])
            self.assertEqual(self.attempt()["result"], "deferred")
            os.environ["PATH"] = self.path

    def test_a_local_or_pinned_origin_is_refused(self):
        for origin in ({"image": "localhost/rime:dev", "transport": "containers-storage"},
                       {"image": "/var/lib/images/rime", "transport": "oci"},
                       {"image": "localhost:5000/rime-os:rime", "transport": "registry"},
                       {"image": "127.0.0.1:5000/rime-os:rime", "transport": "registry"},
                       {"image": "ghcr.io/andrenijman/rime-os@sha256:" + "a" * 64, "transport": "registry"},
                       {"image": "ghcr.io/andrenijman/rime-os:rime@sha256:" + "a" * 64, "transport": "registry"},
                       None, {}):
            self.gate()
            self.fake_bootc(self.booted("sha256:a", origin=origin))
            self.assertEqual(self.run_move(), self.m.EXIT_REFUSED, origin)
            self.assertIn("REFUSED [origin-not-published]", self.out)
            self.assertIn("leaves it alone", self.out)
            self.assertEqual(self.bridge_calls(), [])
            self.assertEqual(self.reg.calls, [])
            self.assertEqual(self.attempt()["result"], "refused")
            os.environ["PATH"] = self.path
        self.assertIsNone(self.m.origin_refusal(self.PUBLISHED))
        self.assertIsNone(self.m.origin_refusal({"image": "10.0.2.2:5000/rime-os:lab", "transport": "registry"}))


class GateSerial(Base):
    """M6: an older gate never turns the move back on after a newer one (higher serial) turned it off."""

    def floor(self):
        return jload(os.path.join(self.m.ATTEMPT_DIR, "gate-serial.json"))["serial"]

    def test_an_on_gate_needs_a_serial(self):
        for serial in (None, "1", -1, 1.5, True, [1]):
            self.gate(serial=serial)
            on, _, why = self.m.read_gate()
            self.assertFalse(on, serial)
            self.assertIn("serial", why)
            self.assertEqual(self.run_move(), self.m.EXIT_OFF)
        self.assertEqual(self.bridge_calls(), [])

    def test_an_older_gate_after_a_newer_off_gate_is_off(self):
        self.gate(automatic=False, payload="", serial=5)
        self.assertEqual(self.run_move(), self.m.EXIT_OFF)
        self.assertEqual(self.floor(), 5)
        self.gate(serial=4)     # an older image came back, its gate on
        on, _, why = self.m.read_gate()
        self.assertFalse(on)
        self.assertIn("older than serial 5", why)
        self.assertEqual(self.run_move(), self.m.EXIT_OFF)
        self.assertEqual(self.bridge_calls(), [])
        self.assertEqual(self.reg.calls, [])
        self.assertEqual(self.floor(), 5, "an older gate never lowers the floor")
        self.gate(serial=5)
        self.assertTrue(self.m.read_gate()[0])
        self.gate(serial=6)
        self.assertEqual(self.run_move(), self.m.EXIT_MOVED, self.out)
        self.assertEqual(self.floor(), 6)

    def test_a_newer_image_that_only_booted_keeps_an_older_gate_off(self):
        # The rollback case: the newer image (its gate off, serial 5) booted, no `rime update` ran on it, and the
        # older image (its gate on, serial 4) came back. rime-nixos-move-serial.service ran at that boot.
        self.gate(automatic=False, payload="", serial=5)
        self.assertEqual(self.m.main(["record-serial"]), 0)
        self.assertEqual(self.floor(), 5)
        self.gate(serial=4)
        self.assertEqual(self.run_move(), self.m.EXIT_OFF)
        self.assertEqual(self.bridge_calls(), [])
        self.m.is_root = lambda: False
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.m.main(["record-serial"]), self.m.EXIT_USAGE)

    def test_status_reads_the_floor_and_writes_nothing(self):
        self.gate(automatic=False, payload="", serial=3)
        self.run_move()
        self.gate(serial=2)
        before = sorted(os.listdir(self.m.ATTEMPT_DIR))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(self.m.main(["status"]), self.m.EXIT_OFF)
        self.assertIn("older than serial 3", out.getvalue())
        self.assertEqual(json.loads(self._status_json())["state"], "off")
        self.assertEqual(sorted(os.listdir(self.m.ATTEMPT_DIR)), before)
        self.assertEqual(self.floor(), 3)

    def _status_json(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.m.main(["status", "--json"])
        return out.getvalue()

    def test_an_unreadable_floor_is_off_and_left_alone(self):
        os.makedirs(self.m.ATTEMPT_DIR)
        with open(os.path.join(self.m.ATTEMPT_DIR, "gate-serial.json"), "w") as f:
            f.write("{")
        self.gate(serial=9)
        on, _, why = self.m.read_gate()
        self.assertFalse(on)
        self.assertIn("gate-serial.json", why)
        self.assertEqual(self.run_move(), self.m.EXIT_OFF)
        with open(os.path.join(self.m.ATTEMPT_DIR, "gate-serial.json")) as f:
            self.assertEqual(f.read(), "{")


class Download(Base):
    def test_the_whole_move(self):
        self.gate()
        self.assertEqual(self.run_move(), self.m.EXIT_MOVED, self.out)
        calls = self.bridge_calls()
        self.assertEqual(calls[0], ["check", "--json"])
        self.assertEqual(calls[1], ["check", "--json", "--payload", self.m.DOWNLOAD])
        self.assertEqual(calls[2], ["start", "--payload", self.m.DOWNLOAD, "--yes"])
        # start saw exactly the five files under their titles, byte for byte (the bridge checks the signature)
        self.assertEqual(jload(self.log + ".files"), sorted(FILES))
        self.assertFalse(os.path.exists(self.m.DOWNLOAD), "the download is removed after start")
        self.assertIn("Restart the computer", self.out)
        self.assertFalse(self.reg.cdn_saw_auth, "the registry token went to the blob store")
        self.assertEqual(self.attempt()["result"], "installed")

    def test_start_runs_as_its_own_unit(self):
        # M7: systemd-run with --wait (its exit status is the start's), --pipe, KillMode=mixed and a stop timeout; a
        # stand-in systemd-run records its arguments and runs what follows "--"
        self.assertEqual(self.real_start_unit[0], "systemd-run")
        for opt in ("--wait", "--pipe", "--collect", "KillMode=mixed", "TimeoutStopSec=15min"):
            self.assertIn(opt, self.real_start_unit)
        self.assertEqual(self.real_start_unit[-1], "--")
        stub = os.path.join(self.t, "systemd-run")
        seen = os.path.join(self.t, "systemd-run.args")
        with open(stub, "w") as f:
            f.write(f"#!/bin/sh\nprintf '%s\\n' \"$@\" > {seen}\n"
                    "while [ \"$1\" != -- ]; do shift; done\nshift\nexec \"$@\"\n")
        os.chmod(stub, 0o755)
        for rc, want in ((0, self.m.EXIT_MOVED), (3, self.m.EXIT_FAILED)):
            self.control(space={"data_avail": 100 * GB, "data_need": 20 * GB}, start_rc=rc)
            self.m.START_UNIT = [stub, *self.real_start_unit[1:]]
            shutil.rmtree(self.m.ATTEMPT_DIR, ignore_errors=True)
            if os.path.exists(self.m.START_RECORD):
                os.unlink(self.m.START_RECORD)
            self.gate()
            self.assertEqual(self.run_move(), want, self.out)
            with open(seen) as f:
                args = f.read().splitlines()
            self.assertEqual(args[:len(self.real_start_unit) - 1], self.real_start_unit[1:])
            self.assertEqual(args[len(self.real_start_unit) - 1:], [self.m.BRIDGE, "start", "--payload",
                                                                     self.m.DOWNLOAD, "--yes"])

    def states(self, *seq):
        seq = list(seq)
        self.m.start_unit_state = lambda: seq.pop(0) if len(seq) > 1 else seq[0]

    def test_a_start_still_running_is_waited_for_and_never_doubled(self):
        # M7: an earlier update's start outlived its terminal. This update waits for it, then reads its record: done,
        # so nothing more runs here (no download, no second start), and rime sees the record
        self.gate()
        self.states("active", "activating", "inactive")
        os.makedirs(os.path.dirname(self.m.START_RECORD), exist_ok=True)
        real = self.m.time.sleep

        def finished(s):   # the other start finishes while this one waits
            with open(self.m.START_RECORD, "w") as f:
                json.dump({"done": "now", "steps": ["done"]}, f)
        self.m.time.sleep = finished
        try:
            self.assertEqual(self.run_move(), self.m.EXIT_OFF, self.out)
        finally:
            self.m.time.sleep = real
        self.assertIn("still running", self.out)
        self.assertEqual(self.bridge_calls(), [])
        self.assertEqual(self.reg.calls, [])

    def test_a_start_that_could_not_be_launched_beside_a_running_one_records_nothing(self):
        # the unit name was taken between the check and systemd-run: that start owns the download and the outcome
        self.gate()
        self.control(space={"data_avail": 100 * GB, "data_need": 20 * GB}, start_rc=1)
        self.states("inactive", "active", "inactive")
        self.assertEqual(self.run_move(), self.m.EXIT_OFF, self.out)
        self.assertTrue(os.path.exists(self.m.DOWNLOAD), "the running start's download was removed")
        self.assertEqual(self.attempt()["result"], "starting")

    def test_files_reach_start_byte_for_byte(self):
        self.gate()
        seen = {}
        real = self.m.subprocess.run

        def spy(argv, *a, **kw):
            if argv[1] == "start":
                for t in FILES:
                    with open(os.path.join(self.m.DOWNLOAD, t), "rb") as f:
                        seen[t] = f.read()
            return real(argv, *a, **kw)
        self.m.subprocess.run = spy
        try:
            self.assertEqual(self.run_move(), self.m.EXIT_MOVED)
        finally:
            self.m.subprocess.run = real
        self.assertEqual(seen, FILES)

    def test_a_manifest_that_is_not_the_gates_is_refused(self):
        self.gate(payload="reg.test/rime/payload@sha256:" + "1" * 64)
        self.reg.digest = "sha256:" + "1" * 64          # the registry serves other bytes under that digest
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertIn("REFUSED [payload-corrupt]", self.out)
        self.assertNotIn("start", [c[0] for c in self.bridge_calls()])

    def test_an_unexpected_file_in_the_payload_is_refused(self):
        self.reg.manifest = oci_manifest(extra={"digest": sha(b"x"), "size": 1,
                                                "annotations": {"org.opencontainers.image.title": "../etc/passwd"}})
        self.reg.digest = sha(self.reg.manifest)
        self.gate()
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertIn("unexpected file", self.out)
        self.assertFalse(os.path.exists(os.path.join(self.m.ATTEMPT_DIR, "etc/passwd")))

    def test_an_interrupted_download_resumes_where_it_stopped(self):
        self.gate()
        store = FILES["store.tar.zst"]
        self.reg.cut[sha(store)] = 100_000
        self.m.TRIES = 1   # the reset ends this run
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertIn("REFUSED [download-interrupted]", self.out)
        part = os.path.join(self.m.DOWNLOAD, "store.tar.zst.part")
        self.assertEqual(os.path.getsize(part), 100_000, "the part stays for the next update")
        self.assertEqual(self.attempt()["result"], "deferred")
        self.reg.calls.clear()
        self.assertEqual(self.run_move(), self.m.EXIT_MOVED, self.out)
        ranges = [h.get("Range") for u, h in self.reg.calls if u.endswith(sha(store))]
        self.assertIn("bytes=100000-", ranges, "the second run asked only for the rest")
        self.assertIn("(0.00 GB already here)", self.out)

    def test_a_server_that_ignores_the_range_starts_the_file_again(self):
        self.gate()
        store = FILES["store.tar.zst"]
        self.reg.cut[sha(store)] = 100_000
        self.reg.ignore_range = True
        self.assertEqual(self.run_move(), self.m.EXIT_MOVED, self.out)   # TRIES = 2: retried in the same run
        self.assertEqual(jload(self.log + ".files"), sorted(FILES))

    def test_a_corrupt_blob_is_removed_and_fetched_again_next_time(self):
        self.gate()
        store = FILES["store.tar.zst"]
        good = self.reg.blobs[sha(store)]
        self.reg.blobs[sha(store)] = bytes([good[0] ^ 1]) + good[1:]   # never the byte that was there
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertIn("does not match its digest", self.out)
        self.assertFalse(os.path.exists(os.path.join(self.m.DOWNLOAD, "store.tar.zst.part")))
        self.assertFalse(os.path.exists(os.path.join(self.m.DOWNLOAD, "store.tar.zst")))
        self.assertNotIn("start", [c[0] for c in self.bridge_calls()])
        self.reg.blobs[sha(store)] = good
        self.assertEqual(self.run_move(), self.m.EXIT_MOVED)

    def test_a_failed_start_is_not_retried_on_its_own(self):
        self.gate()
        self.control(start_rc=10, space={"data_avail": 100 * GB, "data_need": 20 * GB})
        self.assertEqual(self.run_move(), self.m.EXIT_FAILED)
        self.assertIn("failed and undid itself", self.out)
        self.assertEqual(self.attempt()["result"], "failed")
        self.assertFalse(os.path.exists(self.m.DOWNLOAD))
        n = len(self.bridge_calls())
        self.assertEqual(self.run_move(), self.m.EXIT_FAILED)
        self.assertEqual(len(self.bridge_calls()), n, "a second update ran the bridge again")
        self.assertIn("not tried again on its own", self.out)
        # a NEW payload (another digest in the gate) is tried
        self.reg.manifest = oci_manifest() + b" "
        self.reg.digest = sha(self.reg.manifest)
        self.gate()
        self.control(start_rc=0, space={"data_avail": 100 * GB, "data_need": 20 * GB})
        self.assertEqual(self.run_move(), self.m.EXIT_MOVED)

    def test_a_refusal_after_the_download_is_retried(self):
        self.gate()
        self.control(payload_refusals=[{"name": "free-space", "text": "not enough"}],
                     space={"data_avail": 100 * GB, "data_need": 20 * GB})
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertIn("REFUSED [free-space]", self.out)
        self.assertNotIn("start", [c[0] for c in self.bridge_calls()])
        self.assertEqual(self.attempt()["result"], "refused")
        self.assertFalse(os.path.exists(self.m.DOWNLOAD), "a space refusal gives the download's space back")
        self.control(space={"data_avail": 100 * GB, "data_need": 20 * GB})
        self.assertEqual(self.run_move(), self.m.EXIT_MOVED, self.out)

    def test_a_bad_signature_after_the_download_keeps_the_download(self):
        self.gate()
        self.control(payload_refusals=[{"name": "payload-signature", "text": "untrusted key"}],
                     space={"data_avail": 100 * GB, "data_need": 20 * GB})
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertIn("REFUSED [payload-signature]", self.out)
        self.assertNotIn("start", [c[0] for c in self.bridge_calls()])

    def test_a_start_that_refuses_after_a_clean_check_is_not_retried(self):
        self.gate()
        self.control(start_rc=3, space={"data_avail": 100 * GB, "data_need": 20 * GB})
        self.assertEqual(self.run_move(), self.m.EXIT_FAILED)
        self.assertEqual(self.attempt()["result"], "failed")

    def interrupted_before(self, tries):
        """A start the power took: its attempt still says starting, and recover rolled its record back."""
        os.makedirs(self.m.ATTEMPT_DIR, exist_ok=True)
        with open(os.path.join(self.m.ATTEMPT_DIR, "attempt.json"), "w") as f:
            json.dump({"payload": f"reg.test/rime/payload@{self.reg.digest}", "result": "starting", "tries": tries}, f)
        os.makedirs(os.path.dirname(self.m.START_RECORD), exist_ok=True)
        with open(self.m.START_RECORD, "w") as f:
            json.dump({"failed": "stopped without finishing", "steps": ["old side", "recover", "rolled back"]}, f)

    def fell_back(self, attempt):
        """GRUB's fallback put the old system back and recover/undo took the move back (B1)."""
        os.makedirs(self.m.ATTEMPT_DIR, exist_ok=True)
        with open(os.path.join(self.m.ATTEMPT_DIR, "attempt.json"), "w") as f:
            json.dump({"payload": f"reg.test/rime/payload@{self.reg.digest}", **attempt}, f)
        os.makedirs(os.path.dirname(self.m.START_RECORD), exist_ok=True)
        with open(self.m.START_RECORD, "w") as f:
            json.dump({"failed": "undone", "fallback": "fellback", "done": None,
                       "steps": ["first activation and boot entry", "undo", "rolled back"]}, f)

    def test_a_move_the_fallback_took_back_is_never_retried(self):
        # a cut past the commit point leaves the attempt `starting` (one try); a finished move leaves it `installed`:
        # either way, a system that did not start is not installed again
        for attempt in ({"result": "starting", "tries": 1}, {"result": "installed"}):
            self.gate()
            self.fell_back(attempt)
            started = self.spy_start()
            self.assertEqual(self.run_move(), self.m.EXIT_FAILED, self.out)
            self.assertEqual(started, [], attempt)
            self.assertIn("did not start on this computer", self.out)
            self.assertEqual((self.attempt()["result"], self.attempt()["name"]), ("failed", "nixos-did-not-start"))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(self.m.main(["status"]), self.m.EXIT_REFUSED)
            self.assertIn("did not start on this computer", out.getvalue())

    def test_the_attempt_is_on_disk_before_start_runs(self):
        # the file AND its directory are fsynced, so the rename survives a power cut
        synced = []
        real = os.fsync

        def spy(fd):
            synced.append(stat.S_ISDIR(os.fstat(fd).st_mode))
            return real(fd)
        self.m.os.fsync = spy
        try:
            self.m.write_attempt("ref", "starting", "", "", tries=1)
        finally:
            self.m.os.fsync = real
        self.assertEqual(sorted(synced), [False, True])

    def test_the_attempt_says_starting_while_start_runs(self):
        self.gate()
        seen = self.spy_start()
        self.assertEqual(self.run_move(), self.m.EXIT_MOVED, self.out)
        self.assertEqual([(x["result"], x["tries"]) for x in seen], [("starting", 1)])
        self.assertEqual(self.attempt()["result"], "installed")

    def spy_start(self):
        seen, real = [], self.m.subprocess.run

        def spy(argv, *a, **k):
            if argv[1:2] == ["start"]:
                seen.append(self.attempt())
            return real(argv, *a, **k)
        self.m.subprocess.run = spy
        self.addCleanup(setattr, self.m.subprocess, "run", real)
        return seen

    def test_a_start_the_power_took_is_tried_once_more(self):
        self.gate()
        self.interrupted_before(1)
        seen = self.spy_start()
        self.assertEqual(self.run_move(), self.m.EXIT_MOVED, self.out)
        # the retry is counted before it runs: if the power takes it too, the next update stops
        self.assertEqual([(x["result"], x["tries"]) for x in seen], [("starting", 2)])

    def test_a_second_start_the_power_took_is_left_to_a_person(self):
        self.gate()
        self.interrupted_before(2)
        self.assertEqual(self.run_move(), self.m.EXIT_FAILED, self.out)
        self.assertIn("stopped 2 times without finishing", self.out)
        self.assertEqual(self.bridge_calls(), [], "the bridge ran after two interrupted starts")
        self.assertEqual((self.attempt()["result"], self.attempt()["name"]), ("failed", "start-interrupted"))
        self.assertEqual(self.run_move(), self.m.EXIT_FAILED)
        self.assertEqual(self.bridge_calls(), [])

    def test_a_deferral_between_two_cuts_keeps_the_count(self):
        # cut, then a run on battery (deferred), then the retry is cut too: the next update must stop
        self.gate()
        self.interrupted_before(1)
        self.supply("BAT0", type="Battery", scope="System", status="Discharging")
        self.supply("AC", type="Mains", online="0")
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED, self.out)
        self.assertEqual((self.attempt()["result"], self.attempt().get("interrupted")), ("deferred", 1))
        shutil.rmtree(self.m.POWER_SUPPLY)
        seen = self.spy_start()
        self.assertEqual(self.run_move(), self.m.EXIT_MOVED, self.out)
        self.assertEqual([(x["result"], x["tries"]) for x in seen], [("starting", 2)])

    def test_status_names_two_interrupted_starts(self):
        self.gate()
        self.interrupted_before(2)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.m.main(["status"]), self.m.EXIT_REFUSED)
        self.assertIn("without finishing", out.getvalue())

    def test_an_undone_move_is_not_redone_with_the_same_payload(self):
        self.gate()
        self.assertEqual(self.run_move(), self.m.EXIT_MOVED)
        # `rime migrate undo` (or the fallback) marks the record rolled back
        with open(self.m.START_RECORD, "w") as f:
            json.dump({"failed": "undo", "steps": ["done", "rolled back"]}, f)
        n = len(self.bridge_calls())
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertIn("then undone", self.out)
        self.assertEqual(len(self.bridge_calls()), n)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.m.main(["status"]), self.m.EXIT_REFUSED)
        self.assertIn("undone", out.getvalue())

    def test_offline_is_a_named_deferral_not_a_traceback(self):
        self.gate()
        import urllib.error
        import http.client
        for exc in (urllib.error.URLError("[Errno -3] Temporary failure in name resolution"),
                    ConnectionRefusedError(111, "Connection refused"), TimeoutError("timed out"),
                    http.client.RemoteDisconnected("closed"), http.client.BadStatusLine("garbage")):
            def opener(url, headers, exc=exc):
                raise exc
            self.m.OPENER = opener
            self.assertEqual(self.run_move(), self.m.EXIT_REFUSED, exc)
            self.assertIn("REFUSED [payload-unreachable]", self.out)
            self.assertEqual(self.attempt()["result"], "deferred")

    def test_a_connection_lost_mid_blob_is_retried(self):
        self.gate()
        store = FILES["store.tar.zst"]
        real = self.reg

        def opener(url, headers):
            if url.startswith("https://cdn.test/") and url.endswith(sha(store)) and not headers.get("Range"):
                st, h, body = real(url, headers)

                class Broken:
                    def read(self, n=-1, _b=body):
                        if _b.tell() > 50_000:
                            raise http.client.IncompleteRead(b"")
                        return _b.read(min(n, 50_001 - _b.tell()))
                return st, h, Broken()
            return real(url, headers)
        import http.client
        self.m.OPENER = opener
        self.assertEqual(self.run_move(), self.m.EXIT_MOVED, self.out)

    def test_a_bad_token_answer_is_named(self):
        self.gate()
        real = self.reg

        def opener(url, headers):
            if url.startswith("https://reg.test/token"):
                return 200, Hdrs(), io.BytesIO(b"<html>captive portal</html>")
            return real(url, headers)
        self.m.OPENER = opener
        self.assertEqual(self.run_move(), self.m.EXIT_REFUSED)
        self.assertIn("REFUSED [registry-auth]", self.out)

    def test_status_names_what_the_next_update_does(self):
        self.gate()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.m.main(["status"]), self.m.EXIT_MOVED)
        self.assertIn("checks this computer and, if nothing stops it, moves it to Rime OS on NixOS", out.getvalue())
        self.assertEqual(self.reg.calls, [])
        self.assertEqual(self.bridge_calls(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
