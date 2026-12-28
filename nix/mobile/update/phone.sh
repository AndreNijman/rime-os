# The phone's half of rime-mobile-update, run as root over ssh: phone.sh COMMAND [ARGUMENT…]
#
# It only ever writes slot B's five boot partitions, the system profile and its own folder. Everything it is about to
# change is kept in a numbered folder first, so `back` can undo the newest update.
set -eu
export PATH=/run/current-system/sw/bin:$PATH
root=${RIME_PHONE_ROOT:-}
state=/var/lib/rime-mobile-update
profile=/nix/var/nix/profiles/system

die() { echo "$*" >&2; exit 1; }

partition() {
  local event found=
  case $1 in boot | init_boot | vendor_boot | vendor_kernel_boot | dtbo) ;; *) die "$1 is not a boot image" ;; esac
  for event in /sys/class/block/*/uevent; do
    grep -qx "PARTNAME=${1}_b" "$event" || continue
    [ -z "$found" ] || die "two partitions are called ${1}_b"
    event=${event%/uevent}
    found=/dev/${event##*/}
  done
  [ -b "$found" ] || die "there is no partition ${1}_b"
  echo "$found"
}

# The partition's first SIZE bytes, from the storage and not from memory.
digest() {
  blockdev --flushbufs "$1"
  head -c "$2" "$1" | sha256sum | cut -d ' ' -f 1
}

newest() { find "$state" -mindepth 1 -maxdepth 1 ! -name '*[!0-9]*' -printf '%f\n' 2> /dev/null | sort -n | tail -n 1; }

write_image() {
  local device
  device=$(partition "$1")
  [ "$(stat -c %s "$2")" = "$3" ] || die "$1 did not arrive whole"
  [ "$(sha256sum < "$2" | cut -d ' ' -f 1)" = "$4" ] || die "$1 was damaged on the way"
  [ "$(blockdev --getsize64 "$device")" -ge "$3" ] || die "$1 is larger than its partition"
  dd if="$2" of="$device" bs=1M conv=fsync status=none
  [ "$(digest "$device" "$3")" = "$4" ] || die "$1 does not read back as written"
}

command=$1
shift
case $command in
  check) # COMPATIBLE
    [ "$(tr '\0' '\n' < "$root/proc/device-tree/compatible" | head -n 1)" = "$1" ] || die "this is not a $1"
    slot=$(sed -n 's/^androidboot\.slot_suffix *= *"\(.*\)" *$/\1/p' /proc/bootconfig 2> /dev/null || true)
    [ -n "$slot" ] || slot=$(tr ' ' '\n' < /proc/cmdline | sed -n 's/^androidboot\.slot_suffix=//p')
    [ "$slot" = _b ] || die "the phone started from slot '$slot', and Rime runs from _b only"
    ;;
  same) # IMAGE SIZE SHA256: succeeds when the partition holds that image already
    [ "$(digest "$(partition "$1")" "$2")" = "$3" ]
    ;;
  import) # SYSTEM, with the store paths on standard input
    nix-store --import > /dev/null
    nix-store --check-validity "$1"
    [ -x "$1/init" ] || die "$1 is not a system"
    ;;
  keep) # start a new folder with the system that is set now
    next=$(($(newest || true) + 1))
    mkdir -p "$state/$next.new"
    # A root, so that no clean-up removes the system that `back` returns to.
    nix-store --realise "$(readlink -f "$profile")" --add-root "$state/$next.new/system" > /dev/null
    mv -T "$state/$next.new" "$state/$next"
    sync
    ;;
  write) # IMAGE SIZE SHA256, with the image on standard input
    kept=$state/$(newest)
    device=$(partition "$1")
    dd if="$device" of="$kept/$1.new" bs=1M conv=fsync status=none
    sha256sum < "$kept/$1.new" | cut -d ' ' -f 1 > "$kept/$1.sha256"
    mv "$kept/$1.new" "$kept/$1.img"
    sync
    trap 'rm -f "$kept/incoming"' EXIT
    cat > "$kept/incoming"
    write_image "$1" "$kept/incoming" "$2" "$3"
    ;;
  set) # SYSTEM: what the next start runs
    nix-env -p "$profile" --set "$1"
    sync
    ;;
  unconfirmed) # the next start goes to fastboot after a while, unless it is confirmed (unconfirmed.sh)
    touch "$state/unconfirmed"
    sync
    ;;
  confirm)
    rm -f "$state/unconfirmed"
    sync
    ;;
  back)
    number=$(newest)
    [ -n "$number" ] || die "there is no update to undo"
    kept=$state/$number
    for image in "$kept"/*.img; do
      [ -e "$image" ] || continue
      name=$(basename "$image" .img)
      write_image "$name" "$image" "$(stat -c %s "$image")" "$(cat "$kept/$name.sha256")"
      echo "restored $name"
    done
    system=$(readlink -f "$kept/system")
    nix-env -p "$profile" --set "$system"
    rm -rf "$kept" "$state/unconfirmed"
    sync
    echo "the next start runs $system"
    ;;
  *) die "unknown command $command" ;;
esac
