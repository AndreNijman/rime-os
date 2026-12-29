# checks.x86_64-linux.mobile-modem-radio and -calls: upstream's own tests on the copies radio.nix changes. They run the real
# sitd and the real D-Bus bridge against upstream's simulated modem. Two derivations, so they run side by side.
{ lib, radio, dbus, iproute2, lpac, systemd, util-linux }:

let
  run = name: script: radio.overrideAttrs (old: {
    name = "mobile-modem-${name}";
    nativeBuildInputs = old.nativeBuildInputs ++ [ radio.python dbus iproute2 systemd ];
    buildPhase = ''
      export PYTHONDONTWRITEBYTECODE=1 HOME=$TMPDIR SIT_SIM=$PWD/tools/sit-sim
      export OMAMOBILE_SIT_APN_OVERRIDES=$PWD/packages/omamobile-modem-sit/share/apn-overrides.conf
      patchShebangs packages/omamobile-modem-sit packages/omamobile-mmd tools/sit-sim
      ${script}
    '';
    installPhase = "touch $out";
    postFixup = "";
  });
in
{
  radio = run "radio" ''
    python3 ${./tests/test_numbers.py} packages/omamobile-modem-sit
    python3 -W ignore::ResourceWarning ${./tests/test_lpac.py} ${lib.getExe lpac}
    SHELL_PATH=$SHELL python3 -W ignore ${./tests/test_practice.py} ${./rime_esim_practice.py}
    python3 -W ignore::ResourceWarning ${./tests/test_slot.py} packages/omamobile-modem-sit
    cd packages/omamobile-modem-sit/test
    substituteInPlace test_esim.py --replace-fail "'/usr/bin/setpriv'" "'${util-linux}/bin/setpriv'" \
      --replace-fail "'/usr/bin/lpac'" "'${lib.getExe lpac}'"
    # Most of these wait for timeouts, so they run side by side too, and test_sim.py's one by one.
    { ls test_*.py | grep -v test_sim.py; sed -nE 's/^class (\w+)\(.*/\1/p; s/^    def (test_\w+)\(.*/\1/p' test_sim.py |
      awk '/^test_/ { print "test_sim." class "." $0; next } { class = $0 }'; } | xargs -P 8 -I{} sh -c 'python3 -W ignore::ResourceWarning -m unittest {} > {}.log 2>&1 || { tail -40 {}.log; exit 1; }'
  '';
  calls = run "calls" ''
    cd packages/omamobile-mmd/test
    printf '%s\n' test_api test_env test_bridge test_chain | xargs -P 4 -I{} sh -c 'python3 -W ignore -m unittest {} > {}.log 2>&1 || { tail -40 {}.log; exit 1; }'
  '';
}
