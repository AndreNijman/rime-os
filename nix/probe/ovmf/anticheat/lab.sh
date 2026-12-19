#!/usr/bin/env bash
# lab.sh: the anti-cheat boot entry lab, INSIDE the rime-ovmf-anticheat container (README.md here). Every disk,
# varstore, TPM state and key is a file under $LAB; the only private key is a throwaway TEST key made here.
#
# Inputs ($LAB/in, put there by run.sh prep):
#   ub-vmlinuz      Universal Blue's signed kernel image, byte for byte as the vendor RPM ships it
#   ub-cert.der     Universal Blue's kernel signing certificate (akmods-ublue.der), the MOK the game entry needs
#   efi/            Fedora 45's shimx64.efi, grubx64.efi, mmx64.efi (the OVMF probe's, rpm -K checked there)
#
# Scenario `chain` (the question that decides whether the design can pass at all): can ONE machine boot BOTH
#   - a kernel signed by the distribution's own key that sits in firmware db (Rime's key, here the TEST key), and
#   - Universal Blue's kernel through its MOK,
# with MokList holding ONLY Universal Blue's certificate? Epic's EAC Linux v2 FAQ requires every enrolled MOK to be
# on its well-known list and tells users to put their own keys in db instead. Controls prove which store admitted
# which kernel. Each boot runs a busybox initrd that reports what the kernel sees and dumps the TPM event log.
#
# Usage: lab.sh chain | case NAME
set -euo pipefail
LAB=${LAB:-/lab}
OUT=${OUT:-/out}
IN=$LAB/in
W=$LAB/work
K=$LAB/keys
OVMF=/usr/share/edk2/ovmf
ESP_TYPE=C12A7328-F81F-11D2-BA4B-00A0C93EC93B
ESP_VOLID=41435453   # FAT volume id -> GRUB uuid "4143-5453"
ESP_UUID=4143-5453
# The anti-cheat entry's command line (nix/modules/anticheat.nix keeps the same list).
AC_PARAMS="lockdown=integrity module.sig_enforce=1 sysctl.kernel.kexec_load_disabled=1 intel_iommu=on iommu.passthrough=0 lsm=lockdown,landlock,yama,bpf"
mkdir -p "$W" "$K" "$OUT"
say() { printf '>> %s\n' "$*"; }
die() { printf 'FATAL: %s\n' "$*" >&2; exit 1; }

keys() {
  if [[ ! -f $K/test-db.key ]]; then
    openssl req -new -x509 -newkey rsa:2048 -nodes -sha256 -days 3650 \
      -subj "/CN=Rime anti-cheat lab TEST db key (throwaway, DO NOT TRUST)/" \
      -keyout "$K/test-db.key" -out "$K/test-db.crt" 2>/dev/null
    openssl x509 -in "$K/test-db.crt" -outform DER -out "$K/test-db.der"
    chmod 600 "$K/test-db.key"
  fi
}

kernels() {
  cp "$IN/ub-vmlinuz" "$W/ub.efi"
  cp "$IN/ub-vmlinuz" "$W/unsigned.efi"; sbattach --remove "$W/unsigned.efi" >/dev/null
  sbsign --key "$K/test-db.key" --cert "$K/test-db.crt" --output "$W/test.efi" "$W/unsigned.efi" 2>/dev/null
  rm -f "$W/unsigned.efi"
  {
    echo "ub-vmlinuz sha256 $(sha256sum "$IN/ub-vmlinuz" | cut -d' ' -f1)"
    openssl x509 -inform DER -in "$IN/ub-cert.der" -noout -subject -fingerprint -sha256
    for k in ub test; do
      echo "--- $k.efi"; sbverify --list "$W/$k.efi" 2>&1 | sed 's/^/    /'
    done
    openssl x509 -inform DER -in "$IN/ub-cert.der" -out "$W/ub-cert.pem"
    sbverify --cert "$W/ub-cert.pem" "$W/ub.efi" 2>&1 | sed 's/^/ub.efi vs ub-cert: /'
    if sbverify --cert "$W/ub-cert.pem" "$W/test.efi" >/dev/null 2>&1; then die "test.efi verifies against the UB cert"; fi
    sbverify --cert "$K/test-db.crt" "$W/test.efi" 2>&1 | sed 's/^/test.efi vs test-db: /'
  } | tee "$OUT/kernels.txt"
}

