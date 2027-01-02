#!/usr/bin/env python3
"""rime-nix-release: the release side of Rime OS on NixOS (docs/nixos/updates-and-release.md, D6).

One tool, every step of the pipeline, so CI and the local stand-in run the same code:

  closure      build host: closure.json for the variant toplevels (narHash, references, bootspec)
  split        build host: which paths the upstream cache already serves with the same narHash
  export       build host (S3 backend, not used by the workflow): Rime's own paths as a `nix-store --export` stream, the artifact
  stage        build host (GitHub backend): Rime's own paths as an unsigned file:// binary cache, the artifact
  fill         publish job: verify + copy upstream paths, import + bind the artifact, copy to the
               cache, sign every narinfo (idempotent: only missing paths are uploaded)
  check-public publish job: read the closure back from the PUBLIC cache URL, anonymously
  manifest     build the canonical release manifest (§3.1)
  validate     §3.2, on any manifest file
  verify       the self-check: verify a pushed object the way rime trust does (verify.rs port)
  channels     write the next channel document (set / refresh), check a live one
  check-public-github  the same for the GitHub backend (Pages narinfos, release-asset NARs, upstream paths)
  publish      the whole publish job in the fixed order of §3.3 and §6.3 (--backend github, the production
               cache: narinfos on GitHub Pages, NARs as release assets; or --backend s3, the fallback)
  consume      a reference consumer: what a client does with a published release

Python standard library only; external programs: nix, nix-store, skopeo, cosign, openssl.
Nothing here holds a key: secrets arrive as file paths and environment variables.
"""

import argparse
import base64
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

MEDIA_RELEASE = "application/vnd.rimeos.nix-release.v1+json"
MEDIA_CHANNELS = "application/vnd.rimeos.nix-channels.v1+json"
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
# Not application/vnd.oci.empty.v1+json: `skopeo inspect --format {{.Digest}}`, which is how the client resolves a
# tag (verify::resolve), refuses an artifact with the empty config ("unsupported image-specific operation on
# artifact"). Checked with skopeo 1.24.1; see docs §3.3.
OCI_CONFIG = "application/vnd.oci.image.config.v1+json"
SIG_LAYER = "application/vnd.dev.cosign.simplesigning.v1+json"
ANN_SIG = "dev.cosignproject.cosign/signature"
ANN_CERT = "dev.sigstore.cosign/certificate"
ANN_CHAIN = "dev.sigstore.cosign/chain"

NIX_SIGNER = "https://github.com/AndreNijman/rime-os/.github/workflows/nix-release.yml@refs/heads/main"
ISSUER = "https://token.actions.githubusercontent.com"
CHANNELS = ("stable", "candidate", "beta", "edge")
CHANNELS_TAG = "nix-channels"
DOC_LIFETIME = 14 * 86400
DOC_MIN_LEFT = 7 * 86400
STORE_DIR = "/nix/store"
NIX32 = "0123456789abcdfghijklmnpqrsvwxyz"
STORE_PATH_RE = re.compile(r"^/nix/store/[" + NIX32 + r"]{32}-[A-Za-z0-9+\-._?=]{1,211}$")
RELEASE_RE = re.compile(r"^([0-9]{4})\.([0-9]{2})\.([0-9]{2})(?:\.([2-9]|[1-9][0-9]+))?$")
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
KEY_RE = re.compile(r"^[A-Za-z0-9._-]+:[A-Za-z0-9+/]+={0,2}$")

# Every binary-cache read: no narinfo answer is remembered between calls. Nix keeps positive lookups for 30 days by
# default, which would let a check read a narinfo that was deleted or rewritten after the first lookup.
FRESH = ["--option", "narinfo-cache-positive-ttl", "0", "--option", "narinfo-cache-negative-ttl", "0"]
# A query, never a fetch: with a substituter configured (the release jobs trust Rime's cache), Nix 2.35 answers a path
# the queried store lacks with "will be fetched" from that substituter, not "don't know how to build", and the
# missing-path parser cannot tell it from a failure.
QUERY_ONLY = ["--option", "substitute", "false"]
NIX = ["nix", "--extra-experimental-features", "nix-command"]


class Refused(Exception):
    """A release step that must stop the release. The message is what the log says."""


def log(msg):
    print(f"rime-nix-release: {msg}", file=sys.stderr, flush=True)


# ── small pure helpers ─────────────────────────────────────────────────────────────────────────────────────────────

def canonical(obj):
    """§3.1: UTF-8, keys sorted, no insignificant whitespace."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def nix32_decode(s):
    """Nix's base-32 (the `sha256:<52 chars>` form) to bytes; the inverse of printHash32."""
    n_bytes = len(s) * 5 // 8
    out = bytearray(n_bytes)
    for n in range(len(s)):
        c = s[len(s) - n - 1]
        d = NIX32.find(c)
        if d < 0:
            raise ValueError(f"not a nix32 character: {c!r}")
        b = n * 5
        i, j = divmod(b, 8)
        out[i] |= (d << j) & 0xFF
        carry = d >> (8 - j)
        if i + 1 < n_bytes:
            out[i + 1] |= carry
        elif carry:
            raise ValueError("nix32 string has bits past its length")
    return bytes(out)


def sri(h):
    """Normalise every narHash form Nix prints to SRI `sha256-<base64>`; ValueError if it is not a sha256."""
    if isinstance(h, dict):  # Nix's structured hash form
        if h.get("algorithm") != "sha256":
            raise ValueError(f"not a sha256 hash: {h!r}")
        fmt, val = h.get("format"), h.get("hash", "")
        if fmt == "base64":
            raw = base64.b64decode(val, validate=True)
        elif fmt == "nix32":
            raw = nix32_decode(val)
        elif fmt == "base16":
            raw = bytes.fromhex(val)
        else:
            raise ValueError(f"unknown hash format {fmt!r}")
    elif isinstance(h, str) and h.startswith("sha256-"):
        raw = base64.b64decode(h[7:], validate=True)
    elif isinstance(h, str) and h.startswith("sha256:"):
        v = h[7:]
        raw = bytes.fromhex(v) if len(v) == 64 else nix32_decode(v)
    else:
        raise ValueError(f"not a sha256 hash: {h!r}")
    if len(raw) != 32:
        raise ValueError(f"hash is {len(raw)} bytes, not 32: {h!r}")
    return "sha256-" + base64.b64encode(raw).decode()


def parse_release(rid):
    m = RELEASE_RE.match(rid or "")
    if not m:
        raise ValueError(f"not a release ID: {rid!r}")
    y, mo, d, n = m.groups()
    return (int(y), int(mo), int(d), int(n) if n else 1)


def valid_store_path(p):
    return isinstance(p, str) and bool(STORE_PATH_RE.match(p)) and not p.split("-", 1)[1].startswith(".")


def store_path_of(p):
    """The store path a file inside the store belongs to (/nix/store/x-linux/bzImage -> /nix/store/x-linux)."""
    parts = p.split("/")
    if len(parts) < 4 or "/".join(parts[:3]) != STORE_DIR:
        raise ValueError(f"not inside {STORE_DIR}: {p}")
    return "/".join(parts[:4])


def valid_key(k):
    if not isinstance(k, str) or not KEY_RE.match(k):
        return False
    try:
        return len(base64.b64decode(k.split(":", 1)[1], validate=True)) == 32
    except ValueError:
        return False


def repo_of(ref):
    """verify.rs repo_of: drop @digest, and a :tag only when the colon is after the last slash (a port stays)."""
    head = ref.split("@", 1)[0]
    if ":" in head and head.rfind(":") > head.rfind("/"):
        return head.rsplit(":", 1)[0]
    return head


def topo_order(paths, refs):
    """Dependencies first (nix-store --import and binary caches need a path's references before the path)."""
    want = set(paths)
    order, state = [], {}
    for start in sorted(want):
        stack = [(start, iter(sorted(r for r in refs.get(start, []) if r in want and r != start)))]
        if state.get(start):
            continue
        state[start] = 1
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                stack.pop()
                state[node] = 2
                order.append(node)
            elif not state.get(nxt):
                state[nxt] = 1
                stack.append((nxt, iter(sorted(r for r in refs.get(nxt, []) if r in want and r != nxt))))
            elif state[nxt] == 1:
                raise Refused(f"reference cycle through {nxt}")
    return order


def closure_of(start, refs):
    seen, todo = set(), [start]
    while todo:
        p = todo.pop()
        if p in seen:
            continue
        seen.add(p)
        todo.extend(refs.get(p, []))
    return seen


# ── running programs ───────────────────────────────────────────────────────────────────────────────────────────────

def run(cmd, *, data=None, check=True, env=None, stdout=subprocess.PIPE, quiet=False):
    if not quiet:
        log("$ " + " ".join(cmd if len(cmd) < 14 else cmd[:12] + [f"... ({len(cmd) - 12} more)"]))
    p = subprocess.run(cmd, input=data, stdout=stdout, stderr=subprocess.PIPE, env=env)
    if check and p.returncode != 0:
        what = " ".join(c for c in cmd[:8] if not c.startswith("-") and c != "nix-command" and "=" not in c)[:120]
        raise Refused(f"{what} failed ({p.returncode}): "
                      f"{p.stderr.decode(errors='replace').strip()[-2000:]}")
    return p


def nix_path_info(paths, store=None, recursive=False, connections=None):
    """{path: info|None}; info = nar_hash (SRI), nar_size, file_size (binary caches), references, signatures, url.
    `connections`: Nix's http-connections for this query (its default is 25 at once)."""
    if not paths:
        return {}
    out = {}
    paths = list(paths)
    for i in range(0, len(paths), 500):
        raw = _path_info_chunk(paths[i:i + 500], store, recursive, out, connections)
        if isinstance(raw, list):  # Nix < 2.19
            raw = {e["path"]: (None if e.get("valid") is False else e) for e in raw}
        for path, info in raw.items():
            if info is None:
                out[path] = None
                continue
            refs = info.get("references", [])
            out[path] = {
                "nar_hash": sri(info["narHash"]),
                "nar_size": int(info["narSize"]),
                "file_size": int(info["downloadSize"]) if info.get("downloadSize") is not None else None,
                "references": sorted(r if r.startswith("/") else f"{STORE_DIR}/{r}" for r in refs),
                "signatures": info.get("signatures", []),
                "url": info.get("url"),
            }
        for path in paths[i:i + 500]:
            out.setdefault(path, None)
    return out


def _path_info_chunk(chunk, store, recursive, out, connections=None):
    """One `nix path-info --json` call. Nix 2.35 does not answer `null` for a path the store lacks: it fails with
    "don't know how to build these paths:" and lists them. Those are recorded as missing (None in `out`) and the
    call is repeated without them; any other failure, or a listed path that was not asked about, is a refusal."""
    chunk = list(chunk)
    while chunk:
        cmd = NIX + ["path-info", "--json"] + FRESH + QUERY_ONLY + (["--store", store] if store else []) \
            + (["--option", "http-connections", str(connections)] if connections else []) \
            + (["-r"] if recursive else []) + chunk
        p = run(cmd, check=False, quiet=True)
        if p.returncode == 0:
            try:
                raw = json.loads(p.stdout or b"null")
            except json.JSONDecodeError:
                raw = None
            if raw is not None:
                return raw
        err = p.stderr.decode(errors="replace")
        absent = missing_from_error(err)
        if recursive or not absent or not absent <= set(chunk):
            raise Refused(f"nix path-info failed ({p.returncode}): {err[-1500:]}")
        for path in absent:
            out[path] = None
        chunk = [c for c in chunk if c not in absent]
    return {}


def missing_from_error(err):
    """The store paths Nix lists after "don't know how to build these paths:" (indented, one per line)."""
    lines = err.splitlines()
    for n, line in enumerate(lines):
        if "don't know how to build these paths" in line:
            found = set()
            for nxt in lines[n + 1:]:
                m = re.match(r"^\s+(/nix/store/[0-9a-z]{32}-\S+)\s*$", nxt)
                if not m:
                    break
                found.add(m.group(1))
            return found
    return set()


# The zstd level of the Rime cache's NARs (`stage`); delta.md §8 measured it against level 3.
STAGE_LEVEL = 19
# `stage --test-stage-level N` stages at another level: VM tests only (update-e2e: level 19 in a 4-core VM was ~12
# min per release). A release never passes it: check_workflow.py refuses it in every release workflow (TEST_ONLY).
TEST_STAGE_LEVELS = range(1, STAGE_LEVEL + 1)


def store_url(base, **params):
    sep = "&" if "?" in base else "?"
    extra = "&".join(f"{k.replace('_', '-')}={v}" for k, v in params.items())
    return base + (sep + extra if extra else "")


# ── build host: closure, split, export ────────────────────────────────────────────────────────────────────────────

def read_boot(toplevel):
    """The variant's boot block from its bootspec (boot.json, org.nixos.bootspec.v1) and kernel-modules link."""
    with open(os.path.join(toplevel, "boot.json")) as f:
        spec = json.load(f)["org.nixos.bootspec.v1"]
    return {
        "kernel": store_path_of(spec["kernel"]),
        "initrd": store_path_of(spec["initrd"]),
        "kernel_modules": store_path_of(os.path.realpath(os.path.join(toplevel, "kernel-modules"))),
        "kernel_params": list(spec.get("kernelParams", [])),
    }


def cmd_closure(a):
    variants = {}
    for v in a.variant:
        name, top = v.split("=", 1)
        top = os.path.realpath(top)
        variants[name] = {"toplevel": top, "boot": read_boot(top)}
    cat = [os.path.realpath(p) for p in a.catalogue_out]
    # --root: the base job's shared builds (nix-release.yml), which are no variant of their own. `merge` keeps only
    # what a variant or a catalogue app reaches, so a build-time path among them is never published.
    extra = [os.path.realpath(p) for p in getattr(a, "root", None) or []]
    # --roots-file: `nix build --print-out-paths` captured to a file. Every line must be a store path as written: a
    # line of anything else that wrote to the same stdout (the cache gate's status line did, run 49304964566) must not
    # reach Nix as a relative path.
    for f in getattr(a, "roots_file", None) or []:
        with open(f) as fh:
            for i, ln in enumerate(fh.read().splitlines(), 1):
                if not valid_store_path(ln):
                    raise Refused(f"{f} line {i} is not a store path: {ln[:120]!r}")
                extra.append(ln)
    bad = [p for p in extra + cat if not valid_store_path(p)]
    if bad:
        raise Refused(f"not store paths: {bad[:5]}")
    roots = [v["toplevel"] for v in variants.values()] + cat + extra
    if not roots:
        raise Refused("closure needs at least one --variant, --catalogue-out or --root")
    info = nix_path_info(roots, recursive=True)
    missing = [p for p, i in info.items() if i is None]
    if missing:
        raise Refused(f"not valid in the local store: {missing[:5]}")
    doc = {
        "schema": 1,
        "variants": variants,
        "catalogue_outs": sorted(set(cat)),
        "paths": {p: {k: i[k] for k in ("nar_hash", "nar_size", "references")} for p, i in sorted(info.items())},
    }
    if extra:
        doc["roots"] = sorted(set(extra))
    if getattr(a, "plan", None):
        # The base job uploads its stage as a workflow artifact before any variant is merged: R14 holds there too.
        refuse_non_redistributable(doc, load_json(a.plan))
    for name, v in variants.items():
        clo = closure_of(v["toplevel"], {p: i["references"] for p, i in doc["paths"].items()})
        for k in ("kernel", "initrd", "kernel_modules"):
            if v["boot"][k] not in clo:
                raise Refused(f"{name}: boot.{k} {v['boot'][k]} is not in the toplevel's closure")
    write_json(a.out, doc)
    log(f"closure: {len(doc['paths'])} paths, variants {sorted(variants)}")


# How often split asks upstream again about the references of upstream paths that looked unserved, and how long it
# waits first (seconds, times the round). A single lookup can miss a path upstream serves (a query that failed or
# timed out answers like a missing path); every round that finds nothing more counts against the limit, and no split
# asks more than SPLIT_ROUNDS times in all (a round that finds something resets only the first count).
SPLIT_RECHECKS = 3
SPLIT_ROUNDS = 10
SPLIT_RECHECK_WAIT = 20


def cmd_split(a):
    clo = load_json(a.closure)
    paths = sorted(clo["paths"])
    up_set = set()

    def served(info, p):
        # Same path, different narHash upstream: this build host built it itself, non-reproducibly. It is treated as
        # a Rime path, so closure.json, the cache and the manifest agree (§6.3).
        return info is not None and info["nar_hash"] == clo["paths"][p]["nar_hash"]

    def unserved_refs():
        return sorted({r for p in up_set for r in clo["paths"][p]["references"] if r not in up_set})

    if a.upstream:
        up = nix_path_info(paths, store=a.upstream)
        up_set = {p for p in paths if served(up.get(p), p)}
        misses = rounds = 0
        while (gaps := unserved_refs()) and misses < SPLIT_RECHECKS and rounds < SPLIT_ROUNDS:
            misses, rounds = misses + 1, rounds + 1
            log(f"split: upstream paths reference {len(gaps)} paths the first answer said upstream lacks; "
                f"asking again (try {misses} of {SPLIT_RECHECKS}, round {rounds} of {SPLIT_ROUNDS})")
            time.sleep(SPLIT_RECHECK_WAIT * misses)
            try:
                again = nix_path_info(gaps, store=a.upstream)
            except Refused as e:  # a failed query (HTTP error, timeout) is one more miss, not the end of the split
                log(f"split: the query failed: {str(e)[-300:]}")
                continue
            found = {g for g in gaps if served(again.get(g), g)}
            if found:
                log(f"split: upstream does serve {len(found)} of them")
                up_set |= found
                misses = 0
    # An upstream path's references are upstream paths; anything else means the upstream answer is inconsistent.
    for r in unserved_refs():
        p = next(p for p in sorted(up_set) if r in clo["paths"][p]["references"])
        raise Refused(f"upstream path {p} references {r}, which upstream does not serve")
    upstream = [p for p in paths if p in up_set]
    rime = [p for p in paths if p not in up_set]
    write_json(a.out, {"upstream": upstream, "rime": rime})
    log(f"split: {len(upstream)} upstream, {len(rime)} Rime-built")


def cmd_export(a):
    clo = load_json(a.closure)
    split = load_json(a.split)
    os.makedirs(a.out, exist_ok=True)
    refs = {p: i["references"] for p, i in clo["paths"].items()}
    order = topo_order(split["rime"], refs)
    with open(os.path.join(a.out, "rime.export"), "wb") as f:
        if order:
            run(["nix-store", "--export"] + order, stdout=f)
    shutil.copy(a.closure, os.path.join(a.out, "closure.json"))
    shutil.copy(a.split, os.path.join(a.out, "split.json"))
    log(f"export: {len(order)} Rime paths to {a.out}")


# ── publish job: fill, check-public ────────────────────────────────────────────────────────────────────────────────

def load_artifact(d):
    clo = load_json(os.path.join(d, "closure.json"))
    split = load_json(os.path.join(d, "split.json"))
    allp = set(clo["paths"])
    if set(split["upstream"]) | set(split["rime"]) != allp or set(split["upstream"]) & set(split["rime"]):
        raise Refused("split.json does not partition closure.json")
    for p, i in clo["paths"].items():
        if not valid_store_path(p):
            raise Refused(f"closure.json: not a store path: {p!r}")
        sri(i["nar_hash"])
        for r in i["references"]:
            if r not in allp:
                raise Refused(f"closure.json is not closed: {p} -> {r}")
    return clo, split


def fill(artifact, cache, secret_key_file, upstream, upstream_keys, report=None):
    """§6.3 step 2. Returns {"uploaded": n, "already": n}."""
    clo, split = load_artifact(artifact)
    up_paths, rime_paths = split["upstream"], split["rime"]
    trusted = " ".join(upstream_keys)

    if up_paths:
        if not upstream or not upstream_keys:
            raise Refused("the closure has upstream paths but no upstream cache or key was given")
        # Same narHash as the build host saw, and a signature by a key we name. Then the copy itself enforces the
        # key again (require-sigs), so this is not a check-then-use gap.
        up = nix_path_info(up_paths, store=upstream)
        for p in up_paths:
            if up.get(p) is None or up[p]["nar_hash"] != clo["paths"][p]["nar_hash"]:
                raise Refused(f"upstream no longer serves {p} with the narHash closure.json names")
        run(NIX + ["store", "verify", "--store", upstream, "--no-contents", "--sigs-needed", "1",
                   "--trusted-public-keys", trusted] + FRESH + up_paths)
        run(NIX + ["copy", "--from", upstream, "--option", "require-sigs", "true",
                   "--option", "trusted-public-keys", trusted] + FRESH + up_paths)

    if rime_paths:
        with open(os.path.join(artifact, "rime.export"), "rb") as f:
            run(["nix-store", "--import"], data=f.read())

    # Bind what is now in the local store to closure.json: an artifact changed in transit is refused here.
    local = nix_path_info(sorted(clo["paths"]))
    for p, want in clo["paths"].items():
        got = local.get(p)
        if got is None:
            raise Refused(f"{p} is not in the local store after import")
        if got["nar_hash"] != want["nar_hash"] or got["nar_size"] != want["nar_size"] \
                or sorted(got["references"]) != sorted(want["references"]):
            raise Refused(f"{p}: the imported path is not the one closure.json names "
                          f"(narHash {got['nar_hash']} != {want['nar_hash']})")

    ensure_cache_info(cache)
    there = nix_path_info(sorted(clo["paths"]), store=cache)
    missing = [p for p, i in there.items() if i is None]
    roots = [v["toplevel"] for v in clo["variants"].values()] + clo.get("catalogue_outs", [])
    log(f"fill: {len(missing)} of {len(clo['paths'])} paths missing from the cache")
    if missing:
        # Recursive from the roots: Nix skips every path the destination already has, and adds references before
        # the paths that need them (a binary cache refuses a path whose references it does not hold).
        run(NIX + ["copy", "--to", store_url(cache, secret_key=secret_key_file)] + FRESH + roots)
    # Every path, including ones uploaded by an earlier run or that came from upstream, carries the Rime signature.
    # `nix store sign` appends: upstream signatures stay, for audit. It rewrites narinfos in place on S3 (verified).
    p = run(NIX + ["store", "sign", "--store", cache, "--key-file", secret_key_file] + FRESH + sorted(clo["paths"]))
    log("sign: " + p.stderr.decode(errors="replace").strip().splitlines()[-1:][0] if p.stderr.strip() else "sign: done")
    result = {"uploaded": len(missing), "already": len(clo["paths"]) - len(missing)}
    if report:
        write_json(report, result)
    return result


CACHE_INFO = "StoreDir: /nix/store\nWantMassQuery: 1\nPriority: 30\n"


