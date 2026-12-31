#!/usr/bin/env bash
# round.sh CHAIN: one chain of the final round on the ISO in $ISO. A step that needs an earlier one is not started when that failed.
set -uo pipefail
: "${LABROOT:?}" "${LAB:?}" "${ISO:?}" "${PLAN:?}"
export RIME_OVMF=$LAB/fw; cd "$LABROOT"; O=$LABROOT/wt/nix/installer/lab/offline.sh; bad=0; mkdir -p "$LAB/out" steps
step() {   # step NAME COMMAND...
  local n=$1 s rc=0; shift; s=$(date +%s); echo "::group::$n"
  "$@" > "steps/$n.log" 2>&1 || rc=$?
  tail -n 60 "steps/$n.log" | cut -c1-1500; echo "::endgroup::"
  [ $rc = 0 ] && r=passed || { r="FAILED rc $rc"; bad=1; }
  printf '%s | %s | %s s | %s MB free\n' "$n" "$r" "$(( $(date +%s) - s ))" "$(df --output=avail -BM / | tail -1 | tr -dc 0-9)" | tee -a steps/results.txt
  return $rc
}
o() { local n="$*"; step "${n// /-}" bash "$O" "$@"; }
w() { step "window-$1" python3 -I wt/nix/installer/lab/window-drive.py "$1" && step "window-$1-start" python3 -I wt/nix/installer/lab/window-drive.py "$1" start; }
g() { step "grub-$1" python3 -I gt.py "$1"; }
case ${1:?} in
  plain) o install plain && o firstboot plain ;;
  window-gaming) w gaming ;;
  encrypted) o install gb && o firstboot gb ;;
  window-encrypted) w enc ;;
  windows) o install part && o firstboot part ;;
  window-part) w part ;;
  window-choices) step window-choices python3 -I wt/nix/installer/lab/window-drive.py choices ;;
  mok) o install plain && cp "$LAB/run-plain/pristine.raw" "$LAB/run-plain/idle.raw" \
         && step mok-idle python3 -I wt/nix/installer/lab/mok-drive.py --idle --work "$LAB/run-plain" --name idle-plain \
              --disk "$LAB/run-plain/idle.raw" --vars "$LAB/run-plain/install-plain.vars.fd" --password labmok12 \
         && cp "$LAB/run-plain/idle-plain.vars.fd" "$LAB/run-plain/install-plain.vars.fd" && rm "$LAB/run-plain/idle.raw" \
         && o mok plain && o mok-start plain && o mok-again plain ;;
  refusals) o negative path; o negative signer; o negative manifest ;;
  sticks) step sticks bash mksticks.sh && { g chk-good; g chk-initrd; g chk-kernel; g menu-new-esc; } ;;
  login) o install plain && o firstboot plain && step race python3 -I race.py old ;;
  online-plain) o install plain && o firstboot plain && o online plain ;;
  online-gaming) o install gaming && o firstboot gaming && o online gaming ;;
  *) echo "unknown chain $1"; exit 2 ;;
esac
echo; cat steps/results.txt; exit $bad
