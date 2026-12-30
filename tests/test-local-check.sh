#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  test-local-check.sh: tools/check.sh chooses the right suites, runs them where
#  they cannot reach this computer's session, and never calls a skip a pass.
#
#  Three parts: the choices (tools/check/cases.py, with the misses that the
#  `changes` job in pr-validation.yml records), the same with one rule broken at
#  a time, and real runs of the tool on a small repository made here.
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2
ROOT=$PWD
WORK=$(mktemp -d) || exit 2
OUTSIDE=$(mktemp /tmp/local-check-outside.XXXXXX) || exit 2       # a suite must not see this one
trap 'chmod -R u+rwX "$WORK" 2>/dev/null; rm -rf "$WORK" "$OUTSIDE" "/dev/shm/${WORK##*/}"*' EXIT
export RIME_CHECK_STATE="$WORK/state"

pass=0 fail=0
ok()  { printf 'PASS  %s\n' "$1"; pass=$((pass + 1)); }
bad() { printf 'FAIL  %s\n' "$1"; fail=$((fail + 1)); printf '%s\n' "${2:-}" | sed 's/^/        /'; }
has() { if grep -qE -- "$2" <<<"$out"; then ok "$1"; else bad "$1" "$out"; fi; }
not() { if grep -qE -- "$2" <<<"$out"; then bad "$1" "$out"; else ok "$1"; fi; }

for part in "" --mutants; do
    # shellcheck disable=SC2086  # no argument is one of the two cases
    if out=$(python3 -B tools/check/cases.py $part 2>&1); then ok "cases.py $part: $(tail -1 <<<"$out")"
    else bad "cases.py $part" "$(grep -v '^ok' <<<"$out")"; fi
done

# ── a small repository, with one suite of each kind ─────────────────────────
R="$WORK/repo"
mkdir -p "$R"/{tools,tests,files,.github/workflows}
cp -r tools/check.sh tools/check "$R/tools/"
rm -rf "$R/tools/check/reads.tsv" "$R/tools/check/__pycache__"
suite() { { echo '#!/usr/bin/env bash'; cat; } > "$R/tests/test-$1.sh"; chmod +x "$R/tests/test-$1.sh"; }
suite good     <<<'grep -q word files/thing'
suite broken   <<<'if ! grep -q "right" files/thing; then echo "FAIL  the thing is right"; exit 1; fi'
suite never    <<<'cat files/thing; echo "FAIL  this computer lacks a part"; exit 1'
suite skips    <<<'cat files/thing; echo "SKIP  no hardware here"'
suite flaky    <<<'cat files/thing; [ -e "/dev/shm/'"${WORK##*/}"'" ] || { touch "/dev/shm/'"${WORK##*/}"'"; echo "FAIL  only the first time"; exit 1; }'
suite unlucky  <<<'cat files/thing; echo x >> "/dev/shm/'"${WORK##*/}"'.n"; [ "$(wc -l < "/dev/shm/'"${WORK##*/}"'.n")" = 2 ] || { echo "FAIL  mostly"; exit 1; }'
suite nothing  <<<'cat files/thing; echo "passed=0 failed=0 (skipped: no second repository)"'
suite other    <<<'cat files/unrelated'
suite listed   <<<'cat files/thing; touch /never'
suite bus      <<<'cat files/thing; dbus-run-'"session -- true"      # in two pieces, or this file reads as one that starts it
suite session <<'S'
cat files/thing
[ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}${DBUS_SESSION_BUS_ADDRESS:-}" ] || { echo "FAIL  a session variable is set"; exit 1; }
[ -z "$(ls -A /run/user; ls -d /tmp/local-check-outside.* 2>/dev/null)" ] || { echo "FAIL  the host's /run/user or /tmp shows"; exit 1; }
[ ! -S /run/dbus/system_bus_socket ] || { echo "FAIL  the system bus is there"; exit 1; }
[ "$(id -u)" != 0 ] || { echo "FAIL  running as root"; exit 1; }
if sudo -n true 2>/dev/null; then echo "FAIL  sudo works"; exit 1; fi
echo scribble > files/thing && echo new > files/left-behind
S
printf 'tests/test-listed.sh  needs a second machine\n' > "$R/tests/suites-not-in-ci.txt"
printf 'on: push\njobs:\n  a:\n    steps:\n      - name: All\n        run: |\n' > "$R/.github/workflows/ci.yml"
for s in good broken never flaky unlucky skips nothing other bus session; do printf '          ./tests/test-%s.sh\n' "$s" >> "$R/.github/workflows/ci.yml"; done
printf 'the right word\n' > "$R/files/thing"
: > "$R/files/unrelated"; : > "$R/flake.lock"
g() { git -C "$R" -c user.name=t -c user.email=t@example.com -c commit.gpgsign=false "$@"; }
g init -q -b main && g add -A && g commit -qm one && g update-ref refs/remotes/origin/main HEAD || exit 2

