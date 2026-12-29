# rime-watch, and the ringer it starts. docs/nixos/watch.md.
{ lib, rustPlatform, writeShellApplication, makeWrapper, jq, pipewire, wireplumber, sound-theme-freedesktop }:

let
  ring = writeShellApplication {
    name = "ring-phone";
    runtimeInputs = [ jq pipewire wireplumber ];
    text = builtins.readFile ./ring-phone.sh;
  };
in
rustPlatform.buildRustPackage {
  pname = "rime-watch";
  version = "0.1.0";
  src = lib.fileset.toSource {
    root = ./rime-watch;
    fileset = lib.fileset.unions [ ./rime-watch/Cargo.toml ./rime-watch/Cargo.lock ./rime-watch/src ./rime-watch/vectors.json ];
  };
  cargoLock.lockFile = ./rime-watch/Cargo.lock;
  nativeBuildInputs = [ makeWrapper ];
  postInstall = ''
    makeWrapper ${lib.getExe ring} $out/libexec/rime-ring-phone \
      --add-flags ${sound-theme-freedesktop}/share/sounds/freedesktop/stereo/phone-incoming-call.oga
    test -s ${sound-theme-freedesktop}/share/sounds/freedesktop/stereo/phone-incoming-call.oga
    wrapProgram $out/bin/rime-watch --prefix PATH : $out/libexec:${lib.makeBinPath [ wireplumber ]}
  '';
  meta.mainProgram = "rime-watch";
}
