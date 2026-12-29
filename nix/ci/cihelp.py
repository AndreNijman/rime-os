#!/usr/bin/env python3
"""Helpers for nix/ci/run-checks.sh that need JSON or hashing (Python stdlib only).

  cihelp.py export DIR [--closure] [--unsigned-only] PATH...
      Write a file:// binary cache of PATH... into DIR: one zstd NAR and one narinfo per path, nothing else.
      --closure        take the runtime closures of PATH... (nix path-info -r)
      --unsigned-only  keep only paths with no signature from an upstream key (UPSTREAM_KEYS, default
                       cache.nixos.org-1): what this machine built, or took from an earlier dev cache. Everything
                       else is on cache.nixos.org, which every leg substitutes from anyway.
      --no-nar         the narinfo alone, for a cache that only says which paths passed (run-checks.sh export-result)
      Why not `nix copy --to file://`: a binary cache refuses a path whose references it does not hold, so the dev
      cache would have to carry every glibc and GTK of the closures (GBs). Its narinfos may name references it does
      not hold; a consumer substitutes those from cache.nixos.org. Prints one line per path written.

  cihelp.py metrics CHECK TLOG STATUS SECS DEVCACHE > CHECK.metrics.json
      What a check's build spent its time on, from run-checks.sh's timestamped log ("<epoch> <line>").

  cihelp.py metrics-table DIR
      The metrics of every DIR/*.metrics.json as a markdown table (the summary job's).

  cihelp.py group COST-TABLE < checks > groups.json
      Pack the planned checks into the warm runners of nix.yml's check matrix (docs/nixos/ci.md "Warm groups").

  cihelp.py cost-table OLD-TABLE DIR... > check-cost.tsv
      Refresh check-cost.tsv's rows from the `metrics` artifacts of whole runs, one DIR per run.
"""
import glob
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys

NIX32 = "0123456789abcdfghijklmnpqrsvwxyz"


def nix32(b: bytes) -> str:
    n = (len(b) * 8 - 1) // 5 + 1
    out = []
    for i in range(n - 1, -1, -1):
        bit = i * 5
        j, k = divmod(bit, 8)
        c = b[j] >> k
        if j + 1 < len(b):
            c |= b[j + 1] << (8 - k)
        out.append(NIX32[c & 0x1F])
    return "".join(out)


def sri_to_nix32(h: str) -> str:
    """'sha256-<base64>' (path-info JSON) or 'sha256:<nix32>' -> 'sha256:<nix32>'."""
    import base64
    if h.startswith("sha256-"):
        return "sha256:" + nix32(base64.b64decode(h[len("sha256-"):]))
    if h.startswith("sha256:"):
        return h
    raise SystemExit(f"cihelp: unknown hash format {h!r}")


def path_info(paths, closure):
    cmd = ["nix", "path-info", "--json-format", "1", "--json"] + (["-r"] if closure else []) + list(paths)
    out = subprocess.run(cmd, check=True, stdout=subprocess.PIPE).stdout
    data = json.loads(out)
    if isinstance(data, list):  # older Nix: a list of objects with "path"
        data = {d["path"]: d for d in data}
    return data


# Groups: seconds of fetching a runner spends the first time it needs a family's packages (measured: the first
# minutes of a leg, Nix runs 52404600846 and 52432584789), and the bounds of a runner's estimated load. A group is
# allowed to be as long as the longest single check, which no packing can shorten, so filling it up costs no wall
# clock; more runners than MAX_GROUPS only queue behind the account's 40-job limit.
FAMILY_SETUP = {"none": 20, "base": 60, "desktop": 130, "gnome": 150, "kde": 160, "cosmic": 150, "phone": 1300}
MIN_TARGET, MAX_TARGET, MAX_GROUPS, DEFAULT_WARM = 480, 1200, 24, 300


def read_costs(path):
    """check -> (cold seconds, warm seconds, family), from check-cost.tsv."""
    out = {}
    with open(path) as f:
        for line in f:
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            c = line.rstrip("\n").split("\t")
            if len(c) != 4 or c[3] not in FAMILY_SETUP:
                raise SystemExit(f"cihelp: {path}: want check, cold s, warm s, family ({' '.join(FAMILY_SETUP)}): {line!r}")
            out[c[0]] = (int(c[1]), int(c[2]), c[3])
    return out


def family_of(name):
    """The family of a check the table does not name: a guess that only moves the balance."""
    return next((f for f in ("gnome", "kde", "cosmic") if f in name), "desktop")


