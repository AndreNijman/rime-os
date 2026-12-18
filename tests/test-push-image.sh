#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# test-push-image.sh — files/scripts/push-image fails closed.
#
# push-image is what puts base and the image into the registry, and the digest
# it writes is the one everything after it signs and promotes. It checks that
# digest three times: what podman wrote into the local layout, what skopeo
# reports it uploaded, and what the tag resolves to when read back. This runs
# the real script with a `podman` and a `skopeo` on PATH that can be told to
# break each of those, and asserts every break exits non-zero WITHOUT writing
# the digest file (an empty or missing digest file is what stops the workflow
# from signing). It also refuses to run without credentials.
#
# With a published image named, a layer whose content (diff_id) and media
# type that image already published must go up under the published blob, not
# under this run's compression of it (main run 50345257571: one core layer
# recompressed 13 bytes shorter). The stub podman writes a real OCI layout;
# the stub skopeo serves the published image and records the manifest it was
# asked to upload, so these cases assert on the bytes that would reach the
# registry.
#
# Usage: tests/test-push-image.sh [path/to/push-image]   (a mutant, to prove
# the cases can fail)
#
# A stub `sleep` records the upload retry's waits instead of taking them.
#
# What the stubs do NOT prove: the stub skopeo copies only the manifest, and
# it is told which blobs "the registry" holds. That the real skopeo skips a
# blob the registry holds without reading it from the layout was measured
# (skopeo 1.13.3, ubuntu:24.04, a local registry), not tested here; the cases
# below test what push-image does when the copy fails because it did not.
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2
PUSH="$(realpath "${1:-files/scripts/push-image}")"
[ -x "$PUSH" ] || { echo "FATAL: $PUSH is missing or not executable"; exit 1; }

W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT INT TERM
pass=0; fail=0
is() { if [ "$2" = "$3" ]; then echo "  ok   $1"; pass=$((pass + 1));
       else echo "  FAIL $1 — got '$2', want '$3'"; fail=$((fail + 1)); fi; }

mkdir -p "$W/bin" "$W/work"
printf '{"schemaVersion":2,"layers":[]}' > "$W/manifest"
D="sha256:$(sha256sum < "$W/manifest" | cut -d' ' -f1)"
OTHER="sha256:$(printf 'b%.0s' {1..64})"

# podman push … oci:<layout>:image --digestfile F → a real OCI layout holding
# $LAYOUT_M (manifest) and $LAYOUT_C (config), and F
cat > "$W/bin/podman" <<'SH'
#!/usr/bin/env bash
df=""; layout=""
while [ $# -gt 0 ]; do
    case "$1" in
        --digestfile) df="$2"; shift 2 ;;
        oci:*) layout="${1#oci:}"; layout="${layout%:image}"; shift ;;
        *) shift ;;
    esac
done
mkdir -p "$layout/blobs/sha256"
m="$(sha256sum < "$LAYOUT_M" | cut -d' ' -f1)"; c="$(sha256sum < "$LAYOUT_C" | cut -d' ' -f1)"
cp "$LAYOUT_M" "$layout/blobs/sha256/$m"; cp "$LAYOUT_C" "$layout/blobs/sha256/$c"
printf '{"schemaVersion":2,"manifests":[{"mediaType":"application/vnd.oci.image.manifest.v1+json","digest":"sha256:%s","size":%s,"annotations":{"org.opencontainers.image.ref.name":"image"}}]}' \
    "$m" "$(stat -c %s "$LAYOUT_M")" > "$layout/index.json"
printf '%s' "${PODMAN_DIGEST:-sha256:$m}" > "$df"
SH
# skopeo copy … --digestfile F oci:<layout>:image docker://…  → uploads the
#   manifest the layout's index names (kept at $UPLOADED)
# skopeo inspect [--format …] [--config] --raw docker://…   → the published
#   image ($PUB_M / $PUB_C at $PUB_DIGEST, :$PUB_TAG resolving to it), else
#   the read-back of what was uploaded
cat > "$W/bin/skopeo" <<'SH'
#!/usr/bin/env bash
cmd="$1"; shift; df=""; src=""; ref=""; cfg=0; fmt=0
while [ $# -gt 0 ]; do
    case "$1" in
        --digestfile) df="$2"; shift 2 ;;
        --format) fmt=1; shift 2 ;;
        --config) cfg=1; shift ;;
        oci:*) src="${1#oci:}"; src="${src%:image}"; shift ;;
        docker://*) ref="${1#docker://}"; shift ;;
        *) shift ;;
    esac
