# gnome-first-login (nix/desktops/default.nix, gnomeSession): a GNOME login reaches a running session even when the
# user's systemd manager joins the user bus after the session's first call to it.
#
# The defect (CI, 2026-12-15; desktop-lock-gnome job 152745345896, desktops-screen-reader-gnome job 152891359850):
# gnome-session 50.1's init worker asks org.freedesktop.systemd1 on the session bus to StartUnit
# gnome-session@gnome.target, without auto-start, and g_error()s (SIGABRT) when nobody owns the name. On a first login
# the session's own connection activates the user's dbus-broker, which serves it at once; the user manager attaches
# to the bus only once it has processed dbus.service's start. When the manager was late, the session aborted and
# rime-greet came back. The fix: GNOME's entry execs rime-session-gnome, which waits (gdbus wait, up to 30 s) for the
# manager on the bus, then execs gnome-session; when the wait runs out it says so in the journal (tag
# rime-session-gnome), because greetd sends the session's stderr to the VT.
#
# The race is made certain here, not waited for: a runtime drop-in gives the user's bus unit an ExecStartPost of
# 20 s, so the broker answers as soon as it is ready while the manager, which joins the bus only once the unit is
# active, joins 20 s later. Then, in one VM, through rime-greet with the typed password:
#   control   GNOME's entry with the bare `Exec=gnome-session` (/etc/rime/wayland-sessions replaced at runtime): the
#             login must bounce, with gnome-session's SIGABRT in the journal and no gnome-shell. This is what proves
#             the delay reproduces the defect on this run; without it, the next step would prove nothing.
#   login     the shipped entry (rime-session-gnome): gnome-shell runs as the user and gnome-session did not abort
#             again; the user manager joined the bus 15 s or more after the session opened (the delay was in effect
#             for this login too), GNOME Shell started within 8 s of the manager joining and less than 29 s after the
#             session opened (so the wrapper went on when the name came, not when its 30 s ran out), and nothing was
#             logged under rime-session-gnome. A wrapper that fell back would be green on gnome-shell alone: GNOME
#             starts either way once the manager has joined, 20 s in.
#   bound     the wrapper on a private bus where the manager never appears (dbus-run-session): it gives up after its
#             30 s, says so on stderr and in the journal, and execs gnome-session anyway (`--help`, which prints
#             gnome-session's usage). Measured: at least 29 s and under 45 s.
#
# Mutants (passthru.mutants, built by hand; each must FAIL):
#   bare-exec    the login step also runs the bare Exec, i.e. the product without rime-session-gnome: the login
#                bounces and gnome-shell never runs.
#   always-wait  the login step runs the shipped wrapper with the name it waits for changed to one nobody owns, so it
#                always waits its full 30 s: GNOME still starts (the manager joined at 20 s) but late, and the
#                fallback is logged.
{ pkgs, self }:

let
  inherit (pkgs) lib;

  # atLogin: what GNOME's entry execs for the login step. "shipped" is the product; the others are the mutants.
  mkTest = { name, atLogin }: pkgs.testers.runNixOSTest {
    inherit name;
    node.pkgsReadOnly = false;

    nodes.machine = { lib, pkgs, config, ... }: {
      imports = [ self.nixosModules.default ];

      rime.services.enable = true;
      rime.desktop.enable = true;
      rime.desktops.gnome.enable = true;

      users.users.rime = {
        isNormalUser = true;
        uid = 1000;
        initialPassword = "rime";
        extraGroups = [ "wheel" "video" "audio" "networkmanager" ];
      };

      virtualisation = {
        memorySize = 4096;
        cores = 4;
        qemu.options = [ "-vga none" "-device virtio-gpu-pci,xres=1280,yres=800" ];
      };
      environment.sessionVariables = {
        WLR_RENDERER = "pixman";
        QT_QUICK_BACKEND = "software";
      };
      systemd.services.rime-flathub-setup.enable = lib.mkForce false;
      systemd.timers.rime-update-check.enable = lib.mkForce false;
      systemd.tmpfiles.rules = [ "f+ /var/lib/rime-greet/last-session 0644 greetd greetd - gnome" ];
      environment.systemPackages = [ pkgs.dbus ];
      environment.etc."rime-test/user-bus-unit".text =
        if config.services.dbus.implementation == "broker" then "dbus-broker.service" else "dbus.service";
    };

    testScript = ''
      import re
      import shlex

      AT_LOGIN = "${atLogin}"
      SESS_DIR = "/etc/rime/wayland-sessions"
      SESS = f"{SESS_DIR}/gnome.desktop"
      ABORT = r"Process [0-9]+ \(\.gnome-session-\) of user 1000 terminated abnormally with signal 6"

      # gnome-shell runs as its Nix wrapper, so its comm is ".gnome-shell-wr": pgrep matches it as a substring of
      # comm (never -x, never -f).
      def user(cmd):
          env = "export XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus; "
          return "su - rime -c " + shlex.quote(env + cmd)

      def aborts():
          return len(re.findall(ABORT, machine.succeed("journalctl -b --no-pager -o cat")))

      def use_exec(cmd):
          # The shipped list is a symlink into the store; a directory copy with GNOME's Exec replaced takes its place.
          machine.succeed(
              f"rm -rf /tmp/sessions && cp -rL {SESS_DIR} /tmp/sessions && chmod -R u+w /tmp/sessions "
              f"&& rm {SESS_DIR} && mv /tmp/sessions {SESS_DIR} "
              f"&& sed -i 's|^Exec=.*|Exec={cmd}|' {SESS} && grep -qx 'Exec={cmd}' {SESS}")
          machine.succeed("systemctl restart greetd.service")

      def use_shipped():
          machine.succeed(f"rm -r {SESS_DIR} && ln -s {SHIPPED} {SESS_DIR} && grep -qx 'Exec={WRAPPER}' {SESS}")
          machine.succeed("systemctl restart greetd.service")

      def type_login():
          machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=120)
          machine.sleep(8)
          machine.send_chars("rime\n")
          machine.sleep(2)
          machine.send_chars("rime\n")

      def monotonic(pattern, unit_args=""):
          # The LAST journal line matching pattern in this boot, as seconds since boot: the latest login's.
          out = machine.succeed(f"journalctl -b --no-pager -o short-monotonic {unit_args} | grep -E {shlex.quote(pattern)} | tail -n 1")
          m = re.match(r"\[\s*([0-9.]+)\]", out.strip())
          assert m, f"no journal line matches {pattern!r}"
          return float(m.group(1))

      machine.wait_for_unit("greetd.service")
      SHIPPED = machine.succeed(f"readlink {SESS_DIR}").strip()
      WRAPPER = machine.succeed(f"sed -n 's/^Exec=//p' {SESS}").strip()
      GNOME_SESSION = machine.succeed(f"sed -n 's/^TryExec=//p' {SESS}").strip()
      assert WRAPPER.endswith("-rime-session-gnome"), f"GNOME's entry does not exec rime-session-gnome: {WRAPPER}"
      assert GNOME_SESSION.endswith("/bin/gnome-session"), GNOME_SESSION
      BUS_UNIT = machine.succeed("cat /etc/rime-test/user-bus-unit").strip()

      with subtest("the user's bus is served at once, the user's manager joins it 20 s later"):
          machine.succeed(
              f"mkdir -p /run/systemd/user/{BUS_UNIT}.d && printf '[Service]\\nExecStartPost=/run/current-system/sw/bin/sleep 20\\n' "
              f"> /run/systemd/user/{BUS_UNIT}.d/rime-test-late-manager.conf")

      with subtest("control: the bare gnome-session aborts and the login bounces"):
          use_exec(GNOME_SESSION)
          type_login()
          machine.wait_until_succeeds(f"journalctl -b --no-pager -o cat | grep -E {shlex.quote(ABORT)}", timeout=120)
          machine.wait_until_succeeds("journalctl -b -t greetd --no-pager -o cat | grep -q 'session closed for user rime'", timeout=60)
          machine.fail("pgrep -u rime gnome-shell")
          machine.screenshot("control-bounced")
          assert aborts() == 1, aborts()
          # The next login must start a new user manager, and with it a new user bus, for the delay to apply again.
          machine.wait_until_fails("systemctl is-active user@1000.service", timeout=120)

      with subtest("the shipped entry logs in, through rime-session-gnome"):
          if AT_LOGIN == "shipped":
              use_shipped()
          elif AT_LOGIN == "bare-exec":
              machine.succeed("systemctl restart greetd.service")
          else:
              # always-wait: the shipped wrapper, waiting for a name nobody ever owns.
              machine.succeed(
                  f"mkdir -p /var/lib/rime-test && sed 's/org[.]freedesktop[.]systemd1/org.rimeos.Test.NeverOwned/' {WRAPPER} "
                  "> /var/lib/rime-test/rime-session-gnome && chmod 755 /var/lib/rime-test /var/lib/rime-test/rime-session-gnome "
                  "&& grep -q org.rimeos.Test.NeverOwned /var/lib/rime-test/rime-session-gnome")
              use_shipped()
              use_exec("/var/lib/rime-test/rime-session-gnome")
          type_login()
          machine.wait_until_succeeds("pgrep -u rime gnome-shell", timeout=300)
          machine.screenshot("gnome-session")
          opened = monotonic("session opened for user rime", "-t greetd")
          joined = monotonic("Started D-Bus User Message Bus", "_UID=1000")
          # gnome-shell exists before it logs this; wait for the line rather than race it.
          machine.wait_until_succeeds("journalctl -b -q _UID=1000 --no-pager -o cat | grep -q 'Running GNOME Shell'", timeout=60)
          started = monotonic("Running GNOME Shell", "_UID=1000")
          print(f"session opened at {opened:.1f} s, user manager on the bus at {joined:.1f} s, GNOME Shell at {started:.1f} s")
          assert joined - opened >= 15, f"the manager joined {joined - opened:.1f} s after the session opened: the delay did not apply"
          assert aborts() == 1, f"gnome-session aborted again ({aborts()} aborts in this boot)"
          # -q: without it journalctl prints "-- No entries --" when nothing matches.
          fallback = machine.succeed("journalctl -b -q -t rime-session-gnome --no-pager -o cat").strip()
          # All three are checked before any fails, so a run that breaks one reports every one it breaks.
          wrong = []
          if not 0 <= started - joined < 8:
              wrong.append(f"GNOME Shell started {started - joined:.1f} s after the manager joined the bus, not as it joined")
          if not started - opened < 29:
              wrong.append(f"GNOME Shell started {started - opened:.1f} s after the session opened: the wrapper's 30 s ran out")
          if fallback:
              wrong.append(f"rime-session-gnome fell back although the manager came: {fallback}")
          assert not wrong, "; ".join(wrong)

      with subtest("the wrapper's bound: no manager ever, it still starts GNOME after 30 s"):
          out = machine.succeed(user(
              f"s=$(date +%s%N); dbus-run-session -- {WRAPPER} --help > /tmp/wrapper.out 2>&1; rc=$?; e=$(date +%s%N); "
              "echo rc=$rc elapsed_ms=$(( (e - s) / 1000000 )); cat /tmp/wrapper.out"))
          print(out)
          m = re.search(r"rc=([0-9]+) elapsed_ms=([0-9]+)", out)
          assert m, out
          rc, elapsed = int(m.group(1)), int(m.group(2)) / 1000
          assert 29 <= elapsed < 45, f"the wrapper waited {elapsed:.1f} s, not its 30 s bound"
          assert "is not on the session bus after 30 s; starting GNOME anyway" in out, out
          assert rc == 0 and "gnome-session" in out.split("starting GNOME anyway", 1)[1], f"gnome-session did not run (rc {rc})"
          # And in the journal, where a machine that hits the fallback leaves its only trace.
          machine.wait_until_succeeds("journalctl -b -t rime-session-gnome -p warning --no-pager -o cat "
                                      "| grep -q 'is not on the session bus after 30 s; starting GNOME anyway'", timeout=10)
    '';
  };
in
mkTest { name = "rime-gnome-first-login"; atLogin = "shipped"; } // {
  mutants = {
    bare-exec = mkTest { name = "rime-gnome-first-login-mutant-bare-exec"; atLogin = "bare-exec"; };
    always-wait = mkTest { name = "rime-gnome-first-login-mutant-always-wait"; atLogin = "always-wait"; };
  };
}
