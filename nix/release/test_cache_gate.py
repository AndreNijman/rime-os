"""Unit tests for cache_gate.py (no network, no Nix). Run: python3 -m unittest test_cache_gate.

RIME_CACHE_GATE_MODULE may point at another copy of the tool (the mutation checks run this suite against
deliberately broken copies and require it to fail). The Nix messages below are copied from real runs: run 44472232881
(the release that failed) and the local proof with Nix 2.35 in the rime-nix container.
"""

import importlib.util
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest

_path = os.environ.get("RIME_CACHE_GATE_MODULE") or os.path.join(os.path.dirname(__file__), "cache_gate.py")
_spec = importlib.util.spec_from_file_location("cache_gate", _path)
g = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(g)

H = "0123456789abcdfghijklmnpqrsvwxyz"
HELD = "2p5dhmmkqmh2m3srxgy5w5b5p55v01ap"
MISSING = "fy1qjzanfywcmksp8j6v09dcdwp10i06"
CACHE = "https://cache.rimeos.com"
GATE = "http://127.0.0.1:37515"
PREFIXES = [GATE + "/", CACHE + "/", "https://github.com/AndreNijman/rime-cache/releases/download/"]
INFO = "StoreDir: /nix/store\nWantMassQuery: 1\nPriority: 50\n"


def dl(kind, url, rest):
    return f"{kind}: unable to download '{url}': {rest}\n"


# Real lines.
GATE_503 = dl("error", f"{GATE}/{MISSING}.narinfo", "HTTP error 503")
CACHE_503 = dl("error", f"{CACHE}/{HELD}.narinfo", "HTTP error 503")
WARN_503 = dl("warning", f"{CACHE}/{HELD}.narinfo", "HTTP error 503")
CONNECT = dl("error", f"{GATE}/{MISSING}.narinfo",
             "Could not connect to server (7) Failed to connect to 127.0.0.1:37515 after 0 ms: Could not connect to "
             "server")
BAD_SIG = "error: signature is not valid\n"
CANNOT_BUILD = "error: Cannot build '/nix/store/" + H + "-gate-proof-held-a.drv'.\n"
BUILDER = "error: builder for '/nix/store/" + H + "-gate-proof-held-a.drv' failed with exit code 1\n"
# A NAR answering 503 in the build phase (case I of the proof, Nix 2.35): the download error, then Nix's follow-ons.
NAR_503 = [
    dl("error", f"{GATE}/nar/1dikbm0p80imkqq7pn8ppp5mwypj81b6i0yy6z60m8hd592bvdwy.nar.xz", "HTTP error 503"),
    "error: path '/nix/store/" + H + "-gate-proof-held-a' is required, but there is no substituter that can build it\n",
    "error: some substitutes for the outputs of derivation '/nix/store/" + H + "-gate-proof-held-a.drv' failed "
    "(usually happens due to networking issues); try '--fallback' to build derivation from source\n",
    "error: Cannot build '/nix/store/" + H + "-gate-proof-new.drv'.\n",
    "       Reason: 1 dependency failed.\n",
]
BUILD_FAILED = ["error: Cannot build '/nix/store/" + H + "-gate-proof-held-a.drv'.\n",
                "       Reason: builder failed with exit code 1.\n"]
# Run 44893801498, payload job, `nix-store --realise` of the plain toplevel: cache.nixos.org's CDN dropped NAR transfers
# ("Failed sending data to the peer"), Nix resumed them, and one resume was answered HTTP 416.
UPSTREAM = "https://cache.nixos.org"
UP_PREFIXES = PREFIXES + [UPSTREAM + "/"]
UP_NAR = f"{UPSTREAM}/nar/0p5qx9fnci60nm9i0hivd5d3yjyay88ivcs7nxpk0sda1srpbgag.nar.zst"
UP_RESUME = dl("warning", UP_NAR, "HTTP error 200 (curl error: Failed sending data to the peer); retrying from offset "
               "2168575 in 63 ms (attempt 1/12)")
UP_416 = dl("error", UP_NAR, "HTTP error 416")
UP_REALISE = [
    dl("warning", f"{UPSTREAM}/nar/1pzl04myxngy1nrxy6rrj9h8y9npf9ag61qc8arixmicad106mq9.nar.zst",
       "HTTP error 200 (curl error: Failed sending data to the peer); retrying from offset 6282211 in 50 ms "
       "(attempt 1/12)"),
    UP_RESUME,
    UP_416,
    "error: path '/nix/store/8a46mr3apnr7f9yl1mdh96jnasxqs8wn-kwidgetsaddons-6.31.0' is required, but there is no "
    "substituter that can build it\n",
    "error: some references of path '/nix/store/gqjmf36vpssi4vi94kq9bvw6yb585xw4-fcitx5-configtool-5.1.16' could not "
    "be realised\n",
    "error: some references of path '/nix/store/nw0k2zq3rildykjvbr9bxxpkfx7vnwq6-nixos-system-rime-plain-26.11."
    "20261030.1c89083' could not be realised\n",
]


