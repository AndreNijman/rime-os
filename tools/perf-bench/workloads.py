"""Workload adapters. Each is a generator that yields sample events without the envelope.

Run one alone with `python3 -I tools/perf-bench workload NAME key=value ...`. The runner starts
the same command in a process group of its own, so a timeout or an abort can stop all of it.
Raise Unavailable when this machine cannot run the workload: the attempt then counts as failed
with that reason, and no number is made up.

Defaults are sized for about a minute a run. docs/performance-bench.md says how to add one.
"""

from __future__ import annotations

import csv
import glob
import hashlib
import itertools
import json
import mmap
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time

from manifest import Tree
from schema import CLOCK, METRICS

HERE = os.path.dirname(os.path.abspath(__file__))
MIB = 1 << 20
now = time.monotonic_ns  # CLOCK_MONOTONIC on Linux


class Unavailable(RuntimeError):
    pass


def sample(metric: str, source: str, values, stamps, lost: int = 0, clock: str = CLOCK) -> dict:
    return {"metric": metric, "unit": METRICS[metric][0], "status": "ok", "source": source, "clock_id": clock,
            "values": values, "t_ns": stamps, "lost": lost}


def cache_dir() -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    path = os.path.join(base, "rime-perf-bench")
    os.makedirs(path, exist_ok=True)
    return path


def compiler() -> str:
    cc = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if not cc:
        raise Unavailable("no C compiler on PATH")
    return cc


# ── scheduler wake latency ──────────────────────────────────────────────────

def _wakelat() -> str:
    source = os.path.join(HERE, "wakelat.c")
    with open(source, "rb") as f:
        name = f"wakelat-{hashlib.sha256(f.read()).hexdigest()[:16]}"
    path = os.path.join(cache_dir(), name)
    if not os.path.exists(path):
        partial = f"{path}.{os.getpid()}"
        subprocess.run([compiler(), "-O2", "-Wall", "-pthread", "-o", partial, source], check=True)
        os.replace(partial, path)
    return path


def parse_cyclictest(text: str, expected: int) -> tuple[list[float], int]:
    """(latencies in us, wake-ups missing) from `cyclictest --verbose`: `thread: cycle: latency`."""
    values = [float(late) for late in re.findall(r"^\s*\d+:\s*\d+:\s*(\d+)\s*$", text, re.MULTILINE)]
    return values, max(0, expected - len(values))


def wake(seconds: float = 40, period_us: int = 1000, threads: int = 2, busy: int = -1, tool: str = "wakelat"):
    """Timer wake-ups among CPU hogs. busy=-1 means one hog per CPU this process may use.

    tool=cyclictest uses rt-tests when it is on PATH. It is not the default: after a late wake-up
    it skips the periods it missed, so under load it drops the very waits this is about.
    """
    if tool not in ("cyclictest", "wakelat"):
        raise ValueError(f"tool is {tool!r}: use wakelat or cyclictest")
    if busy < 0:
        busy = len(os.sched_getaffinity(0))
    if tool == "cyclictest":
        if not shutil.which("cyclictest"):
            raise Unavailable("cyclictest is not on PATH")
        start, loops = now(), int(seconds * 1e6 / period_us)
        # The hogs are wakelat's; its one timer thread at 100 ms is not reported.
        hogs = subprocess.Popen([_wakelat(), str(seconds + 0.5), "100000", "1", str(busy)], stdout=subprocess.DEVNULL)
        try:
            out = subprocess.run(["cyclictest", "--policy=other", "--quiet", "--verbose", f"--threads={threads}",
                                  f"--interval={period_us}", "--distance=0", f"--loops={loops}"],
                                 capture_output=True, text=True, check=True).stdout
        finally:
            hogs.kill()
            hogs.wait()
        values, lost = parse_cyclictest(out, loops * threads)
        if not values:
            raise RuntimeError("cyclictest printed no latencies")
        # cyclictest prints no time per wake-up, so all of them carry the start of the run.
        yield sample("wake_latency", "cyclictest", values, [start] * len(values), lost)
        return
    out = subprocess.run([_wakelat(), str(seconds), str(period_us), str(threads), str(busy)],
                         capture_output=True, text=True, check=True).stdout.splitlines()
    lost = int(out.pop().split()[1])
    rows = sorted(tuple(map(int, line.split())) for line in out)
    yield sample("wake_latency", "wakelat", [late / 1000 for _, late in rows], [at for at, _ in rows], lost)


