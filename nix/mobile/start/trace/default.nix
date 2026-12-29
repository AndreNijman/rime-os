# Records one start, to find out what it waits for: `touch /var/lib/rime/trace-start`, restart, and read
# /run/rime-start-trace.txt. Off without that file, and it removes the file, so it records one start only.
{ pkgs, ... }:

{
  systemd.services.rime-start-trace = {
    description = "Record what this start spends its time on";
    unitConfig = {
      DefaultDependencies = false;
      ConditionPathExists = "/var/lib/rime/trace-start";
    };
    after = [ "systemd-remount-fs.service" ];
    wantedBy = [ "sysinit.target" ];
    serviceConfig = {
      Type = "exec";
      ExecStartPre = "${pkgs.coreutils}/bin/rm /var/lib/rime/trace-start";
      ExecStart = "${pkgs.python3}/bin/python3 -I ${./trace.py} 12 /run/rime-start-trace.txt";
    };
  };
}
