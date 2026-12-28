# After an update that nobody confirms, restart into fastboot: a phone that lost its screen and its way in over ssh can
# then still be put right from the computer on its cable.
{ pkgs, ... }:

{
  systemd.services.rime-update-unconfirmed = {
    description = "Watch over an update that is not confirmed yet";
    wantedBy = [ "multi-user.target" ];
    after = [ "systemd-logind.service" ];
    unitConfig.ConditionPathExists = "/var/lib/rime-mobile-update/unconfirmed";
    path = [ pkgs.coreutils pkgs.systemd ];
    serviceConfig.ExecStart = "${pkgs.runtimeShell} ${./unconfirmed.sh}";
    restartIfChanged = false;
  };
}
