#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  test-image-promotion.sh — build-image.yml's promotion and read-back steps,
#  executed against a fake registry.
#
#  The names machines track (`:apex`, `:rime`, `:daily`, `:gaming-mesa`, (rime-rename: keep)
#  `:gaming-nvidia`, `:edge`, under both package names) only move on main, so
#  a branch build never exercises the code that moves them. This harness
#  extracts the REAL run blocks of
#
#      Promote to every published tag
#      Assert every published tag resolves to this digest
#      Publish under the old name too (apex-os)            (rime-rename: keep)
#      Where every tracked name points
#
#  and runs them in that order, the way the runner does (bash -eo pipefail),
#  with a `skopeo` on PATH that keeps tags as files and can be told to fail a
#  given write. It asserts:
#
#    * a clean publish moves every name, `:base` and the plan, and every
#      read-back passes
#    * a failed write of one tracked name stops the promotion: the names before
#      it moved, the ones after it and `:edge` did not, the error says which,
#      and BOTH read-backs still run, fail, and name every name left behind
#      (old package name included, with the reason it was not moved)
#    * a failed platform write moves no tracked name and not `:base`
#    * a missing base digest stops the promotion before the first floating write
#    * a non-main run writes per-SHA names only
#    * a failed old-name write fails the run, naming the old-name tag
#    * every registry read in these steps retries (--retry-times), and the two
#      read-backs are wired to run after a failed promotion (`always()`)
#    * a registry login that fails three times fails each step before it
#      reads or writes anything
#
#  Text extraction, not a YAML library, for the reason
#  check-ci-selector-parity.sh gives: the runner is not contracted to carry
#  PyYAML. An unknown `${{ … }}` expression is FATAL, never guessed.
#
#  Usage: tests/test-image-promotion.sh [path/to/build-image.yml]
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
WORKFLOW="${1:-.github/workflows/build-image.yml}"
[ -f "$WORKFLOW" ] || { echo "FATAL: no workflow file at $WORKFLOW"; exit 1; }
command -v python3 >/dev/null || { echo "FATAL: python3 is not installed"; exit 1; }

W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT INT TERM
passed=0; failed=0
ok()  { passed=$((passed + 1)); echo "  ok   $1"; }
bad() { failed=$((failed + 1)); echo "  FAIL $1"; }
check() { if [ "$2" = "$3" ]; then ok "$1"; else bad "$1 — got '$2', want '$3'"; fi; }
has() { if grep -qF -- "$2" "$3"; then ok "$1"; else bad "$1 — '$2' not in $(basename "$3")"; fi; }

IMAGE=ghcr.io/o/rime-os
SHA=0123456789abcdef0123456789abcdef01234567
D=sha256:$(printf 'a%.0s' {1..64})          # this build
PREV=sha256:$(printf 'b%.0s' {1..64})       # the release machines run now
BASE=sha256:$(printf 'c%.0s' {1..64})       # the base this build used
PREVBASE=sha256:$(printf 'd%.0s' {1..64})
PLAN=sha256:$(printf 'e%.0s' {1..64})
PREVPLAN=sha256:$(printf 'f%.0s' {1..64})
FLAVORS="apex rime daily gaming-mesa gaming-nvidia"  # rime-rename: keep