vars() {
  cd "$W"
  qemu-img convert -O raw "$OVMF/OVMF_CODE_4M.secboot.qcow2" code.raw
  qemu-img convert -O raw "$OVMF/OVMF_VARS_4M.secboot.qcow2" secboot.raw   # Red Hat PK, Microsoft KEK + db
  local g; g=$(cat /proc/sys/kernel/random/uuid)
  # db-ub: the target state: Rime's key (TEST) appended to db, Universal Blue's the only MOK.
  virt-fw-vars --input secboot.raw --output vars-db-ub.fd --set-shim-verbose \
    --add-db "$g" "$K/test-db.der" --add-mok "$g" "$IN/ub-cert.der"
  # ub: Universal Blue's MOK only; Rime's key nowhere (control for test.efi).
  virt-fw-vars --input secboot.raw --output vars-ub.fd --set-shim-verbose --add-mok "$g" "$IN/ub-cert.der"
  # db: Rime's key in db, no MOK (control for ub.efi).
  virt-fw-vars --input secboot.raw --output vars-db.fd --set-shim-verbose --add-db "$g" "$K/test-db.der"
  # mokrime: today's laptop shape, Rime's key as a MOK next to Universal Blue's (boots; fails EAC's MOK rule).
  virt-fw-vars --input secboot.raw --output vars-mokrime.fd --set-shim-verbose \
    --add-mok "$g" "$IN/ub-cert.der" --add-mok "$g" "$K/test-db.der"
  for v in vars-db-ub.fd vars-ub.fd vars-db.fd vars-mokrime.fd; do
    echo "===== $v"; virt-fw-vars --input "$v" --print --verbose 2>&1 | grep -E '^name=|MokList|CN=' | head -40
  done > "$OUT/vars.txt"
}

initrd() {
  local I=$W/initrd
  rm -rf "$I"; mkdir -p "$I"/{bin,dev,proc,sys,run,tmp,etc}
  cp "$(command -v busybox)" "$I/bin/busybox"
  cp "$(command -v mokutil)" "$I/bin/mokutil"
  ldd "$(command -v mokutil)" | grep -oE '/[^ ]+' | sort -u | while read -r so; do
    mkdir -p "$I$(dirname "$so")"; cp -L "$so" "$I$so"
  done
  cat > "$I/init" <<'INIT'
#!/bin/busybox sh
/bin/busybox --install -s /bin
export PATH=/bin
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev
exec </dev/console >/dev/console 2>&1
mount -t securityfs securityfs /sys/kernel/security
mount -t efivarfs efivarfs /sys/firmware/efi/efivars
echo 1 > /proc/sys/kernel/printk
p() { echo "RIME-AC: $*"; }
p "reached: kernel=$(uname -r)"
p "cmdline: $(cat /proc/cmdline)"
p "mokutil --sb-state: $(mokutil --sb-state 2>&1 | tr '\n' ' ')"
p "lockdown: $(cat /sys/kernel/security/lockdown 2>&1)"
p "lsm: $(cat /sys/kernel/security/lsm 2>&1)"
p "sig_enforce: $(cat /sys/module/module/parameters/sig_enforce 2>&1)"
p "kexec_load_disabled: $(cat /proc/sys/kernel/kexec_load_disabled 2>&1)"
p "iommu: $(ls /sys/class/iommu 2>&1 | tr '\n' ' ') groups=$(ls /sys/kernel/iommu_groups 2>/dev/null | wc -l)"
p "iommu-dmesg: $(dmesg | grep -iE 'DMAR: IOMMU enabled|iommu: Default domain type' | tr '\n' '|')"
p "tpm: major=$(cat /sys/class/tpm/tpm0/tpm_version_major 2>&1)"
mokutil --list-enrolled 2>&1 | grep -E 'Subject:|is empty' | sed 's/^/RIME-AC: enrolled| /'
dmesg | grep -E 'Loaded X\.509|Loading X\.509|Secure boot|Kernel is locked down|Lockdown' | sed 's/^/RIME-AC: dmesg| /'
if [ -r /sys/kernel/security/tpm0/binary_bios_measurements ]; then
  echo "RIME-AC: EVENTLOG-BEGIN"
  base64 /sys/kernel/security/tpm0/binary_bios_measurements
  echo "RIME-AC: EVENTLOG-END"
fi
p "DONE, powering off"
sync
poweroff -f
INIT
  chmod 755 "$I/init"
  (cd "$I" && find . | sort | cpio -o -H newc --quiet | gzip -9) > "$W/initrd.img"
  rm -rf "$I"
}

