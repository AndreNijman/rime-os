#!/usr/bin/env bash
# The offline ISO, proven from the file that would be published: a real release, its real signatures, the real Rime
# MOK, OVMF with Secure Boot, and VMs with NO network card for every install and first boot.
#
#   offline.sh prep              firmware: Microsoft's keys only, and the same with the Rime MOK enrolled
#   offline.sh live [FW:MEDIA]   the three boots a published ISO is qualified on (uefi-sb USB, BIOS USB, UEFI CD);
#                                BIOS must reach the page that says Rime OS needs UEFI mode
#   offline.sh starts MEDIA N [FIRST]  N starts in a row with Secure Boot on (MEDIA usb | cdrom), each from a fresh varstore,
#                                up to the live kernel saying "Secure boot enabled"; one refusal fails it
#   offline.sh install KIND      plain | gaming | gb (LUKS, British keymap) | part (beside Windows)
#   offline.sh gui               the same, through the installer's window with a mouse and keyboard, gaming ticked
#   offline.sh firstboot KIND    first start, Secure Boot on, still no network card
#   offline.sh mok KIND          first start where only Microsoft's keys are known: the blue MOK screen, from the
#                                installer's own request and password; then mok-start KIND (Secure Boot on) and mok-again
#   offline.sh online KIND       a later start with a network: `rime trust --gate` and `rime update`
#   offline.sh negative CASE     path | signer | manifest | truncated | bios: refused by name, the disk untouched
#
# LAB (scratch, on a real disk), ISO (rime-os-x86_64.iso), PLAN (its .iso.json), MOK (rime-mok.der). Run as a user in
# the kvm group with qemu, swtpm-free OVMF (RIME_OVMF_SRC: OVMF_CODE.ms.fd, OVMF_VARS.ms.fd, OVMF_VARS.fd),
# virt-fw-vars, tesseract, mtools, gptfdisk, dosfstools, ntfs3g and xorriso on PATH. Disk images are files; nothing
# here opens a block device or the host's firmware variables. All output is under LAB/out.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; WT="$(realpath "$HERE/../../..")"
: "${LAB:?}" "${ISO:?}" "${PLAN:?}" "${MOK:?}"
OUT="$LAB/out"; mkdir -p "$OUT/starts"
export LAB_STARTS="$OUT/starts"   # what each VM did up to its kernel (iso-qualify.py record())
export RIME_OVMF="$LAB/fw"
USERPASS=labpass7 GBPASS='rime"lab42'
KARGS="console=tty0 console=ttyS0,115200 loglevel=7 systemd.show_status=1 systemd.log_target=kmsg plymouth.enable=0 rd.plymouth=0"
START_FREE_MB=${START_FREE_MB:-8192}
plan() { python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d["systems"][sys.argv[2]])' "$PLAN" "$1"; }

room() {   # wait until START_FREE_MB is available
  local free n=0
  while free=$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo); [ "$free" -lt "$START_FREE_MB" ]; do
    [ $((n++ % 10)) != 0 ] || echo "waiting for memory: $free MB available"
    sleep 30
  done
}

# QEMU is pinned. 11.1.2 now and then never completes a USB read; the firmware gives up after 5 s, goes on as if it had
# the data, and shim refuses a GRUB with a hole in it ("Verification failed: Security Violation").
QEMU_WANT=10.1.5 QEMU_PIN=github:NixOS/nixpkgs/b6018f87da91d19d0ab4cf979885689b469cdd41
pin_qemu() {
  local q
  q=$(qemu-system-x86_64 --version 2>/dev/null | sed -n '1s/.*version \([0-9.]*\).*/\1/p') || true
  if [ "$q" != "$QEMU_WANT" ]; then
    q=$(nix --extra-experimental-features 'nix-command flakes' build --no-link --print-out-paths "$QEMU_PIN#qemu_kvm" | grep qemu | head -1)
    export PATH="$q/bin:$PATH"
  fi
  q=$(qemu-system-x86_64 --version | sed -n '1s/.*version \([0-9.]*\).*/\1/p')
  [ "$q" = "$QEMU_WANT" ] || { echo "QEMU $q, not the pinned $QEMU_WANT" >&2; exit 1; }
  echo "QEMU $q; ISO $(stat -c %s "$ISO") bytes, sha256 $(sha256sum < "$ISO" | cut -d' ' -f1)"
}

