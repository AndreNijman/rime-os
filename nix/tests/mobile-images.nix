# Rime Mobile's image set (nix/mobile/images, docs/mobile/images.md), with a stand-in kernel, device tree and system.
#
#   mobile-images   the real builder makes a set, the checker accepts it, and refuses it once broken in each way that
#                   matters: another slot, another phone, a rollback index above stock's, and the rest of
#                   mobile-images.py. Its structure equals a signed OmaMobile release's.
#   mobile-stage1   the set's own ramdisk boots in an emulated arm64 machine with a disk laid out like the phone's:
#                   only slot B's boot images and userdata can change; a wrong slot, board or userdata changes
#                   nothing and leaves a root shell on USB. No KVM: the machine is another architecture, so it is emulated everywhere.
#   mobile-slot-success  the tool that tells the bootloader a slot works (nix/mobile/slot-success), on made-up devinfo.
#
# mobile-images-omamobile.json is `rime-mobile-image-check --structure` on the five images of OmaMobile's cheetah
# release 2026.11.24 (its SHA256SUMS verified against release key 20567593566EEEE2DD8864608632C8075EB94673).
{ pkgs, self }:

let
  inherit (pkgs) lib;
  armPkgs = import self.inputs.nixpkgs { system = "aarch64-linux"; };
  mobile = import ../mobile/images { inherit pkgs; hostPkgs = armPkgs; };
  kernel = armPkgs.linux;
  sh = "${armPkgs.busybox}/bin";
  python = "${lib.getExe armPkgs.python3Minimal} -I -B";

  slotTest = pkgs.writeText "slot-test.py" ''
    import sys
    sys.path.insert(0, "${../mobile/slot-success}")
    import rime_slot_success as tool
    tool.BOOTCONFIG = "/bootconfig"
    sys.exit(tool.main() if sys.argv[1] == "shipped" else tool.main(confirmed={(3, 19)}))
  '';

  # A system that reports what it can write and turns the machine off.
  system = pkgs.writeTextFile {
    name = "rime-mobile-test-system";
    executable = true;
    destination = "/init";
    text = ''
      #!${sh}/sh
      export PATH=${sh}
      echo "TEST system started" > /dev/kmsg
      for p in /sys/block/vd*/vd*; do
        name=$(sed -n 's/^PARTNAME=//p' $p/uevent)
        echo "TEST ro $name $(cat $p/ro)" > /dev/kmsg
        [ "$name" = userdata ] || echo written | dd of=/dev/''${p##*/} conv=fsync 2>/dev/null
      done
      disk=$(dirname $(grep -l PARTNAME=userdata /sys/block/vd*/vd*/uevent))
      disk=$(basename $(dirname $disk))
      [ -e /dev/$disk ] || echo "TEST disk node absent" > /dev/kmsg
      echo "TEST root MiB $(df -m / | tail -n 1 | awk '{print $2}')" > /dev/kmsg
      # The slot tool: as shipped it writes nothing to this devinfo version, and told that the version is confirmed it
      # sets the one bit through the guard's read-only flags.
      devinfo=$(basename $(dirname $(grep -lx PARTNAME=devinfo /sys/class/block/*/uevent)))
      slot() { dd if=/dev/$devinfo bs=1 skip=52 count=4 2>/dev/null | hexdump -e '4/1 "%02x"'; }
      # The nixpkgs kernel has no /proc/bootconfig.
      printf 'androidboot.slot_suffix = "_b"\n' > /bootconfig
      mark() { ${python} ${slotTest} "$1" > /dev/kmsg 2>&1; }
      mark shipped
      echo "TEST slot shipped $? $(slot)" > /dev/kmsg
      mark confirmed
      echo "TEST slot confirmed $? $(slot) ro $(cat /sys/class/block/$devinfo/ro /sys/class/block/''${devinfo%[0-9]}/ro | tr '\n' ' ')" > /dev/kmsg
      sync
      mount -o remount,ro /
      poweroff -f
    '';
  };

  phone = {
    kernelImage = "${kernel}/Image";
    dtb = pkgs.runCommand "rime-mobile-test.dtb" { nativeBuildInputs = [ pkgs.dtc ]; } "dtc -q -@ -O dtb -o $out ${./mobile-images-board.dts}";
  };
  set = mobile.mkImageSet (phone // {
    rootfs = mobile.mkRootImage { toplevel = system; };
  });

  rescue = mobile.mkRescueSet (phone // { tools = [ "${../mobile/power}/rescue-sleep.sh" ]; });

  # For a phone with nobody beside it.
  alone = mobile.mkRescueSet (phone // { tools = [ "${../mobile/stage1}/alone.sh" ]; });

  # The nixpkgs kernel has the disk and USB drivers as modules; the phone's has them built in. dummy_hcd is a USB
  # controller cabled to itself, so the machine is both the phone and the computer it is plugged into. /test-init loads it and then
  # runs the ramdisk's own /init. In rescue nothing else can report, so a watcher does.
  testInit = pkgs.writeScript "test-init" ''
    #!/bin/sh
    export PATH=${sh}
    # A background job reads from /dev/null, and /init has not mounted /dev yet.
    mount -t devtmpfs devtmpfs /dev
    for m in $(cat /test-modules/order); do insmod /test-modules/$m; done
    (
      until dmesg 2>/dev/null | grep -q 'rime: staying in rescue'; do sleep 1; done
      # Nobody at the cable, and then a kernel that hangs as well.
      if grep -q rime.test=silent /proc/cmdline; then exit; fi
      if grep -q rime.test=hang /proc/cmdline; then
        until dmesg | grep -q 'rime: left alone, this'; do sleep 1; done
        sleep 8
        echo "TEST hanging the kernel" > /dev/kmsg
        echo c > /proc/sysrq-trigger
      fi
      sleep 1
      for p in /sys/block/vd*/vd*; do
        echo "TEST ro $(sed -n 's/^PARTNAME=//p' $p/uevent) $(cat $p/ro)" > /dev/kmsg
      done
      # The computer's end of the USB cable: the rescue shell has to answer on it.
      for i in $(seq 1 100); do [ -c /dev/ttyACM0 ] && break; sleep 0.2; done
      stty -F /dev/ttyACM0 raw -echo
      cat /dev/ttyACM0 > /answer &
      for i in $(seq 1 20); do
        echo 'echo "shell $((40 + 2)) pid1 $(cat /proc/1/comm)"' > /dev/ttyACM0
        sleep 1
        grep -q 'shell 42 pid1 init' /answer && { echo "TEST rescue shell answers" > /dev/kmsg; break; }
      done
      echo "TEST tools $(ls /tools 2>/dev/null)" > /dev/kmsg
      grep -q ' /sys/fs/pstore pstore ' /proc/mounts && echo "TEST crash log mounted" > /dev/kmsg
      # The way out of rescue, typed on the same shell. The kernel logs the word it was given.
      echo 'reboot-to bootloader' > /dev/ttyACM0
      sleep 20
      poweroff -f
    ) &
    exec /init
  '';
  testCpio = pkgs.runCommand "rime-mobile-test-modules.cpio" { nativeBuildInputs = [ pkgs.kmod pkgs.cpio pkgs.xz ]; } ''
    mkdir -p root/test-modules root${sh}
    cp ${testInit} root/test-init
    cp -a ${sh}/. root${sh}/
    for m in virtio_pci virtio_blk ext4 libcomposite usb_f_ncm usb_f_acm cdc_acm dummy_hcd i6300esb; do
      modprobe -d ${kernel.modules} -S ${kernel.modDirVersion} --show-depends $m
    done | awk '$1 == "insmod" && !seen[$2]++ { print $2 }' > paths
    while read -r path; do
      name=$(basename "$path" .xz)
      case $path in *.xz) xz -dc "$path" ;; *) cat "$path" ;; esac > root/test-modules/$name
      echo $name >> root/test-modules/order
    done < paths
    touch root/test-modules/order
    (cd root && find . -print0 | sort -z | cpio --quiet -o -H newc -R +0:+0 --null) > $out
  '';

  tools = "${mobile.sources}";
in
{
  mobile-images = pkgs.runCommand "rime-mobile-images-check" {
    nativeBuildInputs = [ pkgs.python3 pkgs.android-tools pkgs.lz4 pkgs.openssl pkgs.e2fsprogs mobile.checker ];
    passthru = { inherit set rescue phone; kernelRelease = kernel.modDirVersion; };
  } ''
    rime-mobile-image-check ${set}
    rime-mobile-image-check --kind rescue ${rescue}
    [ ! -e ${rescue}/rootfs.img ]
    # Neither kind passes for the other.
    if rime-mobile-image-check ${rescue} 2> refused; then echo "a rescue set passes for a system"; exit 1; fi
    grep "is not rime-mobile-images version" refused
    if rime-mobile-image-check --kind rescue ${set} 2> refused; then echo "a system passes for a rescue set"; exit 1; fi
    grep "is not rime-mobile-rescue version" refused
    if rime-mobile-image-check ${set} --stock-rollback-index boot=1 --stock-rollback-index init_boot=1 2> refused; then
      echo "the command accepts a rollback index above stock's"; exit 1
    fi
    grep "rollback index too high" refused

    # What the flash puts on userdata: the system the ramdisk starts, and the list the first start loads.
    fsck.ext4 -n -f ${set}/rootfs.img
    debugfs -R "stat /nix/var/nix/profiles/system" ${set}/rootfs.img | grep 'Fast link dest: "system-1-link"'
    debugfs -R "stat ${system}/init" ${set}/rootfs.img | grep "Type: regular"
    debugfs -R "cat /nix-path-registration" ${set}/rootfs.img | grep -x ${system}

    base64 -d ${mobile.testKey} > key.pem
    export TMPDIR=$PWD
    python3 -B ${./mobile-images.py} ${set} ${tools} key.pem ${./mobile-images-omamobile.json}
    touch $out
  '';

  mobile-slot-success = pkgs.runCommand "rime-mobile-slot-success-check" { nativeBuildInputs = [ pkgs.python3 ]; } ''
    python3 -B ${./mobile-slot-success.py} ${../mobile/slot-success}
    touch $out
  '';

  mobile-stage1 = pkgs.runCommand "rime-mobile-stage1-check" {
    nativeBuildInputs = [ pkgs.python3 pkgs.qemu pkgs.dtc pkgs.util-linux ];
    passthru = { inherit testCpio; };
  } ''
    python3 -B ${./mobile-stage1.py} ${set} ${tools} ${kernel}/Image ${testCpio} ${rescue} ${alone}
    touch $out
  '';
}