def ensure_cache_info(cache):
    """§6.1's nix-cache-info. Nix writes one only when the bucket has none, and then with StoreDir alone (measured in
    release-standin: `want-mass-query`/`priority` store parameters do not reach the file), so the fill writes it.
    s3:// through the S3 API (SigV4, the same AWS_* credentials Nix uses); file:// directly."""
    if cache.startswith("file://"):
        path = os.path.join(cache[len("file://"):].split("?", 1)[0], "nix-cache-info")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        cur = open(path).read() if os.path.exists(path) else None
        if cur != CACHE_INFO:
            open(path, "w").write(CACHE_INFO)
        return
    if not cache.startswith("s3://"):
        raise Refused(f"cannot write nix-cache-info to {cache}")
    url, headers = s3_request("PUT", cache, "nix-cache-info", CACHE_INFO.encode(), "text/x-nix-cache-info")
    import urllib.request
    import urllib.error
    req = urllib.request.Request(url, data=CACHE_INFO.encode(), method="PUT", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            if r.status not in (200, 201, 204):
                raise Refused(f"writing nix-cache-info answered {r.status}")
    except urllib.error.HTTPError as e:
        raise Refused(f"writing nix-cache-info answered {e.code}: {e.read()[:300]!r}")


def sigv4_key(secret, date, region, service):
    import hmac
    k = ("AWS4" + secret).encode()
    for part in (date, region, service, "aws4_request"):
        k = hmac.new(k, part.encode(), hashlib.sha256).digest()
    return k


def s3_request(method, cache, key, body, content_type, now=None, env=None):
    """URL and headers for one path-style S3 request to the bucket a Nix s3:// store URL names, signed with SigV4."""
    import hmac
    import urllib.parse
    env = os.environ if env is None else env
    u = urllib.parse.urlparse(cache)
    params = dict(urllib.parse.parse_qsl(u.query))
    bucket = u.netloc
    endpoint = params.get("endpoint") or "s3.amazonaws.com"
    if "://" not in endpoint:
        endpoint = "https://" + endpoint
    e = urllib.parse.urlparse(endpoint)
    region = params.get("region") or env.get("AWS_DEFAULT_REGION") or "us-east-1"
    access, secret = env.get("AWS_ACCESS_KEY_ID"), env.get("AWS_SECRET_ACCESS_KEY")
    if not access or not secret:
        raise Refused("AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY are not set for the cache")
    now = now or datetime.datetime.now(datetime.timezone.utc)
    amz, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    path = "/" + bucket + "/" + urllib.parse.quote(key)
    payload = hashlib.sha256(body).hexdigest()
    headers = {"host": e.netloc, "x-amz-content-sha256": payload, "x-amz-date": amz}
    signed = ";".join(sorted(headers))
    canon = "\n".join([method, path, "", *(f"{k}:{headers[k]}" for k in sorted(headers)), "", signed, payload])
    scope = f"{day}/{region}/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz, scope, hashlib.sha256(canon.encode()).hexdigest()])
    sig = hmac.new(sigv4_key(secret, day, region, "s3"), to_sign.encode(), hashlib.sha256).hexdigest()
    out = {"x-amz-content-sha256": payload, "x-amz-date": amz, "Content-Type": content_type,
           "Authorization": f"AWS4-HMAC-SHA256 Credential={access}/{scope}, SignedHeaders={signed}, Signature={sig}"}
    return f"{e.scheme}://{e.netloc}{path}", out


# One HTTP request of the public checks (Pages, the NAR hosts, cache.nixos.org): how many tries in all, and the wait
# before the next (seconds, doubled each time). Only what says nothing about the content is asked again: a connection
# that failed or timed out, and HTTP 429 or 5xx. Any other answer is returned as it is, for the caller to judge. The
# 2026-12-14 release on main failed on one HEAD that timed out (run 49260004368): a publish makes one per NAR.
# A 403 is asked again only when it is GitHub's rate limit (rate_limit_wait: Retry-After, x-ratelimit-remaining: 0,
# or a body naming the secondary rate limit), after the wait it names, at most HTTP_RATE_WAIT seconds, within the same
# HTTP_TRIES; any other 403 is an answer. The NAR URLs are github.com release-asset URLs, asked six at a time.
HTTP_TRIES = 5
HTTP_WAIT = 5
HTTP_RATE_WAIT = 300


def http_retry_wait(e, n):
    """Seconds to wait before asking again after HTTPError `e` on try n (from 1), or None: an answer, not retried."""
    if e.code == 429 or 500 <= e.code <= 599:
        return HTTP_WAIT * 2 ** (n - 1)
    if e.code == 403:
        try:
            body = e.read() or b""
        except Exception:  # noqa: BLE001 - a body that cannot be read names no rate limit; the headers still may
            body = b""
        wait = rate_limit_wait(403, dict(e.headers or {}), body, n - 1)
        return None if wait is None else min(wait, HTTP_RATE_WAIT)
    return None


def http_request(req, read=True, timeout=60):
    """(status, body or None) of one request, asked again on a transient failure; Refused once the tries run out."""
    import http.client
    import urllib.request
    import urllib.error
    url = req if isinstance(req, str) else req.full_url
    for n in range(1, HTTP_TRIES + 1):
        wait = HTTP_WAIT * 2 ** (n - 1)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, (r.read() if read else None)
        except urllib.error.HTTPError as e:
            wait = http_retry_wait(e, n)
            if wait is not None and n < HTTP_TRIES:
                why = f"HTTP {e.code}"
            else:
                return e.code, None
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as e:
            why = str(getattr(e, "reason", e)) or type(e).__name__
            if n == HTTP_TRIES:
                raise Refused(f"{url}: {why} (asked {HTTP_TRIES} times)")
        log(f"http: {url}: {why}; asking again in {wait} s (try {n + 1} of {HTTP_TRIES})")
        time.sleep(wait)
    raise Refused(f"{url}: no answer")


def http_get(url):
    code, body = http_request(url)
    return body if code == 200 else None


def http_status(url, method="HEAD"):
    import urllib.request
    return http_request(urllib.request.Request(url, method=method), read=False)[0]


# `nix store verify` of narinfo signatures (verify_signatures): how many times in all, and the wait before a retry
# (seconds, times the try).
VERIFY_TRIES = 4
VERIFY_WAIT = 20


def verify_signatures(store, keys, paths, what):
    """`nix store verify --no-contents --sigs-needed 1` of every path's narinfo. A narinfo lookup that failed (GitHub
    Pages answers a burst of lookups with 429) reads like a missing or untrusted path, so the paths Nix names are asked
    about again, VERIFY_TRIES times in all. A refusal quotes Nix's own lines, not its "checking" progress."""
    todo = list(paths)
    for n in range(1, VERIFY_TRIES + 1):
        p = run(NIX + ["store", "verify", "--store", store, "--no-contents", "--sigs-needed", "1",
                       "--trusted-public-keys", " ".join(keys)] + FRESH + todo, check=False)
        if p.returncode == 0:
            return
        lines = [ln for ln in p.stderr.decode(errors="replace").splitlines()
                 if ln.strip() and not ln.startswith("checking '")]
        if n == VERIFY_TRIES:
            raise Refused(f"{what}: " + "\n".join(lines)[-1500:])
        named = {m for ln in lines for m in re.findall(r"/nix/store/[0-9a-z]{32}-[^'\s]+", ln)} & set(todo)
        if named:
            todo = sorted(named)
        log(f"{what}: {len(todo)} paths did not verify ({(lines or ['no message'])[0][:200]}); "
            f"asking again in {VERIFY_WAIT * n} s (try {n + 1} of {VERIFY_TRIES})")
        time.sleep(VERIFY_WAIT * n)


def served_narinfo(path, info):
    """A narinfo carrying exactly the signed fields of `info` as `nix path-info --json` read them from a cache:
    StorePath, NarHash, NarSize, References and the Sig lines (URL is not signed; see the GitHub backend notes)."""
    refs = " ".join(r[len(STORE_DIR) + 1:] for r in sorted(info["references"]))
    lines = [f"StorePath: {path}", f"URL: {info.get('url') or 'nar/unused.nar'}", "Compression: none",
             f"NarHash: {nar_hash_nix32(info['nar_hash'])}", f"NarSize: {int(info['nar_size'])}", f"References: {refs}"]
    return "\n".join(lines + [f"Sig: {sig}" for sig in info.get("signatures") or []]) + "\n"


def verify_served_signatures(info, keys, paths, what):
    """Nix's own signature check (`nix store verify --no-contents --sigs-needed 1`) of the narinfos a public check
    has already read, from a local copy of them. Asking the public cache for every narinfo a second time made GitHub
    Pages answer with 429 until Nix gave up (nix-release runs 44028935235 and 44046948160, 2026-11-17), and a signature
    read in that second pass is no better than the one already read: both are what the cache serves."""
    paths = list(paths)
    missing = [p for p in paths if not info.get(p)]
    if missing:
        raise Refused(f"{what}: no narinfo was read for {missing[0]}" + (f" (+{len(missing) - 1} more)" if len(missing) > 1 else ""))
    with tempfile.TemporaryDirectory(prefix="rime-served-narinfo-") as d:
        with open(os.path.join(d, "nix-cache-info"), "w") as f:
            f.write(f"StoreDir: {STORE_DIR}\n")
        for p in paths:
            with open(os.path.join(d, os.path.basename(p)[:32] + ".narinfo"), "w") as f:
                f.write(served_narinfo(p, info[p]))
        proc = run(NIX + ["store", "verify", "--store", f"file://{d}", "--no-contents", "--sigs-needed", "1",
                          "--trusted-public-keys", " ".join(keys)] + FRESH + paths, check=False)
    if proc.returncode != 0:
        lines = [ln for ln in proc.stderr.decode(errors="replace").splitlines()
                 if ln.strip() and not ln.startswith("checking '")]
        raise Refused(f"{what}: " + ("\n".join(lines)[-1500:] or f"nix store verify exited {proc.returncode}"))


def check_public(closure, public, keys, report=None):
    """Read the whole closure back through the public URL with no credentials. Returns {path: file_size}."""
    clo = closure if isinstance(closure, dict) else load_json(closure)
    paths = sorted(clo["paths"])
    pub = nix_path_info(paths, store=public)
    problems = []
    for p in paths:
        i, want = pub.get(p), clo["paths"][p]
        if i is None:
            problems.append(f"{p}: no narinfo at {public}")
        elif i["nar_hash"] != want["nar_hash"] or sorted(i["references"]) != sorted(want["references"]) \
                or i["nar_size"] != want["nar_size"]:
            problems.append(f"{p}: the public narinfo does not match closure.json")
        elif not i.get("file_size"):
            problems.append(f"{p}: the public narinfo has no FileSize")
    if problems:
        raise Refused("public check: " + "; ".join(problems[:10]) + (f" (+{len(problems) - 10} more)" if len(problems) > 10 else ""))
    verify_served_signatures(pub, keys, paths, "public check: narinfo signatures")
    # A narinfo whose NAR is gone is what a client would hit as a download failure. HEAD every NAR.
    base = public.split("?", 1)[0].rstrip("/")
    info = http_get(f"{base}/nix-cache-info")
    if info is None or info.decode(errors="replace") != CACHE_INFO:
        raise Refused(f"public check: {base}/nix-cache-info is {info!r}, not {CACHE_INFO!r}")
    gone = []
    for path in paths:
        url = pub[path].get("url")
        if not url:
            gone.append(f"{path}: narinfo names no NAR")
            continue
        code = http_status(f"{base}/{url}")
        if code != 200:
            gone.append(f"{path}: {url} answered {code}")
    if gone:
        raise Refused("public check: " + "; ".join(gone[:10]))
    sizes = {p: pub[p]["file_size"] for p in paths}
    if report:
        write_json(report, sizes)
    log(f"public check: {len(paths)} paths readable and signed at {public}")
    return sizes


# ── the GitHub backend: narinfos on GitHub Pages, NARs as release assets (production, Andre 2026-11-01) ───────────
#
# cache.rimeos.com is GitHub Pages of AndreNijman/rime-cache (main branch root): nix-cache-info and the signed
# .narinfo files. The NARs are release assets of the same repository, one release per Rime release ID, and each
# narinfo's URL: is ABSOLUTE (https://github.com/AndreNijman/rime-cache/releases/download/<tag>/<nar>). Only paths
# cache.nixos.org does not serve are published; clients use both caches.
#
# The narinfo signature does not cover URL: Nix signs ValidPathInfo::fingerprint, which is
# "1;<store path>;<narHash nix32>;<narSize>;<references>" (src/libstore/path-info.cc, Nix 2.35.3), so URL,
# Compression, FileHash and FileSize may be rewritten after signing. Nix's HTTP binary cache resolves URL: with
# parseURLRelative against the cache URI, so an absolute URL is fetched as-is (src/libstore/http-binary-cache-store.cc
# HttpBinaryCacheStore::makeRequest).

GH_CACHE_INFO = "StoreDir: /nix/store\nWantMassQuery: 1\nPriority: 50\n"
GH_MAX_ASSETS = 1000              # assets per release (GitHub's limit)
GH_MAX_ASSET = 2 * 1024 ** 3 - 1  # bytes per asset (GitHub: under 2 GiB)
GH_PART_RE = re.compile(r"^(.*?)(?:-part([2-9]|[1-9][0-9]+))?$")
GH_BOT = ("github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com")


def parse_narinfo(text):
    """{field: value} of a .narinfo; Sig may repeat (list). ValueError on a malformed line."""
    out = {"Sig": []}
    for line in text.splitlines():
        if not line.strip():
            continue
        k, sep, v = line.partition(": ")
        if not sep:
            raise ValueError(f"malformed narinfo line {line!r}")
        if k == "Sig":
            out["Sig"].append(v)
        else:
            out[k] = v
    return out


def narinfo_with_url(text, url):
    """The same narinfo with URL: replaced (every other byte kept, so the Sig lines stay valid)."""
    lines, n = [], 0
    for line in text.splitlines():
        if line.startswith("URL: "):
            line, n = "URL: " + url, n + 1
        lines.append(line)
    if n != 1:
        raise Refused(f"a narinfo has {n} URL lines")
    return "\n".join(lines) + "\n"


def narinfo_binds(ni, path, want):
    """None if narinfo fields `ni` describe exactly closure.json's entry for `path`, else the reason."""
    if ni.get("StorePath") != path:
        return f"StorePath {ni.get('StorePath')!r} is not {path}"
    try:
        if sri(ni.get("NarHash", "")) != sri(want["nar_hash"]):
            return f"NarHash {ni.get('NarHash')} is not closure.json's {want['nar_hash']}"
    except ValueError as e:
        return str(e)
    if int(ni.get("NarSize", "-1")) != int(want["nar_size"]):
        return f"NarSize {ni.get('NarSize')} is not {want['nar_size']}"
    refs = sorted(f"{STORE_DIR}/{r}" for r in ni.get("References", "").split())
    if refs != sorted(want["references"]):
        return "References differ from closure.json"
    return None


def nar_hash_nix32(h):
    """SRI or sha256:<nix32> to the sha256:<nix32> form a narinfo carries."""
    raw = base64.b64decode(sri(h)[7:])
    out = []
    for n in range(51, -1, -1):
        b = n * 5
        i, j = divmod(b, 8)
        c = raw[i] >> j
        if i + 1 < 32:
            c |= raw[i + 1] << (8 - j)
        out.append(NIX32[c & 0x1F])
    return "sha256:" + "".join(out)


def cmd_stage(a):
    """Build job, GitHub backend: a file:// binary cache holding ONLY the Rime-built paths, zstd, unsigned.

    A binary cache refuses a path whose references it does not hold (BinaryCacheStore::addToStoreCommon), and it
    counts a path as held when its .narinfo exists (isValidPathUncached). So the upstream references get placeholder
    narinfos written from closure.json, the Rime paths are copied --no-recursive, and the placeholders are deleted:
    no upstream path is ever compressed, uploaded or published."""
    clo = load_json(a.closure)
    split = load_json(a.split)
    out = a.out
    cache = os.path.join(out, "cache")
    if os.path.exists(cache):
        raise Refused(f"{cache} exists; stage writes a fresh one")
    # A matrix leg (nix-release.yml) leaves out what the base job's stage already holds: `merge` takes those NARs from
    # there. Only a path with the same narHash, size and references counts as held; anything else stops here.
    skipped = skipped_as_staged(clo, split, a.skip_staged) if getattr(a, "skip_staged", None) else []
    os.makedirs(os.path.join(cache, "nar"))
    open(os.path.join(cache, "nix-cache-info"), "w").write(GH_CACHE_INFO)
    rime = [p for p in split["rime"] if p not in set(skipped)]
    rime_set = set(rime)
    placeholders = []
    # Skipped paths too: a binary cache refuses a path whose references it does not hold.
    for p in split["upstream"] + skipped:
        i = clo["paths"][p]
        f = os.path.join(cache, os.path.basename(p)[:32] + ".narinfo")
        open(f, "w").write(
            f"StorePath: {p}\nURL: nar/rime-placeholder.nar\nCompression: none\n"
            f"NarHash: {nar_hash_nix32(i['nar_hash'])}\nNarSize: {i['nar_size']}\n"
            f"References: {' '.join(os.path.basename(r) for r in i['references'])}\n")
        placeholders.append(f)
    refs = {p: i["references"] for p, i in clo["paths"].items()}
    order = topo_order(rime, refs)
    level = STAGE_LEVEL if getattr(a, "test_stage_level", None) is None else a.test_stage_level
    if level != STAGE_LEVEL:
        log(f"stage: TEST zstd level {level} (a release stages at {STAGE_LEVEL})")
    if order:
        # Level 19 (delta.md §8): 14-20 % fewer bytes than zstd's default level 3 for every client, and it decodes
        # with any zstd's default window (no --long). parallel-compression: the same bytes, less wall clock.
        run(NIX + ["copy", "--no-recursive", "--to", store_url("file://" + os.path.abspath(cache), compression="zstd",
                                                               compression_level=level,
                                                               parallel_compression="true")] + FRESH + order)
    for f in placeholders:
        if "rime-placeholder" not in open(f).read():
            raise Refused(f"{f} was overwritten by the copy")
        os.remove(f)
    names = {n[:-8] for n in os.listdir(cache) if n.endswith(".narinfo")}
    want = {os.path.basename(p)[:32] for p in rime_set}
    if names != want:
        raise Refused(f"the stage holds {len(names)} narinfos for {len(want)} Rime paths")
    shutil.copy(a.closure, os.path.join(out, "closure.json"))
    shutil.copy(a.split, os.path.join(out, "split.json"))
    if skipped:
        # load_stage refuses this artifact on its own (its split names Rime paths it does not hold): only `merge`
        # with the stage that holds them makes a publishable one.
        write_json(os.path.join(out, "skipped.json"), {"paths": sorted(skipped)})
    log(f"stage: {len(order)} Rime paths in {cache} ({len(split['upstream'])} upstream references not staged"
        + (f", {len(skipped)} held by {a.skip_staged}" if skipped else "") + ")")


def skipped_as_staged(clo, split, other):
    """The Rime paths of this closure that the stage `other` (another artifact) holds with the same narHash, size and
    references. A path both name with another content is refused: two builds of one path, and only one can ship."""
    o_clo, _, o_staged = load_stage(other)
    held = []
    for p in split["rime"]:
        if p not in o_staged:
            continue
        mine, theirs = clo["paths"][p], o_clo["paths"][p]
        if (mine["nar_hash"] != theirs["nar_hash"] or mine["nar_size"] != theirs["nar_size"]
                or sorted(mine["references"]) != sorted(theirs["references"])):
            raise Refused(f"{p} was built with another content than {other} staged "
                          f"(narHash {mine['nar_hash']} != {theirs['nar_hash']}): one path, two builds")
        held.append(p)
    return held


STAGED_NAR_URL_RE = re.compile(r"^nar/[0-9a-z]{52}\.nar(\.[a-z0-9]+)?$")


def staged_nar_url_problem(ni):
    """None if a staged narinfo's URL is nar/<nix32>.nar[.ext] (inside the stage's cache/), else the reason."""
    url = ni.get("URL", "")
    if not STAGED_NAR_URL_RE.match(url):
        return f"URL {url!r} is not a staged NAR"
    return None


def load_stage(artifact):
    """closure.json, split.json and {path: (narinfo text, fields)} of the stage, bound to closure.json."""
    clo, split = load_artifact(artifact)
    cache = os.path.join(artifact, "cache")
    if not os.path.isdir(cache):
        raise Refused(f"{artifact} has no stage (cache/): the build job ran `export`, not `stage`")
    by_hash = {os.path.basename(p)[:32]: p for p in split["rime"]}
    staged = {}
    for n in sorted(os.listdir(cache)):
        if not n.endswith(".narinfo"):
            continue
        p = by_hash.get(n[:-8])
        if p is None:
            raise Refused(f"the stage holds {n}, which is not a Rime-built path of this release")
        text = open(os.path.join(cache, n)).read()
        try:
            ni = parse_narinfo(text)
        except ValueError as e:
            raise Refused(f"stage {n}: {e}")
        why = narinfo_binds(ni, p, clo["paths"][p])
        if why:
            raise Refused(f"stage {n}: {why}")
        why = staged_nar_url_problem(ni)
        if why:
            raise Refused(f"stage {n}: {why}")
        staged[p] = (text, ni)
    lacking = [p for p in split["rime"] if p not in staged]
    if lacking:
        raise Refused(f"the stage lacks {len(lacking)} Rime paths, e.g. {lacking[0]}")
    return clo, split, staged


# ── the matrix (nix-release.yml): shared builds, a leg's substituter, merge, the variant set ─────────────────────────

_DRY_BUILD_RE = re.compile(r"^(?:these (\d+) derivations|this derivation) will be built:$")


def will_be_built(text):
    """The derivations `nix build --dry-run` says it would build, checked against the count Nix printed."""
    out, want, inside = [], 0, False
    for ln in text.splitlines():
        m = _DRY_BUILD_RE.match(ln.strip())
        if m:
            want += int(m.group(1) or 1)
            inside = True
            continue
        if inside and ln.startswith("  /nix/store/") and ln.strip().endswith(".drv"):
            out.append(ln.strip())
            continue
        inside = False
    if len(out) != want:
        raise Refused(f"the dry run names {len(out)} derivations to build where it counted {want}")
    return out


def fixed_output(drvs):
    """The fixed-output derivations among `drvs` (`nix derivation show`: an output with a `hash`)."""
    out = set()
    for i in range(0, len(drvs), 500):
        chunk = drvs[i:i + 500]
        shown = json.loads(run(NIX + ["derivation", "show"] + chunk, quiet=True).stdout)
        # Nix keys the answer by store path or, in newer formats, by base name; a "derivations" wrapper is possible.
        shown = shown.get("derivations", shown) if isinstance(shown, dict) else {}
        by_name = {os.path.basename(k): v for k, v in shown.items()}
        for d in chunk:
            spec = by_name.get(os.path.basename(d))
            if spec is None:
                raise Refused(f"nix derivation show did not describe {d}")
            if any(isinstance(o, dict) and o.get("hash") for o in (spec.get("outputs") or {}).values()):
                out.add(d)
    return out


def cmd_shared(a):
    """Base job: the derivations two or more variants would each build (nix build --dry-run says it would build them
    and they are in two or more toplevels' derivation closures). The base job builds these once and the legs
    substitute them, so no path is built twice in one release: a second, non-reproducible build of a path (steam-run's
    fhsenv rootfs is one) would be a second content for one path, which `merge` and the cache both refuse."""
    drvs = load_json(a.drvs)
    if not drvs:
        raise Refused(f"{a.drvs} names no variant")
    build = will_be_built(open(a.dry_run).read())
    count = {}
    for name, drv in sorted(drvs.items()):
        if not (valid_store_path(drv) and drv.endswith(".drv")):
            raise Refused(f"variant {name}: {drv!r} is not a derivation")
        reqs = run(["nix-store", "--query", "--requisites", drv], quiet=True).stdout.decode().split()
        if drv not in reqs:
            raise Refused(f"nix-store did not list {drv} among its own requisites")
        for p in reqs:
            if p.endswith(".drv"):
                count[p] = count.get(p, 0) + 1
    tops = set(drvs.values())
    stray = [d for d in build if d not in count]
    if stray:
        raise Refused(f"the dry run would build {len(stray)} derivations no variant needs, e.g. {stray[0]}")
    # A dry run the gate ran twice (a transient failure) lists its derivations twice.
    shared = sorted({d for d in build if count[d] >= 2 and d not in tops})
    # Fixed-output derivations (source downloads) are left out: their content is fixed by hash, so a leg that fetches
    # one again gets the same path, and a download that is only a build input (a vendor's installer among them) must
    # not become a root of the base job's stage, whose artifact anyone can download.
    fixed = fixed_output(shared)
    shared = [d for d in shared if d not in fixed]
    with open(a.out, "w") as f:
        f.writelines(d + "^*\n" for d in shared)
    log(f"shared: {len(set(build))} derivations to build for {len(drvs)} variants, {len(shared)} of them in two or more "
        f"(and {len(fixed)} downloads left to the legs)")


def cmd_substituter(a):
    """Matrix leg: the base job's stage as a binary cache this leg's Nix can substitute from. Nix substitutes only
    signed paths, and a release never accepts unsigned ones (nix/ci/check-cache-isolation.py), so the leg signs a copy
    of the stage's narinfos with a key it makes here: the secret is removed before this returns, and only the
    public key, printed and written to --pubkey, is trusted. The NARs are the stage's own (nar/ is a link), and the
    stage itself is not changed: what is published never carries this key."""
    clo, split, staged = load_stage(a.artifact)
    out = a.out
    if os.path.exists(out):
        raise Refused(f"{out} exists; substituter writes a fresh one")
    os.makedirs(out)
    src = os.path.join(a.artifact, "cache")
    shutil.copy(os.path.join(src, "nix-cache-info"), os.path.join(out, "nix-cache-info"))
    for p in staged:
        n = os.path.basename(p)[:32] + ".narinfo"
        shutil.copy(os.path.join(src, n), os.path.join(out, n))
    os.symlink(os.path.abspath(os.path.join(src, "nar")), os.path.join(out, "nar"))
    paths = sorted(staged)
    with tempfile.TemporaryDirectory() as d:
        sec = os.path.join(d, "leg.sec")
        with open(sec, "wb") as f:
            os.chmod(sec, 0o600)
            f.write(run(NIX + ["key", "generate-secret", "--key-name", a.key_name], quiet=True).stdout)
        pub = run(NIX + ["key", "convert-secret-to-public"], data=open(sec, "rb").read(),
                  quiet=True).stdout.decode().strip()
        if paths:
            url = "file://" + os.path.abspath(out)
            run(NIX + ["store", "sign", "--store", url, "--key-file", sec] + FRESH + paths)
            run(NIX + ["store", "verify", "--no-contents", "--store", url, "--sigs-needed", "1",
                       "--trusted-public-keys", pub] + FRESH + paths)
    if not valid_key(pub):
        raise Refused(f"nix printed {pub!r} as the public key")
    open(a.pubkey, "w").write(pub + "\n")
    log(f"substituter: {len(paths)} paths of {a.artifact} at {out}, signed by {pub.split(':')[0]}")
    print(pub)


def refuse_incomplete(clo, plan):
    """A release carries EVERY variant of the plan, or nothing is published (docs/nixos/updates-and-release.md §7): a
    machine on a variant the release leaves out is told "no update" for ever. Names, count and toplevels must agree."""
    want, have = sorted(plan.get("variants") or {}), sorted(clo.get("variants") or {})
    if not want:
        raise Refused("the plan names no variants")
    if have != want:
        lacking, extra = sorted(set(want) - set(have)), sorted(set(have) - set(want))
        raise Refused(f"the release holds {len(have)} of the plan's {len(want)} variants"
                      + (f"; missing {', '.join(lacking)}" if lacking else "")
                      + (f"; not in the plan {', '.join(extra)}" if extra else ""))
    for n in want:
        if plan["variants"][n]["toplevel"] != clo["variants"][n]["toplevel"]:
            raise Refused(f"variant {n}: the plan's toplevel {plan['variants'][n]['toplevel']} is not the built "
                          f"{clo['variants'][n]['toplevel']}")
    return want


def refuse_outgrown_floors(clo, plan):
    """Every variant still fits the disk the installer asks for (floors.nix `releaseCheck`): the installed system, a
    whole second one beside it at the update gate's ratio, the reserves and the boot partition. The installed system's
    size on disk is its closure size at the ratio recorded for the variant; checks.update-floors measures that ratio
    in a VM, this holds every release to it."""
    fl, over = plan.get("floors"), []
    if not fl:
        raise Refused("the plan names no disk floors")
    refs = {p: i["references"] for p, i in clo["paths"].items()}
    for n in sorted(clo["variants"]):
        v = fl["variants"].get(n)
        if v is None:
            raise Refused(f"variant {n} has no disk floor (nix/release/floors.nix)")
        nar = sum(int(clo["paths"][p]["nar_size"]) for p in closure_of(clo["variants"][n]["toplevel"], refs))
        part = -(-nar * v["on_disk"] // v["unpacked"]) + -(-nar * fl["ratio_permille"] // 1000) + fl["fixed_bytes"]
        for what, need, gb in (("disk", part + fl["boot_bytes"], v["disk_gb"]), ("partition", part, v["partition_gb"])):
            if need > gb * 10**9:
                over.append(f"{n} needs a {what} of {need / 1e9:.2f} GB, published {gb} GB (closure {nar / 1e9:.2f} GB)")
    if over:
        raise Refused("systems outgrew their published disk floors; run checks.update-floors.measure and update "
                      "nix/release/floors.nix: " + "; ".join(over))


def check_stage(artifact, plan):
    """What publish checks before it uploads anything, without a secret: the stage is whole and bound to closure.json,
    every plan variant is in it (and nothing else), every catalogue app is, nothing is unpublishable, and every system
    fits its published disk floor."""
    clo, split, staged = load_stage(artifact)
    refuse_unpublishable(plan, False)
    refuse_non_redistributable(clo, plan)
    names = refuse_incomplete(clo, plan)
    refuse_outgrown_floors(clo, plan)
    for c in plan.get("catalogue", []):
        if c["out"] not in clo["paths"]:
            raise Refused(f"catalogue entry {c['name']}: {c['out']} is not in closure.json")
    return names, clo, split, staged


def cmd_check_stage(a):
    names, clo, split, staged = check_stage(a.artifact, load_json(a.plan))
    log(f"check-stage: {len(names)} variants ({', '.join(names)}), {len(clo['paths'])} paths, "
        f"{len(staged)} Rime-built and staged, {len(split['upstream'])} from upstream")


def same_nar(first, art, src, dst, ni):
    """A NAR name merge has placed already (from stage `first`) and stage `art` names again: fine if and only if it is
    the same file or the same bytes, and those bytes are what this narinfo's FileHash/FileSize say. Else Refused."""
    if os.path.samefile(src, dst):
        return
    size, digest = os.path.getsize(dst), sha256_file_raw(dst)
    want_size, want_hash = ni.get("FileSize"), ni.get("FileHash")
    if (os.path.getsize(src) != size or sha256_file_raw(src) != digest
            or (want_size is not None and int(want_size) != size)
            or (want_hash is not None and want_hash != "sha256:" + nix32_raw(digest))):
        raise Refused(f"{ni['URL']}: {first} and {art} stage different bytes under one NAR name")


def cmd_merge(a):
    """Assemble job: the base job's stage and every leg's into the one artifact `publish` takes (closure.json,
    split.json, cache/), as the single build job wrote it before the matrix. Refused: a path two artifacts name with
    another narHash, size or references; a variant two legs both built; a Rime path no stage holds. Kept: what a variant
    or a catalogue app reaches (the base job's shared builds include build-time paths, which are dropped)."""
    if os.path.exists(a.out):
        raise Refused(f"{a.out} exists; merge writes a fresh one")
    paths, variants, cat, origin, rime, staged_in = {}, {}, set(), {}, set(), {}
    for art in a.artifact:
        clo, split = load_artifact(art)
        cache = os.path.join(art, "cache")
        if not os.path.isdir(cache):
            raise Refused(f"{art} has no stage (cache/)")
        for p, i in clo["paths"].items():
            entry = {"nar_hash": sri(i["nar_hash"]), "nar_size": i["nar_size"], "references": sorted(i["references"])}
            if p in paths and paths[p] != entry:
                raise Refused(f"{p}: {art} and {origin[p]} hold two different builds "
                              f"(narHash {entry['nar_hash']} != {paths[p]['nar_hash']})")
            paths.setdefault(p, entry)
            origin.setdefault(p, art)
        for n, v in clo["variants"].items():
            if n in variants:
                raise Refused(f"variant {n} is in two artifacts ({art} and another)")
            variants[n] = v
        cat |= set(clo.get("catalogue_outs", []))
        rime |= set(split["rime"])
        by_hash = {os.path.basename(p)[:32]: p for p in split["rime"]}
        for f in sorted(os.listdir(cache)):
            if not f.endswith(".narinfo"):
                continue
            p = by_hash.get(f[:-8])
            if p is None:
                raise Refused(f"{art} stages {f}, which is not one of its Rime-built paths")
            text = open(os.path.join(cache, f)).read()
            try:
                ni = parse_narinfo(text)
            except ValueError as e:
                raise Refused(f"{art} stage {f}: {e}")
            # The URL names the file merge links and later writes beside: only nar/<hash> inside the stage's cache.
            why = narinfo_binds(ni, p, clo["paths"][p]) or staged_nar_url_problem(ni)
            if why:
                raise Refused(f"{art} stage {f}: {why}")
            staged_in.setdefault(p, (art, text, ni))
    if not variants:
        raise Refused("no artifact holds a variant")
    roots = [v["toplevel"] for v in variants.values()] + sorted(cat)
    keep = closure_of(roots[0], {p: e["references"] for p, e in paths.items()}) if roots else set()
    for r_ in roots[1:]:
        keep |= closure_of(r_, {p: e["references"] for p, e in paths.items()})
    keep_rime = sorted(p for p in keep if p in rime)
    lacking = [p for p in keep_rime if p not in staged_in]
    if lacking:
        raise Refused(f"{len(lacking)} Rime-built paths are staged by no artifact, e.g. {lacking[0]}")
    cache = os.path.join(a.out, "cache")
    os.makedirs(os.path.join(cache, "nar"))
    open(os.path.join(cache, "nix-cache-info"), "w").write(GH_CACHE_INFO)
    # A staged NAR is named by the hash of its compressed bytes (nar/<FileHash>.nar.zst), so two paths with the same
    # content share one file: within one stage (run 49315656345: two narinfos of the base stage, one NAR) and across
    # stages. One name is placed once; a later one is accepted only as the same bytes.
    placed = {}
    for p in keep_rime:
        art, text, ni = staged_in[p]
        src, dst = os.path.join(art, "cache", ni["URL"]), os.path.join(cache, ni["URL"])
        if ni["URL"] in placed:
            same_nar(placed[ni["URL"]], art, src, dst, ni)
        else:
            try:
                os.link(src, dst)  # the same bytes; a link saves copying gigabytes within one runner's disk
            except FileExistsError:
                raise Refused(f"{dst} exists before merge placed it")
            except OSError:
                shutil.copy(src, dst)  # another filesystem
            placed[ni["URL"]] = art
        open(os.path.join(cache, os.path.basename(p)[:32] + ".narinfo"), "w").write(text)
    doc = {"schema": 1, "variants": dict(sorted(variants.items())), "catalogue_outs": sorted(cat),
           "paths": {p: paths[p] for p in sorted(keep)}}
    write_json(os.path.join(a.out, "closure.json"), doc)
    write_json(os.path.join(a.out, "split.json"),
               {"upstream": sorted(p for p in keep if p not in rime), "rime": keep_rime})
    dropped = len(paths) - len(keep)
    log(f"merge: {len(a.artifact)} artifacts, {len(variants)} variants, {len(keep)} paths ({len(keep_rime)} "
        f"Rime-built), {dropped} paths no variant or catalogue app reaches dropped")


# GitHub's rate limits (docs: "Rate limits for the REST API"): a primary limit answers 403 or 429 with
# x-ratelimit-remaining: 0 and x-ratelimit-reset (epoch seconds); a secondary limit answers 403 or 429 with
# retry-after, or without it and a message naming the secondary rate limit (wait at least a minute, then longer).
# 429 means Too Many Requests whatever its body says, so every 429 is a rate limit (a minute, then longer, when it
# names no wait). A 403 that says neither is a real refusal and is never retried. One request waits at most RATE_LIMIT_BUDGET in all.
RATE_LIMIT_BUDGET = 3600
RATE_LIMIT_MAX_WAIT = 900
# Deltas are optional, so the time their uploads may take, waits included, is bounded for each of the two passes.
DELTA_UPLOAD_BUDGET = 2700


def rate_limit_wait(code, headers, body, n, now=None):
    """Seconds to wait before asking again (the n-th rate-limit retry, from 0), or None: not a rate limit."""
    if code not in (403, 429):
        return None
    get = lambda k: next((v for hk, v in (headers or {}).items() if hk.lower() == k), None)
    text = (body or b"").decode(errors="replace").lower() if isinstance(body, bytes) else str(body or "").lower()
    retry_after = get("retry-after")
    if retry_after is not None and retry_after.strip().isdigit():
        wait = int(retry_after)
    elif get("x-ratelimit-remaining") == "0" and (get("x-ratelimit-reset") or "").strip().isdigit():
        wait = int(get("x-ratelimit-reset")) - int(now if now is not None else time.time()) + 1
    elif "secondary rate limit" in text or code == 429:
        wait = 60 * 2 ** n
    elif "api rate limit exceeded" in text:
        # The hourly limit, answered without its headers: uploads.github.com does that (publish run 52722692586,
        # 2026-12-31), and the release was refused for it. The reset can be up to an hour away.
        wait = RATE_LIMIT_MAX_WAIT
    else:
        return None
    return max(1, min(RATE_LIMIT_MAX_WAIT, wait))


class GitHub:
    """The few REST calls the publisher needs (the same ones `gh release create/upload` makes). The base URLs are
    parameters so the stand-in can serve them; production is api.github.com / uploads.github.com / github.com."""

    def __init__(self, repo, token, api="https://api.github.com", uploads="https://uploads.github.com",
                 download="https://github.com", max_assets=GH_MAX_ASSETS):
        if not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", repo or ""):
            raise Refused(f"--gh-repo {repo!r} is not owner/name")
        self.repo, self.token = repo, token
        self.api, self.uploads, self.download = api.rstrip("/"), uploads.rstrip("/"), download.rstrip("/")
        self.max_assets = max_assets
        self.deadline = None  # time.monotonic() after which no rate limit is waited out (optional uploads only)

    def _req(self, method, url, body=None, headers=None, ok=(200, 201, 204), length=None):
        import urllib.request
        import urllib.error
        h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
             "User-Agent": "rime-nix-release"}
        if self.token:
            h["Authorization"] = "Bearer " + self.token
        h.update(headers or {})
        data = body
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        if length is not None:
            h["Content-Length"] = str(length)
        attempt, limited, waited = 0, 0, 0
        while attempt < 4:
            if hasattr(data, "seek"):
                data.seek(0)
            req = urllib.request.Request(url, data=data, method=method, headers=h)
            try:
                with urllib.request.urlopen(req, timeout=600) as r:
                    raw = r.read()
                    return r.status, (json.loads(raw) if raw.strip() else None)
            except urllib.error.HTTPError as e:
                raw = e.read()
                if e.code in ok:
                    return e.code, None
                # A rate limit refuses the request before it is processed (no asset is created), so asking again,
                # after the wait GitHub names, is safe for uploads too. Its retries do not use up the 5xx ones.
                wait = rate_limit_wait(e.code, dict(e.headers or {}), raw, limited)
                if wait is not None and self.deadline is not None and time.monotonic() + wait > self.deadline:
                    return e.code, raw[:500]
                if wait is not None and waited + wait <= RATE_LIMIT_BUDGET:
                    log(f"github: {method} {url.split('?')[0]} rate limited ({e.code}); asking again in {wait} s")
                    time.sleep(wait)
                    limited, waited = limited + 1, waited + wait
                    continue
                if e.code >= 500 and attempt < 3:
                    time.sleep(2 ** attempt)
                    attempt += 1
                    continue
                return e.code, raw[:500]
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if attempt < 3:
                    time.sleep(2 ** attempt)
                    attempt += 1
                    continue
                raise Refused(f"{method} {url}: {e}")
        raise Refused(f"{method} {url}: no answer")

    def release(self, tag, create=False):
        code, body = self._req("GET", f"{self.api}/repos/{self.repo}/releases/tags/{tag}")
        if code == 200:
            return body
        if code != 404:
            raise Refused(f"reading release {tag} of {self.repo} answered {code}: {body!r}")
        if not create:
            return None
        code, body = self._req("POST", f"{self.api}/repos/{self.repo}/releases", {
            "tag_name": tag, "name": tag, "target_commitish": "main", "draft": False, "prerelease": False,
            "make_latest": "false",
            "body": f"NAR files of Rime OS release {tag.split('-part')[0]} (narinfos: the main branch)."})
        if code != 201:
            raise Refused(f"creating release {tag} of {self.repo} answered {code}: {body!r}")
        log(f"github: created release {tag}")
        return body

    def assets(self, rel):
        out, page = [], 1
        while True:
            code, body = self._req("GET", f"{self.api}/repos/{self.repo}/releases/{rel['id']}/assets"
                                          f"?per_page=100&page={page}")
            if code != 200:
                raise Refused(f"listing the assets of {rel.get('tag_name')} answered {code}: {body!r}")
            out += body
            if len(body) < 100:
                return out
            page += 1

    def delete_asset(self, asset):
        code, body = self._req("DELETE", f"{self.api}/repos/{self.repo}/releases/assets/{asset['id']}")
        if code not in (204, 404):
            raise Refused(f"deleting the broken asset {asset.get('name')} answered {code}: {body!r}")

    def upload(self, rel, name, path):
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            code, body = self._req("POST", f"{self.uploads}/repos/{self.repo}/releases/{rel['id']}/assets"
                                           f"?name={name}", f, {"Content-Type": "application/octet-stream"},
                                   length=size)
        if code != 201 or not isinstance(body, dict) or body.get("size") != size:
            raise Refused(f"uploading {name} to {rel.get('tag_name')} answered {code}: {body!r}")
        return body

    def url(self, tag, name):
        return f"{self.download}/{self.repo}/releases/download/{tag}/{name}"

    def put_optional_assets(self, release_id, files, budget):
        """put_assets for files a release can go out without: ({name: url}, uploaded, why it stopped or None). A
        refusal, or `budget` seconds, ends the uploads; what is up already is still in the returned urls."""
        urls, count, self.deadline = {}, [0], time.monotonic() + budget
        try:
            self.put_assets(release_id, files, urls, count)
            return urls, count[0], None
        except Refused as e:
            return urls, count[0], str(e)
        finally:
            self.deadline = None

    def put_assets(self, release_id, files, urls=None, count=None):
        """files: {asset name: local path}. Uploads what is not already an uploaded asset of the same size in the
        release `release_id` or its parts (<id>-part2, ...), skipping the rest; returns ({name: url}, uploaded).
        `urls` and `count` ([n]), when given, are filled as it goes, so a caller has them after a refusal too."""
        for name, path in files.items():
            if not re.match(r"^[0-9a-z]{52}\.(nar(\.[a-z0-9]+)?|delta)$", name):
                raise Refused(f"{name} is not a NAR or delta file name")
            if os.path.getsize(path) > GH_MAX_ASSET:
                raise Refused(f"{name} is {os.path.getsize(path)} bytes; a release asset must be under 2 GiB "
                              "(TODO(handover): split large NARs or host them elsewhere)")
        parts, n = [], 1
        while True:
            tag = release_id if n == 1 else f"{release_id}-part{n}"
            rel = self.release(tag)
            if rel is None:
                break
            parts.append([tag, rel, {x["name"]: x for x in self.assets(rel)}])
            n += 1
        urls = {} if urls is None else urls
        count = [0] if count is None else count
        todo = []
        for name, path in sorted(files.items()):  # what is up already first: a refusal below must not hide it
            size = os.path.getsize(path)
            where = next((p for p in parts if name in p[2]), None)
            x = where[2][name] if where is not None else {}
            if x.get("state") == "uploaded" and x.get("size") == size:
                urls[name] = self.url(where[0], name)
            else:
                todo.append((name, path, where))
        for name, path, where in todo:
            if self.deadline is not None and time.monotonic() > self.deadline:
                raise Refused(f"the time for optional uploads is used up, {len(files) - len(urls)} files left")
            if where is not None:
                x = where[2][name]
                # A failed upload leaves the name taken (state "starter"/"new") or a wrong size: replace it.
                log(f"github: replacing the broken asset {name} in {where[0]} ({x.get('state')}, {x.get('size')} B)")
                self.delete_asset(x)
                del where[2][name]
            else:
                where = next((p for p in parts if len(p[2]) < self.max_assets), None)
                if where is None:
                    n = len(parts) + 1
                    tag = release_id if n == 1 else f"{release_id}-part{n}"
                    where = [tag, self.release(tag, create=True), {}]
                    parts.append(where)
            where[2][name] = self.upload(where[1], name, path)
            urls[name] = self.url(where[0], name)
            count[0] += 1
        return urls, count[0]


def git(args, cwd=None, env=None, check=True):
    return run(["git"] + args, check=check, env=env, quiet=True, stdout=subprocess.PIPE) if cwd is None else \
        run(["git", "-C", cwd] + args, check=check, env=env, quiet=True, stdout=subprocess.PIPE)


def git_env(remote, token):
    """The token travels as an http.extraheader for the remote (actions/checkout's way): never in the URL, never on
    a command line (environment only)."""
    env = dict(os.environ)
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_AUTHOR_NAME": GH_BOT[0], "GIT_AUTHOR_EMAIL": GH_BOT[1],
                "GIT_COMMITTER_NAME": GH_BOT[0], "GIT_COMMITTER_EMAIL": GH_BOT[1]})
    if token and remote.startswith("https://"):
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env.update({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"http.{remote}.extraheader",
                    "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}"})
    return env