done
case "$cmd" in
    copy)
        echo "copy $ref" >> "$LOG"
        d="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["manifests"][0]["digest"])' "$src/index.json")"
        # A layer blob the layout lacks must already be in the registry
        # ($REG_HAS: '*' for every blob, else a list), or the copy fails the
        # way skopeo does, on the missing file.
        for b in $(python3 -c 'import json,sys; print(" ".join(l["digest"] for l in json.load(open(sys.argv[1]))["layers"]))' "$src/blobs/sha256/${d#sha256:}"); do
            [ -e "$src/blobs/sha256/${b#sha256:}" ] && continue
            [ "$REG_HAS" = "*" ] || [[ " $REG_HAS " == *" $b "* ]] && continue
            echo "skopeo: open $src/blobs/sha256/${b#sha256:}: no such file or directory" >&2; exit 1
        done
        cp "$src/blobs/sha256/${d#sha256:}" "$UPLOADED"
        printf '%s' "${COPY_DIGEST:-$d}" > "$df" ;;
    inspect)
        echo "inspect $ref" >> "$LOG"
        case "$ref" in
            *"@$PUB_DIGEST") [ "$cfg" = 1 ] && cat "$PUB_C" || cat "$PUB_M" ;;
            *":$PUB_TAG") [ "$fmt" = 1 ] && echo "$PUB_DIGEST" || cat "$PUB_M" ;;
            *) cat "${READBACK:-$UPLOADED}" ;;
        esac ;;
esac
SH
printf '#!/bin/sh\necho "$1" >> "$SLEEPS"\n' > "$W/bin/sleep"
chmod +x "$W/bin/podman" "$W/bin/skopeo" "$W/bin/sleep"
echo '{"auths":{}}' > "$W/auth.json"
printf '{"rootfs":{"type":"layers","diff_ids":[]}}' > "$W/config"

# push <authfile> [<published>] → exit code; digest file at $W/out.digest
push() {
    rm -f "$W/out.digest" "$W/uploaded"; : > "$W/log"; : > "$W/sleeps"
    PATH="$W/bin:$PATH" LOG="$W/log" PUSH_WORKDIR="$W/work" UPLOADED="$W/uploaded" \
        SLEEPS="$W/sleeps" REG_HAS="${REG_HAS-*}" \
        LAYOUT_M="${LAYOUT_M:-$W/manifest}" LAYOUT_C="${LAYOUT_C:-$W/config}" \
        PUB_M="${PUB_M:-$W/manifest}" PUB_C="${PUB_C:-$W/config}" \
        PUB_DIGEST="${PUB_DIGEST:-none}" PUB_TAG="${PUB_TAG:-none}" \
        PODMAN_DIGEST="${PODMAN_DIGEST:-}" COPY_DIGEST="${COPY_DIGEST:-}" READBACK="${READBACK:-}" \
        "$PUSH" local/img:tag "${DEST:-registry.test/r:tag}" "$W/out.digest" "$@" > "$W/out" 2>&1
    echo $?
}
written() { [ -s "$W/out.digest" ] && cat "$W/out.digest" || echo NONE; }

is "everything agrees: exits 0" "$(push "$W/auth.json")" 0
is "…and writes the digest" "$(written)" "$D"
is "…and leaves no layout behind" "$(find "$W/work" -mindepth 1 | wc -l)" 0

is "no credentials file: refused" "$(push "$W/nonexistent")" 1
is "…before any upload" "$(wc -l < "$W/log")" 0
is "…and writes no digest" "$(written)" NONE

PODMAN_DIGEST="not-a-digest"
is "podman writes no usable digest: refused" "$(push "$W/auth.json")" 1
is "…before any upload" "$(wc -l < "$W/log")" 0
is "…and writes no digest" "$(written)" NONE
unset PODMAN_DIGEST

COPY_DIGEST="$OTHER"
is "the registry reports a different digest than the layout holds: refused" "$(push "$W/auth.json")" 1
is "…and writes no digest" "$(written)" NONE
unset COPY_DIGEST

printf '{"schemaVersion":2,"layers":[{}]}' > "$W/other-manifest"
READBACK="$W/other-manifest"
is "the tag reads back as other bytes: refused" "$(push "$W/auth.json")" 1
is "…and writes no digest" "$(written)" NONE
grep -q 'resolves to sha256:' "$W/out"; is "…saying what it resolved to" "$?" 0
unset READBACK

