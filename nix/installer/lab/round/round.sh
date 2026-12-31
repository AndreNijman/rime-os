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
  plain) step prove-release python3 -I prove.py "$ISO_RELEASE"; o install plain && o firstboot plain ;;
  window-gaming) w gaming ;;
  window-crash) w crash ;;
  encrypted) o install gb && o firstboot gb ;;
  window-encrypted) w enc ;;
  windows) o install part && o firstboot part ;;
  window-part) w part ;;
  window-choices) step window-choices python3 -I wt/nix/installer/lab/window-drive.py choices
                  step window-small python3 -I wt/nix/installer/lab/window-drive.py small ;;
  mok) R=$LAB/run-plain; m() { step "mok-$1" python3 -I wt/nix/installer/lab/mok-drive.py --work "$R" --name "mok-$1" --disk "$R/idle.raw" --vars "$2" --password labmok12 "${@:3}"; }
       o install plain && cp "$R/install-plain.vars.fd" "$LAB/fresh.vars.fd" && { o mok plain && o mok-start plain && o mok-again plain
       # nobody there for five minutes, then nobody there in the countdown either, then somebody
       cp "$R/pristine.raw" "$R/idle.raw"; m idle "$LAB/fresh.vars.fd" --idle && cp "$R/mok-idle.vars.fd" "$LAB/idle.vars.fd" \
         && m late "$LAB/idle.vars.fd" --late; m miss "$LAB/idle.vars.fd" --miss; } ;;
  refusals) o negative path; o negative signer; o negative manifest ;;
  sticks) step sticks bash mksticks.sh && { g chk-good; g chk-initrd; g chk-kernel; g menu-new-esc; } ;;
  login) o install plain && o firstboot plain && step race python3 -I race.py old ;;
  online-plain) o install plain && o firstboot plain && o online plain ;;
  online-gaming) o install gaming && o firstboot gaming && o online gaming ;;
  slow-*) step "$1" python3 -I wt/nix/installer/lab/slow-drive.py "${1#slow-}" ;;
  *) echo "unknown chain $1"; exit 2 ;;
esac
echo; cat steps/results.txt; exit $bad
