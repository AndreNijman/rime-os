# hwcomposer.rime.so for Waydroid's 64-bit ARM Android (rime.c), at the place it has in there. Android picks it by the
# property ro.hardware.hwcomposer, and takes Waydroid's own when it is not there.
{ runCommand, llvmPackages }:

runCommand "rime-hwcomposer" { nativeBuildInputs = [ llvmPackages.clang-unwrapped llvmPackages.lld ]; } ''
  android="clang --target=aarch64-linux-android33 -nostdlib -shared -fPIC -fuse-ld=lld"
  # A stand-in to link against, for its name alone.
  touch waydroid.c
  $android -Wl,-soname,hwcomposer.waydroid.so waydroid.c -o hwcomposer.waydroid.so

  mkdir -p $out/vendor/lib64/hw
  $android -O2 -Wall -Wextra -Werror ${./rime.c} hwcomposer.waydroid.so -o $out/vendor/lib64/hw/hwcomposer.rime.so \
    -Wl,-soname,hwcomposer.rime.so -Wl,-rpath,'$ORIGIN' -Wl,--no-as-needed -Wl,-z,now -Wl,--hash-style=both \
    -Wl,--build-id=sha1
''