# ── command launch, cold and warm ───────────────────────────────────────────

def _program_files(program: str, extra) -> list[str]:
    files = {os.path.realpath(program)}
    if shutil.which("ldd"):
        out = subprocess.run(["ldd", program], check=False, capture_output=True, text=True).stdout
        files.update(os.path.realpath(p) for p in re.findall(r"(/\S+)", out))
    for pattern in extra:
        files.update(p for p in glob.glob(os.path.expanduser(pattern), recursive=True) if os.path.isfile(p))
    return sorted(f for f in files if os.path.isfile(f))


def _evict(files) -> None:
    """Drop these files' clean pages. Pages another process has mapped stay: cold is a lower bound."""
    for path in files:
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError:
            continue
        try:
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        finally:
            os.close(fd)


def _launch_once(argv, until: str) -> tuple[int, float]:
    start = now()
    child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             stdout=subprocess.PIPE if until == "output" else subprocess.DEVNULL)
    if until == "output":
        first = os.read(child.stdout.fileno(), 1)
        took = now() - start
        child.stdout.close()
        child.terminate()
        child.wait()
        if not first:
            raise RuntimeError("the command ended without printing anything")
    else:
        code = child.wait()
        took = now() - start
        if code:
            raise RuntimeError(f"the command exited with status {code}")
    return start, took / 1e6


def launch(argv=("bash", "-c", ":"), count: int = 30, until: str = "exit", evict=(), pause_s: float = 0.2):
    """Start a command cold (its files dropped from the page cache) and warm, in turn.

    until=exit times the whole command; until=output times it to its first byte of output.
    Neither sees a window: a drawn frame needs presentation feedback, which this does not have.
    """
    if until not in ("exit", "output"):
        raise ValueError(f"until is {until!r}: use exit or output")
    program = shutil.which(argv[0])
    if not program:
        raise Unavailable(f"{os.path.basename(argv[0])} is not on PATH")
    files = _program_files(program, evict)
    argv = [program, *argv[1:]]
    timed: dict[str, list] = {"launch_cold": [], "launch_warm": []}
    for _ in range(count):
        _evict(files)
        for rows in timed.values():  # cold first; it leaves the cache warm for the second
            rows.append(_launch_once(argv, until))
            time.sleep(pause_s)
    for metric, rows in timed.items():
        yield sample(metric, f"spawn-to-{until}", [ms for _, ms in rows], [at for at, _ in rows])


# ── memory pressure inside a cgroup ─────────────────────────────────────────

