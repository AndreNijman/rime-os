# clang and lld, as OmaMobile builds this tree (LLVM=1): their results on phones are for clang, and GCC rejects a
# driver in it (the AoC sound card's floating-point constants, under -mgeneral-regs-only).
{ llvmPackages, buildPackages }:
{
  inherit (llvmPackages) stdenv;
  extraMakeFlags = [ "LD=${buildPackages.llvmPackages.lld}/bin/ld.lld" ];
}
