#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# test-check-layer-reuse.sh — files/scripts/check-layer-reuse, the gate
# build-image.yml runs after each push: content that is already published must
# keep its published compressed blob, and core must be the ordered prefix of
# base.
#
# Each case builds a manifest and config pair the way the registry returns
# them (`skopeo inspect --raw` / `--config --raw`) and asserts the exit code,
# and for every refusal the error that refused it (so a case cannot pass
# because some other rule happened to fail).
# The ones that matter most must go RED with the RIGHT code, because the
# override admits exactly one (10): published content under a new blob (an
# inherited layer recompressed) is 10; a base that does not start with core's
# layers, in order, is 3; and input the checker cannot read, including a crash
# of the checker itself, is 2, never Python's 1.
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2
CHECK="${CHECK:-files/scripts/check-layer-reuse}"   # CHECK=<file> runs the cases against a mutant

pass=0; fail=0
is() {   # is <name> <got> <want>
    if [ "$2" = "$3" ]; then echo "  ok   $1"; pass=$((pass + 1))
    else echo "  FAIL $1 — got '$2', want '$3'"; fail=$((fail + 1)); fi
}
W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT INT TERM

# img <name> <diff_id:digest:size>...  → $W/<name>.m (manifest), $W/<name>.c (config)
img() {
    local name="$1"; shift
    python3 - "$W/$name" "$@" <<'PY'
import json, sys
out, specs = sys.argv[1], sys.argv[2:]
layers, diffs = [], []
for s in specs:
    d, g, n = s.split(":")
    diffs.append("sha256:" + d * 64 if len(d) == 1 else d)
    layers.append({"mediaType": "application/vnd.oci.image.layer.v1.tar+zstd",
                   "digest": "sha256:" + g * 64, "size": int(n)})
json.dump({"schemaVersion": 2, "layers": layers}, open(out + ".m", "w"))
json.dump({"rootfs": {"type": "layers", "diff_ids": diffs}}, open(out + ".c", "w"))
PY
}
run() {   # run [flags] <new> <old> → exit code
    local flags=()
    while [ "${1:-}" != "${1#-}" ]; do flags+=("$1"); shift; done
    python3 "$CHECK" "${flags[@]}" "$W/$1.m" "$W/$1.c" "$W/$2.m" "$W/$2.c" >"$W/out" 2>&1
    echo $?
}

echo "── the image against the previous release ──"
img prev a:1:100 b:2:200 c:3:300
img next a:1:100 b:2:200 d:4:400            # c changed content, d is new
is "unchanged content under its published blob, plus new content: passes" "$(run next prev)" 0
grep -q 'same content as the reference: 2' "$W/out"; is "…and counts the two reused layers" "$?" 0

img recomp a:1:100 b:9:210 d:4:400          # b's content under a NEW blob
is "published content under a new blob (recompressed) is refused (10)" "$(run recomp prev)" 10
grep -q '::error::layer 1 has the content of a published layer' "$W/out"
is "…naming the layer" "$?" 0

img moved b:2:200 a:1:100 e:5:50            # order changed, blobs kept
is "a reused layer at another position still passes" "$(run moved prev)" 0

img fresh x:7:1 y:8:2
is "no shared content warns but passes (a rechunk plan reset)" "$(run fresh prev)" 0
grep -q '::warning::' "$W/out"; is "…with a warning" "$?" 0

