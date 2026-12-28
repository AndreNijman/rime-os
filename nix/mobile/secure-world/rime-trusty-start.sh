# Load the drivers of Trusty, the phone's secure system, and of the GSA, its security chip. Both answer from outside
# Linux, and trusty_ipc has to be there before trusty_virtio. Wi-Fi and the TPU need them.

name=rime-trusty
guard "$@"

if ! grep -qs okay "$root/proc/device-tree/trusty/status"; then
  log "this image leaves Trusty off"
  exit 0
fi
if [[ -d $root/sys/module/gsa ]]; then
  log "already up"
  exit 0
fi

begin
load trusty_core trusty_log trusty_ipc trusty_virtio
wait_for 50 test -e "$root/dev/trusty-ipc-dev0" || fail "Trusty gave no IPC device"
load gsa
log "up"
finish
