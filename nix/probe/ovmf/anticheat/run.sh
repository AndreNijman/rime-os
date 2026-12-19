#!/usr/bin/env bash
# run.sh: the anti-cheat boot entry lab, from the host (README.md here). QEMU, OVMF, swtpm and every key live in the
# rime-ovmf-anticheat container; every disk and varstore is a file under $LAB. Touches no host boot state.
#
#   run.sh prep     build the images; copy Fedora's shim/GRUB (the OVMF probe's) and the vendor kernel inputs
#   run.sh chain    the key-placement question (lab.sh chain)
#
# Inputs: UB_VMLINUZ (the vendor kernel image), UB_CERT (its DER certificate). Default: the Nix package
# (`nix build .#rime-anticheat-kernel` linked at $LAB/kernel).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
OVMF_RIG=$(cd "$HERE/.." && pwd)
LAB=$(realpath -m -- "${LAB:-/var/lab/rime-nix/scratch/anticheat}")
ART=$(realpath -m -- "${ART:-/var/lab/rime-nix/artifacts/anticheat}")
for d in "$LAB" "$ART"; do   # both end in a recursive chown
  [[ $d == /var/lab/rime-nix/*/* ]] || { echo "run.sh: refusing $d (must be under /var/lab/rime-nix/<dir>/)" >&2; exit 2; }
done
mkdir -p "$LAB/in/efi" "$ART"

lab() {
  local out=$ART/$1
  mkdir -p "$out"
  sudo -n podman run --rm --device /dev/kvm --security-opt label=disable --memory=4g \
    -v "$LAB:/lab" -v "$out:/out" -v "$HERE:/rig:ro" -e LAB=/lab -e OUT=/out \
    -e BOOT_TIMEOUT="${BOOT_TIMEOUT:-180}" rime-ovmf-anticheat /rig/lab.sh "$@"
}

step_prep() {
  sudo -n podman image exists rime-ovmf-probe || sudo -n podman build -q -t rime-ovmf-probe "$OVMF_RIG" >/dev/null
  sudo -n podman image exists rime-ovmf-tpm || sudo -n podman build -q -t rime-ovmf-tpm "$OVMF_RIG/tpm" >/dev/null
  sudo -n podman image exists rime-ovmf-mok || sudo -n podman build -q -t rime-ovmf-mok "$OVMF_RIG/mok" >/dev/null
  sudo -n podman build -q -t rime-ovmf-anticheat "$HERE" >/dev/null
  local P=${OVMF_ART:-/var/lab/rime-nix/artifacts/ovmf}
  cp "$P"/work/efi/{shimx64.efi,grubx64.efi,mmx64.efi} "$LAB/in/efi/"
  local k=${UB_VMLINUZ:-$LAB/kernel/bzImage} c=${UB_CERT:-$LAB/kernel/share/rime-anticheat/ub-kernel-signing.der}
  [[ -r $k && -r $c ]] || { echo "run.sh: no vendor kernel ($k) or certificate ($c)" >&2; exit 2; }
  cp "$k" "$LAB/in/ub-vmlinuz"; cp "$c" "$LAB/in/ub-cert.der"
  sha256sum "$LAB"/in/efi/* "$LAB/in/ub-vmlinuz" "$LAB/in/ub-cert.der" | tee "$ART/inputs.txt"
}

rc=0
case "${1:-}" in
  prep) step_prep ;;
  chain) lab chain chain || rc=$? ;;
  *) echo "usage: run.sh prep | chain" >&2; exit 2 ;;
esac
sudo -n chown -R "$(id -u):$(id -g)" "$LAB" "$ART"
exit "$rc"