echo "── published content keeps its published blob ──"
# img <name> <diff:blob:size>... → $W/<name>.m and $W/<name>.c; a single
# letter becomes sha256:<64 of it>. The published layers carry zstd:chunked
# annotations, so a reused descriptor must arrive with them.
img() {
    local name="$1"; shift
    python3 - "$W/$name" "$@" <<'PY'
import json, sys
out, specs = sys.argv[1], sys.argv[2:]
layers, diffs = [], []
for s in specs:
    d, g, n, *mt = s.split(":")
    diffs.append("sha256:" + d * 64)
    layer = {"mediaType": "application/vnd.oci.image.layer.v1.tar+" + (mt[0] if mt else "zstd"),
             "digest": "sha256:" + g * 64, "size": int(n)}
    if out.endswith("pub"):
        layer["annotations"] = {"io.github.containers.zstd-chunked.manifest-position": "1:2:3:1"}
    layers.append(layer)
config = json.dumps({"rootfs": {"type": "layers", "diff_ids": diffs}}).encode()
import hashlib
json.dump({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
           "config": {"mediaType": "application/vnd.oci.image.config.v1+json",
                      "digest": "sha256:" + hashlib.sha256(config).hexdigest(), "size": len(config)},
           "layers": layers}, open(out + ".m", "w"))
open(out + ".c", "wb").write(config)
PY
}
digest() { echo "sha256:$(sha256sum < "$1" | cut -d' ' -f1)"; }
uploaded_layers() {   # digest of each uploaded layer, one line
    python3 -c 'import json,sys; print(" ".join(l["digest"][7:8] for l in json.load(open(sys.argv[1]))["layers"]))' "$W/uploaded"
}
img pub a:1:100 b:2:200 c:3:300                 # what the registry already has
img fresh a:1:100 b:9:190 c:3:300 z:6:60        # b recompressed to other bytes, z new
export LAYOUT_M="$W/fresh.m" LAYOUT_C="$W/fresh.c" PUB_M="$W/pub.m" PUB_C="$W/pub.c"
PUB_DIGEST="$(digest "$W/pub.m")"; export PUB_DIGEST PUB_TAG=core

is "a published image by digest: exits 0" "$(push "$W/auth.json" "registry.test/r@$PUB_DIGEST")" 0
is "…the recompressed layer goes up under its PUBLISHED blob; new content stays new" "$(uploaded_layers)" "1 2 3 6"
python3 -c 'import json,sys; l=json.load(open(sys.argv[1]))["layers"][1]; sys.exit(0 if l.get("annotations") and l["size"]==200 else 1)' "$W/uploaded"
is "…with the published descriptor verbatim (size, zstd:chunked annotations)" "$?" 0
is "…and the digest written is the manifest that was uploaded" "$(written)" "$(digest "$W/uploaded")"
grep -q "layer 1 (sha256:$(printf 'b%.0s' {1..64})) is already published as sha256:$(printf '2%.0s' {1..64})" "$W/out"
is "…saying which layer, and which blob it kept" "$?" 0

is "a published image by tag: resolved to its digest, same result" "$(push "$W/auth.json" registry.test/r:core)/$(uploaded_layers)" "0/1 2 3 6"

LAYOUT_M="$W/pub.m" LAYOUT_C="$W/pub.c"
is "nothing to swap: the manifest podman wrote is uploaded unchanged" "$(push "$W/auth.json" "registry.test/r@$PUB_DIGEST")/$(written)" "0/$PUB_DIGEST"
LAYOUT_M="$W/fresh.m" LAYOUT_C="$W/fresh.c"

img gz a:1:100 b:9:190:gzip c:3:300
LAYOUT_M="$W/gz.m" LAYOUT_C="$W/gz.c"
is "another media type is not swapped (a deliberate format change stays visible to the gate)" "$(push "$W/auth.json" "registry.test/r@$PUB_DIGEST")/$(uploaded_layers)" "0/1 9 3"
LAYOUT_M="$W/fresh.m" LAYOUT_C="$W/fresh.c"

is "no published image named: this compression goes up as it is" "$(push "$W/auth.json")/$(uploaded_layers)" "0/1 9 3 6"

is "a published image in ANOTHER repository: refused" "$(push "$W/auth.json" "registry.test/other@$PUB_DIGEST")" 1
is "…before any upload" "$(grep -c '^copy' "$W/log")/$(written)" "0/NONE"

