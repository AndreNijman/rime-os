#!/usr/bin/env bash
# installer/upload-offline-iso.sh against a bucket made of a folder: curl and aws are stubs, nothing leaves this computer.
# What the public address answers is the bucket's content unless a case says otherwise (HIDDEN, SERVES). What it has to hold: a run that failed after the upload can be started again, and no file is ever replaced.
set -u
cd "$(dirname "$0")/.." || exit 1
UP="$PWD/installer/upload-offline-iso.sh"
pass=0; fail=0
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin"
cat > "$T/bin/curl" <<'S'
#!/usr/bin/env bash
url="${!#}"; f="$HOST/${url#https://dl.invalid/}"
case " $* " in
  *" -r "*) printf %s "${RANGE:-206}" ;;
  *) n=$(cat "$HOST/../reads" 2>/dev/null || echo 0); echo $((n + 1)) > "$HOST/../reads"
     if [ "$n" -lt "${HIDDEN:-0}" ] || [ ! -f "$f" ]; then echo "curl: (22) The requested URL returned error: 404" >&2; exit 22; fi
     [ -z "${SERVES:-}" ] || { echo "$SERVES"; exit 0; }
     if [ "$n" -lt "${BROKEN:-0}" ]; then head -c 3 "$f"; exit 18; fi
     cat "$f" ;;
esac
S
cat > "$T/bin/aws" <<'S'
#!/usr/bin/env bash
if [ "$1 $2" = "s3api head-object" ]; then
  [ -z "${HEAD_SAYS:-}" ] || { echo "$HEAD_SAYS" >&2; exit 254; }
  [ ! -f "$HOST/${!#}" ] || { echo '{"ContentLength": 1}'; exit 0; }
  echo "An error occurred (404) when calling the HeadObject operation: Not Found" >&2; exit 254
fi
echo "${!#}" >> "$HOST/../puts"
[ -z "${AWS_FAILS:-}" ] || exit 1
to="$HOST/${!#}"; to="${to/s3:\/\/bucket\//}"; from="${*: -2:1}"
[ ! -e "$to" ] || { echo "REPLACED $to" >> "$HOST/../puts"; }
mkdir -p "$(dirname "$to")"; cp "$from" "$to"
S
chmod +x "$T"/bin/*
export PATH="$T/bin:$PATH" DOWNLOADS=https://dl.invalid ENDPOINT=e BUCKET=bucket RETRY_SECONDS=0
echo "the image" > "$T/rime.iso"; SUM=$(sha256sum < "$T/rime.iso" | cut -d' ' -f1)
AT=2026.1.1/rime.iso
new() { rm -rf "$T/w"; mkdir -p "$T/w/host/2026.1.1"; export HOST="$T/w/host"; touch "$T/w/puts"; }
# is NAME EXIT-CODE UPLOADS TEXT [VAR=VALUE...]
is() {
  local name="$1" want="$2" puts="$3" text="$4" rc=0; shift 4
  rm -f "$T/w/reads"; : > "$T/w/puts"
  env "$@" bash "$UP" "$T/rime.iso" "${USE:-$SUM}" 2026.1.1 > "$T/out" 2>&1 || rc=$?
  if [ "$rc" = "$want" ] && [ "$(wc -l < "$T/w/puts")" = "$puts" ] && grep -qF -- "$text" "$T/out"; then pass=$((pass + 1)); echo "PASS  $name"
  else fail=$((fail + 1)); echo "FAIL  $name"; echo "      exit $rc (want $want), uploads: $(tr '\n' ' ' < "$T/w/puts")(want $puts), wanted: $text"; sed 's/^/      /' "$T/out"; fi
}
new; is "a first upload: the image and its checksum" 0 2 "published at https://dl.invalid/$AT"
is "the same again: nothing is sent" 0 0 "published at"
rm "$HOST/$AT.sha256"; is "the run before stopped between the two files: only the checksum is sent" 0 1 "published at"
[ "$(cat "$HOST/$AT.sha256")" = "$SUM  rime.iso" ] && (cd "$HOST/2026.1.1" && sha256sum -c --quiet rime.iso.sha256) || { fail=$((fail + 1)); echo "FAIL  the checksum file does not check the image"; }
new; is "the run before failed at the byte ranges" 1 2 "does not serve byte ranges" RANGE=200
is "and then goes through without sending anything" 0 0 "published at"
new; echo "another image" > "$HOST/$AT"; is "another file of that name is never replaced" 1 0 "a published file is never replaced"
[ "$(cat "$HOST/$AT")" = "another image" ] || { fail=$((fail + 1)); echo "FAIL  the other file was changed"; }
new; cp "$T/rime.iso" "$HOST/$AT"; echo "x  rime.iso" > "$HOST/$AT.sha256"; is "another checksum is never replaced" 1 0 "a published file is never replaced"
new; is "the bucket answers neither yes nor no" 1 0 "gave no clear answer" "HEAD_SAYS=An error occurred (403) when calling the HeadObject operation: Forbidden"
new; is "the bucket cannot be reached" 1 0 "gave no clear answer" "HEAD_SAYS=Could not connect to the endpoint URL: \"https://e/404\""
new; echo "another image" > "$HOST/$AT"; is "in the bucket, but the public address says 404: not replaced" 1 0 "could not be read back" HIDDEN=99
[ "$(cat "$HOST/$AT")" = "another image" ] || { fail=$((fail + 1)); echo "FAIL  the hidden file was changed"; }
new; is "the public address says 404 for a while after the upload" 0 2 "published at" HIDDEN=2
new; is "the public address serves something else than the bucket" 1 1 "a published file is never replaced" SERVES=old
new; is "the upload fails" 1 1 "the upload of 2026.1.1/rime.iso failed" AWS_FAILS=1
new; is "a read that breaks off twice is read again from the start" 0 2 "published at" BROKEN=2
new; is "a file that can never be read back" 1 1 "could not be read back" BROKEN=99
new; USE=${SUM/[0-9]/x} is "not a SHA-256" 1 0 "bad SHA-256"
new; USE=$(printf '0%.0s' {1..64}) is "a file that is not the one that was booted" 1 0 "is not the file that was built and booted"
echo; echo "$pass passed, $fail failed"
[ "$fail" = 0 ]
