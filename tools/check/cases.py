#!/usr/bin/env python3
"""What tools/check.sh must choose, and that these cases can fail.

  cases.py [CHECK.PY]     run the cases against that check.py (default: the one beside this file)
  cases.py --mutants      break one rule at a time; each time at least one case has to fail

The first group replays the times a hand-written selector in pr-validation.yml skipped the very suite a change was
about; its `changes` job tells each story. The files are real, so the cases follow the suites as they change.
"""
import concurrent.futures
import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]

# (what went wrong, or the rule, changed file, what must run: a suite, "crate:NAME", or "ci:SUITE" for named as not run here)
MISSES = [
    ("only a suite that needs a toolchain changed", "tests/test-rime-modes.sh", "tests/test-rime-modes.sh"),
    ("only the model catalogue changed", "config/ai/catalogue.toml", "tests/test-rime-ai.sh"),
    ("only the fish integration changed", "files/desktop/fish/rime-agent.fish", "ci:tests/test-shell-agent.sh"),
    ("only the multiplexer adapter changed", "files/system/libexec/rime-mux", "tests/test-mux-layouts.sh"),
    ("only a document changed", "docs/remote.md", "tests/check-doc-verbs.sh"),
    ("only the README changed", "README.md", "tests/check-doc-verbs.sh"),
    ("only a Containerfile changed", "Containerfile.core", "tests/check-containerfile-assertions.sh"),
    ("the screen reader left the Containerfile", "Containerfile.core", "tests/test-rime-a11y-stack.sh"),
    ("only a workflow changed", ".github/workflows/pr-validation.yml", "tests/check-suites-run-in-ci.sh"),
    ("the lid unit was deleted", "files/system/units/rime-lid.service", "tests/test-rime-lid.sh"),
    ("a new drop-in anywhere under files/", "files/system/new-drop-in/50-lid.conf", "tests/test-rime-lid.sh"),
    ("only the local build script changed", "build-local.sh", "tests/test-build-local-shell-ref.sh"),
    ("only the release workflow changed", ".github/workflows/release-android.yml", "tests/test-android-release.sh"),
    ("only the committed Noise vectors changed", "android/core/src/test/resources/noise-vectors.json", "crate:rime-remote-core"),
    ("only the keymap generator changed", "files/system/systemd/rime-keymap-env", "installer/test-installer-console.sh"),
]
RULES = [
    ("a crate's dependents", "rimed/rime-paths/src/lib.rs", "crate:rime-agentd"),
    ("a suite that drives a program", "rimed/rime/src/main.rs", "tests/test-rime-firmware.sh"),
    ("a program changed by a crate below it", "rimed/rime-paths/src/lib.rs", "tests/test-rime-channel.sh"),
    ("a file compiled into a crate", "config/sysprofiles/amd-zen.toml", "crate:rimed-core"),
    ("a test that reads every crate", "rimed/rime/src/storage.rs", "crate:rime-paths"),
    ("a mutant runner reads what its suite reads", "files/system/libexec/rime-gamescope-steam", "tests/mutate-gaming-discord.sh"),
    ("a directory joined in Python", "nix/modules/new-module.nix", "tests/test-rime-user-units.sh"),
    ("an imported module", "tools/perf-bench/stats.py", "tests/test-perf-bench.sh"),
    ("a suite that needs root is named, not run", "tests/test-rechunk-e2e.sh", "ci:tests/test-rechunk-e2e.sh"),
    ("a suite with the stock session bus is named, not run", "tests/test-rime-safe-graphics.sh", "ci:tests/test-rime-safe-graphics.sh"),
    ("a suite CI never runs is named, not run", "tests/test-rime-lid-live.sh", "ci:tests/test-rime-lid-live.sh"),
]
# A choice that takes everything is right every time and worth nothing.
NOT = [
    ("docs/remote.md", "tests/test-rime-pkg.sh"),
    ("docs/remote.md", "crate:rime"),
    ("build-local.sh", "tests/test-rime-lid.sh"),
    ("rimed/rime/src/storage.rs", "crate:rime-secretd"),
    ("files/desktop/fish/rime-agent.fish", "tests/test-shell-agent.sh"),
]
# name, text in check.py, its replacement
MUTANTS = [
    ("a named file is ignored", 'if path in self.text or base in self.words', "if False and base in self.words"),
    ("a walked directory is ignored", 'reason = f"walks {folder}/"', 'reason = ""'),
    ("a glob is ignored", 'if top and re.search(', "if False and re.search("),
    ("wrapped commands stay in pieces", 'return re.sub(r"\\\\\\n\\s*", " ", text)', "return text"),
    ("$NAME is not followed", "for _ in range(3):", "for _ in range(0):"),
    ("os.path.join is not read", "lambda m: values.get(m[1], m[0]), text)\n\n    def joined", "lambda m: values.get(m[1], m[0]), text)\n    return text\n\n    def joined"),
    ("a crate's source is not read", "elif names_in_rust(f, text):", "elif False:"),
    ("dependents are forgotten", "out |= more", "break"),
    ("suites do not follow the program", "if owner in rimed.built or", "if False and"),
    ("a changed suite is not enough", '"changed" if f == path else', '"" if f == path else'),
    ("the only-in-CI marker is ignored", "if marker:", "if False:"),
    ("root suites run here", 'and "plain" not in suite.places', "and False"),
    ("the stock session bus is allowed", 'elif re.search(r"dbus-run-session', 'elif re.search(r"no-such-program'),
    ("a suite's helpers are not followed", "todo.append(helper)", "pass"),
    ("everything is chosen", '        return ""\n\n\n@functools.cache\ndef suite_text', '        return "x"\n\n\n@functools.cache\ndef suite_text'),
]


