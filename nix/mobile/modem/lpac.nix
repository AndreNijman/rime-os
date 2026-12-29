# lpac, which loads and switches the lines on the eSIM chip, at the commit OmaMobile uses. Not the 2.3.0 release that nixpkgs
# has: with omamobile-esim it stops after its first request, and it doesn't check who it talks to over the internet.
{ lib, stdenv, fetchFromGitHub, cmake, pkg-config, curl, cjson }:

stdenv.mkDerivation {
  pname = "lpac";
  version = "2.3.0-unstable-2026-11-26";
  src = fetchFromGitHub {
    owner = "estkme-group";
    repo = "lpac";
    rev = "2b8cfbcd2cd1c42e6ca05997706bd7eabbebaf4d";
    hash = "sha256-lsXLYRh8WdJmV6FxN8Am/DAwE5NRBwdN6bkOYcyuUpw=";
  };
  strictDeps = true;
  nativeBuildInputs = [ cmake pkg-config ];
  buildInputs = [ curl cjson ];
  # omamobile-esim is its only modem, so no other driver is built.
  cmakeFlags = [
    (lib.cmakeBool "USE_SYSTEM_DEPS" true)
    (lib.cmakeBool "BUILD_TESTING" false)
    (lib.cmakeBool "LPAC_WITH_APDU_PCSC" false)
    (lib.cmakeBool "LPAC_WITH_APDU_AT" false)
    (lib.cmakeBool "LPAC_WITH_HTTP_CURL" true)
  ];
  # It finds its two drivers through the first entry of its library path, which Nix removes because no library is in there.
  postFixup = ''
    patchelf --set-rpath "$out/lib/lpac:$(patchelf --print-rpath $out/bin/lpac)" $out/bin/lpac
  '';
  meta = {
    description = "Loads and switches the lines on an eSIM chip";
    homepage = "https://github.com/estkme-group/lpac";
    license = with lib.licenses; [ agpl3Only lgpl21Only gpl2Only cc0 mit ];
    mainProgram = "lpac";
  };
}
