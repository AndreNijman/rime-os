#!/usr/bin/env python3
"""Run the checks that a change can affect, quickest first, and say what was not run.

  tools/check.sh [FILE...]   default: everything that differs from origin/main (committed, uncommitted, untracked)

  --list            print the plan and the reasons, run nothing
  --all             every suite and crate, whatever changed
  --nix             also name the flake checks whose derivation differs from origin/main (about 20 minutes,
                    twice that the first time on a commit, and up to 20 GB of memory)
  --jobs N          suites at once (default: a third of the processors, at most 6)
  --slow            also the suites that take over three minutes, which otherwise run only if the change names them
  --budget SECONDS  start no more suites after this long, and list the ones left
  --no-base         when a suite fails, do not run it again without your change
  --trace [SUITE..] record in tools/check/reads.tsv the repository files suites open that their text does not show

How a suite is chosen. A suite runs when it changed, when its text names a changed file (or walks a directory that
holds one), or when it opened the file the last time it was traced (reads.tsv, which only ever adds). A suite that
drives a program from rimed/ also runs when a crate of that program changed. Cargo tests run for the changed crates
and every crate that depends on them, and for a crate whose source names a changed file. Nothing here is a list of
paths kept by hand. How a suite is called, and where, is read from .github/workflows.

Suites run isolated (tools/check/isolate.sh). One that fails is run once more without your change, so that a suite
this computer cannot run is not mistaken for one you broke.

Exit status: 0 nothing that ran failed, 1 something failed, 2 the tool could not do its work. 0 does not mean that
everything passed: the summary names what was not run, and CI runs all of it.
"""
import argparse
import concurrent.futures
import contextlib
import fcntl
import fnmatch
import functools
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = ROOT / "tools/check"
READS = Path(os.environ.get("RIME_CHECK_READS", HERE / "reads.tsv"))
SLOW = 180         # seconds
STATE = Path(os.environ.get("RIME_CHECK_STATE")
             or Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "rime-check").resolve()
WORKSPACES = ("rimed", "nix/earbuds", "nix/integrations/cosmic", "windows-installer")
SUITE = re.compile(r"(^|/)((test|check|mutate|measure)-[^/]+|test_[^/]+\.py|[^/]+_test\.py|run-(\w+lab|chaos)|"
                   r"[^/]+\.test\.m?js)$")
NOT_A_SUITE = re.compile(r"\.(toml|nix|qml|tsv|txt|md|kt|fedora|jsonl|json|conf|patch)$")
WALK = re.compile(r"\b(find|grep\s+-\w*[rR]\w*|rglob|glob|os\.walk|iterdir|git\s+(-C\s+\S+\s+)?(ls-files|grep)|cp\s+-\w*[ar]|"
                  r"copytree|tar)\b|for \w+ in ")


WALK_WORDS = ("find", "grep", "glob", "walk", "iterdir", "ls-files", "cp ", "copytree", "tar", "for ")


def git(*args, check=True):
    r = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, errors="replace")
    if check and r.returncode:
        raise SystemExit(f"check: git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout


@functools.cache
def read(path):
    try:
        return (ROOT / path).read_text(errors="replace")
    except OSError:
        return ""


def code(path):
    """The file without its whole-line comments. A comment that names a file is not a use of it."""
    mark = "//" if path.endswith((".js", ".mjs", ".rs")) else "#"
    text = "\n".join(line for line in read(path).splitlines() if not line.lstrip().startswith(mark))
    return re.sub(r"\\\n\s*", " ", text)          # a command wrapped over several lines is one line


# ── what is there ────────────────────────────────────────────────────────────────────────────────────────────────
def base_commit():
    base = git("merge-base", "origin/main", "HEAD", check=False).strip()
    if not base:
        raise SystemExit("check: no origin/main to compare with (git fetch origin)")
    return base


def changed_files(base):
    # --no-renames: a rename is a delete and an add, so a suite that names the old path runs.
    out = git("-c", "core.quotePath=false", "diff", "--name-only", "--no-renames", base).splitlines()
    out += git("-c", "core.quotePath=false", "ls-files", "--others", "--exclude-standard").splitlines()
    return sorted(set(out))


@functools.cache
def tree():
    files = set(git("-c", "core.quotePath=false", "ls-files", "--cached", "--others", "--exclude-standard").splitlines())
    return {f for f in files if os.path.lexists(ROOT / f)}


def workflow_steps():
    """(workflow, step name, its run: block without comments) for every step, by indentation."""
    for wf in sorted((ROOT / ".github/workflows").glob("*.yml")):
        name, lines, i = "", wf.read_text().splitlines(), 0
        while i < len(lines):
            line = lines[i]
            i += 1
            if m := re.match(r"\s*- name:\s*(.*)", line):
                name = m[1].strip("'\"")
            m = re.match(r"(\s*)(?:- )?run:\s*(.*)", line)
            if not m:
                continue
            body = [m[2]] if m[2] and m[2][0] not in "|>" else []
            while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > len(m[1])):
                if not lines[i].lstrip().startswith("#"):
                    body.append(lines[i])
                i += 1
            yield wf.name, name, re.sub(r"\\\n\s*", " ", "\n".join(body))


class Suite:
    def __init__(self, path):
        self.path = path
        self.calls = []          # argument strings CI uses
        self.places = set()      # "plain", "root", "container"
        self.only_ci = ""        # why it is not run here


def interpreter(path):
    head = read(path).split("\n", 1)[0]
    if path.endswith((".js", ".mjs")):
        return "node"
    if path.endswith(".py") or "python" in head:
        return "python3"
    return "bash" if path.endswith(".sh") or re.match(r"#!.*\b(ba|da|k)?sh\b", head) else ""


@functools.cache
def find_suites():
    suites = {}
    for path in sorted(tree()):
        if SUITE.search(path) and not NOT_A_SUITE.search(path) and interpreter(path):
            suites[path] = Suite(path)
    names = {}
    for path in suites:
        names.setdefault(path.rsplit("/", 1)[-1], []).append(path)
    word = re.compile(r"(?P<path>[\w./-]*(?:" + "|".join(map(re.escape, names)) + r"))(?![\w.-])(?P<args>[^|;&()<>`]*)")
    for _, _, body in workflow_steps():
        container = False
        for line in body.splitlines():
            container = container or bool(re.search(r"\b(docker|podman) run\b", line))
            for m in word.finditer(line):
                before = line[:m.start()]
                if not re.search(r"(^|[\s\"'(!])(bash|python3|node|sudo( \w+=\S+)*|\w+=\S*|if|!|\S*in-login-session\.sh|--)?\s*[\"']?$",
                                 before) or re.search(r"\b(shellcheck|bash -n|test -f|grep|for)\b", before):
                    continue
                hits = names[m["path"].rsplit("/", 1)[-1]]
                hits = [h for h in hits if h.endswith(m["path"].lstrip("./"))] or hits
                for path in hits[:1]:
                    args = re.sub(r"(\s\d|\s#.*)$", "", m["args"])
                    if args.count('"') % 2 or args.count("'") % 2:
                        args = args.rstrip().rstrip("'\"")
                    args = " ".join(args.split())
                    # An argument made of the step's own variables, or prose, cannot be repeated here.
                    if set(re.findall(r"\$\W*(\w+)", args)) - {"RUNNER_TEMP", "GITHUB_RUN_ID"} or "'" in args \
                            or re.match(r"[a-z]+ ", args):
                        suites[path].places.add("variables")
                        continue
                    if "/tmp/" in args:
                        suites[path].only_ci = "needs files that an earlier CI step fetches into /tmp"
                    if args not in suites[path].calls:
                        suites[path].calls.append(args)
                    suites[path].places.add("container" if container else "root" if "sudo" in before else "plain")
    not_in_ci = dict(re.findall(r"^([^#\s]\S*)\s+(.*)$", read("tests/suites-not-in-ci.txt"), re.M))
    for path, suite in list(suites.items()):
        text = code(path)
        tests_dir = path.startswith(("tests/", "installer/")) or "/tests/" in path or re.search(r"(^|/)(test[-_]|[^/]*_test\.py)", path)
        if not suite.calls and not tests_dir:
            del suites[path]     # a checker that needs arguments nobody gives it is a program, not a suite
            continue
        marker = re.search(r"^# check\.sh: only in CI: (.*)$", read(path), re.M)
        if marker:
            suite.only_ci = marker[1]
        elif path in not_in_ci:
            suite.only_ci = "not in CI either: " + not_in_ci[path]
        elif re.search(r"dbus-run-session(?![^\n]*--config-file)(\s+--|\s+[\"$\w])", text):
            suite.only_ci = "starts a session bus with the stock services, the real secrets service among them"
        elif suite.places - {"variables"} and "plain" not in suite.places:
            suite.only_ci = "CI runs it " + ("in a Fedora container" if "container" in suite.places else "as root")
        suite.calls = suite.calls or [""]
    return suites


