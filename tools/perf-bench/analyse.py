"""Turn session files into per-run summaries, a signed paired change and a verdict.

The unit of evidence is the pair. A run's observations are reduced to one number first, and
whole pairs are resampled, so a million frames from five runs still count as five.

Signs: a positive change is always an improvement, whichever way the metric points.
"""

from __future__ import annotations

import math
import statistics

import stats
from manifest import config_diff
from schema import COUNTERS, METRICS, Session

RESAMPLES = 10000
MIN_PAIRS = 5
MAX_ONE_SIDED = 0.2
SERVICE_TOLERANCE = 0.01


def run_values(sessions: list[Session], metric: str) -> dict[tuple, list[float]]:
    """{(session, pair, arm): observations} over the measured trials. A run with a failed trial is absent."""
    out: dict[tuple, list[float]] = {}
    for s in sessions:
        bad = {(k[1], k[2]) for k in s.attempts if not k[0] and s.results.get(k, {}).get("status") != "ok"}
        for ev in s.counters if metric in COUNTERS else s.samples:
            run = (ev["pair"], ev["arm"])
            if ev["metric"] != metric or ev.get("warmup") or run in bad:
                continue
            if metric in COUNTERS:
                values = [abs(ev["end"] - ev["start"])]
            elif ev["status"] == "ok":
                values = ev.get("values") or [ev["value"]]
            else:
                continue
            out.setdefault((s.name, *run), []).extend(values)
    return out


def durations(sessions: list[Session]) -> dict[tuple, float]:
    """Seconds between the battery readings of each run."""
    out: dict[tuple, float] = {}
    for s in sessions:
        for ev in s.counters:
            if ev["metric"] == "battery_energy" and not ev.get("warmup"):
                key = (s.name, ev["pair"], ev["arm"])
                out[key] = out.get(key, 0) + (ev["t1_ns"] - ev["t0_ns"]) / 1e9
    return out


def session_problems(sessions: list[Session]) -> list[str]:
    """Everything that makes the evidence unusable, over one or several sessions of one experiment."""
    problems = [f"{s.name}: {p}" for s in sessions for p in s.problems]
    if len({s.name for s in sessions}) != len(sessions):
        problems.append("the same session was given twice")
    if len({s.header.get("spec_hash") for s in sessions}) > 1:
        problems.append("the sessions ran different experiment specs")
    hosts = {s.header.get("host") for s in sessions if s.header}
    if len(hosts) > 1:
        problems.append(f"mixed hosts: {', '.join(sorted(map(str, hosts)))}")
    for arm in "AB":
        found = {h for s in sessions for h in s.manifests[arm]}
        if len(found) > 1:
            problems.append(f"arm {arm} ran under {len(found)} different configurations")
        used = {a.get("config_hash") for s in sessions for k, a in s.attempts.items() if k[2] == arm}
        if used - found - {None}:
            problems.append(f"arm {arm} has runs whose configuration was not recorded")
    for metric in sorted({ev["metric"] for s in sessions for ev in s.samples}):
        for what in ("clock_id", "source"):
            seen = {ev.get(what) for s in sessions for ev in s.samples
                    if ev["metric"] == metric and ev["status"] == "ok" and (what == "source" or "values" in ev)}
            text = f"{metric}: mixed {what}: {', '.join(sorted(map(str, seen)))}"
            if len(seen) > 1 and not any(text in p for p in problems):
                problems.append(text)
    return problems


def pair_up(sessions, values: dict[tuple, list[float]], reducer: str):
    """(rows, notes). One row per scheduled pair, holding A and B, or None and why."""
    rows, notes = [], []
    for s in sessions:
        for number, order in enumerate(s.header.get("schedule", []), 1):
            row = {"session": s.name, "pair": number, "order": order, "A": None, "B": None}
            for arm in "AB":
                try:
                    row[arm] = stats.reduce_run(values.get((s.name, number, arm), []), reducer)
                except stats.TooFew as exc:
                    notes.append(f"{s.name} pair {number} arm {arm}: {exc}")
            rows.append(row)
    return rows, notes


