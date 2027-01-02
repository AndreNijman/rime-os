"""Event schema: what one line of a session file may say, and what makes a session unusable.

A session is JSON Lines. Every line carries `schema`, `kind` and `seq`; `seq` starts at 0 and
rises by one, so a lost or repeated line is visible. Kinds, in the order they appear:

  session   the experiment spec, seed, schedule, host label and clock
  manifest  a configuration (see manifest.py) the first time an arm runs under it
  attempt   a trial is about to start (warmups too)
  sample    observations of one metric: either `value`, or `values` with matching `t_ns`
  counter   two readings of a cumulative counter around a trial
  result    how that attempt ended: ok, failed, timeout or aborted
  end       attempts and failures counted, and whether the session finished

A value that could not be read is null with a status and a reason. It is never zero.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math

SCHEMA = 1
CLOCK = "CLOCK_MONOTONIC"
ARMS = ("A", "B")
KINDS = ("session", "manifest", "attempt", "sample", "counter", "result", "end")
STATUSES = ("ok", "unavailable")
RESULTS = ("ok", "failed", "timeout", "aborted")
# A run whose tool dropped more than this share of its observations is not a run.
MAX_LOST_SHARE = 0.01

# metric: (unit, which way is better, how a run is summarised when nothing else is declared)
METRICS = {
    "wake_latency": ("us", "lower", "p99"),
    "launch_cold": ("ms", "lower", "p50"),
    "launch_warm": ("ms", "lower", "p50"),
    "mem_step_time": ("ms", "lower", "p50"),
    "mem_touch_latency": ("us", "lower", "p99"),
    "fsync_latency": ("ms", "lower", "p95"),
    "writeback_throughput": ("MiB/s", "higher", "p50"),
    "compile_wall": ("s", "lower", "p50"),
    "frame_time": ("ms", "lower", "p99"),
    "event_to_present": ("ms", "lower", "p95"),
    "service": ("count", "higher", "sum"),
    "battery_runtime": ("s", "higher", "p50"),
}

# cumulative counters: (unit, which way the raw reading moves)
COUNTERS = {
    "battery_energy": ("uWh", "down"),
    "package_energy": ("uJ", "up"),
    "psi_cpu_some": ("us", "up"),
    "psi_io_some": ("us", "up"),
    "psi_memory_some": ("us", "up"),
    "psi_memory_full": ("us", "up"),
}


def digest(obj) -> str:
    """sha256 of the canonical JSON form: key order and whitespace do not matter."""
    text = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _where_errors(ev) -> list[str]:
    errs = []
    if ev.get("arm") not in ARMS:
        errs.append(f"arm is {ev.get('arm')!r}, not A or B")
    for key in ("pair", "trial"):
        if not isinstance(ev.get(key), int) or isinstance(ev.get(key), bool) or ev[key] < 1:
            errs.append(f"{key} must be a whole number from 1")
    if not isinstance(ev.get("host"), str) or not ev["host"]:
        errs.append("host label missing")
    return errs


def sample_errors(ev) -> list[str]:
    """What is wrong with a sample's own fields. Adapters are held to this as well as files."""
    metric = ev.get("metric")
    if metric not in METRICS:
        return [f"unknown metric {metric!r}"]
    errs = []
    if ev.get("unit") != METRICS[metric][0]:
        errs.append(f"{metric}: unit {ev.get('unit')!r}, expected {METRICS[metric][0]!r}")
    if not isinstance(ev.get("source"), str) or not ev["source"]:
        errs.append(f"{metric}: no source")
    status = ev.get("status")
    if status not in STATUSES:
        return errs + [f"{metric}: status {status!r}"]
    if status == "unavailable":
        if ev.get("value") is not None or ev.get("values"):
            errs.append(f"{metric}: unavailable but carries a value")
        if not ev.get("reason"):
            errs.append(f"{metric}: unavailable without a reason")
        return errs
    lost = ev.get("lost", 0)
    if not isinstance(lost, int) or isinstance(lost, bool) or lost < 0:
        errs.append(f"{metric}: lost must be a count")
    if "values" not in ev:
        if not _number(ev.get("value")):
            errs.append(f"{metric}: value is not a finite number")
        elif ev["value"] < 0:
            errs.append(f"{metric}: negative value")
        return errs
    values, stamps = ev["values"], ev.get("t_ns")
    if not isinstance(values, list) or not values or not all(_number(v) for v in values):
        errs.append(f"{metric}: values must be a non-empty list of finite numbers")
    elif min(values) < 0:
        errs.append(f"{metric}: negative value")
    if not ev.get("clock_id"):
        errs.append(f"{metric}: timestamps without a clock_id")
    if not isinstance(stamps, list) or not all(_number(t) for t in stamps):
        errs.append(f"{metric}: no timestamps")
    elif isinstance(values, list) and len(stamps) != len(values):
        errs.append(f"{metric}: {len(values)} values but {len(stamps)} timestamps")
    elif any(b < a for a, b in itertools.pairwise(stamps)):
        errs.append(f"{metric}: timestamps go backwards")
    return errs