class Index(unittest.TestCase):
    def test_listing_keeps_narinfo_hashes_only(self):
        names = [f"{HELD}.narinfo", f"{HELD}.ls", "nix-cache-info", "nar", "index.html", f"{MISSING}.narinfo\n",
                 "README.narinfo", "e" * 32 + ".narinfo"]  # 'e' is not a nix32 letter
        self.assertEqual(g.index_from_listing(names), {HELD, MISSING})

    def test_cache_info_must_name_the_nix_store(self):
        self.assertEqual(g.check_cache_info(INFO), INFO)
        with self.assertRaises(g.NotACache):
            g.check_cache_info("StoreDir: /gnu/store\n")
        with self.assertRaises(g.NotACache):
            g.check_cache_info("<html>503</html>")


def fake_git(listing, info=INFO, fail_clone=0, fail_revparse=0):
    """A subprocess.run stand-in for the four git commands fetch_index runs."""
    state = {"clones": 0, "revparses": 0, "calls": [], "kw": []}

    def run(cmd, **kw):
        state["calls"].append(cmd)
        state["kw"].append(kw)
        out = types.SimpleNamespace(returncode=0, stdout="", stderr="")
        if "clone" in cmd:
            state["clones"] += 1
            if state["clones"] <= fail_clone:
                out.returncode, out.stderr = 128, "fatal: unable to access: The requested URL returned error: 503"
        elif "ls-tree" in cmd:
            out.stdout = "\n".join(listing) + "\n"
        elif "cat-file" in cmd:
            out.stdout = info
        elif "rev-parse" in cmd:
            state["revparses"] += 1
            if state["revparses"] <= fail_revparse:
                out.returncode, out.stderr = 128, "fatal: ambiguous argument 'HEAD'"
            else:
                out.stdout = "c" * 40 + "\n"
        return out

    return run, state


