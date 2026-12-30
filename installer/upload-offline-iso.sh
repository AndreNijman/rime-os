#!/usr/bin/env bash
# Put a finished offline ISO and its checksum on the download host, and read them back from their public address.
#
#   installer/upload-offline-iso.sh FILE SHA256 RELEASE      -> $DOWNLOADS/RELEASE/<FILE's name>, and .sha256 beside it
#
# It never replaces or deletes a file: a published Windows app and checksum name exactly one. A file that is there
# already is accepted only when its downloaded bytes have this SHA-256, so a run that failed after the upload can be
# started again, and it goes on where that one stopped.
#
# Environment: DOWNLOADS (public address), ENDPOINT and BUCKET (S3), and the credentials aws reads itself.
set -euo pipefail
die() { echo "::error::$*"; exit 1; }
[ $# = 3 ] || die "usage: upload-offline-iso.sh FILE SHA256 RELEASE"
file="$1" sum="$2" name="$(basename "$1")" at="$3/$(basename "$1")"
[[ $sum =~ ^[0-9a-f]{64}$ && $3 =~ ^[A-Za-z0-9._-]+$ && $name =~ ^[A-Za-z0-9._-]+$ ]] || die "bad SHA-256, release or file name"
[ -n "${DOWNLOADS:-}" ] || die "DOWNLOADS is not set"
[ -n "${ENDPOINT:-}" ] && [ -n "${BUCKET:-}" ] || die "the download host's credentials are not set"
echo "$sum  $file" | sha256sum -c --quiet || die "$file is not the file that was built and booted"

work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
printf '%s  %s\n' "$sum" "$name" > "$work/sum"

# The SHA-256 of what an address serves. Each try reads the whole file: a retry inside curl would send its first bytes
# into the pipe twice.
served() {
  local i got
  for i in 1 2 3 4 5; do
    [ "$i" = 1 ] || sleep "${RETRY_SECONDS:-30}"
    if got="$(curl -fsSL "$1" | sha256sum | cut -d' ' -f1)"; then echo "$got"; return 0; fi
  done
  return 1
}
# Is this file in the bucket? The bucket is asked, not the public address: that one may say 404 for a file that is there
# (a cached answer, a wrong route), and the upload would then replace it. 1: it is not; anything unclear ends the run.
there() {
  local said
  if said="$(aws s3api head-object --endpoint-url "$ENDPOINT" --bucket "$BUCKET" --key "$1" 2>&1)"; then return 0; fi
  [[ $said == *"(404) when calling the HeadObject operation"* ]] || die "the bucket gave no clear answer about $1: $said"
  return 1
}
put() {  # LOCAL PATH TYPE SHA256
  local url="$DOWNLOADS/$2" got
  if there "$2"; then echo "$2 is in the bucket already; reading $url"
  else aws s3 cp --endpoint-url "$ENDPOINT" --no-progress --content-type "$3" "$1" "s3://$BUCKET/$2" || die "the upload of $2 failed"
  fi
  got="$(served "$url")" || die "$url could not be read back"
  [ "$got" = "$4" ] || die "$url serves $got, not $4; a published file is never replaced"
}
put "$file" "$at" application/x-iso9660-image "$sum"
put "$work/sum" "$at.sha256" text/plain "$(sha256sum < "$work/sum" | cut -d' ' -f1)"
# The Windows app resumes a download with a byte range.
[ "$(curl -fsSL -r 0-0 -o /dev/null -w '%{http_code}' "$DOWNLOADS/$at")" = 206 ] || die "$DOWNLOADS/$at does not serve byte ranges"
echo "published at $DOWNLOADS/$at"
