#!/usr/bin/env bash
# mirror.sh STEP...: two rows of the bootc sunset lab for a machine that does NOT boot Rime's own kernel, in KVM guests
# only. The machine they stand in for was measured read-only on 2026-12-19: Secure Boot on, shim + GRUB 2.12, a
# kernel signed by a third party's key with MokListRT holding Fedora's CA and that key, and db holding only
# Microsoft's: the Rime key in neither list. It boots a LOCAL image (containers-storage) with the published image as
# its rollback, has ext4 data partitions with nofail under the home directory and at /var/lab, a self-hosted CI
# runner, two system extensions, and a TPM2.
#
#   key-absent  disk A, the lab registry as the origin (a published channel), the image's kernel signed by an
#               EPHEMERAL lab key standing in for the third party's (made here, under $LAB/keys, never committed), and
#               a varstore whose MokList holds that key only. The per-machine gate names this guest. `rime update`
#               must refuse `secureboot-key-not-enrolled` before anything is written, and the machine boots again.
#   mirror      disk M (mkbootc.sh M): the same kernel and varstore, plus the local origin, the pinned deployment,
#               the data disk, the runner, the extensions and a TPM. `rime update` must refuse
#               `origin-not-published`; `rime-migrate check --json` must also name `separate-filesystem` and
#               `secureboot-key-not-enrolled`; its landmarks (LANDMARKS in mirror-drive.py) are the same before and after,
#               and it boots again.
#
# What these rows cannot reproduce: the third party's real kernel (the lab re-signs the published one), the hybrid
# Intel + NVIDIA graphics, and the real disks (data.raw stands in for the extra partitions). Both rows run
# `rime update --allow-unverified` as every lab row does: the lab layer is unsigned.
#
# Steps (each writes under $LAB, default $SCRATCH/lab-mirror; nothing here touches the host's disks, ESP or NVRAM):
#   seed    keys and the payload layout from the main lab ($SCRATCH/lab), hard-linked: both rows refuse before the
#           download, so the payload's content is never read
#   tpkey   the ephemeral "third-party" kernel key (RSA 2048, 30 days) in $LAB/keys/tp.{key,pem,der}
#   image   sunset.sh image with this LAB: this tree's layer, gate ON for the seeded payload
#   resign  the image's kernel, its Rime signature removed and signed by the tp key, into the layer: sbverify must
#           accept it under the tp key and refuse it under the Rime MOK
#   oci     sunset.sh oci with this LAB
#   vars    fw/vars-mirror.fd: Fedora's enrolled SB varstore + MokList = [tp key] (no Rime MOK)
#   disk-A, disk-M, disk-L   mkbootc.sh with RIME_LAB_KARGS = the measured machine's extra kernel arguments (disk-L
#           needs the host's dm_crypt module loaded, as sunset.sh disk-L does; this script never loads it)
#   key-absent, mirror   mirror-drive.py ROW in localhost/rime-ovmf-tpm under tests/lab/nvram-guard; evidence in
#           $ART/ROW
#   key-absent-L, key-absent-T   key-absent on disk L, the passphrase typed (L) or the root bound to the TPM first (T)
set -euo pipefail
RIG=$(cd "$(dirname "$0")" && pwd)
TREE=$(cd "$RIG/../../../.." && pwd)
SCRATCH=${SCRATCH:?set SCRATCH}
export LAB=${LAB:-$SCRATCH/lab-mirror}
export ART=${ART:-$SCRATCH/evidence/vm-mirror}
export SCRATCH
MAIN_LAB=${MAIN_LAB:-$SCRATCH/lab}
BASE=${BASE:-ghcr.io/andrenijman/rime-os@sha256:7b3826a72e38ff97d3dc0ade090b66c79440268a26d9a8db11549e4e3e05044e}
export BASE
TARGET=${TARGET:-ostree-unverified-registry:10.0.2.2:5000/rime-os:lab}
OVMF_WORK=${OVMF_WORK:-/var/lab/rime-nix/artifacts/ovmf/work}
KARGS_MEASURED="lockdown=integrity module.sig_enforce=1 intel_iommu=on iommu.passthrough=0 sysctl.kernel.kexec_load_disabled=1"
# RIME_LAB_LIMITS replaces the container limits, for a build host that must stay responsive (for example
# "--cpuset-cpus 16-19 --cpus 3 --memory=12g --memory-swap=12g").
LIMITS=${RIME_LAB_LIMITS:-"--memory=14g --memory-swap=14g"}
PROBE() { sudo -n podman run --rm $LIMITS --security-opt label=disable -v "$LAB:/lab" --entrypoint bash \
  localhost/rime-ovmf-probe -c "$1"; }
say() { printf '>> %s\n' "$*"; }
mkdir -p "$LAB/keys" "$LAB/fw" "$ART"

step_seed() {
  local f
  for f in owner.guid rime-mok.der payload-test.pub registry.pem registry.key lab-ca.pem; do
    [[ -f $MAIN_LAB/keys/$f ]] || { echo "mirror: $MAIN_LAB/keys/$f is missing (run sunset.sh keys payload)" >&2; exit 2; }
    cp "$MAIN_LAB/keys/$f" "$LAB/keys/$f"
  done
  rm -rf "$LAB/registry"; cp -al "$MAIN_LAB/registry" "$LAB/registry"
  cat "$LAB/registry/ref"
}