class FetchIndex(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp()
        self.sleeps = []

    def fetch(self, run, tries=4):
        return g.fetch_index("https://github.com/o/c.git", "main", self.work, run=run, sleep=self.sleeps.append,
                             tries=tries)

    def test_reads_hashes_info_and_commit(self):
        run, state = fake_git(["nix-cache-info", f"{HELD}.narinfo", "nar"])
        hashes, info, commit = self.fetch(run)
        self.assertEqual((hashes, info, commit), ({HELD}, INFO, "c" * 40))
        clone = state["calls"][0]
        for flag in ("--depth", "--filter=blob:none", "--no-checkout", "--single-branch"):
            self.assertIn(flag, clone)
        self.assertEqual(self.sleeps, [])

    def test_a_failed_clone_is_retried_with_backoff(self):
        run, state = fake_git(["nix-cache-info", f"{HELD}.narinfo"], fail_clone=2)
        self.assertEqual(self.fetch(run)[0], {HELD})
        self.assertEqual(state["clones"], 3)
        self.assertEqual(self.sleeps, [g.INDEX_DELAY, g.INDEX_DELAY * 2])

    def test_a_stalled_git_is_a_failed_try_asked_again(self):
        """Runs 50376067131 and 50399926020: in one leg each, a git command of the first try never returned,
        nothing was printed, and the gate was killed at ENSURE_WAIT. Every git command now has a time limit and git's low-speed
        abort; a stall is a failed try, asked again with the backoff."""
        run, state = fake_git(["nix-cache-info", f"{HELD}.narinfo"])
        hung = []

        def stalls_once(cmd, **kw):
            hung.append(kw.get("timeout"))
            if len(hung) == 1:  # the first command, the clone
                raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
            return run(cmd, **kw)
        self.assertEqual(self.fetch(stalls_once)[0], {HELD})
        self.assertEqual(self.sleeps, [g.INDEX_DELAY])
        self.assertTrue(hung and all(t == g.GIT_TIMEOUT for t in hung))
        for c in state["calls"]:
            self.assertIn("http.lowSpeedLimit=1000", c)
            self.assertIn("http.lowSpeedTime=15", c)

    def test_a_git_that_always_stalls_gives_up_and_says_so(self):
        def stalls(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
        with self.assertRaisesRegex(g.Refused, r"did not finish in 30 s"):
            self.fetch(stalls)
        self.assertEqual(len(self.sleeps), g.INDEX_TRIES - 1)

    def test_the_listings_worst_case_fits_the_ensure_wait(self):
        """All four git commands of every try take their whole limit (the first three just finish, rev-parse times
        out), with the backoff between tries: the listing still gives up within LIST_BUDGET, so the gate exits and
        ensure can report it before its own deadline."""
        now = [0.0]
        limits, cmds = [], []

        def slow(cmd, timeout=None, **_):
            limits.append(timeout)
            cmds.append(next(c for c in ("clone", "ls-tree", "cat-file", "rev-parse") if c in cmd))
            now[0] += timeout
            if "rev-parse" in cmd:
                raise subprocess.TimeoutExpired(cmd, timeout)
            return fake_git(["nix-cache-info", f"{HELD}.narinfo"])[0](cmd)

        def sleep(s):
            now[0] += s
        with self.assertRaisesRegex(g.Refused, r"could not list Rime's cache after \d tries in \d+ s"):
            g.fetch_index("https://github.com/o/c.git", "main", self.work, run=slow, sleep=sleep,
                          clock=lambda: now[0])
        self.assertLessEqual(now[0], g.LIST_BUDGET)
        self.assertEqual(cmds[:4], ["clone", "ls-tree", "cat-file", "rev-parse"])
        self.assertTrue(all(0 < t <= g.GIT_TIMEOUT for t in limits))
        self.assertLess(g.LIST_BUDGET + g.STOP_GRACE + 10, g.ENSURE_WAIT)

    def test_a_failed_rev_parse_is_a_failed_try(self):
        run, state = fake_git(["nix-cache-info", f"{HELD}.narinfo"], fail_revparse=1)
        self.assertEqual(self.fetch(run)[2], "c" * 40)
        self.assertEqual((state["clones"], self.sleeps), (2, [g.INDEX_DELAY]))

    def test_git_never_asks_for_credentials(self):
        run, state = fake_git(["nix-cache-info", f"{HELD}.narinfo"])
        self.fetch(run)
        self.assertTrue(state["kw"] and all(kw["env"].get("GIT_TERMINAL_PROMPT") == "0" for kw in state["kw"]))

    def test_real_git_is_killed_at_its_limit(self):
        """Real git against a server that accepts and never answers, with the limit (2 s here) under git's 15 s
        low-speed abort: the kill fires, and neither git nor its https helper is left running."""
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        port = srv.getsockname()[1]
        held = []
        threading.Thread(target=lambda: [held.append(srv.accept()) for _ in range(8)], daemon=True).start()
        saved, g.GIT_TIMEOUT = g.GIT_TIMEOUT, 2.0
        t = time.monotonic()
        try:
            with self.assertRaisesRegex(g.Refused, r"git clone .* did not finish in 2 s"):
                g.fetch_index(f"http://127.0.0.1:{port}/o/c.git", "main", self.work, sleep=self.sleeps.append,
                              tries=1)
        finally:
            g.GIT_TIMEOUT = saved
        self.assertLess(time.monotonic() - t, 2 + g.STOP_GRACE + 3)
        self.assertEqual(alive_with(f"127.0.0.1:{port}"), [])
        srv.close()

    def test_gives_up_after_its_tries(self):
        run, state = fake_git(["nix-cache-info", f"{HELD}.narinfo"], fail_clone=99)
        with self.assertRaises(g.Refused) as e:
            self.fetch(run, tries=3)
        self.assertNotIsInstance(e.exception, g.NotACache)
        self.assertEqual(state["clones"], 3)
        self.assertEqual(len(self.sleeps), 2)

    def test_no_cache_info_is_refused_at_once(self):
        run, state = fake_git([f"{HELD}.narinfo"])
        with self.assertRaises(g.NotACache):
            self.fetch(run)
        self.assertEqual(state["clones"], 1)

    def test_an_empty_index_is_refused_at_once(self):
        # An empty index would answer 404 for every Rime path, so the build would rebuild them all.
        run, state = fake_git(["nix-cache-info", "nar", "index.html"])
        with self.assertRaises(g.NotACache):
            self.fetch(run)
        self.assertEqual(state["clones"], 1)

    def test_a_cache_info_for_another_store_is_refused(self):
        run, _ = fake_git(["nix-cache-info", f"{HELD}.narinfo"], info="StoreDir: /gnu/store\n")
        with self.assertRaises(g.NotACache):
            self.fetch(run)


class Route(unittest.TestCase):
    def setUp(self):
        self.gate = g.Gate(CACHE + "/", {HELD}, INFO, "https://github.com/o/c.git", "c" * 40)

    def test_a_held_narinfo_is_redirected_to_the_cache(self):
        status, headers, body = self.gate.route(f"/{HELD}.narinfo")
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], f"{CACHE}/{HELD}.narinfo")
        self.assertEqual(body, b"")

    def test_a_narinfo_not_held_is_404_here(self):
        for path in (f"/{MISSING}.narinfo", f"/{MISSING}.ls"):
            self.assertEqual(self.gate.route(path)[0], 404, path)

    def test_nars_and_other_paths_are_redirected(self):
        for path in ("/nar/" + "0" * 52 + ".nar.zst", f"/log/{MISSING}-x.drv", "/index.html"):
            status, headers, _ = self.gate.route(path)
            self.assertEqual((status, headers["Location"]), (302, CACHE + path), path)

    def test_the_query_string_is_kept_and_not_matched(self):
        status, headers, _ = self.gate.route(f"/{HELD}.narinfo?x=1")
        self.assertEqual((status, headers["Location"]), (302, f"{CACHE}/{HELD}.narinfo?x=1"))
        self.assertEqual(self.gate.route(f"/{MISSING}.narinfo?x=1")[0], 404)

    def test_cache_info_is_the_caches_own(self):
        status, _, body = self.gate.route("/nix-cache-info")
        self.assertEqual((status, body), (200, INFO.encode()))

    def test_health_counts_what_was_asked(self):
        self.gate.route(f"/{HELD}.narinfo")
        self.gate.route(f"/{MISSING}.narinfo")
        self.gate.route(f"/{MISSING}.narinfo")
        self.gate.route("/nar/x.nar.zst")
        status, _, body = self.gate.route("/_gate/health")
        h = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(h["cache"], CACHE)
        self.assertEqual(h["narinfos"], 1)
        self.assertEqual(h["asked"], {"redirected": 1, "not_held": 2, "other": 1})


