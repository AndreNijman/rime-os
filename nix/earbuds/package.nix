# rime-buds: control of Sony WF-1000XM6 earbuds. docs/nixos/earbuds.md.
{ lib, rustPlatform, pkg-config, dbus, python3 }:

rustPlatform.buildRustPackage {
  pname = "rime-buds";
  version = "0.1.0";
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [ ./Cargo.toml ./Cargo.lock ./clippy.toml ./crates ./tests ./LICENSE ./NOTICE ];
  };
  cargoLock.lockFile = ./Cargo.lock;

  nativeBuildInputs = [ pkg-config ];
  buildInputs = [ dbus ];

  # The binary that ships, against a simulated pair on a private bus.
  nativeInstallCheckInputs = [ dbus (python3.withPackages (p: [ p.dbus-python p.pygobject3 ])) ];
  doInstallCheck = true;
  installCheckPhase = ''
    runHook preInstallCheck
    RIME_BUDS=$out/bin/rime-buds sh tests/run.sh
    runHook postInstallCheck
  '';

  postInstall = "install -Dm644 LICENSE NOTICE -t $out/share/doc/rime-buds";

  meta = {
    description = "Control Sony WF-1000XM6 earbuds";
    license = lib.licenses.mit;
    mainProgram = "rime-buds";
    platforms = lib.platforms.linux;
  };
}
