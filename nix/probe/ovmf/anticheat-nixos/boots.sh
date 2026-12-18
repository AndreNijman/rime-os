#!/bin/bash
# boots.sh: the four boots of the anti-cheat NixOS lab, inside rime-ovmf-anticheat (run.sh boots). One qcow2 overlay
# of the installed disk, one varstore and one swtpm state carry over from boot to boot, as on a real machine. The
# GRUB menu is never touched: what boots is what the default and the one-shot select. Verdicts come from positive
# serial markers only (verdict.py); a boot that times out is a FAIL.
set -euo pipefail
R=$LAB/run
rm -rf "$R"; mkdir -p "$R/tpm"
qemu-img create -q -f qcow2 -F raw -b "$LAB/disks/bls/disk.raw" "$R/overlay.qcow2"
cp "$LAB/${VARS:-vars-db-ub.fd}" "$R/vars.fd"
echo ">> varstore ${VARS:-vars-db-ub.fd}"

boot() {   # boot N ACTION
  local n=$1 action=$2 s=$OUT/boot$1.serial.log rc=0 start=$SECONDS
  swtpm socket --tpm2 --tpmstate "dir=$R/tpm" --ctrl "type=unixio,path=$R/tpm/sock" \
    --flags startup-clear --log "file=$OUT/boot$n.swtpm.log,level=1" &
  local sw=$!
  for _ in $(seq 50); do [[ -S $R/tpm/sock ]] && break; sleep 0.1; done
  echo ">> boot $n: action=$action"
  timeout --signal=KILL "${BOOT_TIMEOUT:-420}" qemu-system-x86_64 \
    -machine q35,smm=on,accel=kvm,kernel-irqchip=split -cpu host -m 3072 -smp 4 \
    -device intel-iommu,intremap=on \
    -global driver=cfi.pflash01,property=secure,value=on -global ICH9-LPC.disable_s3=1 \
    -drive if=pflash,unit=0,format=raw,readonly=on,file="$LAB/code.raw" \
    -drive if=pflash,unit=1,format=raw,file="$R/vars.fd" \
    -drive if=virtio,format=qcow2,file="$R/overlay.qcow2" \
    -chardev "socket,id=chrtpm,path=$R/tpm/sock" -tpmdev emulator,id=tpm0,chardev=chrtpm -device tpm-crb,tpmdev=tpm0 \
    -fw_cfg "name=opt/rime/action,string=$action" \
    -serial "file:$s" -display none -no-reboot -nic none 2>"$OUT/boot$n.qemu.stderr" || rc=$?
  kill "$sw" 2>/dev/null || true; wait "$sw" 2>/dev/null || true
  sed -e 's/\x1b\[[0-9;?]*[A-Za-z]//g' -e 's/\r//g' "$s" > "$OUT/boot$n.serial.txt"
  echo ">> boot $n: qemu rc=$rc, $(( SECONDS - start ))s"
  echo "$(( SECONDS - start ))" > "$OUT/boot$n.seconds"
}

case ${SEQ:-oneshot} in
  oneshot) boot 1 boot-once; boot 2 none; boot 3 boot-once-cancel; boot 4 none ;;
  # Universal Blue's certificate NOT enrolled: a pending one-shot meets shim's refusal (fallback), then the hook clears
  # one its menu leaves out (stale-hook).
  fallback) boot 1 force-oneshot; boot 2 none; boot 3 stale-hook; boot 4 none ;;
  # The mutant: the same pending one-shot with the menu's `set fallback=` lines removed.
  nofallback) boot 1 force-oneshot-nofallback; BOOT_TIMEOUT=${MUTANT_TIMEOUT:-300} boot 2 none ;;
esac
SEQ=${SEQ:-oneshot} python3 -I /rig/verdict.py "$OUT"
