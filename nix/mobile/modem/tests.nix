# checks.x86_64-linux.mobile-modem: the modem package builds, its setup command installs only what is right, and the
# overlay describes the modem as the drivers expect it.
{ runCommand, runtimeShell, rime-modem, dtc, python3 }:

runCommand "mobile-modem" { nativeBuildInputs = [ dtc python3 ]; } ''
  bash ${./tests/setup.sh} ${rime-modem}/bin/rime-modem-setup

  # Upstream's own tests of starting and stopping, on the changed copies.
  cp -r ${rime-modem.source}/packages/omamobile-modem upstream
  chmod -R u+w upstream
  cp ${rime-modem}/lib/rime-modem/omamobile-modem-cp upstream/lib/
  cp ${rime-modem}/lib/rime-modem/profiles/modem.conf upstream/profiles/
  sed -i 's|#!/bin/bash|#!${runtimeShell}|' upstream/test/*.py
  cd upstream
  for test in rfsd-lifecycle.py power-off.py; do python3 test/$test; done
  cd ..

  dtc -q -@ -I dts -O dtb -o modem.dtbo ${../images/overlays/modem.dtso}
  dtc -q -@ -I dts -O dtb -o board.dtb ${./tests/board.dts}
  fdtoverlay -i board.dtb -o modem.dtb modem.dtbo
  test "$(fdtget modem.dtb /soc@0/pcie@11920000 status)" = okay
  test "$(fdtget modem.dtb /soc@0/pcie@11920000/modem status)" = disabled
  test "$(fdtget modem.dtb /cpif pktproc_dl_support)" = 1
  test "$(fdtget modem.dtb /cpif mif,name)" = s5300
  touch $out
''
