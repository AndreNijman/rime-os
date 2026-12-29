# How the phone uses its 7.5 GB, and what goes first when they run out. docs/mobile/memory.md.
{ lib, pkgs, ... }:

let
  guard = pkgs.runCommandCC "rime-memory" { meta.mainProgram = "rime-memory"; } ''
    mkdir -p $out/bin
    $CC -O2 -Wall -Wextra -Werror -o $out/bin/rime-memory ${./rime-memory.c}
  '';
  who = pkgs.writeShellScript "rime-memory-who" ''
    PATH=${lib.makeBinPath [ pkgs.pipewire pkgs.jq pkgs.systemd ]}
    ${lib.readFile ./who.sh}
  '';
  told = pkgs.writeShellScript "rime-memory-told" ''
    PATH=${lib.makeBinPath [ pkgs.coreutils pkgs.gnused ]}
    ${lib.readFile ./told.sh}
  '';
in
{
  # Qt Quick packs small pictures into one texture for each window, 2048 by 4096 (32 MB) on this screen. This is 8 MB, enough
  # for about 80 app icons; what doesn't fit gets a texture of its own.
  environment.sessionVariables = {
    QSG_ATLAS_WIDTH = "1024";
    QSG_ATLAS_HEIGHT = "2048";
    QSG_ATLAS_SIZE_LIMIT = "512";
  };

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
    environment = {
      RIME_MEMORY_WHO = who;
      RIME_MEMORY_TOLD = told;
    };
    serviceConfig = {
      ExecStart = lib.getExe guard;
      Restart = "on-failure";
      RestartSec = 30;
      OOMScoreAdjust = -900;
      # It ends the owner's programs, sees how much each has written, keeps its few pages in memory, and asks and tells as
      # the owner. Nothing else.
      CapabilityBoundingSet = [ "CAP_KILL" "CAP_SYS_PTRACE" "CAP_IPC_LOCK" "CAP_SYS_RESOURCE" "CAP_SETUID" "CAP_SETGID" ];
      NoNewPrivileges = true;
      ProtectSystem = "strict";
      PrivateTmp = true;
      PrivateNetwork = true;
      PrivateDevices = true;
      RestrictAddressFamilies = "AF_UNIX";
      SystemCallArchitectures = "native";
      MemoryDenyWriteExecute = true;
    };
  };
}