def event_errors(ev) -> list[str]:
    if not isinstance(ev, dict):
        return ["not an object"]
    if ev.get("schema") != SCHEMA:
        return [f"schema {ev.get('schema')!r}, this tool reads {SCHEMA}"]
    kind = ev.get("kind")
    if kind not in KINDS:
        return [f"unknown kind {kind!r}"]
    if kind == "sample":
        return _where_errors(ev) + sample_errors(ev)
    if kind == "counter":
        errs = _where_errors(ev)
        if ev.get("metric") not in COUNTERS:
            return errs + [f"unknown counter {ev.get('metric')!r}"]
        if ev.get("unit") != COUNTERS[ev["metric"]][0]:
            errs.append(f"{ev['metric']}: unit {ev.get('unit')!r}, expected {COUNTERS[ev['metric']][0]!r}")
        if not all(_number(ev.get(k)) for k in ("start", "end", "t0_ns", "t1_ns")):
            errs.append(f"{ev['metric']}: readings are not numbers")
        elif ev["t1_ns"] <= ev["t0_ns"]:
            errs.append(f"{ev['metric']}: no time between readings")
        return errs
    if kind in ("attempt", "result"):
        errs = _where_errors(ev)
        if not isinstance(ev.get("warmup"), bool):
            errs.append("warmup must be true or false")
        if not _number(ev.get("t_ns")):
            errs.append("no timestamp")
        if kind == "result" and ev.get("status") not in RESULTS:
            errs.append(f"result status {ev.get('status')!r}")
        return errs
    if kind == "session" and not (isinstance(ev.get("spec"), dict) and isinstance(ev.get("schedule"), list)):
        return ["session without a spec and a schedule"]
    if kind == "manifest" and (ev.get("arm") not in ARMS or not ev.get("config_hash")):
        return ["manifest without an arm and a config_hash"]
    return []


def counter_reset(ev) -> bool:
    """True when a cumulative counter moved the wrong way: a reset, or a battery being charged."""
    if COUNTERS[ev["metric"]][1] == "up":
        return ev["end"] < ev["start"]
    return ev["end"] > ev["start"]


class Session:
    """One session file, plus everything that is wrong with it in `problems`."""

    def __init__(self, name: str):
        self.name = name
        self.header: dict = {}
        self.manifests: dict[str, dict[str, dict]] = {"A": {}, "B": {}}  # arm -> hash -> config
        self.attempts: dict[tuple, dict] = {}  # (warmup, pair, arm, trial) -> attempt event
        self.results: dict[tuple, dict] = {}
        self.samples: list[dict] = []
        self.counters: list[dict] = []
        self.end: dict | None = None
        self.problems: list[str] = []

    @property
    def spec(self) -> dict:
        return self.header.get("spec", {})

    def failures(self, arm: str | None = None) -> int:
        return sum(1 for k in self.attempts if (arm is None or k[2] == arm)
                   and self.results.get(k, {}).get("status") != "ok")


def _key(ev) -> tuple:
    return (ev["warmup"], ev["pair"], ev["arm"], ev["trial"])