def signed_change(a: float, b: float, better: str) -> float:
    return a - b if better == "lower" else b - a


def compare(rows, better: str, near_zero: float) -> dict:
    """Signed changes for the complete pairs: percent of A, or absolute when an A is zero or near it."""
    full = [r for r in rows if r["A"] is not None and r["B"] is not None]
    relative = bool(full) and all(r["A"] > near_zero for r in full)
    for r in full:
        r["change"] = signed_change(r["A"], r["B"], better)
        r["change_percent"] = 100 * r["change"] / r["A"] if r["A"] > near_zero else None
    return {"full": full, "relative": relative,
            "changes": [r["change_percent"] if relative else r["change"] for r in full]}


def decide(problems, rows, full, changes, ci, min_effect, failures) -> tuple[str, str]:
    if problems:
        return "invalid", problems[0]
    if not full:
        return "invalid", "no pair has a usable A and B"
    lone = len(rows) - len(full)
    if lone > MAX_ONE_SIDED * len(rows):
        return "invalid", f"{lone} of {len(rows)} pairs are incomplete"
    if len(full) < MIN_PAIRS:
        return "inconclusive", f"{len(full)} complete pairs; an interval needs {MIN_PAIRS}"
    low, high = ci
    if high < 0:
        return "regressed", "the whole interval is on the worse side"
    if low <= 0:
        return "inconclusive", "the interval includes no change"
    if statistics.fmean(changes) < min_effect:
        return "inconclusive", "better, but by less than the smallest effect the spec calls worthwhile"
    if failures["B"] > failures["A"]:
        return "inconclusive", f"B failed {failures['B']} times and A {failures['A']}: the failed runs are missing from the gain"
    return "improved", "the whole interval is on the better side"


def analyse(sessions: list[Session], seed: int | None = None, resamples: int = RESAMPLES) -> dict:
    problems = session_problems(sessions)
    primary = next((s.spec.get("primary") for s in sessions if s.header), None) or {}
    metric, reducer = primary.get("metric"), primary.get("reducer")
    if metric not in {**METRICS, **COUNTERS} or reducer not in stats.REDUCERS:
        problems.append("no usable primary metric in the session header")
        return {"verdict": "invalid", "reason": problems[0], "problems": problems, "pairs": []}
    better = primary["direction"]
    seed = seed if seed is not None else sessions[0].header.get("seed", 0)
    rows, notes = pair_up(sessions, run_values(sessions, metric), reducer)
    result = compare(rows, better, primary.get("near_zero", 0))
    full, changes = result["full"], result["changes"]
    ci = stats.interval(changes, seed, resamples) if len(full) >= MIN_PAIRS else None
    failures = {arm: sum(s.failures(arm) for s in sessions) for arm in "AB"}
    verdict, reason = decide(problems, rows, full, changes, ci, primary.get("min_effect", 0), failures)
    configs = {arm: next((c for s in sessions for c in s.manifests[arm].values()), None) for arm in "AB"}
    by_order = {o: statistics.fmean(c for c, r in zip(changes, full) if r["order"] == o)
                for o in ("AB", "BA") if any(r["order"] == o for r in full)}
    return {
        "verdict": verdict, "reason": reason, "problems": problems, "notes": notes,
        "experiment": sessions[0].spec.get("experiment"), "scenario": sessions[0].spec.get("scenario"),
        "host": sessions[0].header.get("host"), "sessions": [s.name for s in sessions],
        "primary": primary, "positive_is": "improvement",
        "change": {"basis": "percent of A" if result["relative"] else f"absolute, {primary['unit']}",
                   "mean": statistics.fmean(changes) if changes else None,
                   "median": statistics.median(changes) if changes else None,
                   "interval95": list(ci) if ci else None, "mean_by_order": by_order},
        "medians": {arm: statistics.median(r[arm] for r in full) if full else None for arm in "AB"},
        "pairs": rows, "complete_pairs": len(full), "incomplete_pairs": len(rows) - len(full),
        "attempts": {arm: sum(1 for s in sessions for k in s.attempts if k[2] == arm) for arm in "AB"},
        "failures": failures,
        "failure_reasons": sorted({f"arm {k[2]}: {r.get('reason')}" for s in sessions
                                   for k, r in s.results.items() if r["status"] != "ok"}),
        "configuration_changes": config_diff(configs["A"], configs["B"])
        if configs["A"] is not None and configs["B"] is not None else None,
        "secondary": secondary(sessions, metric),
        "method": {"seed": seed, "resamples": resamples, "quantiles": stats.QUANTILE_CONVENTION,
                   "interval": "paired bootstrap of the mean change, expanded percentile"},
    }


