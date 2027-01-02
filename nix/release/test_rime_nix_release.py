"""Unit tests for rime_nix_release.py (no network, no Nix store). Run: python3 -m unittest test_rime_nix_release.

RIME_NIX_RELEASE_MODULE may point at another copy of the tool (the mutation checks run this suite against
deliberately broken copies and require it to fail). RIME_NEXT_RELEASE_ID points at files/scripts/next-release-id.
"""

import base64
import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import time
import unittest

_path = os.environ.get("RIME_NIX_RELEASE_MODULE") or os.path.join(os.path.dirname(__file__), "rime_nix_release.py")
_spec = importlib.util.spec_from_file_location("rime_nix_release", _path)
r = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(r)

H = "0123456789abcdfghijklmnpqrsvwxyz"


def sp(n, name):
    """A syntactically valid store path."""
    return "/nix/store/" + (H[n % 32] * 32) + "-" + name


def nh(seed):
    return "sha256-" + base64.b64encode(hashlib.sha256(seed.encode()).digest()).decode()


KEY = "rime-test-cache-1:" + base64.b64encode(b"k" * 32).decode()
SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_N = "c" * 40


def floors_for(*names, unpacked=1000, on_disk=500, disk_gb=17, partition_gb=15):
    """A plan's `floors` (nix/release/floors.nix releaseCheck) for `names`."""
    return {"ratio_permille": 550, "fixed_bytes": 2 * 10**9, "boot_bytes": 2050 * 1024 * 1024,
            "variants": {n: {"unpacked": unpacked, "on_disk": on_disk, "disk_gb": disk_gb,
                             "partition_gb": partition_gb} for n in names}}


def synthetic():
    """closure.json, plan and public sizes for a toplevel -> {kernel, initrd, modules, shell -> glibc}."""
    glibc, shell, kernel, initrd, mods, top, stray = (sp(i, n) for i, n in enumerate(
        ["glibc-2.42", "rime-shell", "linux-7.2.9", "initrd", "kernel-modules", "nixos-system-rime", "stray"]))
    refs = {glibc: [], shell: [glibc], kernel: [], initrd: [], mods: [kernel], top: [kernel, initrd, mods, shell]}
    clo = {
        "schema": 1,
        "variants": {"plain": {"toplevel": top, "boot": {"kernel": kernel, "initrd": initrd, "kernel_modules": mods,
                                                          "kernel_params": ["quiet"]}}},
        "catalogue_outs": [],
        "paths": {p: {"nar_hash": nh(p), "nar_size": 1000 + i, "references": sorted(rs)}
                  for i, (p, rs) in enumerate(sorted(refs.items()))},
    }
    plan = {"variants": {"plain": {"toplevel": top, "publishable": True,
                                   "components": {"shell": [shell], "kernel": [kernel, mods], "libraries": [glibc],
                                                  "nvidia": [stray]}}},
            "catalogue": []}
    sizes = {p: 100 + i for i, p in enumerate(sorted(refs))}
    return clo, plan, sizes, dict(glibc=glibc, shell=shell, kernel=kernel, top=top, stray=stray)


def manifest(**kw):
    clo, plan, sizes, _ = synthetic()
    args = dict(release="2026.11.01", previous=None, issued=1796260000,
                source={"rime_os": SHA_A, "rime_shell": SHA_B, "nixpkgs": SHA_N},
                cache_url_hint="https://cache.rimeos.com", cache_keys=[KEY])
    args.update(kw)
    return r.build_manifest(clo, plan, sizes, **args)


class Floors(unittest.TestCase):
    """The plain system as measured on 2026-12-30: 11,256,217,384 B of closure, 5,721,927,680 B on disk."""

    def setUp(self):
        self.clo, self.plan, _, n = synthetic()
        self.top, self.stray = n["top"], n["stray"]
        self.floors(17, 15)

    def floors(self, disk, part):
        self.plan["floors"] = floors_for("plain", unpacked=11256217384, on_disk=5721927680, disk_gb=disk,
                                         partition_gb=part)

    def size(self, nar):
        rest = sum(i["nar_size"] for p, i in self.clo["paths"].items() if p != self.top)
        self.clo["paths"][self.top]["nar_size"] = nar - rest

    def test_the_measured_system_fits_and_the_old_floor_is_refused(self):
        self.size(11256217384)
        r.refuse_outgrown_floors(self.clo, self.plan)
        self.floors(16, 15)
        with self.assertRaisesRegex(r.Refused, r"plain needs a disk of 16\.06 GB, published 16 GB"):
            r.refuse_outgrown_floors(self.clo, self.plan)
        self.floors(17, 13)
        with self.assertRaisesRegex(r.Refused, r"plain needs a partition of 13\.91 GB, published 13 GB"):
            r.refuse_outgrown_floors(self.clo, self.plan)

    def test_an_ordinary_update_fits_and_a_large_one_does_not(self):
        self.size(11256217384 + 450 * 10**6)
        r.refuse_outgrown_floors(self.clo, self.plan)
        self.size(11256217384 + 1100 * 10**6)
        with self.assertRaisesRegex(r.Refused, "outgrew"):
            r.refuse_outgrown_floors(self.clo, self.plan)

    def test_only_what_the_system_reaches_counts(self):
        self.size(11256217384)
        self.clo["paths"][self.stray] = {"nar_hash": nh("s"), "nar_size": 9 * 10**9, "references": []}
        r.refuse_outgrown_floors(self.clo, self.plan)

    def test_a_missing_floor_is_refused_not_skipped(self):
        self.plan["floors"]["variants"] = {}
        with self.assertRaisesRegex(r.Refused, "plain has no disk floor"):
            r.refuse_outgrown_floors(self.clo, self.plan)
        del self.plan["floors"]
        with self.assertRaisesRegex(r.Refused, "names no disk floors"):
            r.refuse_outgrown_floors(self.clo, self.plan)


class Hashes(unittest.TestCase):
    def test_nix32_matches_nix(self):
        # nix hash convert --to sri sha256:0b56hsfz… (GNU hello 2.12.3's narHash, both forms printed by Nix 2.35)
        self.assertEqual(r.sri("sha256:0b56hsfzp1d4kx9j095zk64b0zmi189s3ih8mk2zyshpi48fgw76"),
                         "sha256-5vDnEIkXav/FrAjGoRMKsX6wiJm/JCBTn6SF+52Gpiw=")

    def test_sri_forms(self):
        raw = hashlib.sha256(b"x").digest()
        s = "sha256-" + base64.b64encode(raw).decode()
        self.assertEqual(r.sri(s), s)
        self.assertEqual(r.sri("sha256:" + raw.hex()), s)
        self.assertEqual(r.sri({"algorithm": "sha256", "format": "base64", "hash": base64.b64encode(raw).decode()}), s)
        for bad in ("md5-AAAA", "sha256-AAAA", "sha256:zz", 7, {"algorithm": "sha512"}):
            with self.assertRaises(ValueError):
                r.sri(bad)


class Pure(unittest.TestCase):
    def test_canonical(self):
        self.assertEqual(r.canonical({"b": 1, "a": [1, {"d": 2, "c": "é"}]}), '{"a":[1,{"c":"é","d":2}],"b":1}'.encode())

    def test_release_ids_order(self):
        ids = ["2026.11.01.10", "2026.11.01", "2026.10.31", "2026.11.01.2"]
        self.assertEqual(sorted(ids, key=r.parse_release), ["2026.10.31", "2026.11.01", "2026.11.01.2", "2026.11.01.10"])
        for bad in ("2026.11.1", "2026.11.01.1", "2026.11.01.0", "nix", ""):
            with self.assertRaises(ValueError):
                r.parse_release(bad)

    def test_repo_of_keeps_ports(self):
        self.assertEqual(r.repo_of("server:5000/andrenijman/rime-os:nix-x"), "server:5000/andrenijman/rime-os")
        self.assertEqual(r.repo_of("server:5000/andrenijman/rime-os"), "server:5000/andrenijman/rime-os")
        self.assertEqual(r.repo_of("ghcr.io/a/b@sha256:00"), "ghcr.io/a/b")

    def test_store_paths(self):
        self.assertTrue(r.valid_store_path(sp(1, "hello-2.12.3")))
        for bad in ("/nix/store/short-x", sp(1, ".hidden"), "/tmp/" + "a" * 32 + "-x", sp(1, "a b"), None):
            self.assertFalse(r.valid_store_path(bad))
        self.assertEqual(r.store_path_of(sp(2, "linux") + "/bzImage"), sp(2, "linux"))

    def test_keys(self):
        self.assertTrue(r.valid_key(KEY))
        self.assertFalse(r.valid_key("rime-test-cache-1:" + base64.b64encode(b"k" * 31).decode()))
        self.assertFalse(r.valid_key("nokey"))

    def test_topo_order_dependencies_first(self):
        refs = {"c": ["b"], "b": ["a"], "a": [], "d": ["a", "c", "x"]}
        order = r.topo_order(["d", "c", "b", "a"], refs)
        for p, rs in refs.items():
            for q in rs:
                if q in order:
                    self.assertLess(order.index(q), order.index(p))
        with self.assertRaises(r.Refused):
            r.topo_order(["a", "b"], {"a": ["b"], "b": ["a"]})


class Manifest(unittest.TestCase):
    def test_good_manifest_validates_and_is_canonical(self):
        m = manifest()
        self.assertEqual(r.validate(m), [])
        b = r.canonical(m)
        self.assertEqual(r.canonical(json.loads(b)), b)
        self.assertEqual([e["path"] for e in m["paths"]], sorted(e["path"] for e in m["paths"]))

    def test_components_outside_the_closure_are_not_listed(self):
        _, _, _, n = synthetic()
        m = manifest()
        table = [e["path"] for e in m["paths"]]
        self.assertNotIn("nvidia", m["variants"]["plain"]["components"])
        self.assertEqual([table[i] for i in m["variants"]["plain"]["components"]["shell"]], [n["shell"]])

    def test_plan_for_another_build_is_refused(self):
        clo, plan, sizes, _ = synthetic()
        plan["variants"]["plain"]["toplevel"] = sp(9, "nixos-system-other")
        with self.assertRaises(r.Refused):
            r.build_manifest(clo, plan, sizes, release="2026.11.01", previous=None, issued=1,
                             source={"rime_os": SHA_A, "rime_shell": SHA_B, "nixpkgs": SHA_N},
                             cache_url_hint="", cache_keys=[KEY])

    def test_delta_and_nixpkgs_moved(self):
        prev = manifest()
        prev["source"]["nixpkgs"] = "d" * 40
        prev["paths"] = [e for e in prev["paths"] if "rime-shell" not in e["path"]]
        m = manifest(release="2026.11.02", previous="2026.11.01", previous_manifest=prev)
        self.assertEqual(m["delta"]["paths"], 1)
        self.assertEqual(m["delta"]["from"], "2026.11.01")
        self.assertTrue(m["batch"]["nixpkgs_moved"])
        self.assertEqual(r.validate(m), [])

    def mutated(self, f):
        m = manifest()
        f(m)
        return r.validate(m)

    def test_every_rule_refuses(self):
        cases = {
            "schema": lambda m: m.update(schema=2),
            "kind": lambda m: m.update(kind="rime-bootc-release"),
            "system": lambda m: m.update(system="aarch64-linux"),
            "store_dir": lambda m: m.update(store_dir="/gnu/store"),
            "release": lambda m: m.update(release="nix-1"),
            "source": lambda m: m["source"].update(rime_os="main"),
            "empty keys": lambda m: m["cache"].update(keys=[]),
            "short key": lambda m: m["cache"].update(keys=["rime-cache-1:AAAA"]),
            "bad path": lambda m: m["paths"][0].update(path="/tmp/x"),
            "duplicate": lambda m: m["paths"].insert(1, copy.deepcopy(m["paths"][0])),
            "unsorted": lambda m: m["paths"].reverse(),
            "nar hash": lambda m: m["paths"][0].update(nar_hash="sha256:nothex"),
            "nar size": lambda m: m["paths"][0].update(nar_size=0),
            "file size": lambda m: m["paths"][0].update(file_size=-1),
            "ref range": lambda m: m["paths"][0].update(references=[999]),
            "toplevel range": lambda m: m["variants"]["plain"].update(toplevel=999),
            "boot range": lambda m: m["variants"]["plain"]["boot"].update(kernel=999),
            "component range": lambda m: m["variants"]["plain"]["components"].update(bogus=[999]),
            "no variants": lambda m: m.update(variants={}),
            "catalogue class": lambda m: m.update(catalogue=[{"name": "x", "version": "1", "out": 0, "class": 1}]),
        }
        for name, f in cases.items():
            with self.subTest(name):
                self.assertNotEqual(self.mutated(f), [], name)

    def test_open_closure_is_refused(self):
        # A toplevel whose kernel is reachable only through a reference that is cut.
        m = manifest()
        top = m["variants"]["plain"]["toplevel"]
        m["paths"][top]["references"] = []
        self.assertTrue(any("not in the toplevel's closure" in e for e in r.validate(m)))

    def test_validate_cli_canonical(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "m.json")
            open(p, "wb").write(r.canonical(manifest()))
            self.assertEqual(r.main(["validate", "--canonical", p]), 0)
            open(p, "w").write(json.dumps(manifest(), indent=2))
            self.assertEqual(r.main(["validate", "--canonical", p]), 1)


class Channels(unittest.TestCase):
    D1 = "sha256:" + "1" * 64
    D2 = "sha256:" + "2" * 64

    def test_first_document(self):
        d = r.next_channels(None, "ghcr.io/andrenijman/rime-os", 1000, set_entry={
            "channel": "edge", "digest": self.D1, "release": "2026.11.01", "percent": 100})
        self.assertEqual(d["serial"], 1)
        self.assertEqual(d["expires"] - d["issued"], 14 * 86400)
        self.assertEqual(d["channels"], [{"channel": "edge", "digest": self.D1, "percent": 100, "halt": False,
                                          "release": "2026.11.01"}])

    def test_carry_forward_and_serial(self):
        d = r.next_channels(None, "R", 1000, set_entry={"channel": "beta", "digest": self.D1, "release": "2026.11.01"})
        d = r.next_channels(d, "R", 2000, set_entry={"channel": "edge", "digest": self.D2, "release": "2026.11.02"})
        self.assertEqual(d["serial"], 2)
        self.assertEqual([e["channel"] for e in d["channels"]], ["beta", "edge"])
        d2 = r.next_channels(d, "R", 3000)  # the daily refresh
        self.assertEqual(d2["serial"], 3)
        self.assertEqual(d2["channels"], d["channels"])

    def test_never_backward(self):
        d = r.next_channels(None, "R", 1000, set_entry={"channel": "edge", "digest": self.D2, "release": "2026.11.02"})
        with self.assertRaises(r.Refused):
            r.next_channels(d, "R", 2000, set_entry={"channel": "edge", "digest": self.D1, "release": "2026.11.01"})
        # An entry without a release field is compared through the verified manifest's release.
        d["channels"][0].pop("release")
        with self.assertRaises(r.Refused):
            r.next_channels(d, "R", 2000, set_entry={"channel": "edge", "digest": self.D1, "release": "2026.11.01"},
                            entry_releases={self.D2: "2026.11.02"})
        with self.assertRaises(r.Refused):  # and unknown is refused, not waved through
            r.next_channels(d, "R", 2000, set_entry={"channel": "edge", "digest": self.D1, "release": "2026.11.03"})

    def test_bad_inputs(self):
        for e in ({"channel": "nightly", "digest": self.D1, "release": "2026.11.01"},
                  {"channel": "edge", "digest": "latest", "release": "2026.11.01"},
                  {"channel": "edge", "digest": self.D1, "release": "2026.11.01", "percent": 101},
                  {"channel": "edge", "digest": self.D1, "release": "today"}):
            with self.subTest(e), self.assertRaises((r.Refused, ValueError)):
                r.next_channels(None, "R", 1, set_entry=e)
        d = r.next_channels(None, "R", 1)
        with self.assertRaises(r.Refused):
            r.next_channels(d, "OTHER", 2)

    def test_check_live(self):
        with tempfile.TemporaryDirectory() as dd:
            p = os.path.join(dd, "c.json")
            json.dump(r.next_channels(None, "R", 1000), open(p, "w"))
            self.assertEqual(r.main(["channels", "--current", p, "--check-live", "--now", str(1000 + 6 * 86400)]), 0)
            self.assertEqual(r.main(["channels", "--current", p, "--check-live", "--now", str(1000 + 8 * 86400)]), 1)


class ReleaseId(unittest.TestCase):
    script = os.environ.get("RIME_NEXT_RELEASE_ID")

    def setUp(self):
        if not self.script:
            self.skipTest("RIME_NEXT_RELEASE_ID not set")

    def test_rules(self):
        f = lambda cands: r.next_release_id(self.script, "2026.11.01", SHA_A, SHA_B, cands)
        self.assertEqual(f([]), "2026.11.01")
        self.assertEqual(f([{"id": "2026.10.31", "os": "x", "shell": "y"}]), "2026.11.01")
        self.assertEqual(f([{"id": "2026.11.01", "os": "x", "shell": "y"}]), "2026.11.01.2")
        # the newest of bootc and Nix decides
        self.assertEqual(f([{"id": "2026.11.01", "os": "x", "shell": "y"},
                            {"id": "2026.11.01.3", "os": "x", "shell": "y"}]), "2026.11.01.4")
        # same pair = a reissue keeps its ID
        self.assertEqual(f([{"id": "2026.11.01.3", "os": SHA_A, "shell": SHA_B}]), "2026.11.01.3")
        # ... unless another candidate already holds that ID (or a newer one) for another source: runs 42907767160,
        # 43794108179 and 44216463487 were refused "not newer" this way
        for day, bootc, edge, want in (("2026.11.11", "2026.11.11", "2026.11.11", "2026.11.11.2"),
                                       ("2026.11.16", "2026.11.16", "2026.11.16", "2026.11.16.2"),
                                       ("2026.11.18", "2026.11.18.2", "2026.11.18.2", "2026.11.18.3"),
                                       ("2026.11.18", "2026.11.18.2", "2026.11.18.4", "2026.11.18.5")):
            b = {"id": bootc, "os": SHA_A, "shell": SHA_B}
            e = {"id": edge, "os": "x", "shell": "y"}
            g = lambda cands, day=day: r.next_release_id(self.script, day, SHA_A, SHA_B, cands)
            self.assertEqual(g([b, e]), want, (bootc, edge))
            self.assertEqual(g([e, b]), want, (bootc, edge))
        # an OLDER other candidate leaves the reissue alone, also on a later day
        self.assertEqual(f([{"id": "2026.11.01.3", "os": SHA_A, "shell": SHA_B},
                            {"id": "2026.11.01.2", "os": "x", "shell": "y"}]), "2026.11.01.3")
        self.assertEqual(r.next_release_id(self.script, "2026.11.03", SHA_A, SHA_B,
                                           [{"id": "2026.11.01.3", "os": SHA_A, "shell": SHA_B},
                                            {"id": "2026.10.30", "os": "x", "shell": "y"}]), "2026.11.01.3")
        # the Nix edge itself holding this source is a reissue (publish stops at its tag before this matters)
        self.assertEqual(f([{"id": "2026.11.01", "os": "x", "shell": "y"},
                            {"id": "2026.11.01.2", "os": SHA_A, "shell": SHA_B}]), "2026.11.01.2")


class Oci(unittest.TestCase):
    def test_pack(self):
        with tempfile.TemporaryDirectory() as d:
            digest = r.pack(b'{"x":1}', r.MEDIA_RELEASE, d, {"org.rimeos.product": "nixos"})
            raw = open(os.path.join(d, "manifest.json"), "rb").read()
            self.assertEqual(digest, "sha256:" + hashlib.sha256(raw).hexdigest())
            m = json.loads(raw)
            self.assertEqual(m["config"]["mediaType"], "application/vnd.oci.image.config.v1+json")
            self.assertEqual(m["artifactType"], r.MEDIA_RELEASE)
            self.assertEqual(m["layers"][0]["mediaType"], r.MEDIA_RELEASE)
            self.assertTrue(os.path.exists(os.path.join(d, m["layers"][0]["digest"].split(":")[1])))


def sh(*cmd, **kw):
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)


class Signature(unittest.TestCase):
    """verify_sig_dir against signatures made the way keyless cosign makes them (TEST CA, minted here)."""

    REPO = "server:5000/andrenijman/rime-os"

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = cls.tmp.name
        cls.ca = cls.mkca(os.path.join(t, "ca"))
        cls.other = cls.mkca(os.path.join(t, "other"))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @staticmethod
    def mkca(d):
        os.makedirs(d)
        sh("openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", f"{d}/root.key")
        sh("openssl", "req", "-new", "-x509", "-key", f"{d}/root.key", "-subj", "/CN=TEST root", "-days", "2",
           "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign",
           "-out", f"{d}/root.pem")
        return d

    def leaf(self, ca, san, issuer=r.ISSUER, only_raw_issuer=False):
        d = tempfile.mkdtemp(dir=self.tmp.name)
        sh("openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", f"{d}/leaf.key")
        sh("openssl", "req", "-new", "-key", f"{d}/leaf.key", "-subj", "/CN=TEST leaf", "-out", f"{d}/leaf.csr")
        # Fulcio writes .1.1 as the raw string and .1.8 as a DER UTF8String.
        ext = f"subjectAltName=critical,URI:{san}\n1.3.6.1.4.1.57264.1.1=DER:{issuer.encode().hex()}\n"
        if not only_raw_issuer:
            ext += f"1.3.6.1.4.1.57264.1.8=ASN1:UTF8String:{issuer}\n"
        ext += "keyUsage=critical,digitalSignature\nextendedKeyUsage=codeSigning\n"
        open(f"{d}/leaf.ext", "w").write(ext)
        sh("openssl", "x509", "-req", "-in", f"{d}/leaf.csr", "-CA", f"{ca}/root.pem", "-CAkey", f"{ca}/root.key",
           "-CAcreateserial", "-days", "1", "-extfile", f"{d}/leaf.ext", "-out", f"{d}/leaf.pem")
        return d

    def sigdir(self, leaf, digest, ref=None, tamper=False):
        payload = json.dumps({"critical": {"identity": {"docker-reference": ref or self.REPO},
                                           "image": {"docker-manifest-digest": digest},
                                           "type": "cosign container image signature"}, "optional": None}).encode()
        d = tempfile.mkdtemp(dir=self.tmp.name)
        open(f"{d}/payload", "wb").write(payload)
        sig = subprocess.run(["openssl", "dgst", "-sha256", "-sign", f"{leaf}/leaf.key", f"{d}/payload"],
                             check=True, capture_output=True).stdout
        if tamper:
            payload = payload.replace(b"cosign", b"COSIGN")
        hexd = hashlib.sha256(payload).hexdigest()
        open(f"{d}/{hexd}", "wb").write(payload)
        json.dump({"schemaVersion": 2, "mediaType": r.OCI_MANIFEST, "layers": [{
            "mediaType": r.SIG_LAYER, "size": len(payload), "digest": "sha256:" + hexd,
            "annotations": {r.ANN_SIG: base64.b64encode(sig).decode(), r.ANN_CERT: open(f"{leaf}/leaf.pem").read()}}]},
            open(f"{d}/manifest.json", "w"))
        return d

    D = "sha256:" + "e" * 64

    def check(self, sigdir, digest=None, repo=None, root=None):
        return r.verify_sig_dir(sigdir, repo or self.REPO + ":nix-x", digest or self.D,
                                root or f"{self.ca}/root.pem", [r.NIX_SIGNER], r.ISSUER)

    def test_good(self):
        self.assertEqual(self.check(self.sigdir(self.leaf(self.ca, r.NIX_SIGNER), self.D)), r.NIX_SIGNER)

    def test_raw_issuer_extension_alone(self):
        self.check(self.sigdir(self.leaf(self.ca, r.NIX_SIGNER, only_raw_issuer=True), self.D))

    def test_refusals(self):
        good = self.leaf(self.ca, r.NIX_SIGNER)
        bootc = r.NIX_SIGNER.replace("nix-release.yml", "build-image.yml")
        cases = {
            "wrong identity": lambda: self.check(self.sigdir(self.leaf(self.ca, bootc), self.D)),
            "fork": lambda: self.check(self.sigdir(self.leaf(self.ca, r.NIX_SIGNER.replace("AndreNijman", "evil")), self.D)),
            "wrong issuer": lambda: self.check(self.sigdir(self.leaf(self.ca, r.NIX_SIGNER, issuer="https://x"), self.D)),
            "other root": lambda: self.check(self.sigdir(self.leaf(self.other, r.NIX_SIGNER), self.D)),
            "other digest": lambda: self.check(self.sigdir(good, "sha256:" + "f" * 64)),
            "other repo": lambda: self.check(self.sigdir(good, self.D, ref="ghcr.io/evil/rime-os")),
            "tampered payload": lambda: self.check(self.sigdir(good, self.D, tamper=True)),
        }
        for name, f in cases.items():
            with self.subTest(name), self.assertRaises(r.Refused):
                f()

    def test_cert_parsing(self):
        der = r.pem_to_der(open(f"{self.leaf(self.ca, r.NIX_SIGNER)}/leaf.pem").read())
        self.assertEqual(r.cert_san_uris(der), [r.NIX_SIGNER])
        self.assertEqual(r.cert_issuer(der), r.ISSUER)