def pack(checks, costs):
    """Greedy, longest first, on as few runners as keep every shared one under the target. A check goes to a runner that
    already holds its family while that one stays under the target, else to the one that ends earliest with it; a family
    new to a runner costs its setup. RIME_GROUP_TARGET: the target in seconds, where one check alone needs more."""
    item = {c: costs[c][1:] if c in costs else (DEFAULT_WARM, family_of(c)) for c in checks}
    order = sorted(item, key=lambda c: (-item[c][0], c))
    target = int(os.environ.get("RIME_GROUP_TARGET") or min(MAX_TARGET, max(MIN_TARGET, max(s for s, _ in item.values()) + 60)))
    for n in range(1, min(MAX_GROUPS, len(order)) + 1):
        load, fams, groups = [0] * n, [set() for _ in range(n)], [[] for _ in range(n)]
        for c in order:
            secs, fam = item[c]

            def after(k):
                return load[k] + secs + (0 if fam in fams[k] else FAMILY_SETUP[fam])
            k = min(range(n), key=lambda k: (not (fam in fams[k] and after(k) <= target), after(k), k))
            load[k] = after(k)
            fams[k].add(fam)
            groups[k].append(c)
        # A check longer than the target on its own runner does not call for more runners.
        if all(s <= target or len(g) == 1 for s, g in zip(load, groups)):
            break
    return [(s, g) for s, g in sorted(zip(load, groups), key=lambda x: (-x[0], x[1])) if g]


def group(argv):
    if len(argv) != 1:
        raise SystemExit("usage: cihelp.py group COST-TABLE < checks")
    checks = [c for c in sys.stdin.read().split("\n") if c]
    if len(set(checks)) != len(checks):
        raise SystemExit("cihelp: group: a check is listed twice")
    out = []
    for i, (secs, g) in enumerate(pack(checks, read_costs(argv[0])) if checks else [], 1):
        out.append({"id": f"{i:02d}", "name": g[0] + (f" +{len(g) - 1}" if len(g) > 1 else ""),
                    "checks": " ".join(g), "estimate_s": secs})
    json.dump(out, sys.stdout, separators=(",", ":"))
    print()


def cost_table(argv):
    if len(argv) < 2:
        raise SystemExit("usage: cihelp.py cost-table OLD-TABLE DIR...")
    old = read_costs(argv[0])
    seen = {}
    for d in argv[1:]:
        for f in glob.glob(os.path.join(d, "*.metrics.json")):
            with open(f) as fh:
                m = json.load(fh)
            if m.get("status") == "pass" and not m.get("reused"):
                seen.setdefault(m["check"], []).append(m)
    rows = {}
    for c in set(old) | set(seen):
        cold, warm, fam = old.get(c, (600, DEFAULT_WARM, family_of(c)))
        colds = [m["seconds"] for m in seen.get(c, []) if not m.get("warm")]
        warms = [m["seconds"] for m in seen.get(c, []) if m.get("warm")]
        rows[c] = (round(statistics.median(colds)) if colds else cold, round(statistics.median(warms)) if warms else warm, fam)
    for c, (cold, warm, fam) in sorted(rows.items(), key=lambda r: (-r[1][0], r[0])):
        print(f"{c}\t{cold}\t{warm}\t{fam}")


def upstream_signed(info, keys):
    return any(s.split(":", 1)[0] in keys for s in (info.get("signatures") or []))


