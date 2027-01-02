"""Paired A/B runner: writes one session file per invocation. Reads the machine, never tunes it.

What changes between the arms is the spec's business (`setup`, `teardown`, `env`, `params`).
The runner decides only the order, and stops when the machine stops being fit to measure on.
"""

from __future__ import annotations

import json
import os
import random
import secrets
import signal
import subprocess
import sys
import time

import manifest as mf
import stats
from schema import ARMS, CLOCK, COUNTERS, METRICS, SCHEMA, digest, sample_errors

HERE = os.path.dirname(os.path.abspath(__file__))
KILL_GRACE_S = 5
# More than any desktop processor draws: how long a run may be before its energy counter could wrap twice.
MAX_PACKAGE_W = 500
POLL_S = 1.0

DEFAULTS = {"hypothesis": "", "pairs": 10, "trials": 1, "warmups": 1, "settle_s": 5, "timeout_s": 300, "seed": None}
# A guard set to null is off. Reading failures count as unfit, so a guard cannot silently do nothing.
GUARDS = {"power": "ac", "min_available_mib": 4096, "max_memory_full_avg10": 5.0}
REQUIRED = ("experiment", "scenario", "primary", "workload", "arms")


class SpecError(ValueError):
    pass


class Abort(RuntimeError):
    """The session cannot go on. What was measured so far stays in the file, marked aborted."""


def _argv(value) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(v, str) for v in value)


def check_primary(primary) -> None:
    if not isinstance(primary, dict):
        raise SpecError("primary must be an object")
    metric, reducer = primary.get("metric"), primary.get("reducer")
    if metric not in METRICS and metric not in COUNTERS:
        raise SpecError(f"primary metric {metric!r} is not in schema.METRICS or schema.COUNTERS")
    if reducer not in stats.REDUCERS:
        raise SpecError(f"primary reducer {reducer!r}: use one of {', '.join(stats.REDUCERS)}")
    if metric in COUNTERS:
        if reducer != "sum":
            raise SpecError(f"{metric} is a counter: its reducer is sum, the total over the run")
        unit, better = COUNTERS[metric][0], "lower"
    else:
        unit, better, _ = METRICS[metric]
    if reducer in stats.FRAME_REDUCERS:
        if metric != "frame_time":
            raise SpecError(f"{reducer} needs frame_time, not {metric}")
        _, unit, better = stats.FRAME_REDUCERS[reducer]
    if primary.get("unit") != unit or primary.get("direction") != better:
        raise SpecError(f"{metric} {reducer} is in {unit} and {better} is better; "
                        f"the spec says {primary.get('unit')!r} and {primary.get('direction')!r}")
    for key in ("min_effect", "near_zero"):
        value = primary.get(key, 0)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
            raise SpecError(f"primary {key} must be zero or more")


def load_spec(raw: dict) -> dict:
    """The spec with defaults filled in, or SpecError. Unknown keys are errors: a typo is not a default."""
    if not isinstance(raw, dict):
        raise SpecError("the spec must be an object")
    missing = [k for k in REQUIRED if k not in raw]
    unknown = sorted(raw.keys() - {*REQUIRED, *DEFAULTS, "guards", "battery"})
    if missing or unknown:
        raise SpecError(f"missing keys: {missing}; unknown keys: {unknown}")
    guards = raw.get("guards", {})
    if not isinstance(guards, dict) or guards.keys() - GUARDS.keys():
        raise SpecError(f"guards may set {', '.join(GUARDS)}")
    spec = {**DEFAULTS, **raw, "guards": {**GUARDS, **guards}}
    check_primary(spec["primary"])
    if spec["guards"]["power"] not in ("ac", "battery", None):
        raise SpecError("guards.power must be ac, battery or null")
    for key, low in (("pairs", 1), ("trials", 1), ("warmups", 0)):
        if not isinstance(spec[key], int) or isinstance(spec[key], bool) or spec[key] < low:
            raise SpecError(f"{key} must be a whole number of at least {low}")
    for key in ("settle_s", "timeout_s"):
        if not isinstance(spec[key], (int, float)) or isinstance(spec[key], bool) or spec[key] < 0:
            raise SpecError(f"{key} must be zero or more")
    work = spec["workload"]
    if not isinstance(work, dict) or bool(work.get("name")) == bool(work.get("argv")):
        raise SpecError("workload needs a name (a built-in adapter) or an argv (your own), not both")
    if work.get("argv") and not _argv(work["argv"]):
        raise SpecError("workload.argv must be a list of strings")
    if not isinstance(spec["arms"], dict) or set(spec["arms"]) != set(ARMS):
        raise SpecError("arms must be exactly A and B")
    for name, arm in spec["arms"].items():
        if not isinstance(arm, dict) or arm.keys() - {"label", "setup", "teardown", "env", "params"}:
            raise SpecError(f"arm {name} may set label, setup, teardown, env and params")
        for step in ("setup", "teardown"):
            if arm.get(step) and not _argv(arm[step]):
                raise SpecError(f"arm {name}: {step} must be a list of strings")
        if arm.get("setup") and not arm.get("teardown"):
            raise SpecError(f"arm {name} has a setup and no teardown: the next run would inherit it")
    return spec


