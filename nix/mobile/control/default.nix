# rime-phone: drives and tests a Rime phone from the computer it is plugged in to (docs/mobile/control.md). A program
# for the computer only: no phone image contains it.
{ pkgs }:

pkgs.stdenvNoCC.mkDerivation {
  name = "rime-phone";
  dontUnpack = true;
  nativeBuildInputs = [ pkgs.makeWrapper ];
  installPhase = ''
    install -Dm644 ${./rime_phone.py} $out/lib/rime-phone/rime_phone.py
    install -Dm644 ${./agent.py} $out/lib/rime-phone/agent.py
    makeWrapper ${pkgs.python3.interpreter} $out/bin/rime-phone \
      --add-flags "$out/lib/rime-phone/rime_phone.py" \
      --prefix PATH : ${pkgs.lib.makeBinPath [ pkgs.openssh pkgs.android-tools pkgs.iproute2 ]}
  '';
  meta.mainProgram = "rime-phone";
}
