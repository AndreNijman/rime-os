# gnome-first-login (nix/desktops/default.nix, gnomeSession): a GNOME login reaches a running session even when the
# user's systemd manager joins the user bus after the session's first call to it.
#
# The defect (CI, 2026-12-15; desktop-lock-gnome job 152745345896, desktops-screen-reader-gnome job 152891359850):
# gnome-session 50.1's init worker asks org.freedesktop.systemd1 on the session bus to StartUnit
# gnome-session@gnome.target, without auto-start, and g_error()s (SIGABRT) when nobody owns the name. On a first login
# the session's own connection activates the user's dbus-broker, which serves it at once; the user manager attaches
# to the bus only once it has processed dbus.service's start. When the manager was late, the session aborted and
# rime-greet came back. The fix: GNOME's entry execs rime-session-gnome, which waits (gdbus wait, up to 30 s) for the
# manager on the bus, then execs gnome-session.
#
# The race is made certain here, not waited for: a runtime drop-in gives the user's bus unit an ExecStartPost of
# 20 s, so the broker answers as soon as it is ready while the manager, which joins the bus only once the unit is
# active, joins 20 s later. Then, in one VM, through rime-greet with the typed password:
#   control   GNOME's entry with the bare `Exec=gnome-session` (/etc/rime/wayland-sessions replaced at runtime): the
#             login must bounce, with gnome-session's SIGABRT in the journal and no gnome-shell. This is what proves
#             the delay reproduces the defect on this run; without it, the next step would prove nothing.
#   login     the shipped entry (rime-session-gnome): gnome-shell runs as the user, gnome-session did not abort again,
#             the wrapper did not fall back, and the user manager did join the bus 15 s or more after the session
#             opened (the delay was in effect for this login too).
#   bound     the wrapper on a private bus where the manager never appears (dbus-run-session): it gives up after its
#             30 s, says so, and execs gnome-session anyway (`--help`, which prints gnome-session's usage). Measured:
#             at least 29 s and under 45 s.
#
# Mutant (passthru.mutants.bare-exec, built by hand; must FAIL): the login step also runs the bare Exec, i.e. the
# product without rime-session-gnome: the login bounces and gnome-shell never runs.
{ pkgs, self }:

let
  inherit (pkgs) lib;

  mkTest = { name, bareExecAtLogin }: pkgs.testers.runNixOSTest {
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

      BARE_AT_LOGIN = ${if bareExecAtLogin then "True" else "False"}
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

      def use_bare_exec():
          # The shipped list is a symlink into the store; a directory copy with GNOME's Exec put back takes its place.
          machine.succeed(
              f"cp -rL {SESS_DIR} /tmp/sessions && rm {SESS_DIR} && mv /tmp/sessions {SESS_DIR} && chmod u+w {SESS} "
              f"&& sed -i 's|^Exec=.*|Exec={GNOME_SESSION}|' {SESS} && grep -qx 'Exec={GNOME_SESSION}' {SESS}")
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
          # The first journal line matching pattern, as seconds since boot.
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
          use_bare_exec()
          type_login()
          machine.wait_until_succeeds(f"journalctl -b --no-pager -o cat | grep -E {shlex.quote(ABORT)}", timeout=120)
          machine.wait_until_succeeds("journalctl -b -t greetd --no-pager -o cat | grep -q 'session closed for user rime'", timeout=60)
          machine.fail("pgrep -u rime gnome-shell")
          machine.screenshot("control-bounced")
          assert aborts() == 1, aborts()
          # The next login must start a new user manager, and with it a new user bus, for the delay to apply again.
          machine.wait_until_fails("systemctl is-active user@1000.service", timeout=120)

      with subtest("the shipped entry logs in, through rime-session-gnome"):
          if BARE_AT_LOGIN:
              machine.succeed("systemctl restart greetd.service")
          else:
              use_shipped()
          type_login()
          machine.wait_until_succeeds("pgrep -u rime gnome-shell", timeout=300)
          machine.screenshot("gnome-session")
          opened = monotonic("session opened for user rime", "-t greetd")
          joined = monotonic("Started D-Bus User Message Bus", "_UID=1000")
          print(f"session opened at {opened:.1f} s, user manager on the bus at {joined:.1f} s")
          assert joined - opened >= 15, f"the manager joined {joined - opened:.1f} s after the session opened: the delay did not apply"
          assert aborts() == 1, f"gnome-session aborted again ({aborts()} aborts in this boot)"
          ulog = machine.succeed("journalctl -b _UID=1000 --no-pager -o cat")
          assert "starting GNOME anyway" not in ulog, "rime-session-gnome gave up waiting although the manager came"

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
    '';
  };
in
mkTest { name = "rime-gnome-first-login"; bareExecAtLogin = false; } // {
  mutants.bare-exec = mkTest { name = "rime-gnome-first-login-mutant-bare-exec"; bareExecAtLogin = true; };
}
