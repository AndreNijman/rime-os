# mksticks.sh: from the ISO itself, without the package cache: as it is, with one changed byte in the initrd, and in the kernel
set -euo pipefail; W=${LABROOT:?}; . $W/env.sh; G=$W/lab/grub; mkdir -p $G; cd $G; rm -f ./*.iso
xorriso -indev "$ISO" -outdev chk-good.iso -boot_image any replay -overwrite on -rm /nix-cache.img -- -commit >/dev/null 2>&1
for f in vmlinuz initrd.img; do n=initrd; [ $f = initrd.img ] || n=kernel; cp --reflink=auto chk-good.iso chk-$n.iso
  read -r L S < <(xorriso -indev chk-good.iso -find /images/pxeboot/$f -exec report_lba 2>/dev/null | sed -n 's/^File data lba: *[0-9]* , *\([0-9]*\) , *[0-9]* , *\([0-9]*\) .*/\1 \2/p')
  python3 -I -c 'import sys; f=open(sys.argv[1],"r+b"); o=int(sys.argv[2]); f.seek(o); b=f.read(1); f.seek(o); f.write(bytes([b[0]^255])); print(sys.argv[1],"byte",o)' chk-$n.iso $((L*2048+S/2)); done
mkdir -p $W/tmp/new; rm -f $W/tmp/new/grub.cfg; xorriso -osirrox on -indev "$ISO" -extract /boot/grub2/grub.cfg $W/tmp/new/grub.cfg >/dev/null 2>&1; chmod u+w $W/tmp/new/grub.cfg; grep -q '1 = 1' $W/tmp/new/grub.cfg || echo 'AN OLD MENU'; ls -l
