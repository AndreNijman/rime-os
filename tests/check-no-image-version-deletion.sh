#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  check-no-image-version-deletion.sh — no workflow may delete published image
#  versions.
#
#  A published netinstall ISO downloads a pinned DIGEST, and a machine that goes
#  back to an earlier release pulls one too. Once a tag moves on, the old digest
#  is untagged, so a "delete untagged versions" step would break every ISO in
#  the wild at its first pull and take away the way back.
#
#  This was an assertion in installer/test-installer.sh, which runs only when a
#  change selects the installer jobs. A change to another workflow does not, so
#  the change that could do the damage skipped the check. It now runs in the job
#  that always runs.
#
#  Every run first plants workflows that delete a version and requires each to
#  be found, so a pattern that matches nothing cannot pass.
#
#  Usage: tests/check-no-image-version-deletion.sh [path/to/.github]
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

ROOT="${1:-.github}"
WORK="$(mktemp -d)" || exit 1
trap 'rm -rf "$WORK"' EXIT

passed=0
failed=0
ok()  { passed=$((passed + 1)); echo "PASS: $1"; }
bad() { failed=$((failed + 1)); echo "FAIL: $1"; }

# Prints each line that deletes a version. Returns 0 when there is one, 1 when
# there is none and 2 when there was nothing to read.
deletions() {
    local files=() hits
    mapfile -d '' -t files < <(find "$1" -type f \( -name '*.yml' -o -name '*.yaml' \) -print0 2>/dev/null)
    [ "${#files[@]}" -gt 0 ] || return 2
    # Comment lines are skipped: explaining why deletion is dangerous is not
    # deletion.
    hits=$(grep -HnE 'delete-package-versions|/packages/container/[^[:space:]]*/versions/|(-X|--method)[[:space:]]+DELETE[^#]*packages' "${files[@]}" \
        | grep -vE '^[^:]+:[0-9]+:[[:space:]]*#')
    [ -n "$hits" ] || return 1
    printf '%s\n' "$hits"
}

# plant <name> <wanted return code> <file> <line>: a tree with one workflow.
plant() {
    local d="$WORK/$1" rc
    mkdir -p "$d/$(dirname "$3")"
    printf 'jobs:\n  x:\n    steps:\n%s\n' "$4" > "$d/$3"
    deletions "$d" >/dev/null
    rc=$?
    if [ "$rc" -eq "$2" ]; then ok "planted: $1"; else bad "planted: $1 (want $2, got $rc)"; fi
}
plant 'the clean-up action is found' 0 workflows/a.yml \
    '      - uses: actions/delete-package-versions@v5'
plant 'an API call that deletes one version is found' 0 workflows/a.yml \
    "      - run: gh api --method DELETE /user/packages/container/rime/versions/123"
plant 'the same call split over two lines is found' 0 workflows/a.yml \
    "      - run: |
          gh api -X DELETE \\
            \"/user/packages/container/rime/versions/\$id\""
plant 'deleting the whole package is found' 0 workflows/a.yml \
    '      - run: gh api -X DELETE /user/packages/container/rime'
plant 'a .yaml workflow is read' 0 workflows/a.yaml \
    '      - uses: actions/delete-package-versions@v5'
plant 'a composite action is read' 0 actions/clean/action.yml \
    '      - uses: actions/delete-package-versions@v5'
plant 'a comment about deletion is not deletion' 1 workflows/a.yml \
    '      # never add a delete-package-versions step'

found=$(deletions "$ROOT")
case $? in
    1) ok "no workflow or action under $ROOT deletes published image versions" ;;
    0) bad "published image versions would be deleted, and with them the way back:"
       printf '%s\n' "$found" | sed 's/^/      | /' ;;
    *) bad "no workflow files found under $ROOT" ;;
esac

echo
echo "$passed passed, $failed failed"
[ "$failed" -eq 0 ]
