# checks.x86_64-linux.mobile-modem*.
{ pkgs }:

let
  modem = import ./. { inherit pkgs; };
in
{
  mobile-modem = modem.check;
  mobile-modem-radio = modem.radioChecks.radio;
  mobile-modem-calls = modem.radioChecks.calls;
  mobile-modem-services = import ./tests-services.nix { inherit pkgs; inherit (modem) source; };
}
