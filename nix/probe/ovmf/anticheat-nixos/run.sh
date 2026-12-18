#!/usr/bin/env bash
# run.sh: the anti-cheat NixOS lab, from the host (README.md here). The real NixOS game entry booted through Fedora's
# shim and GRUB with Secure Boot on and a swtpm TPM, and the one-shot start driven end to end. Nix runs in a rootful
# nix container on the rime-nix store; keys, firmware, swtpm and QEMU in rime-ovmf-anticheat (../anticheat). Every
# disk and varstore is a file under $LAB; nothing touches the host's boot state (the disk step runs under
# tests/lab/nvram-guard with efivars masked).
#   LAB  scratch (default /var/lab/scratch/anticheat/nixlab): keys, varstore, toplevel, disk, overlay
#   ART  evidence (default /var/lab/rime-nix/artifacts/anticheat/nixos)
#   run.sh prep | gens | disk | boots | all
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
WT=$(cd "$HERE/../../../.." && pwd)
LAB=$(realpath -m -- "${LAB:-/var/lab/scratch/anticheat/nixlab}")
ART=$(realpath -m -- "${ART:-/var/lab/rime-nix/artifacts/anticheat/nixos}")
[[ $LAB == /var/lab/*/* && $ART == /var/lab/*/* ]] || { echo "run.sh: LAB and ART must be under /var/lab" >&2; exit 2; }
KEYS=${KEYS:-/var/lab/rime-nix/scratch/anticheat/keys}   # the chain lab's THROWAWAY TEST db key (../anticheat/lab.sh)
OVMF_ART=${OVMF_ART:-/var/lab/rime-nix/artifacts/ovmf}  # Fedora 45's shim/GRUB and bootupd's static GRUB config
PIN=1c89083e451e891152365b799595cf7790a43325
mkdir -p "$LAB" "$ART"

nixc() {   # a rootful nix container on the rime-nix store; efivars masked (defence in depth; nvram-guard detects)
  sudo -n podman run --rm --privileged --memory=14g --memory-swap=14g \
    --mount type=tmpfs,destination=/sys/firmware/efi/efivars \
    -v /var/lab/rime-nix/nix:/nix -v "$WT:/work/wt:ro" -v "$LAB:/lab" -w /work/wt \
    -e PATH=/root/.nix-profile/bin:/nix/var/nix/profiles/default/bin:/nix/var/nix/profiles/default/sbin \
    -e SSL_CERT_FILE=/nix/var/nix/profiles/default/etc/ssl/certs/ca-bundle.crt \
    -e NIX_SSL_CERT_FILE=/nix/var/nix/profiles/default/etc/ssl/certs/ca-bundle.crt \
    -e "NIX_CONFIG=experimental-features = nix-command flakes
max-jobs = 2
cores = 6
sandbox = true
warn-dirty = false" \
    docker.io/nixos/nix:2.35.4 "$@"
}
probe() {
  sudo -n podman run --rm --device /dev/kvm --security-opt label=disable --memory=6g \
    -v "$LAB:/lab" -v "$ART:/out" -v "$HERE:/rig:ro" -e LAB=/lab -e OUT=/out rime-ovmf-anticheat "$@"
}
expr() {   # expr ATTR [signed]
  local a="flake = builtins.getFlake \"path:/work/wt\";"
  [[ ${2:-} == signed ]] && a+=" signature = /lab/in/kernel.sig;"
  echo "(import /work/wt/nix/probe/ovmf/anticheat-nixos/systems.nix { $a }).$1"
}

step_prep() {
  sudo -n podman image exists rime-ovmf-anticheat || { echo "run.sh: build ../anticheat first (its run.sh prep)" >&2; exit 2; }
  mkdir -p "$LAB/efi" "$LAB/in" "$LAB/keys"
  cp "$OVMF_ART"/work/efi/{shimx64.efi,grubx64.efi,mmx64.efi,BOOTX64.CSV} "$LAB/efi/"
  rm -rf "$LAB/grub2-static"; cp -r "$OVMF_ART/bootc-ref/grub2-static" "$LAB/"
  install -m 600 "$KEYS/test-db.key" "$LAB/keys/"; cp "$KEYS"/test-db.{crt,der} "$LAB/keys/"
  nixc sh -euc "k=\$(nix build --impure --no-link --print-out-paths --expr '$(expr unsignedKernel)')
    f=\$(nix eval --impure --raw --expr '$(expr kernelFile)')
    cp \$k/\$f /lab/in/bzImage.unsigned
    c=\$(nix build --impure --no-link --print-out-paths --expr '$(expr ubCert)')
    cp \$c/share/rime-anticheat/ub-kernel-signing.der /lab/in/ub-cert.der"
  chmod u+w "$LAB/in/bzImage.unsigned" "$LAB/in/ub-cert.der" 2>/dev/null || sudo -n chmod u+w "$LAB/in/bzImage.unsigned" "$LAB/in/ub-cert.der"
  probe -euc '
    K=/lab/keys
    sbsign --key $K/test-db.key --cert $K/test-db.crt --detached --output /lab/in/kernel.sig /lab/in/bzImage.unsigned
    O=/usr/share/edk2/ovmf
    qemu-img convert -O raw $O/OVMF_CODE_4M.secboot.qcow2 /lab/code.raw
    qemu-img convert -O raw $O/OVMF_VARS_4M.secboot.qcow2 /lab/secboot.raw   # Red Hat PK, Microsoft KEK + db
    g=$(cat /proc/sys/kernel/random/uuid)
    # The target state of docs/nixos/anticheat.md "Keys": Rime (here the TEST key) in db, Universal Blue the only MOK.
    virt-fw-vars --input /lab/secboot.raw --output /lab/vars-db-ub.fd --set-shim-verbose \
      --add-db "$g" $K/test-db.der --add-mok "$g" /lab/in/ub-cert.der >/dev/null
    # The same with dbx deleted (README.md "The event log"): only to fit OVMF'"'"'s 64 KiB TCG2 log area.
    virt-fw-vars --input /lab/vars-db-ub.fd --output /lab/vars-db-ub-nodbx.fd -d dbx >/dev/null
    # Universal Blue NOT enrolled (TEST in db only, dbx deleted): shim refuses the game kernel (README.md "Fallback").
    virt-fw-vars --input /lab/secboot.raw --output /lab/vars-db-only-nodbx.fd --set-shim-verbose \
      --add-db "$g" $K/test-db.der -d dbx >/dev/null
    virt-fw-vars --input /lab/vars-db-ub.fd --print --verbose 2>&1 | grep -E "^name=|CN=" | head -40
    openssl x509 -inform DER -in /lab/in/ub-cert.der -noout -subject -fingerprint -sha256
    openssl x509 -in $K/test-db.crt -noout -subject -fingerprint -sha256
    rpm -q edk2-ovmf qemu-system-x86-core swtpm' | tee "$ART/prep.txt"
}

