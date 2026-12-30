#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  check-netinstall-pin.sh — the tag that keeps a netinstall ISO installable is
#  written once, and names exactly the digest the ISO downloads.
#
#  A netinstall ISO downloads a pinned digest. pin-netinstall-image.yml gives
#  that digest a durable netinstall-<release> tag, so no clean-up removes it.
#  A tag that moved, or that names a re-encoded copy, protects nothing.
#
#  This runs the workflow's OWN steps against a fake registry. It was a text
#  search in installer/test-installer.sh, which a change to only that workflow
#  skipped, and which a workflow that overwrites a pin passed: the words it
#  looked for are also in the comments. It now runs in the job that always runs.
#
#  Every run also breaks a copy of the workflow in each way that matters and
#  requires the assertion written for it to fail.
#
#  Usage: tests/check-netinstall-pin.sh [path/to/pin-netinstall-image.yml]
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

WORKFLOW="${1:-.github/workflows/pin-netinstall-image.yml}"
[ -f "$WORKFLOW" ] || { echo "FATAL: no workflow file at $WORKFLOW"; exit 1; }
command -v python3 >/dev/null || { echo "FATAL: python3 is not installed"; exit 1; }

WORK="$(mktemp -d)" || exit 1
trap 'rm -rf "$WORK"' EXIT

passed=0
failed=0
ok()  { passed=$((passed + 1)); echo "PASS: $1"; }
bad() { failed=$((failed + 1)); echo "FAIL: $1"; }

# The fake registry is a directory with one file per tag, holding its digest.
# REGISTRY_DOWN makes every read fail for a reason other than "no such tag".
mkdir -p "$WORK/bin"
cat > "$WORK/bin/skopeo" <<'FAKE'
#!/usr/bin/env bash
cmd="$1"; shift
refs=(); keep=no
while [ $# -gt 0 ]; do
    case "$1" in
        --preserve-digests) keep=yes ;;
        --creds|--src-creds|--dest-creds|--format|--retry-times) shift ;;
        docker://*) refs+=("${1#docker://}") ;;
        *) echo "fake skopeo: unexpected argument '$1'" >&2; exit 64 ;;
    esac
    shift
done
case "$cmd" in
    inspect)
        [ -z "${REGISTRY_DOWN:-}" ] || { echo 'unauthorized: authentication required' >&2; exit 1; }
        tag="$REG/${refs[0]##*:}"
        [ -f "$tag" ] || { echo 'reading manifest: manifest unknown' >&2; exit 1; }
        cat "$tag" ;;
    copy)
        echo "${refs[*]}" >> "$REG.writes"
        if [ "$keep" = yes ]; then echo "${refs[0]##*@}"; else echo 'sha256:re-encoded'; fi > "$REG/${refs[1]##*:}" ;;
    *) echo "fake skopeo: unexpected command '$cmd'" >&2; exit 64 ;;
esac
FAKE
chmod +x "$WORK/bin/skopeo"

# extract <workflow> <step name prefix> <out>: the step's own `run:` block.
extract() {
    python3 - "$1" "$2" "$3" <<'PY'
import re
import sys

lines = open(sys.argv[1], encoding='utf-8').read().splitlines()
starts = [i for i, l in enumerate(lines) if l.strip().startswith('- name: ' + sys.argv[2])]
if len(starts) != 1:
    sys.exit("expected exactly one step named '%s…', found %d" % (sys.argv[2], len(starts)))
for i in range(starts[0] + 1, len(lines)):
    if re.match(r'^\s*- name:', lines[i]):
        sys.exit("step '%s…' has no 'run: |' block" % sys.argv[2])
    if re.match(r'^\s*run: \|\s*$', lines[i]):
        break
else:
    sys.exit("step '%s…' has no 'run: |' block" % sys.argv[2])
indent = len(lines[i]) - len(lines[i].lstrip()) + 2
body = []
for line in lines[i + 1:]:
    if line.strip() and len(line) - len(line.lstrip()) < indent:
        break
    body.append(line[indent:])
open(sys.argv[3], 'w', encoding='utf-8').write('\n'.join(body) + '\n')
PY
}

A="sha256:$(printf 'a%.0s' {1..64})"
B="sha256:$(printf 'b%.0s' {1..64})"

# run <step script> <digest>: the step, for release v1.2.3.
run() {
    env PATH="$WORK/bin:$PATH" REG="$REG" REGISTRY_DOWN="${DOWN:-}" \
        IMAGE=registry.invalid/image DIGEST="$2" RELEASE=v1.2.3 \
        GHCR_USER=u GHCR_TOKEN=t bash "$1" >/dev/null 2>&1
}
pin()    { cat "$REG/netinstall-v1.2.3" 2>/dev/null || echo none; }
fresh()  { rm -rf "$REG" "$REG.writes"; mkdir -p "$REG"; }
writes() { [ -f "$REG.writes" ] && echo yes || echo no; }

