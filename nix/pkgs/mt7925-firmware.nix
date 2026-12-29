# MediaTek MT7925 Wi-Fi firmware, build 20260813, found ahead of linux-firmware's (nix/modules/fedora-parity.nix).
#
# It is the build Rime already shipped (linux-firmware 20261019). The next one, 20261126 (linux-firmware 20261224), is
# reported to cut downloads to 16-30 Mbit/s on this card. An older build, 20260605, was no steadier in a side by side
# test on one laptop. Only the two Wi-Fi files are held; Bluetooth stays with linux-firmware.
#
# Drop this when a newer build keeps full speed on an MT7925 laptop. The bootc image carries the same two files
# (Containerfile.core, "MT7925 Wi-Fi firmware"); checks.wifi-firmware compares both with ./mt7925-firmware.sha256.
{ lib, runCommand, fetchurl }:

let
  commit = "a2dcb924f0897368b0b4f305cbf9808cdda90ce0";
  sums = lib.filter (l: l != "") (lib.splitString "\n" (builtins.readFile ./mt7925-firmware.sha256));
  files = map (
    l:
    let
      m = lib.match "([0-9a-f]{64})  (.+)" l;
      name = lib.elemAt m 1;
    in
    {
      inherit name;
      src = fetchurl {
        urls = [
          "https://gitlab.com/kernel-firmware/linux-firmware/-/raw/${commit}/mediatek/mt7925/${name}"
          "https://git.kernel.org/pub/scm/linux/kernel/git/firmware/linux-firmware.git/plain/mediatek/mt7925/${name}?id=${commit}"
        ];
        sha256 = lib.elemAt m 0;
        inherit name;
      };
    }
  ) sums;
in
assert lib.length files == 2;
runCommand "mt7925-firmware-20260813"
  {
    meta = {
      description = "MediaTek MT7925 Wi-Fi firmware, held at build 20260813";
      license = lib.licenses.unfreeRedistributableFirmware;
      platforms = lib.platforms.linux;
    };
  }
  (lib.concatMapStrings (f: ''
    install -Dm444 ${f.src} $out/lib/firmware/mediatek/mt7925/${f.name}
  '') files)
