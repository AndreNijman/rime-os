# reboot-to as a static aarch64 program. clang and lld build for any machine, so an x86 builder needs no emulator.
{ pkgs }:

pkgs.runCommand "rime-mobile-reboot-to" {
  nativeBuildInputs = [ pkgs.llvmPackages.clang-unwrapped pkgs.llvmPackages.lld ];
  meta.mainProgram = "reboot-to";
} ''
  mkdir -p $out/bin
  clang --target=aarch64-linux-gnu -Wall -Wextra -Werror -Os -ffreestanding -fno-stack-protector -nostdlibinc \
    -isystem ${pkgs.pkgsCross.aarch64-multiplatform.linuxHeaders}/include \
    -nostdlib -static -fuse-ld=lld -Wl,--build-id=none -o $out/bin/reboot-to ${./reboot-to.c}
''
