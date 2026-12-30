"""Judge string mutants of one program several at a time (tests/rime-migrate/mutants.py, tests/rime-nixos-move/mutants.py).

Each mutant is the program with one text replaced, and the unit suite must fail on it. A suite that fails for another
reason reads as a killed mutant: until 2026-12-29 the bridge's mutants were written without the execute bit, one test
starts the program by name, and so all 50 "died" whatever they changed. So the unchanged program goes through the same
pool, first, last and among the mutants, and must pass every time.
"""

import os
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor


def judge(prog, mutants, argv, variable, jobs=None):
    """Print a line per mutant, in the order given, and the total. Returns the exit status: 1 when a mutant survived,
    no longer applies, or the unchanged program failed. argv runs the suite; `variable` names the program for it."""
    with open(prog, encoding="utf-8") as f:
        original = f.read()
    jobs = jobs or int(os.environ.get("RIME_MUTANT_JOBS") or os.cpu_count() or 1)

    def passes(text):
        with tempfile.NamedTemporaryFile("w", suffix="-" + os.path.basename(prog), delete=False) as m:
            m.write(text)
        os.chmod(m.name, 0o755)  # the suites start the program by name: a copy that cannot run fails every mutant
        try:
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", **{variable: m.name})
            r = subprocess.run(argv, env=env, capture_output=True, text=True, check=False)
        finally:
            os.unlink(m.name)
        return r.returncode == 0, r.stderr

    applies = [original.count(old) == 1 for _, old, _ in mutants]
    work = [original.replace(old, new) for (_, old, new), ok in zip(mutants, applies) if ok]
    every = max(1, len(work) // 3)
    order = [original]
    for i, text in enumerate(work, 1):
        order.append(text)
        if i % every == 0:
            order.append(original)
    order.append(original)
    with ThreadPoolExecutor(jobs) as pool:
        results = list(pool.map(passes, order))
    controls = [r for text, r in zip(order, results) if text == original]
    verdicts = iter([passed for text, (passed, _) in zip(order, results) if text != original])
    survived = 0
    for (name, _, _), ok in zip(mutants, applies):
        if not ok:
            print(f"STALE    {name}: the text to mutate is not in the program exactly once")
            survived += 1
        elif next(verdicts):
            print(f"SURVIVED {name}")
            survived += 1
        else:
            print(f"killed   {name}")
    failed = [err for passed, err in controls if not passed]
    for err in failed[:1]:
        print("CONTROL  the unchanged program failed the suite, so a killed mutant proves nothing:\n" + err[-2000:])
    print(f"{len(mutants) - survived}/{len(mutants)} mutants killed")
    return 1 if survived or failed else 0