def gh_fill(artifact, gh, remote, secret_key_file, release_id, workdir, report=None, before_push=None):
    """§6.3 for the GitHub backend. Order: bind + sign the stage, NARs up as release assets FIRST, then the
    narinfos (URL rewritten to the asset) committed and pushed to main. Idempotent: a path whose narinfo is on main
    is published already; an asset already uploaded is not sent again. Never force-pushes, never deletes."""
    clo, split, staged = load_stage(artifact)
    stage = os.path.join(artifact, "cache")
    rime = sorted(staged)
    pub = run(NIX + ["key", "convert-secret-to-public"], data=open(secret_key_file, "rb").read(),
              quiet=True).stdout.decode().strip()
    if rime:
        stage_url = "file://" + os.path.abspath(stage)
        run(NIX + ["store", "sign", "--store", stage_url, "--key-file", secret_key_file] + FRESH + rime)
        # Contents too (no --no-contents): every staged NAR is unpacked and hashed against its signed narHash.
        run(NIX + ["store", "verify", "--store", stage_url, "--sigs-needed", "1",
                   "--trusted-public-keys", pub] + FRESH + rime)
        for p in rime:  # re-read: the narinfos now carry the Sig line
            text = open(os.path.join(stage, os.path.basename(p)[:32] + ".narinfo")).read()
            staged[p] = (text, parse_narinfo(text))
    env = git_env(remote, gh.token)
    co = os.path.join(workdir, "rime-cache")
    shutil.rmtree(co, ignore_errors=True)
    git(["clone", "--quiet", "--depth", "1", "--branch", "main", remote, co], env=env)

    def plan():
        done, todo = [], []
        for p in rime:
            f = os.path.join(co, os.path.basename(p)[:32] + ".narinfo")
            if os.path.exists(f):
                why = narinfo_binds(parse_narinfo(open(f).read()), p, clo["paths"][p])
                if why:
                    raise Refused(f"{p} is published already with another content ({why}); the build host must "
                                  "substitute published paths from cache.rimeos.com, never rebuild them (§6.3)")
                done.append(p)
            else:
                todo.append(p)
        return done, todo

    done, todo = plan()
    files = {}
    for p in todo:
        url = staged[p][1]["URL"]
        files[os.path.basename(url)] = os.path.join(stage, url)
    urls, uploaded = gh.put_assets(release_id, files) if files else ({}, 0)
    log(f"github: {len(todo)} paths to publish, {len(done)} published already, {uploaded} NARs uploaded")

    commit = None
    for attempt in range(6):
        done, todo = plan() if attempt else (done, todo)
        for p in todo:
            text, ni = staged[p]
            open(os.path.join(co, os.path.basename(p)[:32] + ".narinfo"), "w").write(
                narinfo_with_url(text, urls[os.path.basename(ni["URL"])]))
        info = os.path.join(co, "nix-cache-info")
        if not os.path.exists(info) or open(info).read() != GH_CACHE_INFO:
            open(info, "w").write(GH_CACHE_INFO)
        git(["add", "-A"], cwd=co)
        status = git(["diff", "--cached", "--name-status"], cwd=co).stdout.decode().split("\n")
        allowed_new = {os.path.basename(p)[:32] + ".narinfo" for p in todo}
        for line in filter(None, status):
            st, name = line.split("\t", 1)
            if st == "A" and name in allowed_new or st in ("A", "M") and name == "nix-cache-info":
                continue
            raise Refused(f"refusing to commit {st} {name} to rime-cache: a publish only ADDS narinfos")
        if not any(status):
            log("github: rime-cache main already holds every narinfo; nothing to commit")
            break
        git(["commit", "--quiet", "-m", f"release {release_id}: {len(todo)} narinfos"], cwd=co, env=env)
        if before_push and attempt == 0:
            run(["sh", "-c", before_push])  # TEST ONLY: the stand-in moves main under this run here
        p = git(["push", "--quiet", "origin", "HEAD:refs/heads/main"], cwd=co, env=env, check=False)
        if p.returncode == 0:
            commit = git(["rev-parse", "HEAD"], cwd=co).stdout.decode().strip()
            log(f"github: pushed {commit} to rime-cache main ({len(todo)} narinfos)")
            break
        log(f"github: push refused ({p.stderr.decode(errors='replace').strip()[-200:]}); fetching main again")
        git(["fetch", "--quiet", "--depth", "1", "origin", "main"], cwd=co, env=env)
        git(["reset", "--quiet", "--hard", "FETCH_HEAD"], cwd=co)
    else:
        raise Refused("rime-cache main kept moving; gave up after 6 pushes")
    result = {"uploaded": len(todo), "already": len(done), "assets_uploaded": uploaded, "commit": commit,
              "upstream": len(split["upstream"])}
    if report:
        write_json(report, result)
    return result


def nar_url_problem(url, origin):
    """None if a published narinfo's URL is absolute and on another origin than the Pages one, else the reason."""
    import urllib.parse
    u = urllib.parse.urlparse(url)
    if u.scheme not in ("http", "https") or not u.netloc:
        return f"URL {url!r} is not absolute (the NARs are release assets, not on Pages)"
    if u.netloc == origin:
        return f"URL {url} is on the Pages origin itself"
    return None


def http_reachable(url):
    """A NAR URL answers: HEAD (redirects followed), else a one-byte ranged GET (HEAD is not promised on every hop)."""
    import urllib.request
    if http_status(url) == 200:
        return 200
    code, _ = http_request(urllib.request.Request(url, headers={"Range": "bytes=0-0"}), read=False)
    return 200 if code in (200, 206) else code


# The pace of the GitHub-backend public check (check_public_github). Its requests at 16 variants (dry run 3: 1990
# Rime-built paths of 8017): one narinfo GET per Rime path at Pages, one HEAD per distinct NAR URL at github.com
# (redirected to the asset host), and one narinfo GET per upstream path at cache.nixos.org. Pages answers a burst with
# 429 (runs 44028935235, 44046948160), so its queries use PAGES_CONNECTIONS at once, not Nix's 25, and every pass,
# the first too, asks ONE path before the rest, and the rest only once that one is served: a Pages deploy that takes
# the whole wait costs one request per pass, not 1990. The first pass asked every path until release 2026.12.19.8,
# whose first pass, against a deploy not served yet, took 5.75 of the job's minutes (08:09:19 to 08:15:04). Passes wait PAGES_RETRY_FIRST seconds,
# doubled up to PAGES_RETRY_MAX. NAR URLs are asked once per URL, NAR_URL_CONNECTIONS at once, each through
# http_request (429 and 5xx asked again after 5 to 40 s). One at a time, release 2026.12.16.3's 2,395 Rime paths took
# 10.3 minutes of the publish job (run 49596721618, 18:50:53 to 19:01:11), with no 429 in the log.
PAGES_CONNECTIONS = 8
NAR_URL_CONNECTIONS = 6
PAGES_RETRY_FIRST = 20
PAGES_RETRY_MAX = 120