def _cgroup_file(name: str):
    with open("/proc/self/cgroup", encoding="utf-8") as f:
        path = next((line.strip()[3:] for line in f if line.startswith("0::")), None)
    if path is None:
        return None
    try:
        with open(f"/sys/fs/cgroup{path}/{name}", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return None


def memory(high_mib: int = 512, steps: int = 10, touches: int = 2000, max_seconds: float = 90, seed: int = 1):
    """Grow a half-compressible working set to 1.25x memory.high in a scope of its own.

    The scope caps memory at 1.5x and swap at 0.5x of high_mib, so the rest of the machine
    keeps its memory. Swap has to have that much room, or the kernel has nowhere to put pages.
    """
    if not 32 <= high_mib <= 8192:
        raise ValueError("high_mib must be between 32 and 8192")
    if not shutil.which("systemd-run"):
        raise Unavailable("systemd-run is not on PATH")
    info = Tree().text("proc/meminfo")
    kib = dict(re.findall(r"^(\S+):\s+(\d+)", info if isinstance(info, str) else "", re.MULTILINE))
    if int(kib.get("MemAvailable", 0)) < 4 * high_mib * 1024:
        raise Unavailable(f"needs {4 * high_mib} MiB of available memory")
    if int(kib.get("SwapFree", 0)) < high_mib * 512:
        raise Unavailable(f"needs {high_mib // 2} MiB of free swap")
    params = {"high_mib": high_mib, "steps": steps, "touches": touches, "max_seconds": max_seconds, "seed": seed}
    done = subprocess.run(
        ["systemd-run", "--user", "--scope", "--quiet", "--collect", "-p", f"MemoryHigh={high_mib}M",
         "-p", f"MemoryMax={high_mib * 3 // 2}M", "-p", f"MemorySwapMax={high_mib // 2}M", "--",
         sys.executable, "-I", HERE, "workload", "memory-step", "--params", json.dumps(params)],
        check=False, stdout=subprocess.PIPE, text=True)
    if done.returncode:
        raise RuntimeError(f"the bounded step exited with status {done.returncode}")
    for line in done.stdout.splitlines():
        yield json.loads(line)


def memory_step(high_mib: int, steps: int, touches: int, max_seconds: float, seed: int):
    """The part of `memory` that runs inside the scope. Refuses to allocate if no limit is in force."""
    if _cgroup_file("memory.max") != str(high_mib * 3 // 2 * MIB):
        raise Unavailable("not inside the memory-limited scope; refusing to allocate")
    page = mmap.PAGESIZE
    rng = random.Random(seed)
    noise = rng.randbytes(MIB)
    text = (b"the quick brown fox " * (page // 20 + 1))[:page]
    # Alternate random and repeated pages, so zram or zswap sees neither the best nor the worst case.
    pattern = b"".join(noise[i:i + page] if i // page % 2 else text for i in range(0, MIB, page))
    total = high_mib * 5 // 4 * MIB
    step = total // steps // page * page
    area = mmap.mmap(-1, step * steps, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)
    deadline = now() + int(max_seconds * 1e9)
    grow, touch = [], []
    for index in range(steps):
        start = now()
        for at in range(index * step, (index + 1) * step, MIB):
            size = min(MIB, (index + 1) * step - at)
            area[at:at + size] = pattern[:size]
            if now() > deadline:
                raise RuntimeError(f"still at step {index + 1} of {steps} after {max_seconds} s")
        grow.append((start, (now() - start) / 1e6))
        for _ in range(touches):
            at = rng.randrange((index + 1) * step // page) * page
            start = now()
            area[at] = 1
            touch.append((start, (now() - start) / 1000))
        if now() > deadline:
            raise RuntimeError(f"still at step {index + 1} of {steps} after {max_seconds} s")
    yield sample("mem_step_time", "cgroup-step", [v for _, v in grow], [t for t, _ in grow])
    yield sample("mem_touch_latency", "cgroup-step", [v for _, v in touch], [t for t, _ in touch])


# ── fsync during writeback ──────────────────────────────────────────────────

def _filesystem(path: str) -> str:
    path, best = os.path.realpath(path), ("", "unknown")
    with open("/proc/self/mounts", encoding="utf-8") as f:
        for line in f:
            _dev, where, kind = line.split()[:3]
            if (path == where or path.startswith(where.rstrip("/") + "/")) and len(where) >= len(best[0]):
                best = (where, kind)
    return best[1]


def fsync(dir: str = "", seconds: float = 40, budget_mib: int = 4096, file_mib: int = 256, interval_ms: float = 20):
    """Append 4 KiB and fsync at a steady pace while another thread streams writes to disk.

    The writer reuses one file and spreads budget_mib evenly over the run, so space and wear are
    both bounded. writeback_throughput falls below budget_mib / seconds when the disk cannot keep up.
    Only fsyncs that started while it was writing are kept.
    """
    where = os.path.expanduser(dir) if dir else cache_dir()
    if not os.path.isdir(where):
        raise Unavailable("the target directory does not exist")
    kind = _filesystem(where)
    if kind in ("tmpfs", "ramfs", "overlay"):
        raise Unavailable(f"fsync on {kind} does not reach a disk")
    file_mib = min(file_mib, budget_mib)
    if shutil.disk_usage(where).free < 4 * file_mib * MIB:
        raise Unavailable(f"needs {4 * file_mib} MiB of free space")
    written, failed, stop = [0], [], threading.Event()
    span = [now(), None]

    def stream(path: str) -> None:
        try:
            block = os.urandom(4 * MIB)
            with open(path, "wb", buffering=0) as f:
                while written[0] + len(block) <= budget_mib * MIB:
                    due = span[0] + int(written[0] / (budget_mib * MIB) * seconds * 1e9)
                    if stop.wait(max(0, due - now()) / 1e9):
                        break
                    if f.tell() + len(block) > file_mib * MIB:
                        f.seek(0)
                    written[0] += f.write(block)
                os.fsync(f.fileno())  # the time to finish belongs to the throughput
        except OSError as exc:
            failed.append(exc)
        finally:
            span[1] = now()

    with tempfile.TemporaryDirectory(prefix="perf-bench-", dir=where) as scratch:
        rows = []
        writer = threading.Thread(target=stream, args=(os.path.join(scratch, "stream"),))
        end = now() + int(seconds * 1e9)
        with open(os.path.join(scratch, "log"), "wb", buffering=0) as log:
            writer.start()
            try:
                due = now()
                while now() < end and writer.is_alive():
                    start = now()
                    log.write(os.urandom(4096))
                    os.fsync(log.fileno())
                    rows.append((start, (now() - start) / 1e6))
                    due = max(due + int(interval_ms * 1e6), now())
                    time.sleep((due - now()) / 1e9 if due > now() else 0)
            finally:
                stop.set()
                writer.join()
    if failed:
        raise RuntimeError(f"background writer failed: {failed[0].strerror}")
    source = f"fsync-4k-{kind}"
    yield sample("fsync_latency", source, [ms for _, ms in rows], [at for at, _ in rows])
    yield sample("writeback_throughput", source, [written[0] / MIB / ((span[1] - span[0]) / 1e9)], [span[0]])


# ── nothing at all, for battery and residency runs ──────────────────────────

def idle(seconds: float = 60):
    """Do nothing for a fixed time. What is measured is the counters the runner reads around it."""
    start = now()
    time.sleep(seconds)
    yield sample("service", "idle-period", [1], [start])


# ── fixed compile job ───────────────────────────────────────────────────────

def compile_source(unit: int, functions: int) -> str:
    """The same C text every time, on every machine: arithmetic, loops, branches and structs."""
    rng = random.Random(f"perf-bench compile {unit}")
    out = ["#include <stdint.h>", "struct s { uint64_t a, b; double d; uint32_t v[16]; };"]
    for i in range(functions):
        a, b, c = (rng.randrange(3, 1 << 30) | 1 for _ in range(3))
        call = f"s->a ^= f{i - 1}(s, n / 2);" if i else ""
        out.append(f"uint64_t f{i}(struct s *s, uint32_t n) {{\n"
                   f"  uint64_t h = {a}u;\n"
                   f"  for (uint32_t i = 0; i < n; i++) {{\n"
                   f"    h = (h ^ s->v[(i * {b}u) & 15]) * {c}u;\n"
                   f"    if (h % {rng.randrange(3, 17)} == 0) s->d += (double)h / {b}.0; else s->b += h >> {rng.randrange(1, 31)};\n"
                   f"    switch (h & 7) {{ case 0: s->v[i & 15] += {a}u; break; case 3: h += s->a; break;"
                   f" case 5: s->v[(i + 3) & 15] ^= (uint32_t)h; break; default: h ^= h >> 7; }}\n"
                   f"  }}\n  {call}\n  return h;\n}}")
    return "\n".join(out) + "\n"


def compile_job(units: int = 96, functions: int = 100, jobs: int = 4):
    """Compile a generated set of C files with `jobs` compilers at once; one wall time per run."""
    cc = compiler()
    version = subprocess.run([cc, "-dumpfullversion", "-dumpversion"], check=False, capture_output=True, text=True).stdout.split()
    env = {**os.environ, "CCACHE_DISABLE": "1", "LC_ALL": "C"}
    with tempfile.TemporaryDirectory(prefix="perf-bench-", dir=cache_dir()) as scratch:
        for unit in range(units):
            with open(os.path.join(scratch, f"{unit}.c"), "w", encoding="utf-8") as f:
                f.write(compile_source(unit, functions))
        waiting, running, start = list(range(units)), [], now()
        try:
            while waiting or running:
                while waiting and len(running) < jobs:
                    unit = waiting.pop(0)
                    running.append(subprocess.Popen([cc, "-O2", "-c", "-o", f"{unit}.o", f"{unit}.c"], cwd=scratch, env=env))
                pid, status = os.wait()
                done = next((p for p in running if p.pid == pid), None)
                if done is None:
                    continue
                done.returncode = os.waitstatus_to_exitcode(status)
                running.remove(done)
                if done.returncode:
                    raise RuntimeError(f"{os.path.basename(cc)} exited with status {done.returncode}")
        finally:
            for p in running:
                p.kill()
                p.wait()
        took = (now() - start) / 1e9
    yield sample("compile_wall", f"{os.path.basename(cc)}-{version[0] if version else 'unknown'}-j{jobs}", [took], [start])


# ── MangoHud frame-time log ─────────────────────────────────────────────────

def read_mangohud(path: str) -> tuple[list[float], list[int]]:
    """(frame times in ms, elapsed ns) from a MangoHud CSV.

    Handles the plain and the `log_versioning` header. Old releases wrote frame times in
    microseconds; the unit is settled by comparing with the log's own fps column. A log taken
    with a log_interval holds samples, not every frame, and is refused: frame times that do
    not add up to the elapsed time cannot give percentiles.
    """
    with open(path, encoding="utf-8", errors="replace", newline="") as f:
        rows = list(csv.reader(f))
    top = next((i for i, row in enumerate(rows) if "fps" in row and "frametime" in row), None)
    if top is None:
        raise ValueError("no fps,frametime header: not a MangoHud frame log")
    header = rows[top]
    if "elapsed" not in header:
        raise ValueError("no elapsed column: cannot tell whether every frame was logged")
    column = {name: header.index(name) for name in ("fps", "frametime", "elapsed")}
    body = [row for row in rows[top + 1:] if row]
    if body and len(body[-1]) != len(header):
        body.pop()  # the game was killed in the middle of a line
    try:
        frames = [tuple(float(row[column[n]]) for n in ("fps", "frametime", "elapsed")) for row in body]
    except (ValueError, IndexError):
        raise ValueError("a row is not numeric") from None
    if len(frames) < 2:
        raise ValueError("fewer than two frames")
    if any(ms <= 0 for _, ms, _ in frames):
        raise ValueError("a frame time is zero or negative")
    products = [rate * ms for rate, ms, _ in frames if rate > 0]
    product = statistics.median(products) if products else 0
    if 900 <= product <= 1100:
        scale = 1.0
    elif 900_000 <= product <= 1_100_000:
        scale = 1000.0
    else:
        raise ValueError("fps and frametime disagree: the frame-time unit is neither ms nor us")
    values = [ms / scale for _, ms, _ in frames]
    stamps = [int(at) for _, _, at in frames]
    if any(b < a for a, b in itertools.pairwise(stamps)):
        raise ValueError("elapsed goes backwards: two logs in one file?")
    span = (stamps[-1] - stamps[0]) / 1e6
    covered = sum(values[1:]) / span if span else 0
    if not 0.95 <= covered <= 1.05:
        raise ValueError(f"frame times cover {covered:.0%} of the elapsed time: log every frame (log_interval=0)")
    return values, stamps


def mangohud_sample(path: str) -> dict:
    values, stamps = read_mangohud(path)
    return sample("frame_time", "mangohud", values, stamps, clock="mangohud-elapsed")


def mangohud(csv: str):
    """Read a finished MangoHud log. To compare games, use `session-from-mangohud`."""
    yield mangohud_sample(csv)


WORKLOADS = {"wake": wake, "launch": launch, "memory": memory, "fsync": fsync, "compile": compile_job,
             "idle": idle, "mangohud": mangohud}
INTERNAL = {"memory-step": memory_step}