# ── which files a piece of text is about ─────────────────────────────────────────────────────────────────────────
def expand(text, path):
    """Put the value of simple NAME=... assignments where $NAME is used, so "$LIBEXEC/$x" reads as a path. The
    directory a script finds from its own place (ROOT="$(cd "$(dirname "$0")/.." && pwd)") becomes @ROOT@."""
    values = {}
    for name, up, tail in re.findall(r"^\s*(\w+)=[\"']?(?:\$\{\w+:-)?\$\(cd (?:-- )?\"\$\(dirname (?:-- )?\"(?:\$0|\$\{BASH_SOURCE\[0\]\})\"\)"
                                     r"((?:/\.\.)*)\" && pwd\)\}?((?:/[\w.-]+)*)", text, re.M):
        place = path.split("/")[:-1]
        place = place[:max(0, len(place) - up.count(".."))]
        values.setdefault(name, "/".join(["@ROOT@", *place]) + tail)
    for name in re.findall(r"^\s*(\w+)=[\"']?(?:\$PWD|\$\((?:cd \.\. && )?pwd\)|\$\(git rev-parse --show-toplevel\))[\"']?\s*$", text, re.M):
        values.setdefault(name, "@ROOT@")
    for name, value in re.findall(r"^\s*(?:local |readonly |export )?(\w+)=[\"']?([^\"'\n]*?)[\"']?\s*(?:$|;|#)", text, re.M):
        if "/" in value and "$(" not in value and len(value) < 200:
            values.setdefault(name, value)
    for _ in range(3):
        text = re.sub(r"\$\{?(\w+)\}?", lambda m: values.get(m[1], m[0]), text)

    def joined(m):          # os.path.join(repo, "nix", "modules") in Python: a directory of the repository, or a file
        parts = [x for x in re.findall(r"\"([\w.-]+)\"", m[1]) if x != ".."]
        name = "/".join(parts)
        return f"{m[0]} {name}/*" if len(parts) > 1 and name in all_folders() else f"{m[0]} {name}"
    return re.sub(r"\bos\.path\.join\(\w+((?:, *\"[\w.-]+\")+)(?=[,)])", joined, text)


@functools.cache
def all_folders():
    return {"/".join(f.split("/")[:n]) for f in tree() for n in range(1, f.count("/") + 1)}


class Text:
    """What a suite's (or a crate's) own text says it reads."""

    def __init__(self, paths, follow=True):
        self.folders = {}
        seen, todo, parts = set(), list(paths), []
        while todo:
            path = todo.pop()
            if path in seen:
                continue
            seen.add(path)
            part = expand(code(path), path)
            parts.append(part)
            # A helper beside the suites, or another suite this one runs, is part of it: what that reads, this reads.
            if follow:
                here = path.rsplit("/", 1)[0]
                for helper in helpers():
                    base = helper.rsplit("/", 1)[-1]
                    if helper not in seen and base in part and (SUITE.search(helper) or helper.startswith(here + "/") or helper in part or "/lib/" in helper):
                        todo.append(helper)
        self.files = seen
        self.text = "\n".join(parts)
        self.words = set(re.findall(r"\.?[\w@+-]+(?:\.[\w@+-]+)*", self.text))
        # `cd "$WORK/x" && find .` walks something of its own, not the repository.
        rest = re.sub(r"\(\s*cd [\"']?(?!@ROOT@)[$/][^)]*\)", "", self.text)
        # What it searches with git, or with find and grep from the root: the rest of each command, for its patterns.
        self.searches = re.findall(r"git (?:-C \"?@ROOT@\"? )?ls-files\b([^|\n]*)|git (?:-C \"?@ROOT@\"? )?grep\b(?=[^\n]* -- \.|(?![^\n]* -- ))"
                                   r"|(?:find|grep -\w*r\w*(?: [^|\n]*)?) \"?(?:\.|@ROOT@)/?\"?(?=\s|$)", rest, re.M)
        self.walks = "\n".join(line for line in rest.splitlines()
                               if any(w in line for w in WALK_WORDS) and WALK.search(line)
                               and not re.search(r"\bcd [\"']?(?!@ROOT@)[$/]", line))

    def about_folder(self, folder):
        if folder not in self.folders:
            top, name = "/" not in folder, re.escape(folder)
            # One bare word such as "files" is only a directory after a command that takes one, or below the root.
            ahead = r"(@ROOT@/|/ \"|\./|\bfind (?:[\w./-]+ )*|\bgrep [^|\n]* )" if top else r"(^|[\s\"'=:/(])"
            reason = ""
            if folder in self.text:
                if top and re.search(rf"(?<![\w/.-])(@ROOT@/)?{name}/\*", self.text):
                    reason = f"reads {folder}/"
                elif not top and re.search(name + r"/?[\"']?(/?[\"']?[$*{]|/\*)", self.text):
                    reason = f"reads {folder}/"
                elif re.search(ahead + name + r"(?=$|[\s\"'/),;|])(?!/[\w.])", self.walks, re.M):
                    reason = f"walks {folder}/"
            self.folders[folder] = reason
        return self.folders[folder]

    def about(self, path):
        """Why this text is about `path`, or ""."""
        base = path.rsplit("/", 1)[-1]
        if path in self.files:
            return "is part of it"
        parent = "/".join(path.split("/")[-2:])
        plain = not re.search(r"[-_.]", base)
        if path in self.text or base in self.words and (parent in self.text or not (plain or common_names().get(base, 0) > 1)):
            return "names it"
        if base.endswith(".py") and re.search(rf"^\s*(from|import)\b.*\b{re.escape(base[:-3])}\b", self.text, re.M):
            return "imports it"
        stem = re.sub(r"\.in$", "", base)
        if stem != base and stem in self.words:
            return "names it"
        parts = path.split("/")
        for n in range(len(parts) - 1, 0, -1):
            if reason := self.about_folder("/".join(parts[:n])):
                return reason
        stem = base.split(".")[0]
        if len(parts) == 1 and stem and re.search(rf"\b{re.escape(stem)}\.?\*", self.text):
            return "matches it"
        for args in self.searches:
            globs = re.findall(r"['\"]([^'\"\s$]*\*[^'\"\s$]*)['\"]", args)
            if not globs or any(fnmatch.fnmatchcase(path, g) for g in globs):
                return "walks the repository"
        return ""


@functools.cache
def suite_text(path):
    return Text([path])


@functools.cache
def common_names():
    count = {}
    for f in tree():
        b = f.rsplit("/", 1)[-1]
        count[b] = count.get(b, 0) + 1
    return count


@functools.cache
def helpers():
    return [f for f in tree() if re.match(r"(tests|installer)/", f) and (f.endswith((".sh", ".py")) or read(f).startswith("#!"))
            or SUITE.search(f) and not NOT_A_SUITE.search(f) and "-" in f.rsplit("/", 1)[-1] + "-" * ("/tests/" in f)]


def traced_reads():
    """reads.tsv: suite, seconds, then the files and directories/ it opened."""
    table = {}
    if READS.is_file():
        for line in READS.read_text().splitlines():
            if line and not line.startswith("#"):
                suite, seconds, *paths = line.split("\t")
                table[suite] = (float(seconds), paths[0].split(" ") if paths and paths[0] else [])
    return table