def make_schedule(pairs: int, seed: int) -> list[str]:
    """One order per pair. Every two pairs hold one AB and one BA, in random order."""
    rng = random.Random(seed)
    orders: list[str] = []
    while len(orders) < pairs:
        block = ["AB", "BA"]
        rng.shuffle(block)
        orders += block
    return orders[:pairs]


class Guard:
    """Is the machine still fit to measure on? `check` returns why not, or None."""

    def __init__(self, limits: dict, tree: mf.Tree):
        self.limits, self.tree = limits, tree

    def check(self) -> str | None:
        want = self.limits["power"]
        if want:
            source = mf.power_source(self.tree)
            fit = source in ("ac", "mains-only") if want == "ac" else source == "battery"
            if not fit:
                return f"power source is {source}, the spec wants {want}"
        least = self.limits["min_available_mib"]
        if least is not None:
            text = self.tree.text("proc/meminfo")
            words = text.split() if isinstance(text, str) else []
            if "MemAvailable:" not in words:
                return "cannot read MemAvailable"
            free = int(words[words.index("MemAvailable:") + 1]) // 1024
            if free < least:
                return f"memory: {free} MiB available, the spec wants {least}"
        most = self.limits["max_memory_full_avg10"]
        if most is not None:
            full = mf.pressure(self.tree, "memory").get("full")
            if full is None:
                return "cannot read memory pressure"
            if full["avg10"] > most:
                return f"memory pressure: full avg10 is {full['avg10']}%, the spec allows {most}%"
        return None


class SessionWriter:
    """Appends events with the envelope and the event number. Never overwrites a session."""

    def __init__(self, path: str, host: str, boot: str, revision: str | None, scenario: str):
        self.file = open(path, "x", encoding="utf-8")
        self.envelope = {"host": host, "boot": boot, "revision": revision, "scenario": scenario}
        self.seq = self.attempts = self.failures = 0
        self.seen: set = set()

    def write(self, kind: str, **fields) -> None:
        event = {"schema": SCHEMA, "seq": self.seq, "kind": kind, **self.envelope, **fields}
        self.file.write(json.dumps(event, separators=(",", ":"), allow_nan=False) + "\n")
        self.file.flush()
        self.seq += 1

    def header(self, spec: dict, seed: int, schedule: list[str], clock: str) -> None:
        self.write("session", spec=_without_home(spec), spec_hash=digest(spec), seed=seed, schedule=schedule,
                   clock_id=clock, started=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))

    def manifest(self, arm: str, found: dict) -> None:
        if (arm, found["config_hash"]) not in self.seen:
            self.seen.add((arm, found["config_hash"]))
            self.write("manifest", arm=arm, config_hash=found["config_hash"], config=found["config"],
                       state=found["state"])

    def attempt(self, where: dict, t_ns: int) -> None:
        self.attempts += 1
        self.write("attempt", **where, t_ns=t_ns)

    def result(self, where: dict, t_ns: int, status: str, reason: str | None = None) -> None:
        self.failures += status != "ok"
        self.write("result", **where, t_ns=t_ns, status=status, reason=reason)

    def close(self, status: str, reason: str | None = None) -> None:
        self.write("end", status=status, reason=reason, attempts=self.attempts, failures=self.failures)
        self.file.close()


def _without_home(value):
    home = os.path.expanduser("~")
    if isinstance(value, str):
        return value.replace(home, "~") if len(home) > 1 else value
    if isinstance(value, list):
        return [_without_home(v) for v in value]
    if isinstance(value, dict):
        return {k: _without_home(v) for k, v in value.items()}
    return value


