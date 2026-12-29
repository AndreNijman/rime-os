"""Paired performance measurements for Rime OS. See docs/performance-bench.md.

  python3 -I tools/perf-bench manifest                          describe this machine
  python3 -I tools/perf-bench workload fsync seconds=20         run one workload alone
  python3 -I tools/perf-bench run spec.json --out DIR           run a paired A/B session
  python3 -I tools/perf-bench analyse DIR/session.jsonl         verdict on a session
  python3 -I tools/perf-bench battery DIR/session.jsonl         does B cost battery?
  python3 -I tools/perf-bench mangohud game.csv                 summarise a frame-time log
  python3 -I tools/perf-bench session-from-mangohud spec.json plan.json --out DIR
  python3 -I tools/perf-bench replay                            check the committed fixtures
"""

import sys

sys.dont_write_bytecode = True

import argparse
import json
import os
import signal

import analyse
import manifest
import runner
import stats
import workloads
from schema import METRICS, load_session

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tests", "fixtures")


def read_json(path: str):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def cmd_manifest(args) -> int:
    print(json.dumps(manifest.collect(host=args.host), indent=1))
    return 0


def cmd_workload(args) -> int:
    params = json.loads(args.params) if args.params else {}
    for word in args.param:
        key, sep, value = word.partition("=")
        if not sep:
            raise ValueError(f"{word!r} is not key=value")
        try:
            params[key] = json.loads(value)
        except ValueError:
            params[key] = value
    adapter = {**workloads.WORKLOADS, **workloads.INTERNAL}.get(args.name)
    if adapter is None:
        raise ValueError(f"no workload {args.name!r}: {', '.join(workloads.WORKLOADS)}")
    for event in adapter(**params):
        print(json.dumps(event, separators=(",", ":")), flush=True)
        reducer = METRICS[event["metric"]][2]
        try:
            text = f"{stats.reduce_run(event['values'], reducer):.4g} {event['unit']}"
        except stats.TooFew as exc:
            text = f"not given: {exc}"
        if args.name not in workloads.INTERNAL:
            print(f"{event['metric']} {reducer}: {text} (n={len(event['values'])}, {event['source']})", file=sys.stderr)
    return 0


def cmd_run(args) -> int:
    spec = runner.load_spec(read_json(args.spec))
    work = runner.Runner(spec, args.out, host=args.host, revision=args.revision,
                         say=lambda text: print(text, file=sys.stderr, flush=True))
    if args.dry_run:
        print(f"seed {work.seed}: {' '.join(work.schedule)}")
        print(f"guard now: {work.guard.check() or 'fit to measure'}")
        return 0
    try:
        path = work.run()
    except runner.Abort as exc:
        print(f"aborted: {exc}", file=sys.stderr)
        return 3
    print(path)
    return 0


def cmd_session_from_mangohud(args) -> int:
    """plan.json: {"host": ..., "schedule": ["AB", "BA"], "runs": [{"pair", "arm", "csv", "manifest"?}]}"""
    spec, plan = runner.load_spec(read_json(args.spec)), read_json(args.plan)
    if spec["primary"]["metric"] != "frame_time":
        raise ValueError("the spec's primary metric is not frame_time")
    base = os.path.dirname(os.path.abspath(args.plan))
    os.makedirs(args.out, exist_ok=True)
    path = os.path.join(args.out, "session.jsonl")
    log = runner.SessionWriter(path, plan["host"], "boot-unknown", plan.get("revision"), spec["scenario"])
    log.header(spec, spec["seed"] or 0, plan["schedule"], "mangohud-elapsed")
    for run in plan["runs"]:
        where = {"pair": run["pair"], "arm": run["arm"], "trial": 1, "warmup": False, "config_hash": None}
        if run.get("manifest"):
            found = read_json(os.path.join(base, run["manifest"]))
            if found["host"] != plan["host"]:
                raise ValueError(f"{run['manifest']} is from host {found['host']}, the plan says {plan['host']}")
            log.manifest(run["arm"], found)
            where["config_hash"] = found["config_hash"]
        try:
            event, why = workloads.mangohud_sample(os.path.join(base, run["csv"])), None
        except (OSError, ValueError) as exc:
            event, why = None, exc.strerror if isinstance(exc, OSError) else str(exc)
        log.attempt(where, event["t_ns"][0] if event else 0)
        if event:
            log.write("sample", **event, **{k: v for k, v in where.items() if k != "config_hash"})
        log.result(where, event["t_ns"][-1] if event else 0, "failed" if why else "ok", why)
    log.close("complete")
    print(path)
    return 0