def export(argv):
    closure = unsigned = no_nar = False
    rest = []
    for a in argv:
        if a == "--closure":
            closure = True
        elif a == "--unsigned-only":
            unsigned = True
        elif a == "--no-nar":
            no_nar = True
        else:
            rest.append(a)
    if len(rest) < 2:
        raise SystemExit("usage: cihelp.py export DIR [--closure] [--unsigned-only] PATH...")
    d, paths = rest[0], rest[1:]
    keys = set((os.environ.get("UPSTREAM_KEYS") or "cache.nixos.org-1").split())
    infos = path_info(paths, closure)
    os.makedirs(os.path.join(d, "nar"), exist_ok=True)
    info_file = os.path.join(d, "nix-cache-info")
    if not os.path.exists(info_file):
        with open(info_file, "w") as f:
            f.write("StoreDir: /nix/store\nWantMassQuery: 0\nPriority: 30\n")
    written = 0
    for p in sorted(infos):
        info = infos[p]
        if unsigned and upstream_signed(info, keys):
            continue
        base = os.path.basename(p)
        h = base[:32]
        narinfo = os.path.join(d, h + ".narinfo")
        if os.path.exists(narinfo):
            print(f"have {p}")
            continue
        if no_nar:
            # Says that the path exists and its hash; `nix path-info --store` answers from it, nothing can fetch it.
            with open(narinfo + ".tmp", "w") as f:
                f.write(f"StorePath: {p}\nURL: nar/none\nCompression: none\nNarHash: {sri_to_nix32(info['narHash'])}\n"
                        f"NarSize: {info['narSize']}\nReferences: "
                        + " ".join(sorted(os.path.basename(r) for r in info.get("references") or [])) + "\n")
            os.replace(narinfo + ".tmp", narinfo)
            written += 1
            continue
        tmp = os.path.join(d, "nar", h + ".tmp")
        with open(tmp, "wb") as out:
            dump = subprocess.Popen(["nix-store", "--dump", p], stdout=subprocess.PIPE)
            z = subprocess.run(["zstd", "-q", "-T0", "-3", "-c"], stdin=dump.stdout, stdout=out, check=True)
            dump.stdout.close()
            if dump.wait() != 0 or z.returncode != 0:
                raise SystemExit(f"cihelp: could not dump {p}")
        sha = hashlib.sha256()
        with open(tmp, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                sha.update(chunk)
        fh = nix32(sha.digest())
        nar = os.path.join("nar", fh + ".nar.zst")
        os.replace(tmp, os.path.join(d, nar))
        lines = [
            f"StorePath: {p}",
            f"URL: {nar}",
            "Compression: zstd",
            f"FileHash: sha256:{fh}",
            f"FileSize: {os.path.getsize(os.path.join(d, nar))}",
            f"NarHash: {sri_to_nix32(info['narHash'])}",
            f"NarSize: {info['narSize']}",
            "References: " + " ".join(sorted(os.path.basename(r) for r in info.get("references") or [])),
        ]
        if info.get("deriver"):
            lines.append(f"Deriver: {os.path.basename(info['deriver'])}")
        if info.get("ca"):
            lines.append(f"CA: {info['ca']}")
        with open(narinfo + ".tmp", "w") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(narinfo + ".tmp", narinfo)
        written += 1
        print(f"wrote {p} ({info['narSize']} bytes)")
    print(f"cihelp: {written} path(s) written to {d}", file=sys.stderr)


TS = re.compile(r"^(\d+(?:\.\d+)?) (.*)$")
BUILDING = re.compile(r"^building '/nix/store/[a-z0-9]{32}-(.+)\.drv'")
COPYING = re.compile(r"^copying path '(/nix/store/[^']+)' from '([^']+)'")
PREFIX = re.compile(r"^([^ >]+)> ")
EVAL_END = re.compile(r"^(these \d+ (derivations|paths) will be|this (derivation|path) will be|copying path|building ')")
FINISHED = re.compile(r"test script finished in ([0-9.]+)s")


def metrics(argv):
    if len(argv) != 5:
        raise SystemExit("usage: cihelp.py metrics CHECK TLOG STATUS SECS DEVCACHE")
    check, tlog, status, secs, devcache = argv
    lines = []
    if os.path.exists(tlog):
        with open(tlog, errors="replace") as f:
            for raw in f:
                m = TS.match(raw.rstrip("\n"))
                if m:
                    lines.append((float(m.group(1)), m.group(2)))
    t0 = lines[0][0] if lines else None
    eval_end = None
    copies = {}
    copy_t = []
    builds = {}
    last_out = {}
    vm = None
    for t, body in lines:
        if eval_end is None and EVAL_END.match(body):
            eval_end = t
        m = COPYING.match(body)
        if m:
            src = "dev-cache" if m.group(2).startswith("file://") else m.group(2)
            copies[src] = copies.get(src, 0) + 1
            copy_t.append(t)
            continue
        m = BUILDING.match(body)
        if m:
            builds.setdefault(m.group(1), t)
            continue
        m = PREFIX.match(body)
        if m:
            last_out[m.group(1)] = t
        m = FINISHED.search(body)
        if m:
            vm = float(m.group(1))
    # A derivation's time: from nix's "building '...'" to the last line its builder printed ("<name>> ...", the
    # prefix nix -L gives; pname without the version). Builds overlap, so these do not add up to the leg's time.
    spans = []
    ends = []
    for name, start in builds.items():
        short = re.sub(r"-[0-9][^-]*(-unstable.*)?$", "", name)
        end = max(last_out.get(short, start), last_out.get(name, start))
        ends.append(end)
        spans.append((round(max(end - start, 0.0), 1), name))
    spans.sort(reverse=True)
    started = float(os.environ.get("RIME_BUILD_STARTED") or (t0 or 0))
    data = {
        "check": check,
        "status": status,
        "seconds": int(secs) if str(secs).isdigit() else secs,
        "eval_s": round(eval_end - started, 1) if eval_end is not None and started else None,
        "substituted": sum(copies.values()),
        "substituted_from": copies,
        "substitute_span_s": round(copy_t[-1] - copy_t[0], 1) if copy_t else 0,
        "local_builds": len(builds),
        "build_span_s": round(max(ends) - min(builds.values()), 1) if builds else 0,
        "biggest_builds": [{"name": n, "s": s} for s, n in spans[:3]],
        "rimed_built": any(n.startswith("rimed-") and not n.startswith("rimed-weakened") for n in builds),
        "vm_test_s": vm,
        "dev_cache": devcache,
        "reused": False,
        # Not the first check on its runner: most of its packages were already there (check-cost.tsv, warm seconds).
        "warm": os.environ.get("RIME_WARM") == "1",
    }
    json.dump(data, sys.stdout, indent=1, sort_keys=True)
    print()


def metrics_table(argv):
    if len(argv) != 1:
        raise SystemExit("usage: cihelp.py metrics-table DIR")
    rows = []
    for f in sorted(glob.glob(os.path.join(argv[0], "*.metrics.json"))):
        try:
            with open(f) as fh:
                rows.append(json.load(fh))
        except (OSError, ValueError) as e:
            print(f"cihelp: skipping {f}: {e}", file=sys.stderr)
    print("| check | result | total s | eval s | substituted (dev cache) | local builds | biggest local builds | VM test s | dev cache |")
    print("|---|---|---|---|---|---|---|---|---|")
    tot = {"s": 0, "subst": 0, "dev": 0, "builds": 0, "rimed": 0, "reused": 0}
    for r in sorted(rows, key=lambda r: -(r.get("seconds") or 0) if isinstance(r.get("seconds"), int) else 0):
        if r.get("reused"):
            tot["reused"] += 1
            print(f"| `{r['check']}` | REUSED | 0 | | | | | | |")
            continue
        dev = (r.get("substituted_from") or {}).get("dev-cache", 0)
        big = ", ".join(f"{b['name']} {b['s']:.0f}s" for b in r.get("biggest_builds") or [])
        secs = r.get("seconds") or 0
        tot["s"] += secs if isinstance(secs, int) else 0
        tot["subst"] += r.get("substituted") or 0
        tot["dev"] += dev
        tot["builds"] += r.get("local_builds") or 0
        tot["rimed"] += 1 if r.get("rimed_built") else 0
        print(f"| `{r['check']}` | {r.get('status')} | {secs} | {r.get('eval_s') if r.get('eval_s') is not None else ''} | "
              f"{r.get('substituted') or 0} ({dev}) | {r.get('local_builds') or 0} | {big} | "
              f"{r.get('vm_test_s') if r.get('vm_test_s') is not None else ''} | {r.get('dev_cache') or ''} |")
    print()
    print(f"Legs with metrics: {len(rows) - tot['reused']} built, {tot['reused']} reused. Build seconds summed: {tot['s']}. "
          f"Paths substituted: {tot['subst']} ({tot['dev']} from the dev cache). Local builds: {tot['builds']}. "
          f"Legs that compiled rimed: {tot['rimed']}.")
    again = {}
    for r in rows:
        for b in r.get("biggest_builds") or []:
            if b["s"] >= 30 and not re.match(r"vm-test-run-|unit-|X-|system-path|closure-info", b["name"]):
                again.setdefault(b["name"], []).append(b["s"])
    for name, s in sorted(again.items(), key=lambda x: -sum(x[1])):
        if len(s) >= 4:
            print(f"\nCompiled again in {len(s)} checks, {sum(s):.0f} s in all: `{name}`. Does it belong in nix/ci/prebuild.txt?")


def main():
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    cmd, argv = sys.argv[1], sys.argv[2:]
    {"export": export, "metrics": metrics, "metrics-table": metrics_table, "group": group, "cost-table": cost_table}.get(
        cmd, lambda _a: (_ for _ in ()).throw(SystemExit(__doc__)))(argv)


if __name__ == "__main__":
    main()