def secondary(sessions, primary_metric: str) -> list[dict]:
    """Every other metric, as medians over runs. No interval and no verdict: nobody predeclared them."""
    out = []
    names = {ev["metric"] for s in sessions for ev in (*s.samples, *s.counters)} - {primary_metric}
    for metric in sorted(names):
        reducer = "sum" if metric in COUNTERS else METRICS[metric][2]
        rows, _ = pair_up(sessions, run_values(sessions, metric), reducer)
        medians = {arm: statistics.median(found) if (found := [r[arm] for r in rows if r[arm] is not None]) else None
                   for arm in "AB"}
        out.append({"metric": metric, "reducer": reducer, "unit": (COUNTERS.get(metric) or METRICS[metric])[0], **medians})
    return out


def battery_check(sessions: list[Session], seed: int | None = None, resamples: int = RESAMPLES) -> dict:
    """One-sided non-inferiority with a zero margin: is B shown to use no more than A?

    `loss` is B - A in energy at equal duration, or A - B in runtime. Its 95% upper bound, with
    the gauge's worst-case error added, must be at most zero. Anything else is not a pass.
    """
    problems = session_problems(sessions)
    plan = next((s.spec.get("battery") for s in sessions if s.header), None) or {}
    endpoint, step = plan.get("endpoint"), plan.get("gauge_step")
    if endpoint not in ("energy", "runtime"):
        problems.append("the spec did not declare battery.endpoint as energy or runtime")
    if not isinstance(step, (int, float)) or isinstance(step, bool) or not step > 0:
        problems.append("the spec did not declare battery.gauge_step (uWh for energy, s for runtime)")
    for arm in "AB":
        sources = {(c.get("power") or {}).get("source") for s in sessions for c in s.manifests[arm].values()}
        if sources != {"battery"}:
            problems.append(f"arm {arm} is not recorded as running on battery")
    if problems:
        return {"verdict": "invalid", "reason": problems[0], "problems": problems, "pairs": []}

    metric = "battery_energy" if endpoint == "energy" else "battery_runtime"
    rows, notes = pair_up(sessions, run_values(sessions, metric), "sum")
    full = [r for r in rows if r["A"] is not None and r["B"] is not None]
    times = durations(sessions)
    service = {k: math.fsum(v) for k, v in run_values(sessions, "service").items()}
    for r in full:
        a, b = ((r["session"], r["pair"], arm) for arm in "AB")
        if endpoint == "energy" and abs(times[a] - times[b]) > SERVICE_TOLERANCE * times[a]:
            problems.append(f"pair {r['pair']}: {times[a]:.0f} s against {times[b]:.0f} s is not equal duration")
        if (a in service) != (b in service) or (
                a in service and abs(service[a] - service[b]) > SERVICE_TOLERANCE * service[a]):
            problems.append(f"pair {r['pair']}: the arms did not deliver the same service")
        r["loss"] = r["B"] - r["A"] if endpoint == "energy" else r["A"] - r["B"]
    losses = [r["loss"] for r in full]
    seed = seed if seed is not None else sessions[0].header.get("seed", 0)
    # Each energy run is a difference of two readings and each pair of two runs, so a pair can be
    # off by two gauge steps at worst. Runtime is one reading per run.
    gauge = 2 * step
    out = {"endpoint": endpoint, "unit": "uWh" if endpoint == "energy" else "s", "pairs": rows, "notes": notes,
           "problems": problems, "gauge_error": gauge, "margin": 0, "service_recorded": bool(service),
           "mean_loss": statistics.fmean(losses) if losses else None, "upper95": None, "lower95": None,
           "method": {"seed": seed, "resamples": resamples, "interval": "one-sided paired bootstrap, expanded percentile"}}
    if not losses or len(rows) - len(full) > MAX_ONE_SIDED * len(rows):
        problems.append(f"{len(rows) - len(full)} of {len(rows)} pairs are incomplete")
    if problems:
        return {"verdict": "invalid", "reason": problems[0], **out}
    if len(losses) < MIN_PAIRS:
        return {"verdict": "unresolved", "reason": f"{len(losses)} complete pairs; a bound needs {MIN_PAIRS}", **out}
    low, high = stats.one_sided_bounds(losses, seed, resamples)
    out |= {"lower95": low - gauge, "upper95": high + gauge}
    if out["upper95"] <= 0:
        return {"verdict": "no loss", "reason": "the upper bound on the loss is at most zero", **out}
    if out["lower95"] > 0:
        return {"verdict": "loss", "reason": "the lower bound on the loss is above zero", **out}
    return {"verdict": "unresolved", "reason": "the bound does not rule out a loss; this is not parity", **out}