def cmd_analyse(args) -> int:
    r = analyse.analyse([load_session(p) for p in args.session], args.seed, args.resamples)
    print(json.dumps(r, indent=1) if args.json else analyse.render(r))
    return 1 if r["verdict"] in args.fail_on.split(",") else 0


def cmd_battery(args) -> int:
    r = analyse.battery_check([load_session(p) for p in args.session], args.seed, args.resamples)
    print(json.dumps(r, indent=1) if args.json else analyse.render_battery(r))
    return 0 if r["verdict"] == "no loss" else 1


def cmd_mangohud(args) -> int:
    print(json.dumps(stats.frame_summary(workloads.read_mangohud(args.csv)[0]), indent=1))
    return 0


def cmd_replay(args) -> int:
    wrong = 0
    for name, want in sorted(read_json(os.path.join(args.dir, "expected.json")).items()):
        check = analyse.battery_check if want["test"] == "battery" else analyse.analyse
        r = check([load_session(os.path.join(args.dir, name))])
        ok = r["verdict"] == want["verdict"] and want.get("reason", "") in r["reason"]
        wrong += not ok
        print(f"{'PASS' if ok else 'FAIL'}: {name}: {r['verdict']} ({r['reason']})"
              + ("" if ok else f"; expected {want['verdict']} ({want.get('reason', 'any reason')})"))
    return 1 if wrong else 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="perf-bench", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def command(name, func, *positional):
        p = sub.add_parser(name)
        p.set_defaults(func=func)
        for arg in positional:
            p.add_argument(arg)
        return p

    command("manifest", cmd_manifest).add_argument("--host", help="label to use instead of a hash of the model")
    p = command("workload", cmd_workload, "name")
    p.add_argument("param", nargs="*", help="key=value, the value as JSON or text")
    p.add_argument("--params", help="all parameters as one JSON object")
    p = command("run", cmd_run, "spec")
    p.add_argument("--out", required=True)
    p.add_argument("--host")
    p.add_argument("--revision", help="commit under test, recorded with every event")
    p.add_argument("--dry-run", action="store_true", help="print the order and the guards' answer, run nothing")
    command("session-from-mangohud", cmd_session_from_mangohud, "spec", "plan").add_argument("--out", required=True)
    for name, func in (("analyse", cmd_analyse), ("battery", cmd_battery)):
        p = command(name, func)
        p.add_argument("session", nargs="+")
        p.add_argument("--seed", type=int)
        p.add_argument("--resamples", type=int, default=analyse.RESAMPLES)
        p.add_argument("--json", action="store_true")
        if name == "analyse":
            p.add_argument("--fail-on", default="", help="exit 1 on these verdicts, e.g. regressed,invalid")
    command("mangohud", cmd_mangohud, "csv")
    command("replay", cmd_replay).add_argument("--dir", default=FIXTURES)
    args = parser.parse_args()
    # Turn TERM into an exception, so temporary files go and the session is closed as aborted.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        return args.func(args)
    except workloads.Unavailable as exc:
        print(f"unavailable: {exc}", file=sys.stderr)
        return 75
    except (runner.SpecError, ValueError, TypeError, OSError, RuntimeError) as exc:
        print(f"perf-bench: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