out=$("$R/tools/check.sh" 2>&1); rc=$?
[ "$rc" = 0 ] && ok "nothing changed: exit 0" || bad "nothing changed: exit $rc" "$out"

echo 'the wrong word' > "$R/files/thing"
out=$("$R/tools/check.sh" --list 2>&1)
has "the plan holds a suite that names the changed file" 'tests/test-good.sh: names it: files/thing'
not "the plan leaves out one that does not" 'tests/test-other.sh'

out=$(DISPLAY=:9 WAYLAND_DISPLAY=wayland-9 DBUS_SESSION_BUS_ADDRESS=unix:path=/nowhere "$R/tools/check.sh" 2>&1); rc=$?
if grep -q 'cannot be isolated' <<<"$out"; then
    # Without user namespaces the tool must refuse, and this suite has not shown what it is for.
    bad "suites can be isolated on this computer (user namespaces are needed)" "$out"
else
    [ "$rc" = 1 ] && ok "a suite the change broke: exit 1" || bad "a suite the change broke: exit $rc" "$out"
    has "the broken suite is named" 'FAILED +tests/test-broken.sh'
    has "with the line that failed" 'FAIL  the thing is right'
    has "a suite that passes is counted as passed" 'suites: 2 passed, 2 passed with parts skipped, 1 failed, 2 fail here'
    has "one that ran nothing is not a pass" 'part .*tests/test-nothing.sh .*skipped: no second repository'
    has "one that fails without the change too is not blamed on it" 'SAME .*test-never.sh'
    not "  nor called failed" 'FAILED +tests/test-never.sh'
    has "one that fails once and then passes is neither" 'NOT RUN +tests/test-flaky.sh: failed once and passed when run again'
    not "  nor called failed" 'FAILED +tests/test-flaky.sh'
    has "one that passed without the change by luck is not blamed on it" 'SAME .*tests/test-unlucky.sh'
    has "a suite cannot see the session, the buses, sudo or /tmp" 'pass .*tests/test-session.sh'
    [ ! -e "$R/files/left-behind" ] && [ "$(cat "$R/files/thing")" = 'the wrong word' ] \
        && ok "what a suite writes in the repository is thrown away" || bad "a suite changed the repository"
fi
has "a suite that is not for CI is named with its reason" 'NOT RUN +tests/test-listed.sh: .*second machine'
has "a suite that would start the stock session services is not run" 'NOT RUN +tests/test-bus.sh: .*secrets service'

echo 'the right word, moved' > "$R/files/thing"
out=$("$R/tools/check.sh" 2>&1); rc=$?
[ "$rc" = 0 ] && ok "nothing failed: exit 0" || bad "nothing failed: exit $rc" "$out"
has "and the summary says it is not a full pass" 'not a full pass'
has "and still lists what was not run" 'NOT RUN'

printf 'tests/test-other.sh\t999\tfiles/thing\n' > "$R/tools/check/reads.tsv"
out=$("$R/tools/check.sh" 2>&1)
has "a suite of many minutes that only opens the file is left out, and named" 'NOT RUN +tests/test-other.sh: takes about 17 minutes: add --slow'
out=$("$R/tools/check.sh" --slow 2>&1)
has "with --slow it runs" 'pass .*tests/test-other.sh'

echo 'if then' > "$R/tests/test-new.sh"
out=$("$R/tools/check.sh" --no-base 2>&1); rc=$?
[ "$rc" = 1 ] && ok "an untracked file with a syntax error: exit 1" || bad "a syntax error: exit $rc" "$out"
has "and it is named" 'syntax of tests/test-new.sh'

git -C "$R" status --porcelain | grep -vE ' (files/thing|tests/test-new.sh|tools/check/reads.tsv)$' > "$WORK/left"
[ ! -s "$WORK/left" ] && ok "the tool leaves nothing in the checkout" || bad "the tool left files" "$(cat "$WORK/left")"

echo
echo "local-check: $pass passed, $fail failed"
[ "$fail" = 0 ] && [ "$ROOT" = "$PWD" ]
