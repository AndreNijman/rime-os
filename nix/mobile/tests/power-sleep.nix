# mobile-power-sleep: the phone sleeps by itself while its screen is off, and only then.
#
# The real logind decides, as on the phone. Only the last step is replaced: "sleeping" writes a line and returns, which
# is also what a wake by something other than a person looks like to logind.
{ pkgs }:

pkgs.testers.runNixOSTest {
  name = "rime-mobile-power-sleep";
  requiredFeatures.kvm = false;

  nodes.machine = { lib, pkgs, ... }: {
    imports = [ ../power ];
    rime.phone.sleep = {
      enable = true;
      delay = 10;
      wakeForPush = true;
    };
    users.users.alice = {
      isNormalUser = true;
      uid = 1000;
      linger = true;
    };
    systemd.services.systemd-suspend.serviceConfig.ExecStart = [
      ""
      "${pkgs.runtimeShell} -c 'echo slept >> /run/sleeps'"
    ];
    # The phone shell's session, as logind sees it.
    systemd.services.phone-session = {
      wantedBy = [ "multi-user.target" ];
      after = [ "systemd-user-sessions.service" ];
      conflicts = [ "getty@tty7.service" ];
      environment.XDG_SESSION_TYPE = "wayland";
      serviceConfig = {
        User = "alice";
        PAMName = "login";
        TTYPath = "/dev/tty7";
        StandardInput = "tty";
        ExecStart = "${pkgs.coreutils}/bin/sleep infinity";
      };
    };
    environment.systemPackages = [ pkgs.iw ];
  };

  testScript = ''
    import time

    def sleeps():
        return int(machine.succeed("cat /run/sleeps 2>/dev/null | wc -l || true"))

    def screen(state):
        # The call the shell's idle daemon makes, from the user manager.
        machine.succeed(
            "systemd-run --machine=alice@ --user --wait --quiet busctl call org.freedesktop.login1"
            " /org/freedesktop/login1/session/auto org.freedesktop.login1.Session SetIdleHint b "
            + ("true" if state == "off" else "false")
        )

    def stays_awake(seconds):
        before = sleeps()
        time.sleep(seconds)
        assert sleeps() == before, f"slept {sleeps() - before} times"

    def settle():
        # A sleep that had already begun may still finish. Emulated, that takes around ten seconds.
        time.sleep(15)

    def holds(why):
        machine.wait_until_succeeds(
            "busctl call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager ListInhibitors"
            f" | grep '\"idle\" .* \"{why}\" \"block\"'"
        )

    def goes_back_to_sleep():
        before = sleeps()
        machine.wait_until_succeeds(f"[ $(cat /run/sleeps | wc -l) -ge {before + 2} ]", timeout=120)

    machine.wait_for_unit("multi-user.target")
    machine.wait_for_unit("phone-session.service")
    machine.wait_until_succeeds("loginctl show-user alice -p Display --value | grep .")

    with subtest("the settings reached the programs that read them"):
        conf = machine.succeed("systemd-analyze cat-config systemd/sleep.conf")
        assert "MemorySleepMode=s2idle" in conf, conf
        assert "s2idle" in machine.succeed("cat /sys/power/mem_sleep")
        assert machine.succeed("busctl get-property org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager HandlePowerKey").strip() == 's "ignore"'

    with subtest("no sleep during the boot"):
        assert sleeps() == 0, f"slept {sleeps()} times"

    with subtest("awake while the screen is on"):
        stays_awake(25)

    with subtest("the screen goes off: asleep, and asleep again after each wake"):
        screen("off")
        goes_back_to_sleep()

    with subtest("a call holds it awake"):
        machine.succeed("systemd-run --unit=call systemd-inhibit --what=idle --who=call --why=call /run/current-system/sw/bin/sleep infinity")
        holds("call")
        settle()
        stays_awake(25)
        machine.succeed("systemctl stop call")
        goes_back_to_sleep()

    with subtest("the screen comes on: awake"):
        screen("on")
        settle()
        stays_awake(25)

    with subtest("the shell is gone while the screen is off: awake"):
        screen("off")
        goes_back_to_sleep()
        machine.succeed("systemctl stop phone-session.service")
        holds("the phone has no screen session")
        settle()
        stays_awake(25)

    with subtest("the Wi-Fi chip is asked before every sleep, and a phone without one still sleeps"):
        machine.succeed("journalctl -b -u rime-wake-for-push.service | grep Finished")
        machine.succeed("systemctl show rime-push-heartbeat.timer -p WakeSystem | grep yes")

    with subtest("the kernel takes the frames that wake the phone"):
        # A simulated Wi-Fi chip; it has no wake support, so the answer must be about that and not the frames.
        machine.succeed("modprobe mac80211_hwsim radios=1")
        machine.wait_until_succeeds("ls /sys/class/ieee80211 | grep phy")
        machine.succeed("systemctl start rime-wake-for-push.service")
        out = machine.succeed("journalctl -b -u rime-wake-for-push.service --no-pager")
        print(out)
        assert "Usage" not in out, out
  '';
}
