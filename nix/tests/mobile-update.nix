# mobile-update: rime-mobile-update changes a phone over ssh, refuses what does not fit, puts everything back when a write
# fails or on --back, and writes only slot B's boot partitions.
#
# The phone is an x86 VM with the 7a's partition names on a second disk. Its boot sets are real ones; its "systems" are
# made up, because this one is not started.
#
# mobile-unconfirmed: what an update that nobody confirms does (nix/mobile/update/unconfirmed.sh), with a made-up logind.
#
# mobile-display: the display driver's start (nix/mobile/display/start.sh) on a made-up /sys.
{ pkgs, self }:

let
  inherit (pkgs) lib;
  mobile = import ../mobile/images { inherit pkgs; hostPkgs = import self.inputs.nixpkgs { system = "aarch64-linux"; }; };
  inherit (self.checks.x86_64-linux.mobile-images) phone;
  kernelRelease = self.checks.x86_64-linux.mobile-images.kernelRelease;
  keys = pkgs.runCommand "mobile-update-keys" { nativeBuildInputs = [ pkgs.openssh ]; } ''
    mkdir $out
    ssh-keygen -q -t ed25519 -N "" -C test -f $out/id
  '';
  fakeSystem = name: pkgs.writeShellScriptBin "init" "echo ${name}";
  system = name: pkgs.runCommand "system-${name}" { } "mkdir $out; ln -s ${fakeSystem name}/bin/init $out/init";
  bundle = name: mobile.mkSystemBundle { toplevel = system name; inherit kernelRelease; };
  wrongKernel = mobile.mkSystemBundle { toplevel = system "c"; kernelRelease = "7.3.0-other"; };
  bootA = mobile.mkBootSet phone;
  bootB = mobile.mkBootSet (phone // { sourceRevision = lib.fixedWidthString 40 "1" ""; dtb = "${pkgs.runCommand "dtb" { nativeBuildInputs = [ pkgs.dtc ]; } ''
    mkdir $out
    cp ${phone.dtb} $out/dtb
    chmod u+w $out/dtb
    fdtput -t s $out/dtb / rime,test yes
  ''}/dtb"; });
