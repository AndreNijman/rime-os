# mobile-memory: with programs waiting for memory, the app left longest is closed, and the ones in use or at work are not.
{ pkgs }:

pkgs.testers.runNixOSTest {
  name = "rime-mobile-memory";
  # Hosted ARM runners have none.
  requiredFeatures.kvm = false;
  nodes.machine = { lib, ... }: {
    imports = [ ../memory ];
    virtualisation.memorySize = 700; # always under the 500 MB, and over half of it
    users.users.alice = { isNormalUser = true; uid = 1000; linger = true; };
    services.pipewire = { enable = true; pulse.enable = true; };
    security.polkit.enable = true;
    security.polkit.extraConfig = ''
      polkit.addRule(function(action) { if (action.id.indexOf("org.freedesktop.login1.inhibit") == 0) return polkit.Result.YES; });
    '';
    # The phone starts its session first; here there is none.
    systemd.services.rime-memory.after = lib.mkForce [ ];
    # One that does nothing, one that works, one that saves.
    environment.systemPackages = [
      (pkgs.writeShellScriptBin "app" ''echo "$1" > /proc/self/oom_score_adj; exec sleep infinity'')
      # In use, with a helper that it started before
      (pkgs.writeShellScriptBin "front" ''echo 600 > /proc/self/oom_score_adj; sleep infinity & echo 200 > /proc/self/oom_score_adj; wait'')
      (pkgs.writeShellScriptBin "worker" ''echo "$1" > /proc/self/oom_score_adj; while :; do :; done'')
      (pkgs.writeShellScriptBin "saver" ''echo "$1" > /proc/self/oom_score_adj; exec systemd-inhibit --what=sleep sleep infinity'')
    ];
  };
  testScript = ''
    machine.wait_for_unit("rime-memory.service")
    machine.wait_for_unit("user@1000.service")
    assert "[madvise]" in machine.succeed("cat /sys/kernel/mm/transparent_hugepage/enabled")
    print(machine.succeed("cat /sys/kernel/mm/lru_gen/enabled 2>&1 || true; cat /proc/sys/vm/swappiness"))

    def start(name, command):
        machine.succeed(f"systemd-run --machine=alice@ --user --unit={name} {command}")
        return machine.wait_until_succeeds(f"systemctl --machine=alice@ --user show -P MainPID {name} | grep -v '^0$'").strip()

    front, old, older, worker, saver = (
        start(name, f"/run/current-system/sw/bin/{command}")
        for name, command in (("front", "front"), ("old", "app 400"), ("older", "app 450"), ("busy", "worker 500"), ("saver", "saver 550"))
    )
    listed = "".join(f"{pid} org.example.{name}\n" for pid, name in ((front, "Front"), (old, "Old"), (older, "Older"), (worker, "Busy"), (saver, "Saver")))
    machine.succeed(f"install -d -o alice /run/user/1000/rime-mobile && echo '{listed}' > /run/user/1000/rime-mobile/last-used")

    machine.wait_until_succeeds("systemd-inhibit --list --no-pager | grep 'sleep infinity'", timeout=60)
    machine.succeed("systemd-run --unit=hog -p MemoryHigh=16M -p MemorySwapMax=0 tail /dev/zero")
    machine.wait_until_fails(f"kill -0 {older}", timeout=120)
    machine.wait_until_fails(f"kill -0 {old}", timeout=120)
    machine.succeed("systemctl stop hog")
    machine.sleep(8)
    print(machine.succeed("journalctl -u rime-memory --no-pager; free -m"))
    machine.succeed(f"pgrep -P {front} sleep")
    machine.succeed(f"kill -0 {front} && kill -0 {worker} && kill -0 {saver}")
    told = machine.succeed("cat /run/user/1000/rime-mobile/closed-for-memory").split("\n")[:-1]
    assert told == ["org.example.Older idle", "org.example.Old idle"], told
    assert "alice" == machine.succeed("stat -c %U /run/user/1000/rime-mobile/closed-for-memory").strip()
  '';
}