def read_session(lines, name: str = "session") -> Session:
    s = Session(name)
    bad = s.problems.append
    expected = 0
    hosts = set()
    for number, line in enumerate(lines, 1):
        try:
            ev = json.loads(line)
        except ValueError:
            bad(f"line {number} is not JSON (truncated?)")
            continue
        errs = event_errors(ev)
        if errs:
            bad(f"line {number}: {'; '.join(errs)}")
        if not isinstance(ev, dict):
            continue
        seq = ev.get("seq")
        if not isinstance(seq, int) or isinstance(seq, bool):
            bad(f"line {number}: no event number")
        elif seq < expected:
            bad(f"duplicate event {seq}")
            continue
        else:
            if seq > expected:
                bad(f"lost events: {expected} to {seq - 1}")
            expected = seq + 1
        if errs:
            continue
        if "host" in ev:
            hosts.add(ev["host"])
        kind = ev["kind"]
        if kind == "session":
            if s.header:
                bad("two session headers")
            else:
                s.header = ev
        elif kind == "manifest":
            s.manifests[ev["arm"]][ev["config_hash"]] = ev.get("config") or {}
        elif kind in ("attempt", "result"):
            seen = s.attempts if kind == "attempt" else s.results
            if _key(ev) in seen:
                bad(f"duplicate {kind}: pair {ev['pair']} arm {ev['arm']} trial {ev['trial']}")
            elif kind == "result" and _key(ev) not in s.attempts:
                bad(f"result without an attempt: pair {ev['pair']} arm {ev['arm']} trial {ev['trial']}")
            else:
                seen[_key(ev)] = ev
        elif kind == "sample":
            s.samples.append(ev)
        elif kind == "counter":
            s.counters.append(ev)
        else:
            s.end = ev
    if not s.header:
        bad("no session header")
    if len(hosts) > 1:
        bad(f"mixed hosts in one session: {', '.join(sorted(hosts))}")
    if s.end is None:
        bad("no end event: the session was cut short")
    else:
        if s.end.get("status") != "complete":
            bad(f"session aborted: {s.end.get('reason') or 'no reason recorded'}")
        if s.end.get("attempts") != len(s.attempts) or s.end.get("failures") != s.failures():
            bad(f"the end event counts {s.end.get('attempts')} attempts and {s.end.get('failures')} failures, "
                f"the file holds {len(s.attempts)} and {s.failures()}")
    _check_streams(s)
    return s


def _check_streams(s: Session) -> None:
    for what in ("clock_id", "source"):
        seen: dict[str, set] = {}
        for ev in s.samples:
            if ev["status"] == "ok" and (what == "source" or "values" in ev):
                seen.setdefault(ev["metric"], set()).add(ev.get(what))
        for metric, found in sorted(seen.items()):
            if len(found) > 1:
                s.problems.append(f"{metric}: mixed {what}: {', '.join(sorted(map(str, found)))}")
    for ev in s.samples:
        label = f"{ev['metric']} pair {ev['pair']} arm {ev['arm']} trial {ev['trial']}"
        lost, kept = ev.get("lost", 0), len(ev.get("values", [0]))
        if lost > MAX_LOST_SHARE * (lost + kept):
            s.problems.append(f"{label}: {lost} of {lost + kept} observations lost")
        key = (bool(ev.get("warmup")), ev["pair"], ev["arm"], ev["trial"])
        start, stop = s.attempts.get(key), s.results.get(key)
        if start is None:
            s.problems.append(f"{label}: sample without an attempt")
        elif (stop and ev.get("t_ns") and ev.get("clock_id") == s.header.get("clock_id")
              and (ev["t_ns"][0] < start["t_ns"] or ev["t_ns"][-1] > stop["t_ns"])):
            s.problems.append(f"{label}: timestamps outside the trial (another clock?)")
    for ev in s.counters:
        if counter_reset(ev):
            s.problems.append(f"{ev['metric']} pair {ev['pair']} arm {ev['arm']}: counter went from "
                              f"{ev['start']} to {ev['end']} (reset, or the battery charged)")


def load_session(path) -> Session:
    with open(path, encoding="utf-8") as f:
        return read_session(f, str(path).rsplit("/", 1)[-1])
