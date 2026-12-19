#!/usr/bin/env python3
"""Lab only: which paths of a locally built closure differ from the copy the release cache serves.

A release payload is realised from the caches, never built (nix-release.yml, the payload job), so every path in it is
byte for byte the cache's, and the moved system's first `rime update` checks exactly that: an installed path whose
narHash differs from the signed release refuses the update. The lab builds its payload from this tree, and a path the
lab store built itself (or kept from an earlier local build) can differ from the cache's copy when its build is not
reproducible (measured: X11-fonts). This lists those paths, so the lab can re-substitute them before it packs.

  cache-equal.py PATH_INFO_JSON CACHE_URL OUT

PATH_INFO_JSON is `nix path-info --json --json-format 1 -r TOPLEVEL`. OUT gets one store path per line: the paths the
cache holds with a different narHash. Only paths with no signature are asked about (the lab built or imported them):
a path the lab substituted carries its cache's signature and is that cache's copy, and asking the cache about all
~2000 paths gets 429 from it. Paths the cache does not hold (this tree's own) are not listed. Prints counts.
"""
import base64
import json
import sys
import time
import urllib.error
import urllib.request

NIX32 = "0123456789abcdfghijklmnpqrsvwxyz"


def nix32_decode(s, size):
    out = bytearray(size)
    for k, ch in enumerate(s):
        d = NIX32.index(ch)
        b = (len(s) - 1 - k) * 5
        i, j = divmod(b, 8)
        out[i] |= (d << j) & 0xFF
        if i + 1 < size:
            out[i + 1] |= d >> (8 - j)
    return bytes(out)


def sri(nar_hash):
    """narinfo's `sha256:<nix32>` as path-info's `sha256-<base64>`."""
    algo, _, h = nar_hash.partition(":")
    if algo != "sha256" or len(h) != 52:
        raise ValueError(f"unexpected NarHash {nar_hash!r}")
    return "sha256-" + base64.b64encode(nix32_decode(h, 32)).decode()


def cache_hash(url, path):
    name = path.removeprefix("/nix/store/")[:32]
    time.sleep(0.25)   # one request at a time, spaced: the cache answers a burst with 429 for about a minute
    for wait in (10, 20, 40, 60, 60, 120, 120, None):
        try:
            with urllib.request.urlopen(f"{url}/{name}.narinfo", timeout=60) as r:
                text = r.read().decode()
            break
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            # 503 or 429 (rate limited): wait and ask again, a bounded number of times
            if e.code not in (429, 503) or wait is None:
                raise
            time.sleep(wait)
    fields = dict(line.split(": ", 1) for line in text.splitlines() if ": " in line)
    if fields.get("StorePath") != path:
        raise ValueError(f"{url} answered {fields.get('StorePath')!r} for {path}")
    return sri(fields["NarHash"])


def main():
    info_file, url, out = sys.argv[1:4]
    with open(info_file) as f:
        info = json.load(f)
    local = {p: v["narHash"] for p, v in info.items()}
    if not local or not all(h.startswith("sha256-") for h in local.values()):
        raise SystemExit("cache-equal: no paths, or a narHash that is not sha256 SRI")
    unsigned = [p for p, v in info.items() if not v.get("signatures")]
    remote = {p: cache_hash(url, p) for p in unsigned}
    held = [p for p in unsigned if remote[p] is not None]
    differ = sorted(p for p in held if remote[p] != local[p])
    with open(out, "w") as f:
        f.writelines(p + "\n" for p in differ)
    print(f"cache-equal: {len(local)} paths, {len(unsigned)} unsigned, {len(held)} of those held by the cache, "
          f"{len(differ)} differ from it")


if __name__ == "__main__":
    main()
