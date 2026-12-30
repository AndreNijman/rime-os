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
    "sh" "blockdev" "cat" "chmod" "devmem" "dmesg" "echo" "grep" "head" "kill" "ln" "ls" "mkdir" "mount"
    "mountpoint" "poweroff" "ps" "readlink" "reboot" "rm" "sed" "seq" "setsid" "sleep" "sort" "switch_root" "tail"
    "tr" "umount" "vi"
  ];
in
pkgs.makeInitrdNG {
  name = "rime-mobile-stage1";
  compressor = "cat";
  extension = ".cpio";
  # An argument without a default: left out, callPackage fills it with the package named `symlinks`.
  symlinks = { };
  contents = [
    { source = ./init; target = "/init"; }
    { source = lib.getExe' hostPkgs.e2fsprogs "dumpe2fs"; target = "/bin/dumpe2fs"; }
    { source = lib.getExe' hostPkgs.e2fsprogs "e2fsck"; target = "/bin/e2fsck"; }
    { source = lib.getExe' hostPkgs.e2fsprogs "resize2fs"; target = "/bin/resize2fs"; }
  ]
  ++ map (name: { source = "${hostPkgs.busybox}/bin/${name}"; target = "/bin/${name}"; }) applets;
}
