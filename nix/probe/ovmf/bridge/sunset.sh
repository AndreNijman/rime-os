#!/usr/bin/env bash
# sunset.sh STEP...: the bootc sunset matrix (the automatic move from `rime update`), in KVM guests only.
#
# What it proves differs from prepare.sh + run.sh in three ways, on purpose:
#   * the bootc side is TODAY's published image ($BASE, by digest) plus ONE layer with this tree's `rime`, the move
#     program, the bridge and its recover unit, and the gate file switched ON for this tree's payload by digest.
#     The gate is flipped in that layer only: the image this tree builds ships it off (Containerfile.base asserts it);
#   * the payload is THIS tree's: the plain toplevel built from it (step payload; the kernel is the release-signed one,
#     nix/pkgs/kernel/signing), packed by the product's payload-build.sh and signed with the lab's TEST key, which
#     the lab layer trusts in place of rime-bridge-payload-1 (/usr/share/rime-os/trust/nixos-bridge-payload.pub). The
#     guest downloads it with the move's own code from lab-registry.py, an HTTPS registry inside the lab container at
#     10.0.2.2:5000 (user-mode NAT), whose certificate a lab CA signed that the lab layer adds as a trust anchor;
#   * Secure Boot is on with the real Rime MOK as the only MokList entry, so both kernels are the release-signed ones.
#
# Steps (each writes under $LAB; nothing here touches the host's disks, ESP or NVRAM):
#   keys    the Rime MOK certificate (public, nix/pkgs/kernel/signing/rime-mok.pem) in DER, an owner GUID, and the
#           lab registry's CA and certificate (for 10.0.2.2)
#   payload the bridge payload of this tree's plain toplevel (Nix in a throwaway container, on a copy of HEAD under
#           /var/lab/rime-nix), signed with the lab's TEST key (made once, kept in $LAB/keys), checked with the
#           product's payload-release.sh against its public half, packed by lab-registry.py into $LAB/registry
#   vars    fw/vars-sb-sunset.fd: Fedora's enrolled SB varstore ($OVMF_WORK) + MokList = [Rime MOK]
#   image   layer/: this tree's `rime` built INSIDE $BASE as Containerfile.base builds it (thrown-away container),
#           rime-nixos-move, rime-migrate (+ recover unit, enabled), rime-update-check, rime-update-notice,
#           nixos-move.json ON for $PAYLOAD, the TEST payload key as the trusted one and the lab CA as a trust anchor
#   oci     $BASE as an OCI layout + that layer (oci-layer.py)
#   disk-A  mkbootc.sh A inside $BASE (no bootc install: ostree deploys the OCI layout; /sys/firmware masked),
#           its origin $TARGET, the lab registry's copy of that same OCI layout, so bootc reports nothing newer
#   disk-L  mkbootc.sh L: the installer's LUKS layout (ESP, ext4 /boot, LUKS2 root, TEST passphrase). Needs the
#           host's dm_crypt module loaded (`sudo modprobe dm_crypt`, not persistent); this script never loads it
#   run SCENARIO [args]   sunset-drive.py in localhost/rime-ovmf-probe (with --tpm: localhost/rime-ovmf-tpm, the same
#           plus swtpm), under tests/lab/nvram-guard; evidence in $ART/SCENARIO[-L][-tpm]
#   matrix  every step above, then every scenario in order, one guest at a time; stops at the first failure:
#           $MATRIX on disk A, $MATRIX_TPM on disk L bound to a TPM, then $MATRIX_L on disk L with the passphrase,
#           which is typed on the VM's keyboard at Plymouth's prompt on every NixOS start (sunset-drive.py)
#
# The guest boots are wrapped in tests/lab/nvram-guard (AGENTS.md "Touching a machine's boot path" 6): read-only, it
# fails the run if this host's boot entries moved.
set -euo pipefail
RIG=$(cd "$(dirname "$0")" && pwd)
TREE=$(cd "$RIG/../../../.." && pwd)
SCRATCH=${SCRATCH:?set SCRATCH to a directory with about 70 GB free (the lab disks, the OCI layout, the evidence, two moved disks at a time)}
LAB=${LAB:-$SCRATCH/lab}
ART=${ART:-$SCRATCH/evidence/vm}
BASE=${BASE:-ghcr.io/andrenijman/rime-os@sha256:7b3826a72e38ff97d3dc0ade090b66c79440268a26d9a8db11549e4e3e05044e}
PAYLOAD=${PAYLOAD:-}   # empty: the one step payload made ($LAB/registry/ref)
# A GHCR payload by digest: step image makes the gate-only layer over BASE (an image CI built from this branch) for
# the real trust path. Use a LAB of its own: the driver's lab registry then serves only the bootc image (the disks'
# origin, which must answer "nothing newer" for the move to run), and no payload.
TRUST_PAYLOAD=${TRUST_PAYLOAD:-}
NIXLAB=${NIXLAB:-/var/lab/rime-nix}   # the lab's Nix store (never garbage-collected here) and the copy of HEAD it builds
# The lab disks' origin: the lab registry (sunset-drive.py serves $LAB/oci there as rime-os:lab), so `bootc upgrade
# --check` answers "nothing newer" as on a machine that is up to date. An origin that cannot answer defers the move
# (bootc-unanswered), and a localhost or digest-pinned one is refused (origin-not-published).
TARGET=${TARGET:-ostree-unverified-registry:10.0.2.2:5000/rime-os:lab}
UNTIL=${UNTIL:-2027-01-14}   # the gate's bootc_until in the lab layer (B4: told, never enforced)
OVMF_WORK=${OVMF_WORK:-/var/lab/rime-nix/artifacts/ovmf/work}
PROBE() { sudo -n podman run --rm $LIMITS --security-opt label=disable -v "$LAB:/lab" -v "$TREE:/tree:ro" --entrypoint bash \
  localhost/rime-ovmf-probe -c "$1"; }