# ── Rust ─────────────────────────────────────────────────────────────────────────────────────────────────────────
# What cargo and the suites call and a NixOS desktop may lack: program -> package. Missing ones come from the nixpkgs
# that flake.lock pins; without nix, a suite that needs one skips itself or fails with and without your change.
TOOLS = {"cargo": "cargo", "rustc": "rustc", "cargo-clippy": "clippy", "cc": "gcc", "mold": "mold", "bwrap": "bubblewrap", "openssl": "openssl",
         "luajit": "luajit", "zsh": "zsh", "strace": "strace", "shellcheck": "shellcheck", "mksquashfs": "squashfsTools",
         "update-desktop-database": "desktop-file-utils", "node": "nodejs"}


@functools.cache
def tool_path():
    """PATH with those tools on it. Asking nix costs a second, so the answer is kept while flake.lock stays the same."""
    path = os.environ["PATH"]
    want = sorted(p for t, p in TOOLS.items() if not shutil.which(t))
    if not want or not shutil.which("nix") or not (ROOT / "flake.nix").exists():
        return path
    key = hashlib.sha1((read("flake.lock") + " ".join(want)).encode()).hexdigest()[:12]
    kept = STATE / f"tools-{key}"
    dirs = kept.read_text().split(":") if kept.exists() else []
    if not dirs or not all(map(os.path.isdir, dirs)):
        r = subprocess.run(["nix", "shell", "--inputs-from", f"path:{pin_only()}", *(f"nixpkgs#{p}" for p in want), "-c", "printenv", "PATH"],
                           capture_output=True, text=True)
        if r.returncode:
            say("check: nix could not provide " + " ".join(want) + ": " + (r.stderr.strip().splitlines() or ["?"])[-1])
            return path
        dirs = [d for d in r.stdout.strip().split(":") if d.startswith("/nix/store/") and d not in path.split(":")]
        kept.write_text(":".join(dirs))
    return ":".join([path, *dirs])     # after your own, so your rustup or compiler wins


def pin_only():
    """flake.nix and flake.lock alone, so asking for the pinned nixpkgs does not copy the whole tree to the store."""
    d = STATE / "pin"
    d.mkdir(parents=True, exist_ok=True)
    for f in ("flake.nix", "flake.lock"):
        if not (d / f).exists() or (d / f).read_text() != read(f):
            (d / f).write_text(read(f))
    return d


class Crates:
    def __init__(self, workspace):
        self.dir = workspace
        self.error = ""
        r = None
        if shutil.which("cargo", path=tool_path()):
            r = subprocess.run(["cargo", "metadata", "--no-deps", "--offline", "--format-version", "1",
                                "--manifest-path", str(ROOT / workspace / "Cargo.toml")], capture_output=True, text=True)
        self.packages, self.uses, self.links, self.programs = {}, {}, {}, {}
        self.changed = set()
        if r is None or r.returncode:
            self.error = "no cargo and no nix" if r is None else (r.stderr.strip().splitlines() or ["?"])[-1]
            return
        meta = json.loads(r.stdout)
        self.target = meta["target_directory"]
        paths = {os.path.dirname(p["manifest_path"]): p["name"] for p in meta["packages"]}
        for p in meta["packages"]:
            where = os.path.dirname(p["manifest_path"])
            self.packages[p["name"]] = os.path.relpath(where, ROOT)
            self.uses[p["name"]] = {paths[d["path"]] for d in p["dependencies"] if d.get("path") in paths}
            self.links[p["name"]] = {paths[d["path"]] for d in p["dependencies"] if d.get("path") in paths and d["kind"] != "dev"}
            for t in p["targets"]:
                if "bin" in t["kind"] or "example" in t["kind"]:
                    self.programs[t["name"]] = p["name"]

    def owner(self, path):
        best = [n for n, d in self.packages.items() if path.startswith(d + "/")]
        return max(best, key=lambda n: len(self.packages[n]), default=None)

    @property
    def built(self):
        """The crates whose program or library is different now. A dev-dependency changes tests only."""
        return self.dependents(self.changed, self.links)

    def dependents(self, names, uses=None):
        out, grew = set(names), True
        while grew:
            more = {n for n, on in (uses or self.uses).items() if on & out} - out
            grew = bool(more)
            out |= more
        return out

    @functools.cached_property
    def texts(self):
        out = {}
        for name, d in self.packages.items():
            files = [f for f in tree() if f.startswith(d + "/") and f.endswith((".rs", "Cargo.toml"))]
            text = Text([], follow=False)
            text.text = "\n".join(code(f) for f in files)
            text.words = set(re.findall(r"\.?[\w@+-]+(?:\.[\w@+-]+)*", text.text))
            # A test that walks up from its own manifest directory, naming no file, reads every crate beside it.
            text.whole = bool(re.search(r"env!\(\"CARGO_MANIFEST_DIR\"\)\)\s*\.parent\(\)", text.text))
            out[name] = text
        return out


crates = functools.cache(Crates)


# ── the plan ─────────────────────────────────────────────────────────────────────────────────────────────────────
class Plan:
    def __init__(self, files, everything):
        self.files, self.syntax, self.crates, self.lint = files, [], {}, {}
        self.suites, self.only_ci, self.notes, self.unnamed = {}, {}, [], []
        suites, reads = find_suites(), traced_reads()
        self.all_suites = suites
        self.seconds = {s: v[0] for s, v in reads.items()} | json_file(STATE / "seconds.json")
        self.syntax = [f for f in (sorted(tree()) if everything else files) if (ROOT / f).is_file() and not (ROOT / f).is_symlink()]
        why = {s: [] for s in suites}
        texts = {}
        self.workspaces = [crates(w) for w in WORKSPACES if (ROOT / w / "Cargo.toml").is_file()
                           and (everything or self.rust_matters(w, files))]
        for w in self.workspaces:
            self.plan_crates(w, files, everything)
        for path in suites:
            texts[path] = suite_text(path)
        covered = set()
        for f in files:
            for path in suites:
                reason = "changed" if f == path else texts[path].about(f)
                if not reason and any(f == r or (r.endswith("/") and f.startswith(r)) for r in reads.get(path, (0, []))[1]):
                    reason = "opened it when it was traced"
                if reason:
                    why[path].append(f"{reason}: {f}" if reason != "changed" else "changed")
                    # Looking for conflict markers in every file is not a test of this one.
                    if reason != "walks the repository":
                        covered.add(f)
        rimed = next((w for w in self.workspaces if w.dir == "rimed"), None)
        self.programs = {}       # suite -> programs from rimed/ it drives
        for path in suites:
            self.programs[path] = programs_used(path)
        if rimed:
            for path in suites:
                for program in self.programs[path]:
                    owner = rimed.programs.get(program, program)
                    if owner in rimed.built or rimed.error and any(f.startswith("rimed/") for f in files):
                        why[path].append(f"drives {program}, whose crates changed")
        for path, reasons in why.items():
            if everything:
                reasons = reasons or ["--all"]
            if not reasons:
                continue
            target = self.only_ci if suites[path].only_ci else self.suites
            target[path] = sorted(set(reasons))
        in_crates = {f for w in self.workspaces for f in files if f.startswith(w.dir + "/") or w.named.get(f)}
        self.unnamed = [f for f in files if f not in covered and f not in in_crates]
        self.steps = {}
        steps = list(workflow_steps())
        for f in files:
            for wf, name, body in steps:
                if name and (f in body) and not any(s.rsplit("/", 1)[-1] in body for s in suites):
                    self.steps.setdefault((wf, name), []).append(f)

    @staticmethod
    @functools.cache
    def rust_text(workspace):
        return "\n".join(read(f) for f in tree() if f.startswith(workspace + "/") and f.endswith(".rs"))

    @classmethod
    def rust_matters(cls, workspace, files):
        """Reading cargo metadata costs a second. It is needed when a crate changed or its source names the file."""
        if any(f.startswith(workspace + "/") for f in files):
            return True
        text = cls.rust_text(workspace)
        return any(f.rsplit("/", 1)[-1] in text or any(p in text for p in folders(f)) for f in files)

    def plan_crates(self, w, files, everything):
        w.named = {}
        if w.error:
            self.notes.append(f"{w.dir}: crates not read ({w.error}), so no cargo test ran")
            return
        changed, reasons = set(), {}
        for f in files:
            owner = w.owner(f)
            if owner:
                changed.add(owner)
                reasons.setdefault(owner, f"changed: {f}")
            elif f in (f"{w.dir}/Cargo.toml", f"{w.dir}/Cargo.lock"):
                changed |= set(w.packages)
                for n in w.packages:
                    reasons.setdefault(n, f"{f} is every crate's")
            for name, text in w.texts.items():
                if owner == name:
                    continue
                if re.search(r"include_(str|bytes)!\(\"(\.\./)+" + re.escape(f), text.text):
                    changed.add(name)
                    reasons.setdefault(name, f"compiles in {f}")
                    w.named[f] = True
                elif names_in_rust(f, text):
                    reasons.setdefault(name, f"its source names {f}")
                    w.named[f] = True
        w.changed = changed
        self.lint[w.dir] = sorted(n for n in changed if reasons[n].startswith(("changed", "compiles", w.dir)))
        for n in w.dependents(changed) - set(reasons):
            reasons[n] = "depends on " + ", ".join(sorted(w.uses[n] & w.dependents(changed)))
        if changed:
            for n, text in w.texts.items():
                if text.whole:
                    reasons.setdefault(n, "reads the source of every crate")
        if everything:
            for n in w.packages:
                reasons.setdefault(n, "--all")
        if reasons:
            self.crates[w.dir] = reasons


