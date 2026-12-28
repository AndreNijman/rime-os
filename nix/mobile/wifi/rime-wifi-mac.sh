# Give a new Wi-Fi interface the phone's own address, which the bootloader writes into the device tree.
# usage: rime-wifi-mac INTERFACE   (udev)

source=${RIME_START_ROOT:-}/proc/device-tree/chosen/config/wlan_mac1
[[ -s $source ]] || exit 0
mac=$(tr -d '\0[:space:]' < "$source" | tr 'A-F' 'a-f')
# One phone's, given out by its maker: not a group address, not made up locally, not empty.
[[ $mac =~ ^[0-9a-f]{2}(:[0-9a-f]{2}){5}$ && $mac != 00:00:00:00:00:00 ]] || exit 0
((16#${mac:0:2} & 3)) && exit 0
ip link set dev "$1" address "$mac"
