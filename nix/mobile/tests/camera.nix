# The camera libraries as the phone has them: PipeWire loads the build that knows the 7a's sensors, and the memory
# heap reaches the session. No camera is involved.
{ pkgs, self }:

let
  phone = self.nixosConfigurations.rime-mobile.config;
  pipewire = phone.services.pipewire.package;
  rules = phone.environment.etc."udev/rules.d".source;
in
pkgs.runCommand "mobile-camera" { nativeBuildInputs = [ pkgs.glibc.bin pkgs.systemd ]; } ''
  plugin=$(echo ${pipewire}/lib/spa-*/libcamera/libspa-libcamera.so)
  lib=$(ldd "$plugin" | sed -n 's/.*libcamera\.so[^ ]* => \([^ ]*\) .*/\1/p')
  echo "PipeWire's camera plugin uses $lib"
  case $lib in *-libcamera-pixel-7a-*) ;; *) echo "that is not the phone's build"; exit 1 ;; esac

  root=''${lib%/lib/*}
  for sensor in imx712 imx787; do
    test -s "$root/share/libcamera/ipa/simple/$sensor.yaml"
  done
  test -s "$root/lib/libcamera/ipa/ipa_soft_simple.so.sign"
  # Starts, loads its pipeline and finds nothing here.
  HOME=$TMPDIR "$root/bin/cam" -l

  udevadm verify --resolve-names=never ${rules}/70-rime-camera.rules
  touch $out
''