say() { printf '>> %s\n' "$*"; }
mkdir -p "$LAB/keys" "$LAB/fw" "$ART"

step_keys() {
  PROBE 'set -e; cd /lab/keys
    cp /tree/nix/pkgs/kernel/signing/rime-mok.pem rime-mok.pem
    openssl x509 -in rime-mok.pem -outform DER -out rime-mok.der
    [ -f owner.guid ] || cat /proc/sys/kernel/random/uuid > owner.guid
    openssl x509 -in rime-mok.pem -noout -subject -fingerprint -sha256
    if [ ! -f lab-ca.pem ]; then
      openssl req -x509 -newkey rsa:2048 -nodes -keyout lab-ca.key -out lab-ca.pem -days 60 -subj "/CN=rime sunset lab CA" \
        -addext basicConstraints=critical,CA:TRUE -addext keyUsage=critical,keyCertSign,cRLSign 2>/dev/null
      openssl req -newkey rsa:2048 -nodes -keyout registry.key -out registry.csr -subj /CN=10.0.2.2 2>/dev/null
      # Python 3.13 and later verify strictly (VERIFY_X509_STRICT): the leaf needs its Authority Key Identifier
      printf "%s\n" subjectAltName=IP:10.0.2.2 extendedKeyUsage=serverAuth basicConstraints=critical,CA:FALSE \
        keyUsage=critical,digitalSignature,keyEncipherment subjectKeyIdentifier=hash \
        authorityKeyIdentifier=keyid,issuer > registry.ext
      openssl x509 -req -in registry.csr -CA lab-ca.pem -CAkey lab-ca.key -CAcreateserial -days 60 \
        -extfile registry.ext -out registry.pem 2>/dev/null
      rm -f registry.csr registry.ext
    fi
    openssl verify -x509_strict -CAfile lab-ca.pem registry.pem'
}

