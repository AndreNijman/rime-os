#!/usr/bin/env bash
# Put what the modem needs on this phone: Google's two programs, the checksums of the radio partitions, and the board's
# hardware id. Run as root on the phone. It reads no partition and writes only below /var/lib/rime/modem.
#
#   rime-modem-setup programs DIR     DIR is `modem` from `rime-mobile-provision firmware`
#   rime-modem-setup checksums FILE   FILE is SHA256SUMS of the newest radio backup
#   rime-modem-setup board            from what the bootloader told the kernel; the id is never printed
#   rime-modem-setup check            is everything there?
set -euo pipefail

dir=${RIME_MODEM_DIR:-/var/lib/rime/modem}
bootconfig=${RIME_MODEM_BOOTCONFIG:-/proc/bootconfig}
partitions=(modem_a modem_b efs efs_backup modem_userdata persist)
# Files that are links on Android. cbd runs these commands while it starts the modem.
commands=(tar timeout gunzip mkdir chmod rm cp mv)
bionic=(libc.so libm.so libdl.so libdl_android.so)

die() { echo "rime-modem-setup: $*" >&2; exit 1; }

programs() {
  local from=$1 new=$dir/root.new n
  for n in vendor/bin/cbd vendor/bin/rfsd system/bin/sh system/bin/toybox apex/com.android.runtime/bin/linker64; do
    [[ -f $from/$n ]] || die "$from has no $n"
  done
  [[ ! -e /run/omamobile-vendor/modem/ns.pid ]] || die "the modem was started since the last restart: restart the phone first"
  rm -rf "$new"
  mkdir -p "$new"
  cp -r --no-preserve=ownership "$from/." "$new/"
  mkdir -p "$new/system/bin/bootstrap"
  ln -s /apex/com.android.runtime/bin/linker64 "$new/system/bin/linker64"
  ln -s /apex/com.android.runtime/bin/linker64 "$new/system/bin/bootstrap/linker64"
  for n in "${bionic[@]}"; do ln -s "/apex/com.android.runtime/lib64/bionic/$n" "$new/system/lib64/$n"; done
  for n in "${commands[@]}"; do ln -s toybox "$new/system/bin/$n"; done
  ln -s /system/bin/toybox "$new/vendor/bin/tar"
  chmod -R u+w,go-w,a+rX "$new"
  chmod 755 "$new"/vendor/bin/{cbd,rfsd} "$new"/system/bin/{sh,toybox} "$new/apex/com.android.runtime/bin/linker64"
  rm -rf "$dir/root"
  mv "$new" "$dir/root"
  sync -f "$dir"
}

checksums() {
  local p line new
  mkdir -p "$dir"
  new=$(mktemp "$dir/.nv.XXXXXX")
  for p in "${partitions[@]}"; do
    line=$(sed -nE "s#^([0-9a-f]{64}) [ *](.*/)?$p\.img\$#\1  $p.img#p" "$1")
    [[ $line =~ ^[0-9a-f]{64}\ \ $p\.img$ ]] || { rm -f "$new"; die "$1 doesn't have exactly one checksum for $p.img"; }
    printf '%s\n' "$line" >> "$new"
  done
  chmod 600 "$new"
  mv "$new" "$dir/nv.sha256"
  sync -f "$dir"
}

board() {
  local id new
  id=$(sed -nE 's/^androidboot\.cdt_hwid[[:space:]]*=[[:space:]]*"([^"]*)".*$/\1/p' "$bootconfig" 2>/dev/null) || id=
  [[ $id =~ ^0x[0-9a-fA-F]+$ ]] || die "$bootconfig has no usable androidboot.cdt_hwid"
  mkdir -p "$dir/state"
  chmod 700 "$dir/state"
  new=$(mktemp "$dir/state/.props.XXXXXX")
  printf 'ro.boot.cdt_hwid=%s\npersist.vendor.modem.cdt_hwid=%s\n' "$id" "$id" > "$new"
  chmod 600 "$new"
  mv "$new" "$dir/state/props.conf"
  sync -f "$dir"
}

check() {
  local ok=0 f
  for f in root/vendor/bin/cbd root/system/bin/linker64 nv.sha256 state/props.conf; do
    [[ -e $dir/$f || -L $dir/$f ]] || { echo "missing: $dir/$f"; ok=1; }
  done
  return "$ok"
}

case ${1:-}:$# in
  programs:2) programs "$2" ;;
  checksums:2) checksums "$2" ;;
  board:1) board ;;
  check:1) check ;;
  *) sed -n '2,9p' "$0" >&2; exit 2 ;;
esac
