# clang, lld and LLVM's binary tools, as OmaMobile builds this tree (LLVM=1). Their results on phones are for clang,
# and GCC rejects a driver in it (the AoC sound card's floating-point constants, under -mgeneral-regs-only).
#
# nixpkgs' kernel flags take clang from the stdenv but still name GNU ld and GNU binutils. All of them are replaced:
# GNU objcopy cannot read the vmlinux that lld links here.
#
# The version is held at the one the kernels that ran on a 7a were built with. To raise it: rename
# llvmPackages_21 in this directory, regenerate ./config, and boot the result on a real 7a before a release has it.
{ llvmPackages_21, buildPackages }:

let
  inherit (buildPackages.llvmPackages_21) lld llvm;
in
{
  inherit (llvmPackages_21) stdenv;
  extraMakeFlags = [
    "LD=${lld}/bin/ld.lld"
    "AR=${llvm}/bin/llvm-ar"
    "NM=${llvm}/bin/llvm-nm"
    "STRIP=${llvm}/bin/llvm-strip"
    "OBJCOPY=${llvm}/bin/llvm-objcopy"
    "OBJDUMP=${llvm}/bin/llvm-objdump"
    "READELF=${llvm}/bin/llvm-readelf"
  ];
}