def _n(value) -> str:
    return "-" if value is None else f"{value:.4g}" if abs(value) < 1e6 else f"{value:.0f}"


def render(r: dict) -> str:
    """The report a person reads. `--json` holds all of it."""
    lines = [f"verdict: {r['verdict']} ({r['reason']})"]
    lines += [f"  problem: {p}" for p in r["problems"]]
    if "primary" not in r:
        return "\n".join(lines)
    p, c = r["primary"], r["change"]
    lines += [f"{r['experiment']} | {r['scenario']} | host {r['host']}",
              f"primary: {p['metric']} {p['reducer']} in {p['unit']}, {p['direction']} is better",
              f"median A {_n(r['medians']['A'])}, B {_n(r['medians']['B'])}; mean change {_n(c['mean'])} ({c['basis']}), "
              + (f"95% interval {_n(c['interval95'][0])} to {_n(c['interval95'][1])}" if c["interval95"] else "no interval")
              + "; positive is better",
              (f"pairs: {r['complete_pairs']} complete, {r['incomplete_pairs']} incomplete; attempts A "
              f"{r['attempts']['A']} B {r['attempts']['B']}; failures A {r['failures']['A']} B {r['failures']['B']}"),
              "", "| pair | order | A | B | change | change % |", "|---:|---|---:|---:|---:|---:|"]
    lines += [f"| {x['pair']} | {x['order']} | {_n(x['A'])} | {_n(x['B'])} | {_n(x.get('change'))} | "
              f"{_n(x.get('change_percent'))} |" for x in r["pairs"]]
    lines += [f"note: {n}" for n in r["notes"]] + [f"failed: {f}" for f in r["failure_reasons"]]
    if r["configuration_changes"] is None:
        lines.append("configuration: not recorded")
    else:
        lines += [f"configuration: {k}: {a} -> {b}" for k, (a, b) in r["configuration_changes"].items()]
        if not r["configuration_changes"]:
            lines.append("configuration: A and B are identical as far as the manifest sees")
    lines += [f"also: {s['metric']} {s['reducer']}: A {_n(s['A'])}, B {_n(s['B'])} {s['unit']} (not tested)"
              for s in r["secondary"]]
    lines.append(f"seed {r['method']['seed']}, {r['method']['resamples']} resamples, {r['method']['quantiles']} quantiles")
    return "\n".join(lines)


def render_battery(r: dict) -> str:
    lines = [f"battery: {r['verdict']} ({r['reason']})"] + [f"  problem: {p}" for p in r["problems"]]
    if r.get("mean_loss") is not None:
        lines.append(f"mean loss {_n(r['mean_loss'])} {r['unit']} a pair; 95% bounds {_n(r['lower95'])} and "
                     f"{_n(r['upper95'])}, gauge error {_n(r['gauge_error'])} included; passes only at or below 0")
        if not r["service_recorded"]:
            lines.append("note: no service metric was recorded, so equal service is the operator's claim")
    return "\n".join(lines)
