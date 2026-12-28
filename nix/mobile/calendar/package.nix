# rime-calendar, the service behind Rime Calendar. docs/nixos/calendar.md.
{ lib, stdenvNoCC, python3, wrapGAppsNoGuiHook, gobject-introspection, evolution-data-server, libical, glib, dconf
, dbus, gnome-keyring, radicale, curl, tzdata }:

let
  python = python3.withPackages (p: [ p.pygobject3 ]);
  # The tests play the shell and logind, which PyGObject alone makes long work of.
  testPython = python3.withPackages (p: [ p.pygobject3 p.dbus-python ]);
in
stdenvNoCC.mkDerivation {
  pname = "rime-calendar";
  version = "0.1.0";
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.fileFilter (f: f.hasExt "py" || f.hasExt "sh") ./.;
  };

  nativeBuildInputs = [ wrapGAppsNoGuiHook gobject-introspection ];
  # dconf: where the reminders that were put off or put away are kept.
  buildInputs = [ python evolution-data-server libical glib dconf ];

  installPhase = ''
    runHook preInstall
    mkdir -p $out/bin $out/lib
    cp -r rime_calendar $out/lib/
    ${python.interpreter} -m compileall -q $out/lib/rime_calendar
    printf '#!%s\nimport sys\nsys.path.insert(0, "%s")\nfrom rime_calendar.__main__ import main\nsys.exit(main())\n' \
      ${python.interpreter} $out/lib > $out/bin/rime-calendar
    chmod +x $out/bin/rime-calendar
    runHook postInstall
  '';

  doInstallCheck = true;
  nativeInstallCheckInputs = [ testPython dbus gnome-keyring radicale curl ];
  installCheckPhase = ''
    runHook preInstallCheck
    export PYTHONWARNINGS=ignore TZDIR=${tzdata}/share/zoneinfo DBUS_SESSION_CONF=${dbus}/share/dbus-1/session.conf
    export XDG_DATA_DIRS=${evolution-data-server}/share:${gnome-keyring}/share
    RIME_CALENDAR=$out/bin/rime-calendar bash tests/run.sh ${testPython.interpreter} tests/test_service.py
    runHook postInstallCheck
  '';

  meta.mainProgram = "rime-calendar";
}
