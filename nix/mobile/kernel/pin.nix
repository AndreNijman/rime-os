# What the phone kernel is: one OmaMobile kernel commit and the config fragment OmaMobile builds it with. Every
# other file in this directory reads these values; nothing restates them. ./README.md says how to move the pin.
{ fetchFromGitHub, fetchurl }:

rec {
  owner = "omamobile";
  repo = "linux-omamobile";
  # The omamobile branch on 2026-12-26. Not the newest release tag (kernel-2026.11.24): the 7a's buttons, fuel
  # gauge, charger, haptics, torch, GNSS, fingerprint, modem and speaker nodes all landed after it.
  rev = "7ac3b99b38a0300529c30196aaa546f486950be8";

  version = "7.3-rc6";
  # Bumped when Rime's patches or config change and `rev` does not.
  build = "11";
  # `uname -r` names the Rime build and the exact upstream commit.
  localVersion = "-rime${build}-g${builtins.substring 0 12 rev}";
  modDirVersion = "7.3.0-rc6${localVersion}";

  # The hash of the unpacked tree: GitHub does not promise that an archive's compressed bytes stay the same.
  src = fetchFromGitHub {
    inherit owner repo rev;
    hash = "sha256-c+BLLvnbDq2K2GVkf2ZmzagzXv1T9JBFw9wstG2/s6k=";
  };

  # OmaMobile's options on top of the arm64 defconfig, from its userspace repository.
  upstreamFragment = fetchurl {
    name = "omamobile.config";
    url = "https://raw.githubusercontent.com/omamobile/omamobile/c07333d0e766a0d30465ad799d54e4a3b5c782f4/kernel/configs/omamobile.config";
    hash = "sha256-aClpIM4LLFqb/KKqHGExW7GIZ4Og2JI3ghzX7f8e7OY=";
  };
}
