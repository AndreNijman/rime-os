# When a phone's start may skip setting its system up (nix/mobile/start/activation.nix), and what takes the mark away.
# The system's own scripts, with their paths moved into a folder and a stand-in for the full activation.
{ pkgs, self }:

let
  system = self.nixosConfigurations.rime-mobile.config;
  inherit (system.system.build) toplevel;
in
pkgs.runCommand "rime-mobile-settled-check" { } ''
  root=$PWD/root; mark=$root/var/lib/rime/settled; done=$root/run/rime-activated
  mkdir -p $root/var/lib/rime $root/run $root/system $root/other
  moved() { sed -e "s#${toplevel}#$root/system#g" -e "s#/var/lib/rime#$root/var/lib/rime#g" -e "s#/run/rime-activated#$done#g" "$1"; }
  # Only the choice between the two: what the short way still runs needs a real phone's root.
  moved ${toplevel}/start-activate | sed '/^export PATH=/,$d' > start; echo 'echo short >> $log' >> start
  grep -q '"$systemConfig/activate"' start
  moved ${pkgs.writeText "settle" system.systemd.services.rime-settled.script} | sed "s#sync -f /etc#sync#" > settle
  export log=$PWD/log

  full() { printf '#!${pkgs.runtimeShell}\nrm -f %s %s\necho full >> $log\nexit %s\n' $mark $done "$1" > $root/system/activate; chmod +x $root/system/activate; }
  # expect <what> <full|short>: a start does this
  expect() { : > $log; rm -f $done; bash start > /dev/null || true; [ "$(cat $log)" = "$2" ] || { echo "$1: $(cat $log), not $2"; exit 1; }; echo "ok: $1: $2"; }

  full 0
  expect "a new phone" full
  expect "a start before the last one settled" full
  bash -e settle; [ ! -e $done ]
  expect "a system that has settled" short
  expect "and again" short
  # Written while the clock was wrong, so older than the mark.
  echo one > $root/var/lib/rime/host.toml; touch -d 1970-01-02 $root/var/lib/rime/host.toml
  expect "a host.toml changed since" full
  bash -e settle
  expect "that host.toml, settled" short
  rm $root/var/lib/rime/host.toml
  expect "that host.toml gone" full
  bash -e settle
  echo $root/other > $mark
  expect "another version settled last" full
  full 1
  expect "an activation that fails" full
  [ ! -e $done ] || { echo "a failed activation would count as settled"; exit 1; }

  # A full activation takes the mark away before it does anything else.
  first=$(sed -n '/^systemConfig=/{n;p;q}' ${toplevel}/activate)
  case $first in */rm\ -f\ /var/lib/rime/settled\ /run/rime-activated) ;; *) echo "activate begins with: $first"; exit 1 ;; esac
  grep -q "${toplevel}/start-activate" ${toplevel}/init || grep -q 'systemConfig/start-activate' ${toplevel}/init
  touch $out
''