def load(path):
    spec = importlib.util.spec_from_file_location("check_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.ROOT, module.HERE = ROOT, HERE
    module.READS = Path("/dev/null")        # the rules alone; what a trace adds can hide a broken rule
    module.STATE.mkdir(parents=True, exist_ok=True)
    os.environ["PATH"] = module.tool_path()
    return module


def cases(path, first_only=False):
    check, plans, failed = load(path), {}, 0

    def picks(file):
        if file not in plans:
            plan = check.Plan([file], False)
            plans[file] = {*plan.suites, *(f"ci:{s}" for s in plan.only_ci), *(f"crate:{c}" for w in plan.crates.values() for c in w)}
        return plans[file]

    for why, file, want in MISSES + RULES:
        ok = want in picks(file)
        failed += not ok
        if not (first_only and ok):
            print(f"{'ok  ' if ok else 'FAIL'}  {why}: {file} -> {want}")
        if first_only and failed:
            return failed
    for file, unwanted in NOT:
        ok = unwanted not in picks(file)
        failed += not ok
        if not (first_only and ok):
            print(f"{'ok  ' if ok else 'FAIL'}  {file} does not bring {unwanted}")
        if first_only and failed:
            return failed
    return failed


def mutant(source, d, n, change):
    name, old, new = change
    if source.count(old) != 1:
        return False, f"mutant \"{name}\": its text is in check.py {source.count(old)} times, not once"
    broken = d / f"check{n}.py"
    broken.write_text(source.replace(old, new))
    r = subprocess.run([sys.executable, "-B", __file__, str(broken)], capture_output=True, text=True)
    caught = [x for x in r.stdout.splitlines() if x.startswith("FAIL")]
    if r.returncode == 1 and caught:
        return True, f"mutant \"{name}\": caught by {caught[0][6:]}"
    return False, f"mutant \"{name}\": not caught {r.stderr[-300:]}"      # one that crashes was not caught by a case


def main():
    if sys.argv[1:] == ["--mutants"]:
        source, survived = (HERE / "check.py").read_text(), 0
        with tempfile.TemporaryDirectory() as d, concurrent.futures.ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
            for ok, line in pool.map(lambda m: mutant(source, Path(d), *m), enumerate(MUTANTS)):
                survived += not ok
                print(f"{'ok  ' if ok else 'FAIL'}  {line}")
        print(f"{len(MUTANTS) - survived} of {len(MUTANTS)} mutants caught")
        return int(bool(survived))
    failed = cases(Path(sys.argv[1]), first_only=True) if sys.argv[1:] else cases(HERE / "check.py")
    print(f"{len(MISSES + RULES + NOT) - failed} passed, {failed} failed")
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