step_tpkey() {
  openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=Lab third-party kernel key (ephemeral)" \
    -keyout "$LAB/keys/tp.key" -out "$LAB/keys/tp.pem" 2>/dev/null
  openssl x509 -in "$LAB/keys/tp.pem" -outform DER -out "$LAB/keys/tp.der"
  openssl x509 -in "$LAB/keys/rime-mok.der" -inform DER -out "$LAB/keys/rime-mok.pem"
  openssl x509 -in "$LAB/keys/tp.pem" -noout -subject -fingerprint -sha256 | tee "$ART/tp-key.txt"
}

step_resign() {
  local k
  k=$(sudo -n podman run --rm $LIMITS --entrypoint sh "$BASE" -c 'ls /usr/lib/modules')
  [[ $k =~ ^[0-9][^[:space:]]*$ ]] || { echo "mirror: not exactly one kernel in $BASE: $k" >&2; exit 2; }
  sudo -n podman run --rm $LIMITS --security-opt label=disable -v "$LAB:/lab" --entrypoint cp "$BASE" \
    "/usr/lib/modules/$k/vmlinuz" /lab/vmlinuz.rime
  PROBE "set -e; cd /lab
    sbverify --cert keys/rime-mok.pem vmlinuz.rime
    cp vmlinuz.rime vmlinuz.unsigned; sbattach --remove vmlinuz.unsigned
    sbsign --key keys/tp.key --cert keys/tp.pem --output vmlinuz.tp vmlinuz.unsigned
    sbverify --cert keys/tp.pem vmlinuz.tp
    if sbverify --cert keys/rime-mok.pem vmlinuz.tp; then echo 'mirror: the Rime MOK still verifies it' >&2; exit 1; fi
    echo RESIGNED-OK" 2>&1 | tee "$ART/resign.txt"
  grep -qx RESIGNED-OK "$ART/resign.txt"
  sudo -n install -D -m 0644 "$LAB/vmlinuz.tp" "$LAB/layer/usr/lib/modules/$k/vmlinuz"
  sudo -n rm -f "$LAB/vmlinuz.rime" "$LAB/vmlinuz.unsigned" "$LAB/vmlinuz.tp"
  echo "kernel $k re-signed with the ephemeral tp key" | tee -a "$ART/layer.txt"
}

step_vars() {
  cp "$OVMF_WORK/vars-secboot.raw" "$LAB/fw/vars-secboot.raw"
  PROBE 'set -e; cd /lab; g=$(cat keys/owner.guid)
    virt-fw-vars --input fw/vars-secboot.raw --output fw/vars-mirror.fd --add-mok "$g" keys/tp.der
    virt-fw-vars --input fw/vars-mirror.fd --print --verbose 2>&1 | grep -E "^name=|subject CN=" | head -40' \
    | tee "$ART/vars.txt"
  rime_cn=$(openssl x509 -in "$LAB/keys/rime-mok.der" -inform DER -noout -subject -nameopt multiline | sed -n 's/^ *commonName *= //p')
  if grep -qF "$rime_cn" "$ART/vars.txt" || ! grep -q "Lab third-party kernel key" "$ART/vars.txt"; then
    echo "mirror: the varstore holds the Rime key" >&2; exit 1
  fi
}

step_disk() {
  # the disk is an image file under $LAB, never this host's; nvram-guard fails the step if the host's boot entries moved
  "$TREE/tests/lab/nvram-guard" -- sudo -n podman run --rm $LIMITS --privileged --security-opt label=disable -e RIME_LAB_PASS=rime-lab-OLD-1 \
    -e RIME_LAB_LUKS=rimelabluks1 -e DM_DISABLE_UDEV=1 -e RIME_LAB_TARGET="$TARGET" -e RIME_LAB_KARGS="$KARGS_MEASURED" \
    -e RIME_LAB_IMAGE="$BASE + sunset layer + re-signed kernel ($(git -C "$TREE" rev-parse --short HEAD))" \
    -v "$LAB:/lab" -v "$RIG:/rig:ro" --entrypoint bash "$BASE" /rig/mkbootc.sh "$1" 2>&1 | tee "$ART/mkbootc-$1.log"
}

step_run() {
  local row=$1 kind=${2:-A} art=$1${2:+-$2}
  mkdir -p "$ART/$art"
  "$TREE/tests/lab/nvram-guard" -- sudo -n podman run --rm $LIMITS --device /dev/kvm --security-opt label=disable \
    -v "$LAB:/lab" -v "$ART/$art:/art" -v "$OVMF_WORK:/ovmf:ro" -v "$RIG:/rig:ro" \
    --entrypoint python3 localhost/rime-ovmf-tpm -u /rig/mirror-drive.py "$row" --kind "$kind" 2>&1 \
    | tee "$ART/$art/driver.log"
  return "${PIPESTATUS[0]}"
}

for s in "$@"; do
  say "step $s"
  case $s in
    seed|tpkey|resign|vars) "step_$s" ;;
    image|oci) "$RIG/sunset.sh" "$s" ;;
    disk-A) step_disk A ;;
    disk-M) step_disk M ;;
    disk-L) [[ -d /sys/module/dm_crypt ]] || { echo "mirror: disk-L needs the host's dm_crypt module" >&2; exit 2; }
            step_disk L ;;
    key-absent|mirror) step_run "$s" ;;
    key-absent-L) step_run key-absent L ;;
    key-absent-T) step_run key-absent T ;;
    *) echo "mirror: unknown step $s" >&2; exit 2 ;;
  esac
done
