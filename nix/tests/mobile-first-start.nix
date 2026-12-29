# mobile-first-start: a phone fresh from the flash makes its owner's account from what rime-mobile-set-owner put into the
# root image, and the owner gets in over USB, by ssh and on the serial port.
#
# The machine is both ends of the cable: dummy_hcd is a USB controller connected to itself, and the computer's end of
# the network lives in its own network namespace. The gadget is the one the ramdisk makes (nix/mobile/stage1/init).
{ pkgs, self }:

let
  inherit (pkgs) lib;
  mobile = import ../mobile/images { inherit pkgs; hostPkgs = pkgs; };
  keys = pkgs.runCommand "mobile-first-start-keys" { nativeBuildInputs = [ pkgs.openssh ]; } ''
    mkdir $out
    ssh-keygen -q -t ed25519 -N "" -C test -f $out/id
  '';

  # A set whose root image the shipped tool has given an owner, and the owner's files read back out of it.
  owner = pkgs.runCommand "mobile-first-start-owner" { nativeBuildInputs = [ mobile.setOwner mobile.checker pkgs.e2fsprogs ]; } ''
    cp -rL ${self.checks.x86_64-linux.mobile-images.set} set
    chmod -R u+w set
    refused() { if "$@" 2> why; then echo "accepted: $*"; exit 1; fi; cat why; }
    echo 12a4 | refused rime-mobile-set-owner set phone --ssh-key ${keys}/id.pub
    grep "4 to 16 digits" why
    echo 1234 | refused rime-mobile-set-owner set root --ssh-key ${keys}/id.pub
    echo 1234 | refused rime-mobile-set-owner set phone --ssh-key ${keys}/id
    grep "not one ssh public key" why
    cmp set/rootfs.img ${self.checks.x86_64-linux.mobile-images.set}/rootfs.img

    echo 1234 | rime-mobile-set-owner set phone --ssh-key ${keys}/id.pub
    rime-mobile-image-check set
    echo 1234 | refused rime-mobile-set-owner set phone --ssh-key ${keys}/id.pub
    grep "already has an owner" why

    debugfs -R "ls -l /var/lib/rime-mobile-owner" set/rootfs.img | tee listing
    [ "$(grep -c '100600 (1)      0      0 ' listing)" = 3 ]
    debugfs -R "stat /var/lib/rime-mobile-owner" set/rootfs.img | grep "Mode:  0700"
    mkdir $out
    for f in name password-hash authorized_keys; do
      debugfs -R "cat /var/lib/rime-mobile-owner/$f" set/rootfs.img > $out/$f
    done
  '';
in
{
  mobile-first-start = pkgs.testers.runNixOSTest {
    name = "rime-mobile-first-start";
    nodes.phone = { pkgs, ... }: {
      imports = [ ../mobile/first-start/module.nix ];
      networking.networkmanager.enable = true;
      services.openssh = {
        enable = true;
        settings.PasswordAuthentication = false;
      };
      environment.systemPackages = [ pkgs.python3Minimal ];
      boot.kernelModules = [ "dummy_hcd" "libcomposite" "cdc_ncm" "cdc_acm" ];
      systemd.tmpfiles.settings.owner = lib.mapAttrs' (file: mode: lib.nameValuePair "/var/lib/rime-mobile-owner/${file}" { C = { inherit mode; argument = "${owner}/${file}"; }; })
        { name = "0600"; password-hash = "0600"; authorized_keys = "0600"; };
      systemd.services.test-gadget = {
        wantedBy = [ "sysinit.target" ];
        before = [ "sysinit.target" "NetworkManager.service" ];
        after = [ "systemd-modules-load.service" "sys-kernel-config.mount" ];
        unitConfig.DefaultDependencies = false;
        serviceConfig = { Type = "oneshot"; RemainAfterExit = true; };
        script = ''
          g=/sys/kernel/config/usb_gadget/rime
          mkdir -p $g/strings/0x409 $g/configs/c.1/strings/0x409
          echo 0x1d6b > $g/idVendor
          echo 0x0104 > $g/idProduct
          mkdir $g/functions/ncm.usb0 $g/functions/acm.serial
          ln -s $g/functions/ncm.usb0 $g/functions/acm.serial $g/configs/c.1/
          ls /sys/class/udc | head -n 1 > $g/UDC
        '';
      };
    };
    testScript = ''
      phone.wait_for_unit("multi-user.target")
      phone.wait_for_unit("rime-mobile-owner.service")
      with subtest("the account is the owner's, and what made it is gone"):
          phone.succeed("test $(id -u phone) = 1000")
          phone.succeed("id -nG phone | grep -w wheel | grep -w networkmanager")
          phone.fail("test -e /var/lib/rime-mobile-owner")
          assert phone.succeed("stat -c '%a %U' /home/phone/.ssh/authorized_keys").strip() == "600 phone"

      with subtest("ssh over the cable"):
          phone.wait_until_succeeds("ip -4 addr show usb0 | grep 172.16.42.1/24", timeout=60)
          # Not after waiting for an address from the computer first.
          phone.fail("journalctl -b -u NetworkManager | grep 'usb0.*failed for connection'")
          pc = phone.succeed("ls /sys/bus/usb/drivers/cdc_ncm/*/net | grep -v : | grep . | head -n 1").strip()
          phone.succeed(f"ip netns add pc && ip link set {pc} netns pc && ip -n pc addr add 172.16.42.2/24 dev {pc} && ip -n pc link set {pc} up")
          phone.succeed("install -m 600 ${keys}/id /tmp/id")
          ssh = "ip netns exec pc ssh -i /tmp/id -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null phone@172.16.42.1"
          assert phone.wait_until_succeeds(f"{ssh} whoami", timeout=60).strip() == "phone"
          phone.fail(f"{ssh.replace('-i /tmp/id', '-o BatchMode=yes -o IdentityAgent=none')} true")

      with subtest("the PIN on the serial port"):
          phone.wait_for_unit("rime-usb-login.service")
          # Until the computer's end is raw it echoes the waiting prompt back, and login takes that for a name.
          phone.succeed("stty -F /dev/ttyACM0 raw -echo && sleep 2 && systemctl restart rime-usb-login.service")
          phone.succeed("""python3 -c '
      import os, time, tty
      fd = os.open("/dev/ttyACM0", os.O_RDWR | os.O_NOCTTY)
      tty.setraw(fd)
      def until(text):
          got = b""
          while text not in got:
              got += os.read(fd, 1024)
      os.write(fd, b"\\r")
      until(b"login: ")
      os.write(fd, b"phone\\r")
      until(b"assword: ")
      os.write(fd, b"1234\\r")
      # What is typed before the shell is ready can be lost.
      while not os.path.exists("/tmp/by-pin"):
          os.write(fd, b"touch /tmp/by-pin\\r")
          time.sleep(2)
      '""", timeout=120)
          assert phone.succeed("stat -c %U /tmp/by-pin").strip() == "phone"

      with subtest("a login on the port with no computer there does not stop systemd"):
          phone.succeed("echo > /sys/kernel/config/usb_gadget/rime/UDC")
          phone.succeed("systemctl restart --no-block rime-usb-login.service && sleep 10")
          phone.succeed("timeout 30 systemd-run --wait --property=StandardInput=tty --property=TTYPath=/dev/tty9 true")

      with subtest("the account is there after a restart"):
          phone.shutdown()
          phone.start()
          phone.wait_for_unit("multi-user.target")
          phone.succeed("id phone && test -s /home/phone/.ssh/authorized_keys")
    '';
  };
}
