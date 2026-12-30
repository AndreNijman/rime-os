#!/usr/bin/env bash
# The offline NixOS installer ISO of one published Rime OS release, in one command:
#
#   installer/build-offline-iso.sh YYYY.MM.DD.N            the release the update channels currently name
#   installer/build-offline-iso.sh sha256:<64 hex>         any release, by its manifest digest
#
# Writes OUT_DIR/rime-os-x86_64.iso, .iso.sha256 and .iso.json (release, size, SHA-256, bytes by part). It publishes
# nothing. The ISO holds the plain and the plain-gaming system (nix/installer/choices.nix), each path once.
#
# What it may install is settled by signatures, never by where a file came from:
#   1. the release record is fetched and must be signed by the release workflow on main (build-live-iso.sh verifies);
#   2. every path of both systems is copied from the release's own two caches, `nix copy` requiring a signature by
#      rime-cache-1 or cache.nixos.org-1 (installer/nixos-production.env) and the signed content hash;
#   3. the packages are compressed again, harder than the caches do. A path's signature covers its name, content hash,
#      size and references, not the compression, so the original signatures stay valid and are what the ISO carries;
#   4. the finished cache is checked as the installer will check it: every path's content and signature, against the
#      key of the cache the signed manifest says it came from.
#
# Environment: WORK (default /var/tmp/rime-offline-iso; about 40 GB free), OUT_DIR (default WORK/out),
#   RIME_NAR_LEVEL (zstd level, default 19), KEEP=1 keeps the intermediate stores.
# Needs: root through sudo, nix, podman, skopeo, squashfs-tools, e2fsprogs, python3, openssl. WORK is resumable.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"; REPO_DIR="$(dirname "$HERE")"
WORK="$(realpath -m "${WORK:-/var/tmp/rime-offline-iso}")"
OUT_DIR="$(realpath -m "${OUT_DIR:-$WORK/out}")"
LEVEL="${RIME_NAR_LEVEL:-19}"
ISO_NAME=rime-os-x86_64.iso
# shellcheck source=nixos-production.env
. "$HERE/nixos-production.env"
SIGNER="https://github.com/AndreNijman/rime-os/.github/workflows/nix-release.yml@refs/heads/main"
ISSUER="https://token.actions.githubusercontent.com"

die() { echo "FATAL: $*" >&2; exit 1; }
step() { printf '\n== %s == (%s)\n' "$*" "$(date +%T)"; }
[ $# = 1 ] || die "usage: build-offline-iso.sh <release name | sha256:digest>"
want="$1"
for t in nix podman skopeo mksquashfs mkfs.ext4 python3 openssl; do command -v "$t" >/dev/null || die "$t is not installed"; done
mkdir -p "$WORK" "$OUT_DIR"

# Only the two production keys, whatever the build machine's own nix.conf trusts.
N() {
  nix --extra-experimental-features 'nix-command flakes' --option require-sigs true --option substituters '' \
      --option trusted-public-keys "$NIXOS_DEFAULT_CACHE_KEY $NIXOS_DEFAULT_UPSTREAM_KEY" "$@"
}

step "1. the release"
if [[ "$want" =~ ^sha256:[0-9a-f]{64}$ ]]; then
  digest="$want" name=""
else
  [[ "$want" =~ ^[0-9]{4}\.[0-9]{2}\.[0-9]{2}(\.[0-9]+)?$ ]] || die "'$want' is neither a release name nor a digest"
  name="$want"
  rm -rf "$WORK/channels"
  skopeo copy --quiet --src-no-creds "docker://$NIXOS_DEFAULT_RELEASE_REPO:nix-channels" "dir:$WORK/channels"
  digest=$(python3 -I - "$WORK/channels" "$name" <<'PY'
import json, os, sys
d, name = sys.argv[1:]
layer = json.load(open(os.path.join(d, "manifest.json")))["layers"][0]["digest"].split(":")[1]
doc = json.load(open(os.path.join(d, layer)))
hits = {c["digest"] for c in doc["channels"] if c["release"] == name}
if len(hits) != 1:
    sys.exit(f"no update channel names release {name} (they name: "
             f"{', '.join(sorted({c['release'] for c in doc['channels']}))}); give its sha256 digest instead")
print(hits.pop())
PY
) || die "could not resolve release $name"
fi
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || die "bad digest '$digest'"
R="$WORK/${digest#sha256:}"; REC="$R/record"
mkdir -p "$R"
if [ ! -f "$REC/fulcio-root.pem" ]; then
  rm -rf "$REC"; mkdir -p "$REC"
  skopeo copy --quiet --src-no-creds "docker://$NIXOS_DEFAULT_RELEASE_REPO@$digest" "dir:$REC/manifest"
  skopeo copy --quiet --src-no-creds "docker://$NIXOS_DEFAULT_RELEASE_REPO:${digest/:/-}.sig" "dir:$REC/sig"
  echo "$NIXOS_DEFAULT_RELEASE_REPO" > "$REC/repo"
  echo "$SIGNER" > "$REC/signers"
  echo "$ISSUER" > "$REC/issuer"
  cp "$REPO_DIR/files/system/trust/fulcio-root.pem" "$REC/fulcio-root.pem"
fi
[ "sha256:$(sha256sum "$REC/manifest/manifest.json" | cut -d' ' -f1)" = "$digest" ] || die "the fetched manifest is not $digest"
N eval --json --file "$REPO_DIR/nix/installer/choices.nix" > "$R/choices.json"
# Verified first (signature, identity, manifest); only then is anything in it used.
python3 -I - "$REPO_DIR" "$REC" "$R" "$name" <<'PY'
import importlib.util, json, os, sys
repo, rec, out, name = sys.argv[1:]
os.environ["RIME_NIXOS_RELEASE_LIB"] = os.path.join(repo, "nix/release/rime_nix_release.py")
spec = importlib.util.spec_from_file_location("chk", os.path.join(repo, "installer/rime-install-nixos-release.py"))
chk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chk)
try:
    digest, signer, _, m = chk.verify_manifest(rec)
