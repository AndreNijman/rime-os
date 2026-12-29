# mobile-closure: nothing built for an x86 PC reaches the phone's system, read from the closure that would ship.
# The scan then runs on copies of the list with one PC path added, each of which it must refuse.
{ pkgs, self }:

let
  top = self.nixosConfigurations.rime-mobile.config.system.build.toplevel;
  # The PCs' file, which turns Wi-Fi power saving off.
  pcWifi = ../../../files/system/NetworkManager/20-rime-wifi-powersave.conf;
in
pkgs.runCommand "rime-mobile-closure" { closure = pkgs.closureInfo { rootPaths = [ top ]; }; } ''
  scan() { # $1 = a store path list
    n=$(wc -l < "$1")
    [ "$n" -gt 300 ] || { echo "only $n paths: this is not a system closure"; return 1; }
    grep -E '^/nix/store/[a-z0-9]{32}-[^/]*-rimed-|^/nix/store/[a-z0-9]{32}-rimed-' "$1" > /dev/null || { echo "no rimed"; return 1; }
    if grep -iE '^/nix/store/[a-z0-9]{32}-(nvidia|steam|gamescope|gamemode|grub|shim|linux-rime|rime-(boot|anticheat|kernel|scx|gaming)|msi-ec|xone|xpadneo|hyprland)' "$1"; then
      echo "the paths above belong to an x86 PC"; return 1
    fi
  }

  scan $closure/store-paths
  echo "closure: $(wc -l < $closure/store-paths) paths, $(cat $closure/total-nar-size) bytes NAR"
  # What a boot image runs: the stage 2 script, not systemd (nix/mobile/default.nix, boot.initrd.enable).
  if ! head -n 1 ${top}/init | grep -a '^#!' > /dev/null || ! grep -aF 'running activation script' ${top}/init > /dev/null; then
    echo "FAIL: ${top}/init is not the stage 2 script"; exit 1
  fi

  # Wi-Fi power saving, as NetworkManager itself reads the phone's files: on (3). With the PCs' file added it is off (2).
  nm=${top}/etc/NetworkManager
  wifi() { # $1 = a conf.d folder
    ${pkgs.networkmanager}/bin/NetworkManager --print-config --config $nm/NetworkManager.conf --config-dir "$1" \
      --system-config-dir "$PWD/none" --intern-config "$PWD/none.conf" > nm.conf
    sed -n 's/^wifi\.powersave *= *//p' nm.conf
  }
  mkdir pc none
  got=$(wifi $nm/conf.d)
  [ "$got" = 3 ] || { cat nm.conf; echo "FAIL: Wi-Fi power saving on the phone is '$got', not 3"; exit 1; }
  cp -L $nm/conf.d/*.conf ${pcWifi} pc/
  got=$(wifi $PWD/pc)
  [ "$got" = 2 ] || { cat nm.conf; echo "FAIL: with the PCs' file, power saving is '$got', not 2"; exit 1; }
  echo "Wi-Fi power saving: on"

  h=00000000000000000000000000000000
  for bad in nvidia-x11-1 steam-1 grub-2.14 rime-boot-0 rime-anticheat-1 linux-rime-7.2.9; do
    { cat $closure/store-paths; echo "/nix/store/$h-$bad"; } > m
    if scan m > log; then echo "FAIL: a closure with $bad passed"; exit 1; fi
    grep -F -- "$bad" log > /dev/null || { cat log; echo "FAIL: refused, but not for $bad"; exit 1; }
    echo "refused: $bad"
  done
  head -n 5 $closure/store-paths > m
  if scan m > log; then echo "FAIL: a five-path list passed"; exit 1; fi
  touch $out
''
