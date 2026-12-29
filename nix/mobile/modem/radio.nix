# The 7a's radio software: OmaMobile's sitd (SIM, registration, data, texts and calls in the modem's own protocol), its
# mobile data route, and mmd, which offers all of it as ModemManager's D-Bus API to ordinary phone apps.
#
# Settings are in /var/lib/rime/modem/radio.conf, which `omamobile-sit-config` writes. Without the file the defaults
# hold. rime_numbers.py and numbers.patch add the way numbers are typed at home, rime_slot.py and slot.patch the eSIM.
{ lib, stdenvNoCC, makeWrapper, writeShellApplication, python3, source
, alsa-utils, coreutils, iproute2, iputils, jq, lpac, mobile-broadband-provider-info, systemd, util-linux }:

let
  python = python3.withPackages (p: [ p.pygobject3 ]);
  look = writeShellApplication {
    name = "rime-modem-look";
    runtimeInputs = [ coreutils jq python systemd ];
    # omamobile-* are beside it.
    text = ''
      here=$(dirname "$(realpath "$0")")
      PATH=$here:$PATH
      slot=$here/../lib/omamobile-sit/rime_slot.py
    '' + builtins.readFile ./rime-modem-look.sh;
  };
in
stdenvNoCC.mkDerivation {
  pname = "rime-modem-radio";
  version = "0.4";
  src = source;
  patches = [ ./numbers.patch ./slot.patch ];

  nativeBuildInputs = [ makeWrapper ];
  strictDeps = true;

  postPatch = ''
    sit=packages/omamobile-modem-sit
    mmd=packages/omamobile-mmd
    cp ${./rime_numbers.py} $sit/lib/rime_numbers.py
    cp ${./rime_slot.py} $sit/lib/rime_slot.py
    cat ${./apn-overrides.conf} >> $sit/share/apn-overrides.conf

    # Each of these has to change something, so an update of the source can't lose one quietly.
    conf=/var/lib/rime/modem/radio.conf
    for f in lib/{paths,bringup,data_call}.py lib/omamobile-sit-config bin/omamobile-sit; do
      substituteInPlace $sit/$f --replace-fail /etc/omamobile/modem-sit.conf $conf
    done
    substituteInPlace $mmd/lib/main.py --replace-fail /etc/omamobile/modem-sit.conf $conf
    substituteInPlace $sit/lib/paths.py --replace-fail /usr/lib/omamobile/modem-sit.conf.d $out/share/omamobile/modem-sit/defaults
    substituteInPlace $sit/lib/carrier_apn.py \
      --replace-fail /usr/share/mobile-broadband-provider-info ${mobile-broadband-provider-info}/share/mobile-broadband-provider-info \
      --replace-fail /usr/share/omamobile $out/share/omamobile
    substituteInPlace $sit/lib/carrier_manifest.py --replace-fail /usr/lib/omamobile-vendor/modem/root /var/lib/rime/modem/root
    substituteInPlace $sit/bin/omamobile-sit --replace-fail /usr/lib/omamobile-sit/ $out/lib/omamobile-sit/
    substituteInPlace $sit/bin/omamobile-esim \
      --replace-fail "'/usr/bin/lpac'" "'${lib.getExe lpac}'" --replace-fail /usr/bin/setpriv ${util-linux}/bin/setpriv
    substituteInPlace $sit/polkit/org.omamobile.modem-sit.policy --replace-fail /usr/lib/omamobile-sit $out/lib/omamobile-sit
  '';

  installPhase = ''
    runHook preInstall
    for p in omamobile-modem-sit omamobile-mmd; do
      bash packages/$p/install $PWD/stage
    done
    mkdir -p $out/share/omamobile/modem-sit/defaults $out/share/doc/rime-modem-radio
    cp -r stage/usr/bin stage/usr/lib $out/
    cp -r stage/usr/share/{omamobile,polkit-1,dbus-1,licenses} $out/share/
    # The units, the sleep hook and NetworkManager's file are module.nix's.
    rm -r $out/lib/systemd $out/lib/NetworkManager
    cp stage/etc/omamobile/modem-sit.conf $out/share/doc/rime-modem-radio/radio.conf
    printf '[control]\nfollow_screen = yes\n' > $out/share/omamobile/modem-sit/defaults/50-lynx.conf
    runHook postInstall
  '';

  postFixup = ''
    { echo '#!/usr/bin/env python3'; cat ${./rime_esim_practice.py}; } > $out/bin/rime-esim-practice
    chmod 755 $out/bin/rime-esim-practice
    for f in $out/bin/* $out/lib/omamobile-sit/omamobile-sit-config; do
      sed -i '1s|^#!.*|#!${python}/bin/python3|' $f
    done
    for f in $out/bin/*; do
      wrapProgram $f --prefix PATH : ${lib.makeBinPath [ alsa-utils iproute2 iputils systemd util-linux ]}
    done
    install -m 755 ${look}/bin/rime-modem-look $out/bin/
    # No quoted path of the source's own system may be left. voice_audio.py's is the unit of a sound service
    # that Rime doesn't have; it only looks whether the file is there.
    if grep -rnE "^[^#]*['\"](/usr/(lib|share|bin)|/etc/omamobile)" $out/bin $out/lib --exclude=voice_audio.py | grep -v '"/usr/lib/omamobile-'; then
      echo "a path was not changed"; exit 1
    fi
  '';

  passthru = { inherit python; };
  meta.license = lib.licenses.mit;
}
