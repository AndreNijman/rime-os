# rime-clock, and the sound it plays. docs/nixos/clock.md.
{ lib, rustPlatform, writeShellApplication, makeWrapper, jq, pipewire, wireplumber, sound-theme-freedesktop }:

let
  ring = writeShellApplication {
    name = "ring-phone";
    runtimeInputs = [ jq pipewire wireplumber ];
    text = builtins.readFile ../watch/ring-phone.sh;
  };
  sound = "${sound-theme-freedesktop}/share/sounds/freedesktop/stereo/alarm-clock-elapsed.oga";
in
rustPlatform.buildRustPackage {
  pname = "rime-clock";
  version = "0.1.0";
  src = lib.fileset.toSource {
    root = ./rime-clock;
    fileset = lib.fileset.unions [ ./rime-clock/Cargo.toml ./rime-clock/Cargo.lock ./rime-clock/src ./rime-clock/vectors.json ];
  };
  cargoLock.lockFile = ./rime-clock/Cargo.lock;
  nativeBuildInputs = [ makeWrapper ];
  # A little longer than RINGS_FOR in model.rs, which stops it.
  postInstall = ''
    test -s ${sound}
    makeWrapper ${lib.getExe ring} $out/libexec/rime-ring-alarm --add-flags "${sound} 330 0.4 1.0"
    wrapProgram $out/bin/rime-clock --prefix PATH : $out/libexec
  '';
  meta.mainProgram = "rime-clock";
}
