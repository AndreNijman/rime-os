# mobile-charging: the phone's system tells the charger to stay on, and the USB data lines come back after a replug.
{ pkgs, self }:

let
  toplevel = self.nixosConfigurations.rime-mobile.config.system.build.toplevel;
in
pkgs.runCommand "rime-mobile-charging" { } ''
  # -R, not -r: /etc is made of links, and -r steps over those.
  for line in \
    'options max77759_charger default_ilim_ua=500000 temp_guard=1' \
    'softdep max77759_charger pre: max17042_battery' \
    'blacklist tcpci_maxim' \
    'blacklist gpio_max77759'; do
    grep -RqxF "$line" ${toplevel}/etc/modprobe.d/ || { echo "missing: $line"; exit 1; }
  done
  # Only from no power to power: the charger's driver sends events all the time while the phone is at the port's limit.
  grep -Rq 'max77759-charger", IMPORT{db}="RIME_CABLE_WAS"' ${toplevel}/etc/udev/rules.d/
  grep -Rq 'max77759-charger".*ENV{RIME_CABLE_WAS}!="1".*rime-usb-data.service' ${toplevel}/etc/udev/rules.d/
  test -e ${toplevel}/etc/systemd/system/rime-usb-data.service
  grep -qx 'Type=exec' ${toplevel}/etc/systemd/system/rime-usb-data.service
  # And after a sleep, which may have hidden a replug.
  grep -qF 'systemctl --no-block start rime-usb-data.service' "$(sed -n 's/^ExecStop=//p' ${toplevel}/etc/systemd/system/sleep-actions.service)"
  SCRIPT=${../power/usb-data.sh} bash ${./usb-data.sh}
  touch $out
''