echo "── base against core (--require-prefix) ──"
img core a:1:100 b:2:200
img base a:1:100 b:2:200 z:6:60
is "base = every core layer, in order, + its own: passes" "$(run --require-prefix base core)" 0
img base_short a:1:100 z:6:60
is "base missing a core layer is refused, as not built on core (3)" "$(run --require-prefix base_short core)" 3
grep -q "::error::the parent's layer 1 (sha256:$(printf 'b%.0s' {1..64})) is not layer 1 of the new image (sha256:$(printf 'z%.0s' {1..64}))" "$W/out"
is "…naming the missing core layer" "$?" 0
img base_recomp a:1:100 b:3:200 z:6:60
is "base with a core layer recompressed is refused (10)" "$(run --require-prefix base_recomp core)" 10
grep -q '::error::layer 1 has the content of a published layer' "$W/out"
is "…naming the recompressed layer" "$?" 0
# A compressor change moves EVERY blob. The content is still core's, in order,
# so this is 10 (overridable), not 3: shared blobs are not what decides it.
img base_allrecomp a:7:100 b:8:200 z:6:60
is "base with EVERY core layer recompressed is 10, not 3 (content decides)" "$(run --require-prefix base_allrecomp core)" 10
grep -q "is not layer" "$W/out"; is "…and no prefix error" "$?" 1
img base_none z:6:60
is "base sharing nothing with core is refused, as not built on core (3)" "$(run --require-prefix base_none core)" 3
grep -q "::error::the parent's layer 0 (sha256:$(printf 'a%.0s' {1..64})) is not layer 0 of the new image" "$W/out"
is "…by the prefix rule" "$?" 0
# Every core layer present is not enough: core must come FIRST, in order.
img base_ownfirst z:6:60 a:1:100 b:2:200
is "base with its own layer before core's is refused (3)" "$(run --require-prefix base_ownfirst core)" 3
img base_swapped b:2:200 a:1:100 z:6:60
is "base with core's layers out of order is refused (3)" "$(run --require-prefix base_swapped core)" 3
img base_both a:1:100 z:6:60 b:9:200
is "a moved AND recompressed core layer is 3: 3 wins over 10" "$(run --require-prefix base_both core)" 3

echo "── input it must not guess about ──"
img bad a:1:100
python3 -c 'import json,sys; json.dump({"rootfs":{"diff_ids":[]}}, open(sys.argv[1],"w"))' "$W/bad.c"
is "a config whose diff_ids do not match the manifest is unusable (2)" "$(run bad prev)" 2
printf '{}' > "$W/empty.m"; cp "$W/prev.c" "$W/empty.c"
is "a manifest with no layers is unusable (2)" "$(run empty prev)" 2
printf 'not json' > "$W/junk.m"; cp "$W/prev.c" "$W/junk.c"
is "unparseable JSON is unusable (2)" "$(run junk prev)" 2
# Shapes that crashed the checker with Python's own exit 1, the one code the
# override used to admit. Each must be 2.
printf '{"layers":["x"]}' > "$W/nonobj.m"; printf '{"rootfs":{"diff_ids":["sha256:%s"]}}' "$(printf 'a%.0s' {1..64})" > "$W/nonobj.c"
is "a layer entry that is not an object is unusable (2)" "$(run nonobj prev)" 2
printf '[]' > "$W/list.m"; cp "$W/prev.c" "$W/list.c"
is "a manifest that is a JSON list is unusable (2)" "$(run list prev)" 2
cp "$W/prev.m" "$W/rootfs.m"; printf '{"rootfs":"x"}' > "$W/rootfs.c"
is "a rootfs that is not an object is unusable (2)" "$(run rootfs prev)" 2
python3 "$CHECK" --summary "$W/no/such/dir/summary" "$W/next.m" "$W/next.c" "$W/prev.m" "$W/prev.c" >"$W/out" 2>&1
is "a summary file it cannot write is unusable (2)" "$?" 2
# An empty reference would make "every core layer leads base" true of anything.
printf '{"schemaVersion":2,"layers":[]}' > "$W/empty.m"; printf '{"rootfs":{"type":"layers","diff_ids":[]}}' > "$W/empty.c"
is "a core with no layers is unusable, not a pass (2)" "$(run --require-prefix next empty)" 2
is "a base with no layers is unusable (2)" "$(run --require-prefix empty prev)" 2
# Nesting deep enough that json.load raises RecursionError, which no shape check
# anticipates: only the catch-all turns it into 2.
python3 -c 'import sys; open(sys.argv[1],"w").write("["*200000)' "$W/deep.m"; cp "$W/prev.c" "$W/deep.c"
is "an error no check anticipates is unusable (2), not Python's 1" "$(run deep prev)" 2
grep -q 'internal error, refusing' "$W/out"; is "…reported as the checker's own failure" "$?" 0
grep -q 'Traceback' "$W/out"; is "…without a traceback exit" "$?" 1

