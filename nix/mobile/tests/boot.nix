# mobile-boot: the rime-mobile system boots on an emulated ARM CPU, Rime's services answer, and the phone's shell comes
# up locked.
#
# No KVM: GitHub's hosted ARM runners offer none.
{ pkgs, self }:

pkgs.testers.runNixOSTest {
  name = "rime-mobile-boot";

  # nixosModules.default sets nixpkgs.overlays (pkgs.rime.*), so nodes evaluate their own nixpkgs.
  node.pkgsReadOnly = false;
  requiredFeatures.kvm = false;
  qemu.package = pkgs.callPackage ../../tests/lib/rime-qemu.nix {
    qemu = pkgs.qemu_test;
    guest = "aarch64";
  };

  nodes.machine = { lib, ... }: {
    imports = [
      self.nixosModules.default
      ../default.nix
    ];
    # QEMU starts the kernel with NixOS's own initrd in place of a phone's boot image.
    boot.initrd.enable = lib.mkForce true;
    virtualisation = {
      cores = 4;
      memorySize = 3072;
      # An ARMv8.2 core, what the Tensor G2's are, instead of `max`: an instruction only a newer core has would trap
      # here. Later arguments win, so this also turns KVM off where it exists (it accepts no named CPU model).
      qemu.options = [
        "-machine accel=tcg"
        "-cpu cortex-a76"
        "-device virtio-gpu-pci,xres=1080,yres=2400"
      ];
    };
    # The phone's user. No linger: the session is what starts the user manager, as on a phone.
    users.users.alice = {
      isNormalUser = true;
      uid = 1000;
      password = "2580";
      extraGroups = lib.optional ((import ../exp-variant.nix).testgroup or false) "video";
    };
    systemd.services.aclmon = {
      wantedBy = [ "multi-user.target" "rime-phone.service" ];
      before = [ "rime-phone.service" ];
      unitConfig.DefaultDependencies = false;
      script = ''
        last=
        for ((i = 0; i < 1500; i++)); do
          now=$(${pkgs.acl}/bin/getfacl -pc /dev/dri/card* /dev/dri/renderD* 2>&1 | ${pkgs.coreutils}/bin/tr '\n' ' ')
          if [ "$now" != "$last" ]; then read -r t _ < /proc/uptime; echo "$t $now" >> /run/acl; last=$now; fi
          ${pkgs.coreutils}/bin/sleep 1
        done
      '';
    };
    systemd.services.udevmon = {
      wantedBy = [ "sysinit.target" ];
      before = [ "systemd-udev-trigger.service" ];
      unitConfig.DefaultDependencies = false;
      serviceConfig = {
        Type = "exec";
        ExecStartPost = "${pkgs.coreutils}/bin/sleep 2";
        ExecStart = "${pkgs.bash}/bin/sh -c '${pkgs.systemd}/bin/udevadm monitor --kernel --udev > /run/mon'";
      };
    };
    # pamtester asks PAM what the lock screen asks it; secret-tool asks the keyring what Mail asks it.
    environment.systemPackages = [ pkgs.pamtester pkgs.libsecret ];
  };

  skipTypeCheck = true;
  skipLint = true;
  testScript = ''
    import json
    import re
    from datetime import timedelta

    slow = timedelta(minutes=10)

    machine.start()
    # The first boot takes minutes in emulation: activation alone ran for 226 s. The driver gives the guest's shell
    # 300 s from the first command, so wait on the console before giving one.
    machine.wait_for_console_text("Reached target Multi-User System", timeout=timedelta(minutes=30))
    machine.wait_for_unit("multi-user.target", timeout=slow)

    machine.execute("udevadm settle --timeout=900", timeout=slow)
    print("MON gave up", machine.execute("journalctl -b -q --no-pager -o cat -u systemd-udev-trigger.service | grep 'did not settle'")[1])
    print("MON restarts", machine.succeed("systemctl show -P NRestarts rime-phone.service"))
    mon = machine.succeed("cat /run/mon")
    ev = {}
    order = 0
    for line in mon.splitlines():
        m = re.match(r"(KERNEL|UDEV) *\[([0-9.]+)\] (\w+) +(\S+) \((\S+)\)", line)
        if not m:
            continue
        k = (m[4], m[3])
        if m[1] == "KERNEL":
            order += 1
            ev.setdefault(k, [order, float(m[2]), None, m[5]])
        elif k in ev and ev[k][2] is None:
            ev[k][2] = float(m[2])
    rows = sorted(ev.items(), key=lambda x: x[1][0])
    done = sorted((v[2], k[0], v[3], v[0], v[1]) for k, v in rows if v[2])
    print("MON events", len(rows), "done", len(done))
    for i, (t, p, sub, o, kt) in enumerate(done):
        if i % 40 == 0 or i < 120 or "drm" in p or "hvc0" in p:
            print(f"MON done#{i} at {t:.1f} kernel#{o} at {kt:.1f} {sub} {p}")
    print("MON subs", sorted(((sum(1 for r in rows if r[1][3] == x), x) for x in {r[1][3] for r in rows}), reverse=True)[:40])
    print('MON variant ${builtins.toJSON (import ../exp-variant.nix)}')
    for l in machine.succeed("cat /run/acl").splitlines():
        print("MON acl", l)
    for l in machine.execute("journalctl -b --no-pager -o short-monotonic | grep -E 'EXP access|Scheduled restart job|Permission denied|kms_swrast|New session|Could not take device'")[1].splitlines():
        print("MON log", l[:170])
    print("MON groups", machine.execute("ls -l /dev/dri; for p in $(pgrep -x labwc); do grep Groups /proc/$p/status; done; getent group video render")[1])
    print(machine.execute("systemctl cat systemd-udev-trigger.service systemd-udevd.service; journalctl -b -u systemd-udevd -u systemd-udev-trigger --no-pager; systemd-analyze blame | head -40; ps -eo pid,etimes,time,args --sort=-time | head -30")[1])
'';
}