def names_in_rust(path, text):
    base = path.rsplit("/", 1)[-1]
    if "/" not in path:
        return f'/{path}"' in text.text
    return path in text.text or any(p in text.text for p in folders(path)) or \
        (base in text.words and common_names().get(base, 1) == 1 and bool(re.search(r"[-_.]", base)))


def folders(path):
    """The directories of `path` as a string literal would hold them, deepest first; not the top two levels."""
    parts = path.split("/")[:-1]
    return ["/".join(parts[:n]) + '"' for n in range(len(parts), 1, -1)]


@functools.cache
def programs_used(path):
    """The programs from rimed/ that a suite drives."""
    text, out = suite_text(path).text, set()
    if re.search(r"\bRIME_BIN\b|\bRime=|debug/rime\b|\bBIN\}?/rime\b|-p rime\b|--bin rime\b", text):
        out.add("rime")
    if re.search(r"\bAID_BIN\b|debug/rime-aid\b|-p rime-aid\b", text):
        out.add("rime-aid")
    if re.search(r"\bRIMED_BIN\b|debug/rimed\b|-p rimed\b", text):
        out.add("rimed")
    out |= {p for p in re.findall(r"(?:debug|BIN\}?)/(rime-\w+)\b", text)}
    out |= {p for p in re.findall(r"cargo \w+[^\n]*-p (rime[\w-]*|rimed)", text)}
    return out


def json_file(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


# ── running ──────────────────────────────────────────────────────────────────────────────────────────────────────
print_lock = threading.Lock()


def say(*args):
    with print_lock:
        print(*args, flush=True)


def check_syntax(files, lint):
    """[(file, message)], how many were checked, and the kinds there is no parser for here. With `lint`, shell scripts
    also go through shellcheck as CONTRIBUTING.md asks; --all leaves that to check-shellcheck-coverage.sh."""
    bad, checked, without = [], 0, {}
    todo = {"bash": [], "node": [], "nix": [], "fish": [], "zsh": []}
    for f in files:
        ext = f.rsplit(".", 1)[-1] if "." in f.rsplit("/", 1)[-1] else ""
        try:
            raw = (ROOT / f).read_bytes()
        except OSError:
            continue
        head = raw[:120].split(b"\n", 1)[0].decode(errors="replace")
        kind = interpreter_kind(ext, head)
        if kind == "python":
            try:
                compile(raw, f, "exec", dont_inherit=True)
            except (SyntaxError, ValueError) as e:
                bad.append((f, f"{e}"))
            checked += 1
        elif kind in ("toml", "json"):
            try:
                (tomllib.loads if kind == "toml" else json.loads)(raw.decode())
            except ValueError as e:
                bad.append((f, f"{e}"))
            checked += 1
        elif kind in todo:
            todo[kind].append(f)
        elif ext in ("qml", "lua", "yml", "yaml", "rs", "kt", "nu"):
            without.setdefault("." + ext, []).append(f)

    def run(argv, f, text=None):
        r = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, input=text, errors="replace")
        return (f, (r.stderr or r.stdout).strip()) if r.returncode else None

    jobs = []
    for kind, argv in (("bash", ["bash", "-n"]), ("fish", ["fish", "-n"]), ("zsh", ["zsh", "-n"]), ("node", ["node", "--check"]),
                       ("nix", ["nix-instantiate", "--parse"])):
        if not todo[kind]:
            continue
        if not shutil.which(argv[0]):
            without.setdefault(f"{kind} ({argv[0]} is not installed)", []).extend(todo[kind])
            continue
        for f in todo[kind]:
            text = None
            if kind == "node" and re.search(r"^\s*\.(pragma|import)\b", read(f), re.M):
                text = re.sub(r"^(\s*)\.(pragma|import)\b.*$", "", read(f), flags=re.M)   # QML's own two directives
                jobs.append((["node", "--check", "-"], f, text))
            else:
                jobs.append(([*argv, f], f, None))
        checked += len(todo[kind])
    known = set(read("tests/shellcheck-known-failing.txt").split())
    if lint and shutil.which("shellcheck"):
        jobs += [(["shellcheck", "-S", "warning", "-x", f], f, None) for f in todo["bash"] if f not in known]
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        bad += [r for r in pool.map(lambda j: run(*j), jobs) if r]
    return bad, checked, without


def interpreter_kind(ext, head):
    if ext in ("py", "toml", "json", "nix"):
        return {"py": "python"}.get(ext, ext)
    if ext in ("js", "mjs"):
        return "node"
    if head.startswith("#!"):
        for word, kind in (("python", "python"), ("fish", "fish"), ("zsh", "zsh"), ("node", "node"), ("sh", "bash")):
            if re.search(rf"{word}\b", head):
                return kind
    return "bash" if ext == "sh" else ext


def can_isolate(scratch):
    scratch.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["bash", str(HERE / "isolate.sh"), str(ROOT), str(scratch), "true"], capture_output=True, text=True)
    shutil.rmtree(scratch, ignore_errors=True)
    return "" if r.returncode == 0 else (r.stderr.strip().splitlines() or ["unshare failed"])[-1]


def remove(path):
    subprocess.run(["chmod", "-R", "u+rwX", str(path)], stderr=subprocess.DEVNULL)
    shutil.rmtree(path, ignore_errors=True)


running = set()


unfinished = set()


def stop(signum=None, _frame=None):
    """Ctrl-C reaches only this process, because each suite is a group of its own: take them along."""
    for p in list(running):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(p.pid, signal.SIGKILL)
    if signum:
        for name in sorted(unfinished):
            say(f"  NOT RUN  {name}: stopped before it finished")
        say(f"check: stopped ({signal.Signals(signum).name}). What is above is all that is known.")
        os._exit(2)


def run_isolated(repo, scratch, argv, env, log, timeout):
    scratch.mkdir(parents=True, exist_ok=True)
    start = time.time()
    env = {**{k: v for k, v in os.environ.items() if k not in ("CARGO_TARGET_DIR", "CHECK_TARGET")}, **env}
    with open(log, "wb") as out:
        p = subprocess.Popen(["bash", str(HERE / "isolate.sh"), str(repo), str(scratch), *argv], stdout=out,
                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env,
                             start_new_session=True)
        running.add(p)
        try:
            rc = p.wait(timeout)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
            rc = 124
            out.write(f"\ncheck: stopped after {timeout} s\n".encode())
        running.discard(p)
    remove(scratch)
    return rc, time.time() - start


