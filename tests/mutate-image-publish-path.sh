#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  mutate-image-publish-path.sh — prove the image publish path's tests can fail.
#
#  tests/test-image-promotion.sh, tests/test-check-layer-reuse.sh and
#  tests/test-push-image.sh guard what moves the names installed machines
#  follow, the update-size gate and its override, and the digest that gets
#  signed. A suite that has never been seen to go red is a suite nobody has
#  checked, so each mutant here removes ONE protection from a temporary copy of
#  build-image.yml, check-layer-reuse or push-image, runs the suite against
#  that copy, and requires a NAMED assertion to fail.
#
#  The working tree is never written: every mutant is a copy under mktemp, and
#  every substitution must match exactly once or the mutant is reported as
#  stale (the protection moved, so the mutant no longer tests anything).
#
#  Usage: tests/mutate-image-publish-path.sh
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2
WF=.github/workflows/build-image.yml
W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT INT TERM
killed=0; bad=0

# mutate <id> <source> <old> <new> [<old> <new>]… → $W/<id>, or a STALE
# report. Pairs apply in order, each to the result of the one before.
mutate() {
    python3 - "$W/$1" "$@" <<'PY'
import os, sys
dst, _id, src, *pairs = sys.argv[1:]
s = open(src, encoding="utf-8").read()
for old, new in zip(pairs[::2], pairs[1::2]):
    n = s.count(old)
    if n != 1:
        sys.exit(f"the text to mutate occurs {n} times: {old[:60]!r}")
    s = s.replace(old, new)
open(dst, "w", encoding="utf-8").write(s)
os.chmod(dst, os.stat(src).st_mode)   # push-image is run directly
PY
}

# expect <id> <assertion that must go red> <command…>
expect() {
    local id="$1" name="$2"; shift 2
    "$@" > "$W/$id.out" 2>&1
    if grep -qF -- "FAIL $name" "$W/$id.out"; then
        echo "  killed   $id — by \"$name\""; killed=$((killed + 1))
    else
        echo "  SURVIVED $id — \"$name\" did not fail"; bad=$((bad + 1))
        sed 's/^/      /' "$W/$id.out" | grep -E 'FAIL|passed' | head -5
    fi
}

# run <id> <source> <old> <new> <assertion> <test…>; the mutant's path is
# appended to the test command, or exported as WORKFLOW / CHECK when the test
# takes it that way (a leading WORKFLOW= or CHECK= word). Extra substitution
# pairs, when a mutant needs two edits, go in the array MORE.
MORE=()
run() {
    local id="$1" src="$2" old="$3" new="$4" name="$5"; shift 5
    if ! mutate "$id" "$src" "$old" "$new" "${MORE[@]}" 2> "$W/$id.err"; then
        MORE=()
        echo "  STALE    $id — $(cat "$W/$id.err")"; bad=$((bad + 1)); return
    fi
    MORE=()
    case "$1" in
        WORKFLOW=) shift; expect "$id" "$name" env WORKFLOW="$W/$id" "$@" ;;
        CHECK=)    shift; expect "$id" "$name" env CHECK="$W/$id" "$@" ;;
        *)         expect "$id" "$name" "$@" "$W/$id" ;;
    esac
}

