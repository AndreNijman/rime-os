#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# test-check-layer-reuse.sh — files/scripts/check-layer-reuse, the gate
# build-image.yml runs after each push: content that is already published must
# keep its published compressed blob, and base must inherit every core layer.
#
# Each case builds a manifest and config pair the way the registry returns
# them (`skopeo inspect --raw` / `--config --raw`) and asserts the exit code.
# The two that matter most are the ones that must go RED: a layer with
# published content under a new blob (an inherited layer recompressed), and a
# base missing one of core's layers.
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2
CHECK=files/scripts/check-layer-reuse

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
is "published content under a new blob (recompressed) is refused" "$(run recomp prev)" 1
grep -q '::error::layer 1 has the content of a published layer' "$W/out"
is "…naming the layer" "$?" 0

img moved b:2:200 a:1:100 e:5:50            # order changed, blobs kept
is "a reused layer at another position still passes" "$(run moved prev)" 0

img fresh x:7:1 y:8:2
is "no shared content warns but passes (a rechunk plan reset)" "$(run fresh prev)" 0
grep -q '::warning::' "$W/out"; is "…with a warning" "$?" 0

echo "── base against core (--require-all) ──"
img core a:1:100 b:2:200
img base a:1:100 b:2:200 z:6:60
is "base = every core layer + its own: passes" "$(run --require-all base core)" 0
img base_short a:1:100 z:6:60
is "base missing a core layer is refused" "$(run --require-all base_short core)" 1
img base_recomp a:1:100 b:3:200 z:6:60
is "base with a core layer recompressed is refused" "$(run --require-all base_recomp core)" 1
img base_none z:6:60
is "base sharing nothing with core is refused" "$(run --require-all base_none core)" 1

echo "── input it must not guess about ──"
img bad a:1:100
python3 -c 'import json,sys; json.dump({"rootfs":{"diff_ids":[]}}, open(sys.argv[1],"w"))' "$W/bad.c"
is "a config whose diff_ids do not match the manifest is unusable (2)" "$(run bad prev)" 2
printf '{}' > "$W/empty.m"; cp "$W/prev.c" "$W/empty.c"
is "a manifest with no layers is unusable (2)" "$(run empty prev)" 2
printf 'not json' > "$W/junk.m"; cp "$W/prev.c" "$W/junk.c"
is "unparseable JSON is unusable (2)" "$(run junk prev)" 2

echo
echo "test-check-layer-reuse: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
