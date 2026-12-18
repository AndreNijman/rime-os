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
# Usage: tests/test-push-image.sh [path/to/push-image]   (a mutant, to prove
# the cases can fail)
#
# Not covered: an upload that fails every attempt, because the script sleeps
# 30 s and 60 s between attempts; that path ends in the same `exit 1`.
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

# podman push … oci:<layout>:image --digestfile F   → layout dir + F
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
mkdir -p "$layout"; echo blob > "$layout/blob"
printf '%s' "${PODMAN_DIGEST}" > "$df"
SH
# skopeo copy … --digestfile F oci:… docker://…  /  skopeo inspect --raw docker://…
cat > "$W/bin/skopeo" <<'SH'
#!/usr/bin/env bash
cmd="$1"; shift; df=""
while [ $# -gt 0 ]; do
    case "$1" in --digestfile) df="$2"; shift 2 ;; *) shift ;; esac
done
case "$cmd" in
    copy) echo copy >> "$LOG"; printf '%s' "$COPY_DIGEST" > "$df" ;;
    inspect) cat "$READBACK" ;;
esac
SH
chmod +x "$W/bin/podman" "$W/bin/skopeo"
echo '{"auths":{}}' > "$W/auth.json"

# push <authfile> → exit code; digest file at $W/out.digest
push() {
    rm -f "$W/out.digest"; : > "$W/log"
    PATH="$W/bin:$PATH" LOG="$W/log" PUSH_WORKDIR="$W/work" \
        PODMAN_DIGEST="${PODMAN_DIGEST:-$D}" COPY_DIGEST="${COPY_DIGEST:-$D}" \
        READBACK="${READBACK:-$W/manifest}" \
        "$PUSH" local/img:tag registry.test/r:tag "$W/out.digest" "$1" > "$W/out" 2>&1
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

is "the work directory is cleaned up after failures too" "$(find "$W/work" -mindepth 1 | wc -l)" 0

echo
echo "test-push-image: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