except chk.R.Refused as e:
    sys.exit(f"FATAL: the release is refused: {e}")
if name and m["release"] != name:
    sys.exit(f"FATAL: the channels call this release {name}, and it calls itself {m['release']}")
P = m["paths"]
refs = {i: e["references"] for i, e in enumerate(P)}
want, tops = set(), {}
for v in sorted(json.load(open(os.path.join(out, "choices.json")))["variants"]):
    if v not in m["variants"]:
        sys.exit(f"FATAL: release {m['release']} has no {v} system")
    tops[v] = P[m["variants"][v]["toplevel"]]["path"]
    closure = set(chk.R.closure_of(m["variants"][v]["toplevel"], refs))
    # The installer leaves this unit work when it cannot take back the space of a staged copy, and says so.
    if not any(P[i]["path"][44:] == "unit-rime-root-grow.service" for i in closure):
        sys.exit(f"FATAL: release {m['release']}'s {v} system has no rime-root-grow.service, which this installer "
                 "relies on beside Windows; build the ISO from a release that has it")
    want |= closure
for o in ("rime", "upstream"):
    with open(os.path.join(out, o + ".paths"), "w") as f:
        f.write("".join(P[i]["path"] + "\n" for i in sorted(want) if P[i].get("origin", "rime") == o))
json.dump({"release": m["release"], "digest": digest, "signer": signer, "systems": tops, "paths": len(want),
           "nar_bytes": sum(P[i]["nar_size"] for i in want)},
          open(os.path.join(out, "plan.json"), "w"), indent=1)
