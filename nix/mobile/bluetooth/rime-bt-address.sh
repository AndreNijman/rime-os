# rime-bt-address hciN: gives the phone's Bluetooth controller its public address, the same one at every start.
#
# The chip has none of its own, and BlueZ ignores a controller without one. The bootloader leaves the phone's in the
# device tree. The first run keeps it, or makes a random one where it is missing, and every later run uses the one
# kept: a pairing holds only for the address it was made with, so a changed one would undo them all.
#
# The address is personal: it goes to the controller and to one file only root can read, never to the log.
set -euo pipefail

index=${1#hci}
[[ $1 == hci* && $index =~ ^[0-9]+$ ]] || { echo "not a controller" >&2; exit 2; }
given=${RIME_BT_ROOT:-}/sys/firmware/devicetree/base/chosen/config/bt_addr
state=${RIME_BT_ROOT:-}/var/lib/rime-bt-address
kept=$state/address

# Six bytes of one device: not a group address, and not all zeros.
usable() {
  [[ $1 =~ ^[0-9A-F]{2}(:[0-9A-F]{2}){5}$ && $1 != 00:00:00:00:00:00 ]] && (((16#${1:0:2} & 1) == 0))
}

if [[ -e $kept ]]; then
  address=$(< "$kept")
  # Not replaced by another one: that would undo the pairings without a word.
  usable "$address" || { echo "$kept does not hold an address; remove it to start over and pair again" >&2; exit 1; }
else
  address=
  if [[ -r $given ]]; then address=$(tr -d '\0' < "$given" | tr a-f A-F); fi
  if usable "$address" && (((16#${address:0:2} & 2) == 0)); then
    echo "keeping the phone's own address"
  else
    # A locally administered one, so it is never another device's.
    read -ra byte < <(od -An -N6 -tu1 /dev/urandom)
    printf -v address '%02X:%02X:%02X:%02X:%02X:%02X' $(((byte[0] & 0xfc) | 2)) "${byte[@]:1}"
    echo "the bootloader gave no address; keeping a random one"
  fi
  # Whole or not at all, should the battery run out here.
  umask 077
  mkdir -p "$state"
  echo "$address" > "$kept.new"
  sync "$kept.new"
  mv "$kept.new" "$kept"
  sync "$state"
fi

# udev can be ahead of the kernel's own list of controllers, which then answers "Invalid Index".
for ((try = 0; try < 40; try++)); do
  answer=$(timeout 10 btmgmt --index "$index" public-addr "$address" 2>&1 < /dev/null) || true
  [[ $answer == *"Invalid Index"* ]] || break
  sleep 0.25
done
# "Rejected" is a controller that is switched on, which one without an address cannot be.
if [[ $answer != *"Set Public Address complete"* && $answer != *"(Rejected)"* ]]; then
  answer=${answer//"$address"/the address}
  answer=${answer//[$'\r\n']/}
  echo "the controller did not take the address: ${answer:-no answer}" >&2
  exit 1
fi
