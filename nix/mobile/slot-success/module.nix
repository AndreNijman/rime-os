# Runs rime_slot_success.py once per start, when the system is up. A start that never gets this far spends one of the
# slot's three tries, and that is how the bootloader finds its way back from a system that does not work.
{ config, lib, pkgs, ... }:

{
  systemd.services.rime-slot-success = {
    description = "Tell the phone's bootloader that this slot works";
    wantedBy = [ "multi-user.target" ];
    after = [ "multi-user.target" ];
    # A start without Rime's own daemon is not a good one.
    requisite = lib.optional (config.systemd.services ? rimed) "rimed.service";
    unitConfig.ConditionPathExists = "/proc/bootconfig";
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      ExecStart = "${lib.getExe pkgs.python3Minimal} -I -B ${./rime_slot_success.py}";
    };
  };
}
