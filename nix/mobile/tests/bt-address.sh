# rime-bt-address against a made-up device tree and a stand-in btmgmt. Run by bt-address.nix.
set -euo pipefail

export RIME_BT_ROOT=$PWD/root
tree=$RIME_BT_ROOT/sys/firmware/devicetree/base/chosen/config
kept=$RIME_BT_ROOT/var/lib/rime-bt-address/address
# From RFC 7042's range for documentation.
own=00:00:5E:00:53:01
failed=0

ok() {
  if ! "${@:2}"; then
    echo "FAIL: $1"
    failed=1
  else
    echo "ok: $1"
  fi
}
fresh() {
  rm -rf "$RIME_BT_ROOT" asked answers
  mkdir -p "$tree" "$RIME_BT_ROOT/var/lib"
}
# The bootloader's is lower case or upper, and ends in a zero byte.
gives() { printf '%s\0' "$1" > "$tree/bt_addr"; }
run() { rime-bt-address "${1:-hci0}" > out 2>&1; }
refuses() { ! run "$@"; }
told() { [[ $(tail -n 1 asked) == "$1" ]]; }
random() { [[ $(< "$kept") =~ ^[0-9A-F][26AE](:[0-9A-F]{2}){5}$ ]]; }
quiet() { ! grep -iE '([0-9a-f]{2}:){5}[0-9a-f]{2}' out; }

fresh; gives "${own,,}"
ok "the bootloader's address goes to the controller" run
ok "that one, and to controller 0" told "0 $own"
ok "it is kept" test "$(< "$kept")" = "$own"
ok "for root only" test "$(stat -c %a "$kept") $(stat -c %a "${kept%/*}")" = "600 700"
ok "and not in the log" quiet
rm "$tree/bt_addr"
ok "a later start without the bootloader's" run hci1
ok "uses the one kept, on whichever controller" told "1 $own"

fresh
ok "with none from the bootloader" run
ok "a random, locally administered one is kept" random
ok "and not in the log" quiet
first=$(< "$kept"); gives "$own"
ok "a later start with the bootloader's" run
ok "stays with the one its pairings know" told "0 $first"
fresh; run
ok "another phone makes another" test "$(< "$kept")" != "$first"

for bad in "" nonsense 00:00:00:00:00:00 01:00:5E:00:53:01 02:00:5E:00:53:01 00:00:5E:00:53 "$own:02"; do
  fresh; gives "$bad"; run || true
  ok "'$bad' from the bootloader is not used" random
done

fresh; mkdir "${kept%/*}"; echo broken > "$kept"; gives "$own"
ok "a broken file is an error" refuses
ok "that does not replace it" test "$(< "$kept")" = broken
ok "and asks the controller nothing" test ! -e asked

fresh; gives "$own"; printf 'invalid\ninvalid\n' > answers
ok "a controller the kernel does not list yet is asked again" run
ok "until it is there" test "$(wc -l < asked)" = 3
fresh; gives "$own"; echo refused > answers
ok "a refusal is an error" refuses
ok "with its reason" grep -q "Not Supported" out
ok "and without the address" quiet
fresh; gives "$own"; echo on > answers
ok "a controller that is on has its address already" run
ok "a name that is no controller is refused" refuses sda
ok "and so is one with more in it" refuses "hci0;x"

exit "$failed"
