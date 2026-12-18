# rime-anticheat: the EAC Linux v2 requirement checker and the game kernel's one-shot start (docs/nixos/anticheat.md).
# `oneshot` is the rime-boot-good command line of the machine's boot hook (nix/modules/anticheat.nix passes
# config.system.build.rimeBootOneshot); "" when Rime's boot hook is not in use.
{
  lib,
  stdenvNoCC,
  python3,
  pkgs,
  oneshot ? "",
  # The boot hook (`rime-boot install`, rewrites the menu), or "" when rime.boot is off.
  hook ? "",
}:

let
  pin = import ../anticheat-kernel/pin.nix;
  pinJson = builtins.toJSON {
    inherit (pin) kernelRelease date signer inTreeSigner vmlinuzSha256 certSha256;
  };
in
stdenvNoCC.mkDerivation {
  pname = "rime-anticheat";
  version = "1";
  src = lib.fileset.toSource {
    root = ./.;
    fileset = ./rime-anticheat.py;
  };
  buildInputs = [ python3 ];
  dontBuild = true;
  installPhase = ''
    runHook preInstall
    install -Dm755 rime-anticheat.py $out/bin/rime-anticheat
    substituteInPlace $out/bin/rime-anticheat \
      --replace-fail '"@modinfo@"' '"${pkgs.rime.rime-anticheat.kmodSigner}/bin/modinfo"' \
      --replace-fail '"@oneshot@"' ${lib.escapeShellArg (builtins.toJSON oneshot)} \
      --replace-fail '"@hook@"' ${lib.escapeShellArg (builtins.toJSON hook)} \
      --replace-fail '"@pin@"' ${lib.escapeShellArg (builtins.toJSON pinJson)}
    patchShebangs $out/bin/rime-anticheat
    runHook postInstall
  '';
  doInstallCheck = true;
  installCheckPhase = ''
    $out/bin/rime-anticheat --help >/dev/null
    if grep -n '@modinfo@\|@oneshot@\|@hook@\|@pin@' $out/bin/rime-anticheat; then echo "unsubstituted" >&2; exit 1; fi
  '';
  meta = {
    description = "Easy Anti-Cheat Linux v2 requirement checker for Rime's anti-cheat game kernel entry";
    mainProgram = "rime-anticheat";
    platforms = lib.platforms.linux;
  };
}