cp "$W/pub.m" "$W/tampered.m"; printf ' ' >> "$W/tampered.m"
is "a published manifest that does not match its digest: refused" "$(PUB_M="$W/tampered.m" push "$W/auth.json" "registry.test/r@$PUB_DIGEST")" 1
is "…before any upload" "$(grep -c '^copy' "$W/log")/$(written)" "0/NONE"
cp "$W/pub.c" "$W/tampered.c"; printf ' ' >> "$W/tampered.c"
is "a published config that does not match the manifest: refused" "$(PUB_C="$W/tampered.c" push "$W/auth.json" "registry.test/r@$PUB_DIGEST")" 1
is "…before any upload" "$(grep -c '^copy' "$W/log")/$(written)" "0/NONE"
is "a published tag that does not resolve: refused" "$(PUB_TAG=other push "$W/auth.json" registry.test/r:core)" 1

# The destination's repository is everything before the tag on the LAST path
# component: a registry port is not a tag.
is "a destination on a registry with a port: exits 0" "$(DEST=registry.test:5000/r:tag push "$W/auth.json" "registry.test:5000/r@$PUB_DIGEST")/$(uploaded_layers)" "0/1 2 3 6"
is "a destination without a tag is refused, not misread as repository 'host'" "$(DEST=registry.test:5000/r push "$W/auth.json" "registry.test:5000/r@$PUB_DIGEST")" 1
grep -q 'is not host/repository:tag' "$W/out"; is "a tagless destination: …refused as not host/repository:tag" "$?" 0
is "…before any upload" "$(grep -c '^copy' "$W/log")/$(written)" "0/NONE"

# The registry does not hold a blob the swap pointed at: the copy fails on
# the missing file, and push-image says what that file is.
is "a swapped blob the registry does not hold: refused" "$(REG_HAS="" push "$W/auth.json" "registry.test/r@$PUB_DIGEST")" 1
grep -q "1 layer(s) reference a published blob the layout does not hold (sha256:$(printf '2%.0s' {1..64}) )" "$W/out"
is "…naming the blob, not just the missing file" "$?" 0
is "…after three attempts, writing no digest" "$(grep -c '^copy' "$W/log")/$(tr '\n' ' ' < "$W/sleeps")/$(written)" "3/30 60 /NONE"

# The same content at two positions under two published blobs: each position
# keeps the blob published AT that position.
img duppub a:1:100 x:5:50 a:2:100
img dupnew a:8:100 x:5:50 a:9:100
is "content published twice keeps the blob published at its own position" \
    "$(LAYOUT_M="$W/dupnew.m" LAYOUT_C="$W/dupnew.c" PUB_M="$W/duppub.m" PUB_C="$W/duppub.c" PUB_DIGEST="$(digest "$W/duppub.m")" \
       push "$W/auth.json" "registry.test/r@$(digest "$W/duppub.m")")/$(uploaded_layers)" "0/1 5 2"
img dupmoved x:5:50 a:8:100 a:9:100
is "…and where positions differ, a blob published for that content" \
    "$(LAYOUT_M="$W/dupmoved.m" LAYOUT_C="$W/dupmoved.c" PUB_M="$W/duppub.m" PUB_C="$W/duppub.c" PUB_DIGEST="$(digest "$W/duppub.m")" \
       push "$W/auth.json" "registry.test/r@$(digest "$W/duppub.m")")/$(uploaded_layers)" "0/5 1 2"
unset LAYOUT_M LAYOUT_C PUB_M PUB_C PUB_DIGEST PUB_TAG

echo "── replayed: main run 50345257571's layer 80 ──"
# Real descriptors (tests/fixtures/push-image-50345257571/README.md): the
# built layer 80 is 4335 bytes, the published one 4348, same diff_id.
F=tests/fixtures/push-image-50345257571
is "the failed build's layers 79-81 against core's: exits 0" \
    "$(LAYOUT_M="$F/built.manifest.json" LAYOUT_C="$F/built.config.json" PUB_M="$F/core.manifest.json" PUB_C="$F/core.config.json" \
       PUB_DIGEST="$(digest "$F/core.manifest.json")" push "$W/auth.json" "registry.test/r@$(digest "$F/core.manifest.json")")" 0
python3 - "$W/uploaded" "$F/core.manifest.json" <<'PY'
import json, sys
up, core = (json.load(open(f))["layers"] for f in sys.argv[1:])
sys.exit(0 if up == core else 1)
PY
is "…every layer goes up with core's descriptor, byte for byte (layer 80: 4348, not 4335)" "$?" 0