class Split(unittest.TestCase):
    """cmd_split: a path the first upstream answer missed is asked about again before the split refuses."""

    # d (Rime's) -> a -> b -> c, the shape of the refusal on 2026-11-14 (a .drv upstream serves, and one it references)
    a, b, c, d = sp(1, "hadrian.drv"), sp(2, "UserSettings.hs.drv"), sp(3, "bash.drv"), sp(4, "rime-shell")

    def run_split(self, answers, upstream="http://cache", clo=None):
        """answers: one per nix_path_info call (the last repeats): the set of paths upstream serves in that answer, or
        "fail" for a query that fails (nix_path_info refuses)."""
        a, b, c, d = self.a, self.b, self.c, self.d
        clo = clo or {"paths": {a: {"nar_hash": nh(a), "references": [b]}, b: {"nar_hash": nh(b), "references": [c]},
                                c: {"nar_hash": nh(c), "references": []}, d: {"nar_hash": nh(d), "references": [a]}}}
        asked = []

        def path_info(paths, store=None, recursive=False):
            have = answers[min(len(asked), len(answers) - 1)]
            asked.append(sorted(paths))
            if have == "fail":
                raise r.Refused("nix path-info failed (1): HTTP error 503")
            return {p: ({"nar_hash": nh(p)} if p in have else None) for p in paths}

        saved = r.nix_path_info, r.time.sleep, r.SPLIT_RECHECK_WAIT
        r.nix_path_info, r.time.sleep, r.SPLIT_RECHECK_WAIT = path_info, lambda s: None, 0
        try:
            with tempfile.TemporaryDirectory() as t:
                with open(os.path.join(t, "closure.json"), "w") as f:
                    json.dump(clo, f)
                args = type("A", (), {"closure": os.path.join(t, "closure.json"), "upstream": upstream,
                                      "out": os.path.join(t, "split.json")})
                r.cmd_split(args)
                with open(args.out) as f:
                    return (a, b, c, d), json.load(f), asked
        finally:
            r.nix_path_info, r.time.sleep, r.SPLIT_RECHECK_WAIT = saved

    def test_a_missed_reference_is_asked_again(self):
        a, b, c, d = self.a, self.b, self.c, self.d
        _, split, asked = self.run_split([{a, c}, {a, b, c}])
        self.assertEqual(split, {"upstream": sorted([a, b, c]), "rime": [d]})
        self.assertEqual(asked[1], [b])

    def test_a_reference_found_late_brings_its_own_references(self):
        # b answers on the second try; c, which only b references, on the third
        a, b, c, d = self.a, self.b, self.c, self.d
        _, split, asked = self.run_split([{a}, {a, b}, {a, b, c}])
        self.assertEqual(split["upstream"], sorted([a, b, c]))
        self.assertEqual(asked[1:3], [[b], [c]])

    def test_a_reference_upstream_never_serves_refuses(self):
        a, b, c = self.a, self.b, self.c
        with self.assertRaises(r.Refused) as e:
            self.run_split([{a, c}])
        self.assertIn(f"upstream path {a} references {b}", str(e.exception))

    def test_a_failed_recheck_is_one_more_miss(self):
        a, b, c, d = self.a, self.b, self.c, self.d
        _, split, asked = self.run_split([{a, c}, "fail", {a, b, c}])
        self.assertEqual(split["upstream"], sorted([a, b, c]))
        self.assertEqual(asked[1:], [[b], [b]])

    def test_a_long_chain_stops_after_the_round_limit(self):
        # p0 -> p1 -> ... -> p11; each answer serves one more path, so every round makes progress
        ps = [sp(10 + i, f"p{i}.drv") for i in range(12)]
        clo = {"paths": {p: {"nar_hash": nh(p), "references": ps[i + 1:i + 2]} for i, p in enumerate(ps)}}
        answers = [set(ps[:i + 1]) for i in range(len(ps))]
        with self.assertRaises(r.Refused):
            self.run_split(answers, clo=clo)

    def test_without_an_upstream_everything_is_rime(self):
        a, b, c, d = self.a, self.b, self.c, self.d
        _, split, asked = self.run_split([{a, b, c, d}], upstream=None)
        self.assertEqual(split, {"upstream": [], "rime": sorted([a, b, c, d])})
        self.assertEqual(asked, [])


class VerifySignatures(unittest.TestCase):
    """verify_signatures: a path that did not verify is asked about again; the refusal quotes Nix, not its progress."""

    def verify(self, bad_per_try, paths):
        """bad_per_try: per call, {path: "untrusted" | "missing"} (the last repeats); "other" fails with no path named."""
        calls = []

        class P:
            def __init__(self, rc, err):
                self.returncode, self.stdout, self.stderr = rc, b"", err.encode()

        def run(cmd, **kw):
            asked = [c for c in cmd if c.startswith("/nix/store/")]
            bad = bad_per_try[min(len(calls), len(bad_per_try) - 1)]
            calls.append(asked)
            err = "".join(f"checking '{a}'...\n" for a in asked)
            if bad == "other":
                return P(1, err + "error: unable to download 'https://cache/x.narinfo': HTTP error 429\n")
            gone = [a for a in asked if bad.get(a) == "missing"]
            if gone:
                return P(1, "don't know how to build these paths:\n" + "".join(f"  {g}\n" for g in gone)
                         + f"error: path '{gone[0]}' is not valid\n")
            untrusted = [a for a in asked if bad.get(a) == "untrusted"]
            return P(2 if untrusted else 0, err + "".join(f"path '{u}' is untrusted\n" for u in untrusted))

        saved = r.run, r.time.sleep, r.VERIFY_WAIT
        r.run, r.time.sleep, r.VERIFY_WAIT = run, lambda s: None, 0
        try:
            r.verify_signatures("https://cache", ["k"], paths, "public check: narinfo signatures")
            return calls, None
        except r.Refused as e:
            return calls, str(e)
        finally:
            r.run, r.time.sleep, r.VERIFY_WAIT = saved

    def test_an_untrusted_path_is_asked_again(self):
        a, b, c = sp(1, "a"), sp(2, "b"), sp(3, "c")
        calls, err = self.verify([{b: "untrusted"}, {}], [a, b, c])
        self.assertIsNone(err)
        self.assertEqual(calls, [[a, b, c], [b]])

    def test_a_missing_narinfo_is_asked_again(self):
        a, b = sp(1, "a"), sp(2, "b")
        calls, err = self.verify([{a: "missing"}, {}], [a, b])
        self.assertIsNone(err)
        self.assertEqual(calls[1], [a])

    def test_an_unnamed_failure_asks_about_everything_again(self):
        a, b = sp(1, "a"), sp(2, "b")
        calls, err = self.verify(["other", {}], [a, b])
        self.assertIsNone(err)
        self.assertEqual(calls, [[a, b], [a, b]])

    def test_a_path_that_never_verifies_refuses_with_nix_s_words(self):
        a, b = sp(1, "a"), sp(2, "b")
        calls, err = self.verify([{b: "untrusted"}], [a, b])
        self.assertEqual(len(calls), r.VERIFY_TRIES)
        self.assertIn(f"path '{b}' is untrusted", err)
        self.assertNotIn("checking", err)


class VerifyServedSignatures(unittest.TestCase):
    """verify_served_signatures: Nix checks the narinfos already read, from a local copy; the public cache is not
    asked again (GitHub Pages answered that second pass with 429: nix-release 44028935235, 44046948160)."""

    def setUp(self):
        self.a, self.b = sp(1, "a"), sp(2, "b")
        self.info = {
            self.a: {"nar_hash": nh("a"), "nar_size": 120, "references": [self.b, self.a], "url": "nar/x.nar",
                     "signatures": ["rime-1:c2lnYQ==", "other-1:c2lnYg=="], "file_size": 9},
            self.b: {"nar_hash": nh("b"), "nar_size": 64, "references": [], "url": None,
                     "signatures": ["rime-1:c2lnYw=="], "file_size": 4},
        }

    def verify(self, rc=0, err="", info=None):
        seen = {}

        class P:
            def __init__(self):
                self.returncode, self.stdout, self.stderr = rc, b"", err.encode()

        def run(cmd, **kw):
            store = cmd[cmd.index("--store") + 1]
            d = store[len("file://"):] if store.startswith("file://") else None
            seen["cmd"], seen["store"] = cmd, store
            if d:
                seen["files"] = {}
                for f in sorted(os.listdir(d)):
                    with open(os.path.join(d, f)) as fh:
                        seen["files"][f] = fh.read()
            return P()

        saved = r.run
        r.run = run
        try:
            r.verify_served_signatures(self.info if info is None else info, ["rime-1:k"], [self.a, self.b], "public check")
            return seen, None
        except r.Refused as e:
            return seen, str(e)
        finally:
            r.run = saved

    def test_the_narinfos_already_read_are_checked_locally(self):
        seen, err = self.verify()
        self.assertIsNone(err)
        self.assertTrue(seen["store"].startswith("file:///"), seen["store"])
        cmd = seen["cmd"]
        self.assertEqual(cmd[cmd.index("--sigs-needed") + 1], "1")
        self.assertIn("--no-contents", cmd)
        self.assertEqual(cmd[cmd.index("--trusted-public-keys") + 1], "rime-1:k")
        self.assertEqual(cmd[-2:], [self.a, self.b])
        files = seen["files"]
        self.assertEqual(files["nix-cache-info"], "StoreDir: /nix/store\n")
        for p in (self.a, self.b):
            ni = r.parse_narinfo(files[os.path.basename(p)[:32] + ".narinfo"])
            self.assertIsNone(r.narinfo_binds(ni, p, self.info[p]))
            self.assertEqual(ni["Sig"], self.info[p]["signatures"])
            self.assertTrue(ni["NarHash"].startswith("sha256:") and len(ni["NarHash"]) == 59, ni["NarHash"])
            self.assertTrue(ni["URL"])

    def test_a_refusal_quotes_nix_and_not_its_progress(self):
        _, err = self.verify(1, f"checking '{self.a}'...\npath '{self.a}' is untrusted\n")
        self.assertIn(f"path '{self.a}' is untrusted", err)
        self.assertNotIn("checking", err)

    def test_a_narinfo_never_read_is_refused_without_asking_nix(self):
        seen, err = self.verify(info=dict(self.info, **{self.b: None}))
        self.assertIn(f"no narinfo was read for {self.b}", err)
        self.assertEqual(seen, {})


class PathInfo(unittest.TestCase):
    """Nix 2.35 fails `path-info` for a path a binary cache lacks instead of answering null (seen in release-standin)."""

    ERR = ("don't know how to build these paths:\n  {a}\n  {b}\n"
           "error: path '{a}' is not valid\n")

    def fake(self, have):
        calls = []

        class P:
            def __init__(self, rc, out, err):
                self.returncode, self.stdout, self.stderr = rc, out, err

        def run(cmd, **kw):
            asked = [c for c in cmd if c.startswith("/nix/store/")]
            calls.append(asked)
            gone = [a for a in asked if a not in have]
            # Real Nix 2.35, with a substituter that holds the paths (the release jobs trust Rime's cache): unless
            # substitution is off, a path the queried store lacks "will be fetched" from it.
            subst_off = any(cmd[i:i + 3] == ["--option", "substitute", "false"] for i in range(len(cmd)))
            if gone:
                head = "don't know how to build these paths:\n" if subst_off else \
                    f"these {len(gone)} paths will be fetched (0.2 KiB download, 0.3 KiB unpacked):\n"
                err = head + "".join(f"  {g}\n" for g in gone) + f"error: path '{gone[0]}' is not valid\n"
                return P(1, b"", err.encode())
            return P(0, json.dumps({a: {"narHash": nh(a), "narSize": 1, "references": []} for a in asked}).encode(), b"")
        return run, calls

    def test_missing_paths_are_none(self):
        a, b, c = sp(1, "a"), sp(2, "b"), sp(3, "c")
        run, calls = self.fake({b})
        saved = r.run
        r.run = run
        try:
            got = r.nix_path_info([a, b, c], store="http://cache")
        finally:
            r.run = saved
        self.assertIsNone(got[a])
        self.assertIsNone(got[c])
        self.assertEqual(got[b]["nar_hash"], nh(b))
        self.assertEqual(calls, [[a, b, c], [b]])

    def test_other_failures_refuse(self):
        a = sp(1, "a")
        saved = r.run

        class P:
            returncode, stdout, stderr = 1, b"", b"error: unable to download 'http://cache/x.narinfo': HTTP error 500"
        r.run = lambda cmd, **kw: P()
        try:
            with self.assertRaises(r.Refused):
                r.nix_path_info([a], store="http://cache")
        finally:
            r.run = saved

    def test_error_parser(self):
        a, b = sp(1, "a"), sp(2, "b")
        self.assertEqual(r.missing_from_error(self.ERR.format(a=a, b=b)), {a, b})
        self.assertEqual(r.missing_from_error("error: something else"), set())



class S3Signing(unittest.TestCase):
    def test_signing_key_matches_aws_example(self):
        # AWS's documented key derivation example (Signature Version 4, "Examples of how to derive a signing key").
        k = r.sigv4_key("wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", "20120215", "us-east-1", "iam")
        self.assertEqual(k.hex(), "f4780e2d9f65fa895f9c67b32ce1baf0b0d8a43505a000a1a9e090d414db404d")

    def test_request_shape(self):
        import datetime as dt
        env = {"AWS_ACCESS_KEY_ID": "AKID", "AWS_SECRET_ACCESS_KEY": "secret"}
        now = dt.datetime(2026, 11, 1, 2, 3, 4, tzinfo=dt.timezone.utc)
        url, h = r.s3_request("PUT", "s3://rime-cache?endpoint=http://server:9000&region=auto&compression=zstd",
                              "nix-cache-info", b"x", "text/plain", now=now, env=env)
        self.assertEqual(url, "http://server:9000/rime-cache/nix-cache-info")
        self.assertIn("Credential=AKID/20261101/auto/s3/aws4_request", h["Authorization"])
        self.assertIn("SignedHeaders=host;x-amz-content-sha256;x-amz-date", h["Authorization"])
        url2, _ = r.s3_request("PUT", "s3://rime-cache?endpoint=acct.r2.cloudflarestorage.com&region=auto",
                               "nix-cache-info", b"x", "text/plain", now=now, env=env)
        self.assertEqual(url2, "https://acct.r2.cloudflarestorage.com/rime-cache/nix-cache-info")
        with self.assertRaises(r.Refused):
            r.s3_request("PUT", "s3://b", "k", b"", "text/plain", env={})

    def test_file_cache_info(self):
        with tempfile.TemporaryDirectory() as d:
            r.ensure_cache_info("file://" + d + "?compression=zstd")
            with open(os.path.join(d, "nix-cache-info")) as f:
                self.assertEqual(f.read(), "StoreDir: /nix/store\nWantMassQuery: 1\nPriority: 30\n")


def upstream_manifest(**kw):
    clo, plan, sizes, x = synthetic()
    up = {"url_hint": "https://cache.nixos.org", "keys": [UPKEY], "paths": {x["glibc"]}}
    args = dict(release="2026.11.01", previous=None, issued=1796260000,
                source={"rime_os": SHA_A, "rime_shell": SHA_B, "nixpkgs": SHA_N},
                cache_url_hint="https://cache.rimeos.com", cache_keys=[KEY], upstream=up)
    args.update(kw)
    return r.build_manifest(clo, plan, sizes, **args), x


UPKEY = "cache.nixos.org-1:" + base64.b64encode(b"u" * 32).decode()
NAR = "1" * 52 + ".nar.zst"
NAR2 = "2" * 52 + ".nar.zst"
NAR3 = "3" * 52 + ".nar.zst"


class Narinfo(unittest.TestCase):
    TEXT = ("StorePath: /nix/store/" + "a" * 32 + "-x\nURL: nar/" + NAR + "\nCompression: zstd\n"
            "FileHash: sha256:" + "1" * 52 + "\nFileSize: 10\nNarHash: {nh}\nNarSize: 1000\n"
            "References: " + "b" * 32 + "-y\nSig: k:abc\n")

    def test_nix32_encoding_round_trips(self):
        for seed in ("a", "b", "glibc"):
            h = nh(seed)
            n32 = r.nar_hash_nix32(h)
            self.assertTrue(n32.startswith("sha256:") and len(n32) == 7 + 52, n32)
            self.assertEqual(r.sri(n32), h)
        # Nix's own value for sha256("") (nix hash convert --to nix32): 0mdqa9w1p6cmli6976v4wi0sw9r4p5prkj7lzfd1877wk11c9c73
        self.assertEqual(r.nar_hash_nix32("sha256-47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU="),
                         "sha256:0mdqa9w1p6cmli6976v4wi0sw9r4p5prkj7lzfd1877wk11c9c73")

    def test_url_rewrite_keeps_every_other_byte(self):
        t = self.TEXT.format(nh=nh("x"))
        out = r.narinfo_with_url(t, "https://github.com/o/n/releases/download/2026.11.01/" + NAR)
        self.assertEqual([l for l in out.splitlines() if not l.startswith("URL: ")],
                         [l for l in t.splitlines() if not l.startswith("URL: ")])
        self.assertIn("URL: https://github.com/o/n/releases/download/2026.11.01/" + NAR + "\n", out)
        with self.assertRaises(r.Refused):
            r.narinfo_with_url("StorePath: x\n", "u")

    def test_binding(self):
        p = "/nix/store/" + "a" * 32 + "-x"
        want = {"nar_hash": nh("x"), "nar_size": 1000, "references": ["/nix/store/" + "b" * 32 + "-y"]}
        ni = r.parse_narinfo(self.TEXT.format(nh=r.nar_hash_nix32(nh("x"))))
        self.assertEqual(ni["Sig"], ["k:abc"])
        self.assertIsNone(r.narinfo_binds(ni, p, want))
        self.assertIn("NarHash", r.narinfo_binds(ni, p, dict(want, nar_hash=nh("other"))))
        self.assertIn("NarSize", r.narinfo_binds(ni, p, dict(want, nar_size=1)))
        self.assertIn("References", r.narinfo_binds(ni, p, dict(want, references=[])))
        self.assertIn("StorePath", r.narinfo_binds(ni, p + "z", want))


