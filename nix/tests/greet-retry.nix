# The session picked at the login screen survives a refused password (files/desktop/rime-greet/GreetContext.qml).
#
#   greet-retry  Rime's desktop, logged in through rime-greet with the keyboard, the way a person does it:
#                  1. the username; Alt+Right in the password field until the picker is on Rime Floating (labwc),
#                     which is not the default (Rime Tiling);
#                  2. a WRONG password: PAM refuses it (greetd's journal: pam_authenticate ... AUTH_ERR);
#                  3. the right password: Rime Floating starts (labwc runs as the user, Hyprland does not) and the
#                     greeter remembers rime-labwc;
#                  4. greetd's answer to the cancel of the refused attempt (Quickshell cancels after auth_error, and
#                     the PAM worker it is sent to has already ended: "unable to send message") is logged by the
#                     greeter as that, not shown in place of the refusal as "Auth unavailable".
#                What the person sees is read the way a screen reader reads it: the status line's accessible name
#                (GreetSurface.qml, role AlertMessage) over the greeter's own accessibility bus, with
#                tests/atspi-walk.py. After the refusal it holds the refusal, and nothing says "Auth unavailable".
#                An error that arrives DURING an attempt is still shown. A second greetd client (the test's) leaves
#                a session in configuration and the test kills that session's worker. The greeter's next attempt
#                meets it: Quickshell cancels it ("a session is already being configured") and greetd answers the
#                cancel with an error that is not an auth_error ("unable to send message"), while the attempt is
#                in flight. The status line then says "Auth unavailable", and the right password still logs in.
#
# Mutants (passthru.mutants; each must FAIL):
#   picker-reset   a refused password puts the picker back on the remembered or default session
#   cancel-shown   the cancel's answer shown as an error again (the greeter before this check)
#   all-dropped    every greetd error dropped (`if (true)`): an attempt that breaks shows nothing
#   logged-shown   the cancel's answer logged, and then shown anyway
{ pkgs, self }:

let
  inherit (pkgs) lib;

  greetMutant = name: from: to: { lib, ... }: {
    nixpkgs.overlays = lib.mkAfter [
      (_: prev: {
        rime = prev.rime // {
          rime-ridge-files = prev.runCommand "rime-ridge-files-${name}" { } ''
            cp -r ${prev.rime.rime-ridge-files} $out; chmod -R u+w $out
            substituteInPlace $out/share/rime-greet/GreetContext.qml --replace-fail ${lib.escapeShellArg from} ${lib.escapeShellArg to}
          '';
        };
      })
    ];
  };

  mutantModules = {
    picker-reset = greetMutant "picker-reset"
      "        ctx.failed()\n"
      "        ctx.failed()\n        ctx._userPicked = false\n        ctx._selectWanted()\n";
    cancel-shown = greetMutant "cancel-shown"
      "if (!ctx.checking && Greetd.state === GreetdState.Inactive) {"
      "if (false) {";
    all-dropped = greetMutant "all-dropped"
      "if (!ctx.checking && Greetd.state === GreetdState.Inactive) {"
      "if (true) {";
    logged-shown = greetMutant "logged-shown"
      "refused attempt: \" + message)\n                return\n"
      "refused attempt: \" + message)\n";
  };

  # tests/atspi-walk.py with what it needs (Gio through PyGObject), run as the greeter's user against the greeter's
  # own accessibility bus.
  walk = pkgs.writeShellScript "atspi-walk" ''
    export GI_TYPELIB_PATH=${pkgs.glib.out}/lib/girepository-1.0:${pkgs.gobject-introspection}/lib/girepository-1.0
    exec ${pkgs.python3.withPackages (p: [ p.pygobject3 ])}/bin/python3 ${../../tests/atspi-walk.py} "$@"
  '';

  # A second greetd client: it starts a login for rime and keeps it in configuration while /run/rime-test-hold
  # exists, then cancels it. greetd's IPC: a native-endian u32 length, then JSON.
  holder = pkgs.writeScript "rime-test-greetd-holder" ''
    #!${pkgs.python3}/bin/python3
    import json, os, socket, struct, sys, time

    def send(s, obj):
        b = json.dumps(obj).encode()
        s.sendall(struct.pack("=I", len(b)) + b)

    def recv(s):
        n = struct.unpack("=I", s.recv(4, socket.MSG_WAITALL))[0]
        return json.loads(s.recv(n, socket.MSG_WAITALL))

    s = socket.socket(socket.AF_UNIX)
    s.connect(sys.argv[1])
    send(s, {"type": "create_session", "username": "rime"})
    print("holding:", json.dumps(recv(s)), flush=True)
    while os.path.exists("/run/rime-test-hold"):
        time.sleep(0.5)
    send(s, {"type": "cancel_session"})
    print("cancelled:", json.dumps(recv(s)), flush=True)
  '';

  test = mutant: pkgs.testers.runNixOSTest {
    name = "rime-greet-retry" + lib.optionalString (mutant != null) "-mutant-${mutant}";
    node.pkgsReadOnly = false;

    nodes.machine = { lib, ... }: {
      imports = [ self.nixosModules.default ] ++ lib.optional (mutant != null) mutantModules.${mutant};
      rime.desktop.enable = true;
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
      # checks.desktop's VM graphics knobs (pixman for the greeter's sway and for labwc, Qt Quick in software).
      environment.sessionVariables = {
        WLR_RENDERER = "pixman";
        QT_QUICK_BACKEND = "software";
        # The greeter publishes its tree only when a reader is on; this test reads it without starting one.
        QT_LINUX_ACCESSIBILITY_ALWAYS_ON = "1";
      };
      systemd.services.rime-flathub-setup.enable = lib.mkForce false;
    };

    testScript = ''
      import json, shlex

      def greeter_env(name):
          """A variable from the running greeter's (quickshell's) environment."""
          procs = machine.succeed("ps -u greetd -o pid=,args=").splitlines()
          qs = [l.split()[0] for l in procs if "rime-greet/shell.qml" in l][0]
          env = machine.succeed(f"tr '\\0' '\\n' < /proc/{qs}/environ")
          return [l.split("=", 1)[1] for l in env.splitlines() if l.startswith(name + "=")][0]

      def status_line():
          """The greeter's status line as a screen reader gets it: the accessible name of every alert on the
          greeter's accessibility bus (GreetSurface.qml statusLine, Accessible.AlertMessage)."""
          bus = greeter_env("DBUS_SESSION_BUS_ADDRESS")
          a11y = machine.succeed(
              f"runuser -u greetd -- ${pkgs.glib.bin}/bin/gdbus call --address {shlex.quote(bus)} -d org.a11y.Bus -o /org/a11y/bus"
              " -m org.a11y.Bus.GetAddress"
          ).strip().removeprefix("('").removesuffix("',)")
          tree = json.loads(machine.succeed(f"runuser -u greetd -- env AT_SPI_BUS_ADDRESS={shlex.quote(a11y)} ${walk} --json"))
          nodes, todo = [], list(tree if isinstance(tree, list) else [tree])
          while todo:
              n = todo.pop()
              nodes.append(n)
              todo.extend(n.get("children", []))
          # Qt's bridge publishes Accessible.AlertMessage as the AT-SPI role "alert message" (measured).
          alerts = [n["name"] for n in nodes if n.get("role") == "alert message"]
          print("alerts:", alerts, "roles seen:", sorted({n.get("role") for n in nodes}))
          assert nodes, "the greeter published no accessibility tree"
          return alerts

      machine.wait_for_unit("multi-user.target")
      machine.wait_for_unit("greetd.service")
      machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=120)
      machine.sleep(8)

      # The picker's order is the greeter's: a sorted glob over the session directory, entries with a TryExec that
      # is not installed left out. Nothing is remembered yet, so it starts on the named default, Rime Tiling.
      ids = machine.succeed(
          "for f in /etc/rime/wayland-sessions/*.desktop; do t=$(sed -n 's/^TryExec=//p' $f | head -n1);"
          " if [ -n \"$t\" ] && ! command -v \"$t\" >/dev/null; then continue; fi; basename $f .desktop; done"
      ).split()
      print("the picker:", ids)
      machine.fail("test -e /var/lib/rime-greet/last-session")
      steps = (ids.index("rime-labwc") - ids.index("hyprland")) % len(ids)
      assert steps > 0, ids

      with subtest("the username, then the picker moved to Rime Floating, then a wrong password: refused"):
          machine.send_chars("rime\n")   # no last-user yet: focus starts on the username field
          machine.sleep(2)
          for _ in range(steps):
              machine.send_key("alt-right")
              machine.sleep(1)
          machine.screenshot("picked-floating")
          machine.send_chars("not-the-password\n")
          machine.wait_until_succeeds("journalctl -b --no-pager -u greetd | grep -E 'pam_authenticate.*AUTH_ERR|authentication failure'", timeout=60)
          machine.sleep(5)
          machine.screenshot("refused")
          machine.fail("pgrep -u rime")

      with subtest("the status line still says what refused the password, and nothing says Auth unavailable"):
          alerts = status_line()
          # greetd's auth_error for the refused password (greetd: "pam_authenticate: AUTH_ERR"), which the greeter
          # shows as it came, or "Wrong password" when it came empty. Not a Caps Lock or recovery notice, which also
          # use the line.
          assert [a for a in alerts if "AUTH_ERR" in a or a == "Wrong password"], \
              f"the status line does not hold the refusal: {alerts}"
          assert not [a for a in alerts if "Auth unavailable" in a], f"the refusal was replaced: {alerts}"

      with subtest("an error greetd sends during an attempt is shown, and the next attempt starts clean"):
          sock = greeter_env("GREETD_SOCK")
          machine.succeed(
              "touch /run/rime-test-hold",
              f"nohup ${holder} {shlex.quote(sock)} > /tmp/holder.log 2>&1 &",
          )
          machine.wait_until_succeeds("grep -q '^holding: ' /tmp/holder.log", timeout=60)
          print(machine.succeed("cat /tmp/holder.log"))
          # The newest greetd process is the worker greetd started for that session.
          worker = machine.succeed("pgrep -n -x greetd").strip()
          print(machine.succeed(f"ps -o pid=,ppid=,args= -p {worker}"))
          assert "--session-worker" in machine.succeed(f"ps -o args= -p {worker}"), worker
          machine.succeed(f"kill -9 {worker}")
          machine.send_chars("anything\n")
          for _ in range(30):
              alerts = status_line()
              if [a for a in alerts if a]:
                  break
              machine.sleep(1)
          machine.screenshot("refused-by-greetd")
          assert [a for a in alerts if a.startswith("Auth unavailable")], \
              f"greetd's error during an attempt is not on the status line: {alerts}"
          machine.succeed("rm -f /run/rime-test-hold")
          machine.wait_until_succeeds("grep -q '^cancelled: ' /tmp/holder.log", timeout=60)
          print(machine.succeed("cat /tmp/holder.log"))

      with subtest("the right password starts the session that was picked, and the greeter remembers it"):
          machine.send_chars("rime\n")
          machine.wait_until_succeeds("pgrep -u rime -x labwc", timeout=180)
          machine.sleep(5)
          print(machine.succeed("ps -u rime -o pid=,comm=,args= | cut -c1-160"))
          machine.fail("pgrep -u rime -f '^([^ ]*/)?\\.?Hyprland( |$)'")
          machine.succeed("test \"$(cat /var/lib/rime-greet/last-session)\" = rime-labwc")
          machine.screenshot("floating")

      with subtest("greetd's answer to the refused attempt's cancel is logged as that, not shown as an error"):
          journal = machine.succeed("journalctl -b --no-pager -o cat | grep -E 'unable to send message|Auth unavailable|refused attempt' || true")
          print(journal)
          assert "greetd answered the cancel of a refused attempt" in journal, journal
    '';
  };
in
{
  greet-retry = test null // { mutants = lib.genAttrs (builtins.attrNames mutantModules) test; };
}