echo "── wired into build-image.yml ──"
WF="${WORKFLOW:-.github/workflows/build-image.yml}"   # WORKFLOW=<file> runs these against another revision
# Order: each gate sits after its push and before its signature, in the job
# that pushes. A gate after the signature would refuse an image already signed.
python3 - "$WF" > "$W/order" <<'PY'
import re, sys
lines = open(sys.argv[1], encoding="utf-8").read().splitlines()
job, order = None, {}
for l in lines:
    m = re.match(r"^  ([a-z][a-z0-9-]*):\s*$", l)
    if m: job = m.group(1)
    m = re.match(r"^      - name: (.*?)\s*(#.*)?$", l)
    if m and job: order.setdefault(job, []).append(m.group(1))
def pos(job, name):
    hits = [i for i, n in enumerate(order.get(job, [])) if n == name]
    return hits[0] if len(hits) == 1 else -1
for job, push, gate, sign in (
    ("base", "Push base + capture digest", "Base inherits every core blob unchanged", "Sign base (cosign keyless)"),
    ("image", "Push the image + capture digest", "Published content keeps its published blobs", "Sign the image (cosign keyless)"),
):
    p, g, s = pos(job, push), pos(job, gate), pos(job, sign)
    print(f"{job} {'ok' if -1 < p < g < s else f'BAD push={p} gate={g} sign={s}'}")
PY
is "base: push, then the gate, then the signature" "$(grep '^base ' "$W/order")" "base ok"
is "image: push, then the gate, then the signature" "$(grep '^image ' "$W/order")" "image ok"

# The gate steps themselves, executed: a stub skopeo serves the fixtures above
# as the registry, and the override input decides the verdict.
python3 - "$WF" "$W" <<'PY' || { echo "FATAL: could not extract the gate steps"; exit 1; }
import re, sys
wf, w = sys.argv[1], sys.argv[2]
lines = open(wf, encoding="utf-8").read().splitlines()
for key, name in (("base", "Base inherits every core blob unchanged"),
                  ("image", "Published content keeps its published blobs")):
    starts = [i for i, l in enumerate(lines) if l.startswith("      - name: " + name)]
    if len(starts) != 1: sys.exit(f"{name}: {len(starts)} matches")
    i = starts[0] + 1; body = []; allow = None; inrun = False
    while i < len(lines) and not re.match(r"^      - name:|^  \S", lines[i]):
        l = lines[i]; i += 1
        m = re.match(r"^          ALLOW_LAYER_DIGEST_CHANGE: (.*)$", l)
        if m and not inrun: allow = m.group(1)
        if l.startswith("        run: |"): inrun = True; continue
        if inrun:
            if l.strip() and not l.startswith("          "): break
            body.append(l[10:])
    open(f"{w}/{key}.allow", "w").write(allow or "")
    open(f"{w}/{key}.run", "w").write("\n".join(body) + "\n")
PY
for k in base image; do
    case "$(cat "$W/$k.allow")" in
        *"github.event_name == 'workflow_dispatch' && inputs.allow_layer_digest_change"*)
            is "$k gate: the override is a dispatch input only" ok ok ;;
        *) is "$k gate: the override is a dispatch input only" "$(cat "$W/$k.allow")" "dispatch-gated" ;;
    esac