# judge <workflow>: prints the name of each assertion that does not hold.
judge() {
    local n rc
    REG="$WORK/reg"
    extract "$1" 'Tag it netinstall-<release>' "$WORK/tag.sh" || { echo no-step; return; }
    extract "$1" 'Read the tag back' "$WORK/read.sh" || { echo no-step; return; }
    sed -i "s|/tmp/inspect.err|$WORK/inspect.err|g" "$WORK/tag.sh"

    fresh; run "$WORK/tag.sh" "$A"; rc=$?
    [ "$rc $(pin)" = "0 $A" ] || echo new-pin-is-exact
    fresh; echo "$A" > "$REG/netinstall-v1.2.3"; run "$WORK/tag.sh" "$A"; rc=$?
    [ "$rc $(writes)" = '0 no' ] || echo same-pin-is-left-alone
    fresh; echo "$B" > "$REG/netinstall-v1.2.3"; run "$WORK/tag.sh" "$A"; rc=$?
    { [ "$rc" -ne 0 ] && [ "$(pin) $(writes)" = "$B no" ]; } || echo pin-is-never-moved
    fresh; DOWN=1 run "$WORK/tag.sh" "$A"; rc=$?
    { [ "$rc" -ne 0 ] && [ "$(writes)" = no ]; } || echo unreadable-registry-is-refused
    fresh; echo "$B" > "$REG/netinstall-v1.2.3"
    ! run "$WORK/read.sh" "$A" || echo wrong-pin-fails-the-read-back
    fresh; echo "$A" > "$REG/netinstall-v1.2.3"
    run "$WORK/read.sh" "$A" || echo right-pin-passes-the-read-back

    # The steps above are the only ones run here, so no other may write.
    n=$(grep -vE '^[[:space:]]*#' "$1" \
        | grep -cE '(skopeo|cosign|crane|oras|regctl)( image)? +(copy|cp|sync|tag)|(podman|docker|buildah)( image| manifest)? +push|imagetools +create')
    [ "$n" -eq 1 ] || echo one-command-writes
}

wrong=$(judge "$WORKFLOW")
for a in new-pin-is-exact same-pin-is-left-alone pin-is-never-moved \
         unreadable-registry-is-refused wrong-pin-fails-the-read-back \
         right-pin-passes-the-read-back one-command-writes; do
    if grep -qxE "$a|no-step" <<<"$wrong"; then bad "$a"; else ok "$a"; fi
done

# mutant <what> <assertion that must fail> <old text> <new text>
mutant() {
    local got
    python3 - "$WORKFLOW" "$WORK/mutant.yml" "$3" "$4" <<'PY' || { bad "mutant: $1 (its anchor has moved)"; return; }
import sys

s = open(sys.argv[1], encoding='utf-8').read()
if s.count(sys.argv[3]) != 1:
    sys.exit(1)
open(sys.argv[2], 'w', encoding='utf-8').write(s.replace(sys.argv[3], sys.argv[4]))
PY
    got=$(judge "$WORK/mutant.yml" | tr '\n' ' ')
    if [ "$got" = "$2 " ]; then ok "mutant: $1 fails $2"; else bad "mutant: $1 (want $2, got ${got:-nothing})"; fi
}
# The mutants need the step they break, so they run only on a sound workflow.
if [ -z "$wrong" ]; then
    # shellcheck disable=SC2016  # workflow text, not expansions
    {
    mutant 'an existing pin is overwritten' pin-is-never-moved \
        'if [ "$have" != MISSING ]; then' 'if false; then'
    mutant 'an unreadable registry counts as no pin' unreadable-registry-is-refused \
        "elif grep -q 'manifest unknown' /tmp/inspect.err; then" 'elif true; then'
    mutant 'the pin is a re-encoded copy' new-pin-is-exact \
        'skopeo copy --retry-times 3 --preserve-digests' 'skopeo copy --retry-times 3'
    mutant 'the read-back accepts any digest' wrong-pin-fails-the-read-back \
        'if [ "$got" != "$DIGEST" ]; then' 'if false; then'
    mutant 'another step writes the tag too' one-command-writes \
        '      - name: Read the tag back' \
        '      - name: Again
        run: skopeo copy "docker://$IMAGE@$DIGEST" "docker://$IMAGE:netinstall-$RELEASE"

      - name: Read the tag back'
    }
fi

echo
echo "$passed passed, $failed failed"
[ "$failed" -eq 0 ]
