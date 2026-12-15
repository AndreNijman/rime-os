#!/usr/bin/env bash
# sunset.sh STEP...: the bootc sunset matrix (the automatic move from `rime update`), in KVM guests only.
#
# What it proves differs from prepare.sh + run.sh in three ways, on purpose:
#   * the bootc side is TODAY's published image ($BASE, by digest) plus ONE layer with this tree's `rime`, the move
#     program, the bridge and its recover unit, and the gate file switched ON for the published payload by digest.
#     The gate is flipped in that layer only: the image this tree builds ships it off (Containerfile.base asserts it);
#   * the payload is the PUBLISHED one, signed by rime-bridge-payload-1 (the key the published image already
#     carries), fetched by the guest from the registry over user-mode NAT: no TEST key, no payload disk;
#   * Secure Boot is on with the real Rime MOK as the only MokList entry, so both kernels are the release-signed ones.
#
# Steps (each writes under $LAB; nothing here touches the host's disks, ESP or NVRAM):
#   keys    the Rime MOK certificate (public, nix/pkgs/kernel/signing/rime-mok.pem) in DER, and an owner GUID
#   vars    fw/vars-sb-sunset.fd: Fedora's enrolled SB varstore ($OVMF_WORK) + MokList = [Rime MOK]
#   image   layer/: this tree's `rime` built INSIDE $BASE as Containerfile.base builds it (thrown-away container),
#           rime-nixos-move, rime-migrate (+ recover unit, enabled), rime-update-check, rime-update-notice, and
#           nixos-move.json ON for $PAYLOAD
#   oci     $BASE as an OCI layout + that layer (oci-layer.py)
#   disk-A  mkbootc.sh A inside $BASE (no bootc install: ostree deploys the OCI layout; /sys/firmware masked),
#           its origin an unresolvable name ($TARGET) so bootc never reports the published image as newer
#   disk-L  mkbootc.sh L: the installer's LUKS layout (ESP, ext4 /boot, LUKS2 root, TEST passphrase). Needs the
#           host's dm_crypt module loaded (`sudo modprobe dm_crypt`, not persistent); this script never loads it
#   run SCENARIO [args]   sunset-drive.py in localhost/rime-ovmf-probe (with --tpm: localhost/rime-ovmf-tpm, the same
#           plus swtpm), under tests/lab/nvram-guard; evidence in $ART/SCENARIO[-L][-tpm]
#   matrix  every step above, then every scenario in order, one guest at a time; stops at the first failure:
#           $MATRIX on disk A, $MATRIX_TPM on disk L bound to a TPM, then $MATRIX_L on disk L with the passphrase.
#           L's cut-late is last because it fails on payload 2026.12.14.5: the start after the cut is the moved
#           system as it is, whose initrd cannot ask for the passphrase under Plymouth (evidence/vm-L-plymouth/)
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
PAYLOAD=${PAYLOAD:-ghcr.io/andrenijman/rime-os-nixos-payload@sha256:69fc8f8126ded85414b0a65f6dcc80c1095372ee1af97ac1f78d374e1a80e7f8}
TARGET=${TARGET:-ostree-unverified-registry:rime-lab.invalid/rime-os:lab}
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
    openssl x509 -in rime-mok.pem -noout -subject -fingerprint -sha256'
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
  mkdir -p "$c" "$l/usr/bin" "$l/usr/libexec" "$l/usr/share/rime-os" "$l/usr/lib/systemd/system/multi-user.target.wants"
  git -C "$TREE" archive HEAD rimed config | tar -C "$c" -xf -
  # As Containerfile.base's rime-builder stage: FROM the image, rust + cargo, CARGO_HOME in the build tree.
  sudo -n podman run --rm $LIMITS --security-opt label=disable -v "$c:/build" -e CARGO_HOME=/build/.cargo \
    -e CARGO_TARGET_DIR=/build/target --entrypoint bash "$BASE" -c 'set -eux
      dnf5 -y install --setopt=install_weak_deps=False rust cargo >/dev/null
      cd /build/rimed && cargo build --release --locked --bin rime -j "$(nproc)"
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
  # THE GATE, ON, in this lab layer only.
  printf '{\n  "automatic": true,\n  "payload": "%s",\n  "bootc_until": "%s"\n}\n' "$PAYLOAD" "$UNTIL" \
    > "$l/usr/share/rime-os/nixos-move.json"
  chmod 644 "$l/usr/share/rime-os/nixos-move.json"
  { echo "tree: $(git -C "$TREE" rev-parse HEAD)"; echo "base: $BASE"; echo "payload: $PAYLOAD"
    cat "$l/usr/share/rime-os/nixos-move.json"
    (cd "$l" && find . -type f | sort | xargs sha256sum); } | tee "$ART/layer.txt"
  rm -rf "$c/target" "$c/.cargo"
}