def check_public_github(closure, split, public, keys, upstream, upstream_keys, report=None, wait=0):
    """The GitHub-backend public check, with no credentials: Rime paths from the Pages origin (narinfo bound to
    closure.json, Rime signature, ABSOLUTE URL on another origin that answers), upstream paths from the upstream
    cache with its key. Pages deploys a push after a delay: the Rime side is retried for up to `wait` seconds, and a
    path once served as closure.json says is not asked about again."""
    import urllib.parse
    clo = closure if isinstance(closure, dict) else load_json(closure)
    split = split if isinstance(split, dict) else load_json(split)
    rime, up = sorted(split["rime"]), sorted(split["upstream"])
    base = public.split("?", 1)[0].rstrip("/")
    origin = urllib.parse.urlparse(base).netloc
    deadline = time.time() + wait

    def problems(paths, got):
        out = {}
        for p in paths:
            i = got.get(p)
            if i is None:
                out[p] = f"{p}: no narinfo at {public}"
            elif i["nar_hash"] != clo["paths"][p]["nar_hash"] or i["nar_size"] != clo["paths"][p]["nar_size"] \
                    or sorted(i["references"]) != sorted(clo["paths"][p]["references"]):
                out[p] = f"{p}: the public narinfo does not match closure.json"
            elif not i.get("file_size"):
                out[p] = f"{p}: the public narinfo has no FileSize"
        return out

    pub, todo, passes, pause = {}, list(rime), 0, PAGES_RETRY_FIRST
    while True:
        try:
            info = http_get(f"{base}/nix-cache-info")
            if info is None or info.decode(errors="replace") != GH_CACHE_INFO:
                raise Refused(f"public check: {base}/nix-cache-info is {info!r}, not {GH_CACHE_INFO!r}")
            if len(todo) > 1:  # is the deploy served yet? One path says so, on the first pass too.
                bad = problems(todo[:1], nix_path_info(todo[:1], store=public, connections=PAGES_CONNECTIONS))
                if bad:
                    raise Refused("public check: " + "; ".join(bad.values()))
            got = nix_path_info(todo, store=public, connections=PAGES_CONNECTIONS)
            bad = problems(todo, got)
            pub.update((p, got[p]) for p in todo if p not in bad)
            todo = [p for p in todo if p in bad]
            if bad:
                raise Refused("public check: " + "; ".join(list(bad.values())[:10]))
            break
        except Refused:
            if time.time() >= deadline:
                raise
            passes += 1
            log(f"public check: Pages does not serve {len(todo)} of {len(rime)} pushed narinfos yet; "
                f"asking again in {pause} s")
            time.sleep(pause)
            pause = min(PAGES_RETRY_MAX, pause * 2)
    if rime:
        verify_served_signatures(pub, keys, rime, "public check: narinfo signatures")
    gone, urls = [], {}
    for path in rime:
        url = pub[path].get("url") or ""
        why = nar_url_problem(url, origin)
        if why:
            gone.append(f"{path}: {why}")
            continue
        urls.setdefault(url, []).append(path)  # paths with the same contents share one NAR file
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(NAR_URL_CONNECTIONS) as pool:  # every URL is asked; none is skipped
        codes = dict(zip(urls, pool.map(http_reachable, urls)))
    for url, paths in urls.items():
        if codes[url] != 200:
            gone += [f"{path}: {url} answered {codes[url]}" for path in paths]
    if gone:
        raise Refused("public check: " + "; ".join(gone[:10]))
    sizes = {p: pub[p]["file_size"] for p in rime}
    if up:
        if not upstream or not upstream_keys:
            raise Refused("the closure has upstream paths but no upstream cache or key was given")
        upi = nix_path_info(up, store=upstream)
        for p in up:
            i = upi.get(p)
            if i is None or i["nar_hash"] != clo["paths"][p]["nar_hash"] or not i.get("file_size"):
                raise Refused(f"public check: {upstream} no longer serves {p} as closure.json names it")
            sizes[p] = i["file_size"]
        verify_signatures(upstream, upstream_keys, up, "public check: upstream signatures")
    if report:
        write_json(report, sizes)
    log(f"public check: {len(rime)} Rime paths at {public} (NARs on another origin), {len(up)} at {upstream}")
    return sizes


# ── deltas (docs/nixos/delta.md §7, §10): zstd --patch-from against the previous release ───────────────────────────
#
# The build job makes them (`deltas`): for every path of the new closure the previous release lacks, a delta against
# the same package in the previous release (pairing: delta/rime_delta.py), at zstd -19 --long=27, decoded again and
# kept only if it rebuilds the exact NAR and is at most DELTA_MAX_RATIO of the path's download size. The publish job
# binds them to the VERIFIED previous manifest and to closure.json, uploads them next to the NARs (GitHub backend
# only) and lists them in the manifest's `delta.files`, so the cosign signature over the manifest covers each delta's
# sha256 and size. A client that cannot use a delta downloads the path whole; nothing here can make a release fail
# that would have published without deltas, except a broken tool.

DELTA_LEVEL = 19
DELTA_LONG = 27
DELTA_MAX_RATIO = 0.8
DELTA_NAME_RE = re.compile(r"^[0-9a-z]{52}\.delta$")
DELTA_FILE_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}/[0-9a-z]{52}\.delta$")


def delta_window_log(*sizes):
    """zstd's rule for --patch-from: the highest bit of the larger NAR plus one, at least --long=27, at most 31."""
    return max(DELTA_LONG, min(31, max(sizes).bit_length()))


