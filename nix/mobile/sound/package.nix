# rime-sound, the client the profile calls, and the card's profile for ALSA and PipeWire.
{ pkgs }:

rec {
  rime-sound = pkgs.stdenvNoCC.mkDerivation {
    name = "rime-sound";
    src = pkgs.lib.fileset.toSource {
      root = ./.;
      fileset = pkgs.lib.fileset.unions [ ./alsa.py ./rime_sound.py ./tests ];
    };
    nativeBuildInputs = [ pkgs.makeWrapper pkgs.python3 ];
    doCheck = true;
    checkPhase = "python3 -m unittest discover -s tests";
    installPhase = ''
      mkdir -p $out/lib/rime-sound
      cp alsa.py rime_sound.py $out/lib/rime-sound
      makeWrapper ${pkgs.python3}/bin/python3 $out/bin/rime-sound \
        --add-flags "-B $out/lib/rime-sound/rime_sound.py" \
        --set RIME_SOUND_ALSA ${pkgs.lib.getLib pkgs.alsa-lib}/lib/libasound.so.2 \
        --prefix PATH : ${pkgs.lib.makeBinPath [ pkgs.e2fsprogs pkgs.kmod pkgs.systemd ]}
    '';
    meta.mainProgram = "rime-sound";
  };

  route = pkgs.runCommandCC "rime-sound-route" { meta.mainProgram = "rime-sound-route"; } ''
    mkdir -p $out/bin
    $CC -Wall -Wextra -Werror -O2 -o $out/bin/rime-sound-route ${./route.c}
  '';

  # Everything ALSA knows about other cards (a USB headset, a dock) stays in there.
  ucm = pkgs.runCommand "rime-ucm" { } ''
    cp -r --no-preserve=mode ${pkgs.alsa-ucm-conf}/share/alsa/ucm2 $out
    cp -r --no-preserve=mode ${./ucm2}/. $out
    substituteInPlace $out/Google/lynx/HiFi.conf --replace-fail @route@ ${pkgs.lib.getExe route}
  '';
}