is "the work directory is cleaned up after failures too" "$(find "$W/work" -mindepth 1 | wc -l)" 0

echo "── wired into build-image.yml ──"
# The two push steps, executed: `sudo` runs the command as is, and a stub
# files/scripts/push-image (in a scratch checkout) records its arguments.
WF="$(realpath "${WORKFLOW:-.github/workflows/build-image.yml}")"   # WORKFLOW=<file> checks another revision
python3 - "$WF" "$W" <<'PY' || { echo "FATAL: could not extract the push steps"; exit 1; }
import re, sys
wf, w = sys.argv[1:]
lines = open(wf, encoding="utf-8").read().splitlines()
for key, name in (("base", "Push base + capture digest"), ("image", "Push the image + capture digest")):
    starts = [i for i, l in enumerate(lines) if l == "      - name: " + name]
    if len(starts) != 1:
        sys.exit(f"{name}: {len(starts)} matches")
    i = starts[0] + 1; env = ""; body = []; mode = None
    while i < len(lines) and not re.match(r"^      - name:|^  \S", lines[i]):
        l = lines[i]; i += 1
        if l.startswith("        run: |"):
            mode = "run"; continue
        m = re.match(r"^          ALLOW_LAYER_DIGEST_CHANGE: (.*)$", l)
        if m and mode is None:
            env = m.group(1)
        if mode == "run":
            if l.strip() and not l.startswith("          "):
                break
            body.append(l[10:])
    run = "\n".join(body) + "\n"
    run = run.replace("${{ github.sha }}", "0123abc").replace(
        "${{ steps.core.outputs.digest }}", "sha256:" + "c" * 64).replace("/tmp/", w + "/tmp/")
    if "${{" in run:
        sys.exit(f"{name}: an expression this test does not resolve")
    open(f"{w}/{key}.allow", "w").write(env)
    open(f"{w}/{key}.step", "w").write(run)
PY
mkdir -p "$W/step/files/scripts" "$W/tmp" "$W/stepbin"
printf '#!/bin/sh\nprintf "%%s\\n" "$@" > "$ARGS"; echo "sha256:%s" > "$3"\n' "$(printf 'd%.0s' {1..64})" > "$W/step/files/scripts/push-image"
printf '#!/bin/sh\nexec "$@"\n' > "$W/stepbin/sudo"
printf '#!/bin/sh\ncat >/dev/null; exit 0\n' > "$W/stepbin/podman"
printf '#!/bin/sh\nexit 0\n' > "$W/stepbin/skopeo"
chmod +x "$W/step/files/scripts/push-image" "$W/stepbin/"*
step() {   # step <base|image> <allow> → the arguments push-image got, one per line
    ( cd "$W/step" && PATH="$W/stepbin:$PATH" ARGS="$W/args" IMAGE=registry.test/r TAG_BASE=base \
        REGISTRY=registry.test GHCR_USER=u GHCR_TOKEN=t RUNNER_TEMP="$W/tmp" GITHUB_OUTPUT="$W/tmp/out" \
        ALLOW_LAYER_DIGEST_CHANGE="$2" bash --noprofile --norc -eo pipefail "$W/$1.step" ) > "$W/step.out" 2>&1 || echo "STEP-FAILED"
    sed -n 5p "$W/args"; echo "args=$(wc -l < "$W/args")"
}
for k in base image; do
    case "$(cat "$W/$k.allow")" in
        *"github.event_name == 'workflow_dispatch' && inputs.allow_layer_digest_change"*) is "$k push: the opt-out is a dispatch input only" ok ok ;;
        *) is "$k push: the opt-out is a dispatch input only" "$(cat "$W/$k.allow")" "dispatch-gated" ;;
    esac
done
is "base pushes against the core it was built FROM, by digest" "$(step base false | tr '\n' ' ')" "registry.test/r@sha256:$(printf 'c%.0s' {1..64}) args=5 "
is "the image pushes against the published :rime its gate reads" "$(step image false | tr '\n' ' ')" "registry.test/r:rime args=5 "
is "base with allow_layer_digest_change: no published image, so nothing is swapped" "$(step base true | tr '\n' ' ')" "args=4 "
grep -q "::warning::allow_layer_digest_change is ON: base goes up under this run's own compression" "$W/step.out"; is "…and it says so" "$?" 0
is "the image with allow_layer_digest_change: nothing is swapped" "$(step image true | tr '\n' ' ')" "args=4 "

echo
echo "test-push-image: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