def sha256_file_raw(fn):
    h = hashlib.sha256()
    with open(fn, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.digest()


def nix32_raw(digest):
    out = []
    for i in range((len(digest) * 8 + 4) // 5 - 1, -1, -1):
        b, j = i * 5 // 8, i * 5 % 8
        c = digest[b] >> j
        if b + 1 < len(digest):
            c |= digest[b + 1] << (8 - j)
        out.append(NIX32[c & 0x1F])
    return "".join(out)


def dump_checked(path, dest, nar_hash, nar_size):
    """`nix-store --dump path` into dest; Refused unless it is exactly the NAR `nar_hash`/`nar_size` name."""
    with open(dest, "wb") as f:
        p = subprocess.run(["nix-store", "--dump", path], stdout=f, stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise Refused(f"nix-store --dump {path}: {p.stderr.decode(errors='replace').strip()[-300:]}")
    if os.path.getsize(dest) != int(nar_size) or "sha256-" + base64.b64encode(sha256_file_raw(dest)).decode() != sri(nar_hash):
        raise Refused(f"{path}: the local copy is not the NAR the manifest names")


class StageNarBroken(Refused):
    """The stage itself is wrong: its NAR is missing, not valid zstd, or not the bytes closure.json names."""


def nar_from_stage(artifact, ni, dest, nar_hash, nar_size):
    """The NAR a staged narinfo names, decompressed into dest; Refused unless it is exactly `nar_hash`/`nar_size`.
    The assemble job (nix-release.yml) holds the release's Rime-built paths only in the merged stage, never in its
    own store, so `nix-store --dump` cannot give them. StageNarBroken when the stage is at fault; a plain Refused
    (or OSError) when only this host failed, such as a full --tmp."""
    src = os.path.join(artifact, "cache", ni.get("URL", ""))
    comp = ni.get("Compression", "none")
    if not os.path.isfile(src):
        raise StageNarBroken(f"{src}: not in the stage")
    if comp == "zstd":
        with open(dest, "wb") as f:
            p = subprocess.run(["zstd", "-q", "-d", "-c", src], stdout=f, stderr=subprocess.PIPE)
        if p.returncode != 0:
            why = f"zstd -d {src}: {p.stderr.decode(errors='replace').strip()[-300:]}"
            # zstd also fails when it cannot write dest (ENOSPC): only a source that fails its own test is broken
            if subprocess.run(["zstd", "-q", "-t", src], stderr=subprocess.DEVNULL).returncode != 0:
                raise StageNarBroken(why)
            raise Refused(why)
    elif comp == "none":
        shutil.copyfile(src, dest)
    else:
        raise StageNarBroken(f"{src}: Compression {comp!r}, where a stage writes zstd")
    if os.path.getsize(dest) != int(nar_size) or "sha256-" + base64.b64encode(sha256_file_raw(dest)).decode() != sri(nar_hash):
        raise StageNarBroken(f"{src}: not the NAR closure.json names")


def make_delta(base_nar, new_nar, new_hash, wlog, dest, level=DELTA_LEVEL):
    """One delta, decoded again with the window a client allows; Refused unless it rebuilds the exact NAR."""
    p = subprocess.run(["zstd", "-q", "-f", "-T1", f"-{level}", f"--long={DELTA_LONG}", f"--patch-from={base_nar}",
                        new_nar, "-o", dest], stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise Refused(f"zstd --patch-from: {p.stderr.decode(errors='replace').strip()[-300:]}")
    h = hashlib.sha256()
    d = subprocess.Popen(["zstd", "-q", "-d", "-c", f"--long={wlog}", f"--patch-from={base_nar}", dest],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    for chunk in iter(lambda: d.stdout.read(1 << 20), b""):
        h.update(chunk)
    err = d.stderr.read()
    if d.wait() != 0 or "sha256-" + base64.b64encode(h.digest()).decode() != sri(new_hash):
        raise Refused(f"the delta does not rebuild the NAR ({err.decode(errors='replace').strip()[-200:]})")
    return os.path.getsize(dest)


def copy_capped(src, dst, limit, what):
    """Copies the file object src into dst, refusing (Refused, not retried) once more than `limit` bytes came."""
    total = 0
    while True:
        chunk = src.read(1 << 20)
        if not chunk:
            return total
        total += len(chunk)
        if limit is not None and total > limit:
            raise Refused(f"{what}: more than the {limit} bytes expected")
        dst.write(chunk)


def http_download(url, dest, limit=None):
    """`url` into the file dest, streamed; asked again as http_request does (429, 5xx, a dropped connection). With
    `limit`, a body over that many bytes is refused at once (Refused), not written out and not asked again."""
    import http.client
    import urllib.error
    import urllib.request
    for n in range(1, HTTP_TRIES + 1):
        wait = HTTP_WAIT * 2 ** (n - 1)
        try:
            with urllib.request.urlopen(url, timeout=300) as r, open(dest, "wb") as f:
                copy_capped(r, f, limit, url)
            return
        except urllib.error.HTTPError as e:
            wait = http_retry_wait(e, n)
            if wait is None or n == HTTP_TRIES:
                raise Refused(f"{url}: HTTP {e.code}")
            why = f"HTTP {e.code}"
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as e:
            why = str(getattr(e, "reason", e)) or type(e).__name__
            if n == HTTP_TRIES:
                raise Refused(f"{url}: {why} (asked {HTTP_TRIES} times)")
        log(f"http: {url}: {why}; asking again in {wait} s (try {n + 1} of {HTTP_TRIES})")
        time.sleep(wait)


NAR_DECOMPRESS = {"zstd": ["zstd", "-q", "-d", "-c"], "xz": ["xz", "-q", "-d", "-c"]}


def cache_nar_url(base, url):
    """(the URL to download, None) for a narinfo's URL: line read from cache `base`, or (None, why not). A relative URL
    (cache.nixos.org's nar/...) must stay under `base`; an absolute one must be https (Rime's narinfos name their
    release asset on github.com absolutely, narinfo_with_url). Never file:, data:, ftp: or plain http elsewhere: the
    bytes are checked against the signed hash, but a narinfo must not make this job read a local file or an address
    of the runner's network."""
    import urllib.parse
    u = urllib.parse.urlparse(url)
    if u.scheme or u.netloc:
        if u.scheme != "https" or not u.netloc:
            return None, f"narinfo URL {url!r} is neither relative to the cache nor https"
        return url, None
    joined = urllib.parse.urljoin(base + "/", url)
    if urllib.parse.urlparse(joined).scheme not in ("http", "https") or not joined.startswith(base + "/"):
        return None, f"narinfo URL {url!r} leaves the cache {base}"
    return joined, None


def nar_from_cache(path, dest, nar_hash, nar_size, caches):
    """The NAR of `path` from the first binary cache of `caches` that serves it, decompressed into dest; Refused
    unless it is exactly `nar_hash`/`nar_size`. Those come from the cosign-verified previous manifest (a base) or from
    closure.json (a new upstream path), so the bytes are checked against what was signed, and the narinfo's own
    signature adds nothing. This replaces `nix-store --realise` of the bases, which never gave the assemble job one
    (every release from 2026.12.15.7 on: no-base for all but 0 to 2 paths; run 49666778804, 615 of 621)."""
    why = []
    for cache in caches:
        base = cache.split("?", 1)[0].rstrip("/")
        code, text = http_request(f"{base}/{os.path.basename(path)[:32]}.narinfo")
        if code != 200 or text is None:
            if code in (404, 410):
                why.append(f"{base}: no narinfo")
            else:
                # still 429 or 5xx after HTTP_TRIES: not an answer about the path, so said as what it was (a base
                # skipped this way gives its path a worse delta or none, and the job's log should show why)
                why.append(f"{base}: narinfo HTTP {code} (asked {HTTP_TRIES} times)")
                log(f"cache: {base}: {path}'s narinfo answered HTTP {code} after {HTTP_TRIES} tries")
            continue
        try:
            ni = parse_narinfo(text.decode(errors="replace"))
        except ValueError as e:
            why.append(f"{base}: {e}")
            continue
        comp = ni.get("Compression", "none")
        if ni.get("StorePath") != path or not ni.get("URL") or comp not in NAR_DECOMPRESS and comp != "none":
            why.append(f"{base}: narinfo for {ni.get('StorePath')}, URL {ni.get('URL')!r}, Compression {comp!r}")
            continue
        url, bad = cache_nar_url(base, ni["URL"])
        if bad:
            why.append(f"{base}: {bad}")
            continue
        raw = dest + ".download"
        try:
            # The decompressed NAR is never written past the signed NarSize: a stream that runs past it stops there
            # (a zstd or xz bomb would otherwise fill the runner's disk before the size check below). The compressed
            # download may reach NarSize * 65/64 + 1 MiB (a NAR is not compressed to more than itself plus a frame's
            # overhead); an uncompressed one, NarSize.
            size = int(nar_size)
            http_download(url, raw, size if comp == "none" else size + (size >> 6) + (1 << 20))
            if comp == "none":
                os.replace(raw, dest)
            else:
                # stderr to a file, not a pipe: read only after stdout ends, a full pipe would block the decompressor
                with open(dest, "wb") as f, tempfile.TemporaryFile() as errf:
                    d = subprocess.Popen(NAR_DECOMPRESS[comp] + [raw], stdout=subprocess.PIPE, stderr=errf)
                    try:
                        copy_capped(d.stdout, f, size, f"{comp} -d of {url}")
                    except BaseException:
                        d.kill()
                        raise
                    finally:
                        d.wait()
                        errf.seek(0)
                        err = errf.read()
                if d.returncode != 0:
                    raise Refused(f"{comp} -d: {err.decode(errors='replace').strip()[-200:]}")
        except Refused as e:
            why.append(f"{base}: {e}")
            if os.path.exists(dest):
                os.remove(dest)
            continue
        finally:
            if os.path.exists(raw):
                os.remove(raw)
        if os.path.getsize(dest) == int(nar_size) and \
                "sha256-" + base64.b64encode(sha256_file_raw(dest)).decode() == sri(nar_hash):
            return
        why.append(f"{base}: the NAR it serves is not the one the manifest names")
    raise Refused(f"{path}: " + ("; ".join(why) or "no cache to fetch it from"))


def nar_checked(path, dest, nar_hash, nar_size, caches):
    """The NAR of `path`, exactly `nar_hash`/`nar_size`: this host's store when it holds the path, else a cache."""
    try:
        dump_checked(path, dest, nar_hash, nar_size)
    except Refused as local:
        try:
            nar_from_cache(path, dest, nar_hash, nar_size, caches)
        except Refused as e:
            raise Refused(f"{local}; {e}")


def download_sizes(staged, split, upstream, only=None):
    """What a client downloads for each path today: the staged FileSize (Rime paths), the upstream cache's (the
    rest). The yardstick for DELTA_MAX_RATIO. `only`: the paths whose size is wanted (the upstream cache is asked
    about those alone; asking about all ~6,000 upstream paths of a release is 13 sequential `nix path-info` calls)."""
    sizes = {p: int(ni["FileSize"]) for p, (_, ni) in staged.items() if ni.get("FileSize")}
    up = sorted(set(split["upstream"]) if only is None else set(split["upstream"]) & set(only))
    if up and upstream:
        for p, i in nix_path_info(up, store=upstream).items():
            if i and i.get("file_size"):
                sizes[p] = i["file_size"]
    return sizes


# Why a new path has no delta (deltas.json `skipped[].reason`). The first two are expected: nothing to pair with, or a
# delta that would not save enough. The rest are FAILURES, warned about in the job. A stage NAR that is missing, not
# valid zstd or not the bytes closure.json names (stage-nar) means the merged stage itself is broken, and publish (which verifies every staged NAR's
# contents) would refuse the release later anyway, so `deltas` exits STAGE_BROKEN_EXIT and the assemble job fails.
DELTA_SKIP_EXPECTED = ("no-earlier-version", "over-ratio")
DELTA_SKIP_FAILURES = ("no-download-size", "stage-nar", "local-nar", "store-nar", "no-base")
STAGE_BROKEN_EXIT = 3


class StageBroken(Refused):
    exit_code = STAGE_BROKEN_EXIT


# A cache's answer that says nothing about the path (rate limit, server error) after the retries ran out.
TRANSIENT_HTTP_RE = re.compile(r"HTTP (429|5[0-9][0-9])\b")


def cmd_deltas(a):
    """Build job (GitHub backend): artifact/deltas/<nix32 sha256>.delta and artifact/deltas.json."""
    import concurrent.futures
    import contextlib
    import threading
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "delta"))
    import rime_delta  # the pairing rules G2 measured with (delta/rime_delta.py)
    # The stage, not this host's store, holds the release's Rime-built paths: the assemble job never builds them.
    clo, split, staged = load_stage(a.artifact)
    if a.previous_manifest:
        prev = load_json(a.previous_manifest)
    else:
        reg = Registry(a.repo, tls_verify=not a.plain_http)
        prev = channel_manifest(reg, a.channel, a.fulcio_root, a.signer or [NIX_SIGNER], a.issuer)
    out = os.path.join(a.artifact, "deltas")
    table = os.path.join(a.artifact, "deltas.json")
    if os.path.exists(out) or os.path.exists(table):
        raise Refused(f"{out} exists; `deltas` writes a fresh one")
    os.makedirs(out)
    result = {"schema": 1, "from": None, "level": a.level, "long": DELTA_LONG, "max_ratio": a.max_ratio,
              "files": [], "skipped": []}
    if prev is None:
        log("deltas: the channel offers no release yet; no deltas")
        write_json(table, result)
        return 0
    errs = validate(prev)
    if errs:
        raise Refused("the previous manifest does not validate: " + "; ".join(errs[:5]))
    result["from"] = prev["release"]
    prev_by_path = {e["path"]: e for e in prev["paths"]}
    old_rows = [{"path": e["path"], "name": rime_delta.store_name(e["path"]), "nar_size": str(e["nar_size"])}
                for e in prev["paths"]]
    old_by = {"name": {}, "family": {}, "loose": {}}
    for r in old_rows:
        old_by["name"].setdefault(r["name"], []).append(r)
        old_by["family"].setdefault(rime_delta.family(r["name"]), []).append(r)
        old_by["loose"].setdefault(rime_delta.loose_family(r["name"]), []).append(r)
    added = sorted(p for p in clo["paths"] if p not in prev_by_path)
    pairs = {}
    for p in added:
        row = {"path": p, "name": rime_delta.store_name(p), "nar_size": str(clo["paths"][p]["nar_size"])}
        _, found = rime_delta.candidates(row, old_by)
        if found:
            pairs[p] = [c["path"] for c in found]
        else:
            result["skipped"].append({"path": p, "reason": "no-earlier-version",
                                      "why": "no earlier version in the previous release"})
    sizes = download_sizes(staged, split, a.upstream, only=pairs)
    # Neither the bases nor the new upstream paths are in the assemble job's store: each NAR comes from the caches
    # (a.substituter: Rime's, then upstream), checked against the hash the signed manifest or closure.json names.
    caches = list(a.substituter)
    big = threading.Lock()  # one window over 2^29 at a time: zstd -19 with a 1 GiB base needs several GiB
    # --jobs zstd runs at once (one thread each), as before. A path whose NARs are all under 2^DELTA_LONG (128 MiB)
    # holds a slot only while zstd runs and fetches outside it, --fetch-jobs paths at once, so its round trips
    # (narinfo, redirect, download) overlap the zstd runs instead of holding a slot: release 2026.12.19.8's 450 paths
    # took 616 thread-s of fetching and 913 of zstd. At most --fetch-jobs x 2 x 128 MiB of such NARs are on disk at
    # once. A larger path holds its slot for the whole path, fetches included, as every path did before.
    slots = threading.BoundedSemaphore(max(1, a.jobs))
    small_limit = 1 << DELTA_LONG

    def one(p):
        small = max([int(clo["paths"][p]["nar_size"])] + [int(prev_by_path[b]["nar_size"]) for b in pairs[p]]) \
            < small_limit
        if small:
            return one_path(p, slots)
        with slots:
            return one_path(p, contextlib.nullcontext())

    def one_path(p, zstd_slot):
        new = clo["paths"][p]
        full = sizes.get(p)
        if not full:
            return None, "no-download-size", f"no download size known for {p}"
        tmp = tempfile.mkdtemp(dir=a.tmp or None, prefix="rime-delta-")
        try:
            new_nar = os.path.join(tmp, "new.nar")
            try:
                if p in staged:
                    nar_from_stage(a.artifact, staged[p][1], new_nar, new["nar_hash"], new["nar_size"])
                else:
                    nar_checked(p, new_nar, new["nar_hash"], new["nar_size"], caches)
            except StageNarBroken as e:
                return None, "stage-nar", f"no NAR of the new path: {e}"
            except (Refused, OSError) as e:  # this host, this path only (a full --tmp); the others still get theirs
                return None, "local-nar" if p in staged else "store-nar", f"no NAR of the new path: {e}"
            best = None
            for b in pairs[p]:
                be = prev_by_path[b]
                base_nar = os.path.join(tmp, "base.nar")
                try:
                    nar_checked(b, base_nar, be["nar_hash"], be["nar_size"], caches)
                    w = delta_window_log(be["nar_size"], new["nar_size"])
                    d = os.path.join(tmp, "try.delta")
                    with zstd_slot:
                        if w > 29:
                            with big:
                                size = make_delta(base_nar, new_nar, new["nar_hash"], w, d, a.level)
                        else:
                            size = make_delta(base_nar, new_nar, new["nar_hash"], w, d, a.level)
                except Refused as e:
                    log(f"deltas: {p} against {b}: {e}")
                    if TRANSIENT_HTTP_RE.search(str(e)):
                        with transient_lock:
                            transient[0] += 1
                    continue
                if best is None or size < best[1]:
                    keep = os.path.join(tmp, "best.delta")
                    os.replace(d, keep)
                    best = (b, size, w)
            if best is None:
                return None, "no-base", "no usable base on the build host"
            b, size, w = best
            if size > a.max_ratio * full:
                return None, "over-ratio", f"the delta ({size} B) is over {a.max_ratio:.0%} of the whole download ({full} B)"
            digest = sha256_file_raw(os.path.join(tmp, "best.delta"))
            name = nix32_raw(digest) + ".delta"
            os.replace(os.path.join(tmp, "best.delta"), os.path.join(out, name))
            be = prev_by_path[b]
            return {"path": p, "base": b, "base_nar_hash": sri(be["nar_hash"]), "base_nar_size": be["nar_size"],
                    "name": name, "file_hash": "sha256-" + base64.b64encode(digest).decode(), "file_size": size,
                    "window_log": w, "full_size": full}, None, None
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    t0 = time.monotonic()
    transient, transient_lock = [0], threading.Lock()
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, a.jobs, getattr(a, "fetch_jobs", 0) or 0)) as ex:
        for p, (entry, reason, why) in zip(sorted(pairs), ex.map(one, sorted(pairs))):
            if entry:
                result["files"].append(entry)
            else:
                result["skipped"].append({"path": p, "reason": reason, "why": why})
                if reason in DELTA_SKIP_FAILURES:
                    log(f"deltas: {p}: {reason}: {why}")
    write_json(table, result)
    saved = sum(e["full_size"] - e["file_size"] for e in result["files"])
    counts = {}
    for e in result["skipped"]:
        counts[e["reason"]] = counts.get(e["reason"], 0) + 1
    log(f"deltas: {len(pairs)} paths tried in {time.monotonic() - t0:.0f} s ({max(1, a.jobs)} zstd runs and "
        f"{max(1, a.jobs, getattr(a, 'fetch_jobs', 0) or 0)} paths at once)")
    if transient[0]:
        log(f"deltas: {transient[0]} bases skipped because a cache answered HTTP 429 or 5xx after its retries: those "
            "paths got a delta against another base, or none")
    log(f"deltas: {len(result['files'])} of {len(added)} new paths against {prev['release']}, "
        f"{sum(e['file_size'] for e in result['files'])} B instead of {sum(e['full_size'] for e in result['files'])} B "
        f"({saved} B saved); {len(result['skipped'])} without: "
        + (", ".join(f"{k} {counts[k]}" for k in DELTA_SKIP_EXPECTED + DELTA_SKIP_FAILURES if k in counts) or "none"))
    failed = {k: counts[k] for k in DELTA_SKIP_FAILURES if k in counts}
    if failed:
        # stdout: a workflow command the job shows as an annotation (the log lines go to stderr)
        print(f"::warning title=deltas::{sum(failed.values())} new paths have no delta because something failed: "
              + ", ".join(f"{k} {v}" for k, v in failed.items()) + " (each is in the log and in deltas.json)",
              flush=True)
    if failed.get("stage-nar"):
        raise StageBroken(f"{failed['stage-nar']} staged NARs do not read back as closure.json says: the merged stage "
                          "is broken, and publish would refuse it")
    return 0


def bind_deltas(artifact, clo, prev, sizes, max_ratio=DELTA_MAX_RATIO, say=None):
    """The publish job's check of deltas.json: [entry] that are for THIS closure, against the VERIFIED previous
    manifest, and are the files on disk. Anything else is dropped with a log line (the path is then downloaded
    whole), never a refused release.
    Each entry is bound on its own: its path is new against `prev`, and its base is a path of `prev` with the NAR
    hash and size the delta was made against (a client dumps that base from its store and refuses any other bytes,
    rimed delta.rs; it never reads `from`). So deltas made against an older release than `prev` (an older run
    published while this one was assembling) keep every entry whose base `prev` still holds; the rest are dropped.
    Measured on releases 2026.12.16.3 to .6 (deltas made against .3 and .4, bound to .4 and .5): 630 of 630, and
    71 to 136 of 615 (about 4 of 524 MB of NAR), where the release in between rebuilt the same packages."""
    say = say or log
    table = os.path.join(artifact, "deltas.json")
    if not os.path.exists(table):
        return []
    d = load_json(table)
    if prev is None:
        say(f"deltas: made against {d.get('from')}, but the channel offers nothing; publishing without deltas")
        return []
    if d.get("from") != prev["release"]:
        say(f"deltas: made against {d.get('from')}, but the channel offers {prev['release']} now (a release "
            "published meanwhile): each is kept only if its base is still that release's")
    prev_by_path = {e["path"]: e for e in prev["paths"]}
    keep, seen = [], set()
    for e in d.get("files", []):
        p, b = e.get("path"), e.get("base")
        why = None
        try:
            name = e.get("name", "")
            fn = os.path.join(artifact, "deltas", name)
            if p not in clo["paths"] or p in prev_by_path:
                why = "not a new path of this closure"
            elif p in seen:
                why = "a second delta for the path"
            elif b not in prev_by_path:
                why = "its base is not in the previous release"
            elif sri(prev_by_path[b]["nar_hash"]) != sri(e["base_nar_hash"]) \
                    or prev_by_path[b]["nar_size"] != e["base_nar_size"]:
                why = "its base is not the previous release's"
            elif not DELTA_NAME_RE.match(name) or not os.path.isfile(fn):
                why = f"no file {name!r}"
            elif os.path.getsize(fn) != e["file_size"]:
                why = "the file's size differs"
            else:
                digest = sha256_file_raw(fn)
                if "sha256-" + base64.b64encode(digest).decode() != e["file_hash"] or nix32_raw(digest) + ".delta" != name:
                    why = "the file's sha256 differs"
                elif e["window_log"] != delta_window_log(e["base_nar_size"], clo["paths"][p]["nar_size"]):
                    why = "its window is not the one the sizes need"
                elif not sizes.get(p) or e["file_size"] > max_ratio * sizes[p]:
                    why = f"over {max_ratio:.0%} of the published download size"
        except (KeyError, TypeError, ValueError) as x:
            why = f"malformed ({x})"
        if why:
            say(f"deltas: {p}: dropped: {why}")
            continue
        seen.add(p)
        keep.append(e)
    return keep


def staged_sizes(artifact):
    """{path: FileSize} of the staged (Rime-built) paths: what the narinfos publish pushes say. The early delta upload
    binds with these; publish_deltas binds again with the sizes the public check read back, which can differ for a
    path an earlier release published (Pages serves that release's narinfo, and the public check compares NarHash,
    NarSize and References with closure.json, not FileSize). A delta only the second binding keeps is uploaded by
    publish_deltas; one only the first kept stays an asset that no manifest names."""
    _, _, staged = load_stage(artifact)
    return {p: int(ni["FileSize"]) for p, (_, ni) in staged.items() if ni.get("FileSize")}


class EarlyDeltaUpload:
    """The bound deltas' release assets, uploaded on a thread while the public check waits for Pages to serve the
    narinfos (6 to 10 minutes after the push in releases 2026.12.19.7 and .8, where the deltas' uploads then took 5
    and 6 more). Bound against the staged sizes; a delta of an upstream path (no staged size) waits for the
    authoritative pass. Only a head start: publish_deltas still binds against the PUBLIC sizes and puts every bound
    delta, and put_assets skips an asset already uploaded at its size, so a failure here costs the time it saved and
    nothing else. Runs only after gh_fill returned: two put_assets on one release at once could both open a part."""

    def __init__(self, gh, release, artifact, entries):
        import threading
        self.error = None
        self.files = {e["name"]: os.path.join(artifact, "deltas", e["name"]) for e in entries}

        def run():
            try:
                if self.files:
                    _, n, why = gh.put_optional_assets(release, self.files, DELTA_UPLOAD_BUDGET)
                    log(f"deltas: {n} uploaded while Pages deploys")
                    if why:
                        raise Refused(why)
            except Exception as e:  # reported; the authoritative pass uploads what is missing
                self.error = e
                log(f"deltas: the early upload stopped ({e}); publish uploads what is missing after the public check")
        self.thread = threading.Thread(target=run, name="early-delta-upload", daemon=True)
        self.thread.start()

    def join(self):
        self.thread.join()


def publish_deltas(gh, release, artifact, entries):
    """Upload the bound deltas as release assets beside the NARs; [entry + file] for the ones that answer publicly.
    A delta only makes a download smaller: the release goes out without the ones that could not be uploaded."""
    if not entries:
        return []
    files = {e["name"]: os.path.join(artifact, "deltas", e["name"]) for e in entries}
    urls, uploaded, why = gh.put_optional_assets(release, files, DELTA_UPLOAD_BUDGET)
    if why:
        log(f"deltas: the uploads stopped ({why}); {len(files) - len(urls)} paths are published without their delta")
    entries = [e for e in entries if e["name"] in urls]

    def reachable(url):
        try:
            return http_reachable(url)
        # still unreachable after its tries: the path ships without its delta, as on a 404
        except Refused as err:
            return str(err)
    # NAR_URL_CONNECTIONS at once, as the public check asks the NARs' URLs: one at a time, the 450 deltas of release
    # 2026.12.19.8 were most of the 6 minutes between the public check and the manifest.
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(NAR_URL_CONNECTIONS) as pool:
        codes = dict(zip([urls[e["name"]] for e in entries], pool.map(reachable, [urls[e["name"]] for e in entries])))
    out = []
    for e in entries:
        url = urls[e["name"]]
        tag = url.rsplit("/", 2)[-2]
        code = codes[url]
        if code != 200:
            log(f"deltas: {url} answered {code}; {e['path']} is published without its delta")
            continue
        out.append(dict(e, file=f"{tag}/{e['name']}"))
    log(f"deltas: {len(out)} published ({uploaded} uploaded now)")
    return out


def channel_manifest(reg, channel, fulcio_root, signers, issuer):
    """The manifest `channel` offers now, VERIFIED (None when the channel offers nothing)."""
    with tempfile.TemporaryDirectory() as w:
        if not reg.tag_state(CHANNELS_TAG):
            return None
        _, data, _, _ = verify_object(reg, CHANNELS_TAG, MEDIA_CHANNELS, fulcio_root, signers, issuer, w)
        e = next((e for e in json.loads(data).get("channels", []) if e["channel"] == channel), None)
        if e is None:
            return None
        _, mdata, _, _ = verify_object(reg, e["digest"], MEDIA_RELEASE, fulcio_root, signers, issuer,
                                       os.path.join(w, "m"))
        return json.loads(mdata)


# ── the manifest ───────────────────────────────────────────────────────────────────────────────────────────────────

def cache_block(cache_url_hint, cache_keys, upstream=None):
    """The manifest's `cache`: where clients substitute from, and the keys they trust (build_manifest; `unchanged`
    compares what edge offers with this, so a new cache URL or key is a release even when no toplevel moved)."""
    cache = {"url_hint": cache_url_hint, "keys": list(cache_keys)}
    if upstream is not None:
        cache["keys"] = list(dict.fromkeys(list(cache_keys) + list(upstream["keys"])))
        cache["upstream"] = {"url_hint": upstream["url_hint"], "keys": list(upstream["keys"])}
    return cache


# What a release publishes that its closure does not show (`unchanged`): the release tool that wrote the manifest
# (its store path covers rime_nix_release.py, the delta tool and every program they run) and the bridge payload's
# tools (the store path of .#rime-bridge-payload: nix/pkgs/rime-bridge/payload.nix and the scripts it wraps). Their
# digest is an annotation of the manifest's OCI object, which the signature covers; clients ignore annotations.
INPUTS_ANNOTATION = "org.rimeos.release.inputs"


def release_inputs(tool, payload_tools):
    """The INPUTS_ANNOTATION value: sha256 of the tool's and the payload tools' store paths."""
    return "sha256:" + sha256_hex(canonical({"tool": tool, "payload_tools": payload_tools or None}))


def this_tool():
    """This program's own file, resolved: in a release job, a path in the store of the built .#rime-nix-release."""
    return os.path.realpath(os.path.abspath(__file__))


def build_manifest(clo, plan, sizes, *, release, previous, issued, source, cache_url_hint, cache_keys,
                   previous_manifest=None, security=(), mass_rebuild=False, upstream=None, deltas=()):
    """deltas: bind_deltas/publish_deltas entries (each with `file`), listed in delta.files.
    upstream: None (one cache holds the whole closure: the S3 backend) or {"url_hint", "keys", "paths"} (the
    GitHub backend: those paths come from cache.nixos.org; cache.keys then lists its keys too, and each such path
    carries origin "upstream")."""
    refs = {p: i["references"] for p, i in clo["paths"].items()}
    table = sorted(clo["paths"])
    idx = {p: n for n, p in enumerate(table)}
    variants = {}
    for name, v in sorted(clo["variants"].items()):
        pv = plan["variants"].get(name)
        if pv is None:
            raise Refused(f"variant {name} is in closure.json but not in the release plan")
        if pv["toplevel"] != v["toplevel"]:
            raise Refused(f"variant {name}: the plan's toplevel {pv['toplevel']} is not the built {v['toplevel']}")
        clos = closure_of(v["toplevel"], refs)
        comps = {}
        dropped = 0
        for slug, ps in sorted(pv.get("components", {}).items()):
            keep = sorted({idx[p] for p in ps if p in clos})
            dropped += len([p for p in ps if p not in clos])
            if keep:
                comps[slug] = keep
        if dropped:
            log(f"variant {name}: {dropped} component paths are not in the toplevel's closure (not listed)")
        b = v["boot"]
        variants[name] = {
            "toplevel": idx[v["toplevel"]],
            "boot": {"kernel": idx[b["kernel"]], "initrd": idx[b["initrd"]],
                     "kernel_modules": idx[b["kernel_modules"]], "kernel_params": b["kernel_params"]},
            "components": comps,
        }
    refuse_non_redistributable(clo, plan)
    catalogue = []
    for c in plan.get("catalogue", []):
        if c["out"] not in idx:
            raise Refused(f"catalogue entry {c['name']}: {c['out']} is not in closure.json")
        entry = {"name": c["name"], "version": c["version"], "out": idx[c["out"]], "class": 2}
        # A device-built app (R14): `out` is its derivation, which the machine fetches and builds; anything else is
        # a built output the machine fetches from the cache.
        if c.get("build", "cache") == "device":
            if not c["out"].endswith(".drv"):
                raise Refused(f"catalogue entry {c['name']}: built on the device, but {c['out']} is not a derivation")
            entry["build"] = "device"
        elif c.get("build", "cache") != "cache" or c["out"].endswith(".drv"):
            raise Refused(f"catalogue entry {c['name']}: {c['out']} with build {c.get('build')!r}")
        catalogue.append(entry)
    paths = []
    for p in table:
        i = clo["paths"][p]
        fs = sizes.get(p)
        if not fs:
            raise Refused(f"{p}: no public file size")
        entry = {"path": p, "nar_hash": sri(i["nar_hash"]), "nar_size": i["nar_size"], "file_size": fs,
                 "references": sorted(idx[r] for r in i["references"])}
        if upstream is not None:
            entry["origin"] = "upstream" if p in upstream["paths"] else "rime"
        paths.append(entry)
    delta = None
    nixpkgs_moved = False
    if previous_manifest:
        prev_paths = {e["path"] for e in previous_manifest["paths"]}
        nixpkgs_moved = offered_source(previous_manifest, "nixpkgs", "the previous release") != source["nixpkgs"]
        if "plain" in clo["variants"]:
            new = [p for p in closure_of(clo["variants"]["plain"]["toplevel"], refs) if p not in prev_paths]
            delta = {"from": previous_manifest["release"], "variant": "plain", "paths": len(new),
                     "file_size": sum(sizes[p] for p in new)}
            if deltas:
                by = {e["path"]: e for e in deltas}
                delta["files"] = [{"path": idx[e["path"]], "base": e["base"], "base_nar_hash": sri(e["base_nar_hash"]),
                                   "base_nar_size": e["base_nar_size"], "file": e["file"], "file_hash": e["file_hash"],
                                   "file_size": e["file_size"], "window_log": e["window_log"]}
                                  for e in sorted(deltas, key=lambda e: idx[e["path"]])]
                delta["delta_size"] = sum(by[p]["file_size"] if p in by else sizes[p] for p in new)
    cache = cache_block(cache_url_hint, cache_keys, upstream)
    return {
        "schema": 1,
        "kind": "rime-nixos-release",
        "release": release,
        "issued": int(issued),
        "previous": previous,
        "system": "x86_64-linux",
        "store_dir": STORE_DIR,
        "source": source,
        "cache": cache,
        "variants": variants,
        "catalogue": catalogue,
        "paths": paths,
        "batch": {"mass_rebuild": bool(mass_rebuild), "nixpkgs_moved": nixpkgs_moved, "security": list(security)},
        "delta": delta,
    }


def validate(m):
    """§3.2, the publisher's copy. Returns a list of reasons; empty means valid."""
    errs = []
    if not isinstance(m, dict):
        return ["the manifest is not a JSON object"]
    if m.get("schema") != 1:
        return [f"schema {m.get('schema')!r} is not 1 (a higher one needs a newer rime)"]
    for k, want in (("kind", "rime-nixos-release"), ("system", "x86_64-linux"), ("store_dir", STORE_DIR)):
        if m.get(k) != want:
            errs.append(f"{k} is {m.get(k)!r}, not {want!r}")
    try:
        parse_release(m.get("release"))
    except ValueError as e:
        errs.append(str(e))
    if m.get("previous") is not None:
        try:
            parse_release(m["previous"])
        except ValueError as e:
            errs.append("previous: " + str(e))
    src = m.get("source") or {}
    for k in ("rime_os", "rime_shell", "nixpkgs"):
        if not SHA40_RE.match(str(src.get(k, ""))):
            errs.append(f"source.{k} is not a 40-hex revision")
    keys = (m.get("cache") or {}).get("keys")
    if not isinstance(keys, list) or not keys:
        errs.append("cache.keys is empty")
    else:
        for k in keys:
            if not valid_key(k):
                errs.append(f"cache.keys: {k!r} is not <name>:<base64 of 32 bytes>")
    upstream = (m.get("cache") or {}).get("upstream")
    if upstream is not None:
        ukeys = upstream.get("keys") if isinstance(upstream, dict) else None
        if not isinstance(ukeys, list) or not ukeys or not all(valid_key(k) for k in ukeys):
            errs.append("cache.upstream.keys is empty or malformed")
        elif not set(ukeys) <= set(keys or []):
            errs.append("cache.upstream.keys are not all in cache.keys")
    paths = m.get("paths")
    if not isinstance(paths, list) or not paths:
        return errs + ["paths is empty"]
    n = len(paths)
    seen = set()
    refs = {}

    def ok_index(i):
        return isinstance(i, int) and not isinstance(i, bool) and 0 <= i < n

    prev = None
    for i, e in enumerate(paths):
        p = e.get("path") if isinstance(e, dict) else None
        if not valid_store_path(p):
            errs.append(f"paths[{i}]: {p!r} is not a store path")
            continue
        if p in seen:
            errs.append(f"paths[{i}]: {p} appears twice")
        if prev is not None and p < prev:
            errs.append(f"paths[{i}]: the table is not sorted by path")
        prev = p
        seen.add(p)
        try:
            if sri(e.get("nar_hash")) != e.get("nar_hash"):
                errs.append(f"paths[{i}]: nar_hash is not in SRI form")
        except ValueError as x:
            errs.append(f"paths[{i}]: {x}")
        for k in ("nar_size", "file_size"):
            v = e.get(k)
            if not isinstance(v, int) or isinstance(v, bool) or v <= 0:
                errs.append(f"paths[{i}]: {k} {v!r} is not a positive integer")
        origin = e.get("origin")
        if upstream is None and origin is not None:
            errs.append(f"paths[{i}]: origin without cache.upstream")
        elif upstream is not None and origin not in ("rime", "upstream"):
            errs.append(f"paths[{i}]: origin {origin!r} is not rime or upstream")
        r = e.get("references")
        if not isinstance(r, list) or not all(ok_index(x) for x in r):
            errs.append(f"paths[{i}]: a reference is out of range")
            refs[i] = []
        else:
            refs[i] = r

    def closure(i):
        return closure_of(i, refs)

    variants = m.get("variants")
    if not isinstance(variants, dict) or not variants:
        errs.append("variants is empty")
        variants = {}
    for name, v in variants.items():
        t = v.get("toplevel") if isinstance(v, dict) else None
        if not ok_index(t):
            errs.append(f"variants.{name}.toplevel is out of range")
            continue
        clo = closure(t)
        boot = v.get("boot") or {}
        for k in ("kernel", "initrd", "kernel_modules"):
            if not ok_index(boot.get(k)):
                errs.append(f"variants.{name}.boot.{k} is out of range")
            elif boot[k] not in clo:
                errs.append(f"variants.{name}.boot.{k} is not in the toplevel's closure")
        if not isinstance(boot.get("kernel_params"), list):
            errs.append(f"variants.{name}.boot.kernel_params is not a list")
        for slug, ix in (v.get("components") or {}).items():
            for x in ix:
                if not ok_index(x):
                    errs.append(f"variants.{name}.components.{slug}: index out of range")
                elif x not in clo:
                    errs.append(f"variants.{name}.components.{slug}: {paths[x]['path']} is not in the closure")
    for c in m.get("catalogue") or []:
        if not ok_index(c.get("out")):
            errs.append(f"catalogue {c.get('name')!r}: out is out of range")
        elif c.get("class") != 2:
            errs.append(f"catalogue {c.get('name')!r}: class is not 2")
        elif c.get("build", "cache") not in ("cache", "device"):
            errs.append(f"catalogue {c.get('name')!r}: build is neither cache nor device")
        elif (c.get("build") == "device") != paths[c["out"]]["path"].endswith(".drv"):
            errs.append(f"catalogue {c.get('name')!r}: a device build names a derivation, a cache build an output")
    errs += validate_delta(m.get("delta"), paths, ok_index)
    return errs


def validate_delta(d, paths, ok_index):
    """The delta table (§3.1, delta.md §7). Its `files` are what clients download in place of whole paths."""
    if d is None:
        return []
    if not isinstance(d, dict):
        return ["delta is not an object"]
    errs = []
    files = d.get("files")
    if files is None:
        return errs
    if not isinstance(files, list):
        return ["delta.files is not a list"]

    def pos_int(v):
        return isinstance(v, int) and not isinstance(v, bool) and v > 0

    seen = set()
    for i, e in enumerate(files):
        w = f"delta.files[{i}]"
        if not isinstance(e, dict):
            errs.append(f"{w} is not an object")
            continue
        if not ok_index(e.get("path")):
            errs.append(f"{w}.path is out of range")
            continue
        if e["path"] in seen:
            errs.append(f"{w}: a second delta for {paths[e['path']]['path']}")
        seen.add(e["path"])
        if not valid_store_path(e.get("base")) or e.get("base") == paths[e["path"]].get("path"):
            errs.append(f"{w}.base is not another store path")
        for k in ("base_nar_hash", "file_hash"):
            try:
                if sri(e.get(k)) != e.get(k):
                    errs.append(f"{w}.{k} is not in SRI form")
            except ValueError as x:
                errs.append(f"{w}.{k}: {x}")
        for k in ("base_nar_size", "file_size"):
            if not pos_int(e.get(k)):
                errs.append(f"{w}.{k} is not a positive integer")
        if not isinstance(e.get("file"), str) or not DELTA_FILE_RE.match(e["file"]):
            errs.append(f"{w}.file is not <release tag>/<nix32>.delta")
        wl = e.get("window_log")
        if not isinstance(wl, int) or isinstance(wl, bool) or not DELTA_LONG <= wl <= 31:
            errs.append(f"{w}.window_log is not {DELTA_LONG}..31")
    # 0 is a real figure: `delta_size` counts the plain variant's new paths, and a release that changes only another
    # variant (a desktop's packages) gives plain none, while `files` still lists that variant's deltas.
    ds = d.get("delta_size")
    if files and not (isinstance(ds, int) and not isinstance(ds, bool) and ds >= 0):
        errs.append("delta.delta_size is not an integer of 0 or more")
    elif files and ds == 0 and d.get("paths") != 0:
        errs.append("delta.delta_size is 0 although the plain variant has new paths")
    return errs


def cmd_manifest(a):
    clo = load_json(a.closure)
    plan = load_json(a.plan)
    sizes = load_json(a.public)
    prev = load_json(a.previous_manifest) if a.previous_manifest else None
    m = build_manifest(clo, plan, sizes, release=a.release, previous=a.previous or None, issued=a.issued or time.time(),
                       source={"rime_os": a.rime_os, "rime_shell": a.rime_shell, "nixpkgs": a.nixpkgs},
                       cache_url_hint=a.cache_url_hint, cache_keys=a.cache_key, previous_manifest=prev,
                       security=a.security, mass_rebuild=a.mass_rebuild)
    errs = validate(m)
    if errs:
        raise Refused("the manifest does not validate: " + "; ".join(errs[:10]))
    with open(a.out, "wb") as f:
        f.write(canonical(m))


def cmd_validate(a):
    with open(a.manifest, "rb") as f:
        raw = f.read()
    try:
        m = json.loads(raw)
    except json.JSONDecodeError as e:
        print(f"invalid: not JSON: {e}")
        return 1
    errs = validate(m)
    if not errs and a.canonical and canonical(m) != raw:
        errs = ["not in canonical form (sorted keys, no whitespace)"]
    for e in errs:
        print(f"invalid: {e}")
    if not errs:
        print("valid")
    return 1 if errs else 0


# ── OCI objects ────────────────────────────────────────────────────────────────────────────────────────────────────

def pack(payload, media, out, annotations):
    """One-layer OCI image manifest in skopeo's dir: layout. Returns the manifest digest."""
    os.makedirs(out, exist_ok=True)
    cfg = b"{}"
    for blob in (payload, cfg):
        with open(os.path.join(out, sha256_hex(blob)), "wb") as f:
            f.write(blob)
    man = canonical({
        "schemaVersion": 2,
        "mediaType": OCI_MANIFEST,
        "artifactType": media,
        "config": {"mediaType": OCI_CONFIG, "digest": "sha256:" + sha256_hex(cfg), "size": len(cfg)},
        "layers": [{"mediaType": media, "digest": "sha256:" + sha256_hex(payload), "size": len(payload)}],
        "annotations": dict(sorted(annotations.items())),
    })
    with open(os.path.join(out, "manifest.json"), "wb") as f:
        f.write(man)
    with open(os.path.join(out, "version"), "w") as f:
        f.write("Directory Transport Version: 1.1\n")
    return "sha256:" + sha256_hex(man)


class Registry:
    """skopeo for transport (the client's own transport), cosign for signing."""

    def __init__(self, repo, tls_verify=True, cosign="cosign"):
        self.repo = repo
        self.tls = tls_verify
        self.cosign = cosign

    def _tls(self, flag):
        return [] if self.tls else [f"--{flag}-tls-verify=false"]

    def tag_state(self, tag):
        p = run(["skopeo", "--insecure-policy", "inspect", "--raw"] + ([] if self.tls else ["--tls-verify=false"])
                + [f"docker://{self.repo}:{tag}"], check=False, quiet=True)
        if p.returncode == 0:
            return "sha256:" + sha256_hex(p.stdout)
        err = p.stderr.decode(errors="replace")
        if "manifest unknown" in err or "not found" in err.lower() or "name unknown" in err:
            return None
        raise Refused(f"cannot read {self.repo}:{tag}: {err.strip()[-500:]}")

    def resolve(self, tag):
        """Exactly verify::resolve's call."""
        p = run(["skopeo", "--insecure-policy", "inspect", "--format", "{{.Digest}}"]
                + ([] if self.tls else ["--tls-verify=false"]) + [f"docker://{self.repo}:{tag}"])
        return p.stdout.decode().strip()

    def push(self, src_dir, tag):
        local = "sha256:" + sha256_hex(open(os.path.join(src_dir, "manifest.json"), "rb").read())
        run(["skopeo", "--insecure-policy", "copy", "--preserve-digests"] + self._tls("dest")
            + [f"dir:{src_dir}", f"docker://{self.repo}:{tag}"])
        remote = self.tag_state(tag)
        if remote != local:
            raise Refused(f"pushed {local} to {tag}, the registry answers {remote}")
        return local

    def fetch(self, ref, out):
        shutil.rmtree(out, ignore_errors=True)
        run(["skopeo", "--insecure-policy", "copy"] + self._tls("src") + [f"docker://{ref}", f"dir:{out}"], quiet=True)

    def sign(self, digest, test_signing=None):
        ref = f"{self.repo}@{digest}"
        if test_signing:
            log("SIGNING WITH A TEST KEY (stand-in only): " + test_signing)
            env = dict(os.environ, COSIGN_PASSWORD="")
            cmd = [self.cosign, "sign", "--yes", "--key", os.path.join(test_signing, "cosign.key"),
                   "--certificate", os.path.join(test_signing, "leaf.pem"),
                   "--certificate-chain", os.path.join(test_signing, "chain.pem"), "--tlog-upload=false"]
            if not self.tls:
                cmd.append("--allow-http-registry")
            run(cmd + [ref], env=env)
        else:
            # Keyless: the GitHub OIDC token of this job, Fulcio, Rekor. Only nix-release.yml on main can get here.
            run([self.cosign, "sign", "--yes", ref])


# ── the self-check: verify.rs, ported ──────────────────────────────────────────────────────────────────────────────

def der_tlv(b, i):
    tag = b[i]
    ln = b[i + 1]
    j = i + 2
    if ln & 0x80:
        n = ln & 0x7F
        ln = int.from_bytes(b[j:j + n], "big")
        j += n
    return tag, j, j + ln


def der_children(b, start, end):
    out = []
    i = start
    while i < end:
        t, s, e = der_tlv(b, i)
        out.append((t, s, e))
        i = e
    return out


def oid_bytes(dotted):
    parts = [int(x) for x in dotted.split(".")]
    out = bytearray([parts[0] * 40 + parts[1]])
    for v in parts[2:]:
        enc = [v & 0x7F]
        v >>= 7
        while v:
            enc.append(0x80 | (v & 0x7F))
            v >>= 7
        out.extend(reversed(enc))
    return bytes(out)


def cert_extensions(der):
    """{oid-bytes: extnValue bytes} of an X.509 certificate."""
    _, s, e = der_tlv(der, 0)
    _, ts, te = der_children(der, s, e)[0]
    exts = {}
    for t, s2, e2 in der_children(der, ts, te):
        if t == 0xA3:  # [3] EXPLICIT Extensions
            _, ss, se = der_tlv(der, s2)
            for _, xs, xe in der_children(der, ss, se):
                kids = der_children(der, xs, xe)
                oid = der[kids[0][1]:kids[0][2]]
                val = kids[-1]
                exts[oid] = der[val[1]:val[2]]
    return exts


def pem_to_der(pem):
    body = re.search(r"-----BEGIN CERTIFICATE-----(.*?)-----END CERTIFICATE-----", pem, re.S)
    if not body:
        raise ValueError("no certificate in PEM")
    return base64.b64decode("".join(body.group(1).split()))


def cert_san_uris(der):
    v = cert_extensions(der).get(oid_bytes("2.5.29.17"))
    if v is None:
        return []
    _, s, e = der_tlv(v, 0)
    return [v[cs:ce].decode() for t, cs, ce in der_children(v, s, e) if t == 0x86]


def cert_issuer(der):
    exts = cert_extensions(der)
    raw = exts.get(oid_bytes("1.3.6.1.4.1.57264.1.8"))
    if raw is not None:
        t, s, e = der_tlv(raw, 0)
        if t == 0x0C:
            return raw[s:e].decode()
    raw = exts.get(oid_bytes("1.3.6.1.4.1.57264.1.1"))
    if raw is not None:
        # Fulcio writes .1.1 as the raw string; tolerate a DER UTF8String wrapper as verify.rs does.
        if len(raw) >= 2 and raw[0] == 0x0C and raw[1] == len(raw) - 2:
            raw = raw[2:]
        return raw.decode()
    return None


def verify_sig_dir(sigdir, repo, digest, fulcio_root, signers, issuer):
    """The `.sig` object for `digest`, already fetched into `sigdir`. Raises Refused; returns the signer."""
    man = load_json(os.path.join(sigdir, "manifest.json"))
    layers = man.get("layers") or []
    if not layers:
        raise Refused("the signature object has no layers")
    lay = layers[0]
    if lay.get("mediaType") != SIG_LAYER:
        raise Refused(f"the signature layer is {lay.get('mediaType')}, not simple signing")
    ann = lay.get("annotations") or {}
    if ANN_SIG not in ann or ANN_CERT not in ann:
        raise Refused("the signature carries no signature or no certificate (keyless cosign writes both)")
    hexd = lay["digest"].split(":", 1)[1]
    with open(os.path.join(sigdir, hexd), "rb") as f:
        payload = f.read()
    if sha256_hex(payload) != hexd:
        raise Refused("the signed payload does not match its layer digest")
    doc = json.loads(payload)
    crit = doc.get("critical") or {}
    if (crit.get("image") or {}).get("docker-manifest-digest") != digest:
        raise Refused(f"the signature covers {(crit.get('image') or {}).get('docker-manifest-digest')}, not {digest}")
    sref = (crit.get("identity") or {}).get("docker-reference", "")
    if repo_of(sref) != repo_of(repo):
        raise Refused(f"the signature covers an object in {sref}, not in {repo}")
    with tempfile.TemporaryDirectory() as w:
        leaf, pub, sig, pl, chain, root = (os.path.join(w, n) for n in ("leaf.pem", "pub.pem", "sig", "payload", "chain.pem", "root.pem"))
        open(leaf, "w").write(ann[ANN_CERT])
        open(sig, "wb").write(base64.b64decode(ann[ANN_SIG]))
        open(pl, "wb").write(payload)
        shutil.copy(fulcio_root, root)
        p = run(["openssl", "x509", "-pubkey", "-noout", "-in", leaf], check=False, quiet=True)
        if p.returncode:
            raise Refused("the certificate does not parse")
        open(pub, "wb").write(p.stdout)
        if run(["openssl", "dgst", "-sha256", "-verify", pub, "-signature", sig, pl], check=False, quiet=True).returncode:
            raise Refused("the signature does not verify against the certificate's public key")
        p = run(["openssl", "x509", "-noout", "-startdate", "-dateopt", "iso_8601", "-in", leaf], check=False, quiet=True)
        at = int(datetime.datetime.strptime(p.stdout.decode().strip().split("=", 1)[1], "%Y-%m-%d %H:%M:%SZ")
                 .replace(tzinfo=datetime.timezone.utc).timestamp())
        cmd = ["openssl", "verify", "-CAfile", root, "-attime", str(at)]
        if ann.get(ANN_CHAIN):
            open(chain, "w").write(ann[ANN_CHAIN])
            cmd += ["-untrusted", chain]
        p = run(cmd + [leaf], check=False, quiet=True)
        if p.returncode:
            raise Refused("the signing certificate does not chain to the pinned Fulcio root: "
                          + (p.stdout + p.stderr).decode(errors="replace").strip()[-300:])
    der = pem_to_der(ann[ANN_CERT])
    sans = cert_san_uris(der)
    if not sans:
        raise Refused("the signing certificate names no identity")
    if sans[0] not in signers:
        raise Refused(f"signed by {sans[0]}, and the release expects {' or '.join(signers)}")
    got = cert_issuer(der)
    if got != issuer:
        raise Refused(f"the identity was vouched for by {got}, not {issuer}")
    return sans[0]


def verify_object(reg, ref, media, fulcio_root, signers, issuer, work):
    """Resolve, verify the signature, then read the layer BY that digest (verify::artifact_layer_at)."""
    digest = ref if ref.startswith("sha256:") else reg.resolve(ref)
    if not re.match(r"^sha256:[0-9a-f]{64}$", digest):
        raise Refused(f"{ref} resolved to {digest!r}")
    os.makedirs(work, exist_ok=True)
    sigdir = os.path.join(work, "sig")
    reg.fetch(f"{reg.repo}:{digest.replace(':', '-')}.sig", sigdir)
    signer = verify_sig_dir(sigdir, reg.repo, digest, fulcio_root, signers, issuer)
    objdir = os.path.join(work, "obj")
    reg.fetch(f"{reg.repo}@{digest}", objdir)
    raw = open(os.path.join(objdir, "manifest.json"), "rb").read()
    if "sha256:" + sha256_hex(raw) != digest:
        raise Refused("the object read is not the digest that was verified")
    man = json.loads(raw)
    lay = (man.get("layers") or [{}])[0]
    if lay.get("mediaType") != media or man.get("artifactType") != media:
        raise Refused(f"the object is {lay.get('mediaType')}, not {media}")
    hexd = lay["digest"].split(":", 1)[1]
    data = open(os.path.join(objdir, hexd), "rb").read()
    if sha256_hex(data) != hexd:
        raise Refused("the layer does not match its digest")
    return digest, data, signer, man.get("annotations") or {}


def cmd_verify(a):
    reg = Registry(a.repo, tls_verify=not a.plain_http)
    media = MEDIA_CHANNELS if a.channels else MEDIA_RELEASE
    with tempfile.TemporaryDirectory() as w:
        try:
            digest, data, signer, _ = verify_object(reg, a.ref, media, a.fulcio_root, a.signer or [NIX_SIGNER],
                                                    a.issuer, w)
        except Refused as e:
            print(f"refused: {e}")
            return 1
    obj = json.loads(data)
    if not a.channels:
        errs = validate(obj)
        if errs:
            print("refused: " + "; ".join(errs[:5]))
            return 1
    else:
        left = obj.get("expires", 0) - time.time()
        if a.min_left is not None and left < a.min_left:
            print(f"refused: the channel document has {left / 86400:.1f} days left")
            return 1
    print(json.dumps({"digest": digest, "signer": signer, "release": obj.get("release")}))
    return 0


# ── the channel document ───────────────────────────────────────────────────────────────────────────────────────────

def next_channels(current, repository, now, *, set_entry=None, entry_releases=None):
    """The next channel document: serial + 1, a fresh 14-day expiry, every other entry carried forward.

    set_entry: {"channel", "digest", "release", "percent", "halt", "reason"}. entry_releases maps a digest the
    current document names to its (verified) release ID, for the never-backward rule (§4)."""
    serial = int(current["serial"]) + 1 if current else 1
    entries = {e["channel"]: dict(e) for e in (current or {}).get("channels", [])}
    if current and current.get("repository") != repository:
        raise Refused(f"the live document names {current.get('repository')}, not {repository}")
    if set_entry:
        ch = set_entry["channel"]
        if ch not in CHANNELS:
            raise Refused(f"unknown channel {ch!r}")
        if not re.match(r"^sha256:[0-9a-f]{64}$", set_entry["digest"]):
            raise Refused(f"bad digest {set_entry['digest']!r}")
        pct = set_entry.get("percent", 100)
        if not isinstance(pct, int) or isinstance(pct, bool) or not 0 <= pct <= 100:
            raise Refused(f"percent {pct!r} is not 0-100")
        new_rel = set_entry["release"]
        parse_release(new_rel)
        old = entries.get(ch)
        if old:
            old_rel = old.get("release") or (entry_releases or {}).get(old["digest"])
            if old_rel is None:
                raise Refused(f"{ch} offers {old['digest']}, whose release is unknown; refusing to compare")
            if parse_release(new_rel) < parse_release(old_rel):
                raise Refused(f"{ch} offers {old_rel}; {new_rel} is older. Fix forward: halt and release again")
        e = {"channel": ch, "digest": set_entry["digest"], "percent": pct, "halt": bool(set_entry.get("halt", False)),
             "release": new_rel}
        if set_entry.get("reason"):
            e["reason"] = str(set_entry["reason"])
        entries[ch] = e
    return {
        "schema": 1,
        "serial": serial,
        "issued": int(now),
        "expires": int(now) + DOC_LIFETIME,
        "repository": repository,
        "channels": [entries[c] for c in sorted(entries, key=lambda c: CHANNELS.index(c) if c in CHANNELS else 99)],
    }


def cmd_channels(a):
    cur = load_json(a.current) if a.current else None
    now = a.now or time.time()
    if a.check_live:
        left = cur["expires"] - now
        if left < DOC_MIN_LEFT:
            print(f"the live channel document has {left / 86400:.1f} days left (under 7): the refresh is broken")
            return 1
        print(f"the live channel document has {left / 86400:.1f} days left")
        return 0
    entry = None
    if a.set:
        entry = {"channel": a.set, "digest": a.digest, "release": a.release, "percent": a.percent,
                 "halt": a.halt == "true", "reason": a.reason}
    doc = next_channels(cur, a.repository, now, set_entry=entry)
    with open(a.out, "wb") as f:
        f.write(canonical(doc))
    return 0


# ── release IDs ────────────────────────────────────────────────────────────────────────────────────────────────────

def next_release_id(script, today, os_rev, shell_rev, candidates):
    """next-release-id with its published-* inputs = the newest of the candidates (bootc :daily, Nix edge)."""
    cands = [c for c in candidates if c and c.get("id") and RELEASE_RE.match(c["id"])]

    def ask(pub):
        p = run([script, today, os_rev, shell_rev, pub["id"], pub.get("os", ""), pub.get("shell", "")])
        rid = p.stdout.decode().strip()
        parse_release(rid)
        return rid

    rid = ask(max(cands, key=lambda c: parse_release(c["id"])) if cands else {"id": "", "os": "", "shell": ""})
    # A reissue of one candidate's ID must still be newer than every OTHER candidate, or publish refuses it as "not
    # newer". It happened three times (runs 42907767160, 43794108179, 44216463487): a Nix-only merge published Nix
    # release X, the next bootc release (build-image reads only bootc's own :daily) was ALSO named X, and the Nix
    # release of that same source followed bootc's X as a reissue. Count on from the other candidate instead: on such
    # a day bootc and Nix name the same source differently.
    others = [c for c in cands if (c.get("os", ""), c.get("shell", "")) != (os_rev, shell_rev)]
    for _ in range(len(others)):
        held = [c for c in others if parse_release(c["id"]) >= parse_release(rid)]
        if not held:
            break
        rid = ask(max(held, key=lambda c: parse_release(c["id"])))
    return rid


# ── the publish job ────────────────────────────────────────────────────────────────────────────────────────────────

def before_push_hook(a):
    """RIME_TEST_BEFORE_PUSH (a shell command the VM test uses to move rime-cache main mid-publish) is honoured only
    in a run signed with a TEST key (--test-signing): a real publish never executes a command from its environment."""
    return os.environ.get("RIME_TEST_BEFORE_PUSH") if a.test_signing else None


def refuse_non_redistributable(clo, plan):
    """R14 (nix/redistributable.nix): a path the plan names as not redistributable (a vendor app the public cache never
    carries, its verified vendor files, its vendor download) must not be in what is published. Exact store paths, so a
    renamed package cannot slip past a name match. Such an app reaches machines as its derivation only (catalogue
    `build: device`): each machine fetches the vendor file itself, from the pinned URL and hash, and builds it."""
    banned = set(plan.get("non_redistributable", []))
    for p in banned:
        if not valid_store_path(p):
            raise Refused(f"the plan's non_redistributable list names {p!r}, which is not a store path")
    leaked = sorted(banned & set(clo["paths"]))
    if leaked:
        raise Refused(f"{len(leaked)} path(s) that may not be redistributed are in the publish set "
                      f"(nix/redistributable.nix): {', '.join(leaked[:5])}")


def refuse_unpublishable(plan, allow_test_variants):
    """A variant marked publishable = false (a test configuration, e.g. rime-vm's test account) never ships, unless
    the stand-in passes --allow-test-variants."""
    for name, v in sorted(plan["variants"].items()):
        if not v.get("publishable") and not allow_test_variants:
            raise Refused(f"variant {name} is not publishable ({v.get('note', 'test configuration')})")


def source_problem(repo, old, new):
    """None when commit `old` is `new` or an ancestor of it in the git repository `repo`; else why that is not shown.
    Only `new`'s own full history is needed: an ancestor of it is in it. A shallow clone proves nothing (a missing
    ancestor reads like "not an ancestor"), so it is refused, and so is every git answer other than "is ancestor".
    Only what the clone holds counts: the publish job's checkout is blobless, a promisor clone, and git would fetch a
    missing object from its remote on demand. GIT_NO_LAZY_FETCH=1 turns that off, so a commit the history does not
    hold reads as missing instead of being fetched by its SHA."""
    if old == new:
        return None
    if not repo:
        return "no history was given to show that"
    env = dict(os.environ, GIT_NO_LAZY_FETCH="1")

    def g(*args):
        return subprocess.run(["git", "-C", repo, *args], capture_output=True, env=env)
    p = g("rev-parse", "--is-shallow-repository")
    if p.returncode != 0:
        return f"{repo} is not a git repository"
    if p.stdout.strip() != b"false":
        return f"{repo} is a shallow clone, whose history cannot show that"
    if g("cat-file", "-e", f"{new}^{{commit}}").returncode != 0:
        return f"{new} is not in {repo}"
    rc = g("merge-base", "--is-ancestor", old, new).returncode
    if rc == 0:
        return None
    if rc == 1:
        return f"{new} does not descend from {old}"
    return f"{old} is not in the history of {new}"


def offered_source(m, key, what):
    """The 40-hex commit `key` (rime_os, rime_shell or nixpkgs) of manifest `m` (`what`: "what edge offers", "the
    previous release"). A signature proves who wrote a manifest, not that it carries every field: one without the
    commit is refused here, by name, before a None reaches git or a comparison as a commit."""
    src = m.get("source")
    v = src.get(key) if isinstance(src, dict) else None
    if not isinstance(v, str) or not SHA40_RE.match(v):
        raise Refused(f"{what} is release {m.get('release', '?')}, whose manifest names no {key.replace('_', '-')} "
                      f"commit (source.{key} is {v!r}): this release cannot be compared with it, so nothing is "
                      "published. Point the channel at a release whose manifest carries its source, then release "
                      "again")
    return v


def refuse_older_source(a, prev):
    """A channel never moves to older source by accident. Re-running an OLD failed run after a newer release gets a
    new, date-based release ID and would offer the older commits; so the rime-os and rime-shell commits of this
    release must each be the commit `prev` (what a.channel offers now, verified) names, or descend from it.
    --allow-older-source is the deliberate rollback (the workflow's rollback input)."""
    if not prev:
        return
    src = prev.get("source") if isinstance(prev.get("source"), dict) else {}
    if getattr(a, "allow_older_source", False):
        log(f"source: --allow-older-source: {a.channel} offers {prev['release']} (rime-os {src.get('rime_os')}, "
            f"rime-shell {src.get('rime_shell')}); not checking that this release descends from it (a rollback)")
        return
    for key, flag in (("rime_os", "--os-history"), ("rime_shell", "--shell-history")):
        old = offered_source(prev, key, f"what {a.channel} offers")
        why = source_problem(getattr(a, key.replace("rime_", "") + "_history", None), old, getattr(a, key))
        if why:
            name = key.replace("_", "-")
            raise Refused(f"{a.channel} offers release {prev['release']} from {name} {old}, and this run is "
                          f"{name} {getattr(a, key)}: {why} ({flag}). A re-run of an older run would move "
                          f"{a.channel} back to older source, so {a.channel} is left as it is. A deliberate rollback "
                          "is released with --allow-older-source (the workflow's rollback input).")


# ── What changed, for people (docs/nixos/updates-and-release.md §3.1 `notes`) ──
# Shown by Rime Shell's "What's in this update" from the file `rime update` keeps, so it opens without a network.
NOTES_MAX = 30          # releases carried
NOTES_REFRESH = 5       # of the ones carried already, how many are read from the site again (its words get edited)
NOTES_TIME = 90         # seconds for all of it: a release never waits longer for its notes
NOTES_TEXT = 2000       # characters in one text


def note_text(s):
    """Markdown from a pull request as the plain text a window shows: one line per paragraph or list item."""
    s = re.sub(r"<!--.*?-->", "", (s or "").replace("\r", ""), flags=re.S)
    s = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", s).replace("`", "").replace("**", "")
    s = re.sub(r"[\x00-\x09\x0b-\x1f\x7f]", " ", s)
    s = re.sub(r"(?m)^\s*[-*] +", "\n\u2022 ", s)
    lines = [" ".join(p.split()) for p in re.split(r"\n\s*\n|\n(?=\u2022)", s)]
    return "\n".join(p for p in lines if p)[:NOTES_TEXT]


def release_note_section(body):
    """The text under a pull request's `## Release note`, None when it has no such section."""
    m = re.search(r"(?ims)^##[ \t]+release note[ \t]*$(.*?)(?=^##?[ \t]|\Z)", (body or "").replace("\r", ""))
    return note_text(m.group(1)) if m else None


def note_change(area, title, body):
    """One merged pull request as a change, or None for one nobody using Rime would notice."""
    m = re.match(r"^\s*(\w+)(?:\([^)]*\))?(!)?:\s*(.+)$", title or "")
    prefix, words = (m.group(1).lower(), m.group(3)) if m else ("", (title or "").strip())
    note = release_note_section(body)
    if note is None and prefix not in ("feat", "fix", "perf"):
        return None
    if not words or (note is not None and note.rstrip(".").lower() in ("", "none", "n/a")):
        return None
    words = note_text(words)
    return {"area": area, "kind": {"feat": "new", "fix": "fixed"}.get(prefix, "improved"),
            "title": words[:1].upper() + words[1:], "summary": note or ""}


def merged_pulls(history, old, new):
    """[(number, title)] of the pull requests merged on main from `old` to `new`, newest first."""
    out = git(["log", "--first-parent", "--merges", "--format=%s%x1f%b%x1e", f"{old}..{new}"], cwd=history)
    found = []
    for entry in out.stdout.decode(errors="replace").split("\x1e"):
        subject, _, body = entry.strip("\n").partition("\x1f")
        m = re.match(r"Merge pull request #(\d+) ", subject)
        if m:
            found.append((int(m.group(1)), body.strip().split("\n")[0]))
    return found


def notes_entry(release, issued, changes):
    """This release, as the site's releases are described. One change gives it its title, more name the first."""
    order = {"new": 0, "security": 1, "improved": 2, "fixed": 3}
    changes = sorted(changes, key=lambda c: order[c["kind"]])
    more = len(changes) - 1
    title = "Maintenance build" if not changes else changes[0]["title"] + (
        "" if more == 0 else f", and {more} more change{'s' if more > 1 else ''}")
    date = datetime.datetime.fromtimestamp(issued, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"id": release, "title": title, "date": date, "maintenance": not changes, "summary": "", "changes": changes}


def site_entry(d):
    """A release as https://rimeos.com/updates/<id>.json describes it, cut to what the notes carry."""
    s = lambda v: v[:NOTES_TEXT] if isinstance(v, str) else ""
    return {"id": d["id"], "title": s(d.get("title")), "date": s(d.get("date")),
            "maintenance": d.get("maintenance") is True, "summary": s(d.get("summary")),
            "changes": [{k: s(c.get(k)) for k in ("area", "kind", "title", "summary")} for c in d.get("changes") or []]}


def get_json(url, deadline, headers=None):
    """One GET within what is left of the time, no retry: everything that asks has something to fall back on."""
    import urllib.request
    left = deadline - time.monotonic()
    if left <= 0:
        raise Refused(f"{url}: no time left")
    req = urllib.request.Request(url, headers={"User-Agent": "rime-nix-release", **(headers or {})})
    with urllib.request.urlopen(req, timeout=min(15, left)) as r:
        return json.loads(r.read(8 << 20))


def release_notes(a, release, issued, prev):
    """The manifest's `notes`: this release, from the pull requests merged since `prev`, and the releases before it,
    as the site has them or as `prev` carried them. Each part that fails is left out and said: notes never stop a
    release. None without --notes-site."""
    site = (getattr(a, "notes_site", None) or "").rstrip("/")
    if not site:
        return None
    deadline = time.monotonic() + NOTES_TIME
    known = {}
    try:
        known = {e["id"]: e for e in ((prev or {}).get("notes") or {}).get("releases") or []}
    except (AttributeError, KeyError, TypeError) as e:
        log(f"notes: what the previous release carried does not read ({e})")
    try:
        index = [e["id"] for e in get_json(f"{site}/index.json", deadline)["releases"]
                 if RELEASE_RE.match(e["id"]) and not e.get("maintenance")]
        index = sorted(set(index), key=parse_release, reverse=True)[:NOTES_MAX]
        for n, rid in enumerate(index):
            if rid in known and n >= NOTES_REFRESH:
                continue
            try:
                known[rid] = site_entry(get_json(f"{site}/{rid}.json", deadline))
            except Exception as e:  # noqa: BLE001
                log(f"notes: {rid} is left as it was: {type(e).__name__}: {e}")
    except Exception as e:  # noqa: BLE001
        log(f"notes: the site's list of releases: {type(e).__name__}: {e}")
    if prev:
        try:
            changes = []
            token = os.environ.get("GITHUB_TOKEN", "")
            auth = {"Accept": "application/vnd.github+json", **({"Authorization": f"Bearer {token}"} if token else {})}
            for area, repo, history, old, new in (
                    ("shell", a.notes_shell_repo, a.shell_history, offered_source(prev, "rime_shell", "notes"), a.rime_shell),
                    ("system", a.notes_os_repo, a.os_history, offered_source(prev, "rime_os", "notes"), a.rime_os)):
                for number, title in merged_pulls(history, old, new) if history and old != new else []:
                    body = None
                    try:
                        pull = get_json(f"{a.gh_api.rstrip('/')}/repos/{repo}/pulls/{number}", deadline, auth)
                        title, body = pull.get("title") or title, pull.get("body")
                    except Exception as e:  # noqa: BLE001
                        log(f"notes: {repo}#{number} by its title alone: {type(e).__name__}: {e}")
                    c = note_change(area, title, body)
                    if c:
                        changes.append(c)
            known[release] = notes_entry(release, issued, changes[:80])
        except Exception as e:  # noqa: BLE001
            log(f"notes: what {release} changes: {type(e).__name__}: {e}")
    ids = sorted((i for i in known if RELEASE_RE.match(i)), key=parse_release, reverse=True)
    # The one being released always; the others only when they changed something.
    keep = [i for i in ids if i == release or not known[i].get("maintenance")][:NOTES_MAX]
    log(f"notes: {len(keep)} releases, {len(known[release]['changes']) if release in known else 'no'} changes in {release}")
    return {"schema": 1, "releases": [known[i] for i in keep]} if keep else None


def cmd_publish(a):
    for k in ("rime_os", "rime_shell", "nixpkgs"):
        if not SHA40_RE.match(getattr(a, k)):
            raise Refused(f"--{k.replace('_', '-')} is not a 40-hex revision")
    tag = f"nix-{a.rime_os}-{a.rime_shell}"
    reg = Registry(a.repo, tls_verify=not a.plain_http, cosign=a.cosign)
    out = a.out
    os.makedirs(out, exist_ok=True)
    status = {"tag": tag, "repo": a.repo}

    existing = reg.tag_state(tag)
    if existing:
        return resume_existing(a, reg, tag, status)

    plan = load_json(a.plan)
    refuse_unpublishable(plan, a.allow_test_variants)
    # Before anything is uploaded: build_manifest checks it again on the artifact as filled.
    refuse_non_redistributable(load_artifact(a.artifact)[0], plan)
    # Every variant the plan names, or nothing: build_manifest only refuses a built variant the plan lacks.
    refuse_incomplete(load_artifact(a.artifact)[0], plan)

    keys = a.cache_pubkey
    signers = a.signer or [NIX_SIGNER]
    cur_doc, offered, entry_releases = live_channels(reg, a, signers)
    prev_manifest = offered.get(a.channel)
    refuse_older_source(a, prev_manifest)  # before the release ID and before anything is uploaded
    # next-release-id's published-* inputs: the newer of bootc's :daily labels and the Nix edge release (§2).
    candidates = [{"id": a.bootc_release_id, "os": a.bootc_revision, "shell": a.bootc_shell}]
    if "edge" in offered:
        edge = offered["edge"]
        candidates.append({"id": edge["release"], "os": offered_source(edge, "rime_os", "what edge offers"),
                           "shell": offered_source(edge, "rime_shell", "what edge offers")})
    release = a.release or next_release_id(a.next_release_id, a.today, a.rime_os, a.rime_shell, candidates)
    # The release ID is known BEFORE the fill: the GitHub backend names the NAR release after it. A run that stops
    # after uploading gets the same ID next time (same day, same edge), so its assets are found, not sent again.
    upstream = None
    if a.backend == "github":
        token = os.environ.get("RIME_CACHE_TOKEN", "")
        gh = GitHub(a.gh_repo, token, a.gh_api, a.gh_uploads, a.gh_download, max_assets=a.gh_max_assets)
        with tempfile.TemporaryDirectory() as w:
            gh_fill(a.artifact, gh, a.gh_remote, a.secret_key_file, release, w,
                    report=os.path.join(out, "fill.json"), before_push=before_push_hook(a))
        clo, split = load_artifact(a.artifact)
        early = EarlyDeltaUpload(gh, release, a.artifact, bind_deltas(
            a.artifact, clo, prev_manifest, staged_sizes(a.artifact), say=lambda m: None))
        try:
            sizes = check_public_github(clo, split, a.public, keys, a.upstream, a.upstream_key,
                                        report=os.path.join(out, "public.json"), wait=a.public_wait)
        finally:
            early.join()  # never two put_assets on the release at once, and never one left running
        upstream = {"url_hint": a.upstream, "keys": a.upstream_key, "paths": set(split["upstream"])}
        deltas = publish_deltas(gh, release, a.artifact, bind_deltas(a.artifact, clo, prev_manifest, sizes))
    else:
        if not a.cache:
            raise Refused("--backend s3 needs --cache s3://...")
        fill(a.artifact, a.cache, a.secret_key_file, a.upstream, a.upstream_key, report=os.path.join(out, "fill.json"))
        clo, _ = load_artifact(a.artifact)
        sizes = check_public(clo, a.public, keys, report=os.path.join(out, "public.json"))
        deltas = []
        if os.path.exists(os.path.join(a.artifact, "deltas.json")):
            log("deltas: the S3 backend publishes no deltas (delta.md §7); every path is downloaded whole")

    m = build_manifest(clo, plan, sizes, release=release,
                       previous=prev_manifest["release"] if prev_manifest else None, issued=a.issued or time.time(),
                       source={"rime_os": a.rime_os, "rime_shell": a.rime_shell, "nixpkgs": a.nixpkgs},
                       cache_url_hint=a.cache_url_hint, cache_keys=keys, previous_manifest=prev_manifest,
                       upstream=upstream, deltas=deltas)
    try:
        notes = release_notes(a, release, m["issued"], prev_manifest)
    except Exception as e:  # noqa: BLE001 - words about a release never stop it
        log(f"notes: none: {type(e).__name__}: {e}")
        notes = None
    if notes:
        m["notes"] = notes
    errs = validate(m)
    if errs:
        raise Refused("the manifest does not validate: " + "; ".join(errs[:10]))
    if prev_manifest and parse_release(release) <= parse_release(prev_manifest["release"]):
        raise Refused(f"release {release} is not newer than {prev_manifest['release']}, which {a.channel} offers")
    payload = canonical(m)
    open(os.path.join(out, "manifest.json"), "wb").write(payload)
    mdir = os.path.join(out, "manifest-oci")
    digest = pack(payload, MEDIA_RELEASE, mdir, {
        "org.rimeos.release.id": release,
        "org.opencontainers.image.revision": a.rime_os,
        "org.rimeos.rime-shell.ref": a.rime_shell,
        "org.rimeos.product": "nixos",
        INPUTS_ANNOTATION: release_inputs(this_tool(), getattr(a, "payload_tools", None)),
    })
    # Re-read right before the push: never overwrite a manifest tag.
    if reg.tag_state(tag):
        raise Refused(f"{tag} appeared while this run was filling the cache; not overwriting it")
    push_signed(reg, mdir, tag, digest, a.test_signing)
    with tempfile.TemporaryDirectory() as w:
        got, data, signer, _ = verify_object(reg, tag, MEDIA_RELEASE, a.fulcio_root, signers, a.issuer, w)
    if got != digest or data != payload:
        raise Refused("self-check: the published manifest is not the one built")
    log(f"self-check: {tag} = {digest}, signed by {signer}")
    status.update(state="published", release=release, manifest_digest=digest, manifest_tag=tag,
                  deltas=len((m.get("delta") or {}).get("files", [])))
    return offer(a, reg, signers, cur_doc, entry_releases, tag, digest, release, status)


# The tag an object is pushed under before it is signed (push_signed). Not `nix-*`: nothing that lists the release
# tags may take a pending one for a release.
PENDING_PREFIX = "pending-"


def push_signed(reg, src_dir, tag, digest, test_signing):
    """Push the object under PENDING_PREFIX + tag, sign its digest, then move `tag` to it: the live tag never names an
    object without its signature. A run that stops before the last push leaves `tag` where it was (the pending tag is
    left behind: deleting a tag on GHCR deletes the manifest under every tag that names it)."""
    got = reg.push(src_dir, PENDING_PREFIX + tag)
    if got != digest:
        raise Refused(f"pushed {got} for {tag}, not the packed {digest}")
    reg.sign(digest, test_signing)
    if reg.push(src_dir, tag) != digest:
        raise Refused(f"{tag} does not name the signed {digest}")


def live_channels(reg, a, signers, annotations=None):
    """(document, {channel: manifest}, {digest: release}) of what the channels offer now: read and VERIFIED, never
    trusted on its face. (None, {}, {}) before the first release. `annotations`, a dict, gets {channel: the OCI
    annotations of its manifest} (covered by the same signature)."""
    cur_doc, offered, entry_releases = None, {}, {}
    with tempfile.TemporaryDirectory() as w:
        if reg.tag_state(CHANNELS_TAG):
            _, data, _, _ = verify_object(reg, CHANNELS_TAG, MEDIA_CHANNELS, a.fulcio_root, signers, a.issuer, w)
            cur_doc = json.loads(data)
            for e in cur_doc.get("channels", []):
                _, mdata, _, notes = verify_object(reg, e["digest"], MEDIA_RELEASE, a.fulcio_root, signers, a.issuer,
                                                   os.path.join(w, e["channel"]))
                offered[e["channel"]] = json.loads(mdata)
                entry_releases[e["digest"]] = offered[e["channel"]]["release"]
                if annotations is not None:
                    annotations[e["channel"]] = dict(notes or {})
    return cur_doc, offered, entry_releases


def channel_moved(channel, then, now):
    """None when `channel` offers the same entry in `now` (the live channel document, re-read and verified) as in
    `then` (the one this publish read when it started, which its older-source guard, release ID, `previous` and deltas
    were all decided against), and `now` is not an older document; else why not."""
    entry = lambda d: next((e for e in (d or {}).get("channels", []) if e["channel"] == channel), None)
    if then is not None and (now is None or int(now["serial"]) < int(then["serial"])):
        return (f"the live channel document is serial {now['serial'] if now else 'none'}, older than serial "
                f"{then['serial']} this run read when it started")
    a, b = entry(then), entry(now)
    if a != b:  # the whole entry: a halt or a percent set meanwhile is not lifted by this offer either
        say = lambda e: (f"{e.get('release')} ({e.get('digest')}, {e.get('percent')} %"
                         f"{', halted' if e.get('halt') else ''})") if e else "nothing"
        return f"{channel} offered {say(a)} when this run started and offers {say(b)} now"
    return None


def offer(a, reg, signers, cur_doc, entry_releases, tag, digest, release, status):
    """The last step of a publish: the channel document offers the verified manifest `digest` on a.channel.
    The ordering guard: the live document is read and verified again here, just before the push, and the channel
    must still offer what it offered when this run started. Another writer may have moved it since (a newer run's
    publish, a promote): then this run's release, decided against the old entry, is not offered, and nothing is
    overwritten. A change to another channel, or a refresh, is carried forward from the live document: the new
    document is the live one's serial + 1, never an older document's."""
    out = a.out
    live_doc, _, live_releases = live_channels(reg, a, signers)
    why = channel_moved(a.channel, cur_doc, live_doc)
    if why:
        raise Refused(f"{why}: another writer moved it while this run was publishing, so {release} ({tag}) is not "
                      f"offered and the channel document is left as it is. The manifest stays published; a newer "
                      f"commit is released by its own run")
    doc = next_channels(live_doc, a.repo, time.time(), set_entry={
        "channel": a.channel, "digest": digest, "release": release, "percent": a.percent, "halt": False},
        entry_releases={**entry_releases, **live_releases})
    dpay = canonical(doc)
    ddir = os.path.join(out, "channels-oci")
    ddigest = pack(dpay, MEDIA_CHANNELS, ddir, {"org.rimeos.product": "nixos",
                                               "org.opencontainers.image.revision": a.rime_os})
    push_signed(reg, ddir, CHANNELS_TAG, ddigest, a.test_signing)
    with tempfile.TemporaryDirectory() as w:
        got, data, _, _ = verify_object(reg, CHANNELS_TAG, MEDIA_CHANNELS, a.fulcio_root, signers, a.issuer, w)
    if got != ddigest or json.loads(data)["expires"] - time.time() < DOC_MIN_LEFT:
        raise Refused("self-check: the live channel document is not the one written, or expires within 7 days")
    open(os.path.join(out, "channels.json"), "wb").write(dpay)
    status.update(channels_digest=ddigest, channels_serial=doc["serial"], channel=a.channel)
    write_json(os.path.join(out, "published.json"), status)
    log(f"published {release}: {tag} on {a.channel}, channel document serial {doc['serial']}")
    return 0


def existing_release(a, reg, tag):
    """The manifest under `tag`, VERIFIED (signed by the release identity) and naming this rime-os + rime-shell pair,
    with what the channels offer now: (digest, manifest, channel document, {channel: manifest}, {digest: release}).
    Refused when it does not verify or names another pair."""
    signers = a.signer or [NIX_SIGNER]
    with tempfile.TemporaryDirectory() as w:
        try:
            digest, data, _, _ = verify_object(reg, tag, MEDIA_RELEASE, a.fulcio_root, signers, a.issuer, w)
        except Refused as e:
            raise Refused(f"{tag} exists but does not verify ({e}): a run stopped between pushing and signing it. "
                          "A manifest tag is never overwritten; release from a new commit")
    m = json.loads(data)
    src = m.get("source") or {}
    if src.get("rime_os") != a.rime_os or src.get("rime_shell") != a.rime_shell:
        raise Refused(f"{tag} names {src.get('rime_os')} + {src.get('rime_shell')}, not this pair")
    cur_doc, offered, entry_releases = live_channels(reg, a, signers)
    return digest, m, cur_doc, offered, entry_releases


def refuse_missing_variants(tag, m, names):
    """A manifest of this pair carries every variant `names` lists. It cannot be replaced (a manifest tag is never
    overwritten), so a run that finds one without them fails loudly instead of calling the pair released."""
    have, want = sorted(m.get("variants") or {}), sorted(names)
    if not want:
        raise Refused("the plan names no variants")
    if have != want:
        lacking, extra = sorted(set(want) - set(have)), sorted(set(have) - set(want))
        raise Refused(f"{tag} holds {len(have)} of the plan's {len(want)} variants"
                      + (f"; missing {', '.join(lacking)}" if lacking else "")
                      + (f"; not in the plan {', '.join(extra)}" if extra else "")
                      + ". A manifest tag is never overwritten; release from a new commit")


def offers(offered, channel, m):
    """The channel offers this manifest's release, or a newer one."""
    now = offered.get(channel)
    return now is not None and parse_release(now["release"]) >= parse_release(m["release"])


def resume_existing(a, reg, tag, status):
    """The manifest tag of this rime-os + rime-shell pair exists: a run published it (state exists), or a run stopped
    after pushing it and before the channel document offered it. A manifest tag is never overwritten, so a re-run
    finishes that run's work or refuses: it offers the manifest on a.channel only when it verifies (signed by the
    release identity), names this pair, carries every variant of THIS checkout's plan, and is newer than what the
    channel offers, and never onto a halted channel. One that does not verify, or lacks a variant of the plan, is
    refused, never reported as released: release again from a new commit."""
    signers = a.signer or [NIX_SIGNER]
    digest, m, cur_doc, offered, entry_releases = existing_release(a, reg, tag)
    status.update(manifest_digest=digest, manifest_tag=tag, release=m["release"])
    plan = load_json(a.plan)
    refuse_missing_variants(tag, m, list(plan.get("variants") or {}))
    if offers(offered, a.channel, m):
        log(f"{tag} exists ({digest}, release {m['release']}) and {a.channel} offers "
            f"{offered[a.channel]['release']}: this rime-os + rime-shell pair was released; nothing new is published")
        status.update(state="exists")
        write_json(os.path.join(a.out, "published.json"), status)
        return 0
    now = offered.get(a.channel)
    entry = next((e for e in (cur_doc or {}).get("channels", []) if e["channel"] == a.channel), None)
    if entry and entry.get("halt"):
        raise Refused(f"{a.channel} is halted ({entry.get('reason', 'no reason given')}); a re-run does not lift a "
                      f"halt: offer {m['release']} with promote ({tag})")
    refuse_incomplete({"variants": {n: {"toplevel": m["paths"][v["toplevel"]]["path"]}
                                    for n, v in m["variants"].items()}}, plan)
    refuse_older_source(a, now)
    log(f"{tag} exists ({digest}, release {m['release']}) and verifies, but {a.channel} offers "
        f"{now['release'] if now else 'nothing'}: a run stopped before the channel document; offering it now")
    status.update(state="published", resumed=True)
    return offer(a, reg, signers, cur_doc, entry_releases, tag, digest, m["release"], status)


def cmd_released(a):
    """Before a scheduled run builds anything: is this rime-os + rime-shell pair released already? `released` is true
    ONLY when its manifest exists, verifies, names this pair, carries every variant of the flake's variant set and is
    what a.channel offers (or older than it). Anything else, a read error included, is false: the run builds, and
    publish then finishes the release or refuses it loudly. Writes `released=true|false` to --out (GITHUB_OUTPUT)."""
    tag = f"nix-{a.rime_os}-{a.rime_shell}"
    names = load_json(a.names)
    released, why = False, ""
    try:
        reg = Registry(a.repo, tls_verify=not a.plain_http, cosign=a.cosign)
        if not reg.tag_state(tag):
            why = f"{tag} does not exist"
        else:
            _, m, _, offered, _ = existing_release(a, reg, tag)
            refuse_missing_variants(tag, m, names)
            if offers(offered, a.channel, m):
                released, why = True, f"{tag} is release {m['release']}, verified, with all {len(names)} variants, " \
                                      f"and {a.channel} offers {offered[a.channel]['release']}"
            else:
                why = f"{tag} verifies but {a.channel} does not offer it yet"
    except Exception as e:  # noqa: BLE001 - every failure to prove "released" means build (fail toward the full run)
        why = f"cannot call it released: {type(e).__name__}: {e}"
    log(("released: " if released else "not released: ") + why)
    with open(a.out, "a") as f:
        f.write(f"released={'true' if released else 'false'}\n")
    return 0


def unchanged_problem(plan, m, cache, inputs, notes):
    """None when a release built from `plan` would offer machines exactly what manifest `m` (verified) offers: the
    same variant names, each variant's toplevel the same store path, the same components listed for it, and the same
    catalogue (name, version, output, where it is built). Else the first difference found. A docs- or tests-only
    merge, or a change to a file no closure reads, has none: its release would differ from `m` only in the commit IDs
    and the release ID. The comparison mirrors build_manifest, which derives those fields from the plan.
    What the closure does not show is compared too: the manifest schema, its `cache` block against `cache`
    (cache_block of this workflow's CACHE_URL and keys), and `inputs` (release_inputs: this release tool and the
    payload tools) against `notes`, the annotations of m's verified OCI object. A release published before that
    annotation existed has none, so the first run after it is a release."""
    if m.get("schema") != 1:
        return f"edge's manifest is schema {m.get('schema')!r}; this tool writes 1"
    if m.get("cache") != cache:
        return "the cache URL or keys changed"
    if (notes or {}).get(INPUTS_ANNOTATION) != inputs:
        return "the release tool or the bridge payload's tools changed (or edge's release does not record them)"
    paths = [e["path"] for e in m["paths"]]
    have, want = sorted(m.get("variants") or {}), sorted(plan.get("variants") or {})
    if not want:
        return "the plan names no variants"
    if have != want:
        return f"the variant set changed ({len(have)} published, {len(want)} in the plan)"
    refs = {e["path"]: [paths[i] for i in e["references"]] for e in m["paths"]}
    for name in want:
        mv, pv = m["variants"][name], plan["variants"][name]
        top = paths[mv["toplevel"]]
        if pv["toplevel"] != top:
            return f"variant {name}: toplevel {pv['toplevel']}, published {top}"
        clos = closure_of(top, refs)
        comps = {s: sorted(p for p in ps if p in clos) for s, ps in (pv.get("components") or {}).items()}
        comps = {s: ps for s, ps in comps.items() if ps}
        published = {s: sorted(paths[i] for i in ix) for s, ix in (mv.get("components") or {}).items()}
        if comps != published:
            return f"variant {name}: its components changed"
    cat = lambda es: sorted((e["name"], e["version"], e["out"], e.get("build", "cache")) for e in es)
    if cat(plan.get("catalogue") or []) != cat({**e, "out": paths[e["out"]]} for e in m.get("catalogue") or []):
        return "the catalogue changed"
    return None


def older_runs_in_flight(runs, run_id):
    """The IDs of the runs in `runs` (GitHub's workflow_runs objects, every run of this workflow on main that is not
    completed) created before run `run_id`: GitHub assigns run IDs in increasing order. `unchanged` holds only when
    there is none: an older run still building can publish after this one is skipped (a revert merged while the change
    it reverts is in flight would leave edge on the reverted change). A run titled exactly "nix-release refresh" does
    not count: it only re-signs the channel document, and it may wait long behind a publish. A title that is missing
    or cannot be read counts."""
    if not isinstance(runs, list) or not re.fullmatch(r"[1-9][0-9]*", str(run_id)):
        raise Refused(f"cannot read the runs in flight ({type(runs).__name__}) or this run's ID ({run_id!r})")
    return sorted(int(r["id"]) for r in runs if int(r["id"]) < int(run_id) and r.get("status") != "completed"
                  and run_title_action(r.get("display_title")) != "refresh")


def cmd_unchanged(a):
    """Is there anything to release? `unchanged=true` ONLY when what a.channel offers (read and VERIFIED) is what a
    release of this plan would offer (unchanged_problem): then a new release would ship machines nothing new, and the
    run stops with "nothing to release". Anything else, a read error included, is `unchanged=false`: the run releases,
    as it would have before this check existed. Writes `unchanged=true|false` to --out (GITHUB_OUTPUT).
    --force (the dispatch input `force`, to repair a broken publish) answers false whatever the comparison says, and
    says so."""
    unchanged, why = False, ""
    try:
        older = older_runs_in_flight(load_json(a.runs), a.run_id)
        if older:
            raise Refused(f"older run(s) {', '.join(map(str, older))} of this workflow on main are not finished: one "
                          "may still publish what this commit reverts or replaces, so this run releases")
        plan = load_json(a.plan)
        cache = cache_block(a.cache_url_hint, a.cache_pubkey,
                            {"url_hint": a.upstream, "keys": a.upstream_key} if a.upstream else None)
        inputs = release_inputs(this_tool(), a.payload_tools)
        reg = Registry(a.repo, tls_verify=not a.plain_http, cosign=a.cosign)
        notes = {}
        _, offered, _ = live_channels(reg, a, a.signer or [NIX_SIGNER], annotations=notes)
        m = offered.get(a.channel)
        if m is None:
            why = f"{a.channel} offers no release yet"
        else:
            problem = unchanged_problem(plan, m, cache, inputs, notes.get(a.channel))
            if problem is None:
                unchanged, why = True, (f"{a.channel} offers release {m['release']} (rime-os "
                                        f"{(m.get('source') or {}).get('rime_os')}), and every one of its "
                                        f"{len(m['variants'])} variants' toplevels, their components, the "
                                        "catalogue, the cache and the release tools are what this commit builds: "
                                        "nothing to release")
            else:
                why = f"{problem} (against {a.channel}'s release {m['release']})"
    except Exception as e:  # noqa: BLE001 - every failure to prove "unchanged" means release (fail toward releasing)
        why = f"cannot call it unchanged: {type(e).__name__}: {e}"
    if getattr(a, "force", False):
        why = f"forced by the dispatch input force, so this run releases (without it: {why})"
        unchanged = False
    log(("unchanged: " if unchanged else "changed: ") + why)
    with open(a.out, "a") as f:
        f.write(f"unchanged={'true' if unchanged else 'false'}\n")
    return 0


# Superseded runs. A build job's concurrency group (nix-release.yml) is of its action, ref, job and matrix key, and
# cancel-in-progress: whichever run's job ENTERS the group last cancels the other's. Arrival is not commit order (two
# merges a minute apart with runner pickup jitter; a push just after the schedule, whose variants job runs one more
# step), so before any of its jobs enters a group, a run asks whether a NEWER run that builds past it is in flight,
# and if so stops there ("superseded by run N"): only the newest run is left to cancel the others.
#
# Which runs build for the same action: a push is always a release (its action is the default). The runs listing does
# not show a dispatch's inputs or which cron started a scheduled run (the daily pickup builds a release, the daily
# refresh of the channel document builds nothing), so both are told apart by their title, the workflow's run-name:
# "nix-release <action>", with " (force)" or " (rollback)" after it when those inputs are set (RUN_TITLE_RE). A
# verify is superseded only by a dispatch titled exactly "nix-release verify"; a dispatch with any other title, or
# none (a run from before run-name), supersedes nothing: a promote or refresh waits in the writers' group and a
# release dispatch builds in the release's groups, and neither checks what this verify checks. A release is never
# superseded by a dispatch. And a run that carries an owner's intent the newer run does not (a dispatch with force
# or rollback) is never superseded at all: the newer push would find nothing to release, or would refuse the
# rollback, and the owner's request would end green having done nothing.
SUPERSEDING_EVENTS = {"release": ("push", "schedule"), "verify": ("workflow_dispatch",)}
RUN_TITLE_RE = re.compile(r"nix-release (release|verify|refresh|promote)( \(force\))?( \(rollback\))?")


def run_title_action(title):
    """The action a run's title (display_title, the workflow's run-name) names when it names exactly one and no owner
    intent (force, rollback), else None."""
    m = RUN_TITLE_RE.fullmatch(title) if isinstance(title, str) else None
    return m.group(1) if m and not m.group(2) and not m.group(3) else None


def superseding_run(runs, run_id, branch, action, sha, descends, intent=False):
    """The newest run of `runs` (GitHub's workflow_runs objects) that supersedes run `run_id`, or None. It must be
    newer (a higher ID: GitHub assigns them in creation order, and a re-run keeps its ID), not completed, of the same
    branch, of an event that builds for the same `action` (SUPERSEDING_EVENTS: a push for a release, or a
    scheduled run whose title says release; for a verify, a dispatch whose title says verify, run_title_action), and on
    `sha` itself or a commit that descends from it (`descends(head_sha)`: True, False, or an exception). A candidate that cannot be shown to descend does not
    count: this run builds. `intent` (this run is a dispatch with force or rollback): never superseded."""
    if not isinstance(runs, list) or not re.fullmatch(r"[1-9][0-9]*", str(run_id)):
        raise Refused(f"cannot read the runs ({type(runs).__name__}) or this run's ID ({run_id!r})")
    if intent:
        log("superseded: this run was dispatched with force or rollback, which no newer run carries: never superseded")
        return None
    events = SUPERSEDING_EVENTS.get(action, ())
    for run in sorted((x for x in runs if isinstance(x, dict)), key=lambda x: -int(x.get("id", 0))):
        if not (int(run["id"]) > int(run_id) and run.get("status") != "completed" and run.get("head_branch") == branch
                and run.get("event") in events):
            continue
        if run.get("event") != "push" and run_title_action(run.get("display_title")) != action:
            continue
        head = run.get("head_sha")
        try:
            if head == sha or descends(head):
                return int(run["id"])
        except Exception as e:  # noqa: BLE001 - a run that cannot be shown to build past this one does not count
            log(f"superseded: run {run['id']} ({head}): cannot tell whether it descends from {sha}: {e}")
    return None


def github_json(url, token):
    import urllib.request
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
                                               "X-GitHub-Api-Version": "2022-11-28"})
    code, body = http_request(req)
    if code != 200:
        raise Refused(f"{url}: HTTP {code}")
    return json.loads(body)