class Notes(unittest.TestCase):
    """The manifest's `notes`: real git histories, the site and GitHub answered from dicts."""

    def setUp(self):
        import types
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.web, self.asked = {}, []
        saved = r.get_json
        self.addCleanup(lambda: setattr(r, "get_json", saved))

        def get(url, deadline, headers=None):
            self.asked.append(url)
            if url not in self.web:
                raise OSError("HTTP Error 404")
            return self.web[url]
        r.get_json = get
        self.os, self.shell = self.repo("os"), self.repo("shell")
        old_os, old_shell = self.head(self.os), self.head(self.shell)
        self.merge(self.os, 7, "feat(update): say how far it has got")
        self.merge(self.os, 8, "chore: tidy")
        self.merge(self.shell, 9, "fix: the clock is right again")
        self.merge(self.shell, 10, "perf: start faster")
        api = "https://api/repos/o/"
        self.web[api + "os/pulls/7"] = {"title": "feat(update): say how far it has got",
                                        "body": "## What\n\nx\n\n## Release note\n\n<!-- what\nsomeone sees -->\nThe `notch` shows\nhow far [it](http://x) is.\n\n## Verified\n\ny"}
        self.web[api + "os/pulls/8"] = {"title": "chore: tidy", "body": "no section"}
        self.web[api + "shell/pulls/9"] = {"title": "fix: the clock is right again", "body": "## Release note\r\n\r\nnone\r\n"}
        # 10 does not answer: its title alone.
        self.a = types.SimpleNamespace(notes_site="https://site/updates", notes_os_repo="o/os", notes_shell_repo="o/shell",
                                       gh_api="https://api", os_history=self.os, shell_history=self.shell,
                                       rime_os=self.head(self.os), rime_shell=self.head(self.shell))
        self.prev = {"release": "2026.11.03", "source": {"rime_os": old_os, "rime_shell": old_shell}}

    def git(self, d, *args):
        return subprocess.run(["git", "-C", d, "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout.decode().strip()

    def repo(self, name):
        d = os.path.join(self.tmp.name, name)
        os.makedirs(d)
        self.git(d, "init", "-q", "-b", "main")
        self.git(d, "commit", "-q", "--allow-empty", "-m", "start")
        return d

    def head(self, d):
        return self.git(d, "rev-parse", "HEAD")

    def merge(self, d, n, title):
        self.git(d, "checkout", "-q", "-b", f"b{n}")
        self.git(d, "commit", "-q", "--allow-empty", "-m", "work")
        self.git(d, "checkout", "-q", "main")
        self.git(d, "merge", "-q", "--no-ff", "-m", f"Merge pull request #{n} from o/b{n}", "-m", title, f"b{n}")

    def site(self, *ids, **more):
        self.web["https://site/updates/index.json"] = {"releases": [{"id": i, "maintenance": i in more.get("maintenance", ())} for i in ids]}
        for i in ids:
            self.web[f"https://site/updates/{i}.json"] = {
                "id": i, "title": "T " + i, "date": "2026-11-01", "summary": "S", "maintenance": False, "extra": 1,
                "changes": [{"id": "x", "area": "shell", "kind": "new", "title": "C", "summary": "D", "source": []}]}

    def test_this_release_from_its_pull_requests_and_the_rest_from_the_site(self):
        self.site("2026.11.03", "2026.11.02.10", "2026.11.02.9", "2026.11.01", maintenance=["2026.11.01"])
        n = r.release_notes(self.a, "2026.11.04", 1793750400, self.prev)
        self.assertEqual([e["id"] for e in n["releases"]], ["2026.11.04", "2026.11.03", "2026.11.02.10", "2026.11.02.9"])
        new = n["releases"][0]
        self.assertEqual(new["changes"], [
            {"area": "system", "kind": "new", "title": "Say how far it has got", "summary": "The notch shows how far it is."},
            {"area": "shell", "kind": "improved", "title": "Start faster", "summary": ""}])
        self.assertEqual(new["title"], "Say how far it has got, and 1 more change")
        self.assertEqual(sorted(n["releases"][1]), sorted(["id", "title", "date", "maintenance", "summary", "changes"]))
        self.assertEqual(sorted(n["releases"][1]["changes"][0]), ["area", "kind", "summary", "title"])

    def test_the_site_down_keeps_what_the_last_manifest_carried(self):
        self.prev["notes"] = {"schema": 1, "releases": [r.notes_entry("2026.11.03", 1, [{"area": "shell", "kind": "new", "title": "Kept", "summary": ""}])]}
        n = r.release_notes(self.a, "2026.11.04", 1793750400, self.prev)
        self.assertEqual([e["title"] for e in n["releases"]][1:], ["Kept"])
        self.assertEqual(len(n["releases"][0]["changes"]), 2)

    def test_what_is_carried_already_is_not_fetched_again_but_for_the_newest(self):
        ids = [f"2026.11.{d:02d}" for d in range(20, 0, -1)]
        self.site(*ids)
        self.prev["notes"] = {"schema": 1, "releases": [r.notes_entry(i, 1, [{"area": "shell", "kind": "new", "title": "old", "summary": ""}]) for i in ids]}
        r.release_notes(self.a, "2026.11.21", 1, self.prev)
        self.assertEqual(sum(u.startswith("https://site/updates/2026") for u in self.asked), r.NOTES_REFRESH)

    def test_it_is_bounded_and_nothing_in_it_raises(self):
        self.site(*[f"2026.10.{d:02d}" for d in range(31, 0, -1)], *[f"2026.09.{d:02d}" for d in range(30, 0, -1)])
        n = r.release_notes(self.a, "2026.11.04", 1, self.prev)
        self.assertEqual(len(n["releases"]), r.NOTES_MAX)
        self.assertEqual(n["releases"][0]["id"], "2026.11.04")
        self.web["https://site/updates/index.json"] = ["odd"]
        self.prev["notes"] = {"releases": [{"no": "id"}]}
        self.a.os_history = "/nonexistent"
        self.assertIsNone(r.release_notes(self.a, "2026.11.04", 1, self.prev))

    def test_no_site_no_notes(self):
        self.a.notes_site = None
        self.assertIsNone(r.release_notes(self.a, "2026.11.04", 1, self.prev))

    def test_a_release_nobody_would_notice(self):
        self.a.rime_shell = self.prev["source"]["rime_shell"]
        self.prev["source"]["rime_os"] = self.git(self.os, "rev-parse", "HEAD~1")  # only the chore since
        e = r.release_notes(self.a, "2026.11.04", 1, self.prev)["releases"][0]
        self.assertEqual((e["maintenance"], e["title"], e["changes"]), (True, "Maintenance build", []))

    def test_the_words_become_plain_text(self):
        self.assertEqual(r.note_text("One\ntwo\n\n- a **b**\n- c\u0007"), "One two\n\u2022 a b\n\u2022 c")
        self.assertIsNone(r.release_note_section("## Verified\n\nx"))
        self.assertEqual(r.release_note_section("## Release note\n\nx\n### y\n\n# End\nz"), "x ### y")

    def test_the_schema_allows_them(self):
        try:
            import jsonschema
        except ImportError:
            self.skipTest("no jsonschema")
        m = manifest()
        m["notes"] = r.release_notes(self.a, "2026.11.04", 1, self.prev)
        here = os.environ.get("RIME_NIX_RELEASE_SCHEMAS") or os.path.dirname(_path)
        jsonschema.validate(m, json.load(open(os.path.join(here, "schema", "nix-release.v1.schema.json"))))
        self.assertEqual(r.validate(m), [])


class PublishGuards(unittest.TestCase):
    def test_a_test_variant_is_never_published(self):
        _, plan, _, _ = synthetic()
        r.refuse_unpublishable(plan, False)
        plan["variants"]["plain"]["publishable"] = False
        plan["variants"]["plain"]["note"] = "rime-vm has a test account"
        with self.assertRaisesRegex(r.Refused, "plain is not publishable .rime-vm has a test account."):
            r.refuse_unpublishable(plan, False)
        del plan["variants"]["plain"]["publishable"]
        with self.assertRaisesRegex(r.Refused, "not publishable"):
            r.refuse_unpublishable(plan, False)
        r.refuse_unpublishable(plan, True)  # the stand-in only

    def test_a_path_that_may_not_be_redistributed_is_never_published(self):
        # R14 (nix/redistributable.nix): the plan names the vendor app's paths; the closure must not hold one.
        clo, plan, sizes, n = synthetic()
        vendor = sp(20, "rime-chatgpt-26.1027.51404")
        plan["non_redistributable"] = [vendor, sp(21, "chatgpt-26.1027.51404-1.x86_64.rpm")]
        r.refuse_non_redistributable(clo, plan)  # not in the closure: fine
        clo["paths"][vendor] = {"nar_hash": nh(vendor), "nar_size": 5, "references": []}
        clo["catalogue_outs"] = [vendor]
        sizes[vendor] = 5
        plan["catalogue"] = [{"name": "chatgpt", "version": "26.1027.51404", "out": vendor}]
        with self.assertRaisesRegex(r.Refused, "may not be redistributed.*rime-chatgpt"):
            r.refuse_non_redistributable(clo, plan)
        with self.assertRaisesRegex(r.Refused, "may not be redistributed"):
            r.build_manifest(clo, plan, sizes, release="2026.11.01", previous=None, issued=1,
                             source={"rime_os": SHA_A, "rime_shell": SHA_B, "nixpkgs": SHA_N},
                             cache_url_hint="", cache_keys=[KEY])
        plan["non_redistributable"] = ["chatgpt"]
        with self.assertRaisesRegex(r.Refused, "not a store path"):
            r.refuse_non_redistributable(clo, plan)

    def test_publish_refuses_a_vendor_path_before_anything_is_uploaded(self):
        # R14: `publish` refuses before its fill; build_manifest's own refusal comes only after the upload.
        import types

        class Uploaded(Exception):
            pass

        class Reg:
            def __init__(self, *a, **k):
                pass

            def tag_state(self, tag):
                return None

        clo, plan, _, _ = synthetic()
        vendor = sp(20, "rime-chatgpt-26.1027.51404")
        clo["paths"][vendor] = {"nar_hash": nh(vendor), "nar_size": 5, "references": []}
        plan["non_redistributable"] = [vendor]
        uploads = []

        def upload(*a, **k):
            uploads.append(a)
            raise Uploaded()

        saved = (r.Registry, r.fill, r.gh_fill)
        r.Registry, r.fill, r.gh_fill = Reg, upload, upload
        try:
            with tempfile.TemporaryDirectory() as t:
                art = os.path.join(t, "artifact")
                os.makedirs(art)
                with open(os.path.join(art, "closure.json"), "w") as f:
                    json.dump(clo, f)
                with open(os.path.join(art, "split.json"), "w") as f:
                    json.dump({"upstream": [], "rime": sorted(clo["paths"])}, f)
                with open(os.path.join(t, "plan.json"), "w") as f:
                    json.dump(plan, f)
                a = types.SimpleNamespace(
                    rime_os=SHA_A, rime_shell=SHA_B, nixpkgs=SHA_N, repo="localhost:5000/rime", plain_http=True,
                    cosign="cosign", out=os.path.join(t, "out"), plan=os.path.join(t, "plan.json"),
                    allow_test_variants=False, artifact=art, cache_pubkey=[KEY], signer=None, fulcio_root=None,
                    issuer=None, channel="edge", bootc_release_id=None, bootc_revision=None, bootc_shell=None,
                    release="2026.11.01", next_release_id=None, today=None, backend="s3", cache="s3://rime-test",
                    secret_key_file=None, upstream=None, upstream_key=[], public=None)
                with self.assertRaisesRegex(r.Refused, "may not be redistributed.*rime-chatgpt"):
                    r.cmd_publish(a)
        finally:
            r.Registry, r.fill, r.gh_fill = saved
        self.assertEqual(uploads, [], "the publish uploaded before it refused")

    def test_a_device_built_app_is_published_as_its_derivation(self):
        clo, plan, sizes, n = synthetic()
        drv = sp(22, "rime-chatgpt-26.1027.51404.drv")
        out = sp(20, "rime-chatgpt-26.1027.51404")
        clo["paths"][drv] = {"nar_hash": nh(drv), "nar_size": 7, "references": []}
        clo["catalogue_outs"] = [drv]
        sizes[drv] = 7
        plan["non_redistributable"] = [out]
        plan["catalogue"] = [{"name": "chatgpt", "version": "26.1027.51404", "out": drv, "build": "device"}]
        args = dict(release="2026.11.01", previous=None, issued=1,
                    source={"rime_os": SHA_A, "rime_shell": SHA_B, "nixpkgs": SHA_N},
                    cache_url_hint="https://cache.rimeos.com", cache_keys=[KEY])
        m = r.build_manifest(clo, plan, sizes, **args)
        self.assertEqual(r.validate(m), [])
        (c,) = m["catalogue"]
        self.assertEqual((m["paths"][c["out"]]["path"], c["build"]), (drv, "device"))
        # A device build that names an output, and a cache build that names a derivation, are refused.
        plan["catalogue"][0].update(out=drv, build="cache")
        with self.assertRaisesRegex(r.Refused, "build 'cache'"):
            r.build_manifest(clo, plan, sizes, **args)
        plan["catalogue"][0].update(out=n["shell"], build="device")
        with self.assertRaisesRegex(r.Refused, "built on the device, but .* is not a derivation"):
            r.build_manifest(clo, plan, sizes, **args)
        bad = copy.deepcopy(m)
        del bad["catalogue"][0]["build"]
        self.assertTrue(any("device build names a derivation" in e for e in r.validate(bad)))
        bad["catalogue"][0]["build"] = "elsewhere"
        self.assertTrue(any("neither cache nor device" in e for e in r.validate(bad)))

    def test_the_push_hook_needs_a_test_signed_run(self):
        import types
        old = os.environ.get("RIME_TEST_BEFORE_PUSH")
        os.environ["RIME_TEST_BEFORE_PUSH"] = "touch /tmp/pwned"
        try:
            self.assertIsNone(r.before_push_hook(types.SimpleNamespace(test_signing=None)))
            self.assertEqual(r.before_push_hook(types.SimpleNamespace(test_signing="/root/sign")), "touch /tmp/pwned")
        finally:
            if old is None:
                del os.environ["RIME_TEST_BEFORE_PUSH"]
            else:
                os.environ["RIME_TEST_BEFORE_PUSH"] = old

    def test_nar_urls_are_absolute_and_off_the_pages_origin(self):
        o = "cache.rimeos.com"
        self.assertIsNone(r.nar_url_problem("https://github.com/o/n/releases/download/2026.11.01/" + NAR, o))
        self.assertIn("not absolute", r.nar_url_problem("nar/" + NAR, o))
        self.assertIn("not absolute", r.nar_url_problem("file:///nix/" + NAR, o))
        self.assertIn("Pages origin", r.nar_url_problem("https://cache.rimeos.com/nar/" + NAR, o))


class UpstreamManifest(unittest.TestCase):
    def test_origin_and_keys(self):
        m, x = upstream_manifest()
        self.assertEqual(r.validate(m), [])
        self.assertEqual(m["cache"]["keys"], [KEY, UPKEY])
        self.assertEqual(m["cache"]["upstream"], {"url_hint": "https://cache.nixos.org", "keys": [UPKEY]})
        origin = {e["path"]: e["origin"] for e in m["paths"]}
        self.assertEqual(origin.pop(x["glibc"]), "upstream")
        self.assertEqual(set(origin.values()), {"rime"})

    def test_refusals(self):
        m, _ = upstream_manifest()
        bad = copy.deepcopy(m)
        bad["cache"]["keys"] = [KEY]
        self.assertTrue(any("not all in cache.keys" in e for e in r.validate(bad)))
        bad = copy.deepcopy(m)
        bad["paths"][0]["origin"] = "elsewhere"
        self.assertTrue(any("origin" in e for e in r.validate(bad)))
        plain = manifest()
        plain["paths"][0]["origin"] = "rime"
        self.assertTrue(any("origin without cache.upstream" in e for e in r.validate(plain)))


class GitHubAssets(unittest.TestCase):
    """The asset uploader against fake_github.py (the same server the stand-in runs)."""

    def setUp(self):
        import sys
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import fake_github
        self.fg = fake_github
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.state = fake_github.State(os.path.join(d, "gh"), "o/n", "TOKEN")
        self.srv = [fake_github.serve(self.state, role, "127.0.0.1:0", "") for role in ("api", "download", "objects")]
        api, dl, objs = (f"http://127.0.0.1:{s.server_address[1]}" for s in self.srv)
        self.srv[1].RequestHandlerClass = fake_github.handler(self.state, "download", objs)
        self.api, self.dl = api, dl
        self.files = {}
        for name, body in ((NAR, b"one"), (NAR2, b"two!"), (NAR3, b"three")):
            p = os.path.join(d, name)
            open(p, "wb").write(body)
            self.files[name] = p

    def tearDown(self):
        for s in self.srv:
            s.shutdown()
            s.server_close()
        self.tmp.cleanup()

    def gh(self, token="TOKEN", max_assets=1000):
        return r.GitHub("o/n", token, api=self.api, uploads=self.api, download=self.dl, max_assets=max_assets)

    def test_upload_then_idempotent(self):
        urls, n = self.gh().put_assets("2026.11.01", self.files)
        self.assertEqual(n, 3)
        self.assertEqual(urls[NAR], f"{self.dl}/o/n/releases/download/2026.11.01/{NAR}")
        import urllib.request
        with urllib.request.urlopen(urls[NAR2]) as resp:  # 302 to the objects origin, followed
            self.assertEqual(resp.read(), b"two!")
            self.assertNotEqual(resp.geturl(), urls[NAR2])
        self.assertEqual(r.http_reachable(urls[NAR3]), 200)
        urls2, n2 = self.gh().put_assets("2026.11.01", self.files)
        self.assertEqual((urls2, n2), (urls, 0))

    def test_broken_asset_is_replaced(self):
        self.gh().put_assets("2026.11.01", {NAR: self.files[NAR]})
        self.state.data["releases"][0]["assets"][0]["state"] = "starter"
        urls, n = self.gh().put_assets("2026.11.01", {NAR: self.files[NAR]})
        self.assertEqual(n, 1)
        self.assertEqual([a["state"] for a in self.state.data["releases"][0]["assets"]], ["uploaded"])

    def test_parts_when_a_release_is_full(self):
        urls, n = self.gh(max_assets=2).put_assets("2026.11.01", self.files)
        self.assertEqual(n, 3)
        tags = sorted(x["tag_name"] for x in self.state.data["releases"])
        self.assertEqual(tags, ["2026.11.01", "2026.11.01-part2"])
        self.assertTrue(urls[NAR3].endswith("/2026.11.01-part2/" + NAR3), urls)
        self.assertEqual(self.gh(max_assets=2).put_assets("2026.11.01", self.files)[1], 0)

    def test_refusals(self):
        with self.assertRaises(r.Refused):
            self.gh(token="WRONG").put_assets("2026.11.01", self.files)  # 401 on create
        with self.assertRaises(r.Refused):
            self.gh().put_assets("2026.11.01", {"../evil": self.files[NAR]})
        with self.assertRaises(r.Refused):
            r.GitHub("not a repo", "t")
        self.assertEqual(r.http_reachable(f"{self.dl}/o/n/releases/download/2026.11.01/{NAR}"), 404)

    def deltas_dir(self, n=3):
        d = self.tmp.name
        os.makedirs(os.path.join(d, "deltas"), exist_ok=True)
        entries = []
        for i in range(n):
            name = "abc"[i] * 52 + ".delta"
            open(os.path.join(d, "deltas", name), "wb").write(b"delta %d" % i)
            entries.append({"path": sp(i + 1, f"p{i}"), "name": name})
        return d, entries

    def test_deltas_uploaded_while_pages_deploys_are_not_sent_again(self):
        d, entries = self.deltas_dir()
        early = r.EarlyDeltaUpload(self.gh(), "2026.11.01", d, entries)
        early.join()
        self.assertIsNone(early.error)
        before = len(self.state.data["releases"][0]["assets"])
        logs = []
        saved = r.log
        r.log = logs.append
        try:
            out = r.publish_deltas(self.gh(), "2026.11.01", d, entries)
        finally:
            r.log = saved
        self.assertEqual(before, 3)
        self.assertEqual(len(self.state.data["releases"][0]["assets"]), 3, "an early delta was uploaded twice")
        self.assertIn("deltas: 3 published (0 uploaded now)", logs)
        self.assertEqual([e["file"] for e in out], [f"2026.11.01/{e['name']}" for e in entries])

    def test_a_failed_early_upload_is_made_up_by_publish(self):
        d, entries = self.deltas_dir()
        early = r.EarlyDeltaUpload(self.gh(token="WRONG"), "2026.11.01", d, entries)
        early.join()
        self.assertIsInstance(early.error, r.Refused)  # reported, not raised
        out = r.publish_deltas(self.gh(), "2026.11.01", d, entries)
        self.assertEqual(len(out), 3)

    def stopping_gh(self, after):
        gh, real, sent = self.gh(), r.GitHub.upload, []

        def upload(rel, name, path):
            if len(sent) >= after:
                raise r.Refused(f"uploading {name} answered 403: API rate limit exceeded")
            sent.append(name)
            return real(gh, rel, name, path)
        gh.upload = upload
        return gh

    def test_a_refused_delta_upload_publishes_the_others(self):
        """Publish run 52722692586 (2026-12-31) refused a whole release over a delta GitHub would not take."""
        d, entries = self.deltas_dir()
        c = entries[2]["name"]  # uploaded by the early pass, and last by name: a refusal before it must not hide it
        self.gh().put_assets("2026.11.01", {c: os.path.join(d, "deltas", c)})
        logs, saved = [], r.log
        r.log = logs.append
        try:
            out = r.publish_deltas(self.stopping_gh(1), "2026.11.01", d, entries)
            none = r.publish_deltas(self.gh(token="WRONG"), "2026.11.02", d, entries)
        finally:
            r.log = saved
        self.assertEqual([e["name"] for e in out], [entries[0]["name"], c])
        self.assertTrue(any("1 paths are published without their delta" in x for x in logs), logs)
        self.assertEqual(none, [])

    def test_a_refused_nar_upload_still_refuses_the_release(self):
        with self.assertRaises(r.Refused):
            self.stopping_gh(1).put_assets("2026.11.01", self.files)

    def test_optional_uploads_end_when_their_time_is_up(self):
        gh = self.gh()
        urls, n, why = gh.put_optional_assets("2026.11.01", self.files, -1)
        self.assertEqual((urls, n), ({}, 0))
        self.assertIn("3 files left", why)
        self.assertIsNone(gh.deadline)  # the NARs' uploads wait as before
        self.assertEqual(gh.put_assets("2026.11.01", self.files)[1], 3)

    def test_a_nar_over_the_asset_limit_is_refused_before_any_upload(self):
        old = r.GH_MAX_ASSET
        r.GH_MAX_ASSET = 4  # "three" is 5 bytes: over the (scaled-down) 2 GiB limit
        try:
            with self.assertRaises(r.Refused) as cm:
                self.gh().put_assets("2026.11.01", self.files)
            self.assertIn("under 2 GiB", str(cm.exception))
        finally:
            r.GH_MAX_ASSET = old
        self.assertEqual(self.state.data["releases"], [])  # nothing was created or uploaded


class DeltaConcurrency(unittest.TestCase):
    """cmd_deltas' pacing: zstd runs never exceed --jobs; a path whose NARs are under 2^DELTA_LONG fetches outside
    those slots, --fetch-jobs at once; a larger one fetches inside its slot, as before --fetch-jobs."""

    def run_deltas(self, nar_size, jobs, fetch_jobs, n=8):
        import threading
        import types
        new = [sp(100 + i, f"pkg{i}-2.0") for i in range(n)]
        old = [sp(200 + i, f"pkg{i}-1.0") for i in range(n)]
        clo = {"paths": {p: {"nar_hash": nh(p), "nar_size": nar_size, "references": []} for p in new}}
        staged = {p: ("", {"FileSize": "5000", "URL": "nar/x.nar.zst"}) for p in new}
        prev = {"release": "2026.11.01", "paths": [{"path": p, "nar_hash": nh(p), "nar_size": nar_size} for p in old]}
        lock, live, peak = threading.Lock(), {"fetch": 0, "zstd": 0}, {"fetch": 0, "zstd": 0}

        def busy(kind, seconds):
            with lock:
                live[kind] += 1
                peak[kind] = max(peak[kind], live[kind])
            time.sleep(seconds)
            with lock:
                live[kind] -= 1

        def fetch(path, dest, *x):
            busy("fetch", 0.05)
            with open(dest, "wb") as f:
                f.write(b"nar")

        def zstd(base, new_nar, h, w, dest, level=19):
            busy("zstd", 0.02)
            with open(dest, "wb") as f:
                f.write(b"d")
            return 1
        names = ("load_stage", "validate", "nar_from_stage", "nar_checked", "make_delta", "nix_path_info")
        saved = {k: getattr(r, k) for k in names}
        # an upstream path with no earlier version: no delta is tried for it, so the upstream cache is not asked its size
        r.load_stage = lambda art: (clo, {"rime": new, "upstream": [sp(300, "glibc-2.40")]}, staged)
        r.validate = lambda m: []
        def stage_nar(art, ni, dest, *x):
            with open(dest, "wb") as f:
                f.write(b"nar")
        r.nar_from_stage = stage_nar
        r.nar_checked = fetch
        r.make_delta = zstd
        r.nix_path_info = lambda *x, **k: self.fail("asked the upstream cache about paths no delta is tried for")
        try:
            with tempfile.TemporaryDirectory() as d:
                art = os.path.join(d, "art")
                os.makedirs(art)
                with open(os.path.join(d, "prev.json"), "w") as f:
                    json.dump(prev, f)
                r.cmd_deltas(types.SimpleNamespace(
                    artifact=art, previous_manifest=os.path.join(d, "prev.json"), level=19, max_ratio=0.8,
                    upstream="https://up", substituter=[], trusted_key=[], tmp=d, jobs=jobs, fetch_jobs=fetch_jobs))
                with open(os.path.join(art, "deltas.json")) as f:
                    table = json.load(f)
        finally:
            for k, v in saved.items():
                setattr(r, k, v)
        self.assertEqual(len(table["files"]), n, table["skipped"])
        self.assertEqual([e["path"] for e in table["files"]], sorted(new))  # the order is the paths', not the pool's
        return peak

    def test_small_paths_fetch_beyond_the_zstd_slots(self):
        peak = self.run_deltas(nar_size=1000, jobs=1, fetch_jobs=4)
        self.assertEqual(peak["zstd"], 1)
        self.assertGreater(peak["fetch"], 1, "small paths fetched one at a time, inside the zstd slot")

    def test_a_large_path_fetches_inside_its_slot(self):
        peak = self.run_deltas(nar_size=1 << r.DELTA_LONG, jobs=1, fetch_jobs=4)
        self.assertEqual(peak, {"fetch": 1, "zstd": 1})

    def test_without_fetch_jobs_the_pace_is_jobs(self):
        peak = self.run_deltas(nar_size=1000, jobs=2, fetch_jobs=0)
        self.assertLessEqual(peak["fetch"], 2)
        self.assertLessEqual(peak["zstd"], 2)

    def real_deltas(self, jobs, fetch_jobs, fail_base=None):
        """cmd_deltas with the real make_delta (zstd --patch-from) on small NARs; (deltas.json bytes, {file: bytes},
        log lines). The fetches are stubbed to write fixed bytes per path; `fail_base` refuses that base's fetch."""
        import random
        import types
        rnd = random.Random(11)
        n = 6
        new = [sp(100 + i, f"pkg{i}-2.0") for i in range(n)]
        old = [sp(200 + i, f"pkg{i}-1.0") for i in range(n)]
        base_bytes = {o: bytes(rnd.getrandbits(8) for _ in range(40_000 + 5_000 * i)) for i, o in enumerate(old)}
        new_bytes = {p: base_bytes[o][:9_000] + f"version {i}".encode() * 50 + base_bytes[o][9_000:]
                     for i, (p, o) in enumerate(zip(new, old))}
        sri_of = lambda b: "sha256-" + base64.b64encode(hashlib.sha256(b).digest()).decode()
        clo = {"paths": {p: {"nar_hash": sri_of(b), "nar_size": len(b), "references": []} for p, b in new_bytes.items()}}
        staged = {p: ("", {"FileSize": str(len(b)), "URL": f"nar/{i}.nar.zst"}) for i, (p, b) in enumerate(new_bytes.items())}
        by_url = {staged[p][1]["URL"]: new_bytes[p] for p in new}
        prev = {"release": "2026.11.01",
                "paths": [{"path": o, "nar_hash": sri_of(b), "nar_size": len(b)} for o, b in base_bytes.items()]}
        names = ("load_stage", "validate", "nar_from_stage", "nar_checked", "nix_path_info", "log")
        saved = {k: getattr(r, k) for k in names}
        logs = []

        def from_stage(art, ni, dest, *x):
            with open(dest, "wb") as f:
                f.write(by_url[ni["URL"]])

        def checked(path, dest, *x):
            if path == fail_base:
                raise r.Refused(f"https://cache.example/{path}: HTTP 429 (asked 6 times)")
            with open(dest, "wb") as f:
                f.write(base_bytes[path])
        r.load_stage = lambda art: (clo, {"rime": new, "upstream": []}, staged)
        r.validate = lambda m: []
        r.nar_from_stage, r.nar_checked = from_stage, checked
        r.nix_path_info = lambda *x, **k: {}
        r.log = logs.append
        try:
            with tempfile.TemporaryDirectory() as d:
                art = os.path.join(d, "art")
                os.makedirs(art)
                with open(os.path.join(d, "prev.json"), "w") as f:
                    json.dump(prev, f)
                r.cmd_deltas(types.SimpleNamespace(
                    artifact=art, previous_manifest=os.path.join(d, "prev.json"), level=19, max_ratio=0.8,
                    upstream="https://up", substituter=[], trusted_key=[], tmp=d, jobs=jobs, fetch_jobs=fetch_jobs))
                table = open(os.path.join(art, "deltas.json"), "rb").read()
                files = {f: open(os.path.join(art, "deltas", f), "rb").read()
                         for f in sorted(os.listdir(os.path.join(art, "deltas")))}
        finally:
            for k, v in saved.items():
                setattr(r, k, v)
        return table, files, logs

    def test_parallel_deltas_are_byte_equal_to_serial(self):
        """The same stage and previous release give the same deltas.json and the same delta files, byte for byte,
        one path at a time and 4 zstd runs with 8 paths fetching at once: the pool changes the order work is done in,
        never what is written (the table is in the paths' order)."""
        serial = self.real_deltas(jobs=1, fetch_jobs=0)
        parallel = self.real_deltas(jobs=4, fetch_jobs=8)
        self.assertEqual(len(json.loads(serial[0])["files"]), 6, serial[0][:300])
        self.assertEqual(serial[0], parallel[0])
        self.assertEqual(serial[1], parallel[1])

    def test_a_base_skipped_on_a_rate_limit_is_counted(self):
        table, _, logs = self.real_deltas(jobs=2, fetch_jobs=4, fail_base=sp(203, "pkg3-1.0"))
        self.assertEqual(len(json.loads(table)["files"]), 5)
        self.assertTrue(any("1 bases skipped because a cache answered HTTP 429 or 5xx" in m for m in logs), logs)
        _, _, clean = self.real_deltas(jobs=2, fetch_jobs=4)
        self.assertFalse(any("bases skipped" in m for m in clean))

    def test_only_the_tried_paths_are_sized_upstream(self):
        asked = []
        saved = r.nix_path_info
        r.nix_path_info = lambda paths, store=None: asked.append(sorted(paths)) or {p: {"file_size": 7} for p in paths}
        try:
            sizes = r.download_sizes({}, {"upstream": [sp(1, "a"), sp(2, "b"), sp(3, "c")]}, "https://up",
                                     only=[sp(2, "b"), sp(9, "z")])
        finally:
            r.nix_path_info = saved
        self.assertEqual(asked, [[sp(2, "b")]])
        self.assertEqual(sizes, {sp(2, "b"): 7})


def delta_case(d, payload=b"delta-bytes" * 3, full=100):
    """A previous release with an older rime-shell, and one delta for the new rime-shell in artifact `d`."""
    clo, plan, sizes, n = synthetic()
    old_shell = sp(20, "rime-shell")
    prev = manifest(release="2026.11.01")
    for e in prev["paths"]:
        if e["path"] == n["shell"]:
            e["path"], e["nar_hash"], e["nar_size"] = old_shell, nh(old_shell), 900
    prev["paths"].sort(key=lambda e: e["path"])
    digest = hashlib.sha256(payload).digest()
    name = r.nix32_raw(digest) + ".delta"
    os.makedirs(os.path.join(d, "deltas"), exist_ok=True)
    open(os.path.join(d, "deltas", name), "wb").write(payload)
    entry = {"path": n["shell"], "base": old_shell, "base_nar_hash": nh(old_shell), "base_nar_size": 900,
             "name": name, "file_hash": "sha256-" + base64.b64encode(digest).decode(), "file_size": len(payload),
             "window_log": 27, "full_size": full}
    with open(os.path.join(d, "deltas.json"), "w") as f:
        json.dump({"schema": 1, "from": "2026.11.01", "files": [entry], "skipped": []}, f)
    sizes[n["shell"]] = full
    return clo, plan, sizes, prev, entry, n


class Deltas(unittest.TestCase):
    def deltas_on_a_host_without_the_release(self, d, corrupt=False, upstream_new=False, base_in_store=True,
                                              cache=None):
        """`rime-nix-release deltas` as the assemble job runs it: the release's Rime-built paths are in the merged stage
        and NOT in this host's store; the previous release's paths (the bases) are. Real NARs, real zstd."""
        import types
        clo, _, _, n = synthetic()
        # sorts where the new one does, so the previous manifest's reference indices stay as built
        old_shell = n["shell"].replace("-rime-shell", "")[:-1] + H[2] + "-rime-shell"
        old = b"".join(hashlib.sha256(str(i).encode()).digest() for i in range(6000))  # 192 KB, incompressible
        new = old[:5000] + b"three small edits" + old[5017:90000] + b"!" + old[90001:]
        sri_of = lambda b: "sha256-" + base64.b64encode(hashlib.sha256(b).digest()).decode()
        clo["paths"][n["shell"]].update(nar_hash=sri_of(new), nar_size=len(new))
        art = write_artifact(d, "artifact", clo, {n["shell"]}, [n["shell"]])
        if upstream_new:  # the new path is an upstream one: not staged, and this store cannot get it either
            split = json.load(open(os.path.join(art, "split.json")))
            split = {"rime": [], "upstream": sorted(split["rime"] + split["upstream"])}
            json.dump(split, open(os.path.join(art, "split.json"), "w"))
            for f in os.listdir(os.path.join(art, "cache")):
                if f.endswith(".narinfo"):
                    os.remove(os.path.join(art, "cache", f))
        ni_file = os.path.join(art, "cache", os.path.basename(n["shell"])[:32] + ".narinfo")
        if not upstream_new:
            nar = os.path.join(art, "cache", r.parse_narinfo(open(ni_file).read())["URL"])
            subprocess.run(["zstd", "-q", "-19", "-f", "-o", nar], input=new if not corrupt else new + b"x", check=True)
            open(ni_file, "a").write(f"FileSize: {os.path.getsize(nar)}\n")
        prev = manifest(release="2026.11.01")
        for e in prev["paths"]:
            if e["path"] == n["shell"]:
                e["path"], e["nar_hash"], e["nar_size"] = old_shell, sri_of(old), len(old)
        self.assertEqual(r.validate(prev), [])
        json.dump(prev, open(os.path.join(d, "prev.json"), "w"))
        dumped = []

        def dump(path, dest, nar_hash, nar_size):  # this host's store: the bases only (or nothing)
            dumped.append(path)
            if path != old_shell or not base_in_store:
                raise r.Refused(f"nix-store --dump {path}: path is not valid")
            open(dest, "wb").write(old)

        caches, server = [], None
        if cache:  # a binary cache serving the base (cache(dir, path, nar bytes) writes it), over HTTP on loopback
            import functools
            import http.server
            import threading
            root = os.path.join(d, "bincache")
            cache(root, old_shell, old)
            handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=root)
            handler.func.log_message = lambda *a: None
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            caches = [f"http://127.0.0.1:{server.server_address[1]}"]

        import contextlib
        import io
        saved = (r.dump_checked, r.download_sizes)
        r.dump_checked = dump
        if upstream_new:  # its download size from the upstream cache
            r.download_sizes = lambda staged, split, upstream, only=None: {n["shell"]: 150000}
        stdout, err = io.StringIO(), None
        try:
            with contextlib.redirect_stdout(stdout):
                r.cmd_deltas(types.SimpleNamespace(
                    artifact=art, previous_manifest=os.path.join(d, "prev.json"), level=19,
                    max_ratio=r.DELTA_MAX_RATIO, upstream=None, substituter=caches, trusted_key=[], tmp=d, jobs=2))
        except r.Refused as e:
            err = e
        finally:
            r.dump_checked, r.download_sizes = saved
            if server:
                server.shutdown()
                server.server_close()
        self.last = (stdout.getvalue(), err)
        return json.load(open(os.path.join(art, "deltas.json"))), dumped, n, old_shell

    def test_deltas_on_the_assemble_host_read_the_new_nar_from_the_stage(self):
        with tempfile.TemporaryDirectory() as d:
            table, dumped, n, old_shell = self.deltas_on_a_host_without_the_release(d)
            self.assertEqual([(e["path"], e["base"]) for e in table["files"]], [(n["shell"], old_shell)])
            self.assertLess(table["files"][0]["file_size"], 2000)
            self.assertNotIn(n["shell"], dumped, "the new path was asked of a store that does not hold it")
            self.assertEqual(self.last, ("", None), "a clean run warns or fails")

    @staticmethod
    def serve(compression, nar_bytes=None):
        """A binary cache directory holding one path's narinfo and NAR (relative URL), as cache.rimeos.com or
        cache.nixos.org serve them; nar_bytes replaces the NAR's contents (a cache serving other bytes)."""
        def write(root, path, nar):
            os.makedirs(os.path.join(root, "nar"), exist_ok=True)
            body = nar if nar_bytes is None else nar_bytes
            name = f"nar/{os.path.basename(path)[:32]}.nar" + {"zstd": ".zst", "xz": ".xz", "none": ""}[compression]
            tool = {"zstd": ["zstd", "-q", "-c"], "xz": ["xz", "-q", "-c"]}.get(compression)
            data = subprocess.run(tool, input=body, stdout=subprocess.PIPE, check=True).stdout if tool else body
            open(os.path.join(root, name), "wb").write(data)
            open(os.path.join(root, os.path.basename(path)[:32] + ".narinfo"), "w").write(
                f"StorePath: {path}\nURL: {name}\nCompression: {compression}\nNarSize: {len(nar)}\n")
        return write

    def test_a_base_this_host_lacks_is_fetched_from_the_cache(self):
        """The assemble job's store holds no base (realising them never worked there: 615 of 621 no-base in run
        49666778804). The base NAR comes from the cache, zstd or xz, and the delta is made against it."""
        for comp in ("zstd", "xz", "none"):
            with self.subTest(comp), tempfile.TemporaryDirectory() as d:
                table, _, n, old_shell = self.deltas_on_a_host_without_the_release(
                    d, base_in_store=False, cache=self.serve(comp))
                self.assertEqual([(e["path"], e["base"]) for e in table["files"]], [(n["shell"], old_shell)])
                self.assertLess(table["files"][0]["file_size"], 2000)

    def test_a_cache_serving_other_bytes_gives_no_base(self):
        with tempfile.TemporaryDirectory() as d:
            table, _, n, _ = self.deltas_on_a_host_without_the_release(
                d, base_in_store=False, cache=self.serve("zstd", nar_bytes=b"not the base"))
            self.assertEqual(table["files"], [])
            self.assertEqual([(s["path"], s["reason"]) for s in table["skipped"]], [(n["shell"], "no-base")])

    def test_without_the_base_anywhere_there_is_no_delta(self):
        with tempfile.TemporaryDirectory() as d:
            table, _, n, _ = self.deltas_on_a_host_without_the_release(d, base_in_store=False)
            self.assertEqual([(s["path"], s["reason"]) for s in table["skipped"]], [(n["shell"], "no-base")])

    def test_a_staged_nar_that_does_not_check_fails_the_step(self):
        # the merged stage is broken: publish would refuse it, so assemble stops here, with the table written
        with tempfile.TemporaryDirectory() as d:
            table, _, n, _ = self.deltas_on_a_host_without_the_release(d, corrupt=True)
            out, err = self.last
            self.assertIsInstance(err, r.StageBroken)
            self.assertEqual(err.exit_code, 3)
            self.assertEqual(table["files"], [])
            self.assertEqual([(s["path"], s["reason"]) for s in table["skipped"]], [(n["shell"], "stage-nar")])
            self.assertIn("no NAR of the new path", table["skipped"][0]["why"])
            self.assertIn("::warning title=deltas::1 new paths have no delta because something failed: stage-nar 1",
                          out)

    def test_a_stage_nar_this_host_cannot_write_is_warned_not_fatal(self):
        saved = r.nar_from_stage

        def full(*a):
            raise r.Refused("zstd -d: No space left on device")
        r.nar_from_stage = full
        try:
            with tempfile.TemporaryDirectory() as d:
                table, _, n, _ = self.deltas_on_a_host_without_the_release(d)
        finally:
            r.nar_from_stage = saved
        out, err = self.last
        self.assertIsNone(err)
        self.assertEqual([(s["path"], s["reason"]) for s in table["skipped"]], [(n["shell"], "local-nar")])
        self.assertIn("something failed: local-nar 1", out)

    def test_a_new_upstream_path_this_store_cannot_get_is_warned_not_fatal(self):
        with tempfile.TemporaryDirectory() as d:
            table, dumped, n, _ = self.deltas_on_a_host_without_the_release(d, upstream_new=True)
            out, err = self.last
            self.assertIsNone(err)
            self.assertIn(n["shell"], dumped)
            self.assertEqual([(s["path"], s["reason"]) for s in table["skipped"]], [(n["shell"], "store-nar")])
            self.assertIn("::warning title=deltas::1 new paths have no delta because something failed: store-nar 1",
                          out)

    def test_main_exits_3_on_a_broken_stage_and_1_on_a_refusal(self):
        saved = r.cmd_check_stage
        try:
            for exc, code in ((r.StageBroken("broken"), 3), (r.Refused("no"), 1)):
                def boom(a, exc=exc):
                    raise exc
                r.cmd_check_stage = boom
                with self.subTest(code=code):
                    self.assertEqual(r.main(["check-stage", "--artifact", "x", "--plan", "y"]), code)
        finally:
            r.cmd_check_stage = saved

    def test_a_delta_still_unreachable_after_its_tries_ships_without_it(self):
        # the fallback for an asset that never answers: publish goes on to the manifest without that delta
        class GH:
            def put_optional_assets(self, release, files, budget):
                return {n: f"https://github.test/o/n/releases/download/{release}/{n}" for n in files}, len(files), None

        a, b = "a" * 52 + ".delta", "b" * 52 + ".delta"
        entries = [{"path": sp(1, "rime-shell"), "name": a}, {"path": sp(2, "rimed"), "name": b}]
        saved = r.http_reachable

        def reachable(url):
            if url.endswith(a):
                raise r.Refused(f"{url}: no answer after 4 tries")
            return 200

        r.http_reachable = reachable
        try:
            with tempfile.TemporaryDirectory() as d:
                os.makedirs(os.path.join(d, "deltas"))
                for n in (a, b):
                    open(os.path.join(d, "deltas", n), "w").write(n)
                out = r.publish_deltas(GH(), "2026.12.15", d, entries)
        finally:
            r.http_reachable = saved
        self.assertEqual([(e["path"], e["file"]) for e in out], [(sp(2, "rimed"), "2026.12.15/" + b)])

    def test_bound_deltas_are_listed_and_validate(self):
        with tempfile.TemporaryDirectory() as d:
            clo, plan, sizes, prev, entry, n = delta_case(d)
            kept = r.bind_deltas(d, clo, prev, sizes)
            self.assertEqual([e["path"] for e in kept], [n["shell"]])
            pub = [dict(kept[0], file="2026.11.02/" + kept[0]["name"])]
            m = r.build_manifest(clo, plan, sizes, release="2026.11.02", previous="2026.11.01", issued=1,
                                 source={"rime_os": SHA_A, "rime_shell": SHA_B, "nixpkgs": SHA_N},
                                 cache_url_hint="https://cache.rimeos.com", cache_keys=[KEY],
                                 previous_manifest=prev, deltas=pub)
            self.assertEqual(r.validate(m), [])
            f = m["delta"]["files"]
            self.assertEqual(len(f), 1)
            self.assertEqual(m["paths"][f[0]["path"]]["path"], n["shell"])
            self.assertEqual(f[0]["file"], "2026.11.02/" + entry["name"])
            self.assertEqual(m["delta"]["paths"], 1)
            self.assertEqual(m["delta"]["delta_size"], entry["file_size"])
            self.assertEqual(m["delta"]["file_size"], 100)

    def test_a_release_that_gives_plain_no_new_path_still_publishes_its_deltas(self):
        # Only another variant changed (a desktop's packages): plain has 0 new paths, so delta_size is 0, and the
        # other variant's delta is still listed. The release of 2026-12-15 was refused at publish for exactly this.
        with tempfile.TemporaryDirectory() as d:
            clo, plan, sizes, prev, entry, n = delta_case(d)
            kept = r.bind_deltas(d, clo, prev, sizes)
            pub = [dict(kept[0], file="2026.11.02/" + kept[0]["name"])]
            m = r.build_manifest(clo, plan, sizes, release="2026.11.02", previous="2026.11.01", issued=1,
                                 source={"rime_os": SHA_A, "rime_shell": SHA_B, "nixpkgs": SHA_N},
                                 cache_url_hint="https://cache.rimeos.com", cache_keys=[KEY],
                                 previous_manifest=prev, deltas=pub)
            m["delta"].update(paths=0, file_size=0, delta_size=0)
            self.assertEqual(len(m["delta"]["files"]), 1)
            self.assertEqual(r.validate(m), [])

    def test_deltas_made_against_an_older_release_are_bound_one_by_one(self):
        """An older run published while this one assembled: edge now offers a newer release than the one the deltas
        were made against. Each delta whose base that release still holds (same path, NAR hash and size) is kept;
        one whose base it rebuilt is dropped. Before, every delta was dropped."""
        with tempfile.TemporaryDirectory() as d:
            clo, plan, sizes, prev, entry, n = delta_case(d)
            newer = dict(prev, release="2026.11.05")
            self.assertEqual([e["path"] for e in r.bind_deltas(d, clo, newer, sizes)], [n["shell"]])
            rebuilt = dict(newer, paths=[dict(e, nar_hash=nh("rebuilt")) if e["path"] == entry["base"] else e
                                         for e in newer["paths"]])
            self.assertEqual(r.bind_deltas(d, clo, rebuilt, sizes), [])
            self.assertEqual(r.bind_deltas(d, clo, None, sizes), [])

    def test_bind_drops_what_does_not_match(self):
        cases = {
            "base differs": lambda prev, e, d, sizes: e.update(base_nar_hash=nh("other")),
            "base not in the previous release": lambda prev, e, d, sizes: e.update(base=sp(21, "rime-shell")),
            "file differs": lambda prev, e, d, sizes: open(os.path.join(d, "deltas", e["name"]), "ab").write(b"x"),
            "sha differs": lambda prev, e, d, sizes: e.update(file_hash=nh("x")),
            "over the ratio": lambda prev, e, d, sizes: sizes.update({e["path"]: 40}),
            "wrong window": lambda prev, e, d, sizes: e.update(window_log=31),
            "not a new path": lambda prev, e, d, sizes: e.update(path=sorted(clo_paths(prev))[0]),
        }
        for name, f in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                clo, plan, sizes, prev, entry, n = delta_case(d)
                t = json.load(open(os.path.join(d, "deltas.json")))
                f(prev, t["files"][0], d, sizes)
                json.dump(t, open(os.path.join(d, "deltas.json"), "w"))
                self.assertEqual(r.bind_deltas(d, clo, prev, sizes), [], name)

    def test_every_delta_rule_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            clo, plan, sizes, prev, entry, n = delta_case(d)
            pub = [dict(entry, file="2026.11.02/" + entry["name"])]
            good = r.build_manifest(clo, plan, sizes, release="2026.11.02", previous="2026.11.01", issued=1,
                                    source={"rime_os": SHA_A, "rime_shell": SHA_B, "nixpkgs": SHA_N},
                                    cache_url_hint="https://cache.rimeos.com", cache_keys=[KEY],
                                    previous_manifest=prev, deltas=pub)
        cases = {
            "path range": lambda f, dd: f.update(path=999),
            "base is the path": lambda f, dd: f.update(base=good["paths"][f["path"]]["path"]),
            "base hash": lambda f, dd: f.update(base_nar_hash="sha256:nothex"),
            "file hash form": lambda f, dd: f.update(file_hash="sha256:" + "0" * 52),
            "size": lambda f, dd: f.update(file_size=0),
            "file escapes": lambda f, dd: f.update(file="../" + entry["name"]),
            "file kind": lambda f, dd: f.update(file="2026.11.02/" + entry["name"][:-6] + ".nar.zst"),
            "window": lambda f, dd: f.update(window_log=26),
            "duplicate": lambda f, dd: dd["files"].append(dict(f)),
            "no delta_size": lambda f, dd: dd.pop("delta_size"),
            "negative delta_size": lambda f, dd: dd.update(delta_size=-1),
            "delta_size is a bool": lambda f, dd: dd.update(delta_size=True),
            "delta_size 0 with new plain paths": lambda f, dd: dd.update(delta_size=0),
        }
        for name, mut in cases.items():
            with self.subTest(name):
                m = copy.deepcopy(good)
                mut(m["delta"]["files"][0], m["delta"])
                self.assertNotEqual(r.validate(m), [], name)

    def test_make_delta_rebuilds_or_refuses(self):
        import random
        rnd = random.Random(7)
        base = bytes(rnd.getrandbits(8) for _ in range(300_000))
        new = base[:100_000] + b"changed" * 100 + base[100_000:]
        with tempfile.TemporaryDirectory() as d:
            b, nw, out = (os.path.join(d, x) for x in ("base.nar", "new.nar", "x.delta"))
            open(b, "wb").write(base)
            open(nw, "wb").write(new)
            h = "sha256-" + base64.b64encode(hashlib.sha256(new).digest()).decode()
            size = r.make_delta(b, nw, h, 27, out)
            self.assertLess(size, len(new) // 20)
            self.assertEqual(r.delta_window_log(len(base), len(new)), 27)
            self.assertEqual(r.delta_window_log(600 << 20, 10), 30)
            with self.assertRaises(r.Refused):
                r.make_delta(b, nw, nh("not the new NAR"), 27, out)



class StageCompression(unittest.TestCase):
    def test_stage_writes_level_19(self):
        """delta.md §8: the Rime cache's NARs are zstd level 19 (not Nix's default 3), compressed in parallel."""
        clo, _, _, x = synthetic()
        calls = []
        real_run = r.run
        r.run = lambda cmd, **kw: calls.append(cmd)
        try:
            with tempfile.TemporaryDirectory() as d:
                for n, v in (("closure.json", clo), ("split.json", {"rime": [x["shell"]], "upstream": [x["glibc"]]})):
                    json.dump(v, open(os.path.join(d, n), "w"))
                a = type("A", (), {"closure": os.path.join(d, "closure.json"), "split": os.path.join(d, "split.json"),
                                   "out": os.path.join(d, "stage")})()
                with self.assertRaises(r.Refused):  # nothing was copied: the narinfo count check refuses
                    r.cmd_stage(a)
        finally:
            r.run = real_run
        copies = [c for c in calls if "copy" in c]
        self.assertEqual(len(copies), 1, calls)
        url = next(c for c in copies[0] if str(c).startswith("file://"))
        self.assertIn("compression=zstd", url)
        self.assertIn("compression-level=19", url)
        self.assertIn("parallel-compression=true", url)

    def stage_url(self, *extra):
        """The file:// URL `rime-nix-release stage ... EXTRA` copies to, through the real command line."""
        clo, _, _, x = synthetic()
        calls = []
        real_run = r.run
        r.run = lambda cmd, **kw: calls.append(cmd)
        try:
            with tempfile.TemporaryDirectory() as d:
                for n, v in (("closure.json", clo), ("split.json", {"rime": [x["shell"]], "upstream": [x["glibc"]]})):
                    json.dump(v, open(os.path.join(d, n), "w"))
                rc = r.main(["stage", "--closure", os.path.join(d, "closure.json"),
                             "--split", os.path.join(d, "split.json"), "--out", os.path.join(d, "stage")] + list(extra))
                self.assertEqual(rc, 1)  # nothing was copied: the narinfo count check refuses
        finally:
            r.run = real_run
        copies = [c for c in calls if "copy" in c]
        self.assertEqual(len(copies), 1, calls)
        return next(c for c in copies[0] if str(c).startswith("file://"))

    def test_the_command_line_stages_at_19_unless_told(self):
        """nix-release.yml passes no level (check_workflow.py refuses --test-stage-level there): 19 it is."""
        url = self.stage_url()
        self.assertIn("compression-level=19", url)
        self.assertIn("parallel-compression=true", url)

    def test_a_test_stage_level(self):
        """VM tests stage at a fast level; every other part of the URL stays the release's."""
        url = self.stage_url("--test-stage-level", "3")
        self.assertIn("compression=zstd", url)
        self.assertIn("compression-level=3&", url)
        self.assertIn("parallel-compression=true", url)
        for bad in ("0", "20", "22"):
            with self.assertRaises(SystemExit):  # argparse: outside 1..19
                r.main(["stage", "--closure", "c", "--split", "s", "--out", "o", "--test-stage-level", bad])
        # check_workflow.py looks for the full name: no shorter spelling reaches the option
        for short in ("--test-stage", "--test"):
            with self.assertRaises(SystemExit):
                r.main(["stage", "--closure", "c", "--split", "s", "--out", "o", short, "3"])

def clo_paths(m):
    return [e["path"] for e in m["paths"]]


class Schema(unittest.TestCase):
    """The JSON Schema files describe what the tool writes."""

    def test_schema_accepts_tool_output(self):
        try:
            import jsonschema
        except ImportError:
            self.skipTest("no jsonschema")
        here = os.path.dirname(_path) if "RIME_NIX_RELEASE_SCHEMAS" not in os.environ else os.environ["RIME_NIX_RELEASE_SCHEMAS"]
        rel = json.load(open(os.path.join(here, "schema", "nix-release.v1.schema.json")))
        chans = json.load(open(os.path.join(here, "schema", "nix-channels.v1.schema.json")))
        prev = manifest()
        jsonschema.validate(manifest(release="2026.11.02", previous="2026.11.01", previous_manifest=prev), rel)
        jsonschema.validate(r.next_channels(None, "R", 1, set_entry={
            "channel": "edge", "digest": "sha256:" + "1" * 64, "release": "2026.11.01", "reason": "x"}), chans)
        with tempfile.TemporaryDirectory() as d:
            clo, plan, sizes, dprev, entry, n = delta_case(d)
            jsonschema.validate(r.build_manifest(
                clo, plan, sizes, release="2026.11.02", previous="2026.11.01", issued=1,
                source={"rime_os": SHA_A, "rime_shell": SHA_B, "nixpkgs": SHA_N},
                cache_url_hint="https://cache.rimeos.com", cache_keys=[KEY], previous_manifest=dprev,
                deltas=[dict(entry, file="2026.11.02/" + entry["name"])]), rel)
        bad = manifest()
        bad["paths"][0]["nar_hash"] = "md5:x"
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(bad, rel)


def write_artifact(root, name, clo, rime, staged):
    """An artifact as `stage` writes it: closure.json, split.json (rime vs the rest) and cache/ with a narinfo and a NAR
    file for each path in `staged`."""
    art = os.path.join(root, name)
    cache = os.path.join(art, "cache", "nar")
    os.makedirs(cache)
    json.dump(clo, open(os.path.join(art, "closure.json"), "w"))
    json.dump({"rime": sorted(rime), "upstream": sorted(p for p in clo["paths"] if p not in rime)},
              open(os.path.join(art, "split.json"), "w"))
    open(os.path.join(art, "cache", "nix-cache-info"), "w").write(r.GH_CACHE_INFO)
    for p in staged:
        i = clo["paths"][p]
        nar = hashlib.sha256(p.encode()).hexdigest()[:52].translate(str.maketrans("abcdef", "ghijkl")) + ".nar.zst"
        open(os.path.join(cache, nar), "w").write("NAR of " + p)
        open(os.path.join(art, "cache", os.path.basename(p)[:32] + ".narinfo"), "w").write(
            f"StorePath: {p}\nURL: nar/{nar}\nCompression: zstd\nNarHash: {r.nar_hash_nix32(i['nar_hash'])}\n"
            f"NarSize: {i['nar_size']}\nReferences: {' '.join(os.path.basename(x) for x in i['references'])}\n")
    return art


def matrix_case():
    """A base stage (rimed, shared by both variants, and a build-time path) and two legs, each with its own toplevel."""
    glibc, rimed, tool, top_a, top_b, glue_a = (sp(i, n) for i, n in enumerate(
        ["glibc-2.42", "rimed", "cargo-vendor", "nixos-system-rime-plain", "nixos-system-rime-plain-gaming",
         "etc-gaming"]))
    entry = lambda p, refs: {"nar_hash": nh(p), "nar_size": 10 + len(p), "references": sorted(refs)}
    boot = lambda top: {"kernel": glibc, "initrd": glibc, "kernel_modules": glibc, "kernel_params": []}
    base = {"schema": 1, "variants": {}, "catalogue_outs": [], "roots": [rimed, tool],
            "paths": {glibc: entry(glibc, []), rimed: entry(rimed, [glibc]), tool: entry(tool, [])}}
    leg_a = {"schema": 1, "variants": {"plain": {"toplevel": top_a, "boot": boot(top_a)}}, "catalogue_outs": [],
             "paths": {glibc: entry(glibc, []), rimed: entry(rimed, [glibc]), top_a: entry(top_a, [rimed, glibc])}}
    leg_b = {"schema": 1, "variants": {"plain-gaming": {"toplevel": top_b, "boot": boot(top_b)}},
             "catalogue_outs": [],
             "paths": {glibc: entry(glibc, []), rimed: entry(rimed, [glibc]), glue_a: entry(glue_a, []),
                       top_b: entry(top_b, [rimed, glue_a, glibc])}}
    plan = {"variants": {"plain": {"toplevel": top_a, "publishable": True},
                         "plain-gaming": {"toplevel": top_b, "publishable": True}}, "catalogue": [],
            "floors": floors_for("plain", "plain-gaming")}
    return base, leg_a, leg_b, plan, dict(glibc=glibc, rimed=rimed, tool=tool, top_a=top_a, top_b=top_b, glue=glue_a)


class Matrix(unittest.TestCase):
    """nix-release.yml's matrix: shared builds, legs that skip what the base staged, merge, and the variant set."""

    DRY = ("these 3 derivations will be built:\n  {a}\n  {b}\n  {c}\n"
           "these 2 paths will be fetched (1.0 MiB download, 2.0 MiB unpacked):\n  /nix/store/" + "x" * 32 + "-up\n"
           "  /nix/store/" + "y" * 32 + "-up2\n")

    def test_the_dry_run_list_is_read_and_counted(self):
        a, b, c = (sp(i, f"d{i}.drv") for i in range(3))
        self.assertEqual(r.will_be_built(self.DRY.format(a=a, b=b, c=c)), [a, b, c])
        self.assertEqual(r.will_be_built("this derivation will be built:\n  " + a + "\n"), [a])
        self.assertEqual(r.will_be_built("these 2 paths will be fetched (1 MiB):\n  /nix/store/x\n"), [])
        with self.assertRaisesRegex(r.Refused, "names 2 derivations to build where it counted 3"):
            r.will_be_built("these 3 derivations will be built:\n  " + a + "\n  " + b + "\n")

    def test_shared_builds_are_those_two_variants_need(self):
        rimed, glue_a, glue_b, top_a, top_b, upstream_only, src = (sp(i, n + ".drv") for i, n in enumerate(
            ["rimed", "glue-a", "glue-b", "top-a", "top-b", "gcc", "vendor-installer"]))
        reqs = {top_a: [top_a, rimed, glue_a, upstream_only, src], top_b: [top_b, rimed, glue_b, upstream_only, src]}

        def fake(cmd, **kw):
            if cmd[-2:] != ["--requisites", cmd[-1]] and "derivation" in cmd:
                # a fixed-output download (`hash`) and input-addressed builds (`path`), keyed by base name
                shown = {os.path.basename(x): {"outputs": {"out": {"hash": "abc"} if x == src else {"path": "/p"}}}
                         for x in cmd[cmd.index("show") + 1:]}
                return subprocess.CompletedProcess(cmd, 0, json.dumps(shown).encode(), b"")
            return subprocess.CompletedProcess(cmd, 0, "\n".join(reqs[cmd[-1]]).encode(), b"")
        real = r.run
        r.run = fake
        try:
            with tempfile.TemporaryDirectory() as d:
                json.dump({"plain": top_a, "plain-gaming": top_b}, open(os.path.join(d, "drvs.json"), "w"))
                # upstream_only is in both but substitutable: the dry run does not list it. src is a download both
                # need that no cache serves: the legs fetch it themselves.
                open(os.path.join(d, "dry.txt"), "w").write(
                    "these 6 derivations will be built:\n" + "".join(f"  {x}\n" for x in
                                                                    (rimed, glue_a, glue_b, top_a, top_b, src)))
                a = type("A", (), {"drvs": os.path.join(d, "drvs.json"), "dry_run": os.path.join(d, "dry.txt"),
                                   "out": os.path.join(d, "shared.txt")})()
                r.cmd_shared(a)
                self.assertEqual(open(a.out).read(), rimed + "^*\n")
                # A derivation the dry run would build that no variant needs is refused.
                open(a.dry_run, "w").write("this derivation will be built:\n  " + sp(9, "stray.drv") + "\n")
                with self.assertRaisesRegex(r.Refused, "no variant needs"):
                    r.cmd_shared(a)
        finally:
            r.run = real

    def test_the_base_closure_refuses_a_path_that_may_not_be_redistributed(self):
        vendor, rimed = sp(1, "vendor-installer"), sp(2, "rimed")
        info = {p: {"nar_hash": nh(p), "nar_size": 1, "references": []} for p in (vendor, rimed)}
        saved = r.nix_path_info
        r.nix_path_info = lambda roots, recursive=False, **kw: info
        try:
            with tempfile.TemporaryDirectory() as d:
                json.dump({"variants": {}, "catalogue": [], "non_redistributable": [vendor]},
                          open(os.path.join(d, "plan.json"), "w"))
                a = type("A", (), {"variant": [], "catalogue_out": [], "root": [vendor, rimed],
                                   "plan": os.path.join(d, "plan.json"), "out": os.path.join(d, "c.json")})()
                with self.assertRaisesRegex(r.Refused, "may not be redistributed"):
                    r.cmd_closure(a)
                a.root = [rimed]
                info.pop(vendor)
                r.cmd_closure(a)
                self.assertEqual(sorted(json.load(open(a.out))["paths"]), [rimed])
        finally:
            r.nix_path_info = saved

    def test_a_roots_file_line_that_is_not_a_store_path_is_refused(self):
        # nix-release run 49304964566: the cache gate's status line on the stdout captured from `nix build
        # --print-out-paths` reached `closure` as a root, and Nix failed on it as a relative path.
        rimed = sp(2, "rimed")
        info = {rimed: {"nar_hash": nh(rimed), "nar_size": 1, "references": []}}
        saved = r.nix_path_info
        r.nix_path_info = lambda roots, recursive=False, **kw: info
        try:
            with tempfile.TemporaryDirectory() as d:
                f = os.path.join(d, "shared-outs.txt")
                a = type("A", (), {"variant": [], "catalogue_out": [], "root": [], "roots_file": [f], "plan": None,
                                   "out": os.path.join(d, "c.json")})()
                for bad in ("cache_gate: answering, 5185 narinfos indexed (bd4d15ae8b67)", "", rimed + "/bin/rimed"):
                    open(f, "w").write(rimed + "\n" + bad + "\n")
                    with self.assertRaisesRegex(r.Refused, "line 2 is not a store path"):
                        r.cmd_closure(a)
                open(f, "w").write(rimed + "\n")
                r.cmd_closure(a)
                self.assertEqual(json.load(open(a.out))["roots"], [rimed])
                open(f, "w").write("")  # no shared builds: no roots, nothing refused
                a.root = [rimed]
                r.cmd_closure(a)
        finally:
            r.nix_path_info = saved

    def test_a_release_without_every_variant_is_refused(self):
        base, leg_a, leg_b, plan, n = matrix_case()
        clo = {"variants": {**leg_a["variants"], **leg_b["variants"]}}
        self.assertEqual(r.refuse_incomplete(clo, plan), ["plain", "plain-gaming"])
        with self.assertRaisesRegex(r.Refused, "holds 1 of the plan's 2 variants; missing plain-gaming"):
            r.refuse_incomplete({"variants": leg_a["variants"]}, plan)
        with self.assertRaisesRegex(r.Refused, "not in the plan plain-kde"):
            r.refuse_incomplete({"variants": dict(clo["variants"], **{"plain-kde": {"toplevel": n["top_a"]}})}, plan)
        with self.assertRaisesRegex(r.Refused, "the plan names no variants"):
            r.refuse_incomplete({"variants": {}}, {"variants": {}})
        swapped = copy.deepcopy(plan)
        swapped["variants"]["plain"]["toplevel"] = n["top_b"]
        with self.assertRaisesRegex(r.Refused, "variant plain: the plan's toplevel"):
            r.refuse_incomplete(clo, swapped)

    def test_publish_refuses_a_missing_variant_before_anything_is_uploaded(self):
        import types

        class Reg:
            def __init__(self, *a, **k):
                pass

            def tag_state(self, tag):
                return None

        _, leg_a, _, plan, _ = matrix_case()
        uploads = []
        saved = (r.Registry, r.fill, r.gh_fill)
        r.Registry, r.fill, r.gh_fill = Reg, (lambda *a, **k: uploads.append(a)), (lambda *a, **k: uploads.append(a))
        try:
            with tempfile.TemporaryDirectory() as t:
                art = write_artifact(t, "artifact", leg_a, set(leg_a["paths"]), [])
                json.dump(plan, open(os.path.join(t, "plan.json"), "w"))
                a = types.SimpleNamespace(
                    rime_os=SHA_A, rime_shell=SHA_B, nixpkgs=SHA_N, repo="localhost:5000/rime", plain_http=True,
                    cosign="cosign", out=os.path.join(t, "out"), plan=os.path.join(t, "plan.json"),
                    allow_test_variants=False, artifact=art, cache_pubkey=[KEY], signer=None, fulcio_root=None,
                    issuer=None, channel="edge", bootc_release_id=None, bootc_revision=None, bootc_shell=None,
                    release="2026.11.01", next_release_id=None, today=None, backend="s3", cache="s3://rime-test",
                    secret_key_file=None, upstream=None, upstream_key=[], public=None)
                with self.assertRaisesRegex(r.Refused, "holds 1 of the plan's 2 variants; missing plain-gaming"):
                    r.cmd_publish(a)
        finally:
            r.Registry, r.fill, r.gh_fill = saved
        self.assertEqual(uploads, [], "the publish uploaded before it refused")

    def stage_three(self, t, base=None, leg_a=None, leg_b=None):
        b0, a0, g0, plan, n = matrix_case()
        base, leg_a, leg_b = base or b0, leg_a or a0, leg_b or g0
        rime_base = {n["rimed"], n["tool"]}
        arts = [write_artifact(t, "base", base, rime_base, rime_base),
                write_artifact(t, "leg-plain", leg_a, {n["rimed"], n["top_a"]}, [n["top_a"]]),
                write_artifact(t, "leg-gaming", leg_b, {n["rimed"], n["top_b"], n["glue"]}, [n["top_b"], n["glue"]])]
        return arts, plan, n

    def merge(self, t, arts):
        a = type("A", (), {"out": os.path.join(t, "merged"), "artifact": arts})()
        r.cmd_merge(a)
        return a.out

    def test_merge_makes_the_one_artifact_publish_takes(self):
        with tempfile.TemporaryDirectory() as t:
            arts, plan, n = self.stage_three(t)
            out = self.merge(t, arts)
            names, clo, split, staged = r.check_stage(out, plan)
            self.assertEqual(names, ["plain", "plain-gaming"])
            # rimed came from the base stage once; the build-time path the base also staged is not published.
            self.assertEqual(sorted(staged), sorted([n["rimed"], n["top_a"], n["top_b"], n["glue"]]))
            self.assertNotIn(n["tool"], clo["paths"])
            self.assertEqual(split["upstream"], [n["glibc"]])
            self.assertNotIn("roots", clo)
            nar = r.parse_narinfo(staged[n["rimed"]][0])["URL"]
            self.assertEqual(open(os.path.join(out, "cache", nar)).read(), "NAR of " + n["rimed"])
            # A leg alone is not a publishable stage: it names rimed and does not hold it.
            with self.assertRaisesRegex(r.Refused, "the stage lacks 1 Rime paths"):
                r.check_stage(arts[1], {"variants": {"plain": plan["variants"]["plain"]}, "catalogue": []})
            # The same whole stage with floors its systems outgrew stops the release here.
            for v in plan["floors"]["variants"].values():
                v["partition_gb"] = 2
            with self.assertRaisesRegex(r.Refused, "plain needs a partition of 2.00 GB, published 2 GB"):
                r.check_stage(out, plan)

    def test_a_packed_leg_merges_to_what_two_single_legs_do(self):
        """A leg that builds a twin pair (legs.nix) writes one closure.json and one stage for both variants. Merged with
        the base, it is the same artifact, byte for byte, as the two variants' legs one by one."""
        with tempfile.TemporaryDirectory() as t:
            single, packed = os.path.join(t, "single"), os.path.join(t, "packed")
            os.makedirs(single)
            os.makedirs(packed)
            arts, plan, n = self.stage_three(single)
            base, leg_a, leg_b, _, _ = matrix_case()
            pair = {"schema": 1, "variants": {**leg_a["variants"], **leg_b["variants"]}, "catalogue_outs": [],
                    "paths": {**leg_a["paths"], **leg_b["paths"]}}
            rime_base = {n["rimed"], n["tool"]}
            both = [write_artifact(packed, "base", base, rime_base, rime_base),
                    write_artifact(packed, "leg-plain", pair, {n["rimed"], n["top_a"], n["top_b"], n["glue"]},
                                   [n["top_a"], n["top_b"], n["glue"]])]
            outs = [self.merge(single, arts), self.merge(packed, both)]
            self.assertEqual(*(r.check_stage(o, plan)[:3] for o in outs))

            def files(o):
                return {os.path.relpath(os.path.join(d, f), o): open(os.path.join(d, f), "rb").read()
                        for d, _, fs in os.walk(o) for f in fs}
            self.assertEqual(files(outs[0]), files(outs[1]))

    def test_merge_refuses_two_builds_of_one_path(self):
        b0, a0, g0, plan, n = matrix_case()
        g0["paths"][n["rimed"]]["nar_hash"] = nh("rebuilt")
        with tempfile.TemporaryDirectory() as t:
            arts, _, _ = self.stage_three(t, leg_b=g0)
            with self.assertRaisesRegex(r.Refused, "hold two different builds"):
                self.merge(t, arts)

    def point_at(self, art, path, nar, data=None):
        """Make `path`'s narinfo in stage `art` name nar/<nar>; write `data` there unless None (leave what is there)."""
        f = os.path.join(art, "cache", os.path.basename(path)[:32] + ".narinfo")
        text = open(f).read()
        old = r.parse_narinfo(text)["URL"]
        open(f, "w").write(text.replace("URL: " + old, "URL: nar/" + nar))
        if data is not None:
            open(os.path.join(art, "cache", "nar", nar), "w").write(data)
        return old

    def test_merge_takes_one_nar_that_two_paths_of_one_stage_share(self):
        # run 49315656345: two paths with the same content, so one content-addressed NAR, in the base job's stage
        with tempfile.TemporaryDirectory() as t:
            arts, plan, n = self.stage_three(t)
            shared = self.point_at(arts[2], n["top_b"], "0" * 52 + ".nar.zst", "the same bytes")
            os.remove(os.path.join(arts[2], "cache", shared))
            self.point_at(arts[2], n["glue"], "0" * 52 + ".nar.zst")
            out = self.merge(t, arts)
            _, _, _, staged = r.check_stage(out, plan)
            for p in (n["top_b"], n["glue"]):
                self.assertEqual(r.parse_narinfo(staged[p][0])["URL"], "nar/" + "0" * 52 + ".nar.zst")
            self.assertEqual(open(os.path.join(out, "cache", "nar", "0" * 52 + ".nar.zst")).read(), "the same bytes")

    def test_merge_takes_one_nar_that_two_stages_both_hold(self):
        with tempfile.TemporaryDirectory() as t:
            arts, plan, n = self.stage_three(t)
            self.point_at(arts[1], n["top_a"], "1" * 52 + ".nar.zst", "the same bytes")
            self.point_at(arts[2], n["top_b"], "1" * 52 + ".nar.zst", "the same bytes")
            out = self.merge(t, arts)
            r.check_stage(out, plan)
            self.assertEqual(open(os.path.join(out, "cache", "nar", "1" * 52 + ".nar.zst")).read(), "the same bytes")

    def test_merge_refuses_one_nar_name_with_two_contents(self):
        with tempfile.TemporaryDirectory() as t:
            arts, _, n = self.stage_three(t)
            self.point_at(arts[1], n["top_a"], "2" * 52 + ".nar.zst", "these bytes")
            self.point_at(arts[2], n["top_b"], "2" * 52 + ".nar.zst", "other bytes")
            with self.assertRaisesRegex(r.Refused, "stage different bytes under one NAR name") as e:
                self.merge(t, arts)
            self.assertIn("leg-plain", str(e.exception))  # both stages are named
            self.assertIn("leg-gaming", str(e.exception))
        with tempfile.TemporaryDirectory() as t:
            # the same bytes, but not the ones the second narinfo's FileHash names
            arts, _, n = self.stage_three(t)
            self.point_at(arts[1], n["top_a"], "3" * 52 + ".nar.zst", "these bytes")
            self.point_at(arts[2], n["top_b"], "3" * 52 + ".nar.zst", "these bytes")
            f = os.path.join(arts[2], "cache", os.path.basename(n["top_b"])[:32] + ".narinfo")
            open(f, "a").write("FileHash: sha256:" + "4" * 52 + "\nFileSize: 11\n")
            with self.assertRaisesRegex(r.Refused, "stage different bytes under one NAR name"):
                self.merge(t, arts)

    def test_merge_refuses_a_narinfo_url_outside_the_stage(self):
        with tempfile.TemporaryDirectory() as t:
            arts, _, n = self.stage_three(t)
            open(os.path.join(t, "escaped.txt"), "w").write("outside")
            f = os.path.join(arts[1], "cache", os.path.basename(n["top_a"])[:32] + ".narinfo")
            text = open(f).read()
            open(f, "w").write(text.replace("URL: " + r.parse_narinfo(text)["URL"], "URL: ../../../escaped.txt"))
            with self.assertRaisesRegex(r.Refused, "leg-plain stage .*URL '../../../escaped.txt' is not a staged NAR"):
                self.merge(t, arts)
            self.assertFalse(os.path.exists(os.path.join(t, "merged")), "merge wrote before it refused")

    def test_merge_refuses_a_malformed_narinfo(self):
        with tempfile.TemporaryDirectory() as t:
            arts, _, n = self.stage_three(t)
            f = os.path.join(arts[2], "cache", os.path.basename(n["glue"])[:32] + ".narinfo")
            open(f, "a").write("no separator on this line\n")
            with self.assertRaisesRegex(r.Refused, "leg-gaming stage .*malformed narinfo line"):
                self.merge(t, arts)

    def test_deltas_take_a_new_nar_from_the_stage(self):
        nar = b"nix-archive-1 the new path's NAR" * 50
        with tempfile.TemporaryDirectory() as t:
            os.makedirs(os.path.join(t, "cache", "nar"))
            z = os.path.join(t, "cache", "nar", "5" * 52 + ".nar.zst")
            subprocess.run(["zstd", "-q", "-19", "-o", z], input=nar, check=True)
            ni = {"URL": "nar/" + "5" * 52 + ".nar.zst", "Compression": "zstd"}
            want = "sha256-" + base64.b64encode(hashlib.sha256(nar).digest()).decode()
            dest = os.path.join(t, "new.nar")
            r.nar_from_stage(t, ni, dest, want, len(nar))
            self.assertEqual(open(dest, "rb").read(), nar)
            with self.assertRaisesRegex(r.Refused, "not the NAR closure.json names"):
                r.nar_from_stage(t, ni, dest, "sha256-" + base64.b64encode(hashlib.sha256(b"x").digest()).decode(),
                                 len(nar))
            with self.assertRaisesRegex(r.Refused, "not the NAR closure.json names"):
                r.nar_from_stage(t, ni, dest, want, len(nar) + 1)
            with self.assertRaisesRegex(r.StageNarBroken, "Compression 'xz'"):
                r.nar_from_stage(t, dict(ni, Compression="xz"), dest, want, len(nar))
            with self.assertRaisesRegex(r.StageNarBroken, "not in the stage"):
                r.nar_from_stage(t, dict(ni, URL="nar/" + "6" * 52 + ".nar.zst"), dest, want, len(nar))

    def test_a_stage_nar_is_broken_only_when_the_stage_is_at_fault(self):
        nar = b"nix-archive-1 the new path's NAR" * 50
        with tempfile.TemporaryDirectory() as t:
            os.makedirs(os.path.join(t, "cache", "nar"))
            z = os.path.join(t, "cache", "nar", "5" * 52 + ".nar.zst")
            subprocess.run(["zstd", "-q", "-19", "-o", z], input=nar, check=True)
            ni = {"URL": "nar/" + "5" * 52 + ".nar.zst", "Compression": "zstd"}
            want = "sha256-" + base64.b64encode(hashlib.sha256(nar).digest()).decode()
            for wrong in (lambda: r.nar_from_stage(t, ni, os.path.join(t, "a"), want, len(nar) + 1),
                          lambda: r.nar_from_stage(t, ni, os.path.join(t, "b"), "sha256-" + "A" * 43 + "=", len(nar))):
                self.assertRaises(r.StageNarBroken, wrong)
            # this host cannot write the NAR (ENOSPC): zstd fails, the source is fine, the stage is not blamed
            if os.path.exists("/dev/full"):
                with self.assertRaises(r.Refused) as cm:
                    r.nar_from_stage(t, ni, "/dev/full", want, len(nar))
                self.assertNotIsInstance(cm.exception, r.StageNarBroken)
            # a source that is not valid zstd is the stage's fault
            open(z, "wb").write(b"not zstd at all")
            self.assertRaises(r.StageNarBroken, lambda: r.nar_from_stage(t, ni, os.path.join(t, "c"), want, len(nar)))

    def test_merge_refuses_a_variant_twice_and_a_path_nobody_staged(self):
        with tempfile.TemporaryDirectory() as t:
            arts, _, _ = self.stage_three(t)
            with self.assertRaisesRegex(r.Refused, "variant plain is in two artifacts"):
                self.merge(t, arts + [arts[1]])
        with tempfile.TemporaryDirectory() as t:
            arts, _, _ = self.stage_three(t)
            # without the base stage, nothing holds rimed
            with self.assertRaisesRegex(r.Refused, "1 Rime-built paths are staged by no artifact"):
                self.merge(t, arts[1:])

    def test_a_leg_skips_what_the_base_staged_and_only_that(self):
        b0, a0, _, _, n = matrix_case()
        with tempfile.TemporaryDirectory() as t:
            base = write_artifact(t, "base", b0, {n["rimed"], n["tool"]}, [n["rimed"], n["tool"]])
            split = {"rime": [n["rimed"], n["top_a"]], "upstream": [n["glibc"]]}
            self.assertEqual(r.skipped_as_staged(a0, split, base), [n["rimed"]])
            other = copy.deepcopy(a0)
            other["paths"][n["rimed"]]["nar_hash"] = nh("rebuilt")
            with self.assertRaisesRegex(r.Refused, "one path, two builds"):
                r.skipped_as_staged(other, split, base)

    def test_a_leg_substitutes_from_a_signed_copy_and_the_stage_is_untouched(self):
        b0, _, _, _, n = matrix_case()
        calls = []
        pub = "rime-leg-1:" + base64.b64encode(b"p" * 32).decode()

        def fake(cmd, **kw):
            calls.append(cmd)
            out = b"rime-leg-1:secret" if "generate-secret" in cmd else (pub.encode() if "convert-secret-to-public"
                                                                          in cmd else b"")
            return subprocess.CompletedProcess(cmd, 0, out, b"")
        real = r.run
        r.run = fake
        try:
            with tempfile.TemporaryDirectory() as t:
                base = write_artifact(t, "base", b0, {n["rimed"], n["tool"]}, [n["rimed"], n["tool"]])
                before = {f: open(os.path.join(base, "cache", f)).read() for f in os.listdir(os.path.join(base, "cache"))
                          if f.endswith(".narinfo")}
                a = type("A", (), {"artifact": base, "out": os.path.join(t, "sub"), "key_name": "rime-leg-1",
                                   "pubkey": os.path.join(t, "pub")})()
                r.cmd_substituter(a)
                self.assertEqual(open(a.pubkey).read(), pub + "\n")
                self.assertTrue(os.path.islink(os.path.join(a.out, "nar")))
                self.assertEqual(sorted(f for f in os.listdir(a.out) if f.endswith(".narinfo")), sorted(before))
                after = {f: open(os.path.join(base, "cache", f)).read() for f in before}
                self.assertEqual(after, before)
        finally:
            r.run = real
        sign = [c for c in calls if "sign" in c]
        verify = [c for c in calls if "verify" in c]
        self.assertEqual(len(sign), 1)
        self.assertTrue(any(str(x).endswith("/sub") for x in sign[0]), sign)
        self.assertEqual(len(verify), 1)
        self.assertIn(pub, verify[0])


class RegistryFake(unittest.TestCase):
    """A registry, cosign and pack faked in memory, with a two-variant plan: the base of PublishResume and
    NothingToRelease (no tests of its own)."""

    TAG = f"nix-{SHA_A}-{SHA_B}"

    def setUp(self):
        import types
        self.top_a, self.top_b = sp(1, "nixos-system-rime-plain"), sp(2, "nixos-system-rime-plain-gaming")
        self.plan = {"variants": {"plain": {"toplevel": self.top_a, "publishable": True},
                                  "plain-gaming": {"toplevel": self.top_b, "publishable": True}}, "catalogue": []}
        self.objects = {}   # ref -> (digest, bytes)
        self.signed = set()  # digests with a signature
        self.notes = {}     # digest -> the OCI object's annotations
        self.pushed = []
        test = self

        class Reg:
            def __init__(self, *a, **k):
                pass

            def tag_state(self, tag):
                return test.objects[tag][0] if tag in test.objects else None

            def push(self, d, tag):
                test.pushed.append(tag)
                test.objects[tag] = test.packed[d]
                return test.packed[d][0]

            def sign(self, digest, test_signing=False):
                test.signed.add(digest)

        def verify_object(reg, ref, media, fulcio_root, signers, issuer, work):
            o = test.objects.get(ref) or next((v for v in test.objects.values() if v[0] == ref), None)
            if o is None or o[0] not in test.signed:
                raise r.Refused(f"cosign: no signature for {ref}")
            return o[0], o[1], "signer", test.notes.get(o[0], {})

        self.packed = {}

        def pack(payload, media, out, annotations):
            d = "sha256:" + hashlib.sha256(payload).hexdigest()
            self.packed[out] = (d, payload)
            self.notes[d] = dict(annotations)
            return d
        self.saved = (r.Registry, r.verify_object, r.pack)
        r.Registry, r.verify_object, r.pack = Reg, verify_object, pack
        self.tmp = tempfile.TemporaryDirectory()
        json.dump(self.plan, open(os.path.join(self.tmp.name, "plan.json"), "w"))
        self.a = types.SimpleNamespace(
            rime_os=SHA_A, rime_shell=SHA_B, nixpkgs=SHA_N, repo="localhost:5000/rime", plain_http=True,
            cosign="cosign", out=os.path.join(self.tmp.name, "out"), plan=os.path.join(self.tmp.name, "plan.json"),
            signer=None, fulcio_root=None, issuer=None, channel="edge", percent=100, test_signing=True)

    def tearDown(self):
        r.Registry, r.verify_object, r.pack = self.saved
        self.tmp.cleanup()

    def put(self, ref, obj, signed=True, notes=None):
        data = r.canonical(obj)
        d = "sha256:" + hashlib.sha256(data).hexdigest()
        self.objects[ref] = (d, data)
        if notes is not None:
            self.notes[d] = notes
        if signed:
            self.signed.add(d)
        return d

    def manifest(self, release, variants):
        tops = {"plain": self.top_a, "plain-gaming": self.top_b}
        names = sorted(variants)
        return {"release": release, "source": {"rime_os": SHA_A, "rime_shell": SHA_B, "nixpkgs": SHA_N},
                "paths": [{"path": tops[n]} for n in names],
                "variants": {n: {"toplevel": i} for i, n in enumerate(names)}}

    def channels(self, release_digest, release):
        return self.put(r.CHANNELS_TAG, r.next_channels(None, self.a.repo, time.time(), set_entry={
            "channel": "edge", "digest": release_digest, "release": release}))

    def state(self):
        return json.load(open(os.path.join(self.a.out, "published.json")))



class PublishResume(RegistryFake):
    """A re-run of a publish that stopped after pushing the manifest tag: it never reports a manifest that does not
    verify as released, and offers one that does only when it carries every variant of the plan."""

    TAG = f"nix-{SHA_A}-{SHA_B}"

    def test_a_manifest_pushed_but_never_signed_is_refused(self):
        older = self.put("sha-old", self.manifest("2026.12.13", ["plain", "plain-gaming"]))
        self.channels(older, "2026.12.13")
        self.put(self.TAG, self.manifest("2026.12.14", ["plain", "plain-gaming"]), signed=False)
        with self.assertRaisesRegex(r.Refused, "exists but does not verify"):
            r.cmd_publish(self.a)
        self.assertEqual(self.pushed, [])

    def test_a_signed_manifest_the_channel_does_not_offer_yet_is_offered(self):
        older = self.put("sha-old", self.manifest("2026.12.13", ["plain", "plain-gaming"]))
        self.channels(older, "2026.12.13")
        d = self.put(self.TAG, self.manifest("2026.12.14", ["plain", "plain-gaming"]))
        self.assertEqual(r.cmd_publish(self.a), 0)
        # pushed under the pending tag, signed, then the live tag moved to the signed digest
        self.assertEqual(self.pushed, [r.PENDING_PREFIX + r.CHANNELS_TAG, r.CHANNELS_TAG])
        self.assertIn(self.objects[r.CHANNELS_TAG][0], self.signed)
        doc = json.loads(self.objects[r.CHANNELS_TAG][1])
        self.assertEqual([(e["channel"], e["digest"], e["release"]) for e in doc["channels"]],
                         [("edge", d, "2026.12.14")])
        st = self.state()
        self.assertEqual((st["state"], st.get("resumed"), st["release"]), ("published", True, "2026.12.14"))
        # Run again: the channel offers it now, so nothing more happens.
        self.pushed.clear()
        self.assertEqual(r.cmd_publish(self.a), 0)
        self.assertEqual((self.pushed, self.state()["state"]), ([], "exists"))

    def test_a_signed_manifest_without_every_variant_is_not_offered(self):
        older = self.put("sha-old", self.manifest("2026.12.13", ["plain"]))
        self.channels(older, "2026.12.13")
        self.put(self.TAG, self.manifest("2026.12.14", ["plain"]))
        with self.assertRaisesRegex(r.Refused, "holds 1 of the plan's 2 variants; missing plain-gaming"):
            r.cmd_publish(self.a)
        self.assertEqual(self.pushed, [])

    def test_a_signed_manifest_of_other_toplevels_is_not_offered(self):
        older = self.put("sha-old", self.manifest("2026.12.13", ["plain", "plain-gaming"]))
        self.channels(older, "2026.12.13")
        m = self.manifest("2026.12.14", ["plain", "plain-gaming"])
        m["paths"][1]["path"] = sp(3, "nixos-system-rime-plain-gaming")
        self.put(self.TAG, m)
        with self.assertRaisesRegex(r.Refused, "variant plain-gaming: the plan's toplevel"):
            r.cmd_publish(self.a)
        self.assertEqual(self.pushed, [])

    def moved_mid_publish(self, move):
        """cmd_publish with `move` run right after publish's first read of the channel document: another writer
        (a newer run's publish, a promote, a refresh) changes it while this run fills the cache."""
        orig, calls = r.live_channels, []

        def live(reg, a, signers):
            got = orig(reg, a, signers)
            if not calls:
                calls.append(1)
                move()
            return got
        r.live_channels = live
        try:
            return r.cmd_publish(self.a)
        finally:
            r.live_channels = orig

    def test_an_older_run_never_offers_after_a_newer_one_moved_the_channel(self):
        """The ordering guard: this run read edge = 2026.12.13 when it started; a newer run published 2026.12.15 on
        edge meanwhile. Offering this run's 2026.12.14 now would move edge back: refused, nothing pushed."""
        older = self.put("sha-old", self.manifest("2026.12.13", ["plain", "plain-gaming"]))
        self.channels(older, "2026.12.13")
        self.put(self.TAG, self.manifest("2026.12.14", ["plain", "plain-gaming"]))
        newer = {}

        def newer_run_publishes():
            newer["digest"] = self.put("sha-newer", self.manifest("2026.12.15", ["plain", "plain-gaming"]))
            newer["doc"] = self.channels(newer["digest"], "2026.12.15")
        with self.assertRaisesRegex(r.Refused, r"edge offered 2026\.12\.13 .* and offers 2026\.12\.15 .* now"):
            self.moved_mid_publish(newer_run_publishes)
        self.assertEqual(self.pushed, [])
        self.assertEqual(self.objects[r.CHANNELS_TAG][0], newer["doc"])

    def test_an_offer_does_not_lift_a_halt_set_while_it_published(self):
        """A promote halted edge (same release) while this run published: offering now would write halt: false."""
        older = self.put("sha-old", self.manifest("2026.12.13", ["plain", "plain-gaming"]))
        self.channels(older, "2026.12.13")
        self.put(self.TAG, self.manifest("2026.12.14", ["plain", "plain-gaming"]))

        def halt_edge():
            cur = json.loads(self.objects[r.CHANNELS_TAG][1])
            self.put(r.CHANNELS_TAG, r.next_channels(cur, self.a.repo, time.time(), set_entry={
                "channel": "edge", "digest": older, "release": "2026.12.13", "halt": True, "reason": "broken"}))
        with self.assertRaisesRegex(r.Refused, "halted"):
            self.moved_mid_publish(halt_edge)
        self.assertEqual(self.pushed, [])

    def test_an_offer_is_refused_over_an_older_live_document(self):
        """The live document went BACK to an older serial (an old signed document pushed again) with edge unchanged:
        writing serial + 1 of it would reuse a serial clients already saw. Refused, nothing pushed."""
        older = self.put("sha-old", self.manifest("2026.12.13", ["plain", "plain-gaming"]))
        self.channels(older, "2026.12.13")
        self.put(self.TAG, self.manifest("2026.12.14", ["plain", "plain-gaming"]))
        start = json.loads(self.objects[r.CHANNELS_TAG][1])

        def replay():
            self.put(r.CHANNELS_TAG, dict(start, serial=start["serial"] - 1))
        with self.assertRaisesRegex(r.Refused, "older than serial"):
            self.moved_mid_publish(replay)
        self.assertEqual(self.pushed, [])

    def test_an_offer_carries_forward_what_another_writer_changed_on_another_channel(self):
        """A promote of beta while this run published: the new document is the LIVE one's serial + 1 and keeps
        beta; edge, which nobody moved, gets this release."""
        older = self.put("sha-old", self.manifest("2026.12.13", ["plain", "plain-gaming"]))
        self.channels(older, "2026.12.13")
        d = self.put(self.TAG, self.manifest("2026.12.14", ["plain", "plain-gaming"]))
        live = {}

        def promote_beta():
            cur = json.loads(self.objects[r.CHANNELS_TAG][1])
            doc = r.next_channels(cur, self.a.repo, time.time(), set_entry={
                "channel": "beta", "digest": older, "release": "2026.12.13"})
            live["serial"] = doc["serial"]
            self.put(r.CHANNELS_TAG, doc)
        self.assertEqual(self.moved_mid_publish(promote_beta), 0)
        doc = json.loads(self.objects[r.CHANNELS_TAG][1])
        self.assertEqual(doc["serial"], live["serial"] + 1)
        self.assertEqual(sorted((e["channel"], e["digest"]) for e in doc["channels"]), [("beta", older), ("edge", d)])

    def test_a_halted_channel_is_not_lifted_by_a_re_run(self):
        older = self.put("sha-old", self.manifest("2026.12.13", ["plain", "plain-gaming"]))
        doc = r.next_channels(None, self.a.repo, time.time(), set_entry={
            "channel": "edge", "digest": older, "release": "2026.12.13", "halt": True, "reason": "bad"})
        self.put(r.CHANNELS_TAG, doc)
        self.put(self.TAG, self.manifest("2026.12.14", ["plain", "plain-gaming"]))
        with self.assertRaisesRegex(r.Refused, "edge is halted"):
            r.cmd_publish(self.a)
        self.assertEqual(self.pushed, [])

    def test_the_live_tag_never_names_an_unsigned_object(self):
        """push_signed: a signing failure leaves the live tag where it was."""
        test = self

        class Fail(Exception):
            pass

        class Reg:
            def push(self, d, tag):
                test.pushed.append(tag)
                return "sha256:" + "1" * 64

            def sign(self, digest, test_signing=None):
                raise Fail()
        with self.assertRaises(Fail):
            r.push_signed(Reg(), "dir", r.CHANNELS_TAG, "sha256:" + "1" * 64, None)
        self.assertEqual(self.pushed, [r.PENDING_PREFIX + r.CHANNELS_TAG])

    def test_a_released_pair_is_left_alone(self):
        d = self.put(self.TAG, self.manifest("2026.12.14", ["plain", "plain-gaming"]))
        self.channels(d, "2026.12.14")
        self.assertEqual(r.cmd_publish(self.a), 0)
        self.assertEqual((self.pushed, self.state()["state"]), ([], "exists"))

    def test_an_offered_manifest_without_every_variant_is_not_called_released(self):
        """It cannot be replaced (the tag is never overwritten): the run fails loudly instead of reporting `exists`."""
        d = self.put(self.TAG, self.manifest("2026.12.14", ["plain"]))
        self.channels(d, "2026.12.14")
        with self.assertRaisesRegex(r.Refused, "holds 1 of the plan's 2 variants; missing plain-gaming"):
            r.cmd_publish(self.a)
        self.assertEqual(self.pushed, [])

    # `released`: the scheduled run's early exit, before any build.
    def released(self, reg_error=None):
        names = os.path.join(self.tmp.name, "names.json")
        json.dump(["plain-gaming", "plain"], open(names, "w"))
        out = os.path.join(self.tmp.name, "gh-output")
        if os.path.exists(out):
            os.remove(out)
        a = argparse_ns(self.a, names=names, out=out)
        if reg_error:
            saved = r.Registry.tag_state

            def boom(*_):
                raise reg_error
            r.Registry.tag_state = boom
            try:
                self.assertEqual(r.cmd_released(a), 0)
            finally:
                r.Registry.tag_state = saved
        else:
            self.assertEqual(r.cmd_released(a), 0)
        return open(out).read()

    def test_released_only_for_a_verified_complete_offered_manifest(self):
        self.assertEqual(self.released(), "released=false\n")          # no tag: a new pair
        d = self.put(self.TAG, self.manifest("2026.12.14", ["plain", "plain-gaming"]))
        older = self.put("sha-old", self.manifest("2026.12.13", ["plain", "plain-gaming"]))
        self.channels(older, "2026.12.13")
        self.assertEqual(self.released(), "released=false\n")          # not offered yet: publish offers it
        self.channels(d, "2026.12.14")
        self.assertEqual(self.released(), "released=true\n")
        self.assertEqual(self.pushed, [])

    def test_not_released_when_the_manifest_does_not_verify(self):
        d = self.put(self.TAG, self.manifest("2026.12.14", ["plain", "plain-gaming"]), signed=False)
        self.channels(d, "2026.12.14")
        self.assertEqual(self.released(), "released=false\n")

    def test_not_released_when_the_manifest_lacks_a_variant(self):
        d = self.put(self.TAG, self.manifest("2026.12.14", ["plain"]))
        self.channels(d, "2026.12.14")
        self.assertEqual(self.released(), "released=false\n")

    def test_not_released_when_the_registry_cannot_be_read(self):
        self.assertEqual(self.released(reg_error=r.Refused("cannot read")), "released=false\n")
        # Not only the tool's own refusals: an unexpected document (KeyError, ValueError) builds too.
        self.assertEqual(self.released(reg_error=KeyError("release")), "released=false\n")
        self.assertEqual(self.released(reg_error=ValueError("bad json")), "released=false\n")


class NothingToRelease(RegistryFake):
    """`unchanged`: a merge that changes no variant's toplevel (docs, tests, a file no closure reads) publishes no
    release. True ONLY when what edge offers, verified, has every toplevel, component and catalogue entry this plan
    would publish; anything else, an unreadable registry included, releases."""

    def setUp(self):
        super().setUp()
        self.app = sp(5, "rime-app-1.0")
        self.lib = sp(6, "glibc-2.40")
        self.plan["variants"]["plain"]["components"] = {"libraries": [self.lib], "shell": [sp(9, "not-in-closure")]}
        self.plan["catalogue"] = [{"name": "app", "version": "1.0", "out": self.app}]
        self.write_plan()
        # what publish is told in the workflow, and what `unchanged` is told the same way
        self.a = argparse_ns(self.a, cache_url_hint="https://cache.rimeos.com", cache_pubkey=[KEY],
                             upstream="https://cache.nixos.org", upstream_key=["cache.nixos.org-1:" + "A" * 43 + "="],
                             payload_tools=sp(30, "rime-bridge-payload"), force=False)
        self.cache = r.cache_block(self.a.cache_url_hint, self.a.cache_pubkey,
                                   {"url_hint": self.a.upstream, "keys": self.a.upstream_key})
        self.inputs = r.release_inputs(r.this_tool(), self.a.payload_tools)

    def write_plan(self):
        with open(self.a.plan, "w") as f:
            json.dump(self.plan, f)

    def published(self, release="2026.12.14", top_b=None, cache=None, inputs=None, schema=1):
        paths = sorted([self.top_a, top_b or self.top_b, self.app, self.lib])
        ix = {p: i for i, p in enumerate(paths)}
        m = {"schema": schema, "release": release, "source": {"rime_os": SHA_A, "rime_shell": SHA_B, "nixpkgs": SHA_N},
             "cache": cache or self.cache,
             "paths": [{"path": p, "references": [ix[self.lib]] if p == self.top_a else []} for p in paths],
             "variants": {"plain": {"toplevel": ix[self.top_a], "components": {"libraries": [ix[self.lib]]}},
                          "plain-gaming": {"toplevel": ix[top_b or self.top_b], "components": {}}},
             "catalogue": [{"name": "app", "version": "1.0", "out": ix[self.app], "class": 2}]}
        notes = {} if inputs is False else {r.INPUTS_ANNOTATION: inputs or self.inputs}
        self.channels(self.put("sha-edge", m, notes=notes), release)
        return m

    def unchanged(self, reg_error=None, runs=()):
        out = os.path.join(self.tmp.name, "gh-output-unchanged")
        if os.path.exists(out):
            os.remove(out)
        runs_file = os.path.join(self.tmp.name, "runs.json")
        with open(runs_file, "w") as f:
            json.dump([{"id": 500, "status": "in_progress"}] + list(runs), f)  # this run itself is in flight
        a = argparse_ns(self.a, out=out, runs=runs_file, run_id="500")
        saved = r.Registry.tag_state
        if reg_error:
            def boom(*_):
                raise reg_error
            r.Registry.tag_state = boom
        try:
            self.assertEqual(r.cmd_unchanged(a), 0)
        finally:
            r.Registry.tag_state = saved
        return open(out).read()

    def test_nothing_to_release_when_every_toplevel_is_published(self):
        self.published()
        self.assertEqual(self.unchanged(), "unchanged=true\n")
        self.assertEqual(self.pushed, [])

    def test_a_moved_toplevel_is_a_release(self):
        self.published(top_b=sp(7, "nixos-system-rime-plain-gaming"))
        self.assertEqual(self.unchanged(), "unchanged=false\n")

    def test_a_new_variant_is_a_release(self):
        self.published()
        self.plan["variants"]["plain-kde"] = {"toplevel": sp(8, "nixos-system-rime-plain-kde"), "publishable": True}
        self.write_plan()
        self.assertEqual(self.unchanged(), "unchanged=false\n")

    def test_a_catalogue_change_is_a_release(self):
        self.published()
        self.plan["catalogue"][0]["version"] = "1.1"
        self.write_plan()
        self.assertEqual(self.unchanged(), "unchanged=false\n")

    def test_a_component_change_is_a_release(self):
        self.published()
        self.plan["variants"]["plain"]["components"] = {"systemd": [self.lib]}
        self.write_plan()
        self.assertEqual(self.unchanged(), "unchanged=false\n")

    def test_an_older_run_in_flight_is_a_release(self):
        """A revert merged while the change it reverts is still building: the older run can publish the change after
        this one, so this run releases (a newer run, or a finished older one, does not count)."""
        self.published()
        self.assertEqual(self.unchanged(runs=[{"id": 499, "status": "queued"}]), "unchanged=false\n")
        self.assertEqual(self.unchanged(runs=[{"id": 499, "status": "completed"}, {"id": 501, "status": "queued"}]),
                         "unchanged=true\n")

    def test_an_older_refresh_in_flight_does_not_count(self):
        """A refresh of the channel document cannot publish a release, and can wait long behind a publish. Any other
        title does count, a missing one too, and so does a release beside a refresh."""
        self.published()
        refresh = {"id": 498, "status": "queued", "display_title": "nix-release refresh"}
        self.assertEqual(self.unchanged(runs=[refresh]), "unchanged=true\n")
        for title in ("nix-release release", "nix-release promote", "nix-release refresh (force)", None):
            older = {"id": 499, "status": "in_progress", "display_title": title}
            self.assertEqual(self.unchanged(runs=[refresh, older]), "unchanged=false\n", title)

    def test_runs_that_cannot_be_read_are_a_release(self):
        self.published()
        runs_file = os.path.join(self.tmp.name, "runs.json")
        for bad in ({"message": "Bad credentials"}, None):
            out = os.path.join(self.tmp.name, f"out-{bad is None}")
            with open(runs_file, "w") as f:
                json.dump(bad, f)
            r.cmd_unchanged(argparse_ns(self.a, out=out, runs=runs_file, run_id="500"))
            self.assertEqual(open(out).read(), "unchanged=false\n")
        out = os.path.join(self.tmp.name, "out-missing")
        r.cmd_unchanged(argparse_ns(self.a, out=out, runs=os.path.join(self.tmp.name, "absent.json"), run_id="500"))
        self.assertEqual(open(out).read(), "unchanged=false\n")

    def test_no_release_yet_is_a_release(self):
        self.assertEqual(self.unchanged(), "unchanged=false\n")

    def test_a_new_cache_url_or_key_is_a_release(self):
        """The cache block clients substitute from is not in any closure: a new CACHE_URL or key must reach them."""
        self.published(cache=r.cache_block("https://cache.example", self.a.cache_pubkey,
                                           {"url_hint": self.a.upstream, "keys": self.a.upstream_key}))
        self.assertEqual(self.unchanged(), "unchanged=false\n")
        self.published(cache=r.cache_block(self.a.cache_url_hint, ["rime-cache-2:" + "B" * 43 + "="],
                                           {"url_hint": self.a.upstream, "keys": self.a.upstream_key}))
        self.assertEqual(self.unchanged(), "unchanged=false\n")
        self.published(schema=2)
        self.assertEqual(self.unchanged(), "unchanged=false\n")

    def test_a_new_release_tool_or_payload_tool_is_a_release(self):
        """The release tool (the manifest it writes) and the bridge payload's tools (nix/pkgs/rime-bridge/payload.nix)
        are not in any closure either; a release that does not record them (every one before this) is a release."""
        self.published(inputs=r.release_inputs("/nix/store/" + "x" * 32 + "-rime-nix-release", self.a.payload_tools))
        self.assertEqual(self.unchanged(), "unchanged=false\n")
        self.published(inputs=r.release_inputs(r.this_tool(), sp(31, "rime-bridge-payload")))
        self.assertEqual(self.unchanged(), "unchanged=false\n")
        self.published(inputs=False)
        self.assertEqual(self.unchanged(), "unchanged=false\n")
        self.published()
        self.assertEqual(self.unchanged(), "unchanged=true\n")

    def test_force_releases_and_says_so(self):
        self.published()
        self.a = argparse_ns(self.a, force=True)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.unchanged(), "unchanged=false\n")
        self.assertIn("forced by the dispatch input force", err.getvalue())
        self.assertIn("nothing to release", err.getvalue())

    def test_publish_records_what_unchanged_compares(self):
        """The annotation publish writes is the one `unchanged` computes from the same tool and payload tools."""
        self.assertEqual(r.release_inputs(r.this_tool(), self.a.payload_tools), self.inputs)
        self.assertNotEqual(r.release_inputs(r.this_tool(), None), self.inputs)

    def test_an_unverified_or_unreadable_channel_is_a_release(self):
        m = self.published()
        d = self.put("sha-unsigned", dict(m, release="2026.12.15"), signed=False)
        self.channels(d, "2026.12.14")
        self.assertEqual(self.unchanged(), "unchanged=false\n")
        self.published()
        self.assertEqual(self.unchanged(reg_error=r.Refused("cannot read")), "unchanged=false\n")
        self.assertEqual(self.unchanged(reg_error=KeyError("channels")), "unchanged=false\n")


class PublishThenUnchanged(RegistryFake):
    """Round trip: what publish writes (the manifest's cache block, and the annotation recording the release tool and
    the payload tools) is what `unchanged` reads back, so an unchanged commit after a release finds nothing to release,
    and a new payload tool does not."""

    def test_a_published_release_is_unchanged_until_its_tools_change(self):
        base, leg_a, leg_b, plan, n = matrix_case()
        clo = {"schema": 1, "variants": {**leg_a["variants"], **leg_b["variants"]}, "catalogue_outs": [],
               "paths": {**leg_a["paths"], **leg_b["paths"]}}
        art = write_artifact(self.tmp.name, "artifact", clo, set(clo["paths"]), [])
        with open(self.a.plan, "w") as f:
            json.dump(plan, f)
        tools = sp(30, "rime-bridge-payload")
        a = argparse_ns(self.a, allow_test_variants=False, artifact=art, cache_pubkey=[KEY], backend="s3",
                        cache="s3://rime-test", secret_key_file=None, upstream=None, upstream_key=[], public=None,
                        cache_url_hint="https://cache.rimeos.com", release="2026.12.18", next_release_id=None,
                        today=None, bootc_release_id=None, bootc_revision=None, bootc_shell=None, issued=1,
                        payload_tools=tools)
        saved = (r.fill, r.check_public)
        r.fill = lambda *x, **k: None
        r.check_public = lambda clo, *x, **k: {p: 5 for p in clo["paths"]}
        try:
            self.assertEqual(r.cmd_publish(a), 0)
        finally:
            r.fill, r.check_public = saved
        digest = self.objects[self.TAG][0]
        self.assertEqual(self.notes[digest][r.INPUTS_ANNOTATION], r.release_inputs(r.this_tool(), tools))

        def unchanged(**k):
            out = os.path.join(self.tmp.name, "unchanged-out")
            if os.path.exists(out):
                os.remove(out)
            runs = os.path.join(self.tmp.name, "runs.json")
            json.dump([], open(runs, "w"))
            r.cmd_unchanged(argparse_ns(a, out=out, runs=runs, run_id="500", force=False, **k))
            return open(out).read()
        self.assertEqual(unchanged(), "unchanged=true\n")
        self.assertEqual(unchanged(payload_tools=sp(31, "rime-bridge-payload")), "unchanged=false\n")
        self.assertEqual(unchanged(cache_url_hint="https://cache.example"), "unchanged=false\n")


class CacheNarUrl(unittest.TestCase):
    """A delta base's NAR is fetched from where its narinfo's URL: line says: relative under the cache
    (cache.nixos.org), or absolute https (Rime's narinfos name their github.com release asset). Nothing else."""

    def test_the_url_shapes(self):
        base = "https://cache.nixos.org"
        self.assertEqual(r.cache_nar_url(base, "nar/abc.nar.xz"), (base + "/nar/abc.nar.xz", None))
        asset = "https://github.com/AndreNijman/rime-cache/releases/download/2026.12.16.6/abc.nar.zst"
        self.assertEqual(r.cache_nar_url("https://cache.rimeos.com", asset), (asset, None))
        for b, bad in [(base, u) for u in ("file:///etc/passwd", "http://169.254.169.254/latest", "ftp://x/nar",
                                           "data:,x", "//evil/nar", "https:///nohost")] \
                + [("https://example.org/cache", u) for u in ("/etc/passwd", "../outside/nar")]:
            with self.subTest(bad):
                url, why = r.cache_nar_url(b, bad)
                self.assertIsNone(url)
                self.assertTrue(why)

    def test_a_nar_larger_than_its_signed_size_stops_there(self):
        """A base's NAR is never written past the NarSize the signed manifest names: a zstd or xz stream that
        decompresses to more (a bomb, or a narinfo for another path) stops at that size, the partial file is removed,
        and the path has no base (no delta), instead of filling the runner's disk before the size check."""
        bomb = bytes(16 << 20)
        for comp, tool in (("zstd", ["zstd", "-q", "-c"]), ("xz", ["xz", "-q", "-c", "-0"]), ("none", None)):
            with self.subTest(comp), tempfile.TemporaryDirectory() as t:
                data = subprocess.run(tool, input=bomb, stdout=subprocess.PIPE, check=True).stdout if tool else bomb
                text = f"StorePath: {sp(3, 'x')}\nURL: nar/x.nar\nCompression: {comp}\nNarSize: 3\n"
                limits = []

                def download(url, dest, limit=None):
                    limits.append(limit)
                    if limit is not None and len(data) > limit:
                        raise r.Refused(f"{url}: more than the {limit} bytes expected")
                    open(dest, "wb").write(data)
                saved = (r.http_request, r.http_download)
                r.http_request, r.http_download = (lambda url, **k: (200, text.encode())), download
                dest = os.path.join(t, "nar")
                try:
                    with self.assertRaisesRegex(r.Refused, "more than the"):
                        r.nar_from_cache(sp(3, "x"), dest, nh("x"), 1 << 20, ["https://cache.example"])
                finally:
                    r.http_request, r.http_download = saved
                self.assertFalse(os.path.exists(dest))
                self.assertEqual(limits, [1 << 20] if comp == "none" else [(1 << 20) + (1 << 14) + (1 << 20)])

    def test_a_download_over_its_limit_is_refused_once(self):
        """http_download with a limit stops reading at it and is not asked again."""
        import urllib.request
        seen = []

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def urlopen(req, timeout=None):
            seen.append(req)
            return Resp(bytes(3 << 20))
        saved = urllib.request.urlopen
        urllib.request.urlopen = urlopen
        try:
            with tempfile.TemporaryDirectory() as t:
                with self.assertRaisesRegex(r.Refused, "more than the 1048576 bytes"):
                    r.http_download("https://x/y", os.path.join(t, "f"), 1 << 20)
                self.assertLessEqual(os.path.getsize(os.path.join(t, "f")), 1 << 20)
                r.http_download("https://x/y", os.path.join(t, "g"), 3 << 20)
                self.assertEqual(os.path.getsize(os.path.join(t, "g")), 3 << 20)
        finally:
            urllib.request.urlopen = saved
        self.assertEqual(len(seen), 2)

    def test_a_narinfo_pointing_at_a_local_file_is_not_followed(self):
        nh32 = r.nar_hash_nix32(nh("x"))
        text = f"StorePath: {sp(3, 'x')}\nURL: file:///etc/passwd\nCompression: none\nNarHash: {nh32}\nNarSize: 3\n"
        saved = (r.http_request, r.http_download)
        fetched = []
        r.http_request = lambda url, **k: (200, text.encode())
        r.http_download = lambda url, dest: fetched.append(url)
        try:
            with tempfile.TemporaryDirectory() as t, self.assertRaisesRegex(r.Refused, "neither relative"):
                r.nar_from_cache(sp(3, "x"), os.path.join(t, "nar"), nh("x"), 3, ["https://cache.rimeos.com"])
        finally:
            r.http_request, r.http_download = saved
        self.assertEqual(fetched, [])

    def test_a_narinfo_still_rate_limited_is_said_and_logged_not_called_missing(self):
        """A cache that still answers 429/5xx for a narinfo after the retries says nothing about the path: the refusal
        says HTTP 503, the log shows it, and cmd_deltas counts it (TRANSIENT_HTTP_RE)."""
        saved, logs = (r.http_request, r.log), []
        r.http_request = lambda url, **k: (503, None) if "busy" in url else (404, None)
        r.log = logs.append
        try:
            with tempfile.TemporaryDirectory() as t, self.assertRaises(r.Refused) as cm:
                r.nar_from_cache(sp(3, "x"), os.path.join(t, "nar"), nh("x"), 3,
                                 ["https://busy.example", "https://gone.example"])
        finally:
            r.http_request, r.log = saved
        self.assertIn("https://busy.example: narinfo HTTP 503", str(cm.exception))
        self.assertIn("https://gone.example: no narinfo", str(cm.exception))
        self.assertTrue(r.TRANSIENT_HTTP_RE.search(str(cm.exception)))
        self.assertEqual(len([m for m in logs if "answered HTTP 503" in m]), 1, logs)


class Superseded(unittest.TestCase):
    """`superseded`: a build job's group is cancel-in-progress, and whichever run's job enters it LAST cancels the
    other's. So before entering any, a run stops when a newer run that builds this commit or one after it is in
    flight. Decided by run ID (creation order) and commit ancestry, never by which job arrived first."""

    def run_(self, rid, event="push", sha=SHA_A, status="in_progress", branch="main", title=None):
        if title is None:
            title = "nix-release verify" if event == "workflow_dispatch" else "nix-release release"
        return {"id": rid, "event": event, "head_sha": sha, "status": status, "head_branch": branch,
                "display_title": title}

    def decide(self, runs, me=100, action="release", sha=SHA_A, branch="main", ahead=(SHA_B,), intent=False):
        asked = []

        def descends(head):
            asked.append(head)
            if isinstance(ahead, Exception):
                raise ahead
            return head in ahead
        return r.superseding_run(runs, me, branch, action, sha, descends, intent=intent), asked

    def test_the_older_run_stops_whichever_jobs_arrive_first(self):
        """Two merges a minute apart: the older run (100) is superseded by the newer (101) whatever the order its
        jobs reach their groups in; the newer is never superseded by the older."""
        runs = [self.run_(100), self.run_(101, sha=SHA_B)]
        self.assertEqual(self.decide(runs, me=100)[0], 101)
        self.assertEqual(self.decide(runs, me=101, sha=SHA_B, ahead=())[0], None)

    def test_schedule_and_push_either_way(self):
        """The schedule's variants job runs one more step, so its jobs arrive later than a push's created after it."""
        self.assertEqual(self.decide([self.run_(100, "schedule"), self.run_(101, "push", SHA_B)], me=100)[0], 101)
        # a schedule created after a push builds main's head then: the same commit (no comparison asked) or later
        got, asked = self.decide([self.run_(100, "push"), self.run_(101, "schedule", SHA_A)], me=100)
        self.assertEqual((got, asked), (101, []))

    def test_the_daily_refresh_supersedes_nothing(self):
        """A scheduled run titled refresh only re-signs the channel document: a release that stopped for it would never
        be built. The daily pickup (titled release) does supersede; a title that cannot be read does not."""
        for title, by in (("nix-release refresh", None), ("nix-release release", 101), ("x", None)):
            self.assertEqual(self.decide([self.run_(101, "schedule", SHA_B, title=title)])[0], by, title)

    def test_a_re_run_is_not_newer_than_itself(self):
        """A re-run keeps its run ID: this run's own entry, or an older run re-run, never supersedes it."""
        self.assertEqual(self.decide([self.run_(100), self.run_(99, sha=SHA_B)], me=100)[0], None)

    def test_a_newer_run_of_an_older_or_diverged_commit_does_not_supersede(self):
        self.assertEqual(self.decide([self.run_(101, sha=SHA_N)], ahead=())[0], None)

    def test_only_unfinished_runs_of_this_branch_and_action_count(self):
        self.assertEqual(self.decide([self.run_(101, sha=SHA_B, status="completed")])[0], None)
        self.assertEqual(self.decide([self.run_(101, sha=SHA_B, branch="feat/x")])[0], None)
        # a dispatch never supersedes a release, whatever its title: not even a plain release dispatch, which builds
        # in the same groups (the owner chose to run it; the older run's commit is still released by this one)
        for title in ("nix-release release", "nix-release verify", "nix-release promote"):
            self.assertEqual(self.decide([self.run_(101, "workflow_dispatch", SHA_B, title=title)])[0], None)
        # a verify is superseded by a newer dispatch on its branch, never by a push there (a dry run)
        self.assertEqual(self.decide([self.run_(101, "workflow_dispatch", SHA_B, branch="feat/x")], action="verify",
                                     branch="feat/x")[0], 101)
        self.assertEqual(self.decide([self.run_(101, "push", SHA_B, branch="feat/x")], action="verify",
                                     branch="feat/x")[0], None)
        # the newest of several
        self.assertEqual(self.decide([self.run_(101, sha=SHA_B), self.run_(103, sha=SHA_B), self.run_(102)])[0], 103)

    def test_a_dispatch_with_force_or_rollback_is_never_superseded(self):
        """The owner dispatched force (repair a broken publish) or rollback; a push or the schedule lands on that commit
        or a later one before this run's variants job finishes. The newer run carries neither: it would find nothing
        to release, or refuse the rollback. So this run is never superseded, whatever is newer."""
        newer = [self.run_(101, "push"), self.run_(102, "schedule", SHA_B)]
        self.assertEqual(self.decide(newer)[0], 102)
        self.assertEqual(self.decide(newer, intent=True), (None, []))
        self.assertEqual(self.decide([self.run_(101, "workflow_dispatch")], action="verify", intent=True)[0], None)

    def test_a_verify_is_superseded_only_by_a_newer_verify(self):
        """The listing does not show a dispatch's inputs; its title (run-name) does. A promote or refresh waits in the
        writers' group, and a release dispatch builds in the release's groups: neither checks what this verify checks,
        so neither supersedes it. Nor does a dispatch whose title cannot be read (a run from before run-name), or a
        verify with force (its title is not exactly "nix-release verify")."""
        def by(title):
            run = self.run_(101, "workflow_dispatch", SHA_B, title="x")
            if title is None:
                del run["display_title"]
            else:
                run["display_title"] = title
            return self.decide([run], action="verify")[0]
        self.assertEqual(by("nix-release verify"), 101)
        for title in ("nix-release promote", "nix-release refresh", "nix-release release", "nix-release release (force)",
                      "nix-release verify (force)", "nix-release", "Fix the greeter", "", None, 7):
            with self.subTest(title):
                self.assertIsNone(by(title))
        self.assertEqual([r.run_title_action(t) for t in ("nix-release verify", "nix-release release (rollback)",
                                                          "nix-release promote", "nix-release verify x")],
                         ["verify", None, "promote", None])

    def test_an_api_error_builds(self):
        """Fail open: a comparison that cannot be made, or a listing that cannot be read, means build."""
        self.assertEqual(self.decide([self.run_(101, sha=SHA_B)], ahead=r.Refused("HTTP 502"))[0], None)
        for bad in (None, {"message": "Bad credentials"}, "x"):
            with self.assertRaises(r.Refused):
                r.superseding_run(bad, 100, "main", "release", SHA_A, lambda h: True)

    force = rollback = ""

    def cmd(self, answers):
        import types
        calls = []

        def github_json(url, token):
            calls.append(url)
            a = answers(url)
            if isinstance(a, Exception):
                raise a
            return a
        saved = r.github_json
        r.github_json = github_json
        try:
            with tempfile.TemporaryDirectory() as t:
                a = types.SimpleNamespace(api="https://api.github.com", repository="o/rime-os", workflow="nix-release.yml",
                                          run_id="100", branch="main", action="release", sha=SHA_A,
                                          out=os.path.join(t, "out"), summary=os.path.join(t, "summary"),
                                          force=self.force, rollback=self.rollback)
                with contextlib.redirect_stdout(io.StringIO()) as so, contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(r.cmd_superseded(a), 0)
                summary = open(a.summary).read() if os.path.exists(a.summary) else ""
                return open(a.out).read(), summary, so.getvalue(), calls
        finally:
            r.github_json = saved

    def test_the_command_says_by_which_run(self):
        def answers(url):
            if "/actions/workflows/nix-release.yml/runs?branch=main&" in url:
                return {"workflow_runs": [self.run_(101, sha=SHA_B), self.run_(100)]}
            if url.endswith(f"/compare/{SHA_A}...{SHA_B}"):
                return {"status": "ahead"}
            raise AssertionError(url)
        out, summary, so, _ = self.cmd(answers)
        self.assertEqual(out, "superseded=true\nsuperseded_by=101\n")
        self.assertIn("### Superseded by run 101", summary)
        self.assertIn("::notice title=superseded::superseded by run 101", so)

    def test_the_command_reads_this_runs_force_and_rollback(self):
        def answers(url):
            if "/runs?" in url:
                return {"workflow_runs": [self.run_(101, sha=SHA_B)]}
            return {"status": "ahead"}
        for force, rollback, want in (("", "", "superseded=true\nsuperseded_by=101\n"),
                                      ("true", "", "superseded=false\n"), ("", "true", "superseded=false\n"),
                                      ("false", "false", "superseded=true\nsuperseded_by=101\n")):
            with self.subTest(force=force, rollback=rollback):
                self.force, self.rollback = force, rollback
                self.assertEqual(self.cmd(answers)[0], want)

    def test_the_command_fails_open(self):
        for err in (r.Refused("HTTP 403"), ValueError("not JSON")):
            out, summary, so, _ = self.cmd(lambda url: err)
            self.assertEqual((out, summary), ("superseded=false\n", ""))
            self.assertIn("::warning title=superseded::", so)
        # a compare that fails: that run does not count
        out, _, _, calls = self.cmd(lambda url: {"workflow_runs": [self.run_(101, sha=SHA_B)]} if "/runs?" in url
                                    else r.Refused("HTTP 404"))
        self.assertEqual(out, "superseded=false\n")
        self.assertEqual(len(calls), 2)


def argparse_ns(base, **extra):
    import types
    return types.SimpleNamespace(**{**vars(base), **extra})


class HttpRetry(unittest.TestCase):
    """A timed-out or refused connection, 429 and 5xx are asked again a bounded number of times; nothing else is."""

    def run_with(self, answers, fn):
        import urllib.error
        import urllib.request
        seen = []

        class Resp:
            def __init__(self, code):
                self.status = code
                self.left = b"body"

            def read(self, n=-1):
                out, self.left = self.left, b""
                return out

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def urlopen(req, timeout=None):
            seen.append(req)
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            if isinstance(a, tuple):  # (code, headers, body)
                raise urllib.error.HTTPError("u", a[0], "x", a[1], io.BytesIO(a[2]))
            if a >= 400:
                raise urllib.error.HTTPError("u", a, "x", {}, None)
            return Resp(a)
        saved = (urllib.request.urlopen, r.time.sleep)
        urllib.request.urlopen, r.time.sleep = urlopen, lambda s: self.slept.append(s)
        self.slept = []
        try:
            return fn(), len(seen)
        finally:
            urllib.request.urlopen, r.time.sleep = saved

    def test_a_timeout_is_asked_again(self):
        import urllib.error
        got = self.run_with([urllib.error.URLError(TimeoutError("timed out")), 200], lambda: r.http_status("https://x/y"))
        self.assertEqual(got, (200, 2))
        got = self.run_with([TimeoutError("timed out"), 503, 429, 200], lambda: r.http_get("https://x/y"))
        self.assertEqual(got, (b"body", 4))

    def test_an_answer_is_not_asked_again(self):
        self.assertEqual(self.run_with([404], lambda: r.http_status("https://x/y")), (404, 1))
        self.assertEqual(self.run_with([403], lambda: r.http_get("https://x/y")), (None, 1))

    def test_a_github_rate_limit_403_is_waited_out_a_bounded_number_of_times(self):
        """A NAR URL is a github.com release asset: a secondary rate limit answers 403 (Retry-After, or a body naming
        it). That 403 is asked again after the wait it names (at most HTTP_RATE_WAIT s); a plain 403 is an answer."""
        limited = (403, {"Retry-After": "7"}, b"")
        self.assertEqual(self.run_with([limited, 200], lambda: r.http_status("https://x/y")), (200, 2))
        self.assertEqual(self.slept, [7])
        self.assertEqual(self.run_with([(403, {}, b"You have exceeded a secondary rate limit"), 200],
                                       lambda: r.http_get("https://x/y")), (b"body", 2))
        self.assertEqual(self.run_with([(403, {"Retry-After": "86400"}, b""), 200],
                                       lambda: r.http_status("https://x/y")), (200, 2))
        self.assertEqual(self.slept, [r.HTTP_RATE_WAIT])
        self.assertEqual(self.run_with([(403, {}, b"Resource not accessible")], lambda: r.http_status("https://x/y")),
                         (403, 1))
        self.assertEqual(self.run_with([limited] * r.HTTP_TRIES, lambda: r.http_status("https://x/y")),
                         (403, r.HTTP_TRIES))
        with tempfile.TemporaryDirectory() as t:
            dest = os.path.join(t, "nar")
            self.assertEqual(self.run_with([limited, 200], lambda: r.http_download("https://x/y", dest))[1], 2)
            with self.assertRaisesRegex(r.Refused, "HTTP 403"):
                self.run_with([(403, {}, b"no")], lambda: r.http_download("https://x/y", dest))

    def test_the_tries_are_bounded(self):
        import urllib.error
        with self.assertRaisesRegex(r.Refused, "timed out .asked 5 times."):
            self.run_with([urllib.error.URLError("timed out")] * r.HTTP_TRIES, lambda: r.http_status("https://x/y"))
        self.assertEqual(self.run_with([503] * r.HTTP_TRIES, lambda: r.http_status("https://x/y")), (503, 5))


class GitHubRateLimit(unittest.TestCase):
    """GitHub answers a rate limit with 403 or 429; _req waits as told and asks again, a bounded time in all. A 403
    that names no rate limit is a real refusal and is returned at once."""

    def req(self, answers, method="GET", body=None, deadline=None):
        import io
        import urllib.error
        import urllib.request
        seen, slept = [], []

        class Resp:
            status = 200

            def read(self):
                return b'{"ok": true}'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def urlopen(req, timeout=None):
            seen.append(req)
            a = answers.pop(0)
            if a == 200:
                return Resp()
            code, headers, text = a
            raise urllib.error.HTTPError("u", code, "x", headers, io.BytesIO(text.encode()))
        saved = (urllib.request.urlopen, r.time.sleep)
        urllib.request.urlopen, r.time.sleep = urlopen, slept.append
        try:
            gh = r.GitHub("o/n", "t", api="https://api.x", uploads="https://up.x")
            gh.deadline = deadline
            return gh._req(method, "https://api.x/repos/o/n/releases", body), len(seen), slept
        finally:
            urllib.request.urlopen, r.time.sleep = saved

    def test_a_secondary_limit_with_retry_after_waits_that_long(self):
        got, n, slept = self.req([(403, {"Retry-After": "7"}, '{"message": "You have exceeded a secondary rate limit"}'),
                                  200])
        self.assertEqual((got, n, slept), ((200, {"ok": True}), 2, [7]))

    def test_a_429_upload_is_asked_again_with_its_body(self):
        import io
        f = io.BytesIO(b"nar bytes")
        got, n, slept = self.req([(429, {"retry-after": "3"}, "slow down"), 200], method="POST", body=f)
        self.assertEqual((got[0], n, slept), (200, 2, [3]))

    def test_an_exhausted_primary_limit_waits_until_its_reset(self):
        import time as t
        reset = str(int(t.time()) + 42)
        got, n, slept = self.req([(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset},
                                   '{"message": "API rate limit exceeded"}'), 200])
        self.assertEqual((got[0], n), (200, 2))
        self.assertTrue(40 <= slept[0] <= 44, slept)

    def test_an_exhausted_primary_limit_without_headers_is_waited_out(self):
        # what uploads.github.com answered in publish run 52722692586
        msg = '{"message":"API rate limit exceeded for user ID 1. If you reach out to GitHub Support for help"}'
        got, n, slept = self.req([(403, {}, msg), (403, {}, msg), 200], method="POST")
        self.assertEqual((got[0], n, slept), (200, 3, [r.RATE_LIMIT_MAX_WAIT] * 2))

    def test_an_optional_upload_does_not_wait_past_its_deadline(self):
        lim = (403, {"Retry-After": "50"}, "x")
        got, n, slept = self.req([lim, 200], deadline=r.time.monotonic() + 10)
        self.assertEqual((got[0], n, slept), (403, 1, []))
        got, n, slept = self.req([lim, 200], deadline=r.time.monotonic() + 100)
        self.assertEqual((got[0], n, slept), (200, 2, [50]))

    def test_a_secondary_limit_without_headers_backs_off_from_a_minute(self):
        msg = '{"message": "You have exceeded a secondary rate limit. Please wait a few minutes."}'
        got, n, slept = self.req([(403, {}, msg), (403, {}, msg), 200])
        self.assertEqual((got[0], n, slept), (200, 3, [60, 120]))

    def test_every_429_is_a_rate_limit(self):
        # no retry-after, no x-ratelimit headers and a body that names no rate limit: still Too Many Requests
        for body in ("", '{"message": "Too Many Requests"}', "<html>busy</html>"):
            got, n, slept = self.req([(429, {}, body), (429, {"x-ratelimit-remaining": "4999"}, body), 200])
            self.assertEqual((got[0], n, slept), (200, 3, [60, 120]), body)

    def test_a_permission_403_is_not_asked_again(self):
        got, n, slept = self.req([(403, {"x-ratelimit-remaining": "4999"},
                                   '{"message": "Resource not accessible by integration"}')])
        self.assertEqual((got[0], n, slept), (403, 1, []))

    def test_the_rate_limit_waits_are_bounded(self):
        many = [(429, {"Retry-After": str(r.RATE_LIMIT_MAX_WAIT)}, "")] * 20
        got, n, slept = self.req(many)
        self.assertEqual(got[0], 429)
        self.assertLessEqual(sum(slept), r.RATE_LIMIT_BUDGET)
        self.assertEqual(n, r.RATE_LIMIT_BUDGET // r.RATE_LIMIT_MAX_WAIT + 1)

    def test_a_wait_longer_than_the_cap_is_cut_to_it(self):
        self.assertEqual(r.rate_limit_wait(429, {"Retry-After": "86400"}, b"", 0), r.RATE_LIMIT_MAX_WAIT)
        self.assertIsNone(r.rate_limit_wait(404, {"Retry-After": "5"}, b"", 0))


class PublicCheckPace(unittest.TestCase):
    """check_public_github at the size of 16 variants: what it asks of Pages and github.com while Pages deploys."""

    RIME = 1990  # Rime-built paths of dry run 3 (16 variants)

    def run_check(self, served_at, partial_at=None, wait=1800):
        paths = [f"/nix/store/{i:032x}-p{i}" for i in range(self.RIME)]
        clo = {"paths": {p: {"nar_hash": "sha256-" + "A" * 43 + "=", "nar_size": 10, "references": []}
                         for p in paths}}
        # two paths per NAR file: identical contents share one name
        url = {p: f"https://github.com/o/n/releases/download/r/{i // 2:052d}.nar.zst" for i, p in enumerate(paths)}
        clock, asked, heads, conns, slept = [0.0], [], [], set(), []

        def path_info(ps, store=None, recursive=False, connections=None):
            asked.extend(ps)
            conns.add(connections)
            half = set(paths[: len(paths) // 2])
            def served(p):
                return clock[0] >= served_at or (partial_at is not None and clock[0] >= partial_at and p in half)
            return {p: ({"nar_hash": clo["paths"][p]["nar_hash"], "nar_size": 10, "references": [],
                         "file_size": 9, "url": url[p], "signatures": []} if served(p) else None) for p in ps}

        def sleep(t):
            slept.append(t)
            clock[0] += t
        saved = (r.nix_path_info, r.http_get, r.http_reachable, r.verify_served_signatures, r.time.sleep, r.time.time)
        r.nix_path_info, r.http_get = path_info, (lambda u: r.GH_CACHE_INFO.encode())
        r.http_reachable = lambda u: heads.append(u) or (404 if u in getattr(self, "missing", ()) else 200)
        r.verify_served_signatures = lambda *a: None
        r.time.sleep, r.time.time = sleep, (lambda: clock[0])
        self.counts = (asked, slept)
        try:
            sizes = r.check_public_github(clo, {"rime": paths, "upstream": []}, "https://cache.x", ["k:x"], None, None,
                                          wait=wait)
        finally:
            (r.nix_path_info, r.http_get, r.http_reachable, r.verify_served_signatures, r.time.sleep,
             r.time.time) = saved
        return sizes, asked, heads, conns, slept

    def test_a_slow_deploy_costs_one_narinfo_per_pass(self):
        sizes, asked, heads, conns, slept = self.run_check(served_at=600)
        self.assertEqual(len(sizes), self.RIME)
        passes = len(slept)
        self.assertEqual(slept[:5], [20, 40, 80, 120, 120])
        # every pass, the first too: one path; once it is served, the rest, once
        self.assertEqual(len(asked), self.RIME + passes + 1, f"{len(asked)} narinfo requests in {passes} passes")
        self.assertEqual(conns, {r.PAGES_CONNECTIONS})
        self.assertLessEqual(r.PAGES_CONNECTIONS, 8)
        self.assertEqual(len(heads), self.RIME // 2, "one HEAD per NAR file, not per path")

    def test_every_nar_url_is_asked_and_one_that_does_not_answer_is_refused(self):
        """The NAR URLs are asked NAR_URL_CONNECTIONS at once: every one of them still, and the LAST one missing is
        found as surely as the first."""
        self.missing = {f"https://github.com/o/n/releases/download/r/{self.RIME // 2 - 1:052d}.nar.zst"}
        with self.assertRaisesRegex(r.Refused, f"{self.RIME // 2 - 1:052d}.nar.zst answered 404"):
            self.run_check(served_at=0)
        del self.missing
        _, _, heads, _, _ = self.run_check(served_at=0)
        self.assertEqual(len(heads), len(set(heads)))
        self.assertEqual(len(heads), self.RIME // 2)
        self.assertLessEqual(r.NAR_URL_CONNECTIONS, 8)

    def test_a_path_once_served_is_not_asked_again(self):
        sizes, asked, _, _, slept = self.run_check(served_at=300, partial_at=0)
        self.assertEqual(len(sizes), self.RIME)
        half = self.RIME // 2
        self.assertLessEqual(len(asked), self.RIME + half + len(slept) + 1)

    def test_a_deploy_never_served_ends_at_the_wait(self):
        with self.assertRaisesRegex(r.Refused, "no narinfo at"):
            self.run_check(served_at=10 ** 9, wait=1800)
        asked, slept = self.counts
        self.assertGreaterEqual(sum(slept), 1800)
        self.assertLessEqual(sum(slept), 1800 + r.PAGES_RETRY_MAX)
        self.assertEqual(len(asked), len(slept) + 1, "a pass while Pages lags asks one narinfo, the first pass too")

    def test_a_deploy_served_already_costs_one_probe(self):
        sizes, asked, _, _, slept = self.run_check(served_at=0)
        self.assertEqual((len(sizes), len(asked), slept), (self.RIME, self.RIME + 1, []))


class SourceAncestry(unittest.TestCase):
    """publish never moves a channel to older source by accident: its rime-os and rime-shell commits must be what the
    channel offers or descend from it, shown by a full git history; --allow-older-source is the rollback."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.tmp.name, "repo")
        env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
        self.env = env

        def git(*args, cwd=None):
            # no background maintenance: `git commit` would otherwise detach `git maintenance run --auto`, whose
            # orphans nobody reaps in the Nix sandbox (release-unit hit the container's 2048-pid limit with them)
            return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                                   "-c", "init.defaultBranch=main", "-c", "maintenance.auto=false", "-c", "gc.auto=0",
                                   *args], cwd=cwd or self.repo, env=env, check=True,
                                  capture_output=True).stdout.decode().strip()
        os.makedirs(self.repo)
        git("init", "-q")
        commits = []
        for i in range(3):
            git("commit", "-q", "--allow-empty", "-m", f"c{i}")
            commits.append(git("rev-parse", "HEAD"))
        self.c0, self.c1, self.c2 = commits
        git("checkout", "-q", "-b", "side", self.c0)
        git("commit", "-q", "--allow-empty", "-m", "side")
        self.side = git("rev-parse", "HEAD")
        git("checkout", "-q", "main")
        self.shallow = os.path.join(self.tmp.name, "shallow")
        git("clone", "-q", "--depth", "1", "--branch", "main", "file://" + self.repo, self.shallow, cwd=self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_descendant_or_the_same_commit_passes(self):
        self.assertIsNone(r.source_problem(self.repo, self.c0, self.c2))
        self.assertIsNone(r.source_problem(self.repo, self.c2, self.c2))
        self.assertIsNone(r.source_problem(None, self.c2, self.c2), "the same commit needs no history")

    def test_an_older_or_unrelated_commit_is_refused(self):
        self.assertIn("does not descend", r.source_problem(self.repo, self.c2, self.c0))
        self.assertIn("does not descend", r.source_problem(self.repo, self.c1, self.side))
        self.assertIn("is not in the history", r.source_problem(self.repo, "e" * 40, self.c2))

    def test_what_cannot_show_ancestry_is_refused(self):
        self.assertIn("shallow", r.source_problem(self.shallow, self.c1, self.c2))
        self.assertIn("is not in", r.source_problem(self.repo, self.c0, "f" * 40))
        self.assertIn("no history", r.source_problem(None, self.c0, self.c2))
        self.assertIn("not a git repository", r.source_problem(self.tmp.name, self.c0, self.c2))

    def test_a_promisor_clone_never_fetches_a_missing_commit(self):
        # The publish job's checkout is blobless: a promisor clone, whose git fetches a missing object from the remote
        # on demand. A commit made after the clone must read as missing, not be fetched and then pass as a descendant.
        def git(*args, cwd):
            return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                                   "-c", "maintenance.auto=false", "-c", "gc.auto=0", *args], cwd=cwd, env=self.env,
                                  check=True, capture_output=True).stdout.decode().strip()
        git("config", "uploadpack.allowFilter", "true", cwd=self.repo)
        git("config", "uploadpack.allowAnySHA1InWant", "true", cwd=self.repo)
        partial = os.path.join(self.tmp.name, "partial")
        git("clone", "-q", "--filter=blob:none", "--no-checkout", "--branch", "main", "file://" + self.repo, partial,
            cwd=self.tmp.name)
        self.assertEqual(git("config", "--get", "remote.origin.promisor", cwd=partial), "true")
        git("commit", "-q", "--allow-empty", "-m", "c3", cwd=self.repo)
        c3 = git("rev-parse", "HEAD", cwd=self.repo)
        saved = os.environ.copy()
        os.environ.update(self.env)
        try:
            why = r.source_problem(partial, self.c2, c3)
            self.assertIsNotNone(why, "a commit the clone does not hold passed as a descendant")
            self.assertIn("is not in", why)
            have = subprocess.run(["git", "-C", partial, "cat-file", "-e", c3 + "^{commit}"], capture_output=True,
                                  env=dict(self.env, GIT_NO_LAZY_FETCH="1")).returncode
            self.assertNotEqual(have, 0, "source_problem fetched the missing commit into the clone")
            self.assertIsNone(r.source_problem(partial, self.c0, self.c2), "what the clone holds still counts")
        finally:
            os.environ.clear()
            os.environ.update(saved)

    def ns(self, os_sha, shell_sha, **k):
        import types
        return types.SimpleNamespace(rime_os=os_sha, rime_shell=shell_sha, channel="edge", **k)

    def prev(self, os_sha, shell_sha):
        return {"release": "2026.12.15", "source": {"rime_os": os_sha, "rime_shell": shell_sha}}

    def test_the_shell_is_checked_too(self):
        # same rime-os, older rime-shell: a re-run of failed jobs keeps its old shell SHA
        with self.assertRaisesRegex(r.Refused, "rime-shell .*does not descend.*--shell-history"):
            r.refuse_older_source(self.ns(self.c2, self.c0, os_history=self.repo, shell_history=self.repo),
                                  self.prev(self.c2, self.c2))
        r.refuse_older_source(self.ns(self.c2, self.c2, os_history=None, shell_history=self.repo),
                              self.prev(self.c2, self.c1))

    def test_the_rollback_override_is_explicit(self):
        older = self.ns(self.c0, self.c0, os_history=self.repo, shell_history=self.repo)
        with self.assertRaisesRegex(r.Refused, "edge is left as it is.*--allow-older-source"):
            r.refuse_older_source(older, self.prev(self.c2, self.c2))
        older.allow_older_source = True
        r.refuse_older_source(older, self.prev(self.c2, self.c2))
        r.refuse_older_source(self.ns(self.c0, self.c0), None)  # nothing offered yet: nothing to compare

    def test_an_offered_manifest_without_its_source_is_refused_by_name(self):
        a = self.ns(self.c2, self.c2, os_history=self.repo, shell_history=self.repo)
        for src in (None, {}, {"rime_os": self.c2}, {"rime_os": self.c2, "rime_shell": None},
                    {"rime_os": "main", "rime_shell": self.c2}, "x"):
            prev = {"release": "2026.12.15"}
            if src is not None:
                prev["source"] = src
            with self.assertRaisesRegex(r.Refused, r"what edge offers is release 2026\.12\.15, whose manifest names "
                                                   r"no rime-(os|shell) commit"):
                r.refuse_older_source(a, prev)
        # the rollback compares nothing, so it needs no source
        a.allow_older_source = True
        r.refuse_older_source(a, {"release": "2026.12.15"})
        with self.assertRaisesRegex(r.Refused, "the previous release is release 2026.12.15, whose manifest names no "
                                               "nixpkgs commit"):
            r.offered_source({"release": "2026.12.15", "source": {}}, "nixpkgs", "the previous release")
        self.assertEqual(r.offered_source({"source": {"nixpkgs": self.c0}}, "nixpkgs", "x"), self.c0)

    def test_publish_refuses_older_source_before_it_uploads_or_names_a_release(self):
        self.publish_refuses(self.prev(self.c2, self.c2), "rime-os .*does not descend")

    def test_a_rollback_over_an_edge_without_its_source_is_refused_not_a_traceback(self):
        # the rollback skips the ancestry check; the release ID's inputs still read edge's commits
        self.publish_refuses({"release": "2026.12.15"}, "what edge offers is release 2026.12.15, whose manifest "
                                                         "names no rime-os commit", allow_older_source=True)

    def publish_refuses(self, edge, pattern, **extra):
        calls = []
        a = self.ns(self.c0, self.c0, os_history=self.repo, shell_history=self.repo, nixpkgs="0" * 40, **extra,
                    repo="localhost:5000/rime", plain_http=True, cosign="cosign", out=os.path.join(self.tmp.name, "o"),
                    plan=os.path.join(self.tmp.name, "plan.json"), allow_test_variants=False, artifact="art",
                    cache_pubkey=[KEY], signer=None, release=None, backend="github", bootc_release_id="",
                    bootc_revision="", bootc_shell="")
        json.dump({"variants": {}}, open(a.plan, "w"))

        class Reg:
            def __init__(self, *x, **k):
                pass

            def tag_state(self, tag):
                return None
        names = ("Registry", "load_artifact", "refuse_unpublishable", "refuse_non_redistributable",
                 "refuse_incomplete", "live_channels", "next_release_id", "gh_fill", "fill")
        saved = {k: getattr(r, k) for k in names}
        r.Registry = Reg
        r.load_artifact = lambda art: ({"paths": {}}, {})
        r.refuse_unpublishable = r.refuse_non_redistributable = r.refuse_incomplete = lambda *x: None
        r.live_channels = lambda reg, a, signers: (None, {"edge": edge}, {})
        r.next_release_id = lambda *x: calls.append("release id") or "2026.12.16"
        r.gh_fill = r.fill = lambda *x, **k: calls.append("upload")
        try:
            with self.assertRaisesRegex(r.Refused, pattern):
                r.cmd_publish(a)
        finally:
            for k, v in saved.items():
                setattr(r, k, v)
        self.assertEqual(calls, [])

    def test_deltas_upload_during_the_public_check_and_finish_before_publish_deltas(self):
        """The early upload starts after the fill and before the public check, and is joined before publish_deltas:
        never two put_assets on the release at once."""
        calls = []
        a = self.ns(self.c2, self.c2, os_history=None, shell_history=None, nixpkgs="0" * 40,
                    repo="localhost:5000/rime", plain_http=True, cosign="cosign", out=os.path.join(self.tmp.name, "o"),
                    plan=os.path.join(self.tmp.name, "plan.json"), allow_test_variants=False, artifact="art",
                    cache_pubkey=[KEY], signer=None, release=None, backend="github", bootc_release_id="",
                    bootc_revision="", bootc_shell="", gh_repo="o/n", gh_api="http://x", gh_uploads="http://x",
                    gh_download="http://x", gh_max_assets=1000, gh_remote="r", secret_key_file="k", public="https://c",
                    upstream=None, upstream_key=[], public_wait=0, today="2026.12.16", next_release_id="x")
        json.dump({"variants": {}}, open(a.plan, "w"))

        class Reg:
            def __init__(self, *x, **k):
                pass

            def tag_state(self, tag):
                return None

        class Early:
            def __init__(self, gh, release, artifact, entries):
                calls.append(("early", release, entries))

            def join(self):
                calls.append("join")

        class Stop(Exception):
            pass

        def deltas(gh, release, artifact, entries):
            calls.append(("publish_deltas", entries))
            raise Stop()
        names = ("Registry", "load_artifact", "refuse_unpublishable", "refuse_non_redistributable", "refuse_incomplete",
                 "live_channels", "next_release_id", "gh_fill", "check_public_github", "EarlyDeltaUpload",
                 "staged_sizes", "bind_deltas", "publish_deltas", "before_push_hook")
        saved = {k: getattr(r, k) for k in names}
        r.Registry = Reg
        r.load_artifact = lambda art: ({"paths": {}}, {"upstream": [], "rime": []})
        r.refuse_unpublishable = r.refuse_non_redistributable = r.refuse_incomplete = lambda *x: None
        r.live_channels = lambda reg, a, signers: (None, {}, {})
        r.next_release_id = lambda *x: "2026.12.16"
        r.before_push_hook = lambda a: None
        r.gh_fill = lambda *x, **k: calls.append("fill")
        r.check_public_github = lambda *x, **k: calls.append("public check") or {"p": 9}
        r.EarlyDeltaUpload = Early
        r.staged_sizes = lambda art: {"p": 7}
        r.bind_deltas = lambda art, clo, prev, sizes, **k: [("bound", sizes)]
        r.publish_deltas = deltas
        try:
            with self.assertRaises(Stop):
                r.cmd_publish(a)
        finally:
            for k, v in saved.items():
                setattr(r, k, v)
        self.assertEqual(calls, ["fill", ("early", "2026.12.16", [("bound", {"p": 7})]), "public check", "join",
                                 ("publish_deltas", [("bound", {"p": 9})])])

    def test_a_resumed_release_of_older_source_is_not_offered(self):
        res = PublishResume("test_a_released_pair_is_left_alone")
        res.setUp()
        try:
            res.a.os_history = res.a.shell_history = self.repo
            res.a.rime_os, res.a.rime_shell = self.c0, self.c0
            tag = f"nix-{self.c0}-{self.c0}"
            offered = res.manifest("2026.12.13", ["plain", "plain-gaming"])
            offered["source"].update(rime_os=self.c2, rime_shell=self.c2)
            res.channels(res.put("sha-new", offered), "2026.12.13")
            mine = res.manifest("2026.12.14", ["plain", "plain-gaming"])
            mine["source"].update(rime_os=self.c0, rime_shell=self.c0)
            res.put(tag, mine)
            with self.assertRaisesRegex(r.Refused, "does not descend"):
                r.cmd_publish(res.a)
            self.assertEqual(res.pushed, [])
        finally:
            res.tearDown()


if __name__ == "__main__":
    unittest.main()