def verdict(rc, log):
    text = Path(log).read_text(errors="replace")
    skips = [s.strip() for s in re.findall(r"^\s*(?:::warning::)?(SKIP\b.*|.*\bSKIPPED\b.*)$", text, re.M)]
    # A few suites only say it in their last line, or in their own words.
    skips = skips or [s.strip() for s in re.findall(r"^(COULD NOT RUN.*|.*\b[1-9]\d* skipped\b.*|.*\(skipped[:=].*|.* checks skipped .*)$", text, re.M)]
    if rc == 0:
        return ("part" if skips else "pass"), skips
    # Exit 2, 3 or 77 with such a line is these suites' "could not run here".
    if rc in (3, 77) and skips or rc == 2 and skips and skips[0].startswith("COULD NOT RUN"):
        return "skip", skips
    return "fail", skips


def cargo_home():
    """The suites get a home of their own, so cargo and rustup must be told where the real downloads are."""
    env = {"CARGO_HOME": os.environ.get("CARGO_HOME", str(Path.home() / ".cargo"))}
    if (Path.home() / ".rustup").is_dir():
        env["RUSTUP_HOME"] = os.environ.get("RUSTUP_HOME", str(Path.home() / ".rustup"))
    return env


def test_programs(log, w, repo):
    """(package, target, program, folder) for each line of cargo's JSON that names a test program."""
    out = []
    for line in log.read_text(errors="replace").splitlines():
        item = json.loads(line) if line.startswith("{") else {}
        if item.get("executable") and item["profile"]["test"]:
            folder = Path(item["manifest_path"]).parent
            name = next((n for n, d in w.packages.items() if repo / d == folder), None)
            if name:
                out.append((name, item["target"]["name"], item["executable"], folder))
    return out


def driven_env(repo, target):
    """For a suite that drives a program: isolate.sh shows `target` as rimed/target of `repo`."""
    env = {**cargo_home(), "CHECK_TARGET": str(target)}
    for name, program in (("RIME_BIN", "rime"), ("AID_BIN", "rime-aid"), ("RIMED_BIN", "rimed")):
        if (Path(target) / "debug" / program).exists():
            env[name] = str(repo / "rimed/target/debug" / program)
    return env


def has_doc_tests(text):
    """A fence in a doc comment is a test unless it names another language."""
    fences = re.findall(r"^\s*//[/!]\s*```([\w, ]*)", text, re.M)[::2]
    return any(not lang or re.match(r"rust|no_run|should_panic|compile_fail|edition", lang) for lang in fences)