in
{
  mobile-unconfirmed = pkgs.runCommand "rime-mobile-unconfirmed-check" { nativeBuildInputs = [ pkgs.shellcheck-minimal ]; } ''
    shellcheck -s bash ${../mobile/update/unconfirmed.sh}
    export RIME_UPDATE_ROOT=$PWD/root RIME_UPDATE_STEP=0.1 PATH=$PWD/bin:$PATH
    mkdir bin
    # Each look at the session takes the next answer from the list, and moves the clock on by 100 seconds.
    cat > bin/loginctl <<'END'
    #!${pkgs.runtimeShell}
    if [ "$1" = list-sessions ]; then
      read -r up < root/proc/uptime
      echo "$((''${up%% *} + 100)) 0" > root/proc/uptime
      echo "1 1000 phone seat0"
    else
      sed -n 1p root/hints
      sed -i '1{$!d}' root/hints
      [ ! -e root/confirm ] || rm -f root/var/lib/rime-mobile-update/unconfirmed
    fi
    END
    printf '%s\n' '#!${pkgs.runtimeShell}' 'echo "$*" > root/restarted' > bin/systemctl
    sed -i 's/^    //' bin/loginctl
    chmod +x bin/*
    marker=root/var/lib/rime-mobile-update/unconfirmed
    run() { # HINT…
      rm -rf root
      mkdir -p root/proc root/var/lib/rime-mobile-update root/sys/bus/platform/drivers/nvmem-reboot-mode/a/driver
      echo "20 0" > root/proc/uptime
      printf '%s\n' "$@" > root/hints
      touch $marker
      eval "''${before:-}"
      bash ${../mobile/update/unconfirmed.sh}
      [ ! -e $marker ]
    }
    # Unlocked after it was locked: somebody uses it.
    run no yes yes no
    [ ! -e root/restarted ]
    before="touch root/confirm" run yes
    [ ! -e root/restarted ]
    # Still locked, or a shell that never got as far as its lock screen.
    run yes
    [ "$(cat root/restarted)" = "reboot --reboot-argument=bootloader" ]
    run no
    [ -e root/restarted ]
    if before="rm -r root/sys" run yes; then echo "the marker went without a restart"; exit 1; fi
    [ ! -e root/restarted ]
    touch $out
  '';

  mobile-display = pkgs.runCommand "rime-mobile-display-check" { nativeBuildInputs = [ pkgs.shellcheck-minimal ]; } ''
    shellcheck -s bash ${../mobile/display/start.sh}
    export RIME_DISPLAY_ROOT=$PWD/root PATH=$PWD/bin:$PATH
    mkdir bin
    cat > bin/modprobe <<'END'
    #!${pkgs.runtimeShell}
    echo "$1" >> $RIME_DISPLAY_ROOT/loaded
    [ "$1" = gs_decon ] || exit 0
    [ -e $RIME_DISPLAY_ROOT/var/lib/rime/display-started ] || echo "no marker" >> $RIME_DISPLAY_ROOT/loaded
    cp $RIME_DISPLAY_ROOT/sys/module/gs_dsim_cmd/parameters/allow_tx $RIME_DISPLAY_ROOT/allowed-at-load
    [ -e $RIME_DISPLAY_ROOT/broken ] && exit 1
    ln -s $RIME_DISPLAY_ROOT/drivers/gs-decon $RIME_DISPLAY_ROOT/sys/bus/platform/devices/1c240000.display-controller/driver
    END
    sed -i 's/^    //' bin/modprobe
    printf '%s\n' '#!${pkgs.runtimeShell}' 'cat $RIME_DISPLAY_ROOT/sys/module/gs_dsim_cmd/parameters/allow_tx > $RIME_DISPLAY_ROOT/brightness' \
      'ls $RIME_DISPLAY_ROOT/run/rime/panel-commands && echo "$*" >> $RIME_DISPLAY_ROOT/brightness' > bin/systemctl
    chmod +x bin/*
    fresh() { # PANEL
      rm -rf root
      mkdir -p root/proc root/drivers/gs-decon root/sys/module/gs_dsim_cmd/parameters \
        root/sys/bus/platform/devices/1c240000.display-controller
      echo "quiet exynos_drm.panel_name=$1 x=y" > root/proc/cmdline
      echo 0 > root/sys/module/gs_dsim_cmd/parameters/allow_tx
    }
    marker=root/var/lib/rime/display-started
    start() { bash ${../mobile/display/start.sh}; }

    fresh sdc-s6e3fc5.0a; start
    [ "$(cat root/allowed-at-load)" = 1 ]
    [ "$(xargs < root/loaded)" = "gs_dsim_cmd panel_samsung_s6e3fc5 gs_decon" ]
    [ ! -e $marker ]
    # The brightness is restored once the panel takes commands.
    [ "$(xargs < root/brightness)" = "1 start systemd-backlight@backlight:1c2c0000.dsi.0.service" ]
    # The other panel is never sent this one's commands.
    fresh sdc-s6e3fc3; start
    [ "$(cat root/allowed-at-load)" = 0 ]
    [ ! -e root/brightness ]
    # A driver that fails says so, and the next start may try again.
    fresh sdc-s6e3fc5; touch root/broken
    if start; then echo "a failed driver passed"; exit 1; fi
    [ ! -e $marker ]
    # One that hung the phone is left alone.
    fresh sdc-s6e3fc5; mkdir -p root/var/lib/rime; touch $marker
    start | grep "never finished"
    [ ! -e root/loaded ]
    touch $out
  '';

  mobile-update = pkgs.testers.runNixOSTest {
    name = "rime-mobile-update";
    nodes.phone = { pkgs, ... }: {
      virtualisation = {
        emptyDiskImages = [ 256 ];
        writableStore = true;
        memorySize = 2048;
      };
      boot.kernelParams = [ "androidboot.slot_suffix=_b" ];
      services.openssh.enable = true;
      security.sudo.wheelNeedsPassword = false;
      users.users.phone = {
        isNormalUser = true;
        extraGroups = [ "wheel" ];
        openssh.authorizedKeys.keyFiles = [ "${keys}/id.pub" ];
      };
      environment.systemPackages = [ pkgs.util-linux ];
      system.extraDependencies = [ (system "old") ];
    };
    nodes.computer = {
      environment.systemPackages = [ mobile.updater ];
      virtualisation.additionalPaths = [ (bundle "a") wrongKernel bootA bootB ];
    };
    testScript = ''
      start_all()
      phone.wait_for_unit("sshd.service")
      computer.wait_for_unit("multi-user.target")
      computer.succeed("install -m 600 ${keys}/id /root/id")

      images = ["boot", "init_boot", "vendor_boot", "vendor_kernel_boot", "dtbo"]
      sizes = {"boot": 64, "init_boot": 8, "vendor_boot": 32, "vendor_kernel_boot": 32, "dtbo": 8}
      rows = "".join(f"size={sizes[n]}M, name={n}_b\n" for n in images) + "size=8M, name=boot_a\nsize=8M, name=efs\n"
      phone.succeed(f"printf '%s' '{rows}' | sed '1i label: gpt' | sfdisk -q /dev/vdb && udevadm settle")
      phone.succeed("for i in 1 2 3 4 5 6 7; do head -c 5M /dev/urandom > /dev/vdb$i; done; sync")
      phone.succeed("mkdir -p /tmp/root/proc/device-tree && printf 'google,gs201-lynx\\0google,gs201\\0' > /tmp/root/proc/device-tree/compatible")
      phone.succeed("nix-env -p /nix/var/nix/profiles/system --set ${system "old"}")

      update = "rime-mobile-update phone@phone -o IdentityFile=/root/id -o StrictHostKeyChecking=no -o LogLevel=ERROR --phone-root /tmp/root "
      A, B, SYSTEM = "${bootA}", "${bootB}", "${bundle "a"}"

      def disk():
          return phone.succeed("sha256sum /dev/vdb[1-7]").split()[::2]

      def profile():
          return phone.succeed("readlink -f /nix/var/nix/profiles/system").strip()

      def holds(name, folder):
          i = images.index(name) + 1
          size = computer.succeed(f"stat -c %s {folder}/{name}.img").strip()
          want = computer.succeed(f"sha256sum < {folder}/{name}.img").split()[0]
          return phone.succeed(f"head -c {size} /dev/vdb{i} | sha256sum").split()[0] == want

      first = disk()

      with subtest("what does not fit is refused before anything changes"):
          computer.fail(update + f"--system ${wrongKernel} --boot {A}")
          computer.fail(update + "--boot ${self.checks.x86_64-linux.mobile-images.rescue}")
          phone.succeed("cp /tmp/root/proc/device-tree/compatible /tmp/c; printf 'google,gs201-cheetah\\0' > /tmp/root/proc/device-tree/compatible")
          computer.fail(update + f"--boot {A}")
          phone.succeed("cp /tmp/c /tmp/root/proc/device-tree/compatible")
          computer.fail(update + "--back")
          assert disk() == first and profile() == "${system "old"}"

      with subtest("a system and its boot images"):
          print(computer.succeed(update + f"--system {SYSTEM} --boot {A} 2>&1"))
          assert all(holds(name, A) for name in images)
          assert profile() == "${system "a"}"
          assert disk()[5:] == first[5:], "a partition outside slot B's boot images changed"
          phone.succeed("test -e /var/lib/rime-mobile-update/unconfirmed")
          computer.succeed(update + "--confirm")
          phone.fail("test -e /var/lib/rime-mobile-update/unconfirmed")
      second = disk()

      with subtest("other boot images alone: only the ones that differ"):
          out = computer.succeed(update + f"--boot {B} 2>&1")
          assert "writing vendor_kernel_boot_b" in out and "writing boot_b" not in out, out
          assert holds("vendor_kernel_boot", B) and profile() == "${system "a"}"
          assert "already" in computer.succeed(update + f"--boot {B}")

      with subtest("back, twice"):
          computer.succeed(update + "--back")
          assert disk() == second and profile() == "${system "a"}"
          computer.succeed(update + "--back")
          assert disk() == first and profile() == "${system "old"}"
          phone.fail("test -e /var/lib/rime-mobile-update/unconfirmed")
          computer.fail(update + "--back")

      with subtest("a write that fails puts back what was written"):
          # boot_b and init_boot_b are written before the missing vendor_boot_b is noticed.
          phone.succeed("sfdisk -q --part-label /dev/vdb 3 spare --no-reread --force; blockdev --rereadpt /dev/vdb; udevadm settle")
          out = computer.fail(update + f"--system {SYSTEM} --boot {A} 2>&1")
          assert "writing init_boot_b" in out and "everything is back as it was" in out, out
          assert disk() == first and profile() == "${system "old"}"
    '';
  };
}
