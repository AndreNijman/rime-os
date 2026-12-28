# clang, lld and LLVM's binary tools, as OmaMobile builds this tree (LLVM=1). Their results on phones are for clang,
# and GCC rejects a driver in it (the AoC sound card's floating-point constants, under -mgeneral-regs-only).
#
# nixpkgs' kernel flags take clang from the stdenv but still name GNU ld and GNU binutils. All of them are replaced:
# GNU objcopy cannot read the vmlinux that lld links here.
{ llvmPackages, buildPackages }:

let
  inherit (buildPackages.llvmPackages) lld llvm;
in
{
  inherit (llvmPackages) stdenv;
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
