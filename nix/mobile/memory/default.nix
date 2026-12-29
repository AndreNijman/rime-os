# How the phone uses its 7.5 GB, and what goes first when they run out. docs/mobile/memory.md.
{ lib, pkgs, ... }:

let
  guard = pkgs.runCommandCC "rime-memory" { meta.mainProgram = "rime-memory"; } ''
    mkdir -p $out/bin
    $CC -O2 -Wall -Wextra -Werror -o $out/bin/rime-memory ${./rime-memory.c}
  '';
in
{
  # 2 MB pages only for a program that asks for them. A small program fills a part of each, and the rest is lost: 123 MB
  # in the shell alone, with no app open. And the page reclaim that keeps what was used last, for when it is needed.
  systemd.tmpfiles.rules = [
    "w /sys/kernel/mm/transparent_hugepage/enabled - - - - madvise"
    "w- /sys/kernel/mm/lru_gen/enabled - - - - y"
  ];

  # Swap is compressed memory here, quicker than reading a program's file from storage again.
  boot.kernel.sysctl."vm.swappiness" = 100;

  # It runs for nothing: no slice of the phone is under its watch, and it ends whole slices, not one app.
  systemd.oomd.enable = false;

  systemd.services.rime-memory = {
    description = "Close the app left longest when memory runs out";
    wantedBy = [ "multi-user.target" ];
    after = [ "rime-phone.service" "rime-swap.service" ];
    serviceConfig = {
      ExecStart = lib.getExe guard;
      Restart = "on-failure";
      RestartSec = 30;
      OOMScoreAdjust = -900;
      # It ends other users' programs and keeps its few pages in memory. Nothing else.
      CapabilityBoundingSet = [ "CAP_KILL" "CAP_IPC_LOCK" "CAP_SYS_RESOURCE" ];
      NoNewPrivileges = true;
      ProtectSystem = "strict";
      ProtectHome = true;
      PrivateTmp = true;
      PrivateNetwork = true;
      PrivateDevices = true;
      RestrictAddressFamilies = "none";
      SystemCallArchitectures = "native";
      MemoryDenyWriteExecute = true;
    };
  };
}
