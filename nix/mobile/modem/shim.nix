# The library that Google's two modem programs load first. It gives them Android's properties and log without Android.
#
# It runs against Android's C library, so it is compiled against that library's own headers. The real libc.so and
# libdl.so are Google's files on the phone; here empty libraries with their names stand in, and shim-symbols.txt lists every
# function that may stay open.
{ runCommand, fetchFromGitHub, llvmPackages, source }:

let
  bionic = fetchFromGitHub {
    owner = "aosp-mirror";
    repo = "platform_bionic";
    rev = "android-15.0.0_r1";
    hash = "sha256-LlNrxEy3KmoIxXpq7lbVKS8AyvG8iyjBv9FPyG7OI/0=";
  };
  clang = llvmPackages.clang-unwrapped;
in
runCommand "rime-modem-shim" { nativeBuildInputs = [ clang llvmPackages.lld llvmPackages.llvm ]; } ''
  build() {
    clang --target=aarch64-linux-android35 -O2 -Wall -Wextra -Werror -fPIC -shared -nostdlib -fuse-ld=lld "$@"
  }
  touch empty.c
  build -Wl,-soname,libc.so -o libc.so empty.c
  build -Wl,-soname,libdl.so -o libdl.so empty.c

  include=${bionic}/libc
  mkdir -p $out/lib
  build -nostdinc -isystem $(clang -print-resource-dir)/include -isystem ${clang.lib or clang}/lib/clang/*/include \
    -isystem $include/include -isystem $include/kernel/uapi -isystem $include/kernel/uapi/asm-arm64 \
    -isystem $include/kernel/android/uapi -fvisibility=hidden \
    -Wl,-soname,omamobile-fp-shim.so -Wl,--no-as-needed -o $out/lib/omamobile-fp-shim.so \
    ${source}/fingerprint/shim/omamobile-fp-shim.c libc.so libdl.so

  llvm-nm -D --undefined-only $out/lib/omamobile-fp-shim.so | sed 's/.* //' | LC_ALL=C sort > open
  diff ${./shim-symbols.txt} open
  llvm-readelf -d $out/lib/omamobile-fp-shim.so | grep -q 'NEEDED.*libc.so'
''
