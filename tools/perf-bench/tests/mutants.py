"""Mutation check: each mutant breaks one promise of the analyser, and the tests must notice.

Run: python3 -I tools/perf-bench/tests/mutants.py   (exit 1 when a mutant survives or no longer applies)
"""

import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.dirname(HERE)

MUTANTS = [
    ("a gain is reported for a loss", "analyse.py",
     'return a - b if better == "lower" else b - a', 'return b - a if better == "lower" else a - b'),
    ("a regression is called inconclusive", "analyse.py",
     "    if high < 0:\n", "    if False:\n"),
    ("noise is called an improvement", "analyse.py",
     "    if low <= 0:\n", "    if statistics.fmean(changes) <= 0:\n"),
    ("problems in the file are ignored", "analyse.py",
     '    if problems:\n        return "invalid", problems[0]\n', ""),
    ("incomplete pairs do not matter", "analyse.py",
     "    if lone > MAX_ONE_SIDED * len(rows):\n", "    if False:\n"),
    ("a candidate that crashes more can win", "analyse.py",
     '    if failures["B"] > failures["A"]:\n', "    if False:\n"),
    ("a zero baseline is divided by", "analyse.py",
     'relative = bool(full) and all(r["A"] > near_zero for r in full)',
     'relative = bool(full) and any(r["A"] > near_zero for r in full)'),
    ("hosts are mixed between sessions", "analyse.py",
     "    if len(hosts) > 1:\n", "    if False:\n"),
    ("the battery test accepts no significant difference", "analyse.py",
     '    if out["upper95"] <= 0:\n', '    if out["lower95"] <= 0:\n'),
    ("the gauge error is left out", "analyse.py",
     "    gauge = 2 * step\n", "    gauge = 0\n"),
    ("the interval is as narrow as a plain percentile one", "stats.py",
     "    tail = expanded_tail((1 - level) / 2, len(pairs))\n", "    tail = (1 - level) / 2\n"),
    ("p99 is given for any run", "stats.py",
     "    return 1 if q < 0.9 else", "    return 1 if q < 2 else"),
    ("the slowest 1% is the slowest 10%", "stats.py",
     "    k = math.ceil(round(len(values) * share, 9))\n", "    k = math.ceil(round(len(values) * share * 10, 9))\n"),
    ("a counter reset is a small number", "schema.py",
     '        return ev["end"] < ev["start"]\n', "        return False\n"),
    ("lost events go unnoticed", "schema.py",
     "            if seq > expected:\n", "            if False:\n"),
    ("units are not compared", "schema.py",
     '    if ev.get("unit") != METRICS[metric][0]:\n', "    if False:\n"),
    ("mixed clocks are accepted", "schema.py",
     '    for what in ("clock_id", "source"):\n', '    for what in ("source",):\n'),
    ("missing settings read as zero", "manifest.py",
     '            return unavailable("not present")\n        except PermissionError:',
     '            return "0"\n        except PermissionError:'),
    ("a wrapped energy counter is a small number", "runner.py",
     "total += end - start if end >= start else end - start + span", "total += abs(end - start)"),
    ("a second energy wrap goes unnoticed", "runner.py",
     "        if seconds * MAX_PACKAGE_W * 1e6 >= span:\n", "        if False:\n"),
    ("a package is counted twice", "manifest.py",
     'if not zone.startswith("intel-rapl:") or', "if"),
    ("a lost charger does not stop the session", "runner.py",
     "            if not fit:\n", "            if False:\n"),
]


def judge(mutant) -> tuple[bool, str]:
    name, file, old, new = mutant
    with tempfile.TemporaryDirectory(prefix="perf-bench-mutant-") as folder:
        copy = os.path.join(folder, "perf-bench")
        shutil.copytree(TOOL, copy, ignore=shutil.ignore_patterns("__pycache__"))
        path = os.path.join(copy, file)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        if text.count(old) != 1:
            return False, f"STALE    {name}: the text to mutate is not in {file} exactly once"
        with open(path, "w", encoding="utf-8") as f:
            f.write(text.replace(old, new))
        done = subprocess.run([sys.executable, "-I", os.path.join(copy, "tests", "test_perf_bench.py"), "-f"],
                              capture_output=True, text=True, check=False)
    # A mutant that does not even load proves nothing: the tests have to run and fail.
    caught = done.returncode != 0 and "Ran " in done.stderr
    first = next((line for line in done.stderr.splitlines() if line.startswith(("FAIL:", "ERROR:"))), "no test failed")
    return caught, f"{'caught  ' if caught else 'SURVIVED'} {name}  [{first}]"


def main() -> int:
    with ThreadPoolExecutor(4) as pool:
        verdicts = []
        for caught, line in pool.map(judge, MUTANTS):
            verdicts.append(caught)
            print(line, flush=True)
    print(f"mutants: {sum(verdicts)} of {len(MUTANTS)} caught")
    return 0 if all(verdicts) else 1


if __name__ == "__main__":
    sys.exit(main())
