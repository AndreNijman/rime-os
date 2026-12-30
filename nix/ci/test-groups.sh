#!/usr/bin/env bash
# test-groups.sh: the warm groups of nix.yml's check matrix lose no check, and a group's every way to go wrong fails the
# summary, with a stub nix (seconds). Run by checks.ci (nix/tests/ci.nix); locally: bash nix/ci/test-groups.sh
set -uo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
cd "$repo" || exit 1
RC="$here/run-checks.sh"
t=$(mktemp -d)
trap 'rm -rf "$t"' EXIT
fails=0
ok() { echo "PASS: $*"; }
bad() { echo "FAIL: $*"; fails=$((fails + 1)); }
expect() { # RC DESCRIPTION -- CMD...
    local want=$1 what=$2 rc; shift 3
    "$@" > "$t/last.out" 2>&1; rc=$?
    if { [ "$want" = 0 ] && [ "$rc" = 0 ]; } || { [ "$want" = nonzero ] && [ "$rc" != 0 ]; }; then ok "$what (rc $rc)"
    else bad "$what (rc $rc, wanted $want)"; sed 's/^/    | /' "$t/last.out"; fi
}
has() { grep -F -- "$1" "$t/last.out" > /dev/null || { bad "output lacks: $1"; sed 's/^/    | /' "$t/last.out"; }; }

# --- the packing: exactly the planned checks, each in one group, whatever their number
if [ -n "${RIME_FLAKE_CHECKS_FILE:-}" ]; then cp "$RIME_FLAKE_CHECKS_FILE" "$t/all"
else { grep -v '^#' nix/ci/check-cost.tsv | cut -f1; grep -vE '^(#|$)' nix/ci/checks-not-in-ci.txt | cut -d' ' -f1; echo a-check-nobody-measured; } | sort -u > "$t/all"; fi
export RIME_FLAKE_CHECKS_FILE="$t/all"
expect 0 "plan" -- bash "$RC" plan "$t/p"
grouped() { python3 -c 'import json, sys; [print(c) for g in json.load(sys.stdin) for c in g["checks"].split()]' < "$1"; }
grep -vxF -f <(cut -f1 "$t/p/skipped.tsv") <(sort -u "$t/all") > "$t/want"
if diff "$t/want" <(grouped "$t/p/groups.json" | sort) > "$t/d"; then
    ok "the groups hold every check but the skipped ones, once each ($(wc -l < "$t/want") checks, $(python3 -c 'import json, sys; print(len(json.load(open(sys.argv[1]))))' "$t/p/groups.json") groups)"
else bad "the groups are not the planned checks"; cat "$t/d"; fi
for n in 1 2 3 7 24 25 60; do
    head -n "$n" "$t/want" > "$t/some"
    python3 nix/ci/cihelp.py group nix/ci/check-cost.tsv < "$t/some" > "$t/g.json"
    if [ "$(grouped "$t/g.json" | sort)" = "$(sort "$t/some")" ] && python3 -c '
import json, sys
g = json.load(open(sys.argv[1]))
assert len(g) <= 24 and len({x["id"] for x in g}) == len(g) and all(x["checks"] for x in g)' "$t/g.json"; then ok "$n checks: each in one of at most 24 groups"
    else bad "$n checks: badly grouped"; fi
done
[ "$(printf '' | python3 nix/ci/cihelp.py group nix/ci/check-cost.tsv)" = "[]" ] && ok "nothing to run is no group" || bad "an empty plan has groups"
expect nonzero "a check listed twice is refused" -- bash -c 'printf "desktop\ndesktop\n" | python3 nix/ci/cihelp.py group nix/ci/check-cost.tsv'