class Runner:
    def __init__(self, plan, args, base):
        self.plan, self.args, self.base = plan, args, base
        self.run_dir = STATE / f"run-{os.getpid()}"
        self.env, self.results, self.failed, self.base_dir = {}, {}, [], None
        self.base_lock, self.base_programs, self.base_tested = threading.Lock(), None, {}
        self.kept_lock = threading.Lock()
        self.not_run, self.crate_results, self.longest = [], [], {}

    def cargo(self, w, *argv, repo=None):
        """In the working tree, or in `repo`, a clone of the commit you started from."""
        words = ["cargo", *argv]
        log = self.run_dir / f"cargo-{w.dir.replace('/', '_')}-{argv[0]}{'-before' if repo else ''}.log"
        env = {**cargo_home(), **({"CARGO_TARGET_DIR": str(STATE / "base-target")} if repo else {})}
        start = time.time()
        with open(log, "wb") as out:
            rc = subprocess.run(words, cwd=(repo or ROOT) / w.dir, stdout=out, stderr=subprocess.STDOUT, env={**os.environ, **env}).returncode
        return rc, time.time() - start, log

    def report(self, word, name, seconds, log=None, lines=0, detail=""):
        text = f"{word:<5} {seconds:6.1f} s  {name}{detail}"
        if log and lines:
            tail = [x for x in Path(log).read_text(errors="replace").splitlines() if x.strip()]
            keep = [x for x in tail if re.search(r"^\s*(FAIL|FATAL|not ok|error(\[|:)|test .* FAILED|thread .* panicked)", x)][:lines]
            text += "".join(f"\n      {x[:200]}" for x in (keep or tail[-lines:]))
            text += f"\n      log: {log}"
        say(text)

    def rust(self, pool):
        """Compile every crate's tests together, run the chosen ones. `cargo test -p rime` alone would resolve other
        features for the shared dependencies and compile them all again; in the whole workspace only what changed is."""
        waiting = []
        for w in self.plan.workspaces:
            names = sorted(self.plan.crates.get(w.dir, {}))
            if not names:
                continue
            rc, s, log = self.cargo(w, "test", "--workspace", "--locked", "--no-run", "--message-format", "json-render-diagnostics")
            if rc:
                self.failed.append(f"cargo test --no-run in {w.dir}")
                self.report("FAIL", f"{w.dir}: build the tests", s, log, 12)
                continue
            self.report("ok", f"{w.dir}: tests built", s)
            waiting += [(w, *x) for x in test_programs(log, w, ROOT) if x[0] in names]
            if any(has_doc_tests(read(f)) for n in names for f in tree() if f.startswith(w.packages[n] + "/src/")):
                self.not_run.append((f"doc tests in {w.dir}", "only in CI"))
            lint = self.plan.lint.get(w.dir)
            if lint:
                rc, s, log = self.cargo(w, "clippy", "--workspace", "--locked", "--all-targets", "--", "-D", "warnings")
                if rc and "no such command" in log.read_text():
                    self.not_run.append((f"clippy in {w.dir}", "clippy is not installed"))
                else:
                    if rc:
                        self.failed.append(f"clippy in {w.dir}")
                    self.report("FAIL" if rc else "ok", f"{w.dir}: clippy", s, log, 12 if rc else 0)
        if self.no_isolation and waiting:
            self.not_run.append((f"{len(waiting)} cargo test programs", self.no_isolation))
            waiting = []
        return [pool.submit(self.crate_test, *x) for x in waiting]

    def crate_test(self, w, package, target, program, folder):
        name = f"{package}::{target}"
        key = hashlib.sha1(program.encode()).hexdigest()[:10]
        log = self.run_dir / f"{package}-{target}-{key}.log"

        def run(repo, program, folder, key, target_dir, log):
            env = {**cargo_home(), "CARGO_TARGET_DIR": str(target_dir)}
            argv = ["env", "-C", str(folder), f"CARGO_MANIFEST_DIR={folder}", f"CARGO_PKG_NAME={package}", program]
            return run_isolated(repo, self.run_dir / key, argv, env, log, 900)

        rc, seconds = run(ROOT, program, folder, key, w.target, log)
        m = re.search(r"^test result:.*? (\d+) passed; \d+ failed; (\d+) ignored", log.read_text(errors="replace"), re.M)
        detail = f", {m[2]} ignored" if m and m[2] != "0" else ""
        word = "fail" if rc else "pass"
        if rc and not self.args.no_base:
            def without():
                before = next((x for x in self.base_tests(w) if x[:2] == (package, target)), None)
                if not before:
                    return None
                log0 = log.with_suffix(".before.log")
                return failures(log0) if run(self.base_checkout(), before[2], before[3], key + "b", STATE / "base-target", log0)[0] else {}

            word, detail = self.judge(f"cargo test {name}", log, without, lambda: run(
                ROOT, program, folder, key + "c", w.target, log.with_suffix(".again.log"))[0] == 0)
        self.crate_results.append((word, int(m[1]) if m else 0))
        if word == "fail":
            self.failed.append(f"cargo test {name}")
        if word == "here":
            self.not_run.append((f"cargo test {name}, in part", "fails on this computer without your change too"))
        self.report({"pass": "pass", "fail": "FAIL", "here": "SAME", "flaky": "FLAKY"}[word], f"{name}: {m[1] if m else 0} passed", seconds, log,
                    20 if word == "fail" and "log: " not in detail else 0, detail)

    def judge(self, name, log, without, again):
        """Something failed: is it your change, this computer, or chance? `without` runs it on the commit you started
        from and returns its failures, `again` runs it here once more and says whether it passed."""
        then = self.before(name, without)
        if then is None:
            return "fail", "  (not compared: it is new, or the commit you started from does not build)"
        word, detail = compare(log, then)
        if word == "fail" and again():
            self.not_run.append((name, f"failed once and passed when run again, so nothing is proven: {log}"))
            return "flaky", "  (failed, then passed when run again)"
        if word == "fail":      # it may have passed there by luck
            word, detail = compare(log, self.before(name, without, more=True))
        return word, detail

    def before(self, name, run, more=False):
        """How something fails without your change. That stays the same while you edit, so it is kept per commit."""
        kept = STATE / f"before-{self.base}.json"
        with self.kept_lock:
            known = json_file(kept).get(name)
        if known is not None and not more:
            return known
        result = run()
        if result is None:
            return known
        with self.kept_lock:
            kept.write_text(json.dumps(json_file(kept) | {name: (known or {}) | result}))
            for old in sorted(STATE.glob("before-*.json"), key=lambda f: f.stat().st_mtime)[:-5]:
                old.unlink()
        return (known or {}) | result

    def base_tests(self, w):
        """The test programs of the commit you started from."""
        repo = self.base_checkout()
        with self.base_lock:
            if w.dir not in self.base_tested:
                rc, s, log = self.cargo(w, "test", "--workspace", "--locked", "--no-run", "--message-format", "json-render-diagnostics", repo=repo)
                self.report("note" if rc else "ok", f"{w.dir}: the tests without your change, to compare a failure with", s)
                self.base_tested[w.dir] = [] if rc else test_programs(log, w, repo)
        return self.base_tested[w.dir]

    def build_programs(self, suites):
        """The programs the chosen suites drive, built once, before them. Returns the suites that can run."""
        need = {p for s in suites for p in self.plan.programs[s]}
        if not need:
            return suites
        w = next((w for w in self.plan.workspaces if w.dir == "rimed"), None) or crates("rimed")
        if w.error:
            left = [s for s in suites if self.plan.programs[s]]
            self.not_run += [(s, f"needs a program from rimed/, and {w.error}") for s in left]
            return [s for s in suites if s not in left]
        packages = sorted({w.programs.get(p, p) for p in need} & set(w.packages))
        rc, s, log = self.cargo(w, "build", "--workspace", "--locked", "--bins", "--examples")
        self.report("FAIL" if rc else "ok", f"rimed: programs built from {', '.join(packages)}", s, log, 12 if rc else 0)
        if rc:
            self.failed.append("cargo build in rimed")
            left = [s for s in suites if self.plan.programs[s]]
            self.not_run += [(s, "the program it drives did not build") for s in left]
            return [s for s in suites if s not in left]
        self.env = driven_env(ROOT, w.target)
        return suites

    def base_checkout(self):
        """The commit you started from, in a clone of its own, to tell a suite you broke from one that fails here anyway.
        It is kept, so that cargo compiles little when it has to build the programs of that commit."""
        with self.base_lock:
            if self.base_dir is None:
                d = STATE / "base"
                self.base_file = open(STATE / "base.lock", "w")
                try:
                    fcntl.flock(self.base_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    d = self.run_dir / "base"       # another check is using it
                in_d = ["git", "-C", str(d)]
                if not d.is_dir() or subprocess.run([*in_d, "fetch", "-q", str(ROOT), "HEAD"], capture_output=True).returncode:
                    remove(d)
                    subprocess.run(["git", "clone", "-q", "--shared", "--no-checkout", str(ROOT), str(d)], check=True)
                subprocess.run([*in_d, "checkout", "-q", "-f", "--detach", self.base], check=True)
                subprocess.run([*in_d, "update-ref", "refs/remotes/origin/main", self.base], check=True)
                self.base_dir = d
        return self.base_dir

    def base_env(self):
        """What a suite needs to drive the programs of the commit you started from, or None if they do not build."""
        repo = self.base_checkout()
        with self.base_lock:
            if self.base_programs is None:
                rc, seconds, _ = self.cargo(crates("rimed"), "build", "--workspace", "--locked", "--bins", "--examples", repo=repo)
                self.report("note" if rc else "ok", "rimed: the programs without your change, to compare a failure with", seconds)
                self.base_programs = driven_env(repo, STATE / "base-target") if rc == 0 else {}
        return self.base_programs or None

    def command(self, repo, path, call):
        # The arguments go through a shell because CI's do; "$RUNNER_TEMP" and the like are set by isolate.sh.
        return ["bash", "-c", f"exec {interpreter(path)} {'./' if not path.startswith('/') else ''}{path} {call}"]

    def suite(self, path, call):
        name = f"{path} {call}".strip()
        key = hashlib.sha1(name.encode()).hexdigest()[:10]
        log = self.run_dir / f"{path.rsplit('/', 1)[-1]}-{key}.log"
        env = self.env if self.plan.programs[path] else {}
        rc, seconds = run_isolated(ROOT, self.run_dir / key, self.command(ROOT, path, call), env, log, 1800)
        word, skips = verdict(rc, log)
        detail = ""
        if word == "fail" and not self.args.no_base:
            if subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", f"{self.base}:{path}"], capture_output=True).returncode:
                detail = "  (new suite: nothing to compare with)"
            else:
                def without():
                    env = self.base_env() if self.plan.programs[path] else {}
                    if env is None:
                        return None
                    before = self.run_dir / f"{log.stem}-before.log"
                    rc0, _ = run_isolated(self.base_checkout(), self.run_dir / (key + "b"), self.command(ROOT, path, call), env, before, 1800)
                    return failures(before) if verdict(rc0, before)[0] == "fail" else {}

                def again():
                    second = self.run_dir / f"{log.stem}-again.log"
                    rc, _ = run_isolated(ROOT, self.run_dir / (key + "c"), self.command(ROOT, path, call), env, second, 1800)
                    return verdict(rc, second)[0] in ("pass", "part")

                word, detail = self.judge(name, log, without, again)
        self.results[name] = (word, seconds, skips)
        if word == "fail":
            self.failed.append(name)
        shown = {"pass": "pass", "part": "part", "skip": "SKIP", "fail": "FAIL", "here": "SAME", "flaky": "FLAKY"}[word]
        if word in ("part", "skip"):
            detail = f"  ({len(skips)} skipped: {skips[0][:90]})"
        self.report(shown, name, seconds, log, 8 if word == "fail" and "log: " not in detail else 0, detail)
        return name, seconds

    def run(self):
        start = time.time()
        remove(self.run_dir)
        self.run_dir.mkdir(parents=True)
        plan, args = self.plan, self.args
        bad, checked, without = check_syntax(plan.syntax, not args.all)
        for f, message in bad:
            say(f"FAIL  syntax  {f}\n      " + "\n      ".join(message.splitlines()[:6]))
            self.failed.append(f"syntax of {f}")
        say(f"{'FAIL' if bad else 'pass'}  {time.time() - start:6.1f} s  syntax of {checked} file(s)")
        for kind, files in sorted(without.items()):
            self.not_run.append((f"syntax of {len(files)} {kind} file(s)", "no parser for them here"))
        self.no_isolation = can_isolate(self.run_dir / "probe")
        if self.no_isolation:
            self.no_isolation = f"suites cannot be isolated here ({self.no_isolation})"
        chosen = sorted(plan.suites, key=lambda s: plan.seconds.get(s, 5))
        if self.no_isolation:
            self.not_run += [(s, self.no_isolation) for s in chosen]
            chosen = []
        for s in plan.too_slow(args):
            if s in chosen:
                chosen.remove(s)
                self.not_run.append((s, f"takes about {plan.seconds[s] / 60:.0f} minutes: add --slow"))
        plain = [s for s in chosen if not plan.programs[s]]
        driven = [s for s in chosen if plan.programs[s]]
        jobs = args.jobs or max(2, min(6, (os.cpu_count() or 4) // 3))
        times = json_file(STATE / "seconds.json")

        def launch(pool, suites):
            unfinished.update(suites)
            return [pool.submit(self.one, s, call, start, times) for s in suites for call in plan.all_suites[s].calls]

        with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
            waiting = launch(pool, plain)
            waiting += self.rust(pool)     # compiling keeps the processors busy; most suites beside it are waiting
            waiting += launch(pool, self.build_programs(driven))
            for w in waiting:
                w.result()
        (STATE / "seconds.json").write_text(json.dumps(times))
        self.summary(time.time() - start)
        return 1 if self.failed else 0

    def one(self, path, call, start, times):
        if self.args.budget and time.time() - start > self.args.budget:
            self.not_run.append((f"{path} {call}".strip(), f"--budget {self.args.budget} was used up"))
            return
        _, seconds = self.suite(path, call)
        self.longest[path] = times[path] = round(max(seconds, self.longest.get(path, 0)), 1)      # it can have several calls
        unfinished.discard(path)

    def summary(self, seconds):
        words = [r[0] for r in self.results.values()]
        say(f"\n── {seconds:.0f} s ──")
        if self.crate_results:
            say(f"crate tests: {sum(n for _, n in self.crate_results)} passed in {len(self.crate_results)} programs, "
                f"{sum(1 for word, _ in self.crate_results if word == 'fail')} programs failed")
        say(f"suites: {words.count('pass')} passed, {words.count('part')} passed with parts skipped, {words.count('fail')} failed, "
            f"{words.count('here')} fail here with or without your change, {words.count('skip')} skipped themselves")
        for name in self.failed:
            say(f"  FAILED   {name}")
        not_run = self.not_run + [(s, self.plan.all_suites[s].only_ci) for s in sorted(self.plan.only_ci)]
        not_run += [(n, "skipped itself: " + r[2][0][:90]) for n, r in self.results.items() if r[0] == "skip"]
        not_run += [(n, "fails on this computer without your change too") for n, r in self.results.items() if r[0] == "here"]
        for name, reason in not_run:
            say(f"  NOT RUN  {name}: {reason}")
        self.plan.leftovers()
        if self.failed:
            say(f"{len(self.failed)} failed. Logs: {self.run_dir}")
        elif any("failed once" in reason for _, reason in self.not_run):
            say(f"Nothing failed twice. This is not a full pass: CI runs everything. Logs: {self.run_dir}")
        else:
            say("Nothing that ran failed. This is not a full pass: CI runs everything.")
            remove(self.run_dir)


def failures(log):
    """The lines that name a failure: without the parts that differ from run to run, and as they are."""
    text = Path(log).read_text(errors="replace")
    lines = re.findall(r"^test .* FAILED$", text, re.M) or re.findall(r"^\s*(?:FAIL|FATAL|not ok|ERROR|error).*$", text, re.M)
    own = f"{re.escape(str(ROOT))}|{re.escape(str(STATE))}(/run-\\d+)?/base"
    return {re.sub(own + r"|/tmp/\S+|\b[0-9a-f]{7,}\b|\d+(\.\d+)? ?m?s\b|\b\d{4,}\b", "", x).strip(): x.strip() for x in lines} or {"exit": ""}


def compare(log, then):
    """A failure with your change against the ones without it ({} when it passes): the word for it, and what to say."""
    if not then:
        return "fail", "  (passes without your change)"
    new = [line for key, line in failures(log).items() if key not in then]
    if not new:
        return "here", "  (fails the same way without your change, so it says nothing)"
    return "fail", (f"  ({len(new)} failure(s) that are not there without your change)" + "".join(f"\n      {x[:200]}" for x in new[:8])
                    + f"\n      log: {log}")


# ── the flake checks (--nix) ─────────────────────────────────────────────────────────────────────────────────────
def snapshot(where, tree_ish):
    """A plain copy of a commit, or of the working tree with its untracked files when tree_ish is None."""
    remove(where)
    where.mkdir(parents=True)
    if tree_ish is None:
        env = {**os.environ, "GIT_INDEX_FILE": str(where) + ".index"}
        shutil.copyfile(git("rev-parse", "--path-format=absolute", "--git-path", "index").strip(), env["GIT_INDEX_FILE"])
        subprocess.run(["git", "-C", str(ROOT), "add", "-A"], env=env, check=True)
        tree_ish = subprocess.run(["git", "-C", str(ROOT), "write-tree"], env=env, check=True, capture_output=True, text=True).stdout.strip()
        os.unlink(env["GIT_INDEX_FILE"])
    tar = subprocess.Popen(["git", "-C", str(ROOT), "archive", tree_ish], stdout=subprocess.PIPE)
    subprocess.run(["tar", "-x", "-C", str(where)], stdin=tar.stdout, check=True)
    if tar.wait():
        raise SystemExit("check: git archive failed")


def check_derivations(where, jobs):
    """{flake check: derivation path or "" when it does not evaluate}. Checks share an evaluator, as many as fit in
    memory by nix/ci/eval-cost.tsv; an evaluator each (what CI does) repeats nixpkgs' own 20 seconds every time."""
    flake = f"path:{where}#checks.x86_64-linux"
    r = subprocess.run(["nix", "eval", "--json", flake, "--apply", "builtins.attrNames"], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit("check: the flake does not evaluate:\n" + r.stderr[-1500:])
    cost = {}
    for line in read("nix/ci/eval-cost.tsv").splitlines():
        if line.startswith("checks.x86_64-linux."):
            name, _, mib = line.split("\t")
            cost[name.rsplit(".", 1)[-1]] = max(50, int(mib) - 1700) * 8 // 5     # together they take more than apart
    free = int(re.search(r"MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text())[1]) // 1024
    room = max(2000, min(9000, free // (2 * jobs)) - 1700)       # leaves half of the free memory alone
    batches, size = [[]], 0
    for name in sorted(json.loads(r.stdout), key=lambda n: -cost.get(n, 1500)):
        if batches[-1] and size + cost.get(name, 1500) > room:
            batches.append([])
            size = 0
        batches[-1].append(name)
        size += cost.get(name, 1500)

    def evaluate(names):
        want = "cs: { " + " ".join(f'"{n}" = cs."{n}".drvPath;' for n in names) + " }"
        r = subprocess.run(["nix", "eval", "--json", flake, "--apply", want], capture_output=True, text=True)
        if r.returncode == 0:
            return json.loads(r.stdout)
        if len(names) == 1:
            return {names[0]: ""}
        half = len(names) // 2
        return evaluate(names[:half]) | evaluate(names[half:])

    out = {}
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        for part in pool.map(evaluate, batches):
            out |= part
    return out


def flake_checks(base, jobs):
    if not shutil.which("nix"):
        say("NOT RUN  the comparison of the flake checks: nix is not installed")
        return 0
    start = time.time()
    kept = STATE / f"checks-{base}.json"
    before = json_file(kept)
    if not before:
        snapshot(STATE / "flake-base", base)
        before = check_derivations(STATE / "flake-base", jobs)
        kept.write_text(json.dumps(before))
        remove(STATE / "flake-base")
        say(f"      {time.time() - start:6.1f} s  origin/main's flake checks evaluated (kept for next time)")
    start = time.time()
    snapshot(STATE / "flake-now", None)
    now = check_derivations(STATE / "flake-now", jobs)
    remove(STATE / "flake-now")
    differ = sorted(n for n in now if now[n] != before.get(n) or not now[n])
    say(f"      {time.time() - start:6.1f} s  {len(differ)} of {len(now)} flake checks differ from origin/main; none was built here:")
    for n in differ:
        note = "" if now[n] else "  DOES NOT EVALUATE"
        say(f"        {n}{note}" + ("" if n in before else "  (new)"))
    if gone := sorted(set(before) - set(now)):
        say(f"        no longer there: {', '.join(gone)}")
    if differ:
        say("      build one with: nix build -L 'path:.#checks.x86_64-linux.NAME'")
    return int(any(not v for v in now.values()))


# ── what the suites open (--trace) ───────────────────────────────────────────────────────────────────────────────
def opened(trace):
    """The repository files a traced run opened. nix, cargo and git read far more than the suite depends on."""
    skip, out, known = set(), set(), tree()
    for line in open(trace, errors="replace"):
        pid = line.split(" ", 1)[0]
        m = re.match(r'\d+ +(?:openat\([^<,]*(?:<([^>]*)>)?, |open\(|(execve)\()"([^"]+)"(.*)', line)
        if not m or "= -1" in m[4]:
            continue
        if m[2]:
            (skip.add if re.search(r"/(nix|nix-instantiate|cargo|rustc|git)$", m[3]) else skip.discard)(pid)
        if pid in skip or "O_DIRECTORY" in m[4]:
            continue
        path = os.path.relpath(os.path.normpath(os.path.join(m[1] or str(ROOT), m[3])), ROOT)
        if path in known and not path.startswith("rimed/"):
            out.add(path)
    return out


def fold(files):
    """Directories a suite read whole, as one "dir/" each."""
    below = {}
    for f in tree():
        parts = f.split("/")
        for n in range(1, len(parts)):
            below.setdefault("/".join(parts[:n]) + "/", set()).add(f)
    out, left = [], set(files)
    for d in sorted(below, key=lambda d: d.count("/")):
        if len(below[d]) > 3 and below[d] <= left:
            out.append(d)
            left -= below[d]
    return sorted(out + list(left))


def trace(runner, wanted):
    if not shutil.which("strace"):
        raise SystemExit("check: --trace needs strace")
    table = {s: v for s, v in traced_reads().items() if s in runner.plan.all_suites}
    suites = [s for s, x in runner.plan.all_suites.items() if not x.only_ci and (s in wanted or not wanted)]
    runner.run_dir.mkdir(parents=True, exist_ok=True)
    runner.build_programs(suites)

    def one(path):
        files, seconds = set(), 0.0
        for n, call in enumerate(runner.plan.all_suites[path].calls):
            key = hashlib.sha1(f"{path} {call}".encode()).hexdigest()[:10]
            log, out = runner.run_dir / f"{key}.log", runner.run_dir / f"{key}.trace"
            argv = runner.command(ROOT, path, call)
            env = runner.env if runner.plan.programs[path] else {}
            seconds += run_isolated(ROOT, runner.run_dir / key, argv, env, log, 900)[1]
            # strace waits for every process, and some suites leave a daemon behind: end those when the suite ends.
            argv = ["bash", "-c", f"{shlex.join(argv)}; for p in /proc/[0-9]*; do read -r n < $p/comm; p=${{p#/proc/}}; "
                                  "[ $n = strace ] || [ $p = $$ ] || kill -9 $p; done 2>/dev/null"]
            run_isolated(ROOT, runner.run_dir / key, ["strace", "-f", "--seccomp-bpf", "-qq", "-y", "-s", "400", "-e",
                         "trace=open,openat,execve", "-o", str(out), *argv], env, log, 1800)
            if out.exists():
                files |= opened(out)
                out.unlink()
        files = {f for f in files - {path} if not suite_text(path).about(f)}
        say(f"{seconds:6.1f} s  {path}: {len(files)} file(s) its text does not show")
        # One that reads everything (it compares or copies the tree) would be chosen for every change by this.
        return path, (seconds, fold(files) if len(files) < 200 else [])

    head = [x for x in (READS.read_text().splitlines() if READS.is_file() else []) if x.startswith("#")]
    with concurrent.futures.ThreadPoolExecutor(runner.args.jobs or 4) as pool:
        for done in concurrent.futures.as_completed([pool.submit(one, s) for s in suites]):
            table |= [done.result()]
            READS.write_text("".join(f"{x}\n" for x in head + [f"{s}\t{v[0]:.1f}\t{' '.join(v[1])}".rstrip() for s, v in sorted(table.items())]))
    remove(runner.run_dir)
    return 0


def plan_too_slow(plan, args):
    """A suite that takes minutes is worth them when its own subject changed, not for every edit of a program it uses."""
    near = ("changed", "names it", "is part of it", "imports it")
    return [] if args.slow or args.all else [s for s, why in plan.suites.items() if plan.seconds.get(s, 0) > SLOW
                                             and not any(r.startswith(near) for r in why)]


def plan_leftovers(plan):
    for (wf, name), files in sorted(plan.steps.items()):
        say(f"  NOT RUN  step \"{name}\" in {wf}: only in CI, and it names {files[0]}")
    if plan.unnamed:
        shown = ", ".join(plan.unnamed[:6]) + (f" and {len(plan.unnamed) - 6} more" if len(plan.unnamed) > 6 else "")
        say(f"  NO SUITE names or opens {shown}")
    if any(f.endswith(".nix") or f.startswith(("nix/", "files/", "config/", "rimed/", "flake.")) for f in plan.files):
        say("  NOT RUN  the flake checks (built in CI; --nix names the ones your change reaches)")
    if any(f.startswith("android/") for f in plan.files):
        say("  NOT RUN  the Android build and its Gradle tests")
    if any(f.startswith("Containerfile") for f in plan.files):
        say("  NOT RUN  the image build")


Plan.leftovers, Plan.too_slow = plan_leftovers, plan_too_slow


def show(plan, args):
    say(f"syntax: {len(plan.syntax)} file(s)")
    for w, names in plan.crates.items():
        say(f"cargo test in {w}: {len(names)} crate(s)")
        for n, reason in sorted(names.items()):
            say(f"  {n}: {reason}")
    say(f"suites: {len(plan.suites)} of {len(plan.all_suites)}")
    slow = plan.too_slow(args)
    for s in sorted(set(plan.suites) - set(slow), key=lambda s: plan.seconds.get(s, 5)):
        r = plan.suites[s]
        say(f"  {s}: {r[0]}" + (f" (and {len(r) - 1} more)" if len(r) > 1 else ""))
    say("not run here:")
    for s in slow:
        say(f"  NOT RUN  {s}: takes about {plan.seconds[s] / 60:.0f} minutes: add --slow [{plan.suites[s][0]}]")
    for s, r in sorted(plan.only_ci.items()):
        say(f"  ONLY CI  {s}: {plan.all_suites[s].only_ci} [{r[0]}]")
    for note in plan.notes:
        say(f"  NOT RUN  {note}")
    plan.leftovers()


def main():
    p = argparse.ArgumentParser(usage=__doc__, add_help=False)
    p.add_argument("files", nargs="*")
    p.add_argument("--list", action="store_true")
    p.add_argument("--all", action="store_true")
    p.add_argument("--nix", action="store_true")
    p.add_argument("--jobs", type=int, default=0)
    p.add_argument("--slow", action="store_true")
    p.add_argument("--budget", type=int, default=0)
    p.add_argument("--no-base", action="store_true")
    p.add_argument("--trace", action="store_true")
    p.add_argument("-h", "--help", action="store_true")
    args = p.parse_args()
    if args.help:
        print(__doc__)
        return 0
    base = base_commit()
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    STATE.mkdir(parents=True, exist_ok=True)
    os.environ["PATH"] = tool_path()
    if shutil.which("mold"):
        # Only the compiler wrapper of nixpkgs reads this, and it makes no difference to what cargo considers up to
        # date. It links with GNU ld by default, which is most of the wait after a small edit in Rust.
        os.environ.setdefault(f"NIX_CFLAGS_LINK_{os.uname().machine}_unknown_linux_gnu", "-fuse-ld=mold")
    if args.trace:
        plan = Plan([], True)
        return trace(Runner(plan, args, base), args.files)
    files = [os.path.relpath(os.path.abspath(f), ROOT) if os.path.exists(f) else f for f in args.files] or changed_files(base)
    if not files and not args.all:
        say("check: nothing differs from origin/main")
        return 0
    plan = Plan(files, args.all)
    say(f"{len(files)} changed file(s) against {base[:9]}: {len(plan.suites)} of {len(plan.all_suites)} suites, "
        f"{sum(map(len, plan.crates.values()))} crate(s)")
    if args.list:
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)      # `--list | head`
        show(plan, args)
    code = 0 if args.list else Runner(plan, args, base).run()
    if args.nix:
        code = flake_checks(base, 2) or code
    return code


if __name__ == "__main__":
    sys.exit(main())