class Listen(unittest.TestCase):
    def test_loopback_http_only(self):
        self.assertEqual(g.listen_address("http://127.0.0.1:37515"), ("127.0.0.1", 37515))
        self.assertEqual(g.listen_address("http://localhost:37515/"), ("127.0.0.1", 37515))
        for bad in ("https://127.0.0.1:37515", "http://0.0.0.0:37515", "http://10.0.0.1:37515", "http://127.0.0.1",
                    "http://127.0.0.1:37515/cache", CACHE):
            with self.assertRaises(g.Refused, msg=bad):
                g.listen_address(bad)


class Classify(unittest.TestCase):
    def test_retryable(self):
        cases = {
            "503": GATE_503,
            "503 from the cache itself": CACHE_503,
            "429": dl("error", f"{CACHE}/{HELD}.narinfo", "HTTP error 429"),
            "500": dl("error", f"{GATE}/nar/x.nar.zst", "HTTP error 500"),
            "502": dl("error", f"{CACHE}/nar/x.nar.zst", "HTTP error 502"),
            "connection refused": CONNECT,
            "connection reset": dl("error", f"{CACHE}/nar/x.nar.zst",
                                   "HTTP error 200 (curl error: Recv failure: Connection reset by peer)"),
            "timeout": dl("error", f"{CACHE}/{HELD}.narinfo", "curl error: Timeout was reached"),
            "HTTP/2 stream": dl("error", f"{CACHE}/nar/x.nar.zst",
                                "HTTP error 200 (curl error: Stream error in the HTTP/2 framing layer)"),
            "release asset": dl("error", PREFIXES[2] + "nar-1/x.nar.zst", "HTTP error 503"),
        }
        for name, line in cases.items():
            self.assertEqual(g.classify_download(line, PREFIXES), "transient", name)
            self.assertEqual(g.transient([line], PREFIXES)[0], True, name)

    def test_not_retryable(self):
        cases = {
            "404 on a NAR": [dl("error", f"{CACHE}/nar/x.nar.zst", "HTTP error 404")],
            "403": [dl("error", f"{CACHE}/{HELD}.narinfo", "HTTP error 403")],
            "signature mismatch": [WARN_503, BAD_SIG],
            "build failure": [CANNOT_BUILD],
            "builder failed": [BUILDER],
            "upstream does not serve": ["error: REFUSED: upstream does not serve /nix/store/" + H + "-x\n"],
            "a 503 from somewhere else": [dl("error", "https://cache.nixos.org/" + HELD + ".narinfo",
                                             "HTTP error 503")],
            "unknown download error": [dl("error", f"{CACHE}/{HELD}.narinfo", "file is not a narinfo")],
            "no error line": [WARN_503, "these 3 derivations will be built:\n"],
            "nothing": [],
        }
        for name, lines in cases.items():
            self.assertEqual(g.transient(lines, PREFIXES)[0], False, name)

    def test_a_resumed_upstream_nar_answering_416_is_retried(self):
        self.assertEqual(g.transient(UP_REALISE, UP_PREFIXES), (True, UP_416.rstrip("\n")))

    def test_a_416_is_transient_only_for_a_download_nix_was_resuming(self):
        self.assertFalse(g.transient([UP_416], UP_PREFIXES)[0])  # no resume: a real 416
        other = dl("warning", f"{UPSTREAM}/nar/other.nar.zst", "HTTP error 200 (curl error: Failed sending data to "
                   "the peer); retrying from offset 9 in 50 ms (attempt 1/12)")
        self.assertFalse(g.transient([other, UP_416], UP_PREFIXES)[0])  # another URL was resumed
        self.assertFalse(g.transient([UP_416, UP_RESUME], UP_PREFIXES)[0])  # the resume came after the error

    def test_a_hash_mismatch_after_a_resume_is_never_retried(self):
        mismatch = ("error: NAR hash mismatch in input '/nix/store/8a46mr3apnr7f9yl1mdh96jnasxqs8wn-kwidgetsaddons-"
                    "6.31.0', expected 'sha256-aaaa' but got 'sha256-bbbb'\n")
        self.assertFalse(g.transient(UP_REALISE[:3] + [mismatch] + UP_REALISE[3:], UP_PREFIXES)[0])
        self.assertFalse(g.transient(UP_REALISE[:3] + [BAD_SIG], UP_PREFIXES)[0])

    def test_unrealised_references_alone_never_retry(self):
        self.assertFalse(g.transient(UP_REALISE[3:], UP_PREFIXES)[0])
        self.assertFalse(g.transient([UP_RESUME] + UP_REALISE[3:], UP_PREFIXES)[0])

    def test_upstream_errors_retry_only_when_upstream_is_gated(self):
        up_503 = dl("error", f"{UPSTREAM}/{HELD}.narinfo", "HTTP error 503")
        self.assertTrue(g.transient([up_503], UP_PREFIXES)[0])
        self.assertFalse(g.transient([up_503], PREFIXES)[0])
        self.assertFalse(g.transient(UP_REALISE, PREFIXES)[0])

    def test_a_nar_503_with_nix_follow_ons_is_retried(self):
        self.assertEqual(g.transient(NAR_503, PREFIXES)[0], True)

    def test_cannot_build_is_decided_by_its_reason(self):
        self.assertFalse(g.transient([GATE_503] + BUILD_FAILED, PREFIXES)[0])
        self.assertFalse(g.transient(NAR_503[:-1] + ["       Reason: builder failed with exit code 1.\n"],
                                     PREFIXES)[0])
        self.assertFalse(g.transient(NAR_503[:-1], PREFIXES)[0])  # no Reason line: unknown, not retried
        self.assertFalse(g.transient(BUILD_FAILED, PREFIXES)[0])

    def test_follow_ons_alone_never_retry(self):
        self.assertFalse(g.transient(NAR_503[1:], PREFIXES)[0])
        self.assertFalse(g.transient([WARN_503] + NAR_503[1:], PREFIXES)[0])

    def test_a_build_failure_after_a_transient_download_is_not_retried(self):
        # Every top-level error must be transient: a builder that failed is a real failure.
        self.assertFalse(g.transient([GATE_503, BUILDER], PREFIXES)[0])

    def test_warnings_alone_never_retry(self):
        self.assertFalse(g.transient([WARN_503, WARN_503, CANNOT_BUILD], PREFIXES)[0])

    def test_follow_on_summary_counts_only_with_a_transient_download(self):
        follow = "error: some substitutes for the outputs of derivation '/nix/store/" + H + "-x.drv' failed\n"
        self.assertTrue(g.transient([GATE_503, follow], PREFIXES)[0])
        self.assertFalse(g.transient([follow], PREFIXES)[0])
        self.assertFalse(g.transient([WARN_503, follow], PREFIXES)[0])
        self.assertFalse(g.transient([BAD_SIG, follow], PREFIXES)[0])

    def test_colour_codes_are_ignored(self):
        self.assertTrue(g.transient(["\x1b[31;1merror:\x1b[0m" + GATE_503[len("error:"):]], PREFIXES)[0])

    def test_why_names_the_line(self):
        again, why = g.transient([GATE_503], PREFIXES)
        self.assertTrue(again)
        self.assertIn("HTTP error 503", why)
        again, why = g.transient([BAD_SIG], PREFIXES)
        self.assertFalse(again)
        self.assertIn("signature is not valid", why)