# ── the steps, out of the workflow ──────────────────────────────────────────
python3 - "$WORKFLOW" "$W" <<'PY' || { echo "FATAL: could not extract the steps"; exit 1; }
import json, re, sys
wf, out = sys.argv[1], sys.argv[2]
lines = open(wf, encoding="utf-8").read().splitlines()
steps = {
    "promote": "Promote to every published tag",
    "assert": "Assert every published tag resolves to this digest",
    "oldname": "Publish under the old name too (apex-os)",  # rime-rename: keep
    "fleet": "Where every tracked name points",
}
meta = {}
for key, name in steps.items():
    starts = [i for i, l in enumerate(lines)
              if re.match(r"^      - name: " + re.escape(name) + r"(\s+#.*)?$", l)]
    if len(starts) != 1:
        sys.exit(f"step '{name}': {len(starts)} matches")
    i = starts[0] + 1
    block = []
    while i < len(lines) and not re.match(r"^      - name:|^  \S", lines[i]):
        block.append(lines[i]); i += 1
    cond = next((l.split("if:", 1)[1].strip() for l in block if l.startswith("        if:")), "")
    env, body, mode = {}, [], None
    for l in block:
        if l.startswith("        env:"):
            mode = "env"; continue
        if l.startswith("        run: |"):
            mode = "run"; continue
        if mode == "env":
            m = re.match(r"^          ([A-Z_]+): (.*?)(\s+#.*)?$", l)
            if m: env[m.group(1)] = m.group(2)
            elif l.strip(): mode = None
        elif mode == "run":
            if l.strip() == "": body.append(""); continue
            if not l.startswith("          "): break
            body.append(l[10:])
    if not body:
        sys.exit(f"step '{name}': no run block")
    open(f"{out}/{key}.sh", "w").write("\n".join(body) + "\n")
    meta[key] = {"if": cond, "env": env}
json.dump(meta, open(f"{out}/meta.json", "w"))
PY

# The old package name is the workflow's own (both steps that use it must agree).
OLD_IMAGE="$(python3 -c 'import json,sys; m=json.load(open(sys.argv[1])); a,b=m["oldname"]["env"].get("OLD_IMAGE"),m["fleet"]["env"].get("OLD_IMAGE"); print(a if a==b else "")' "$W/meta.json")"
[ -n "$OLD_IMAGE" ] || { echo "FATAL: the old-name and fleet steps do not name the same OLD_IMAGE"; exit 1; }

# ── the fake registry ───────────────────────────────────────────────────────
mkdir -p "$W/bin"
cat > "$W/bin/skopeo" <<'SK'
#!/usr/bin/env bash
# Tags are files under $REG; '/' and ':' in a reference become '#'.
key() { printf '%s' "${1#docker://}" | tr '/:' '##'; }
cmd="$1"; shift
echo "$cmd" >> "$LOG.cmds"
if [ "$cmd" = login ]; then   # writes the auth file it is given, as skopeo does
    [ "${LOGIN_FAIL:-0}" = 1 ] && { echo "skopeo: login: 401" >&2; exit 1; }
    while [ $# -gt 0 ]; do [ "$1" = --authfile ] && { echo '{"auths":{}}' > "$2"; }; shift; done
    exit 0
fi
retry=0; fmt=""; refs=()
while [ $# -gt 0 ]; do
    case "$1" in
        --retry-times) retry=1; shift 2 ;;
        --format) fmt="$2"; shift 2 ;;
        --creds|--src-creds|--dest-creds|--authfile) shift 2 ;;
        docker://*) refs+=("$1"); shift ;;
        *) shift ;;
    esac
done
resolve() {   # docker://repo@sha256:… or docker://repo:tag → digest
    local r="${1#docker://}"
    case "$r" in *@sha256:*) echo "${r#*@}" ;; *) cat "$REG/$(key "$1")" 2>/dev/null ;; esac
}
case "$cmd" in
    copy)
        [ "$retry" = 1 ] || echo "NORETRY copy ${refs[1]}" >> "$LOG"
        src="$(resolve "${refs[0]}")" || exit 1
        [ -n "$src" ] || { echo "skopeo: ${refs[0]}: manifest unknown" >&2; exit 1; }
        for f in ${FAIL_COPY:-}; do
            [ "${refs[1]#docker://}" = "$f" ] && { echo "skopeo: writing ${refs[1]}: 503" >&2; exit 1; }
        done
        printf '%s' "$src" > "$REG/$(key "${refs[1]}")"
        echo "copy ${refs[1]#docker://}" >> "$LOG" ;;
    inspect)
        [ "$retry" = 1 ] || [ -z "$fmt" ] || echo "NORETRY inspect ${refs[0]}" >> "$LOG"
        d="$(resolve "${refs[0]}")"
        [ -n "$d" ] || exit 1
        [ -n "$fmt" ] && echo "$d" ;;
    *) exit 0 ;;
