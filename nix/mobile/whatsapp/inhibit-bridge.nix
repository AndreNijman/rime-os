{ runCommandCC, pkg-config, systemdLibs }:

runCommandCC "rime-inhibit-bridge"
  {
    nativeBuildInputs = [ pkg-config ];
    buildInputs = [ systemdLibs ];
    meta.mainProgram = "rime-inhibit-bridge";
  } ''
  mkdir -p $out/bin
  $CC -std=gnu17 -O2 -Wall -Wextra -Wno-unused-parameter -Werror ${./inhibit-bridge.c} \
    $(pkg-config --cflags --libs libsystemd) -o $out/bin/rime-inhibit-bridge
''
