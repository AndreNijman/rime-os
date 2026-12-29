# Rime Mobile's early-boot ramdisk: ./init plus the few programs it runs, for aarch64, as an uncompressed cpio. It holds
# no kernel modules (the phone kernel has storage and USB built in) and nothing about one phone: the image builder
# appends /etc/rime-mobile.
#
# pkgs builds it, hostPkgs is what runs on the phone. They differ on an x86 builder, and nothing here has to be
# compiled or emulated then: hostPkgs' programs come from the binary cache and are only copied.
{ pkgs, hostPkgs }:

let
  inherit (pkgs) lib;
  applets = [
    "sh" "blockdev" "cat" "chmod" "devmem" "dmesg" "echo" "grep" "head" "insmod" "kill" "ln" "ls" "mkdir" "mount"
    "mountpoint" "poweroff" "ps" "readlink" "reboot" "rm" "rmmod" "sed" "seq" "setsid" "sleep" "sort" "switch_root" "tail"
    "touch" "tr" "umount" "vi"
  ];
in
pkgs.makeInitrdNG {
  name = "rime-mobile-stage1";
  compressor = "cat";
  extension = ".cpio";
  contents = [
    { source = ./init; target = "/init"; }
    { source = lib.getExe' hostPkgs.e2fsprogs "dumpe2fs"; target = "/bin/dumpe2fs"; }
    { source = lib.getExe' hostPkgs.e2fsprogs "e2fsck"; target = "/bin/e2fsck"; }
    { source = lib.getExe' hostPkgs.e2fsprogs "resize2fs"; target = "/bin/resize2fs"; }
    { source = lib.getExe (import ../reboot-to { inherit pkgs; }); target = "/bin/reboot-to"; }
  ]
  ++ map (name: { source = "${hostPkgs.busybox}/bin/${name}"; target = "/bin/${name}"; }) applets;
}