def cmd_superseded(a):
    """Writes `superseded=true|false` (and `superseded_by=N`) to --out (GITHUB_OUTPUT), and a summary line to
    --summary. FAILS OPEN: any error (the listing, a comparison, a bad answer) is superseded=false and a warning, and
    the run builds as if nothing newer existed. Never exits non-zero for a reason of its own."""
    by = None
    try:
        token = os.environ.get("GH_TOKEN", "")
        api = f"{a.api.rstrip('/')}/repos/{a.repository}"
        import urllib.parse
        listing = github_json(f"{api}/actions/workflows/{a.workflow}/runs?branch="
                              f"{urllib.parse.quote(a.branch, safe='')}&per_page=100", token)
        runs = listing.get("workflow_runs") if isinstance(listing, dict) else None

        def descends(head):
            if not SHA40_RE.match(str(head or "")):
                raise Refused(f"head_sha {head!r}")
            status = github_json(f"{api}/compare/{a.sha}...{head}", token).get("status")
            return status in ("ahead", "identical")
        by = superseding_run(runs, a.run_id, a.branch, a.action, a.sha, descends,
                             intent=a.force == "true" or a.rollback == "true")
    except Exception as e:  # noqa: BLE001 - failing open: a run that cannot tell builds
        print(f"::warning title=superseded::cannot tell whether a newer run supersedes this one ({type(e).__name__}: "
              f"{e}); building", flush=True)
    with open(a.out, "a") as f:
        f.write(f"superseded={'true' if by else 'false'}\n" + (f"superseded_by={by}\n" if by else ""))
    if by:
        msg = (f"superseded by run {by}: a newer run of this workflow for {a.branch} ({a.action}) builds this commit "
               f"or one after it, so this run stops before its build jobs (it would otherwise cancel that run's jobs "
               f"if its own reached a job's concurrency group later)")
        print(f"::notice title=superseded::{msg}", flush=True)
        if a.summary:
            with open(a.summary, "a") as f:
                f.write(f"### Superseded by run {by}\n\n{msg}.\n")
    else:
        log(f"superseded: no newer run of this workflow for {a.branch} ({a.action}) builds past {a.sha}")
    return 0