step_starts() {
  python3 -I "$HERE/starts.py" "$WT/installer/iso-qualify.py" "$ISO" "$OUT" "$1" "$2" "$3"
}

step_prep() {
  local s="${RIME_OVMF_SRC:?}"
  mkdir -p "$RIME_OVMF"
  install -m0644 "$s/OVMF_CODE.ms.fd" "$RIME_OVMF/OVMF_CODE.secboot.fd"
  install -m0644 "$s/OVMF_VARS.ms.fd" "$RIME_OVMF/OVMF_VARS.secboot.fd"
  install -m0644 "$s/OVMF_VARS.fd" "$RIME_OVMF/OVMF_VARS.fd"
  openssl x509 -inform DER -in "$MOK" -out "$LAB/fw/mok.pem"
  virt-fw-vars --input "$RIME_OVMF/OVMF_VARS.secboot.fd" --output "$RIME_OVMF/vars-mok.fd" \
    --add-mok 605dab50-e046-4300-abb6-3dd810dd8b23 "$LAB/fw/mok.pem"
}

step_live() {
  local rc=0 f m x
  for x in "$@"; do
    f=${x%%:*} m=${x#*:}; room
    local want=(--expect-text '(?i)no internet connection'); [ "$f" != bios ] || want=(--expect-text '(?i)legacy BIOS mode')
    python3 -I "$WT/installer/iso-qualify.py" live --work "$OUT" --name "live-$f-$m" --iso "$ISO" --firmware "$f" \
      --media "$m" --mem 4096 --no-network --timeout 300 "${want[@]}" || rc=$?
  done
  return $rc
}

labdisk() {   # labdisk KIND NAME [BIOS]: a vfat RIMELAB image with go + answers.in
  local kind=$1 d=$LAB/run-$2 seam="${3:-}"
  rm -rf "$d/fs"; mkdir -p "$d/fs"
  { if [[ $kind == part ]]; then echo mode=partition; else echo mode=disk; fi
    printf '%s\n' username=alex "password=$USERPASS" "hostname=rime-lab-$kind" timezone=Australia/Perth locale=en_AU.UTF-8 mokpw=labmok12
    if [[ $kind == gb ]]; then printf '%s\n' keymap=gb encrypt=yes "lukspass=$GBPASS"; else printf '%s\n' keymap=us encrypt=no; fi
    [[ $kind != gaming ]] || echo gaming=yes
    echo confirmed=ERASE
  } > "$d/fs/answers.in"
  cat > "$d/fs/go" <<EOG
#!/bin/bash
exec > /dev/ttyS0 2>&1
echo "RIME-LAB-GO: started \$(date -u +%T)"
echo "RIME-LAB-GO: network: \$(ls /sys/class/net | tr '\n' ' ')"
T=\$(readlink -f /dev/disk/by-id/virtio-rimetarget)
id() { lsblk -bdnP -o MAJ:MIN,SIZE,WWN,SERIAL,PTUUID,PARTUUID,PARTTYPE "\$1" | head -1; }
{ cat /media/answers.in; echo "disk=\$T"; echo "confirm_disk_id=\$(id "\$T")"
  if grep -qx mode=partition /media/answers.in; then
    printf '%s\n' "target=\${T}5" "esp=\${T}4" "confirm_target=\${T}5" "confirm_target_id=\$(id "\${T}5")" "confirm_esp_id=\$(id "\${T}4")"
  else echo "confirm_target=\$T"; fi; } > /tmp/answers
s=\$(date +%s)
$seam RIME_EXTRA_KARGS="$KARGS" RIME_LUKS_PBKDF_MEMORY=65536 rime-install --headless /tmp/answers
rc=\$?
echo "RIME-LAB-GO: seconds=\$(( \$(date +%s) - s ))"
echo "RIME-LAB-GO: rc=\$rc"
cp /var/log/rime-install.log /media/ 2>/dev/null
sync; umount /media; poweroff
EOG
  rm -f "$d/lab.img"; truncate -s 32M "$d/lab.img"; mkfs.vfat -n RIMELAB "$d/lab.img" >/dev/null
  mcopy -i "$d/lab.img" "$d/fs/go" "$d/fs/answers.in" ::/
}

# Windows' ESP, MSR and NTFS, then an ESP for Rime and free space, as an owner prepares it by hand (or the app does).
windows_disk() {
  local img=$1 t; t=$(dirname "$1")
  rm -f "$img"; truncate -s 40G "$img"
  sgdisk -n 1:2048:+260M -t 1:ef00 -n 2:0:+16M -t 2:0c01 -n 3:0:+4G -t 3:0700 -n 4:0:+2G -t 4:ef00 -n 5:0:0 -t 5:8304 "$img" >/dev/null
  local n first last
  for n in 1 3 4; do
    first=$(sgdisk -i $n "$img" | sed -n 's/^First sector: \([0-9]*\).*/\1/p'); last=$(sgdisk -i $n "$img" | sed -n 's/^Last sector: \([0-9]*\).*/\1/p')
    truncate -s $(( (last - first + 1) * 512 )) "$t/p$n"
    case $n in
      1) mkfs.vfat -F 32 -n SYSTEM "$t/p1" >/dev/null; mmd -i "$t/p1" ::/EFI ::/EFI/Microsoft ::/EFI/Microsoft/Boot
         echo fixture-bootmgfw > "$t/bootmgfw.efi"; mcopy -i "$t/p1" "$t/bootmgfw.efi" ::/EFI/Microsoft/Boot/ ;;
      3) mkntfs -F -Q -q -L Windows -p "$first" -H 255 -S 63 "$t/p3" ;;
      4) mkfs.vfat -F 32 -n RIMEESP "$t/p4" >/dev/null ;;
    esac
    dd if="$t/p$n" of="$img" bs=1M seek=$((first / 2048)) conv=notrunc,sparse status=none; rm -f "$t/p$n"
  done
}
windows_hash() {   # partitions 1-3, byte for byte
  local last; last=$(sgdisk -i 3 "$1" | sed -n 's/^Last sector: \([0-9]*\).*/\1/p')
  dd if="$1" bs=1M skip=1 count=$(( (last + 1) / 2048 - 1 )) status=none | sha256sum | cut -d' ' -f1
  sgdisk -i 1 "$1" | grep GUID; sgdisk -i 2 "$1" | grep GUID; sgdisk -i 3 "$1" | grep GUID
}

