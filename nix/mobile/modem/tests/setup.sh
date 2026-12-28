#!/usr/bin/env bash
# rime-modem-setup against made-up files. $1 is the command.
set -euo pipefail

setup=$1
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export RIME_MODEM_DIR=$work/modem RIME_MODEM_BOOTCONFIG=$work/bootconfig
fail() { echo "not ok: $*" >&2; exit 1; }
refused() { local words=$1 out; shift; if out=$("$setup" "$@" 2>&1); then fail "$* went through"; fi; [[ $out == *"$words"* ]] || fail "$*: $out"; }

refused "missing: $RIME_MODEM_DIR/nv.sha256" check

# The board's id: taken, never printed, private.
refused "no usable" board
printf 'androidboot.other = "1"\nandroidboot.cdt_hwid = "not a number"\n' > "$work/bootconfig"
refused "no usable" board
[[ ! -e $RIME_MODEM_DIR/state/props.conf ]] || fail "a bad id was written"
printf 'androidboot.cdt_hwid = "0x0A1b"\n' > "$work/bootconfig"
[[ -z $("$setup" board 2>&1) ]] || fail "board printed something"
diff - "$RIME_MODEM_DIR/state/props.conf" <<< $'ro.boot.cdt_hwid=0x0A1b\npersist.vendor.modem.cdt_hwid=0x0A1b'
[[ $(stat -c %a "$RIME_MODEM_DIR/state/props.conf") == 600 ]] || fail "others can read the board's id"

# The checksums: these six partitions, each exactly once.
sum() { printf '%064d  %s\n' "$1" "$2"; }
for p in modem_a modem_b efs efs_backup modem_userdata persist devinfo; do sum 7 "$p.img"; done > "$work/sums"
"$setup" checksums "$work/sums"
[[ $(wc -l < "$RIME_MODEM_DIR/nv.sha256") == 6 ]] || fail "not six checksums"
grep -v '  efs.img' "$work/sums" > "$work/short"
refused "exactly one checksum for efs.img" checksums "$work/short"
{ cat "$work/sums"; sum 8 efs.img; } > "$work/twice"
refused "exactly one checksum for efs.img" checksums "$work/twice"
[[ $(wc -l < "$RIME_MODEM_DIR/nv.sha256") == 6 ]] || fail "a refusal changed the checksums"
[[ -z $(find "$RIME_MODEM_DIR" -name '.nv.*') ]] || fail "a refusal left a file"

# The programs, with the links that Android has.
from=$work/programs
for f in vendor/bin/cbd vendor/bin/rfsd system/bin/sh system/bin/toybox apex/com.android.runtime/bin/linker64 \
  apex/com.android.runtime/lib64/bionic/{libc,libm,libdl,libdl_android}.so system/lib64/libz.so; do
  mkdir -p "$from/${f%/*}"
  echo "$f" > "$from/$f"
done
"$setup" programs "$from"
"$setup" check
root=$RIME_MODEM_DIR/root
[[ -x $root/vendor/bin/cbd ]] || fail "cbd can't run"
while read -r link; do
  target=$(readlink "$link")
  [[ $target == /* ]] && target=$root$target || target=${link%/*}/$target
  [[ -e $target ]] || fail "$link leads nowhere"
done < <(find "$root" -type l)
rm "$from/vendor/bin/rfsd"
refused "has no vendor/bin/rfsd" programs "$from"
"$setup" check
echo ok