echo "== mutants: a packing that loses, repeats or invents a check"
mkdir -p "$t/mci"; cp nix/ci/* "$t/mci/" 2> /dev/null
mutant() { # NAME PYTHON-EXPR over `out`
    python3 - nix/ci/cihelp.py "$t/mci/cihelp.py" "$2" << 'PY'
import sys
s = open(sys.argv[1]).read()
mark = '    json.dump(out, sys.stdout, separators=(",", ":"))'
assert s.count(mark) == 1
open(sys.argv[2], "w").write(s.replace(mark, f"    {sys.argv[3]}\n{mark}"))
PY
    expect nonzero "plan refuses a packing that $1" -- env RIME_CI_DIR="$t/mci" bash "$RC" plan "$t/pm"
    has "grouping the matrix changed which checks run"
}
mutant "drops a group" 'out.pop()'
mutant "runs a check twice" 'out[0]["checks"] += " " + out[-1]["checks"]'
mutant "adds a check nobody planned" 'out[0]["checks"] += " vm-boot"'

# --- the stub nix: a check builds by its name
mkdir -p "$t/bin"
printf '#!%s\n' "$(command -v bash)" | tee "$t/bin/nix" > "$t/bin/nix-store"
cat >> "$t/bin/nix" << 'STUB'
case "$1" in
    build)
        echo "$2" >> "$STUB_LOG"
        n=${2##*.}; case "$2" in /nix/store/*) n=${2##*-}; n=${n%.drv^*} ;; esac
        case "$n" in bad*) echo "error: builder for '$n' failed"; exit 1 ;; slow*) sleep 30 ;; esac
        echo "/nix/store/0123456789abcdfghijklmnpqrsvwxyz-$n" ;;
    path-info)
        for p in "$@"; do :; done
        printf '{"%s":{"narHash":"sha256-47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=","narSize":4,"references":[]}}\n' "$p" ;;
esac
STUB
cat >> "$t/bin/nix-store" << 'STUB'
case "$1" in
    -qR) [ "${STUB_NO_DRVS:-0}" = 0 ] || exit 1; echo "$2"; [ -z "${STUB_CLOSURE:-}" ] || cat "$STUB_CLOSURE" ;;
    --gc) echo gc >> "$STUB_LOG" ;;
esac
STUB
chmod +x "$t/bin/nix" "$t/bin/nix-store"
export STUB_LOG="$t/builds"
run() { # RC WHAT OUT ENV... -- CHECK...
    local want=$1 what=$2 out=$3; shift 3
    local -a e=()
    while [ "$1" != -- ]; do e+=("$1"); shift; done; shift
    : > "$STUB_LOG"
    expect "$want" "$what" -- env PATH="$t/bin:$PATH" RIME_MIN_FREE_GB=0 "${e[@]}" bash "$RC" build-group "$out" "$@"
}
st() { cut -f1 "$t/$1/$2.result" 2> /dev/null; }

echo "== build-group: a result for every check, whatever happens to its neighbours"
run 0 "three that pass" "$t/g1" -- a b c
[ "$(st g1 a)$(st g1 b)$(st g1 c)" = passpasspass ] && ok "three passes" || bad "results: $(cat "$t"/g1/*.result)"
[ -f "$t/g1/pass/rime-results/b.tsv" ] && ok "each pass is kept for reuse" || bad "b was not kept"
grep -q '"warm": false' "$t/g1/a.metrics.json" && grep -q '"warm": true' "$t/g1/b.metrics.json" && ok "the first check is cold, the next warm" || bad "warm not recorded"
run nonzero "a failure in the middle fails the leg" "$t/g2" -- a bad c
[ "$(st g2 a)/$(st g2 bad)/$(st g2 c)" = pass/fail/pass ] && ok "and the next check still ran" || bad "results: $(cat "$t"/g2/*.result)"
has "::error title=bad did not pass"
[ -f "$t/g2/pass/rime-results/bad.tsv" ] && bad "a failed check was kept" || ok "the failed check is not kept"
run nonzero "a check past its limit" "$t/g3" RIME_CHECK_TIMEOUT=1 -- slow b
[ "$(st g3 slow)/$(st g3 b)" = timeout/pass ] && ok "is a timeout, and the next one ran" || bad "results: $(cat "$t"/g3/*.result)"
run nonzero "a group out of time" "$t/g4" RIME_GROUP_TIMEOUT=59 -- a b
[ "$(st g4 a)/$(st g4 b)" = timeout/timeout ] && ok "records the checks it did not reach" || bad "results: $(cat "$t"/g4/*.result 2>&1)"

echo "== the evaluated derivation is built, else the flake attribute"
printf 'a\t/nix/store/11111111111111111111111111111111-a.drv\t/nix/store/0123456789abcdfghijklmnpqrsvwxyz-a\n' > "$t/outs.tsv"
run 0 "a from its derivation, b from the flake" "$t/g5" RIME_BUILD_DRVS="$t/outs.tsv" -- a b
[ "$(cat "$STUB_LOG")" = "$(printf '%s\n' '/nix/store/11111111111111111111111111111111-a.drv^*' 'path:.#checks.x86_64-linux.b')" ] && ok "as planned" || bad "built: $(cat "$STUB_LOG")"
run 0 "no derivations in the store" "$t/g6" RIME_BUILD_DRVS="$t/outs.tsv" STUB_NO_DRVS=1 -- a
[ "$(cat "$STUB_LOG")" = 'path:.#checks.x86_64-linux.a' ] && ok "evaluated again" || bad "built: $(cat "$STUB_LOG")"
run 0 "a full disk" "$t/g7" RIME_MIN_FREE_GB=999999 -- a b
grep -q '^gc$' "$STUB_LOG" && ok "is cleaned between checks" || bad "no garbage collection"

echo "== slow-plan: the group's slow private builds, by their derivations"
H=22222222222222222222222222222222
printf "/nix/store/$H-%s.drv\n" mesa-26.2.6 mesa-26.2.6.tar.xz mesa-libgbm-26.1 geary-46.0 geary-46.0-vendor other-1 > "$t/closure"
printf 'a mesa geary\nb other\n' > "$t/slow.txt"
sp() { env PATH="$t/bin:$PATH" STUB_CLOSURE="$t/closure" RIME_SLOW_FILE="$t/slow.txt" RIME_BUILD_DRVS="$t/outs.tsv" "${@:2}" bash "$RC" slow-plan "$t/$1" a; }
expect 0 "slow-plan" -- sp sp1
[ "$(sort "$t/sp1/slow.drvs")" = "$(printf "/nix/store/$H-%s.drv\n" geary-46.0 mesa-26.2.6)" ] && [ -s "$t/sp1/slow.key" ] && ok "the named packages, not their sources, and nobody else's" || bad "slow.drvs: $(cat "$t/sp1/slow.drvs")"
expect 0 "slow-plan with no derivations here" -- sp sp2 STUB_NO_DRVS=1
[ -f "$t/sp2/slow.key" ] && bad "a key for unknown builds" || ok "has no key, so nothing is restored or saved"

echo "== the summary fails unless every planned check of every group passed"
all_pass() { rm -rf "$t/r"; mkdir -p "$t/r"; while read -r c; do printf 'pass\t1\t\n' > "$t/r/$c.result"; done < "$t/want"; }
all_pass; expect 0 "all groups passed" -- bash "$RC" summary "$t/p" "$t/r"
g=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))[-1]["checks"])' "$t/p/groups.json")
all_pass; for c in $g; do rm "$t/r/$c.result"; done
expect nonzero "a whole group cancelled or lost (no results)" -- bash "$RC" summary "$t/p" "$t/r"
has "**NO RESULT**"
all_pass; for c in $g; do printf 'setup\t0\n' > "$t/r/$c.result"; done
expect nonzero "a group whose setup failed" -- bash "$RC" summary "$t/p" "$t/r"
all_pass; rm "$t/r/${g##* }.result"
expect nonzero "one check of a group missing" -- bash "$RC" summary "$t/p" "$t/r"
all_pass; expect nonzero "a planner that left no plan" -- bash "$RC" summary "$t/no-plan" "$t/r"

echo "== nix.yml and nix-mobile.yml: the graph around the groups"
graph() {
    python3 - "$1" << 'PY'
import sys, yaml
j = yaml.safe_load(open(sys.argv[1]))["jobs"]
c, s = j["check"], j["summary"]
bad = []
if c["strategy"]["matrix"] != {"group": "${{ fromJSON(needs.plan.outputs.groups) }}"}: bad.append("the matrix is not the plan's groups")
if j["plan"]["outputs"].get("groups") != "${{ steps.plan.outputs.groups }}": bad.append("the plan does not output its groups")
b = [x for x in c["steps"] if "run-checks.sh build-group" in x.get("run", "")]
if len(b) != 1 or "if" in b[0] or b[0].get("continue-on-error") or "$CHECKS" not in b[0]["run"]: bad.append("the group is not built unconditionally")
if c.get("continue-on-error") or c["env"].get("CHECKS") != "${{ matrix.group.checks }}": bad.append("the leg does not run its group's checks")
if c["strategy"].get("fail-fast") is not False: bad.append("one failure cancels the other groups")
if s.get("if", "").replace(" ", "") != "${{always()}}" or set(s["needs"]) != set(j) - {"summary"}: bad.append("the summary does not wait for every job")
if not any("run-checks.sh summary" in x.get("run", "") and "if" not in x and not x.get("continue-on-error") for x in s["steps"]): bad.append("the summary is conditional")
print("\n".join(bad)); sys.exit(len(bad))
PY
}
expect 0 "nix.yml runs the plan's groups and gates on every result" -- graph .github/workflows/nix.yml
expect 0 "so does nix-mobile.yml" -- graph .github/workflows/nix-mobile.yml
printf '%s\n' mobile-boot mobile-apps mobile-closure rimed-cargo-test mobile-new > "$t/arm"
expect 0 "the ARM plan" -- env SYSTEM=aarch64-linux RIME_CI_SKIP_FILE=nix/ci/checks-not-in-ci-arm.txt RIME_CHECK_COST=nix/ci/check-cost-arm.tsv RIME_GROUP_TARGET=3000 \
    RIME_FLAKE_CHECKS_FILE="$t/arm" bash "$RC" plan "$t/parm"
[ "$(grouped "$t/parm/groups.json" | sort)" = "$(sort "$t/arm")" ] && ok "skips nothing" || bad "the ARM groups are not the ARM checks"
m() { # WHAT FROM TO
    python3 -c 'import sys; s = open(sys.argv[1]).read(); assert sys.argv[3] in s; open(sys.argv[2], "w").write(s.replace(sys.argv[3], sys.argv[4], 1))' \
        .github/workflows/nix.yml "$t/m.yml" "$2" "$3" || { bad "mutant pattern: $1"; return; }
    expect nonzero "killed: $1" -- graph "$t/m.yml"
}
m "a leg that goes green on a failed group" '      - name: Build ${{ matrix.group.checks }}' '      - continue-on-error: true
        name: Build ${{ matrix.group.checks }}'
m "a summary that does not wait for the groups" 'needs: [eval, plan, packages, check]' 'needs: [eval, plan, packages]'
m "a matrix that is not the plan" 'fromJSON(needs.plan.outputs.groups)' 'fromJSON(needs.plan.outputs.run)'

echo
[ "$fails" = 0 ] && echo "test-groups: all passed" || echo "test-groups: $fails FAILED"
exit "$((fails > 0))"