step_install() {
  local kind=$1 d=$LAB/run-$1 rc=0 vt=()
  mkdir -p "$d"; labdisk "$kind" "$kind"; rm -f "$d"/{disk,pristine,mok}.raw "$d/installed"
  if [[ $kind == part ]]; then
    windows_disk "$d/disk.raw"; windows_hash "$d/disk.raw" > "$OUT/windows-before.txt"
  else truncate -s 24G "$d/disk.raw"; fi
  room
  python3 -I "$WT/nix/installer/lab/install-drive.py" --work "$d" --name "install-$kind" --iso "$ISO" --mem 4096 \
    --disk "$d/disk.raw" --labdisk "$d/lab.img" --no-network "${vt[@]}" --timeout 5400 || rc=$?
  cp "$d/install-$kind".{json,serial.log} "$d"/*.png "$OUT/" 2>/dev/null || true
  mcopy -n -i "$d/lab.img" ::/rime-install.log "$OUT/rime-install-$kind.log" || true
  if [[ $kind == part ]]; then
    windows_hash "$d/disk.raw" > "$OUT/windows-after.txt"
    cmp "$OUT/windows-before.txt" "$OUT/windows-after.txt" && echo "Windows' partitions: unchanged" || { echo "WINDOWS' PARTITIONS CHANGED"; rc=1; }
  fi
  # The disk as the installer left it: every first start begins from this copy, a repeated one too.
  [ $rc != 0 ] || { cp --reflink=auto "$d/disk.raw" "$d/pristine.raw"; touch "$d/installed"; }
  return $rc
}

step_gui() {   # the window itself, gaming ticked, encryption off
  local d=$LAB/run-gui rc=0
  rm -rf "$d"; mkdir -p "$d"; truncate -s 24G "$d/disk.raw"; room
  python3 -I "$HERE/gui-drive.py" --work "$d" --iso "$ISO" --disk "$d/disk.raw" --password "$USERPASS" --timeout 3600 || rc=$?
  cp "$d"/gui*.{png,json,serial.log} "$OUT/" 2>/dev/null || true
  [ $rc != 0 ] || touch "$d/installed"
  return $rc
}

step_guistart() {   # the disk the window installed, to its login screen
  local d=$LAB/run-gui rc=0
  installed "$d"; room
  python3 -I "$HERE/gui-drive.py" --work "$d" --iso "$ISO" --disk "$d/disk.raw" --password "$USERPASS" --start "$RIME_OVMF/vars-mok.fd" || rc=$?
  cp "$d"/gui*.{png,json,serial.log} "$OUT/" 2>/dev/null || true
  return $rc
}

installed() {   # a start proves nothing unless the install that made the disk finished
  [ -e "$1/installed" ] || { echo "$1 holds no finished install: nothing to start" >&2; exit 4; }
}

step_start() {   # step_start KIND NAME [extra iso-qualify arguments]
  local kind=$1 name=$2 rc=0 var=plain gaming=no x=(); shift 2
  if [[ $kind == gaming ]]; then var=plain-gaming gaming=yes; fi
  [[ $kind != gb ]] || x=(--luks-passphrase "$GBPASS" --luks-layout gb)
  [[ $kind != part ]] || x=(--expect-windows-entry)
  local d=$LAB/run-$kind disk=disk.raw vars=$RIME_OVMF/vars-mok.fd
  installed "$d"
  case $name in
    firstboot-*) [ ! -e "$d/pristine.raw" ] || cp --reflink=auto "$d/pristine.raw" "$d/disk.raw" ;;
    mok-start-*) disk=mok.raw vars=$d/mok-$kind.vars.fd ;;
    mok-again-*) disk=mok.raw vars=$d/mok-start-$kind.vars.fd ;;
  esac
  room
  python3 -I "$WT/installer/iso-qualify.py" firstboot --nixos --display --work "$LAB/run-$kind" --name "$name" \
    --disk "$d/$disk" --vars-template "$vars" --mem 4096 --user alex --password "$USERPASS" \
    --timeout 600 --expect-system "$(plan $var)" --expect-gaming $gaming --expect-nocow --expect-host "rime-lab-$kind" \
    --expect-tz Australia/Perth --expect-lang en_AU.UTF-8 "${x[@]}" "$@" || rc=$?
  cp "$LAB/run-$kind/$name".{json,png,serial.log} "$OUT/" 2>/dev/null || true
  return $rc
}

step_mok() {   # the first start of a machine that only knows Microsoft's keys: the blue screen, as the installer says
  local kind=$1 d=$LAB/run-$1 rc=0
  installed "$d"; rm -f "$d"/mok-*; cp --reflink=auto "$d/pristine.raw" "$d/mok.raw"; room
  python3 -I "$HERE/mok-drive.py" --work "$d" --name "mok-$kind" --disk "$d/mok.raw" --vars "$d/install-$kind.vars.fd" \
    --password labmok12 || rc=$?
  cp "$d/mok-$kind".{json,serial.log} "$d/mok-$kind"-*.png "$OUT/" 2>/dev/null || true
  return $rc
}

# A changed copy of the ISO. The live environment is the published one except where the case is about it: the engine
# reads its stamps from a directory on the lab disk (RIME_NIXOS_STAMPS) only when the case has to get past the
# image's SHA-256, which otherwise names every change first (the `truncated` case).
step_negative() {
  local case=$1 d=$LAB/run-neg-$1 rc=0 want seam="" iso="$ISO" before
  rm -rf "$d"; mkdir -p "$d/x"; truncate -s 24G "$d/disk.raw"
  before=$(stat -c %b "$d/disk.raw")
  case $case in
    bios) want='legacy BIOS mode' seam='RIME_EFI_SYSFS=/nonexistent' ;;
    manifest)
      # The signed record with one byte of its layer changed.
      seam='RIME_NIXOS_STAMPS=/tmp/stamps' want='release manifest does not match its signed digest' ;;
    path|signer|truncated)
      xorriso -osirrox on -indev "$ISO" -extract /nix-cache.img "$d/x/nix-cache.img" >/dev/null 2>&1
      chmod u+w "$d/x/nix-cache.img"
      if [[ $case == truncated ]]; then
        # One byte in the middle, size unchanged: the stamp's SHA-256 names it.
        printf '\xff' | dd of="$d/x/nix-cache.img" bs=1 seek=1500000000 conv=notrunc status=none
        want='it is damaged \(its SHA-256'
      else
        unsquashfs -q -n -d "$d/x/c" "$d/x/nix-cache.img" >/dev/null; rm "$d/x/nix-cache.img"; chmod -R u+w "$d/x/c"
        python3 -I "$HERE/spoil-cache.py" "$case" "$d/x/c" "$(plan plain)"
        mksquashfs "$d/x/c" "$d/x/nix-cache.img" -comp zstd -b 1M -noD -all-root -no-progress >/dev/null; rm -rf "$d/x/c"
        seam='RIME_NIXOS_STAMPS=/tmp/stamps'
        if [[ $case == path ]]; then want='was changed or damaged since it was signed'; else want='it is not signed by rime-cache-1'; fi
      fi
      # Written as a new image with the published one's boot setup replayed; appending a session to a hybrid ISO
      # leaves a tree that nothing can read. Every other file is copied as it is.
      rm -f "$d/x/spoilt.iso"
      xorriso -indev "$ISO" -outdev "$d/x/spoilt.iso" -boot_image any replay -overwrite on \
        -map "$d/x/nix-cache.img" /nix-cache.img -commit >/dev/null 2>&1
      xorriso -indev "$d/x/spoilt.iso" -report_system_area plain 2>/dev/null | grep -q 'grub2-mbr.*GPT'
      printf '%s %s\n' "$(sha256sum < "$d/x/nix-cache.img" | cut -d' ' -f1)" "$(stat -c %s "$d/x/nix-cache.img")" > "$d/x/stamp"
      iso="$d/x/spoilt.iso" ;;
    *) echo "unknown case $case" >&2; return 2 ;;
  esac
  labdisk plain "neg-$case" "$seam"
  if [[ -n $seam && $case != bios ]]; then
    # The published stamps, with what the case changed.
    { echo 'cp -r /usr/lib/rime-installer /tmp/stamps'
      if [[ $case == manifest ]]; then
        echo 'l=$(python3 -I -c "import json;print(json.load(open(\"/tmp/stamps/nixos-release/manifest/manifest.json\"))[\"layers\"][0][\"digest\"].split(\":\")[1])"); sed -i "s/\"release\":\"20/\"release\":\"21/" /tmp/stamps/nixos-release/manifest/$l'
      else echo "echo '$(cat "$d/x/stamp")' > /tmp/stamps/nixos-cache-image"; fi
    } > "$d/pre"
    sed -i "/^s=/{
r $d/pre
N
}" "$d/fs/go"
    mcopy -o -i "$d/lab.img" "$d/fs/go" ::/go
  fi
  room
  python3 -I "$WT/nix/installer/lab/install-drive.py" --work "$d" --name "neg-$case" --iso "$iso" --mem 4096 \
    --disk "$d/disk.raw" --labdisk "$d/lab.img" --no-network --timeout 3600 --expect-refused "$want" || rc=$?
  cp "$d/neg-$case".{json,serial.log} "$OUT/" 2>/dev/null || true
  if [ "$(stat -c %b "$d/disk.raw")" = "$before" ]; then echo "$case: the disk image still has no written block"
  else echo "$case: THE DISK WAS WRITTEN"; rc=1; fi
  rm -rf "$d/x" "$d/disk.raw"
  return $rc
}

# One VM of this lab at a time, whoever starts it: a second run waits here, before it looks at the memory.
exec 9> "$LAB/one-vm.lock"; flock 9
case "${1:-}" in prep) ;; *) pin_qemu ;; esac
case "${1:-}" in
  prep) step_prep ;;
  starts) step_starts "${2:?}" "${3:?}" "${4:-1}" ;;
  live) step_live ${2:-uefi-sb:usb bios:usb uefi:cdrom} ;;
  install) step_install "${2:?}" ;;
  gui) step_gui ;;
  gui-start) step_guistart ;;
  firstboot) step_start "${2:?}" "firstboot-$2" --no-network ;;
  online) step_start "${2:?}" "online-$2" --online ;;
  mok) step_mok "${2:?}" ;;
  mok-start | mok-again) step_start "${2:?}" "$1-$2" --no-network ;;
  negative) step_negative "${2:?}" ;;
  *) sed -n 5,17p "$0" >&2; exit 2 ;;
esac
