#!/usr/bin/env python3
"""dev-kernel-quick.py check|done SOURCE BUILD STATE JOBS: rebuild after an edit without make's walk through every directory.

make visits some 2,000 directories to find out that nothing changed. The list of files and times from the last complete
build answers that at once. When the only changes are in .c files that belong to one object each, this runs the compile
commands Kbuild saved for those objects, then marks the archives, and the caller has make do the link alone.

check  exit 0: "nothing" or "link" on stdout, and the objects are up to date;  exit 3: do a complete build
done   remember the present files as built
In every case of doubt the answer is the complete build.
"""
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

mode, source, build, state, jobs = sys.argv[1], *(os.path.realpath(p) for p in sys.argv[2:5]), int(sys.argv[5])


def full(why):
    print(f"dev-kernel: complete build: {why}", file=sys.stderr)
    sys.exit(3)


def listing():
    # Not listed: editors' own files, which are not part of the kernel.
    out = subprocess.run(["find", source, "(", "-name", ".git", "-o", "-name", "*~", "-o", "-name", "*.sw[a-p]", "-o", "-name", "4913",
                          "-o", "-name", ".#*", ")", "-prune", "-o", "!", "-type", "d", "-printf", "%P\\t%T@ %s\\n"],
                         capture_output=True, text=True).stdout
    files = dict(line.split("\t") for line in out.splitlines())
    st = os.stat(f"{build}/.config")
    files["(the config)"] = f"{st.st_mtime_ns} {st.st_size}"
    return files


try:
    now = listing()
except (FileNotFoundError, ValueError):
    full("the source or its config is missing, or a file name has a line break or tab")
if mode == "done":
    with open(state + ".new", "w") as f:
        json.dump(now, f)
    os.replace(state + ".new", state)
    sys.exit()

try:
    with open(state) as f:
        old = json.load(f)
except (FileNotFoundError, ValueError):
    full("no finished build to start from")
if now.keys() != old.keys():
    full(f"files came or went: {', '.join(sorted(now.keys() ^ old.keys())[:3])}")
changed = [f for f in now if now[f] != old[f]]
if not changed:
    print("nothing")
    sys.exit()
os.chdir(build)
other = [f for f in changed if not f.endswith(".c")]
if other:
    full(f"{other[0]} changed")
if len(changed) > 32:
    full(f"{len(changed)} files changed")

archive = subprocess.run(["ar", "t", "vmlinux.a"], capture_output=True, text=True)
if archive.returncode:
    full("no vmlinux.a")
builtin = {os.path.normpath(line) for line in archive.stdout.splitlines()}
work = []
for f in changed:
    # Every target whose saved dependencies name the file, so a .c file that another one includes is not missed.
    users = subprocess.run(["grep", "-rlF", "--include=.*.cmd", f"{source}/{f}", "."], capture_output=True, text=True).stdout.split()
    obj = f[:-2] + ".o"
    cmd = os.path.join(os.path.dirname(obj), f".{os.path.basename(obj)}.cmd")
    if [os.path.normpath(u) for u in users] != [cmd]:
        full(f"{f} is not the source of exactly one object ({len(users)} users)")
    with open(cmd) as c:
        text = c.read()
    saved = re.match(rf"savedcmd_{re.escape(obj)} := (.*)\n", text)
    if not saved or f"\nsource_{obj} := {source}/{f}\n" not in text:
        full(f"no saved command for {obj}")
    in_module = [m[:-4] for m in os.listdir(os.path.dirname(obj) or ".") if m.endswith(".mod")
                 and obj in open(os.path.join(os.path.dirname(obj), m)).read().split()]
    if (obj in builtin) == bool(in_module) or len(in_module) > 1:
        full(f"{obj} is not in exactly one of vmlinux and a module")
    module = os.path.join(os.path.dirname(obj), in_module[0]) if in_module else None
    work.append((f, obj, cmd, saved[1], text, module))


def unmake(command):
    return command.replace("$(pound)", "#").replace("$$", "$")


def compile_(w):
    f, obj, cmd, saved, text, _ = w
    print(f"  CC      {obj}", file=sys.stderr)
    if subprocess.run(["sh", "-c", "set -e; " + unmake(saved)]).returncode:
        return False
    dep = os.path.join(os.path.dirname(obj), f".{os.path.basename(obj)}.d")
    fresh = subprocess.run(["scripts/basic/fixdep", dep, obj, saved], capture_output=True, text=True, check=True).stdout
    tail = re.search(rf"\n+{re.escape(obj)}: \$\(wildcard .*objtool\)\n", text)
    with open(cmd, "w") as c:
        c.write(fresh + (tail[0] if tail else ""))
    os.unlink(dep)
    return True


with ThreadPoolExecutor(jobs) as pool:
    if not all(pool.map(compile_, work)):
        sys.exit("dev-kernel: the compile failed")
for module in {w[5] for w in work if w[5]}:
    # A module of several files is their ld -r; one of a single file is that object itself.
    if f"{module}.o" in {w[1] for w in work}:
        continue
    with open(os.path.join(os.path.dirname(module), f".{os.path.basename(module)}.o.cmd")) as c:
        saved = re.match(r"savedcmd_\S+ := (.*)\n", c.read())
    print(f"  LD [M]  {module}.o", file=sys.stderr)
    if not saved or subprocess.run(["sh", "-c", "set -e; " + unmake(saved[1])]).returncode:
        sys.exit(f"dev-kernel: linking {module}.o failed")
if any(not w[5] for w in work):
    os.utime("built-in.a")
if any(w[5] for w in work):
    os.utime("modules.order")
print("link")