step_gens() {
  local p
  p=$(nixc nix build --impure --no-link --print-out-paths --expr "$(expr toplevel signed)" 2>"$LAB/gens.log") \
    || { tail -30 "$LAB/gens.log"; exit 1; }
  printf '{"bls":{"gen1":"%s","gen2":"%s"}}\n' "$p" "$p" > "$LAB/gens.json"
  echo "toplevel $p" | tee "$ART/gens.txt"
  nixc sh -euc "t=$p; s=\$t/specialisation/anticheat
    echo default kernel \$(readlink -f \$t/kernel) initrd \$(readlink -f \$t/initrd)
    echo game    kernel \$(readlink -f \$s/kernel) initrd \$(readlink -f \$s/initrd)
    echo game    title \"\$(cat \$s/rime-boot-entry)\"
    echo game    params \$(cat \$s/kernel-params)
    echo default params \$(cat \$t/kernel-params)" | tee -a "$ART/gens.txt"
}

step_disk() {
  # mkdisk.sh (../boothook) builds the bls disk: GPT [ESP = /boot][ext4 root], generation 1 through nixos-install
  # (the Rime hook runs in its chroot). gen2 is the same toplevel, so the disk holds one generation.
  "$WT/tests/lab/nvram-guard" --out "$ART/nvram-guard" -- bash -c "$(declare -f nixc); WT='$WT' LAB='$LAB'; nixc nix shell \
    github:NixOS/nixpkgs/$PIN#{util-linux,dosfstools,mtools,e2fsprogs,btrfs-progs,nixos-install-tools,python3,gnused,findutils,coreutils} \
    -c env LAB=/lab GENS=/lab/gens.json bash /work/wt/nix/probe/ovmf/boothook/mkdisk.sh bls" > "$ART/mkdisk.log" 2>&1 \
    || { tail -40 "$ART/mkdisk.log"; exit 1; }
  grep -v '^copying path' "$ART/mkdisk.log" | grep -E 'rime-nixos.cfg|^--- |menuentry|set default|anticheat|nvram|NVRAM' | head -40
  sudo -n chown -R "$(id -u):$(id -g)" "$LAB/disks" 2>/dev/null || true
}

step_boots() {
  if pgrep -x Runner.Worker >/dev/null; then echo "run.sh: the self-hosted CI runner is running a job; not starting QEMU" >&2; exit 3; fi
  : > "$ART/results.tsv"
  local v rc=0
  for v in ${VARIANTS:-full-dbx no-dbx no-ub-mok no-ub-mok-nofallback}; do
    mkdir -p "$ART/$v"
    local vars=vars-db-ub.fd seq=oneshot
    case $v in
      no-dbx) vars=vars-db-ub-nodbx.fd ;;
      no-ub-mok) vars=vars-db-only-nodbx.fd seq=fallback ;;
      no-ub-mok-nofallback) vars=vars-db-only-nodbx.fd seq=nofallback ;;
    esac
    sudo -n podman run --rm --device /dev/kvm --security-opt label=disable --memory=6g \
      -v "$LAB:/lab" -v "$ART/$v:/out" -v "$HERE:/rig:ro" -e LAB=/lab -e OUT=/out \
      -e VARS="$vars" -e SEQ="$seq" rime-ovmf-anticheat /rig/boots.sh || rc=1
    sed "s/^/$v\t/" "$ART/$v/results.tsv" >> "$ART/results.tsv"
  done
  return "$rc"
}

step_varstores() {   # only the no-ub-mok varstore, for a lab prepared before it existed
  probe -euc '
    g=$(cat /proc/sys/kernel/random/uuid)
    virt-fw-vars --input /lab/secboot.raw --output /lab/vars-db-only-nodbx.fd --set-shim-verbose \
      --add-db "$g" /lab/keys/test-db.der -d dbx >/dev/null
    virt-fw-vars --input /lab/vars-db-only-nodbx.fd --print --verbose 2>&1 | grep -E "^name=|CN=" | head -40'
}

case "${1:-all}" in
  prep) step_prep ;; varstores) step_varstores ;; gens) step_gens ;; disk) step_disk ;; boots) step_boots ;;
  all) step_prep; step_gens; step_disk; step_boots ;;
  *) echo "usage: run.sh prep|varstores|gens|disk|boots|all" >&2; exit 2 ;;
esac
rc=$?
sudo -n chown -R "$(id -u):$(id -g)" "$ART" "$LAB" 2>/dev/null || true
[[ -f $ART/results.tsv ]] && cat "$ART/results.tsv"
exit "$rc"