echo "── promotion (tests/test-image-promotion.sh) ──"
run tracked-parallel "$WF" \
    'for f in $FLAVORS; do
            promote "$f" || {' \
    'each promote $FLAVORS
          for f in ""; do
            true || {' \
    ':gaming-nvidia (after it) was not attempted' ./tests/test-image-promotion.sh
run readback-no-retry "$WF" \
    "skopeo inspect --retry-times 3 --authfile \"\$auth\" --format '{{.Digest}}' \"docker://\$OLD_IMAGE:\$1\"" \
    "skopeo inspect --authfile \"\$auth\" --format '{{.Digest}}' \"docker://\$OLD_IMAGE:\$1\"" \
    'registry reads without --retry-times' ./tests/test-image-promotion.sh
run assert-skipped-on-failure "$WF" \
    "      - name: Assert every published tag resolves to this digest
        if: \${{ always() && " \
    "      - name: Assert every published tag resolves to this digest
        if: \${{ " \
    'the assert step is not wired to run after a failed promotion' ./tests/test-image-promotion.sh
run base-digest-checked-late "$WF" \
    '            || { echo "::error::no base digest from the base job ('"'"'$BASE_DIGEST'"'"'); no floating name moved"; exit 1; }' \
    '            || true' \
    'no floating name was written' ./tests/test-image-promotion.sh
run edge-prefix-unnamed "$WF" \
    '            echo "::error::tag :edge was not moved to $digest. Moved before it:$moved (every tracked name). The read-back steps list every name'"'"'s digest."' \
    '            echo "::error::edge failed"' \
    'the error says every tracked name moved before it' ./tests/test-image-promotion.sh
run promote-login-falls-through "$WF" \
    'after 3 attempts"; exit 1; }
            sleep $(( attempt * 10 ))
          done
          digest="${{ steps.push.outputs.digest }}"
          promote() {' \
    'after 3 attempts"; break; }
            sleep $(( attempt * 10 ))
          done
          digest="${{ steps.push.outputs.digest }}"
          promote() {' \
    'promote: after three attempts, backing off 10 s then 20 s, it touched nothing' ./tests/test-image-promotion.sh
run assert-login-falls-through "$WF" \
    'after 3 attempts"; exit 1; }
            sleep $(( attempt * 10 ))
          done
          r="$RUNNER_TEMP/readback"' \
    'after 3 attempts"; break; }
            sleep $(( attempt * 10 ))
          done
          r="$RUNNER_TEMP/readback"' \
    'assert: after three attempts, backing off 10 s then 20 s, it touched nothing' ./tests/test-image-promotion.sh
run fleet-creds-on-argv "$WF" \
    "            ( skopeo inspect --retry-times 3 --authfile \"\$auth\" --format '{{.Digest}}' \"docker://\$n\" 2>/dev/null \\" \
    "            ( skopeo inspect --retry-times 3 --creds \"\$GHCR_USER:\$GHCR_TOKEN\" --format '{{.Digest}}' \"docker://\$n\" 2>/dev/null \\" \
    "credentials on skopeo's command line" ./tests/test-image-promotion.sh

echo "── the update-size gate (tests/test-check-layer-reuse.sh) ──"
run missing-layer-overridable files/scripts/check-layer-reuse \
    '        rc = NOT_ON_PARENT' '        rc = RECOMPRESSED' \
    'base missing a core layer is refused, as not built on core (3)' CHECK= ./tests/test-check-layer-reuse.sh
# The prefix check reverted to set membership: every core layer present,
# anywhere in base, would pass.
run prefix-as-set files/scripts/check-layer-reuse \
    "if i >= len(head) or head[i] != want]" \
    "if want not in [d for d, _, _ in new]]" \
    "base with its own layer before core's is refused (3)" CHECK= ./tests/test-check-layer-reuse.sh
# The empty-list guard removed: a core with no layers would pass vacuously.
run empty-core-passes files/scripts/check-layer-reuse \
    'if not isinstance(layers, list) or not layers:' \
    'if not isinstance(layers, list):' \
    "a core with no layers is unusable, not a pass (2)" CHECK= ./tests/test-check-layer-reuse.sh
# "Nothing shared" decided by blobs instead of content: a compressor change
# that moved every core blob would be 3, which the override can never pass.
run all-recompressed-is-3 files/scripts/check-layer-reuse \
    '    if not reused and not require_prefix:' \
    '    if not reused and require_prefix:
        rc = NOT_ON_PARENT
    if not reused and not require_prefix:' \
    'base with EVERY core layer recompressed is 10, not 3 (content decides)' CHECK= ./tests/test-check-layer-reuse.sh
# The catch-all removed: an error no shape check anticipates leaves Python's
# own exit 1.
run crash-handler-removed files/scripts/check-layer-reuse \
    '    except Exception as exc:  # noqa: BLE001' \
    '    except ZeroDivisionError as exc:  # noqa: BLE001' \
    "an error no check anticipates is unusable (2), not Python's 1" CHECK= ./tests/test-check-layer-reuse.sh
run override-not-dispatch-only "$WF" \
    "      - name: Base inherits every core blob unchanged
        env:
          ALLOW_LAYER_DIGEST_CHANGE: \${{ github.event_name == 'workflow_dispatch' && inputs.allow_layer_digest_change }}" \
    "      - name: Base inherits every core blob unchanged
        env:
          ALLOW_LAYER_DIGEST_CHANGE: \${{ inputs.allow_layer_digest_change }}" \
    'base gate: the override is a dispatch input only' WORKFLOW= ./tests/test-check-layer-reuse.sh
# The base gate's verdict, made to take the override for any failure but
# unusable input. The step that precedes "Sign base" makes the context unique.
MORE=('if [ "$rc" = 10 ] && [ "$ALLOW_LAYER_DIGEST_CHANGE" = true ]; then
            echo "::warning::update-size gate FAILED and was overridden (allow_layer_digest_change; $who): every layer named above is a new download for every machine"
            echo "**Gate overridden** by \`allow_layer_digest_change\` ($who): every layer named in this step'"'"'s log is a new download for every machine." >> "$GITHUB_STEP_SUMMARY"
          elif [ "$rc" != 0 ]; then
            exit "$rc"
          elif [ "$ALLOW_LAYER_DIGEST_CHANGE" = true ]; then
            echo "allow_layer_digest_change was set and not needed: the gate passed on its own"
            echo "(\`allow_layer_digest_change\` was set; not needed, the gate passed.)" >> "$GITHUB_STEP_SUMMARY"
          fi

      - name: Sign base (cosign keyless)' 'if [ "$rc" != 0 ] && [ "$rc" != 2 ] && [ "$ALLOW_LAYER_DIGEST_CHANGE" = true ]; then
            echo "**Gate overridden**" >> "$GITHUB_STEP_SUMMARY"
          elif [ "$rc" != 0 ]; then
            exit "$rc"
          fi

      - name: Sign base (cosign keyless)')
run override-any-failure "$WF" \
    '      - name: Base inherits every core blob unchanged' \
    '      - name: Base inherits every core blob unchanged' \
    'base gate step: a base missing a core layer fails WITH the override (3)' WORKFLOW= ./tests/test-check-layer-reuse.sh
# The image's signature moved in front of its gate.
MORE=('      - name: Published content keeps its published blobs
        if:' '      - name: Sign the image (cosign keyless)
        if: ${{ steps.push.outputs.digest != '"''"' }}
        run: |
          cosign sign --yes "$IMAGE@${{ steps.push.outputs.digest }}"

      - name: Published content keeps its published blobs
        if:')
run gate-after-signature "$WF" \
    '      - name: Sign the image (cosign keyless)
        if: ${{ steps.push.outputs.digest != '"''"' }}
        run: |
          cosign sign --yes "$IMAGE@${{ steps.push.outputs.digest }}"
' '' \
    'image: push, then the gate, then the signature' WORKFLOW= ./tests/test-check-layer-reuse.sh
# The override's admitted code put back to 1, which is also what a Python crash
# exits with. Once per gate step; each step's comparison line is unique by the
# files it compares.
run override-admits-1-base "$WF" \
    '"$d/base.m" "$d/base.c" "$d/core.m" "$d/core.c" || rc=$?
          if [ "$rc" = 10 ]' \
    '"$d/base.m" "$d/base.c" "$d/core.m" "$d/core.c" || rc=$?
          if [ "$rc" = 1 ]' \
    'base gate step: …and the override lets it through, recorded' WORKFLOW= ./tests/test-check-layer-reuse.sh
run override-admits-1-image "$WF" \
    '"$d/new.m" "$d/new.c" "$d/prev.m" "$d/prev.c" || rc=$?
          if [ "$rc" = 10 ]' \
    '"$d/new.m" "$d/new.c" "$d/prev.m" "$d/prev.c" || rc=$?
          if [ "$rc" = 1 ]' \
    'image gate step: …and the override lets it through' WORKFLOW= ./tests/test-check-layer-reuse.sh
# The override widened to admit Python's own exit 1 as well as 10: the original
# defect, a crash before run() passing as "recompressed".
run override-also-admits-1-base "$WF" \
    '"$d/base.m" "$d/base.c" "$d/core.m" "$d/core.c" || rc=$?
          if [ "$rc" = 10 ]' \
    '"$d/base.m" "$d/base.c" "$d/core.m" "$d/core.c" || rc=$?
          if [ "$rc" = 10 ] || [ "$rc" = 1 ]' \
    'base gate step: a checker that exits 1 fails WITH the override (1)' WORKFLOW= ./tests/test-check-layer-reuse.sh
run override-also-admits-1-image "$WF" \
    '"$d/new.m" "$d/new.c" "$d/prev.m" "$d/prev.c" || rc=$?
          if [ "$rc" = 10 ]' \
    '"$d/new.m" "$d/new.c" "$d/prev.m" "$d/prev.c" || rc=$?
          if [ "$rc" = 10 ] || [ "$rc" = 1 ]' \
    'image gate step: a checker that exits 1 fails WITH the override (1)' WORKFLOW= ./tests/test-check-layer-reuse.sh
# A login that never succeeds falls through to an unauthenticated check.
run gate-login-falls-through "$WF" \
    'pass unchecked"; exit 1; }
            sleep $(( attempt * 10 ))
          done
          d="$RUNNER_TEMP/reuse"; mkdir -p "$d"
          new=' \
    'pass unchecked"; break; }
            sleep $(( attempt * 10 ))
          done
          d="$RUNNER_TEMP/reuse"; mkdir -p "$d"
          new=' \
    'image gate step: after three attempts, backing off 10 s then 20 s, it read nothing' WORKFLOW= ./tests/test-check-layer-reuse.sh
run gate-keeps-credentials "$WF" \
    "          auth=\"\$RUNNER_TEMP/gate-auth.json\"
          trap 'rm -f \"\$auth\"' EXIT
          for attempt in 1 2 3; do
            printf '%s' \"\$GHCR_TOKEN\" | skopeo login --authfile \"\$auth\" -u \"\$GHCR_USER\" --password-stdin \"\$REGISTRY\" && break
            [ \"\$attempt\" = 3 ] && { echo \"::error::cannot log in to \$REGISTRY after 3 attempts; the gate refuses rather than pass unchecked\"; exit 1; }
            sleep \$(( attempt * 10 ))
          done
          d=\"\$RUNNER_TEMP/reuse\"; mkdir -p \"\$d\"
          skopeo inspect --retry-times 3 --authfile \"\$auth\" --raw \\
            \"docker://\$IMAGE@\${{ steps.push.outputs.digest }}\" > \"\$d/base.m\"" \
    "          auth=\"\$RUNNER_TEMP/gate-auth.json\"
          for attempt in 1 2 3; do
            printf '%s' \"\$GHCR_TOKEN\" | skopeo login --authfile \"\$auth\" -u \"\$GHCR_USER\" --password-stdin \"\$REGISTRY\" && break
            [ \"\$attempt\" = 3 ] && { echo \"::error::cannot log in to \$REGISTRY after 3 attempts; the gate refuses rather than pass unchecked\"; exit 1; }
            sleep \$(( attempt * 10 ))
          done
          d=\"\$RUNNER_TEMP/reuse\"; mkdir -p \"\$d\"
          skopeo inspect --retry-times 3 --authfile \"\$auth\" --raw \\
            \"docker://\$IMAGE@\${{ steps.push.outputs.digest }}\" > \"\$d/base.m\"" \
    'the gate removes its credentials file when it ends' WORKFLOW= ./tests/test-check-layer-reuse.sh

echo "── push-image (tests/test-push-image.sh) ──"
run no-readback-check files/scripts/push-image \
    '[ "$back" = "$want" ] \' 'true \' \
    'the tag reads back as other bytes: refused' ./tests/test-push-image.sh
run no-upload-check files/scripts/push-image \
    '[ "$got" = "$want" ] \' 'true \' \
    'the registry reports a different digest than the layout holds: refused' ./tests/test-push-image.sh

# The published-blob reuse (main run 50345257571).
run push-keeps-fresh-blob files/scripts/push-image \
    '    if have is None or have.get("digest") == desc.get("digest"):' \
    '    if True:' \
    '…the recompressed layer goes up under its PUBLISHED blob; new content stays new' ./tests/test-push-image.sh
run published-digest-unchecked files/scripts/push-image \
    '    if sha(raw) != digest:' '    if False:' \
    'a published manifest that does not match its digest: refused' ./tests/test-push-image.sh
run published-any-repository files/scripts/push-image \
    '        "$repo"@sha256:*) pin="${published#*@}" ;;' \
    '        *@sha256:*) pin="${published#*@}" ;;' \
    'a published image in ANOTHER repository: refused' ./tests/test-push-image.sh
MORE=('    key = (diff_id, desc.get("mediaType"))' '    key = diff_id'
      '    if aligned and (aligned[0], aligned[1].get("mediaType")) == key:' '    if aligned and aligned[0] == key:')
run published-any-media-type files/scripts/push-image \
    '    published.setdefault((diff_id, desc.get("mediaType")), desc)' \
    '    published.setdefault(diff_id, desc)' \
    'another media type is not swapped (a deliberate format change stays visible to the gate)' ./tests/test-push-image.sh
run base-push-without-core "$WF" \
    '          published="$IMAGE@${{ steps.core.outputs.digest }}"' \
    '          published=""' \
    'base pushes against the core it was built FROM, by digest' WORKFLOW= ./tests/test-push-image.sh
# allow_layer_digest_change must stop the swap, or there is no way left to
# replace a published blob.
run base-swaps-under-override "$WF" \
    '            published=""
          fi
          sudo files/scripts/push-image "$IMAGE:$TAG_BASE' \
    '            true
          fi
          sudo files/scripts/push-image "$IMAGE:$TAG_BASE' \
    'base with allow_layer_digest_change: no published image, so nothing is swapped' WORKFLOW= ./tests/test-push-image.sh
run image-swaps-under-override "$WF" \
    '            published=""
          fi
          sudo files/scripts/push-image "$IMAGE:rime' \
    '            true
          fi
          sudo files/scripts/push-image "$IMAGE:rime' \
    'the image with allow_layer_digest_change: nothing is swapped' WORKFLOW= ./tests/test-push-image.sh
run duplicates-first-occurrence files/scripts/push-image \
    '    if aligned and (aligned[0], aligned[1].get("mediaType")) == key:' \
    '    if False:' \
    'content published twice keeps the blob published at its own position' ./tests/test-push-image.sh
run destination-tag-unchecked files/scripts/push-image \
    '    [[ "$dest" == */* && "$last" == *:* && "$dest" != *@* ]] \' \
    '    true \' \
    'a tagless destination: …refused as not host/repository:tag' ./tests/test-push-image.sh
run missing-blob-unexplained files/scripts/push-image \
    '    [ -s "$work/swapped" ] && echo' '    false && echo' \
    '…naming the blob, not just the missing file' ./tests/test-push-image.sh

echo
echo "mutate-image-publish-path: $killed killed, $bad survived or stale"
[ "$bad" -eq 0 ]