esac
SK
printf '#!/bin/sh\nexit 0\n' > "$W/bin/cosign"
# The login retry backs off 10 s and 20 s; the stub records the wait instead.
printf '#!/bin/sh\necho "$1" >> "$LOG.sleeps"\n' > "$W/bin/sleep"
chmod +x "$W/bin/skopeo" "$W/bin/cosign" "$W/bin/sleep"

seed() {   # a registry holding the previous release under every name
    rm -rf "$W/reg"; mkdir -p "$W/reg"; : > "$W/log"; : > "$W/log.cmds"; : > "$W/log.sleeps"; : > "$W/summary"
    local repo t
    for repo in "$IMAGE" "$OLD_IMAGE"; do
        for t in $FLAVORS edge; do printf '%s' "$PREV" > "$W/reg/$(printf '%s' "$repo:$t" | tr '/:' '##')"; done
        for t in $FLAVORS; do printf '%s' "$PREV" > "$W/reg/$(printf '%s' "$repo:platform-$t" | tr '/:' '##')"; done
    done
    printf '%s' "$PREVBASE" > "$W/reg/$(printf '%s' "$IMAGE:base" | tr '/:' '##')"
    printf '%s' "$PLAN" > "$W/reg/$(printf '%s' "$IMAGE:rechunk-plan-$SHA" | tr '/:' '##')"
    printf '%s' "$PREVPLAN" > "$W/reg/$(printf '%s' "$IMAGE:rechunk-plan" | tr '/:' '##')"
}
tag() { cat "$W/reg/$(printf '%s' "$1" | tr '/:' '##')" 2>/dev/null || echo MISSING; }

# run <step> <outfile> [VAR=value]... → exit code. Resolves the step's
# expressions; an unknown one is fatal.
run() {
    local step="$1" outf="$2"; shift 2
    local publish=true base_digest="$BASE" oldname_outcome=success kv
    for kv in "$@"; do
        case "$kv" in
            PUBLISH=*) publish="${kv#*=}" ;;
            BASE_DIGEST=*) base_digest="${kv#*=}" ;;
            OLDNAME=*) oldname_outcome="${kv#*=}" ;;
        esac
    done
    python3 - "$W" "$step" "$D" "$SHA" "$base_digest" "$oldname_outcome" <<'PY' || exit 1
import json, re, sys
w, step, digest, sha, base, oldname = sys.argv[1:]
subst = {
    "steps.push.outputs.digest": digest,
    "github.sha": sha,
    "github.repository": "o/r",
    "github.ref": "refs/heads/main",
    "vars.RIME_ATTEST_SBOM": "false",
    "needs.base.outputs.digest": base,
    "steps.oldname.outcome": oldname,
}
def resolve(text, where):
    def one(m):
        k = m.group(1).strip()
        if k not in subst:
            sys.exit(f"FATAL: unknown expression ${{{{ {k} }}}} in {where}")
        return subst[k]
    return re.sub(r"\$\{\{(.*?)\}\}", one, text)
meta = json.load(open(f"{w}/meta.json"))[step]
open(f"{w}/{step}.run", "w").write(resolve(open(f"{w}/{step}.sh").read(), step))
with open(f"{w}/{step}.env", "w") as fh:
    for k, v in meta["env"].items():
        fh.write(f"{k}={resolve(v, step + ' env')}\n")
PY
    (
        set -a
        # shellcheck disable=SC1090
        . "$W/$step.env"
        set +a
        export PATH="$W/bin:$PATH" REG="$W/reg" LOG="$W/log" RUNNER_TEMP="$W/rt" \
               GITHUB_STEP_SUMMARY="$W/summary" IMAGE REGISTRY=ghcr.io TAG_BASE=base PUBLISH="$publish" \
               GHCR_USER=u GHCR_TOKEN=t GITHUB_REF=refs/heads/main FAIL_COPY="${FAIL_COPY:-}" \
               LOGIN_FAIL="${LOGIN_FAIL:-0}"
        mkdir -p "$RUNNER_TEMP"
        bash --noprofile --norc -eo pipefail "$W/$step.run"
    ) > "$outf" 2>&1
    echo $?
}

