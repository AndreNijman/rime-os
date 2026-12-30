#!/usr/bin/env python3
"""TEST ONLY. Spoil one package of an unpacked binary cache, for the offline ISO's refusals (offline.sh negative).

  spoil-cache.py path DIR TOPLEVEL     the NAR of a small Rime-built path is replaced by a valid NAR of other content;
                                       the narinfo, its NarHash and its signature are the published ones
  spoil-cache.py signer DIR TOPLEVEL   a path signed by rime-cache-1 gets a signature of the same key NAME made with
                                       another key; its content is right

The path is a direct reference of the system, so every install needs it."""
import base64
import os
import subprocess
import sys

case, d, top = sys.argv[1:]


def fields(p):
    return [l.split(": ", 1) for l in open(p).read().splitlines() if ": " in l]


direct = dict(fields(f"{d}/{top[11:43]}.narinfo"))["References"].split()
TOKEN = b"\x08\0\0\0\0\0\0\0contents"
cand = []
for r in direct:
    p = f"{d}/{r[:32]}.narinfo"
    f = dict(fields(p))
    if f["Sig"].startswith("rime-cache-1:"):
        cand.append((int(f["NarSize"]), p, f))
for _, p, f in sorted(cand, key=lambda c: c[0]):
    nar = os.path.join(d, f["URL"])
    raw = bytearray(subprocess.run(["zstd", "-dc", nar], check=True, stdout=subprocess.PIPE).stdout)
    i = raw.find(TOKEN)
    if i >= 0 and int.from_bytes(raw[i + 16:i + 24], "little") > 0:
        break
else:
    sys.exit("no Rime-signed direct reference holds a file")
if case == "path":
    # One bit of a file's first byte: the archive still parses, only its content hash is wrong.
    raw[i + 24] ^= 1
    os.unlink(nar)
    subprocess.run(["zstd", "-q", "-o", nar], input=bytes(raw), check=True)
elif case == "signer":
    text = open(p).read().replace("Sig: " + f["Sig"], "Sig: rime-cache-1:" + base64.b64encode(os.urandom(64)).decode())
    open(p, "w").write(text)
else:
    sys.exit(__doc__)
print(f"{case}: {f['StorePath']}")