def read_counters(tree: mf.Tree, battery: bool) -> dict:
    found = {}
    for resource, kinds in (("cpu", ("some",)), ("io", ("some",)), ("memory", ("some", "full"))):
        rows = mf.pressure(tree, resource)
        for kind in kinds:
            if kind in rows:
                found[f"psi_{resource}_{kind}"] = int(rows[kind]["total"])
    if battery:
        energy = mf.battery_energy_uwh(tree)
        if not mf.is_unavailable(energy):
            found["battery_energy"] = energy
    return found


def package_energy_used(before: dict, after: dict, seconds: float) -> int | None:
    """uJ used by all packages between two readings, or None when that cannot be known.

    The counter starts again at zero after its range, a few minutes of full load on some processors. One
    wrap is undone. A run long enough for a second one at MAX_PACKAGE_W is not measured.
    """
    if not before or before.keys() != after.keys():
        return None
    total = 0
    for zone, (start, span) in before.items():
        if seconds * MAX_PACKAGE_W * 1e6 >= span:
            return None
        end = after[zone][0]
        total += end - start if end >= start else end - start + span
    return total


class Runner:
    def __init__(self, spec: dict, out_dir: str, host: str | None = None, revision: str | None = None,
                 tree: mf.Tree | None = None, collect=None, say=lambda text: None):
        self.spec, self.out = spec, out_dir
        self.host, self.revision, self.say = host, revision, say
        self.tree = tree or mf.Tree()
        self.collect = collect or (lambda: mf.collect(host=host))
        self.guard = Guard(spec["guards"], self.tree)
        self.seed = spec["seed"] if spec["seed"] is not None else secrets.randbelow(2**31)
        self.schedule = make_schedule(spec["pairs"], self.seed)

    def run(self) -> str:
        """Run the session and return its path. An aborted session is also written, then raised."""
        os.makedirs(self.out, exist_ok=True)
        path = os.path.join(self.out, "session.jsonl")
        first = self.collect()
        self.log = SessionWriter(path, first["host"], first["state"]["boot"], self.revision, self.spec["scenario"])
        self.log.header(self.spec, self.seed, self.schedule, CLOCK)
        try:
            for pair, order in enumerate(self.schedule, 1):
                for arm in order:
                    self.say(f"pair {pair}/{len(self.schedule)} arm {arm}")
                    self._arm(pair, arm)
        except BaseException as exc:
            reason = str(exc) if isinstance(exc, Abort) else f"stopped by {type(exc).__name__}"
            self.log.close("aborted", reason)
            raise
        self.log.close("complete")
        return path

    def _pause(self, seconds: float) -> None:
        """Wait, but notice at once when the machine stops being fit."""
        end = time.monotonic() + seconds
        while True:
            reason = self.guard.check()
            if reason:
                raise Abort(reason)
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(POLL_S, left))

    def _arm(self, pair: int, arm: str) -> None:
        plan = self.spec["arms"][arm]
        reason = self.guard.check()
        if reason:
            raise Abort(reason)
        try:
            if plan.get("setup"):
                status, why = self._child(plan["setup"], arm, None, self.spec["timeout_s"])
                if status != "ok":
                    raise Abort(f"arm {arm} setup: {why}")
            self._pause(self.spec["settle_s"])
            found = self.collect()
            self.log.manifest(arm, found)
            for trial in range(1, self.spec["warmups"] + 1):
                self._trial(pair, arm, trial, True, found["config_hash"])
            for trial in range(1, self.spec["trials"] + 1):
                self._trial(pair, arm, trial, False, found["config_hash"])
        finally:
            if plan.get("teardown"):
                status, why = self._child(plan["teardown"], arm, None, self.spec["timeout_s"], guarded=False)
                if status != "ok":
                    # The other arm would be measured under this arm's settings.
                    raise Abort(f"arm {arm} teardown: {why}")

    def _command(self, arm: str) -> list[str]:
        work = self.spec["workload"]
        if work.get("argv"):
            return work["argv"]
        params = {**work.get("params", {}), **self.spec["arms"][arm].get("params", {})}
        return [sys.executable, "-I", HERE, "workload", work["name"], "--params", json.dumps(params)]

    def _trial(self, pair: int, arm: str, trial: int, warmup: bool, config_hash: str) -> None:
        where = {"pair": pair, "arm": arm, "trial": trial, "warmup": warmup, "config_hash": config_hash}
        output = os.path.join(self.out, "adapter-output")
        battery = mf.power_source(self.tree) == "battery"
        before, opened, package = read_counters(self.tree, battery), time.monotonic(), mf.package_energy(self.tree)
        t0 = time.monotonic_ns()
        self.log.attempt(where, t0)
        try:
            status, reason = self._child(self._command(arm), arm, output, self.spec["timeout_s"])
        except BaseException as exc:
            self.log.result(where, time.monotonic_ns(), "aborted", str(exc) or type(exc).__name__)
            raise
        t1 = time.monotonic_ns()
        last = mf.package_energy(self.tree)
        used = package_energy_used(package, last, time.monotonic() - opened)
        after = read_counters(self.tree, battery)
        if used is not None:
            before["package_energy"], after["package_energy"] = 0, used
        events = []
        if status == "ok":
            events, reason = self._samples(output)
            status = "failed" if reason else "ok"
        os.unlink(output)
        counter = self.spec["primary"]["metric"]
        if status == "ok" and counter in COUNTERS and not (counter in before and counter in after):
            status, reason = "failed", f"{counter} is not readable on this machine"
        at = {k: v for k, v in where.items() if k != "config_hash"}
        for event in events:
            self.log.write("sample", **{**event, **at})
        for name in sorted(before.keys() & after.keys()):
            self.log.write("counter", **at, metric=name, unit=COUNTERS[name][0], start=before[name],
                           end=after[name], t0_ns=t0, t1_ns=t1)
        self.log.result(where, t1, status, reason)
        if status != "ok":
            self.say(f"  {status}: {reason}")

    def _samples(self, path: str) -> tuple[list[dict], str | None]:
        """The adapter's events, and why the attempt failed if it did."""
        events = []
        with open(path, encoding="utf-8", errors="replace") as f:
            for number, line in enumerate(f, 1):
                try:
                    event = json.loads(line)
                except ValueError:
                    return [], f"adapter line {number} is not JSON"
                errors = sample_errors(event) if isinstance(event, dict) else ["not an object"]
                if errors:
                    return [], f"adapter line {number}: {'; '.join(errors)}"
                events.append(event)
        metric = self.spec["primary"]["metric"]
        mine = [e for e in events if e["metric"] == metric]
        if any(e["status"] == "unavailable" for e in mine):
            return events, next(e["reason"] for e in mine if e["status"] == "unavailable")
        if not mine and metric in METRICS:
            return events, f"the adapter reported no {metric}"
        return events, None

    def _child(self, argv, arm: str, output: str | None, timeout: float, guarded: bool = True):
        """(status, reason). Runs argv in its own process group, and leaves nothing of it behind."""
        env = {**os.environ, **self.spec["arms"][arm].get("env", {}), "PERF_BENCH_ARM": arm}
        with open(output or os.devnull, "wb") as out, open(os.path.join(self.out, "stderr.log"), "ab") as err:
            try:
                child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env,
                                         start_new_session=True)
            except OSError as exc:
                return "failed", f"cannot start: {exc.strerror}"
            end = time.monotonic() + timeout
            try:
                while True:
                    try:
                        code = child.wait(min(POLL_S, max(0.01, end - time.monotonic())))
                        break
                    except subprocess.TimeoutExpired:
                        pass
                    if time.monotonic() >= end:
                        return "timeout", f"still running after {timeout:g} s"
                    reason = self.guard.check() if guarded else None
                    if reason:
                        raise Abort(reason)
            finally:
                _stop_group(child)
        if code == 75:  # EX_TEMPFAIL: the adapter says this machine cannot run it
            return "failed", "unavailable here; see stderr.log"
        return ("ok", None) if code == 0 else ("failed", f"exit status {code}; see stderr.log")


def _stop_group(child: subprocess.Popen) -> None:
    """TERM, a grace period for clean-up, then KILL for whatever is left of the group."""
    if child.poll() is None:
        os.killpg(child.pid, signal.SIGTERM)
        try:
            child.wait(KILL_GRACE_S)
        except subprocess.TimeoutExpired:
            pass
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    child.wait()