class Prefixes(unittest.TestCase):
    def test_defaults_take_the_upstream_cache_from_the_environment(self):
        a = args(url=[])
        env = {"CACHE_REPO": "AndreNijman/rime-cache", "UPSTREAM_CACHE": UPSTREAM}
        self.assertEqual(g.retry_prefixes(a, env), UP_PREFIXES)
        self.assertEqual(g.retry_prefixes(a, {"CACHE_REPO": "AndreNijman/rime-cache"}), PREFIXES)

    def test_url_replaces_the_defaults(self):
        self.assertEqual(g.retry_prefixes(args(url=["http://x/"]), {"UPSTREAM_CACHE": UPSTREAM}), ["http://x/"])


class Backoff(unittest.TestCase):
    def test_doubles_and_caps(self):
        self.assertEqual([g.backoff(n, rand=lambda: 0.0, base=90) for n in (1, 2, 3, 4, 5)], [90, 180, 360, 600, 600])

    def test_jitter_adds_up_to_half(self):
        self.assertEqual(g.backoff(1, rand=lambda: 1.0, base=90), 135)
        self.assertEqual(g.backoff(9, rand=lambda: 1.0, base=90), 900)


class Retry(unittest.TestCase):
    def go(self, results, tries=4, before=None):
        ran, slept, said, befores = [], [], [], []
        it = iter(results)

        def run(cmd):
            ran.append(cmd)
            return next(it)

        code = g.retry(["nix", "build"], PREFIXES, tries=tries, run=run, sleep=slept.append, rand=lambda: 0.0,
                       before=before or (lambda: befores.append(1)), say=said.append, base=10)
        return code, ran, slept, said, befores

    def test_success_first_time(self):
        code, ran, slept, _, befores = self.go([(0, [])])
        self.assertEqual((code, len(ran), slept, len(befores)), (0, 1, [], 1))

    def test_transient_then_success(self):
        code, ran, slept, said, befores = self.go([(1, [GATE_503]), (1, [CONNECT]), (0, [])])
        self.assertEqual(code, 0)
        self.assertEqual(len(ran), 3)
        self.assertEqual(slept, [10, 20])
        self.assertEqual(len(befores), 3)  # the gate is checked before every try, the first too
        self.assertIn("transient", said[0])

    def test_bounded(self):
        code, ran, slept, said, _ = self.go([(1, [GATE_503])] * 10, tries=3)
        self.assertEqual((code, len(ran), slept), (1, 3, [10, 20]))
        self.assertIn("giving up", said[-1])

    def test_a_real_failure_stops_at_once(self):
        code, ran, slept, _, _ = self.go([(1, [BAD_SIG])])
        self.assertEqual((code, len(ran), slept), (1, 1, []))
        code, ran, slept, _, _ = self.go([(1, [GATE_503]), (1, [BUILDER])])
        self.assertEqual((code, len(ran), slept), (1, 2, [10]))

    def test_the_last_exit_code_is_returned(self):
        self.assertEqual(self.go([(1, [GATE_503]), (100, [GATE_503])], tries=2)[0], 100)
        self.assertEqual(self.go([(100, [BUILDER])])[0], 100)

    def test_a_refusal_before_a_try_stops_without_running_nix(self):
        ran = []

        def before():
            raise g.Refused("gate down")

        with self.assertRaises(g.Refused):
            g.retry(["nix"], PREFIXES, run=lambda c: ran.append(c) or (0, []), sleep=lambda s: None, before=before)
        self.assertEqual(ran, [])


