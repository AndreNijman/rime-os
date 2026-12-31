"""prove.py RELEASE: the systems on the ISO are the published release's. Read from the registry and from the ISO itself, not from the
build: the manifest by its digest, both closures walked in it, and every path in the ISO's cache by name, content hash and size."""
import base64, hashlib, json, os, subprocess, sys
rel, iso, work = sys.argv[1], os.environ["ISO"], os.environ["LABROOT"] + "/tmp/prove"
os.makedirs(work)
def sh(*c): return subprocess.run(c, check=True, stdout=subprocess.PIPE, text=True).stdout
repo = "docker://ghcr.io/andrenijman/rime-os"
def layer(d): m = json.load(open(d + "/manifest.json")); f = m["layers"][0]["digest"][7:]; b = open(d + "/" + f, "rb").read(); assert hashlib.sha256(b).hexdigest() == f; return json.loads(b)
sh("skopeo", "copy", "--quiet", "--src-no-creds", repo + ":nix-channels", "dir:" + work + "/ch")
digest = {c["digest"] for c in layer(work + "/ch")["channels"] if c["release"] == rel}; assert len(digest) == 1, digest
digest = digest.pop(); sh("skopeo", "copy", "--quiet", "--src-no-creds", repo + "@" + digest, "dir:" + work + "/m")
assert "sha256:" + hashlib.sha256(open(work + "/m/manifest.json", "rb").read()).hexdigest() == digest
m = layer(work + "/m"); P = m["paths"]; assert m["release"] == rel; plan = json.load(open(os.environ["PLAN"]))
want, tops = set(), {}
for v in ("plain", "plain-gaming"):
    top = m["variants"][v]["toplevel"]; tops[v] = P[top]["path"]; todo = [top]
    while todo:
        i = todo.pop()
        if i not in want: want.add(i); todo += P[i]["references"]
assert (plan["release"], plan["digest"], plan["systems"]) == (rel, digest, tops), plan
sh("xorriso", "-osirrox", "on", "-indev", iso, "-extract", "/nix-cache.img", work + "/c.img")
subprocess.run(["unsquashfs", "-q", "-n", "-no-xattrs", "-d", work + "/c", work + "/c.img", "*.narinfo"], check=True, stdout=subprocess.DEVNULL)
A = "0123456789abcdfghijklmnpqrsvwxyz"
def raw(h):   # sha256:<nix base 32>, or the SRI form
    if h.startswith("sha256-"): return base64.b64decode(h[7:])
    n = 0
    for c in h.split(":")[1]: n = n * 32 + A.index(c)
    return n.to_bytes(33, "little")[:32]
have = {}
for f in os.listdir(work + "/c"):
    if f.endswith(".narinfo"):
        i = dict(l.split(": ", 1) for l in open(work + "/c/" + f).read().splitlines() if not l.startswith("Sig")); have[i["StorePath"]] = (raw(i["NarHash"]), int(i["NarSize"]))
need = {P[i]["path"]: (raw(P[i]["nar_hash"]), P[i]["nar_size"]) for i in want}
print("release %s, manifest %s, built from main at %s" % (rel, digest, m["source"]["rime_os"])); print(json.dumps(tops, indent=1))
print("%d paths in the manifest's two closures, %d on the ISO, %d the same by name, content hash and size" % (len(need), len(have), sum(have.get(k) == v for k, v in need.items())))
sys.exit(0 if have == need else 1)