# The payload from THIS tree. Nix runs in a throwaway container on a copy of HEAD (git archive) in the lab store; the
# payload (about 4.5 GB) is written to $LAB, not to the store's disk.
step_payload() {
  local copy nixflags
  copy="sunset-pay-$(git -C "$TREE" rev-parse --short HEAD)"
  nixflags="--extra-experimental-features 'nix-command flakes' --option extra-substituters https://cache.rimeos.com"
  nixflags+=" --option extra-trusted-public-keys rime-cache-1:LXocssi9/mdVEgEUlO+thxyiumct4b+HfqW2nIFmX1k="
  wait_for_memory
  sudo -n rm -rf "${NIXLAB:?}/$copy"
  sudo -n mkdir -p "$NIXLAB/$copy"
  git -C "$TREE" archive HEAD | sudo -n tar -x -C "$NIXLAB/$copy"
  sudo -n rm -rf "$LAB/payload" "$LAB/registry"
  sudo -n podman run --rm $LIMITS --privileged --network=host --security-opt label=disable -v "$NIXLAB:/work" \
    -v "$NIXLAB/nix:/nix" -v "$LAB:/lab" -w "/work/$copy" docker.io/nixos/nix:2.35.4 bash -c "set -euo pipefail
      [ -s /lab/keys/payload-test.sec ] || nix $nixflags key generate-secret --key-name rime-bridge-lab-TEST-2 > /lab/keys/payload-test.sec
      nix $nixflags key convert-secret-to-public < /lab/keys/payload-test.sec > /lab/keys/payload-test.pub
      nix $nixflags build --max-jobs 2 --cores 6 --out-link pay-closure 'path:.#rime-bridge-payload-closure'
      nix $nixflags build --max-jobs 2 --cores 6 --out-link pay-tools 'path:.#rime-bridge-payload'
      top=\$(grep -m1 -E '^/nix/store/[0-9a-z]{32}-nixos-system-rime-plain-' pay-closure/store-paths)
      echo toplevel: \$top; echo \$top > /lab/toplevel
      nix $nixflags path-info --json --json-format 1 -r \$top > /lab/path-info.json" 2>&1 | tee "$ART/payload-build.log"
  [[ ${PIPESTATUS[0]} -eq 0 ]] || { echo "sunset: the payload build failed" >&2; exit 1; }
  # A release payload is realised from the caches, never built (nix-release.yml), and the moved system's first
  # `rime update` refuses an installed path whose narHash differs from the signed release (measured: a locally built
  # X11-fonts). Every closure path the cache holds is re-substituted until none differs; the payload is packed after.
  sudo -n chown "$(id -u):$(id -g)" "$LAB/path-info.json"
  python3 "$RIG/cache-equal.py" "$LAB/path-info.json" https://cache.rimeos.com "$LAB/cache-differs" | tee -a "$ART/payload-build.log"
  if [[ -s $LAB/cache-differs ]]; then
    sudo -n podman run --rm $LIMITS --privileged --network=host --security-opt label=disable -v "$NIXLAB/nix:/nix" \
      -v "$LAB:/lab" docker.io/nixos/nix:2.35.4 bash -c "set -euo pipefail
        while read -r p; do echo repair: \$p; nix-store $(sed "s/--extra-experimental-features 'nix-command flakes' //" <<< "$nixflags") --repair-path \$p; done < /lab/cache-differs
        nix $nixflags path-info --json --json-format 1 -r \$(cat /lab/toplevel) > /lab/path-info.json" 2>&1 \
      | tee -a "$ART/payload-build.log"
    [[ ${PIPESTATUS[0]} -eq 0 ]] || { echo "sunset: re-substituting from the cache failed" >&2; exit 1; }
    sudo -n chown "$(id -u):$(id -g)" "$LAB/path-info.json"
    python3 "$RIG/cache-equal.py" "$LAB/path-info.json" https://cache.rimeos.com "$LAB/cache-differs" | tee -a "$ART/payload-build.log"
    [[ ! -s $LAB/cache-differs ]] || { echo "sunset: closure paths still differ from the cache" >&2; exit 1; }
  fi
  # A closureInfo built before a repair (this run's or an earlier one's: the path stays valid) keeps the old narHash in
  # its registration, and the bridge's `nix-store --verify --check-contents` refuses it ("was modified!", measured).
  # So the payload's registration always comes from the store's database, which a repair updates.
  sudo -n podman run --rm $LIMITS --privileged --network=host --security-opt label=disable -v "$NIXLAB:/work" \
    -v "$NIXLAB/nix:/nix" -v "$LAB:/lab" -w "/work/$copy" docker.io/nixos/nix:2.35.4 bash -c "set -euo pipefail
      rm -rf /lab/closure-info; mkdir /lab/closure-info
      cp pay-closure/store-paths /lab/closure-info/store-paths
      nix-store --dump-db \$(cat pay-closure/store-paths) > /lab/closure-info/registration
      test -s /lab/closure-info/registration
      pay-tools/bin/rime-bridge-payload-build \$(cat /lab/toplevel) /lab/closure-info /lab/payload
      RIME_BRIDGE_PAYLOAD_KEY=\$(cat /lab/keys/payload-test.sec) pay-tools/bin/rime-bridge-payload-release /lab/keys/payload-test.pub /lab/payload
      ls -l /lab/payload" 2>&1 | tee -a "$ART/payload-build.log"
  [[ ${PIPESTATUS[0]} -eq 0 ]] || { echo "sunset: the payload build failed" >&2; exit 1; }
  sudo -n chown -R "$(id -u):$(id -g)" "$LAB/payload" "$LAB/keys"
  sudo -n rm -rf "${NIXLAB:?}/$copy"
  local d
  d=$(python3 "$RIG/lab-registry.py" pack "$LAB/payload" "$LAB/registry")
  [[ $d =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "sunset: lab-registry.py pack printed no digest" >&2; exit 1; }
  echo "10.0.2.2:5000/rime-os-nixos-payload@$d" > "$LAB/registry/ref"
  { echo "tree: $(git -C "$TREE" rev-parse HEAD)"; echo "ref: $(cat "$LAB/registry/ref")"
    echo "key: $(cat "$LAB/keys/payload-test.pub")"; (cd "$LAB/payload" && sha256sum ./*); } | tee "$ART/payload.txt"
}

step_vars() {
  cp "$OVMF_WORK/vars-secboot.raw" "$LAB/fw/vars-secboot.raw"
  PROBE 'set -e; cd /lab; g=$(cat keys/owner.guid)
    virt-fw-vars --input fw/vars-secboot.raw --output fw/vars-sb-sunset.fd --add-mok "$g" keys/rime-mok.der
    virt-fw-vars --input fw/vars-sb-sunset.fd --print --verbose 2>&1 | grep -E "^name=|subject CN=" | head -40' \
    | tee "$ART/vars.txt"
}

step_image() {
  local c=$LAB/ctx l=$LAB/layer
  sudo -n rm -rf "$c" "$l"
  if [[ -n $TRUST_PAYLOAD ]]; then
    # The real trust path: BASE is an image CI built from this branch, and the layer holds the gate and the lab CA.
    # The payload comes from GHCR under the product payload key, through the image's own CA store. The lab CA is there
    # only for the disks' origin: the lab registry serving this exact image, so `bootc upgrade --check` answers
    # "nothing newer" (a GHCR tag cannot: the gate layer makes this image's digest differ from any published one).
    [[ $TRUST_PAYLOAD == ghcr.io/*@sha256:* ]] || { echo "sunset: TRUST_PAYLOAD must be a GHCR ref by digest" >&2; exit 1; }
    mkdir -p "$l/usr/share/rime-os"
    printf '{\n  "automatic": true,\n  "payload": "%s",\n  "bootc_until": "%s",\n  "serial": 1\n}\n' "$TRUST_PAYLOAD" \
      "$UNTIL" > "$l/usr/share/rime-os/nixos-move.json"
    chmod 644 "$l/usr/share/rime-os/nixos-move.json"
    install -Dm644 "$LAB/keys/lab-ca.pem" "$l/usr/share/pki/ca-trust-source/anchors/rime-sunset-lab.pem"
    { echo "tree: $(git -C "$TREE" rev-parse HEAD)"; echo "base: $BASE"; echo "payload: $TRUST_PAYLOAD (published)"
      cat "$l/usr/share/rime-os/nixos-move.json"; } | tee "$ART/layer.txt"
    return
  fi
  [[ -n $PAYLOAD ]] || PAYLOAD=$(cat "$LAB/registry/ref")
  mkdir -p "$c" "$l/usr/bin" "$l/usr/libexec" "$l/usr/share/rime-os/trust" "$l/usr/lib/systemd/system/multi-user.target.wants"
  git -C "$TREE" archive HEAD rimed config | tar -C "$c" -xf -
  # As Containerfile.base's rime-builder stage: FROM the image, rust + cargo, CARGO_HOME in the build tree.
  sudo -n podman run --rm $LIMITS --security-opt label=disable -v "$c:/build" -e CARGO_HOME=/build/.cargo -e RIME_LAB_JOBS \
    -e CARGO_TARGET_DIR=/build/target --entrypoint bash "$BASE" -c 'set -eux
      dnf5 -y install --setopt=install_weak_deps=False rust cargo >/dev/null
      cd /build/rimed && cargo build --release --locked --bin rime -j "${RIME_LAB_JOBS:-$(nproc)}"
      /build/target/release/rime --help 2>&1 | grep -w migrate' 2>&1 | tail -n 20 | tee "$ART/rime-build.log"
  sudo -n chown -R "$(id -u):$(id -g)" "$c"
  install -m755 "$c/target/release/rime" "$l/usr/bin/rime"
  install -m755 "$TREE/files/system/libexec/rime-nixos-move" "$l/usr/libexec/rime-nixos-move"
  install -m755 "$TREE/files/system/libexec/rime-migrate" "$l/usr/libexec/rime-migrate"
  # the update check and the notice: what they say about the move before it happens (T11, B4)
  install -m755 "$TREE/files/system/libexec/rime-update-check" "$l/usr/libexec/rime-update-check"
  install -m755 "$TREE/files/system/libexec/rime-update-notice" "$l/usr/libexec/rime-update-notice"
  install -m644 "$TREE/files/system/units/rime-migrate-recover.service" "$l/usr/lib/systemd/system/"
  ln -sf ../rime-migrate-recover.service "$l/usr/lib/systemd/system/multi-user.target.wants/rime-migrate-recover.service"
  # The lab's TEST payload key in place of rime-bridge-payload-1, and the lab CA as a trust anchor: the image's
  # atomic-update-ca-trust.service runs update-ca-trust at the first boot of a deployment (ConditionNeedsUpdate=/etc)
  # and rebuilds /etc/pki/ca-trust/extracted and OpenSSL's /etc/pki/tls/certs from the anchors, so a bundle copied
  # into the layer's /etc would be replaced. This is what lets the move's own code take this tree's payload from the
  # lab registry.
  install -m644 "$LAB/keys/payload-test.pub" "$l/usr/share/rime-os/trust/nixos-bridge-payload.pub"
  install -Dm644 "$LAB/keys/lab-ca.pem" "$l/usr/share/pki/ca-trust-source/anchors/rime-sunset-lab.pem"
  # THE GATE, ON, in this lab layer only.
  printf '{\n  "automatic": true,\n  "payload": "%s",\n  "bootc_until": "%s",\n  "serial": 1\n}\n' "$PAYLOAD" "$UNTIL" \
    > "$l/usr/share/rime-os/nixos-move.json"
  chmod 644 "$l/usr/share/rime-os/nixos-move.json"
  { echo "tree: $(git -C "$TREE" rev-parse HEAD)"; echo "base: $BASE"; echo "payload: $PAYLOAD"
    cat "$l/usr/share/rime-os/nixos-move.json"
    (cd "$l" && find . -type f | sort | xargs sha256sum); } | tee "$ART/layer.txt"
  rm -rf "$c/target" "$c/.cargo"
}

step_oci() {
  sudo -n rm -rf "$LAB/oci"
  # step image pulls BASE when it builds a lab layer; a trust run's image step only writes the gate, so pull it here
  sudo -n podman image exists "$BASE" || sudo -n podman pull "$BASE"
  sudo -n podman save --format oci-dir -o "$LAB/oci" "$BASE"
  sudo -n chown -R "$(id -u):$(id -g)" "$LAB/oci"
  python3 "$RIG/oci-layer.py" "$LAB/oci" "$LAB/layer" \
    "sunset lab $(git -C "$TREE" rev-parse --short HEAD): rime, rime-nixos-move, rime-migrate, gate ON" | tee -a "$ART/layer.txt"
}

step_disk() {
  wait_for_memory
  # the disk is an image file under $LAB, never this host's; nvram-guard fails the step if the host's boot entries moved
  "$TREE/tests/lab/nvram-guard" -- sudo -n podman run --rm $LIMITS --privileged --security-opt label=disable -e RIME_LAB_PASS=rime-lab-OLD-1 \
    -e RIME_LAB_LUKS=rimelabluks1 -e DM_DISABLE_UDEV=1 -e RIME_LAB_TARGET="$TARGET" \
    -e RIME_LAB_IMAGE="$BASE + sunset layer ($(git -C "$TREE" rev-parse --short HEAD))" \
    -v "$LAB:/lab" -v "$RIG:/rig:ro" --entrypoint bash "$BASE" /rig/mkbootc.sh "$1" 2>&1 | tee "$ART/mkbootc-$1.log"
}

# This host is also the build box and runs other agents' VMs: every container is capped, and a heavy step waits
# until the host has room for it rather than pushing it into swap.
# RIME_LAB_LIMITS replaces the container limits, for a build host that must stay responsive (for example
# "--cpuset-cpus 16-19 --cpus 3 --memory=12g --memory-swap=12g"); RIME_LAB_JOBS caps the cargo build's jobs, and
# RIME_LAB_FREE_GB is the room a heavy step waits for (a hosted runner has 16 GB in all: .github/workflows/nixos-move.yml).
LIMITS=${RIME_LAB_LIMITS:-"--memory=14g --memory-swap=14g"}
wait_for_memory() {
  local want=${RIME_LAB_FREE_GB:-16} need_kb avail
  need_kb=$((want * 1024 * 1024))
  while avail=$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo); [ "$avail" -lt "$need_kb" ]; do
    say "waiting for memory: $((avail / 1024 / 1024)) GB available, $want GB wanted"; sleep 60
  done
}

step_run() {
  local scen=$1 tag=$1 img=localhost/rime-ovmf-probe arg; shift
  for arg in "$@"; do
    case $arg in
      --kind=L) tag+=-L ;;
      --tpm) tag+=-tpm; img=localhost/rime-ovmf-tpm ;;
    esac
  done
  wait_for_memory
  mkdir -p "$ART/$tag"
  "$TREE/tests/lab/nvram-guard" -- sudo -n podman run --rm $LIMITS --device /dev/kvm --security-opt label=disable -e UNTIL="$UNTIL" \
    -v "$LAB:/lab" -v "$ART/$tag:/art" -v "$OVMF_WORK:/ovmf:ro" -v "$RIG:/rig:ro" \
    --entrypoint python3 "$img" -u /rig/sunset-drive.py "$scen" "$@" 2>&1 | tee "$ART/$tag/driver.log"
  return "${PIPESTATUS[0]}"
}

dm_crypt_loaded() {
  [[ -d /sys/module/dm_crypt ]] || { echo "sunset: disk-L needs the host's dm_crypt module: sudo modprobe dm_crypt" >&2; exit 2; }
}

MATRIX="move back-nixos no-login no-greeter separate-fs first-boot-fails blessing-fails machines wrong-signer refused
  cut-early cut-mid cut-synced cut-committed cut-late sb-off sb-off-after big-home"
MATRIX_TPM="move back-nixos no-login first-boot-fails blessing-fails machines wrong-signer refused cut-early cut-mid
  cut-synced cut-committed cut-late sb-off sb-off-after"
MATRIX_L="move back-nixos no-login first-boot-fails blessing-fails machines wrong-signer refused cut-early cut-mid
  cut-synced cut-committed cut-late sb-off sb-off-after"

# A moved disk is about 17 GB: matrix removes each scenario's work directory when it is done, except sb-off's, which
# sb-off-after resumes.
drop_work() {
  local scen=$1 suf=$2
  [[ $scen == sb-off ]] && return 0
  [[ $scen == sb-off-after ]] && scen=sb-off
  sudo -n rm -rf "$LAB/sunset-$scen$suf"
}
case ${1:-} in
  run) shift; step_run "$@"; exit ;;
  matrix)
    for s in keys vars payload image oci; do say "step $s"; "step_$s"; done
    say "step disk-A"; step_disk A
    dm_crypt_loaded; say "step disk-L"; step_disk L
    for scen in $MATRIX; do
      say "scenario $scen"
      step_run "$scen" || { say "MATRIX: $scen FAILED (evidence: $ART/$scen)"; exit 1; }
      drop_work "$scen" ""
    done
    for scen in $MATRIX_TPM; do
      say "scenario $scen on LUKS bound to a TPM"
      step_run "$scen" --kind=L --tpm || { say "MATRIX: $scen-L-tpm FAILED (evidence: $ART/$scen-L-tpm)"; exit 1; }
      drop_work "$scen" -L-tpm
    done
    for scen in $MATRIX_L; do
      say "scenario $scen on LUKS (passphrase)"
      step_run "$scen" --kind=L || { say "MATRIX: $scen-L FAILED (evidence: $ART/$scen-L)"; exit 1; }
      drop_work "$scen" -L
    done
    say "MATRIX: A: $MATRIX; L+TPM: $MATRIX_TPM; L: $MATRIX_L; all PASS"; exit ;;
esac
for s in "$@"; do
  say "step $s"
  case $s in
    keys|vars|payload|image|oci) "step_$s" ;;
    disk-A) step_disk A ;;
    disk-L) dm_crypt_loaded; step_disk L ;;
    *) echo "sunset: unknown step $s" >&2; exit 2 ;;
  esac
done