def args(**kw):
    a = types.SimpleNamespace(gate=GATE, cache=CACHE, index_repo="https://github.com/o/c.git", branch="main",
                              state=tempfile.mkdtemp(), wait=3.0)
    a.__dict__.update(kw)
    return a


def alive(pid):
    """A process that exists and is not a zombie (an orphan's zombie may wait for a reaper that never comes)."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def alive_with(text):
    """The live processes whose command line contains `text`."""
    out = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                if text.encode() in f.read() and alive(pid):
                    out.append(pid)
        except OSError:
            pass
    return out


def wait_until(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


class RunBounded(unittest.TestCase):
    def test_a_command_past_its_time_is_killed_with_what_it_started(self):
        """git clone runs git-remote-https, which holds the pipes: killing only git would leave subprocess waiting."""
        t = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            g.run_bounded(["sh", "-c", "sleep 12 & sleep 12"], timeout=0.5)
        self.assertLess(time.monotonic() - t, 10)
        self.assertEqual(g._GROUPS, set())
        r = g.run_bounded(["sh", "-c", "echo out; echo err >&2; exit 3"])
        self.assertEqual((r.returncode, r.stdout, r.stderr), (3, "out\n", "err\n"))


    def test_a_process_that_left_the_group_is_not_waited_for(self):
        """It keeps the pipes open after the group is killed: waited for STOP_GRACE s, not until it exits."""
        pidfile = os.path.join(tempfile.mkdtemp(), "pid")
        escape = f"import os, time; os.setsid(); open({pidfile!r}, 'w').write(str(os.getpid())); time.sleep(25)"
        saved, g.STOP_GRACE = g.STOP_GRACE, 1.0
        t = time.monotonic()
        try:
            with self.assertRaises(subprocess.TimeoutExpired):
                g.run_bounded(["sh", "-c", f'"{sys.executable}" -c "{escape}" & sleep 25'], timeout=0.5)
            self.assertLess(time.monotonic() - t, 0.5 + 1.0 + 5)
        finally:
            g.STOP_GRACE = saved
            if wait_until(lambda: os.path.exists(pidfile), 5):
                os.kill(int(open(pidfile).read()), signal.SIGKILL)


class Stop(unittest.TestCase):
    def test_term_first_then_kill(self):
        polite, stubborn = FakeChild(), FakeChild(ignores_term=True)
        g.stop(polite, grace=0)
        g.stop(stubborn, grace=0)
        self.assertEqual((polite.terminated, polite.killed), (True, False))
        self.assertEqual((stubborn.terminated, stubborn.killed), (True, True))

    def test_a_stopped_gate_takes_its_git_with_it(self):
        """The gate runs git in a session of its own (run_bounded), out of reach of a signal to the gate: stopped,
        the gate kills those groups itself. Here a real gate process stands in its git with a shell and its child."""
        d = tempfile.mkdtemp()
        pids = os.path.join(d, "pids")
        script = (f"import importlib.util, signal, sys; s = importlib.util.spec_from_file_location('cg', {_path!r}); "
                  f"g = importlib.util.module_from_spec(s); s.loader.exec_module(g); "
                  f"signal.signal(signal.SIGTERM, g._stop); "
                  f"g.run_bounded(['sh', '-c', 'sleep 30 & echo $$ $! > {pids}.tmp; mv {pids}.tmp {pids}; wait'], "
                  f"timeout=60)")
        gate = subprocess.Popen([sys.executable, "-c", script], start_new_session=True)
        try:
            self.assertTrue(wait_until(lambda: os.path.exists(pids)), "the stand-in git did not start")
            tree = open(pids).read().split()
            self.assertTrue(all(alive(p) for p in tree))
            g.stop(gate)
            self.assertNotEqual(gate.returncode, -signal.SIGKILL, "the gate ignored TERM and was killed")
            self.assertTrue(wait_until(lambda: not any(alive(p) for p in tree)), f"still running: {tree}")
        finally:
            if gate.poll() is None:
                gate.kill()


class Serve(unittest.TestCase):
    def test_the_gate_says_what_it_lists_before_listing(self):
        """The log ensure reports is never empty: runs 50376067131 and 50399926020 reported nothing at all."""
        import contextlib, io
        saved = g.fetch_index
        g.fetch_index = lambda *a, **k: (_ for _ in ()).throw(g.Refused("could not list"))
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err), self.assertRaises(g.Refused):
                g.serve(args())
            handler = signal.getsignal(signal.SIGTERM)
        finally:
            g.fetch_index = saved
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
        self.assertIn("cache_gate: listing https://github.com/o/c.git main", err.getvalue())
        self.assertIs(handler, g._stop, "a stopped gate would leave its git running")


class Main(unittest.TestCase):
    def test_not_a_cache_has_its_own_exit_status(self):
        import contextlib, io
        saved = g.fetch_index
        g.fetch_index = lambda *a, **k: (_ for _ in ()).throw(g.NotACache("holds no narinfo"))
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                code = g.main(["serve", "--gate", GATE, "--cache", CACHE, "--index-repo", "https://github.com/o/c.git"])
        finally:
            g.fetch_index = saved
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
        self.assertEqual(code, g.EXIT_NOT_A_CACHE)
        self.assertNotEqual(g.EXIT_NOT_A_CACHE, 1)


class FakeChild:
    pid = 4242

    def __init__(self, exits=None, ignores_term=False):
        self.exits, self.killed, self.terminated, self.ignores_term = exits, False, False, ignores_term

    def poll(self):
        return self.exits

    def terminate(self):
        self.terminated = True
        if not self.ignores_term:
            self.exits = -signal.SIGTERM

    def kill(self):
        self.killed, self.exits = True, -signal.SIGKILL

    def wait(self, timeout=None):
        if self.exits is None:
            raise subprocess.TimeoutExpired("gate", timeout)
        return self.exits


class Ensure(unittest.TestCase):
    def test_ensure_writes_nothing_to_stdout(self):
        # `retry --ensure -- nix build --print-out-paths ... > outs` hands the build's stdout to the file: a status line
        # there was read as a store path (nix-release run 49304964566). Both ways ensure succeeds stay off stdout.
        import contextlib, io
        ok = {"cache": CACHE, "narinfos": 3725, "commit": "c" * 40}
        for answers in ([ok], [None, None, {"cache": CACHE, "narinfos": 5}]):
            it, clock = iter(answers), iter(range(100))
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(g.ensure(args(), popen=lambda *a, **k: FakeChild(), sleep=lambda s: None,
                                          clock=lambda: next(clock), ask=lambda u: next(it)), 0)
            self.assertEqual(out.getvalue(), "")
            self.assertIn("cache_gate: ", err.getvalue())

    def test_an_answering_gate_is_left_alone(self):
        spawned = []
        ok = {"cache": CACHE, "narinfos": 3725, "commit": "c" * 40}
        self.assertEqual(g.ensure(args(), popen=lambda *a, **k: spawned.append(a), ask=lambda u: ok), 0)
        self.assertEqual(spawned, [])

    def test_a_gate_for_another_cache_is_refused(self):
        with self.assertRaises(g.Refused):
            g.ensure(args(), popen=lambda *a, **k: FakeChild(), ask=lambda u: {"cache": "http://x", "narinfos": 9})

    def test_starts_one_detached_and_waits_for_it(self):
        answers = iter([None, None, {"cache": CACHE, "narinfos": 5}])
        spawned = []

        def popen(cmd, **kw):
            spawned.append((cmd, kw))
            return FakeChild()

        clock = iter(range(100))
        self.assertEqual(g.ensure(args(), popen=popen, sleep=lambda s: None, clock=lambda: next(clock),
                                  ask=lambda u: next(answers)), 0)
        cmd, kw = spawned[0]
        self.assertIn("serve", cmd)
        self.assertTrue(kw["start_new_session"])

    def test_a_gate_that_never_answers_is_killed_and_refused(self):
        child = FakeChild()
        clock = iter(range(100))
        with self.assertRaises(g.Refused):
            g.ensure(args(wait=3), popen=lambda *a, **k: child, sleep=lambda s: None, clock=lambda: next(clock),
                     ask=lambda u: None)
        self.assertTrue(child.terminated)

    def test_a_gate_that_exits_is_refused(self):
        clock = iter(range(100))
        with self.assertRaises(g.Refused):
            g.ensure(args(wait=200), popen=lambda *a, **k: FakeChild(exits=1), sleep=lambda s: None,
                     clock=lambda: next(clock), ask=lambda u: None)

    def spawner(self, children, said=b""):
        spawned = []

        def popen(cmd, stdout=None, **kw):
            if said:
                stdout.write(said)
            spawned.append(cmd)
            return children[len(spawned) - 1]
        return popen, spawned

    def test_a_start_that_died_is_started_again(self):
        """A start that exits before it answers (its listing gave up, its port was taken) is started again, within
        the same deadline, at most ENSURE_STARTS starts."""
        answers = iter([None, None, None, {"cache": CACHE, "narinfos": 5}])
        popen, spawned = self.spawner([FakeChild(exits=1), FakeChild()])
        clock = iter(range(100))
        self.assertEqual(g.ensure(args(wait=200), popen=popen, sleep=lambda s: None, clock=lambda: next(clock),
                                  ask=lambda u: next(answers)), 0)
        self.assertEqual(len(spawned), 2)

    def test_the_starts_are_bounded_and_the_refusal_says_why(self):
        a = args(wait=200)
        popen, spawned = self.spawner([FakeChild(exits=1) for _ in range(9)], said=b"Traceback: OSError 98\n")
        clock = iter(range(100))
        with self.assertRaises(g.Refused) as e:
            g.ensure(a, popen=popen, sleep=lambda s: None, clock=lambda: next(clock), ask=lambda u: None)
        self.assertEqual(len(spawned), g.ENSURE_STARTS)
        msg = str(e.exception)
        self.assertEqual(msg.count("exited with status 1"), g.ENSURE_STARTS)
        self.assertIn("Traceback: OSError 98", msg)
        self.assertIn(f"--- start {g.ENSURE_STARTS} of at most {g.ENSURE_STARTS}", msg)

    def test_a_gate_for_another_cache_answering_while_waiting_is_refused(self):
        """The wait loop's own check, not only the one before the start: a gate that comes up for another cache is
        not ours, and Nix must not be pointed at it."""
        child = FakeChild()
        answers = iter([None, None, {"cache": "http://elsewhere", "narinfos": 9}])
        clock = iter(range(100))
        with self.assertRaisesRegex(g.Refused, "something else answers"):
            g.ensure(args(), popen=lambda *a, **k: child, sleep=lambda s: None, clock=lambda: next(clock),
                     ask=lambda u: next(answers))
        self.assertTrue(child.terminated)

    def test_a_gate_without_narinfos_answering_while_waiting_is_not_taken(self):
        child = FakeChild()
        clock = iter(range(100))
        with self.assertRaisesRegex(g.Refused, "something else answers"):
            g.ensure(args(), popen=lambda *a, **k: child, sleep=lambda s: None, clock=lambda: next(clock),
                     ask=lambda u, it=iter([None, {"cache": CACHE, "narinfos": 0}]): next(it))

    def test_a_repository_that_is_not_a_cache_is_not_started_again(self):
        popen, spawned = self.spawner([FakeChild(exits=g.EXIT_NOT_A_CACHE) for _ in range(3)])
        clock = iter(range(100))
        with self.assertRaisesRegex(g.Refused, "not started again: the repository is not a binary cache"):
            g.ensure(args(wait=200), popen=popen, sleep=lambda s: None, clock=lambda: next(clock),
                     ask=lambda u: None)
        self.assertEqual(len(spawned), 1)

    def test_no_start_with_too_little_time_left(self):
        popen, spawned = self.spawner([FakeChild(exits=1) for _ in range(3)])
        clock = iter(range(100))
        with self.assertRaisesRegex(g.Refused, r"not started again: \d+ s of the 30 s left, under the 40 s"):
            g.ensure(args(wait=30), popen=popen, sleep=lambda s: None, clock=lambda: next(clock),
                     ask=lambda u: None)
        self.assertEqual(len(spawned), 1)

    def test_a_start_that_answers_puts_what_the_gate_said_in_the_job_log(self):
        """Only what this call's starts wrote: the log is appended to by every ensure of the job."""
        import contextlib, io
        a = args()
        with open(os.path.join(a.state, "cache-gate.log"), "w") as f:
            f.write("an earlier start's line\n")
        answers = iter([None, None, {"cache": CACHE, "narinfos": 5}])
        popen, _ = self.spawner([FakeChild()], said=b"cache_gate: listing again in 5 s\n")
        clock = iter(range(100))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(g.ensure(a, popen=popen, sleep=lambda s: None, clock=lambda: next(clock),
                                      ask=lambda u: next(answers)), 0)
        self.assertIn("cache_gate: listing again in 5 s", err.getvalue())
        self.assertNotIn("an earlier start's line", err.getvalue())

    def test_a_start_that_never_answers_is_killed_and_reported(self):
        child = FakeChild()
        popen, spawned = self.spawner([child, FakeChild()], said=b"cache_gate: listing x main\n")
        clock = iter(range(100))
        with self.assertRaises(g.Refused) as e:
            g.ensure(args(wait=5), popen=popen, sleep=lambda s: None, clock=lambda: next(clock), ask=lambda u: None)
        self.assertTrue(child.terminated)
        self.assertEqual(len(spawned), 1)
        self.assertIn("still running after 5 s without answering; stopped", str(e.exception))
        self.assertIn("cache_gate: listing x main", str(e.exception))