done
mkdir -p "$W/bin"
cat > "$W/bin/skopeo" <<'SK'
#!/usr/bin/env bash
# The registry: NEW_* / OLD_* name fixture files; `--format` resolves :rime.
cmd="$1"; shift; cfg=0; fmt=0; ref=""
for a in "$@"; do
    case "$a" in --config) cfg=1 ;; --format) fmt=1 ;; docker://*) ref="$a" ;; esac
done
echo "$cmd" >> "$SKLOG"
if [ "$cmd" = login ]; then   # writes the auth file it is given, as skopeo does
    [ "${LOGIN_FAIL:-0}" = 1 ] && { echo "skopeo: login: 401" >&2; exit 1; }
    while [ $# -gt 0 ]; do [ "$1" = --authfile ] && { echo '{"auths":{}}' > "$2"; }; shift; done
    exit 0
fi
[ "$fmt" = 1 ] && { echo "sha256:$(printf 'f%.0s' {1..64})"; exit 0; }
case "$ref" in *"$NEW_DIGEST") f="$NEW" ;; *) f="$OLD" ;; esac
[ "$cfg" = 1 ] && cat "$f.c" || cat "$f.m"
SK
# The login retry backs off 10 s and 20 s; the stub records the wait instead.
printf '#!/bin/sh\necho "$1" >> "$SLEEPLOG"\n' > "$W/bin/sleep"
# A stand-in python3 that makes the CHECKER exit with $CHECK_RC when set, so the
# gate steps can be shown a code the real checker never returns (Python's own
# exit 1 for a failure before run(), such as a syntax or import error).
REAL_PY="$(command -v python3)"
printf '#!/bin/sh\ncase "$CHECK_RC:$*" in ?*:*check-layer-reuse*) exit "$CHECK_RC";; esac\nexec %s "$@"\n' "$REAL_PY" > "$W/bin/python3"
chmod +x "$W/bin/skopeo" "$W/bin/sleep" "$W/bin/python3"
NEWD="sha256:$(printf 'a%.0s' {1..64})"
gate() {   # gate <base|image> <new fixture> <old fixture> <allow> → exit code
    local step="$1" new="$2" old="$3" allow="$4"
    : > "$W/summary"; : > "$W/sklog"; : > "$W/sleeps"
    sed -e "s|\${{ steps.push.outputs.digest }}|$NEWD|g" \
        -e "s|\${{ steps.core.outputs.digest }}|sha256:$(printf 'c%.0s' {1..64})|g" \
        "$W/$step.run" > "$W/$step.sh"
    if grep -q '\${{' "$W/$step.sh"; then echo "unresolved-expression"; return; fi
    ( export PATH="$W/bin:$PATH" RUNNER_TEMP="$W/rt" GITHUB_STEP_SUMMARY="$W/summary" \
             IMAGE=registry.test/r REGISTRY=registry.test GHCR_USER=u GHCR_TOKEN=t GITHUB_ACTOR=someone \
             GITHUB_RUN_ATTEMPT="${ATTEMPT:-1}" GITHUB_TRIGGERING_ACTOR="${TRIGGERING:-someone}" \
             ALLOW_LAYER_DIGEST_CHANGE="$allow" NEW="$W/$new" OLD="$W/$old" \
             NEW_DIGEST="$NEWD" SKLOG="$W/sklog" SLEEPLOG="$W/sleeps" LOGIN_FAIL="${LOGIN_FAIL:-0}"
      mkdir -p "$RUNNER_TEMP"
      bash --noprofile --norc -eo pipefail "$W/$step.sh" ) > "$W/out" 2>&1
    echo $?
}
is "image gate step: clean release passes" "$(gate image next prev false)" 0
is "image gate step: recompressed content fails" "$(gate image recomp prev false)" 10
is "image gate step: …and the override lets it through" "$(gate image recomp prev true)" 0
grep -q 'Gate overridden' "$W/summary"; is "…recording it in the run summary" "$?" 0
grep -q '::warning::update-size gate FAILED and was overridden' "$W/out"; is "…and as a warning" "$?" 0
is "image gate step: unusable input fails even with the override" "$(gate image bad prev true)" 2
is "image gate step: a crash of the checker fails WITH the override (2)" "$(gate image deep prev true)" 2
grep -q 'Gate overridden' "$W/summary"; is "…and records no override" "$?" 1
is "image gate step: a non-object layer entry fails WITH the override (2)" "$(gate image nonobj prev true)" 2
is "image gate step: a list manifest fails WITH the override (2)" "$(gate image list prev true)" 2
is "image gate step: a non-object rootfs fails WITH the override (2)" "$(gate image rootfs prev true)" 2
# (An unwritable summary cannot reach the checker through the step: the step
# appends its own heading to the same file first, and fails there.)
is "image gate step: a checker that exits 1 fails WITH the override (1)" "$(CHECK_RC=1 gate image next prev true)" 1
grep -q 'Gate overridden' "$W/summary"; is "…and records no override" "$?" 1
is "base gate step: base over core passes" "$(gate base base core false)" 0
is "base gate step: a checker that exits 1 fails WITH the override (1)" "$(CHECK_RC=1 gate base base core true)" 1
is "base gate step: a recompressed core layer fails" "$(gate base base_recomp core false)" 10
is "base gate step: …and the override lets it through, recorded" "$(gate base base_recomp core true)/$(grep -c 'Gate overridden' "$W/summary")" "0/1"
# The override is for one cause only. A base MISSING core layers is not built on
# the core it names; no compressor change produces that, so nothing lets it by.
is "base gate step: a base missing a core layer fails WITH the override (3)" "$(gate base base_short core true)" 3
grep -q 'Gate overridden' "$W/summary"; is "…and records no override" "$?" 1
is "base gate step: a base sharing nothing with core fails WITH the override (3)" "$(gate base base_none core true)" 3
is "base gate step: core out of order fails WITH the override (3)" "$(gate base base_ownfirst core true)" 3
is "base gate step: a compressor change (every core blob new) passes WITH the override" "$(gate base base_allrecomp core true)/$(grep -c 'Gate overridden' "$W/summary")" "0/1"
grep -q "attempt 1 started by someone" "$W/out"; is "the override names who dispatched and who started the attempt" "$?" 0
ATTEMPT=2 TRIGGERING=someone-else
is "a re-run with the override still on passes the recompressed base" "$(gate base base_recomp core true)" 0
grep -q 'Re-run attempt 2 with `allow_layer_digest_change` still on' "$W/summary"; is "…and says so in the run summary" "$?" 0
grep -q '::warning::RE-RUN attempt 2' "$W/out"; is "…and as its own warning" "$?" 0
grep -q 'started by someone-else' "$W/out"; is "…naming who started the re-run" "$?" 0
unset ATTEMPT TRIGGERING
[ -e "$W/rt/gate-auth.json" ]; is "the gate removes its credentials file when it ends" "$?" 1
grep -q -- '--creds' "$W/base.run" "$W/image.run"; is "the gate steps keep the token off skopeo's command line" "$?" 1
# The registry refusing the login, three times: the gate must refuse before it
# reads anything, never fall through to a check with no credentials.
for k in base image; do
    is "$k gate step: a login that never succeeds fails the step" "$(LOGIN_FAIL=1 gate "$k" base core true)" 1
    is "$k gate step: after three attempts, backing off 10 s then 20 s, it read nothing" \
        "$(grep -c '^login$' "$W/sklog")/$(tr '\n' ' ' < "$W/sleeps")/$(grep -vc '^login$' "$W/sklog")" "3/10 20 /0"
    grep -q "::error::cannot log in to registry.test after 3 attempts" "$W/out"; is "$k gate step: …saying why" "$?" 0
done

echo
echo "test-check-layer-reuse: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