step_oci() {
  sudo -n rm -rf "$LAB/oci"
  sudo -n podman save --format oci-dir -o "$LAB/oci" "$BASE"
  sudo -n chown -R "$(id -u):$(id -g)" "$LAB/oci"
  python3 "$RIG/oci-layer.py" "$LAB/oci" "$LAB/layer" \
    "sunset lab $(git -C "$TREE" rev-parse --short HEAD): rime, rime-nixos-move, rime-migrate, gate ON" | tee -a "$ART/layer.txt"
}

step_disk() {
  wait_for_memory
  sudo -n podman run --rm $LIMITS --privileged --security-opt label=disable -e RIME_LAB_PASS=rime-lab-OLD-1 \
    -e RIME_LAB_LUKS=rimelabluks1 -e DM_DISABLE_UDEV=1 -e RIME_LAB_TARGET="$TARGET" \
    -e RIME_LAB_IMAGE="$BASE + sunset layer ($(git -C "$TREE" rev-parse --short HEAD))" \
    -v "$LAB:/lab" -v "$RIG:/rig:ro" --entrypoint bash "$BASE" /rig/mkbootc.sh "$1" 2>&1 | tee "$ART/mkbootc-$1.log"
}

# This host is also the build box and runs other agents' VMs: every container is capped, and a heavy step waits
# until the host has room for it rather than pushing it into swap.
LIMITS="--memory=14g --memory-swap=14g"
wait_for_memory() {
  local need_kb=$((16 * 1024 * 1024)) avail
  while avail=$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo); [ "$avail" -lt "$need_kb" ]; do
    say "waiting for memory: $((avail / 1024 / 1024)) GB available, 16 GB wanted"; sleep 60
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
  "$TREE/tests/lab/nvram-guard" -- sudo -n podman run --rm $LIMITS --device /dev/kvm --security-opt label=disable \
    -v "$LAB:/lab" -v "$ART/$tag:/art" -v "$OVMF_WORK:/ovmf:ro" -v "$RIG:/rig:ro" \
    --entrypoint python3 "$img" -u /rig/sunset-drive.py "$scen" "$@" 2>&1 | tee "$ART/$tag/driver.log"
  return "${PIPESTATUS[0]}"
}

dm_crypt_loaded() {
  [[ -d /sys/module/dm_crypt ]] || { echo "sunset: disk-L needs the host's dm_crypt module: sudo modprobe dm_crypt" >&2; exit 2; }
}

MATRIX="move first-boot-fails wrong-signer refused cut-early cut-mid cut-late sb-off sb-off-after"
MATRIX_L="move first-boot-fails refused cut-early cut-mid cut-late"
MATRIX_TPM="move refused cut-early cut-mid cut-late"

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
    for s in keys vars image oci; do say "step $s"; "step_$s"; done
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
    keys|vars|image|oci) "step_$s" ;;
    disk-A) step_disk A ;;
    disk-L) dm_crypt_loaded; step_disk L ;;
    *) echo "sunset: unknown step $s" >&2; exit 2 ;;
  esac
done