class Require(unittest.TestCase):
    def test_answers_or_refuses(self):
        self.assertEqual(g.require(args(), ask=lambda u: {"cache": CACHE, "narinfos": 1}), 0)
        for h in (None, {"cache": CACHE, "narinfos": 0}, {"cache": "http://elsewhere", "narinfos": 9}):
            with self.assertRaises(g.Refused, msg=str(h)):
                g.require(args(), ask=lambda u, h=h: h)


class Command(unittest.TestCase):
    """The command line, end to end in a subprocess (no gate is running, so a check refuses)."""

    def run_tool(self, *argv, env=None):
        e = {k: v for k, v in os.environ.items() if k not in ("RIME_CACHE_GATE", "CACHE_URL", "CACHE_REPO")}
        e.update(env or {})
        return subprocess.run(["python3", _path, *argv], capture_output=True, text=True, env=e, timeout=60)

    def test_retry_without_a_command_is_refused(self):
        r = self.run_tool("retry", "--url", "http://x/", "--")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no command", r.stderr)

    def test_retry_refuses_to_run_nix_when_the_gate_does_not_answer(self):
        mark = os.path.join(tempfile.mkdtemp(), "ran")
        r = self.run_tool("retry", "--", "touch", mark,
                          env={"RIME_CACHE_GATE": "http://127.0.0.1:9", "CACHE_URL": CACHE})
        self.assertEqual(r.returncode, 1)
        self.assertIn("does not answer", r.stderr)
        self.assertFalse(os.path.exists(mark))

    def test_retry_passes_the_exit_code_through(self):
        r = self.run_tool("retry", "--url", "http://x/", "--", "sh", "-c", "exit 7")
        self.assertEqual(r.returncode, 7)


if __name__ == "__main__":
    unittest.main()
