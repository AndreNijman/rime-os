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
#                      4. pressed again, Up to Shut Down and Enter: the machine powers off;
#                      5. next boot, logged in to Rime Floating (labwc; the VM has no GPU for Hyprland): the greeter's
#                         lock went with the greeter, nothing in the session holds the key, and the same press powers
#                         the machine off, which is what it did in a session before this change;
#                      6. next boot, the greeter killed with SIGKILL: the lock's holder goes with it (the pipe it reads
#                         is closed by the kernel), so a crashed greeter cannot leave a dead power key;
#                      7. next boot, the greeter's VT switched away (chvt 2), as a fast user switch leaves the switch
#                         greeter: its session is inactive, logind ignores its lock, and the press powers off.
#
# Mutants (passthru.mutants; each must FAIL):
#   no-inhibitor   the greeter takes an `idle` lock instead of handle-power-key: logind powers off at step 1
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
    no-inhibitor = greetMutant "no-inhibitor" ''"--what=handle-power-key"'' ''"--what=idle"'';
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
      # powered off with the greeter's lock held). The shipped kernel is 7.2 (kernel/kernel.pin) with
      # CONFIG_ACPI_BUTTON=y (nix/pkgs/kernel/config), which leaves tiny_power_button unbuildable (Kconfig: depends on
      # !ACPI_BUTTON). nixpkgs' 7.2 builds both drivers as modules, so tiny_power_button is kept out by name.
      boot.kernelPackages = pkgs.linuxPackages_7_2;
      boot.blacklistedKernelModules = [ "tiny_power_button" ];
    };

    testScript = ''
      import json, shlex

      def greeter_env(name):
          """A variable from the running greeter's (quickshell's) environment."""
          procs = machine.succeed("ps -u greetd -o pid=,args=").splitlines()
          qs = [l.split()[0] for l in procs if "rime-greet/shell.qml" in l][0]
          env = machine.succeed(f"tr '\\0' '\\n' < /proc/{qs}/environ")
          return [l.split("=", 1)[1] for l in env.splitlines() if l.startswith(name + "=")][0]

      def a11y_nodes():
          """Every node the greeter publishes on its own accessibility bus, as a screen reader reads them."""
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
          assert nodes, "the greeter published no accessibility tree"
          return nodes

      def menu_on_bus():
          """The power menu's dialog and buttons a reader is shown: {name: node}, empty when it is closed. Qt keeps a
          hidden item's node on the bus and drops its showing and visible states (measured), so those decide."""
          nodes = a11y_nodes()
          want = {"Power options", "Suspend", "Restart", "Shut Down", "Cancel"}
          got = {n["name"]: n for n in nodes
                 if n.get("name") in want and "showing" in n.get("states", []) and "visible" in n.get("states", [])}
          print("menu on the bus:", {k: (v.get("role"), v.get("states")) for k, v in got.items()})
          return got

      def greeter_log():
          return machine.succeed("journalctl -b --no-pager -t rime-greet -o cat")

      def power_key():
          """The ACPI power button, as a short press of a laptop's power key reaches logind."""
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
          machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=120)
          # The lock is granted (the holder prints after systemd-inhibit has it) before any press counts.
          machine.wait_until_succeeds("journalctl -b -t rime-greet -o cat | grep -q 'rime-greet: power key held'", timeout=60)
          # ...and its window is on screen (the greeter's own first-frame marker), so the key has somewhere to go.
          machine.wait_until_succeeds("test -e /run/user/$(id -u greetd)/rime-greet-drawn", timeout=60)
          machine.sleep(2)

      def greeter_session():
          """The greeter's logind session id."""
          for sid in machine.succeed("loginctl list-sessions --no-legend | cut -d' ' -f1-3").split():
              if sid.isdigit() and machine.succeed(f"loginctl show-session {sid} -p Class --value").strip() == "greeter":
                  return sid
          raise AssertionError("no greeter session")

      machine.start()
      machine.wait_for_unit("multi-user.target")
      wait_greeter()

      with subtest("a short press at the greeter opens the power menu, and the machine keeps running"):
          power_key()
          machine.sleep(15)
          still_running()
          machine.wait_until_succeeds("journalctl -b -u systemd-logind -o cat | grep -q 'Power key pressed'", timeout=30)
          machine.wait_until_succeeds("journalctl -b -t rime-greet -o cat | grep -q 'rime-greet: power menu opened'", timeout=30)
          menu = menu_on_bus()
          assert set(menu) == {"Power options", "Suspend", "Restart", "Shut Down", "Cancel"}, sorted(menu)
          assert menu["Power options"]["role"] == "dialog", menu["Power options"]
          for b in ("Suspend", "Restart", "Shut Down", "Cancel"):
              assert "button" in menu[b]["role"], (b, menu[b]["role"])
          assert "focused" in menu["Cancel"]["states"], menu["Cancel"]
          assert "focused" not in menu["Shut Down"]["states"], menu["Shut Down"]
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
          machine.wait_until_succeeds("journalctl -b -t rime-greet -o cat | grep -q 'rime-greet: power menu closed'", timeout=30)
          assert not menu_on_bus(), "the power menu is still on the accessibility bus"
          machine.sleep(3)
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
          machine.wait_until_succeeds(
              "test $(journalctl -b -t rime-greet -o cat | grep -c 'rime-greet: power menu opened') = 2", timeout=30)
          machine.sleep(2)
          machine.send_key("up")
          machine.sleep(1)
          assert "focused" in menu_on_bus()["Shut Down"]["states"], "Up from Cancel did not reach Shut Down"
          machine.send_key("ret")
          machine.wait_for_shutdown()

      machine.start()
      wait_greeter()

      with subtest("logged in to a session: the greeter's lock is gone, and the power key powers off as it did"):
          machine.send_chars("rime\n")
          machine.wait_until_succeeds("pgrep -u rime -x labwc", timeout=180)
          machine.wait_until_fails("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=60)
          machine.sleep(5)
          inh = machine.succeed("systemd-inhibit --list --no-pager")
          print(inh)
          assert "handle-power-key" not in inh, "something in the session holds the power key"
          assert "Rime login screen" not in inh, "the greeter's lock outlived the greeter"
          power_key()
          machine.wait_for_shutdown()

      machine.start()
      wait_greeter()

      with subtest("the greeter killed: its lock goes with it"):
          inh = machine.succeed("systemd-inhibit --list --no-pager --no-legend")
          print(inh)
          holder = [l for l in inh.splitlines() if "handle-power-key" in l][0].split()
          # WHO is "Rime login screen" (three words): UID USER PID follow it.
          pid = holder[holder.index("greetd") + 1]
          assert machine.succeed(f"ps -o comm= -p {pid}").strip() == "systemd-inhibit", pid
          # The greeter is the holder's parent (quickshell's Process starts systemd-inhibit itself).
          qs = machine.succeed(f"ps -o ppid= -p {pid}").strip()
          print(machine.succeed(f"ps -o pid=,comm=,args= -p {qs}"))
          assert "rime-greet/shell.qml" in machine.succeed(f"tr '\\0' ' ' < /proc/{qs}/cmdline"), qs
          machine.succeed(f"kill -9 {qs}")
          # Gone, or a zombie waiting for whoever inherited it: either way it has exited and closed logind's fd.
          machine.wait_until_succeeds(f"test ! -e /proc/{pid} || grep -q '^State:.*Z' /proc/{pid}/status", timeout=30)
          machine.wait_until_succeeds(
              f"! systemd-inhibit --list --no-pager --no-legend | grep -E ' greetd +{pid} '", timeout=30)
          print(machine.succeed("systemd-inhibit --list --no-pager; journalctl -b -t rime-greet -o cat | tail -5"))
          machine.shutdown()

      machine.start()
      wait_greeter()

      with subtest("the greeter's VT switched away: its lock no longer holds the key, and the press powers off"):
          sid = greeter_session()
          machine.succeed("chvt 2")
          machine.wait_until_succeeds(f"test \"$(loginctl show-session {sid} -p Active --value)\" = no", timeout=30)
          # The lock is still held; logind ignores it because its session is not the active one.
          assert "Rime login screen" in machine.succeed("systemd-inhibit --list --no-pager")
          power_key()
          machine.wait_for_shutdown()
    '';
  };
in
{
  greet-power-key = test null // { mutants = lib.genAttrs (builtins.attrNames mutantModules) test; };
}