echo "── wiring ──"
cond() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]]["if"])' "$W/meta.json" "$1"; }
for s in assert fleet; do
    c="$(cond "$s")"
    case "$c" in
        *"always()"*"steps.promote.outcome == 'failure'"*) ok "the $s step runs after a FAILED promotion (always(), on steps.promote.outcome)" ;;
        *) bad "the $s step is not wired to run after a failed promotion: if: $c" ;;
    esac
done
case "$(cond oldname)" in
    *"always()"*) bad "the old-name publish runs after an earlier failure (it must not copy a half promotion)" ;;
    *) ok "the old-name publish does not run after an earlier failure; the fleet step reports it instead" ;;
esac
# (--no-creds is the anonymous "is the new package public yet" probe, which
# only chooses between two notices; it is not a read-back.)
grep -n 'skopeo inspect' "$W"/{promote,assert,oldname,fleet}.sh | grep -v -- '--retry-times' \
    | grep -v -- '--no-creds' > "$W/noretry"
if [ -s "$W/noretry" ]; then bad "registry reads without --retry-times: $(tr '\n' ' ' < "$W/noretry")"
else ok "every registry read in these steps retries"; fi
grep -n -- '--creds\|--src-creds\|--dest-creds' "$W"/{promote,assert,oldname,fleet}.sh | grep -v -- '--no-creds' > "$W/argv"
if [ -s "$W/argv" ]; then bad "credentials on skopeo's command line: $(tr '\n' ' ' < "$W/argv")"
else ok "no step puts the registry token on skopeo's command line"; fi

echo "── a clean publish ──"
seed
check "promote exits 0" "$(run promote "$W/p.out")" 0
check "assert exits 0" "$(run assert "$W/a.out")" 0
check "old-name publish exits 0" "$(run oldname "$W/o.out")" 0
check "fleet read-back exits 0" "$(run fleet "$W/f.out")" 0
allmoved=1
for repo in "$IMAGE" "$OLD_IMAGE"; do
    for t in $FLAVORS edge; do [ "$(tag "$repo:$t")" = "$D" ] || allmoved=0; done
done
check "every tracked name under both package names is on this build" "$allmoved" 1
check ":base is the base this build used" "$(tag "$IMAGE:base")" "$BASE"
check ":rechunk-plan is this build's plan" "$(tag "$IMAGE:rechunk-plan")" "$PLAN"
has "the run summary carries the fleet table" "| \`$OLD_IMAGE:daily\` | \`$D\` | this build |" "$W/summary"
check "no read in the run went without retries" "$(grep -c '^NORETRY' "$W/log")" 0
check "no step left its credentials file behind" "$(find "$W/rt" -name '*auth*.json' | wc -l)" 0

echo "── one tracked name fails to move ──"
seed
FAIL_COPY="$IMAGE:gaming-mesa"
check "promote fails" "$(run promote "$W/p.out")" 1
check ":apex (before it) moved" "$(tag "$IMAGE:apex")" "$D"  # rime-rename: keep
check ":daily (before it) moved" "$(tag "$IMAGE:daily")" "$D"
check ":gaming-mesa did not move" "$(tag "$IMAGE:gaming-mesa")" "$PREV"
check ":gaming-nvidia (after it) was not attempted" "$(grep -c "copy $IMAGE:gaming-nvidia\$" "$W/log")" 0
check ":edge was not moved" "$(tag "$IMAGE:edge")" "$PREV"
has "the error names the name that failed and what moved before it" "::error::tag :gaming-mesa was not moved to $D. Moved before it: :apex :rime :daily." "$W/p.out"  # rime-rename: keep
check "assert still fails the job" "$(run assert "$W/a.out")" 1
has "…naming :gaming-mesa and the digest it is on" "tag :gaming-mesa resolves to '$PREV'" "$W/a.out"
has "…and :edge" "tag :edge resolves to '$PREV'" "$W/a.out"
has "…while saying :daily is fine" "ok   :daily -> $D" "$W/a.out"
FAIL_COPY=""
check "the fleet read-back fails" "$(run fleet "$W/f.out" OLDNAME=skipped)" 1
has "…naming the old-name tags left behind" "BEHIND $OLD_IMAGE:daily -> $PREV" "$W/f.out"
has "…and why they were not moved" "did not complete (outcome: skipped)" "$W/f.out"
has "…in the run summary" "| \`$IMAGE:gaming-mesa\` | \`$PREV\` | **NOT this build** |" "$W/summary"

