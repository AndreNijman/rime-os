#!/usr/bin/env bash
# android-cache.yml seeds, from main, the Gradle cache the Android job of pr-validation.yml restores. If the two name a
# different key or path, or the job gains a Gradle task the seed does not build, every pull request is slow again and
# nothing is red. This compares them, and proves on edited copies that it can fail.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 2
PR=.github/workflows/pr-validation.yml
SEED=.github/workflows/android-cache.yml
W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT

compare() { # <pr workflow> <seed workflow>
    python3 -I - "$1" "$2" <<'PY'
import re, sys

pr, seed = (re.sub(r"(?m)^\s*#.*\n", "", open(p, encoding="utf-8").read()) for p in sys.argv[1:3])
android = re.search(r"(?ms)^  android:\n(.*?)(?=^  [\w-]+:\n|\Z)", pr)
if not android:
    sys.exit("no android job in the pull request workflow")
android = android[1]
key = r"(?m)^\s*key: (gradle-\S.*)$"
path = r"(?m)^\s*path: \|\n((?:\s+~/\S+\n)+)"
tasks = lambda text: set(re.findall(r"(?<=\s)(:[a-z]\w*:\w+)", text))
paths = lambda text: {tuple(p.split()) for p in re.findall(path, text)}
bad = []
if len(re.findall(key, android)) != 1 or re.findall(key, android) != re.findall(key, seed):
    bad.append(f"keys differ: {re.findall(key, android)} and {re.findall(key, seed)}")
if len(paths(android)) != 1 or paths(android) != paths(seed):
    bad.append(f"paths differ: {paths(android)} and {paths(seed)}")
if not tasks(android) or tasks(android) - tasks(seed):
    bad.append(f"the seed does not build {sorted(tasks(android) - tasks(seed)) or 'anything: no tasks found'}")
if "if: github.ref == 'refs/heads/main'" not in seed or "pull_request" in seed:
    bad.append("the seed can run for something other than main")
if bad:
    sys.exit("\n".join(bad))
PY
}

pass=0; fail=0
if out="$(compare "$PR" "$SEED" 2>&1)"; then pass=1; echo "PASS  the seed and the Android job agree"
else fail=1; printf 'FAIL  %s\n' "$out"; fi
refused() { # <name> <sed script> <file to edit>
    local a="$PR" b="$SEED"
    sed -E "$2" "$3" >"$W/edited.yml"
    if cmp -s "$3" "$W/edited.yml"; then echo "FAIL  $1: the edit changed nothing"; fail=$((fail + 1)); return; fi
    if [ "$3" = "$PR" ]; then a="$W/edited.yml"; else b="$W/edited.yml"; fi
    if compare "$a" "$b" >/dev/null 2>&1; then echo "FAIL  not noticed: $1"; fail=$((fail + 1))
    else echo "PASS  noticed: $1"; pass=$((pass + 1)); fi
}
refused "another key" 's/key: gradle-/key: gradle2-/' "$SEED"
refused "another path" 's|~/.gradle/wrapper|~/.gradle/wrap|' "$SEED"
refused "a task the seed does not build" 's/:app:testDebugUnitTest/:app:testOtherUnitTest/' "$PR"
refused "a seed that runs on other branches" "/refs.heads.main/d" "$SEED"
echo "android-cache-seed: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
