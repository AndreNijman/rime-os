# checks.fast-login: the login screen comes up, and a login works, while what it does not need is still starting.
#
# The desktop and Rime's services boot with four things held back by test-only gates, each released by
# the script: NetworkManager (so network.target and network-online.target), polkit, rimed, and the kernel crash
# summary (a non-empty pstore archive makes it run, as after a crash). Then:
#
#   greeter   greetd was exec'd and the greeter (sway + rime-greet) runs on VT 1 with all four still held, and
#             network.target was never reached: the user-session barrier (nix/modules/desktop.nix,
#             files/scripts/rime-user-sessions-unit) no longer waits for the network, and rime-crash-record no longer
#             holds the barrier.
#   login     typed at once through the greeter, with all four still held: Hyprland starts as the user.
#   late      polkit and rimed are released a moment later: polkitd registers the session's authentication agent
#             and the user reaches rimed over D-Bus. Then NetworkManager: the user's nmcli reaches it. Then the crash
#             summary finishes on its own.
#
# Mutants (nix build path:.#checks.x86_64-linux.fast-login.mutants.<name>; each must FAIL, at "greeter"):
#   network       the barrier ordered after network.target and remote-fs.target again (systemd's own ordering)
#   crash-record  rime-crash-record ordered before the barrier again
{ pkgs, self }:

let
  inherit (pkgs) lib;

  # A oneshot that returns when the test touches /run/rime-test-release-<name>.
  hold = name: "${pkgs.bash}/bin/bash -c 'until [ -e /run/rime-test-release-${name} ]; do sleep 0.2; done'";

  mutantModules = {
    network = { pkgs, ... }: {
      # The upstream unit is suppressed and the rewritten one has no network ordering; a drop-in puts it back.
      systemd.packages = [
        (pkgs.writeTextDir "lib/systemd/system/systemd-user-sessions.service.d/mutant.conf" ''
          [Unit]
          After=remote-fs.target network.target
        '')
      ];
    };
    crash-record = {
      systemd.services.rime-crash-record.before = [ "systemd-user-sessions.service" ];
    };
  };

  mk = mutant: pkgs.testers.runNixOSTest {
    name = "rime-fast-login" + lib.optionalString (mutant != null) "-mutant-${mutant}";
    node.pkgsReadOnly = false;
    # A mutant never shows the greeter: end it at the greeter's own timeout, not after an hour.
    globalTimeout = if mutant == null then 3600 else 1200;
    passthru.mutants = lib.optionalAttrs (mutant == null) (lib.mapAttrs (name: _: mk name) mutantModules);

    nodes.machine = { lib, pkgs, ... }: {
      # The desktop and Rime's services (rimed), as checks.desktop-lock: the shipped profile (nix/hosts/profile.nix)
      # adds gaming and the catalogue, nothing ordered before the greeter, and 1.2 GiB more closure (10.4 against
      # 9.2 GiB) for a hosted runner with about 14 GB free.
      imports = [ self.nixosModules.default ] ++ lib.optional (mutant != null) mutantModules.${mutant};
      rime.desktop.enable = true;
      rime.services.enable = true;

      users.users.rime = {
        isNormalUser = true;
        uid = 1000;
        initialPassword = "rime";
        extraGroups = [ "wheel" "video" "audio" "networkmanager" ];
      };
      virtualisation = {
        memorySize = 4096;
        cores = 4;
        # virtio-gpu: a KMS device Mesa's software rasteriser can drive (checks.desktop).
        qemu.options = [ "-vga none" "-device virtio-gpu-pci,xres=1280,yres=800" ];
      };
      environment.sessionVariables = {
        WLR_RENDERER = "pixman";
        QT_QUICK_BACKEND = "software";
      };
      systemd.services.rime-flathub-setup.enable = lib.mkForce false;
      # polkitd says "Registered Authentication Agent" at info; nixpkgs runs it at notice.
      security.polkit.extraArgs = [ "--no-debug" "--log-level=info" ];

      # The gates. Each is a oneshot its unit waits for; nothing else in the system is changed.
      systemd.services.rime-test-hold-network = {
        wantedBy = [ "NetworkManager.service" ];
        before = [ "NetworkManager.service" ];
        serviceConfig = { Type = "oneshot"; RemainAfterExit = true; TimeoutStartSec = "infinity"; ExecStart = hold "network"; };
      };
      systemd.services.rime-test-hold-polkit = {
        wantedBy = [ "polkit.service" ];
        before = [ "polkit.service" ];
        serviceConfig = { Type = "oneshot"; RemainAfterExit = true; TimeoutStartSec = "infinity"; ExecStart = hold "polkit"; };
      };
      systemd.services.rime-test-hold-rimed = {
        wantedBy = [ "rimed.service" ];
        before = [ "rimed.service" ];
        serviceConfig = { Type = "oneshot"; RemainAfterExit = true; TimeoutStartSec = "infinity"; ExecStart = hold "rimed"; };
      };
      # The crash summary runs when the pstore archive is not empty, as at every boot for 14 days after a crash.
      systemd.tmpfiles.rules = [ "f /var/lib/systemd/pstore/rime-test-not-a-crash 0644 root root - -" ];
      systemd.services.rime-crash-record.serviceConfig = {
        ExecStartPre = hold "crash";
        TimeoutStartSec = lib.mkForce "infinity";
      };
    };

    testScript = ''
      import shlex

      def as_rime(cmd):
          return "su - rime -c " + shlex.quote("export XDG_RUNTIME_DIR=/run/user/1000; " + cmd)

      def active_enter(unit):
          return int(machine.succeed(f"systemctl show -p ActiveEnterTimestampMonotonic --value {unit}").strip())

      held = ["rime-test-hold-network", "rime-test-hold-polkit", "rime-test-hold-rimed"]

      machine.start()

      with subtest("greeter: up with NetworkManager, polkit, rimed and the crash summary still held"):
          machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=300)
          machine.wait_until_succeeds(
              "loginctl list-sessions --no-legend | awk '$3==\"greetd\"{print $1}' | head -n1 | "
              "xargs -r -I{} loginctl show-session {} -p VTNr -p Class | tr '\\n' ' ' | grep 'VTNr=1' | grep 'Class=greeter'"
          )
          for h in held:
              machine.succeed(f"test \"$(systemctl show -p ActiveState --value {h}.service)\" = activating")
          machine.succeed("test \"$(systemctl show -p ActiveState --value rime-crash-record.service)\" = activating")
          for u in ["NetworkManager.service", "polkit.service", "rimed.service"]:
              machine.fail(f"systemctl is-active --quiet {u}")
          # greetd was exec'd, and network.target / network-online.target were not reached: ordered, not timed.
          greetd_exec = int(machine.succeed("systemctl show -p ExecMainStartTimestampMonotonic --value greetd.service").strip())
          assert greetd_exec > 0, greetd_exec
          assert active_enter("network.target") == 0, "network.target reached before the test released NetworkManager"
          assert active_enter("network-online.target") == 0
          after = machine.succeed("systemctl show -p After --value systemd-user-sessions.service").split()
          print("systemd-user-sessions After=", after)
          assert "network.target" not in after and "remote-fs.target" not in after, after
          # the rewritten unit is the one loaded, a live switch leaves it alone, and multi-user.target still wants it
          unit = machine.succeed("systemctl cat systemd-user-sessions.service")
          assert "WantsMountsFor=/home /var/home" in unit and "X-RestartIfChanged=false" in unit, unit
          machine.succeed("systemctl show -p Wants --value multi-user.target | tr ' ' '\\n' | grep -x systemd-user-sessions.service")
          machine.screenshot("greeter")

      with subtest("login: typed at once, with all four still held"):
          machine.succeed("install -d -o rime -g users /home/rime/.config /home/rime/.config/hypr")
          machine.succeed("cp -r /run/current-system/sw/share/rime/hypr/. /home/rime/.config/hypr/")
          machine.succeed("grep -rl '@KB_' /home/rime/.config/hypr | xargs -r sed -i -e 's|@KB_LAYOUT@|us|g' -e 's|@KB_VARIANT@||g'")
          machine.succeed("chown -R rime:users /home/rime/.config")
          machine.send_chars("rime\n")
          machine.sleep(2)
          machine.send_chars("rime\n")
          machine.wait_until_succeeds("ls /run/user/1000/hypr/*/.socket.sock", timeout=180)
          machine.succeed(
              "for s in $(loginctl list-sessions --no-legend | awk '$3==\"rime\"{print $1}'); do "
              "loginctl show-session $s -p VTNr -p Class -p Service | tr '\\n' ' '; echo; done | "
              "grep 'VTNr=1' | grep 'Class=user' | grep 'Service=greetd'"
          )
          assert active_enter("network.target") == 0, "the login waited for the network"
          for u in ["NetworkManager.service", "polkit.service", "rimed.service"]:
              machine.fail(f"systemctl is-active --quiet {u}")

      with subtest("late: polkit and rimed arrive after the session started, and are picked up"):
          machine.sleep(2)
          machine.succeed("touch /run/rime-test-release-polkit /run/rime-test-release-rimed")
          machine.wait_for_unit("polkit.service")
          machine.wait_for_unit("rimed.service")
          # the session's polkit agent (session.lua starts it at login) registered once polkitd came up
          machine.wait_until_succeeds("journalctl -b -u polkit --no-pager | grep -q 'Registered Authentication Agent for unix-session'", timeout=90)
          print(machine.succeed("journalctl -b -u polkit --no-pager -o short-monotonic | grep -E 'Started polkitd|Registered Authentication Agent'"))
          machine.wait_until_succeeds(as_rime(
              "busctl --system get-property org.rimeos.Rimed1 /org/rimeos/Rimed1 org.rimeos.Rimed1.Power Tier"), timeout=60)
          # a rimed client the session started while rimed was held is still running once rimed is up
          rimed_up = int(machine.succeed("systemctl show -p ExecMainStartTimestampMonotonic --value rimed.service").strip())
          boost = machine.succeed("pgrep -u rime -f '^/run/current-system/sw/bin/rime ui hypr-boost' | head -n1").strip()
          started = int(machine.succeed(f"awk '{{print $22}}' /proc/{boost}/stat").strip()) * 1000000 // int(machine.succeed("getconf CLK_TCK").strip())
          assert started < rimed_up, (started, rimed_up)

      with subtest("late: NetworkManager arrives last, and the session reaches it"):
          machine.succeed("touch /run/rime-test-release-network")
          machine.wait_for_unit("NetworkManager.service")
          machine.wait_for_unit("network.target")
          machine.wait_until_succeeds(as_rime("nmcli -t -f RUNNING general | grep -x running"), timeout=60)
          assert active_enter("network.target") > greetd_exec

      with subtest("late: the crash summary finishes on its own"):
          machine.succeed("touch /run/rime-test-release-crash")
          machine.wait_until_succeeds("test \"$(systemctl show -p Result --value rime-crash-record.service)\" = success "
                                      "&& test \"$(systemctl show -p ActiveState --value rime-crash-record.service)\" != activating", timeout=60)
          # what the greeter waited for, for the record (printed, not asserted: a VM's timings are not a laptop's)
          machine.execute("systemctl is-system-running --wait", timeout=120)  # running or degraded: either ends the boot
          print(machine.succeed("systemd-analyze critical-chain greetd.service --no-pager"))
    '';
  };
in
mk null