echo "── edge fails to move ──"
seed
FAIL_COPY="$IMAGE:edge"
check "promote fails" "$(run promote "$W/p.out")" 1
FAIL_COPY=""
has "the error says every tracked name moved before it" "::error::tag :edge was not moved to $D. Moved before it: :apex :rime :daily :gaming-mesa :gaming-nvidia (every tracked name)." "$W/p.out"  # rime-rename: keep
check "assert fails naming :edge" "$(run assert "$W/a.out")" 1
has "…naming it" "tag :edge resolves to '$PREV'" "$W/a.out"

echo "── a platform write fails ──"
seed
FAIL_COPY="$IMAGE:platform-daily"
check "promote fails" "$(run promote "$W/p.out")" 1
FAIL_COPY=""
nonemoved=1
for t in $FLAVORS edge; do [ "$(tag "$IMAGE:$t")" = "$PREV" ] || nonemoved=0; done
check "no tracked name moved" "$nonemoved" 1
check ":base did not move" "$(tag "$IMAGE:base")" "$PREVBASE"

echo "── no base digest ──"
seed
check "promote fails" "$(run promote "$W/p.out" BASE_DIGEST=)" 1
check "no floating name was written" "$(grep -cE "^copy $IMAGE:(platform-[a-z-]+|base|rechunk-plan|apex|rime|daily|gaming-mesa|gaming-nvidia|edge)\$" "$W/log")" 0  # rime-rename: keep
check "the per-SHA names were written" "$(tag "$IMAGE:daily-$SHA")" "$D"

echo "── not main ──"
seed
check "promote exits 0" "$(run promote "$W/p.out" PUBLISH=false)" 0
check "it wrote the five per-SHA names and nothing else" "$(grep -c '^copy ' "$W/log")/$(grep -c "^copy .*-$SHA\$" "$W/log")" "5/5"
check "assert (per-SHA names) exits 0" "$(run assert "$W/a.out" PUBLISH=false)" 0

echo "── the old-name publish fails on a tracked name ──"
seed
run promote "$W/p.out" >/dev/null
FAIL_COPY="$OLD_IMAGE:daily"
check "the old-name publish fails" "$(run oldname "$W/o.out")" 1
FAIL_COPY=""
has "…naming the tag" "$OLD_IMAGE:daily was not moved" "$W/o.out"
check "the fleet read-back fails" "$(run fleet "$W/f.out" OLDNAME=failure)" 1
has "…naming it" "BEHIND $OLD_IMAGE:daily -> $PREV" "$W/f.out"

echo "── the registry refuses the login ──"
# Three refusals: each step must stop before it reads or writes anything, never
# fall through to skopeo with no credentials.
for s in promote assert oldname fleet; do
    seed
    check "$s fails when the login never succeeds" "$(LOGIN_FAIL=1 run "$s" "$W/l.out")" 1
    check "$s: after three attempts, backing off 10 s then 20 s, it touched nothing" \
        "$(grep -c '^login$' "$W/log.cmds")/$(tr '\n' ' ' < "$W/log.sleeps")/$(grep -vc '^login$' "$W/log.cmds")" "3/10 20 /0"
    has "$s: …saying why" "::error::cannot log in to ghcr.io after 3 attempts" "$W/l.out"
done

echo
echo "test-image-promotion: $passed passed, $failed failed"
[ "$failed" -eq 0 ]