def cmd_refresh(a):
    """The daily refresh and promote: re-sign the channel document (serial + 1, new expiry)."""
    reg = Registry(a.repo, tls_verify=not a.plain_http, cosign=a.cosign)
    signers = a.signer or [NIX_SIGNER]
    with tempfile.TemporaryDirectory() as w:
        _, data, _, _ = verify_object(reg, CHANNELS_TAG, MEDIA_CHANNELS, a.fulcio_root, signers, a.issuer, w)
        cur = json.loads(data)
        entry, releases = None, {}
        for e in cur.get("channels", []):
            if not e.get("release"):
                _, md, _, _ = verify_object(reg, e["digest"], MEDIA_RELEASE, a.fulcio_root, signers, a.issuer,
                                            os.path.join(w, e["channel"]))
                releases[e["digest"]] = json.loads(md)["release"]
        if a.set:
            if not RELEASE_RE.match(a.release or ""):
                raise Refused(f"release {a.release!r} is not a release ID")
            # The release must name a manifest that exists and verifies.
            mtag = a.manifest_tag
            if not re.match(r"^nix-[0-9a-f]{40}-[0-9a-f]{40}$", mtag or ""):
                raise Refused(f"--manifest-tag {mtag!r} is not nix-<os sha>-<shell sha>")
            digest, md, _, _ = verify_object(reg, mtag, MEDIA_RELEASE, a.fulcio_root, signers, a.issuer,
                                             os.path.join(w, "target"))
            mm = json.loads(md)
            if mm["release"] != a.release:
                raise Refused(f"{mtag} is release {mm['release']}, not {a.release}")
            entry = {"channel": a.set, "digest": digest, "release": a.release, "percent": a.percent,
                     "halt": a.halt == "true", "reason": a.reason}
    doc = next_channels(cur, a.repo, time.time(), set_entry=entry, entry_releases=releases)
    os.makedirs(a.out, exist_ok=True)
    d = pack(canonical(doc), MEDIA_CHANNELS, os.path.join(a.out, "channels-oci"), {"org.rimeos.product": "nixos"})
    push_signed(reg, os.path.join(a.out, "channels-oci"), CHANNELS_TAG, d, a.test_signing)
    with tempfile.TemporaryDirectory() as w:
        got, data, _, _ = verify_object(reg, CHANNELS_TAG, MEDIA_CHANNELS, a.fulcio_root, signers, a.issuer, w)
    if got != d or json.loads(data)["expires"] - time.time() < DOC_MIN_LEFT:
        raise Refused("self-check: the live channel document is not the one written")
    log(f"channel document serial {doc['serial']} live")
    return 0


