# rime-apps-helper: the half of Rime Apps that is not screens. docs/nixos/rime-apps.md.
{ lib, stdenvNoCC, python3, flatpak, ostree, glib, gobject-introspection, wrapGAppsNoGuiHook, openssl }:

let
  python = python3.withPackages (p: [ p.pygobject3 ]);
in
stdenvNoCC.mkDerivation {
  name = "rime-apps-helper";
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [ ./rime-apps-helper.py ./rime_apps_android.py ./rime_apps_apk.py ./rime_apps_catalogue.py ./test_apk.py ./test_store.py ];
  };
  nativeBuildInputs = [ gobject-introspection wrapGAppsNoGuiHook ];
  buildInputs = [ python flatpak ostree glib ]; # their typelibs reach the wrapper through the hooks
  installPhase = ''
    runHook preInstall
    install -Dm644 -t $out/share/rime-apps rime_apps_*.py
    install -Dm755 rime-apps-helper.py $out/share/rime-apps/rime-apps-helper
    runHook postInstall
  '';
  dontWrapGApps = true;
  postFixup = ''
    makeWrapper $out/share/rime-apps/rime-apps-helper $out/bin/rime-apps-helper "''${gappsWrapperArgs[@]}" \
      --prefix PATH : ${lib.makeBinPath [ openssl ]}
    ${python}/bin/python3 -m py_compile $out/share/rime-apps/*.py $out/share/rime-apps/rime-apps-helper
    rm -r $out/share/rime-apps/__pycache__
  '';
  doInstallCheck = true;
  nativeInstallCheckInputs = [ openssl ];
  installCheckPhase = ''
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=$out/share/rime-apps ${python}/bin/python3 -W ignore::ResourceWarning -m unittest test_apk test_store
  '';
  meta.mainProgram = "rime-apps-helper";
}