PY
cat "$R/plan.json"; echo
get() { python3 -I -c 'import json,sys; v=json.load(open(sys.argv[1]))
for k in sys.argv[2:]: v=v[k]
print("\n".join(v) if isinstance(v, list) else v)' "$R/plan.json" "$@"; }

step "2. every path, from the release's own caches, signatures required"
store="local?root=$R/root"
N copy --option http-connections 64 --from "$NIXOS_DEFAULT_UPSTREAM_URL" --to "$store" --no-recursive --stdin < "$R/upstream.paths" 2> "$R/fetch-upstream.log" \
  || { tail -n 5 "$R/fetch-upstream.log" >&2; die "fetching from $NIXOS_DEFAULT_UPSTREAM_URL failed"; }
N copy --option http-connections 64 --from "$NIXOS_DEFAULT_CACHE_URL" --to "$store" --no-recursive --stdin < "$R/rime.paths" 2> "$R/fetch-rime.log" \
  || { tail -n 5 "$R/fetch-rime.log" >&2; die "fetching from $NIXOS_DEFAULT_CACHE_URL failed"; }

step "3. the ISO's cache (zstd $LEVEL)"
cache="$R/cache-$LEVEL"
cat "$R/upstream.paths" "$R/rime.paths" > "$R/all.paths"
N copy --from "$store" --to "file://$cache?compression=zstd&compression-level=$LEVEL&parallel-compression=true" \
    --no-recursive --stdin < "$R/all.paths" 2> "$R/pack.log" || { tail -n 5 "$R/pack.log" >&2; die "packing failed"; }
[ "$(find "$cache" -maxdepth 1 -name '*.narinfo' | wc -l)" = "$(wc -l < "$R/all.paths")" ] || die "$cache does not hold exactly the release's paths"
rm -rf "$cache/realisations" "$cache/log"

step "4. every path's content and signature, by its own cache's key"
for o in rime upstream; do
  key="$NIXOS_DEFAULT_CACHE_KEY"; [ "$o" = rime ] || key="$NIXOS_DEFAULT_UPSTREAM_KEY"
  xargs -a "$R/$o.paths" nix --extra-experimental-features nix-command --option require-sigs true --option substituters '' \
      --option trusted-public-keys "$key" store verify --store "file://$cache" --sigs-needed 1 > "$R/verify-$o.log" 2>&1 \
    || { tail -n 5 "$R/verify-$o.log" >&2; die "the ISO's cache does not verify ($o)"; }
  echo "$(wc -l < "$R/$o.paths") paths signed by ${key%%:*}"
done

step "5. the kernel is signed with the Rime key"
openssl x509 -in "$REPO_DIR/nix/pkgs/kernel/signing/rime-mok.pem" -outform DER -out "$R/rime-mok.der"
# A build tool, from the nixpkgs this repository pins; the build machine's own nix settings fetch it.
sbverify="$(nix --extra-experimental-features 'nix-command flakes' build --no-link --print-out-paths "$(nix --extra-experimental-features nix-command eval --raw --impure --expr \
  "let l = (builtins.fromJSON (builtins.readFile $REPO_DIR/flake.lock)); n = l.nodes.\${l.nodes.root.inputs.nixpkgs}.locked; in \"github:\${n.owner}/\${n.repo}/\${n.rev}\"")#sbsigntool")/bin/sbverify"
for v in $(python3 -I -c 'import json,sys; print(*json.load(open(sys.argv[1]))["systems"])' "$R/plan.json"); do
  k=$(readlink "$R/root$(get systems "$v")/kernel")   # what the boot hook puts on the EFI partition
  "$sbverify" --cert "$REPO_DIR/nix/pkgs/kernel/signing/rime-mok.pem" "$R/root$k" > "$R/sbverify.log" 2>&1 \
    || { cat "$R/sbverify.log" >&2; die "$v's kernel $k is not signed with the Rime key"; }
  echo "$v: $k is signed with the Rime key"
done

step "6. the ISO"
env -u NIXOS_CACHE_PUB -u NIXOS_UPSTREAM_PUB -u NIXOS_CACHE_URL -u NIXOS_UPSTREAM_URL -u NIXOS_RELEASE_REF \
  WORK="$R/iso" OUT="$R/iso/$ISO_NAME" PRODUCTION=1 NETINSTALL=0 NIXOS_OFFLINE=1 \
  NIXOS_SYSTEM="$(get systems plain)" NIXOS_VARIANT=plain NIXOS_CHOICES="$R/choices.json" NIXOS_CACHE_DIR="$cache" \
  NIXOS_RELEASE_DIR="$REC" NIXOS_KERNEL_SIGNED=signed NIXOS_MOK_CERT="$R/rime-mok.der" \
  bash "$HERE/build-live-iso.sh"

step "7. size and SHA-256"
sudo mv "$R/iso/$ISO_NAME" "$OUT_DIR/$ISO_NAME"
sudo chown "$(id -u):$(id -g)" "$OUT_DIR/$ISO_NAME"
(cd "$OUT_DIR" && sha256sum "$ISO_NAME" > "$ISO_NAME.sha256" && cat "$ISO_NAME.sha256")
(cd "$R/iso/isoroot" && sudo find . -type f -printf '%s %P\n') | python3 -I -c '
import json, os, sys
plan, iso, sums = sys.argv[1:]
parts = {}
for line in sys.stdin:
    n, p = line.rstrip("\n").split(" ", 1)
    parts[p if int(n) > 1 << 20 else "other"] = parts.get(p if int(n) > 1 << 20 else "other", 0) + int(n)
d = json.load(open(plan))
d.update(file=os.path.basename(iso), bytes=os.path.getsize(iso), sha256=open(sums).read().split()[0],
         parts=dict(sorted(parts.items(), key=lambda x: -x[1])))
json.dump(d, open(iso + ".json", "w"), indent=1)
print(json.dumps(d, indent=1))' "$R/plan.json" "$OUT_DIR/$ISO_NAME" "$OUT_DIR/$ISO_NAME.sha256"
if [ "${KEEP:-0}" != 1 ]; then
  sudo rm -rf "$R/iso"
  chmod -R u+w "$R/root" 2>/dev/null || true
  rm -rf "$R/root" "$cache"
fi
echo "done: $OUT_DIR/$ISO_NAME"