# One ESP per kernel: shim as the removable path, GRUB beside it reading a one-entry grub.cfg.
esp() {   # esp NAME KERNEL PARAMS
  local n=$1 k=$2 params=$3 d=$W/esp-$1
  rm -rf "$d"; mkdir -p "$d/EFI/BOOT" "$d/probe"
  cp "$IN/efi/shimx64.efi" "$d/EFI/BOOT/BOOTX64.EFI"
  cp "$IN/efi/grubx64.efi" "$IN/efi/mmx64.efi" "$d/EFI/BOOT/"
  cp "$W/$k.efi" "$d/probe/vmlinuz.efi"; cp "$W/initrd.img" "$d/probe/initrd.img"
  cat > "$d/EFI/BOOT/grub.cfg" <<CFG
set timeout=0
search --no-floppy --fs-uuid --set=root $ESP_UUID
menuentry 'anticheat lab: $n' {
  linux (\$root)/probe/vmlinuz.efi console=ttyS0,115200 panic=5 $params
  initrd (\$root)/probe/initrd.img
}
CFG
  rm -f "$W/esp-$n.fat"; truncate -s 64M "$W/esp-$n.fat"
  mkfs.vfat -F 32 -i "$ESP_VOLID" -n ACLAB "$W/esp-$n.fat" >/dev/null
  mcopy -s -i "$W/esp-$n.fat" "$d"/* ::/
  rm -f "$W/disk-$n.img"; truncate -s 66M "$W/disk-$n.img"
  printf 'label: gpt\nstart=2048, size=131072, type=%s, name="EFI System Partition"\n' "$ESP_TYPE" | sfdisk -q "$W/disk-$n.img"
  dd if="$W/esp-$n.fat" of="$W/disk-$n.img" bs=512 seek=2048 conv=notrunc status=none
}

# run_case NAME DISK VARS EXPECT(boots|refused)
run_case() {
  local name=$1 disk=$2 vars=$3 expect=$4
  local s=$OUT/$name.serial.log t=${BOOT_TIMEOUT:-180}
  cd "$W"
  cp "$vars" "run-$name.vars.fd"
  rm -rf "tpm-$name"; mkdir -p "tpm-$name"
  swtpm socket --tpm2 --tpmstate "dir=$W/tpm-$name" --ctrl "type=unixio,path=$W/tpm-$name/sock" \
    --flags startup-clear --log "file=$OUT/$name.swtpm.log,level=1" &
  local swpid=$!
  for _ in $(seq 50); do [[ -S $W/tpm-$name/sock ]] && break; sleep 0.1; done
  : > "$s"
  say "case $name: $disk + $vars, expect $expect"
  local start=$SECONDS rc=0
  timeout --signal=KILL "$t" qemu-system-x86_64 \
    -machine q35,smm=on,accel=kvm,kernel-irqchip=split -cpu host -m 2048 -smp 2 \
    -device intel-iommu,intremap=on \
    -global driver=cfi.pflash01,property=secure,value=on -global ICH9-LPC.disable_s3=1 \
    -drive if=pflash,unit=0,format=raw,readonly=on,file="$W/code.raw" \
    -drive if=pflash,unit=1,format=raw,file="run-$name.vars.fd" \
    -drive if=virtio,format=raw,file="$disk",snapshot=on \
    -chardev "socket,id=chrtpm,path=$W/tpm-$name/sock" -tpmdev emulator,id=tpm0,chardev=chrtpm -device tpm-crb,tpmdev=tpm0 \
    -serial "file:$s" -display none -no-reboot -nic none 2>"$OUT/$name.qemu.stderr" || rc=$?
  kill "$swpid" 2>/dev/null || true; wait "$swpid" 2>/dev/null || true
  local secs=$(( SECONDS - start ))
  sed -e 's/\x1b\[[0-9;?]*[A-Za-z]//g' -e 's/\r//g' "$s" > "$OUT/$name.serial.txt"
  local x=$OUT/$name.serial.txt got=unknown
  if grep -a -q 'RIME-AC: DONE' "$x"; then got=boots
  elif grep -a -q 'bad shim signature' "$x" && ! grep -a -q 'RIME-AC: reached' "$x"; then got=refused; fi
  if grep -a -q 'RIME-AC: EVENTLOG-BEGIN' "$x"; then
    sed -n '/RIME-AC: EVENTLOG-BEGIN/,/RIME-AC: EVENTLOG-END/p' "$x" | sed '1d;$d' | base64 -d > "$OUT/$name.eventlog.bin"
    tpm2_eventlog "$OUT/$name.eventlog.bin" > "$OUT/$name.eventlog.yaml" 2>&1 || true
  fi
  local verdict=FAIL
  [[ $got == "$expect" ]] && verdict=PASS
  printf '%s\t%s\texpect=%s\tgot=%s\tqemu_rc=%s\t%ss\n' "$verdict" "$name" "$expect" "$got" "$rc" "$secs" | tee -a "$OUT/results.tsv"
  rm -f "run-$name.vars.fd"
}

CHAIN_CASES=(
  # The target state: both kernels boot on one varstore whose only MOK is Universal Blue's.
  "ub-dbub     disk-ub.img     vars-db-ub.fd    boots"
  "test-dbub   disk-test.img   vars-db-ub.fd    boots"
  # Controls: which store admitted which kernel.
  "test-ub     disk-test.img   vars-ub.fd       refused"
  "ub-db       disk-ub.img     vars-db.fd       refused"
  # Today's laptop shape (Rime's key as a MOK): the game kernel still boots, so only the MOK list tells them apart.
  "ub-mokrime  disk-ub.img     vars-mokrime.fd  boots"
)

chain() {
  keys; kernels; vars; initrd
  esp ub ub "$AC_PARAMS"
  esp test test "$AC_PARAMS"
  : > "$OUT/results.tsv"
  for c in "${CHAIN_CASES[@]}"; do
    # shellcheck disable=SC2086
    run_case $c
  done
  ! grep -q '^FAIL' "$OUT/results.tsv"
}

case "${1:-}" in
  chain) chain ;;
  case) shift; for c in "${CHAIN_CASES[@]}"; do [[ ${c%% *} == "$1" ]] && { run_case $c; exit; }; done; die "no case $1" ;;
  *) die "usage: lab.sh chain | case NAME" ;;
esac
