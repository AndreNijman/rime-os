"""Builds the committed session fixtures. The numbers are invented; nothing here was measured.

Run: python3 -I tools/perf-bench/tests/make_fixtures.py [DIR]
test_perf_bench.py builds them again and fails if the committed files differ.
"""

import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.dont_write_bytecode = True

import runner
from schema import CLOCK, COUNTERS, METRICS, digest

LAUNCH = {"metric": "launch_warm", "unit": "ms", "reducer": "p50", "direction": "lower"}


def spec(primary=None, **more) -> dict:
    return runner.load_spec({
        "experiment": "fixture", "scenario": "synthetic", "primary": primary or LAUNCH, "seed": 11,
        "workload": {"argv": ["true"]}, "arms": {"A": {"label": "baseline"}, "B": {"label": "candidate"}}, **more})


def config(source: str = "ac", **more) -> dict:
    return {"power": {"source": source}, "memory": {"dirty_bytes": 1}, **more}


def session(value, pairs: int = 8, primary=None, source: str = "ac", counters=None, **more) -> list[dict]:
    """A complete session. value(pair, arm) gives a run's observations, or None for a failed run."""
    path = os.path.join(os.environ.get("TMPDIR", "/tmp"), f"perf-bench-fixture-{os.getpid()}.jsonl")
    plan = spec(primary, pairs=pairs, **more)
    log = runner.SessionWriter(path, "hw-fixture", "boot-fixture", None, "synthetic")
    try:
        schedule = runner.make_schedule(pairs, plan["seed"])
        log.header(plan, plan["seed"], schedule, CLOCK)
        clock = 10**12
        for pair, order in enumerate(schedule, 1):
            for arm in order:
                setup = config(source, candidate=arm == "B")
                found = {"config_hash": digest(setup), "config": setup, "state": {}}
                log.manifest(arm, found)
                where = {"pair": pair, "arm": arm, "trial": 1, "warmup": False}
                log.attempt({**where, "config_hash": found["config_hash"]}, clock)
                values = value(pair, arm)
                metric = plan["primary"]["metric"]
                if values is not None and metric in METRICS:
                    log.write("sample", **where, metric=metric, unit=METRICS[metric][0], status="ok", source="fixture",
                              clock_id=CLOCK, values=values, t_ns=[clock + 1000 * i for i in range(1, len(values) + 1)],
                              lost=0)
                for name, (start, used, seconds) in (counters(pair, arm) if counters else {}).items():
                    end = start - used if COUNTERS[name][1] == "down" else start + used
                    log.write("counter", **where, metric=name, unit=COUNTERS[name][0], start=start, end=end,
                              t0_ns=clock, t1_ns=clock + int(seconds * 1e9))
                clock += 10**12
                failed = values is None
                log.result({**where, "config_hash": found["config_hash"]}, clock, "failed" if failed else "ok",
                           "exit status 1" if failed else None)
        log.close("complete")
        with open(path, encoding="utf-8") as f:
            events = [json.loads(line) for line in f]
    finally:
        os.unlink(path)
    events[0]["started"] = "2026-01-01T00:00:00Z"
    return events


def renumber(events: list[dict]) -> list[dict]:
    return [{**ev, "seq": i} for i, ev in enumerate(events)]


def runs(ratio: float, noise: float, base: float = 100.0, seed: int = 5):
    """value() for launches around `base` ms: B is base * ratio, each run is off by up to `noise`."""
    rng = random.Random(seed)

    def value(pair, arm):
        centre = base * (ratio if arm == "B" else 1) * (1 + rng.uniform(-noise, noise))
        return [round(centre * k, 4) for k in (0.98, 0.99, 1, 1.01, 1.02)]
    return value


BATTERY = {"primary": {"metric": "battery_energy", "unit": "uWh", "reducer": "sum", "direction": "lower"},
           "source": "battery", "battery": {"endpoint": "energy", "gauge_step": 10000}}


def drain(ratio: float, noise: float, seed: int = 5):
    rng = random.Random(seed)

    def counters(pair, arm):
        used = 3_000_000 * (ratio if arm == "B" else 1) * (1 + rng.uniform(-noise, noise))
        return {"battery_energy": (50_000_000 - pair * 100_000, round(used, -4), 1800)}
    return counters


def nothing(pair, arm):
    return []


def build() -> dict[str, tuple[list[dict], dict]]:
    """{file name: (events, what replay must say)}"""
    out = {}

    def add(name, events, verdict, reason="", test="analyse"):
        out[f"{name}.jsonl"] = (events, {"test": test, "verdict": verdict, "reason": reason})

    add("gain", session(runs(0.90, 0.01)), "improved")
    add("slowdown", session(runs(1.05, 0.01)), "regressed")
    add("noisy", session(runs(1.02, 0.25)), "inconclusive", "includes no change")
    # B is better on average and in most pairs, and that still proves nothing.
    add("noisy-gain", session(runs(0.92, 0.25)), "inconclusive", "includes no change")
    add("few-pairs", session(runs(0.5, 0.01), pairs=4), "inconclusive", "needs 5")
    usual = runs(0.90, 0.01)
    add("one-sided", session(lambda p, a: None if a == "B" and p in (2, 5, 7) else usual(p, a)), "invalid", "incomplete")
    stutter = {"metric": "service", "unit": "count", "reducer": "sum", "direction": "higher"}
    add("zero-baseline", session(lambda p, a: [0] if a == "A" else [p % 3 + 1], primary=stutter), "improved")

    events = session(runs(0.90, 0.01))
    del events[20]
    add("lost-event", events, "invalid", "lost events")
    add("truncated", session(runs(0.90, 0.01))[:-1], "invalid", "cut short")
    events = session(runs(0.90, 0.01))
    next(e for e in events if e["kind"] == "sample")["unit"] = "us"
    add("unit-mismatch", events, "invalid", "expected 'ms'")
    events = session(runs(0.90, 0.01))
    for ev in events[len(events) // 2:]:
        ev["host"] = "hw-another"
    add("mixed-hosts", events, "invalid", "mixed hosts")
    add("counter-reset", session(runs(0.90, 0.01), counters=lambda p, a: {
        "psi_io_some": (5000, -4000 if (p, a) == (3, "B") else 100, 900)}), "invalid", "reset")

    add("battery-saves", session(nothing, counters=drain(0.93, 0.005), **BATTERY), "no loss", test="battery")
    add("battery-costs", session(nothing, counters=drain(1.05, 0.005), **BATTERY), "loss", test="battery")
    add("battery-same", session(nothing, counters=drain(1.0, 0.005), **BATTERY), "unresolved", "not parity", "battery")
    return out


def write(directory: str) -> None:
    built = build()
    for name, (events, _) in built.items():
        with open(os.path.join(directory, name), "w", encoding="utf-8") as f:
            f.writelines(json.dumps(ev, separators=(",", ":")) + "\n" for ev in events)
    with open(os.path.join(directory, "expected.json"), "w", encoding="utf-8") as f:
        json.dump({name: want for name, (_, want) in built.items()}, f, indent=1, sort_keys=True)
        f.write("\n")


if __name__ == "__main__":
    write(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "fixtures"))
