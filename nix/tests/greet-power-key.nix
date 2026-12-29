# The power key at the login screen opens the greeter's power menu; it never powers the machine off by itself
# (files/desktop/rime-greet/GreetContext.qml "The power key at the login screen", GreetSurface.qml "Power menu").
#
#   greet-power-key  Rime's desktop, its greeter on screen. The power key is the ACPI power button QEMU raises on
#                    `system_powerdown` (logind reads it from the "Power Button" input device, as on a laptop):
#                      1. pressed at the greeter: logind sees the press (its journal says so) and leaves it alone,
#                         because the greeter holds a handle-power-key block lock. The machine is still running 15 s
#                         later, and the greeter shows its power menu: a dialog "Power options" with Suspend, Restart,
#                         Shut Down and Cancel on its accessibility bus, Cancel focused;
#                      2. the lock is the greeter's, of handle-power-key alone (the lid switch and the suspend key stay
#                         logind's), and logind's own HandlePowerKey is untouched (poweroff);
#                      3. Escape closes the menu and nothing happens to the machine;
#                      4. a screen reader's press reaches the menu's buttons (Cancel, while it is open, closes it), and
#                         the closed menu's Shut Down, still on the bus, does nothing when pressed;
#                      5. pressed again, Up to Shut Down and Enter: the machine powers off;
#                      6. next boot, logged in to Rime Floating (labwc; the VM has no GPU for Hyprland): the greeter's
#                         lock went with the greeter, nothing in the session holds the key, and the same press powers
#                         the machine off, which is what it did in a session before this change;
#                      7. next boot, the greeter killed with SIGKILL: the lock's holder exits within 8 s (EOF on the
#                         pipe it reads, well inside the 15 s heartbeat timeout), so a crashed greeter cannot leave a
#                         dead power key;
#                      8. next boot: the lock stays with one holder across 25 s of nothing happening (the heartbeat
#                         keeps it); the greeter stopped (SIGSTOP), the holder's heartbeat times out and the lock is
#                         let go within 45 s; resumed (SIGCONT), the greeter takes it again; then every output disabled
#                         in sway, the greeter has no window to show the menu in, the lock is let go, and the press
#                         powers off;
#                      9. next boot, the greeter's VT switched away (chvt 2), as a fast user switch leaves the switch
#                         greeter: its session is inactive, logind ignores its lock, and the press powers off.
#
# Mutants (passthru.mutants; each must FAIL), edits to the shipped GreetContext.qml unless named:
#   no-inhibitor     the greeter takes an `idle` lock instead of handle-power-key: logind powers off at step 1
#   holder-outlives  the holder ignores its pipe (`sleep infinity`): the lock outlives the greeter (step 6 or 7)
#   no-heartbeat     the holder's read has no timeout: a stopped greeter keeps the lock (step 8)
#   no-beat          the greeter never writes its heartbeat: the lock is lost while the greeter is fine (step 1 or 8)
#   no-surface-gate  the lock ignores whether a window exists: it is held with every output gone (step 8)
#   hidden-unpressable  GreetSurface.qml: a closed menu's buttons are published as static text, so the screen
#                    reader's press never reaches Shut Down's handler. The bus still answers DoAction -> True
#                    (measured), and nothing happens either way: only the greeter's own log line tells (step 4)
# The menu's own rules (focus, the blind-typing guard, no wrap, a screen plugged in while it is open, power.js) are
# tests/greet-a11y-test.qml's, with their mutants in tests/mutate-greet-power.sh.
{ pkgs, self }:

let
  inherit (pkgs) lib;

  greetMutantIn = file: name: from: to: { lib, ... }: {
    nixpkgs.overlays = lib.mkAfter [
      (_: prev: {
        rime = prev.rime // {
          rime-ridge-files = prev.runCommand "rime-ridge-files-${name}" { } ''
            cp -r ${prev.rime.rime-ridge-files} $out; chmod -R u+w $out
            substituteInPlace $out/share/rime-greet/${file} --replace-fail ${lib.escapeShellArg from} ${lib.escapeShellArg to}
          '';
        };
      })
    ];
  };
  greetMutant = greetMutantIn "GreetContext.qml";

  # The holder as GreetContext.qml spells it, so a mutant that no longer applies fails to build instead of passing.
  holder = ''"bash", "-c", "echo held; while read -r -t " + (3 * ctx.powerKeyBeatMs / 1000) + " _; do :; done"]'';

  mutantModules = {
    no-inhibitor = greetMutant "no-inhibitor" ''"--what=handle-power-key"'' ''"--what=idle"'';
    holder-outlives = greetMutant "holder-outlives" holder ''"bash", "-c", "echo held; exec sleep infinity"]'';
    no-heartbeat = greetMutant "no-heartbeat" holder ''"bash", "-c", "echo held; while read -r _; do :; done"]'';
    no-beat = greetMutant "no-beat" ''onTriggered: powerKeyLock.write("\n")'' "onTriggered: {}";
    no-surface-gate = greetMutant "no-surface-gate"
      "Power.lockWanted(ctx.powerKeyMenu, ctx.powerSurfaces)" "ctx.powerKeyMenu";
    hidden-unpressable = greetMutantIn "GreetSurface.qml" "hidden-unpressable"
      "Accessible.role: Accessible.Button\n        Accessible.name: choice.label"
      "Accessible.role: choice.visible ? Accessible.Button : Accessible.StaticText\n        Accessible.name: choice.label";
  };

  # tests/atspi-walk.py with what it needs (Gio through PyGObject), run as the greeter's user against the greeter's
  # own accessibility bus.
  walk = pkgs.writeShellScript "atspi-walk" ''
    export GI_TYPELIB_PATH=${pkgs.glib.out}/lib/girepository-1.0:${pkgs.gobject-introspection}/lib/girepository-1.0
    exec ${pkgs.python3.withPackages (p: [ p.pygobject3 ])}/bin/python3 ${../../tests/atspi-walk.py} "$@"
  '';

  test = mutant: pkgs.testers.runNixOSTest {
    name = "rime-greet-power-key" + lib.optionalString (mutant != null) "-mutant-${mutant}";
    node.pkgsReadOnly = false;

    nodes.machine = { lib, pkgs, ... }: {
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
      # The power key has to reach logind the way it does on a shipped machine, and on nixpkgs' default kernel
      # (6.18.59) it does not: QEMU's power button is the ACPI fixed-feature one (LNXPWRBN), that kernel's `button`
      # driver never binds it, and `tiny_power_button` does, which sends SIGRTMIN+4 straight to PID 1 (poweroff)
      # past logind and everything that holds a lock with it (measured: no "Power Button" input device, and the VM
      # powered off with the greeter's lock held). The shipped kernel is 7.3 (nix/pkgs/kernel/kernel.pin) with
      # CONFIG_ACPI_BUTTON=y (nix/pkgs/kernel/config), which leaves tiny_power_button unbuildable (Kconfig: depends on
      # !ACPI_BUTTON). nixpkgs' 7.3 builds both drivers as modules, so tiny_power_button is kept out by name.
      boot.kernelPackages = pkgs.linuxPackages_7_3;
      boot.blacklistedKernelModules = [ "tiny_power_button" ];
    };

    testScript = ''
      import json, shlex, time

      def greeter_pid():
          # quickshell itself (".quickshell-wra" is its wrapper's comm), not the `sh -c "qs ...; swaymsg exit"` sway
          # starts it through.
          for line in machine.succeed("ps -u greetd -o pid=,comm=,args=").splitlines():
              pid, comm, args = (line.split(None, 2) + ["", ""])[:3]
              if comm.lstrip(".").startswith("quickshell") and "rime-greet/shell.qml" in args:
                  return pid
          return None

      def greeter_env(name):
          # A variable from the running greeter's (quickshell's) environment.
          qs = greeter_pid()
          assert qs, "no greeter running"
          env = machine.succeed(f"tr '\\0' '\\n' < /proc/{qs}/environ")
          return [l.split("=", 1)[1] for l in env.splitlines() if l.startswith(name + "=")][0]

      def walk_greeter(args):
          # tests/atspi-walk.py against the greeter's own accessibility bus, as the greeter's user.
          bus = greeter_env("DBUS_SESSION_BUS_ADDRESS")
          a11y = machine.succeed(
              f"runuser -u greetd -- ${pkgs.glib.bin}/bin/gdbus call --address {shlex.quote(bus)} -d org.a11y.Bus -o /org/a11y/bus"
              " -m org.a11y.Bus.GetAddress"
          ).strip().removeprefix("('").removesuffix("',)")
          return machine.execute(f"runuser -u greetd -- env AT_SPI_BUS_ADDRESS={shlex.quote(a11y)} ${walk} {args}")

      def a11y_nodes():
          # Every node the greeter publishes on its own accessibility bus, as a screen reader reads them.
          rc, out = walk_greeter("--json")
          assert rc == 0, out
          tree = json.loads(out)
          nodes, todo = [], list(tree if isinstance(tree, list) else [tree])
          while todo:
              n = todo.pop()
              nodes.append(n)
              todo.extend(n.get("children", []))
          assert nodes, "the greeter published no accessibility tree"
          return nodes

      def menu_on_bus():
          # The power menu's dialog and buttons a reader is shown: {name: node}, empty when it is closed. Qt keeps a
          # hidden item's node on the bus and drops its showing and visible states (measured), so those decide.
          want = {"Power options", "Suspend", "Restart", "Shut Down", "Cancel"}
          got = {n["name"]: n for n in a11y_nodes()
                 if n.get("name") in want and "showing" in n.get("states", []) and "visible" in n.get("states", [])}
          print("menu on the bus:", {k: (v.get("role"), v.get("states")) for k, v in got.items()})
          return got

      def wait_bus(pred, what, timeout=30):
          # menu_on_bus() until pred holds, or fail saying what was expected and what the bus last showed.
          deadline, menu = time.monotonic() + timeout, {}
          while time.monotonic() < deadline:
              menu = menu_on_bus()
              if pred(menu):
                  return menu
              machine.sleep(1)
          raise AssertionError(f"{what}: the bus shows {sorted(menu)}")

      def focused(menu, name):
          return name in menu and "focused" in menu[name]["states"]

      def greeter_log():
          return machine.succeed("journalctl -b --no-pager -t rime-greet -o cat")

      def wait_log(line, count=1, timeout=30):
          machine.wait_until_succeeds(
              f"test $(journalctl -b -t rime-greet -o cat | grep -cF {shlex.quote(line)}) -ge {count}", timeout=timeout)

      def lock_holder():
          # The pid holding the greeter's lock ("Rime login screen"), or None.
          for line in machine.succeed("systemd-inhibit --list --no-pager --no-legend").splitlines():
              if "Rime login screen" in line and "handle-power-key" in line:
                  f = line.split()
                  return f[f.index("greetd") + 1]
          return None

      def wait_no_lock(timeout):
          machine.wait_until_succeeds(
              "! systemd-inhibit --list --no-pager --no-legend | grep -F 'Rime login screen'", timeout=timeout)

      def power_key():
          # The ACPI power button, as a short press of a laptop's power key reaches logind.
          machine.send_monitor_command("system_powerdown")

      def still_running():
          proc = getattr(machine, "process", None)
          assert proc is None or proc.poll() is None, "the VM powered off"
          machine.succeed("true")

      def wait_greeter():
          # The key is logind's to hand out: it watches the ACPI power button's input device (see the blacklist).
          machine.wait_until_succeeds(
              "journalctl -b -u systemd-logind -o cat | grep -q 'Watching system buttons on .* (Power Button)'", timeout=60)
          machine.wait_for_unit("greetd.service")
          machine.wait_until_succeeds("ps -u greetd -o comm= | grep -q '^.quickshell'", timeout=120)
          # The lock is granted (the holder prints after systemd-inhibit has it) before any press counts...
          wait_log("rime-greet: power key held", timeout=60)
          # ...and its window is on screen (the greeter's own first-frame marker), so the key has somewhere to go.
          machine.wait_until_succeeds("test -e /run/user/$(id -u greetd)/rime-greet-drawn", timeout=60)
          machine.sleep(2)

      def greeter_session():
          # The greeter's logind session id.
          for sid in machine.succeed("loginctl list-sessions --no-legend | cut -d' ' -f1-3").split():
              if sid.isdigit() and machine.succeed(f"loginctl show-session {sid} -p Class --value").strip() == "greeter":
                  return sid
          raise AssertionError("no greeter session")

      def swaymsg(cmd):
          sock = machine.succeed("ls /run/user/$(id -u greetd)/sway-ipc.*.sock | head -1").strip()
          return machine.succeed(f"runuser -u greetd -- env SWAYSOCK={sock} ${pkgs.sway}/bin/swaymsg {cmd}")

      machine.start()
      machine.wait_for_unit("multi-user.target")
      wait_greeter()

      with subtest("a short press at the greeter opens the power menu, and the machine keeps running"):
          power_key()
          machine.sleep(15)
          still_running()
          machine.wait_until_succeeds("journalctl -b -u systemd-logind -o cat | grep -q 'Power key pressed'", timeout=30)
          wait_log("rime-greet: power menu opened")
          menu = wait_bus(lambda m: len(m) == 5, "the power menu is not on the accessibility bus")
          assert set(menu) == {"Power options", "Suspend", "Restart", "Shut Down", "Cancel"}, sorted(menu)
          assert menu["Power options"]["role"] == "dialog", menu["Power options"]
          for b in ("Suspend", "Restart", "Shut Down", "Cancel"):
              assert "button" in menu[b]["role"], (b, menu[b]["role"])
          assert focused(menu, "Cancel"), menu["Cancel"]
          assert not focused(menu, "Shut Down"), menu["Shut Down"]
          machine.screenshot("power-menu")

      with subtest("the lock is the greeter's, of the power key alone, and logind's own setting is unchanged"):
          inh = machine.succeed("systemd-inhibit --list --no-pager")
          print(inh)
          held = [l for l in inh.splitlines() if "handle-power-key" in l]
          assert len(held) == 1 and "greetd" in held[0] and "block" in held[0], held
          assert "Rime login screen" in inh, inh
          for other in ("handle-lid-switch", "handle-suspend-key", "handle-hibernate-key"):
              assert other not in held[0], held
          assert "\"poweroff\"" in machine.succeed(
              "busctl get-property org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager HandlePowerKey"
          )

      with subtest("Escape closes the menu, and nothing happens to the machine"):
          machine.send_key("esc")
          wait_log("rime-greet: power menu closed")
          wait_bus(lambda m: not m, "the power menu is still shown on the accessibility bus")
          machine.sleep(3)
          still_running()
          assert "power action" not in greeter_log(), greeter_log()

      with subtest("a screen reader's press: Cancel in the open menu closes it; the closed menu's Shut Down does nothing"):
          power_key()
          wait_log("rime-greet: power menu opened", count=2)
          wait_bus(lambda m: len(m) == 5, "the power menu did not open again")
          rc, out = walk_greeter("--do-action Cancel")
          print(out)
          assert rc == 0 and "DoAction Cancel[0] -> True" in out, f"the press on Cancel was not delivered (rc {rc}): {out}"
          wait_log("rime-greet: power menu closed", count=2)
          wait_bus(lambda m: not m, "Cancel pressed over AT-SPI left the menu shown")
          # Still published, hidden: the node a reader (or anything on that bus) can still press.
          assert any(n.get("name") == "Shut Down" for n in a11y_nodes()), "the closed menu's Shut Down is not on the bus"
          rc, out = walk_greeter("--do-action 'Shut Down'")
          print(rc, out)
          # Delivered, or "does nothing" below would pass for a press that never arrived: the bus took it, and the
          # greeter's own handler ran and refused it. The log line is the part that counts: with the hidden button
          # published as static text (mutant hidden-unpressable) the bus still answered True and the handler never ran.
          assert rc == 0 and "DoAction Shut Down[0] -> True" in out, f"the press on Shut Down was not delivered (rc {rc}): {out}"
          wait_log("rime-greet: power menu: 'Shut Down' pressed while the menu is closed, ignored")
          machine.sleep(5)
          still_running()
          assert "power action" not in greeter_log(), greeter_log()

      # The next boot logs in to Rime Floating (labwc) as rime: the greeter remembers both and puts the cursor in
      # the password field.
      machine.succeed(
          "printf rime > /var/lib/rime-greet/last-user",
          "printf rime-labwc > /var/lib/rime-greet/last-session",
          "chown greetd:greetd /var/lib/rime-greet/last-user /var/lib/rime-greet/last-session",
          "sync",
      )

      with subtest("pressed again, Shut Down chosen from the keyboard: the machine powers off"):
          power_key()
          wait_log("rime-greet: power menu opened", count=3)
          wait_bus(lambda m: focused(m, "Cancel"), "the menu did not open on Cancel")
          machine.sleep(1)   # past the menu's guard on Enter (GreetSurface powerGuardMs, 400 ms)
          machine.send_key("up")
          wait_bus(lambda m: focused(m, "Shut Down"), "Up from Cancel did not reach Shut Down")
          machine.send_key("ret")
          machine.wait_for_shutdown()

      machine.start()
      wait_greeter()

      with subtest("logged in to a session: the greeter's lock is gone, and the power key powers off as it did"):
          machine.send_chars("rime\n")
          machine.wait_until_succeeds("pgrep -u rime -x labwc", timeout=180)
          machine.wait_until_fails("ps -u greetd -o comm= | grep -q '^.quickshell'", timeout=60)
          machine.wait_until_succeeds(
              "! systemd-inhibit --list --no-pager --no-legend | grep -E 'handle-power-key|Rime login screen'", timeout=30)
          inh = machine.succeed("systemd-inhibit --list --no-pager")
          print(inh)
          assert "handle-power-key" not in inh, "something in the session holds the power key"
          assert "Rime login screen" not in inh, "the greeter's lock outlived the greeter"
          power_key()
          machine.wait_for_shutdown()

      machine.start()
      wait_greeter()

      with subtest("the greeter killed: its lock goes with it, at once"):
          pid = lock_holder()
          assert pid, machine.succeed("systemd-inhibit --list --no-pager")
          assert machine.succeed(f"ps -o comm= -p {pid}").strip() == "systemd-inhibit", pid
          # The greeter is the holder's parent (quickshell's Process starts systemd-inhibit itself).
          qs = machine.succeed(f"ps -o ppid= -p {pid}").strip()
          assert qs == greeter_pid(), (qs, greeter_pid())
          machine.succeed(f"kill -9 {qs}")
          # Within 8 s: the pipe's EOF, not the 15 s heartbeat timeout, is what ends it. Gone, or a zombie waiting for
          # whoever inherited it: either way it has exited and closed logind's fd.
          machine.wait_until_succeeds(f"test ! -e /proc/{pid} || grep -q '^State:.*Z' /proc/{pid}/status", timeout=8)
          machine.wait_until_succeeds(
              f"! systemd-inhibit --list --no-pager --no-legend | grep -E ' greetd +{pid} '", timeout=8)
          machine.shutdown()

      machine.start()
      wait_greeter()

      with subtest("the heartbeat keeps the lock while the greeter is idle"):
          first = lock_holder()
          assert first, "no lock held"
          machine.sleep(25)   # longer than the holder's 15 s timeout
          assert lock_holder() == first, (first, lock_holder(), greeter_log()[-2000:])

      with subtest("the greeter stopped: its heartbeat stops and the lock is let go; resumed, it takes the lock again"):
          qs = greeter_pid()
          machine.succeed(f"kill -STOP {qs}")
          t0 = time.monotonic()
          wait_no_lock(45)
          print(f"lock let go {time.monotonic() - t0:.1f} s after the greeter stopped")
          machine.succeed(f"kill -CONT {qs}")
          wait_log("rime-greet: power key held", count=2, timeout=60)
          again = lock_holder()
          assert again and again != first, (first, again)

      with subtest("every output gone: no window for the key, so the lock is let go, and the press powers off"):
          print(swaymsg("-t get_outputs"))
          swaymsg("output '*' disable")
          wait_no_lock(30)
          wait_log("rime-greet: power key: no screen to show the menu on")
          # Not re-enabled here: under this VM's virtio-gpu, sway's `output * enable` after a disable fails
          # ("Backend commit failed", measured), so no output comes back. Taking the lock when a screen appears is
          # the path every boot takes (no screen, then the first one), and retaking it the step above.
          power_key()
          machine.wait_for_shutdown()

      machine.start()
      wait_greeter()

      with subtest("the greeter's VT switched away: its lock no longer holds the key, and the press powers off"):
          sid = greeter_session()
          machine.succeed("chvt 2")
          machine.wait_until_succeeds(f"test \"$(loginctl show-session {sid} -p Active --value)\" = no", timeout=30)
          # The lock is still held; logind ignores it because its session is not the active one.
          assert lock_holder(), machine.succeed("systemd-inhibit --list --no-pager")
          power_key()
          machine.wait_for_shutdown()
    '';
  };
in
{
  greet-power-key = test null // { mutants = lib.genAttrs (builtins.attrNames mutantModules) test; };
}