# ── the reference consumer ─────────────────────────────────────────────────────────────────────────────────────────

def cmd_consume(a):
    """What a client does with a published release (the real one is D7's `rime update`). For the stand-in."""
    reg = Registry(a.repo, tls_verify=not a.plain_http)
    signers = a.signer or [NIX_SIGNER]
    with tempfile.TemporaryDirectory() as w:
        _, data, _, _ = verify_object(reg, CHANNELS_TAG, MEDIA_CHANNELS, a.fulcio_root, signers, a.issuer, w)
        doc = json.loads(data)
        if doc.get("repository") != a.repo or doc["expires"] < time.time():
            raise Refused("the channel document is for another repository or expired")
        e = next((e for e in doc["channels"] if e["channel"] == a.channel), None)
        if e is None or e.get("halt"):
            raise Refused(f"channel {a.channel} offers nothing")
        digest, mdata, _, _ = verify_object(reg, e["digest"], MEDIA_RELEASE, a.fulcio_root, signers, a.issuer,
                                            os.path.join(w, "m"))
    m = json.loads(mdata)
    errs = validate(m)
    if errs:
        raise Refused("; ".join(errs))
    v = m["variants"][a.variant]
    top = m["paths"][v["toplevel"]]["path"]
    keys = " ".join(m["cache"]["keys"])  # exactly the keys the verified manifest announces (§6.4)
    trust = ["--option", "require-sigs", "true", "--option", "trusted-public-keys", keys, "--option", "max-jobs", "0"]
    if len(a.cache) == 1:
        dest = ["--to", a.store] if a.store else []
        run(NIX + ["copy", "--from", a.cache[0]] + dest + trust + ["--option", "substituters", ""] + FRESH + [top])
    else:
        # Several caches (the GitHub backend: Rime's paths on cache.rimeos.com, the rest on cache.nixos.org): one
        # `nix copy --from` reads one store, so substitute instead, with exactly these caches and nothing to build.
        store = ["--store", a.store] if a.store else []
        run(NIX + ["build", "--no-link"] + store + trust + ["--option", "substituters", " ".join(a.cache),
                                                           "--option", "fallback", "false"] + FRESH + [top])
    refs = {i: e["references"] for i, e in enumerate(m["paths"])}
    clo = sorted(closure_of(v["toplevel"], refs))
    local = nix_path_info([m["paths"][i]["path"] for i in clo], store=a.store)
    for i in clo:
        e = m["paths"][i]
        got = local.get(e["path"])
        if got is None or got["nar_hash"] != e["nar_hash"]:
            raise Refused(f"{e['path']}: not the narHash the manifest names")
    print(json.dumps({"release": m["release"], "digest": digest, "toplevel": top, "paths": len(clo),
                      "serial": doc["serial"]}))
    return 0


# ── plumbing ───────────────────────────────────────────────────────────────────────────────────────────────────────

def load_json(path):
    with open(path) as f:
        return json.load(f)


def write_json(path, obj):
    with open(path, "w") as f:
        json.dump(obj, f, indent=1, sort_keys=True)
        f.write("\n")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rime-nix-release", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    def registry_args(p):
        p.add_argument("--repo", required=True)
        p.add_argument("--plain-http", action="store_true", help="registry over plain HTTP (stand-in only)")
        p.add_argument("--fulcio-root", required=True)
        p.add_argument("--signer", action="append", default=[], help=f"expected identity (default {NIX_SIGNER})")
        p.add_argument("--issuer", default=ISSUER)

    p = sub.add_parser("closure")
    p.add_argument("--variant", action="append", default=[], help="name=toplevel")
    p.add_argument("--catalogue-out", action="append", default=[])
    p.add_argument("--root", action="append", default=[], help="another root, no variant (the base job's shared builds)")
    p.add_argument("--roots-file", action="append", default=[],
                   help="one store path per line (nix build --print-out-paths); any other line is refused")
    p.add_argument("--plan", help="refuse a path the plan lists as not redistributable (R14)")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_closure)

    p = sub.add_parser("shared", help="base job: the derivations two or more variants would each build")
    p.add_argument("--drvs", required=True, help="JSON {variant: toplevel .drv}")
    p.add_argument("--dry-run", required=True, help="what `nix build --dry-run` of every toplevel printed")
    p.add_argument("--out", required=True, help="one `<drv>^*` per line")
    p.set_defaults(fn=cmd_shared)

    p = sub.add_parser("substituter", help="matrix leg: the base stage as a cache signed by a key made here")
    p.add_argument("--artifact", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--key-name", required=True)
    p.add_argument("--pubkey", required=True, help="where the public key is written")
    p.set_defaults(fn=cmd_substituter)

    p = sub.add_parser("merge", help="assemble job: the base stage and every leg's into one artifact")
    p.add_argument("--out", required=True)
    p.add_argument("artifact", nargs="+")
    p.set_defaults(fn=cmd_merge)

    p = sub.add_parser("check-stage", help="what publish checks before uploading, without a secret")
    p.add_argument("--artifact", required=True)
    p.add_argument("--plan", required=True)
    p.set_defaults(fn=cmd_check_stage)

    p = sub.add_parser("split")
    p.add_argument("--closure", required=True)
    p.add_argument("--upstream", default="https://cache.nixos.org")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_split)

    p = sub.add_parser("export")
    p.add_argument("--closure", required=True)
    p.add_argument("--split", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_export)

    def fill_args(p, cache_required=True):
        p.add_argument("--artifact", required=True)
        p.add_argument("--cache", required=cache_required,
                       help="S3 backend: s3://rime-cache?endpoint=...&region=auto&compression=zstd")
        p.add_argument("--secret-key-file", required=True)
        p.add_argument("--upstream", default="https://cache.nixos.org")
        p.add_argument("--upstream-key", action="append", default=[])

    p = sub.add_parser("stage", allow_abbrev=False)  # --test-stage-level has one spelling (check_workflow.py)
    p.add_argument("--closure", required=True)
    p.add_argument("--split", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--test-stage-level", type=int, choices=TEST_STAGE_LEVELS, metavar="N",
                   help=f"TESTS ONLY: zstd level N instead of {STAGE_LEVEL} (no release workflow may pass it)")
    p.add_argument("--skip-staged", metavar="ARTIFACT",
                   help="leave out the Rime paths this other artifact's stage holds (a matrix leg; `merge` joins them)")
    p.set_defaults(fn=cmd_stage)

    p = sub.add_parser("deltas", help="build job: zstd --patch-from deltas against the previous release")
    p.add_argument("--artifact", required=True, help="the stage (`stage --out`); writes deltas/ and deltas.json")
    p.add_argument("--previous-manifest", help="the previous release's manifest (default: verified from --repo)")
    p.add_argument("--repo")
    p.add_argument("--plain-http", action="store_true")
    p.add_argument("--fulcio-root")
    p.add_argument("--signer", action="append", default=[])
    p.add_argument("--issuer", default=ISSUER)
    p.add_argument("--channel", default="edge", choices=CHANNELS)
    p.add_argument("--upstream", default="https://cache.nixos.org", help="for the upstream paths' download sizes")
    p.add_argument("--substituter", action="append", default=[], help="where the previous release's paths are")
    p.add_argument("--trusted-key", action="append", default=[],
                   help="accepted and unused: a fetched NAR is checked against the signed manifest's hash")
    p.add_argument("--level", type=int, default=DELTA_LEVEL)
    p.add_argument("--max-ratio", type=float, default=DELTA_MAX_RATIO)
    p.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2), help="zstd runs at once")
    p.add_argument("--fetch-jobs", type=int, default=0,
                   help="paths at once, fetching their NARs (paths under 128 MiB only; default: --jobs)")
    p.add_argument("--tmp", help="scratch for the NARs (default: TMPDIR)")
    p.set_defaults(fn=cmd_deltas)

    p = sub.add_parser("fill")
    fill_args(p)
    p.add_argument("--report")
    p.set_defaults(fn=lambda a: fill(a.artifact, a.cache, a.secret_key_file, a.upstream, a.upstream_key, a.report) and 0)

    p = sub.add_parser("check-public")
    p.add_argument("--closure", required=True)
    p.add_argument("--public", required=True)
    p.add_argument("--key", action="append", required=True)
    p.add_argument("--report")
    p.set_defaults(fn=lambda a: check_public(a.closure, a.public, a.key, a.report) and 0)

    p = sub.add_parser("check-public-github")
    p.add_argument("--artifact", required=True)
    p.add_argument("--public", required=True)
    p.add_argument("--key", action="append", required=True)
    p.add_argument("--upstream", default="https://cache.nixos.org")
    p.add_argument("--upstream-key", action="append", default=[])
    p.add_argument("--wait", type=int, default=0)
    p.add_argument("--report")
    p.set_defaults(fn=lambda a: check_public_github(*load_artifact(a.artifact), a.public, a.key, a.upstream,
                                                    a.upstream_key, a.report, a.wait) and 0)

    p = sub.add_parser("manifest")
    for k in ("closure", "plan", "public", "release", "rime-os", "rime-shell", "nixpkgs", "out"):
        p.add_argument("--" + k, required=True)
    p.add_argument("--previous")
    p.add_argument("--previous-manifest")
    p.add_argument("--issued", type=int)
    p.add_argument("--cache-url-hint", default="https://cache.rimeos.com")
    p.add_argument("--cache-key", action="append", required=True)
    p.add_argument("--security", action="append", default=[])
    p.add_argument("--mass-rebuild", action="store_true")
    p.set_defaults(fn=cmd_manifest)

    p = sub.add_parser("validate")
    p.add_argument("manifest")
    p.add_argument("--canonical", action="store_true")
    p.set_defaults(fn=cmd_validate)

    p = sub.add_parser("verify")
    registry_args(p)
    p.add_argument("--ref", required=True, help="a tag or a sha256: digest")
    p.add_argument("--channels", action="store_true")
    p.add_argument("--min-left", type=int)
    p.set_defaults(fn=cmd_verify)

    p = sub.add_parser("channels")
    p.add_argument("--current")
    p.add_argument("--repository")
    p.add_argument("--now", type=int)
    p.add_argument("--check-live", action="store_true")
    p.add_argument("--set", choices=CHANNELS)
    p.add_argument("--digest")
    p.add_argument("--release")
    p.add_argument("--percent", type=int, default=100)
    p.add_argument("--halt", choices=("true", "false"), default="false")
    p.add_argument("--reason")
    p.add_argument("--out")
    p.set_defaults(fn=cmd_channels)

    p = sub.add_parser("publish")
    fill_args(p, cache_required=False)
    registry_args(p)
    p.add_argument("--backend", choices=("github", "s3"), default="github",
                   help="github (production): narinfos on Pages, NARs as release assets; s3: the fallback")
    p.add_argument("--gh-repo", default="AndreNijman/rime-cache")
    p.add_argument("--gh-remote", default="https://github.com/AndreNijman/rime-cache.git",
                   help="git remote of the narinfo repository (token: RIME_CACHE_TOKEN)")
    p.add_argument("--gh-api", default="https://api.github.com")
    p.add_argument("--gh-uploads", default="https://uploads.github.com")
    p.add_argument("--gh-download", default="https://github.com")
    p.add_argument("--gh-max-assets", type=int, default=GH_MAX_ASSETS)
    p.add_argument("--public-wait", type=int, default=0,
                   help="seconds to wait for Pages to serve the pushed narinfos (GitHub backend)")
    p.add_argument("--plan", required=True)
    p.add_argument("--public", required=True, help="the cache's public, anonymous URL")
    p.add_argument("--cache-pubkey", action="append", required=True)
    p.add_argument("--cache-url-hint", default="https://cache.rimeos.com")
    p.add_argument("--payload-tools", help="the store path of .#rime-bridge-payload, recorded (with this tool's) in "
                                           "the manifest's annotation INPUTS_ANNOTATION for `unchanged`")
    for k in ("rime-os", "rime-shell", "nixpkgs"):
        p.add_argument("--" + k, required=True)
    p.add_argument("--channel", default="edge", choices=CHANNELS)
    p.add_argument("--percent", type=int, default=100)
    p.add_argument("--today", default=datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y.%m.%d"))
    p.add_argument("--release", help="force the release ID (tests); default: next-release-id")
    p.add_argument("--next-release-id", default=os.environ.get("RIME_NEXT_RELEASE_ID", "files/scripts/next-release-id"))
    p.add_argument("--bootc-release-id", default="")
    p.add_argument("--bootc-revision", default="")
    p.add_argument("--bootc-shell", default="")
    p.add_argument("--issued", type=int)
    p.add_argument("--allow-test-variants", action="store_true")
    p.add_argument("--os-history", help="a full (not shallow) git clone of rime-os holding --rime-os: shows that this "
                                        "release descends from the one the channel offers")
    p.add_argument("--shell-history", help="the same for rime-shell and --rime-shell")
    p.add_argument("--notes-site", help="carry what each release changed in the manifest (`notes`): where the earlier "
                                        "releases' pages are, https://rimeos.com/updates")
    p.add_argument("--notes-os-repo", default="AndreNijman/rime-os", help="where --rime-os's pull requests are")
    p.add_argument("--notes-shell-repo", default="AndreNijman/rime-shell", help="where --rime-shell's are")
    p.add_argument("--allow-older-source", action="store_true",
                   help="a deliberate rollback: offer this release even if its sources do not descend from the "
                        "channel's")
    p.add_argument("--test-signing", help="TEST ONLY: a directory with cosign.key, leaf.pem, chain.pem")
    p.add_argument("--cosign", default=os.environ.get("RIME_COSIGN", "cosign"))
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_publish)

    p = sub.add_parser("released")
    registry_args(p)
    p.add_argument("--rime-os", required=True)
    p.add_argument("--rime-shell", required=True)
    p.add_argument("--names", required=True, help="the variant names, as JSON (rime-release.names)")
    p.add_argument("--channel", default="edge", choices=CHANNELS)
    p.add_argument("--cosign", default=os.environ.get("RIME_COSIGN", "cosign"))
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_released)

    p = sub.add_parser("unchanged", help="is there nothing to release? (every variant's toplevel as published)")
    registry_args(p)
    p.add_argument("--plan", required=True)
    p.add_argument("--runs", required=True, help="JSON list: this workflow's runs on main that are not completed")
    p.add_argument("--run-id", required=True, help="this run's ID (github.run_id)")
    p.add_argument("--channel", default="edge", choices=CHANNELS)
    p.add_argument("--cache-url-hint", required=True, help="publish's --cache-url-hint (the workflow's CACHE_URL)")
    p.add_argument("--cache-pubkey", action="append", required=True, help="publish's --cache-pubkey")
    p.add_argument("--upstream", help="publish's --upstream (the GitHub backend's upstream cache)")
    p.add_argument("--upstream-key", action="append", default=[], help="publish's --upstream-key")
    p.add_argument("--payload-tools", help="publish's --payload-tools (the store path of .#rime-bridge-payload)")
    p.add_argument("--force", action="store_true", help="answer false whatever the comparison says (and say so)")
    p.add_argument("--cosign", default=os.environ.get("RIME_COSIGN", "cosign"))
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_unchanged)

    p = sub.add_parser("superseded", help="is a newer run of this workflow building past this one? (fails open)")
    p.add_argument("--api", default="https://api.github.com")
    p.add_argument("--force", default="", help="this run's dispatch input force ('true' or empty)")
    p.add_argument("--rollback", default="", help="this run's dispatch input rollback ('true' or empty)")
    p.add_argument("--repository", required=True, help="owner/name")
    p.add_argument("--workflow", default="nix-release.yml")
    p.add_argument("--run-id", required=True)
    p.add_argument("--branch", required=True, help="this run's branch (github.ref_name)")
    p.add_argument("--action", required=True, help="this run's action (release or verify)")
    p.add_argument("--sha", required=True, help="this run's commit")
    p.add_argument("--out", required=True)
    p.add_argument("--summary")
    p.set_defaults(fn=cmd_superseded)

    p = sub.add_parser("refresh")
    registry_args(p)
    p.add_argument("--set", choices=CHANNELS)
    p.add_argument("--release")
    p.add_argument("--manifest-tag", help="nix-<os>-<shell> of the release to point --set at")
    p.add_argument("--percent", type=int, default=100)
    p.add_argument("--halt", choices=("true", "false"), default="false")
    p.add_argument("--reason")
    p.add_argument("--test-signing")
    p.add_argument("--cosign", default=os.environ.get("RIME_COSIGN", "cosign"))
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_refresh)

    p = sub.add_parser("consume")
    registry_args(p)
    p.add_argument("--channel", default="edge", choices=CHANNELS)
    p.add_argument("--variant", default="plain")
    p.add_argument("--cache", action="append", required=True,
                   help="a binary cache to substitute from; repeat it (GitHub backend: cache.rimeos.com, then "
                        "cache.nixos.org)")
    p.add_argument("--store", help="the Nix store to download into (default: this machine's)")
    p.set_defaults(fn=cmd_consume)

    a = ap.parse_args(argv)
    try:
        return a.fn(a) or 0
    except Refused as e:
        log(f"REFUSED: {e}")
        return getattr(e, "exit_code", 1)


if __name__ == "__main__":
    sys.exit(main())
