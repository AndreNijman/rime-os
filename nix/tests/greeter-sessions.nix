# The login screen's session picker in a VM: what it offers, under which names, with which logos.
#
#   greeter-sessions           Rime's own sessions (the plain system). In CI.
#   greeter-sessions-desktops  The same with GNOME, KDE Plasma and COSMIC installed. Not in CI: one system with all
#                              three desktops does not fit a hosted runner's disk (nix/ci/checks-not-in-ci.txt).
#
# What the greeter offers and shows is read from its own journal (journalctl -t rime-greet): rime-greet logs the list
# it enumerated ("rime-greet: sessions <ids>") and, each time the picker settles, the session, its name, the logo file
# its Image holds and whether that loaded ("rime-greet: picker session=<id> name=<json> logo=<path|-> state=<ready|
# generic|error>"). Each picker state is also a screenshot (picker-<id>.png in the test's output).
#
#   1. The list is exactly the sessions this system can start: no duplicate, no bare sway (the greeter's own host
#      compositor), no stock labwc or hyprland-uwsm entry. Printed beside it: the directory the greeter reads
#      (/etc/rime/wayland-sessions) and the system profile's share/wayland-sessions, which holds more.
#   2. A remembered session is preselected: last-session "niri", and "apex-labwc" (an id from before the APEX rename, (rime-rename: keep)
#      which the greeter maps to rime-labwc). The ids did not change with the names, so a machine that remembered a
#      session before the update gets the same one.
#   3. Alt+Right cycles through every session and back. Each step's line names the next session, under its project's
#      name, with ITS logo loaded (or the generic icon where the entry has none): the name and the logo change
#      together. Every logo is the entry's Icon= and the file exists.
#   4. (greeter-sessions) A typed login with last-session "rime-labwc" starts labwc, and last-session still says
#      rime-labwc afterwards.
#
# Mutants (passthru.mutants.<name>; each must FAIL):
#   old-names     /etc/rime/wayland-sessions with Hyprland's entry named "Rime Tiling" again
#   icon-ignored  the greeter's enumeration drops Icon=, so every session gets the generic icon
#   stale-logo    the picker's logo stays the first session's while the name cycles
{ pkgs, self }:

let
  lib = pkgs.lib;

  # Rime's own sessions, as the picker must show them: id -> name, logo (a path suffix, or null for the generic icon).
  rimeSessions = {
    hyprland = { name = "Hyprland"; logo = "/share/rime-greet/session-icons/hyprland.svg"; };
    niri = { name = "niri"; logo = "/share/rime-greet/session-icons/niri.svg"; };
    rime-labwc = { name = "labwc"; logo = "/share/icons/hicolor/scalable/apps/labwc.svg"; };
    rime-safe-graphics = { name = "Rime Safe Graphics"; logo = "/share/rime-greet/session-icons/rime-safe-graphics.svg"; };
  };
  desktopSessions = {
    gnome = { name = "GNOME"; logo = "/share/rime-greet/session-icons/gnome.svg"; };
    plasma = { name = "KDE Plasma"; logo = "/share/rime-greet/session-icons/plasma.svg"; };
    cosmic = { name = "COSMIC"; logo = "/share/rime-greet/session-icons/cosmic.svg"; };
  };

  # Overlays the greeter tree (pkgs.rime.rime-ridge-files, which rime-greet copies) with one substitution.
  greeterMutant =
    name: file: from: to:
    { lib, ... }:
    {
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

  mutantModules = {
    old-names =
      { config, lib, pkgs, ... }:
      {
        environment.etc."rime/wayland-sessions".source = lib.mkForce (
          pkgs.runCommand "rime-sessions-old-names" { } ''
            cp -rL ${config.services.displayManager.sessionData.desktops}/share/wayland-sessions $out
            chmod -R u+w $out
            sed -i 's/^Name=Hyprland$/Name=Rime Tiling/' $out/hyprland.desktop
            grep -qx 'Name=Rime Tiling' $out/hyprland.desktop
          ''
        );
      };
    icon-ignored = greeterMutant "icon-ignored" "GreetContext.qml"
      ''" icon=$(sed -n 's/^Icon=//p' \"$f\" | head -n1);" +''
      ''" icon=;" +'';
    stale-logo = greeterMutant "stale-logo" "GreetSurface.qml"
      ''? "file://" + encodeURI(root.ctx.sessionIcon) : ""''
      ''? "file://" + encodeURI(root.ctx.sessions[0].icon || root.ctx.sessionIcon) : ""'';
  };

  mkTest =
    { desktops, mutant ? "" }:
    let
      expected = rimeSessions // lib.optionalAttrs desktops desktopSessions;
    in
    pkgs.testers.runNixOSTest {
      name = "rime-greeter-sessions${lib.optionalString desktops "-desktops"}${lib.optionalString (mutant != "") "-mutant-${mutant}"}";
      node.pkgsReadOnly = false; # Rime's modules set nixpkgs.config

      nodes.machine =
        { lib, ... }:
        {
          imports = [ self.nixosModules.default ] ++ lib.optional (mutant != "") mutantModules.${mutant};
          rime.desktop.enable = true;
          rime.desktops = lib.mkIf desktops {
            gnome.enable = true;
            kde.enable = true;
            cosmic.enable = true;
          };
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
          # checks.desktop's VM graphics: pixman for the greeter's sway, Qt Quick in software.
          environment.sessionVariables = {
            WLR_RENDERER = "pixman";
            QT_QUICK_BACKEND = "software";
          };
          systemd.services.rime-flathub-setup.enable = lib.mkForce false;
        };

      testScript = ''
        import json, re

        EXPECTED = json.loads('${builtins.toJSON expected}')
        LOGIN = ${if desktops then "False" else "True"}
        PICKER = re.compile(r'rime-greet: picker session=(\S*) name=("(?:[^"\\]|\\.)*") logo=(\S+) state=(\S+)')

        def journal(pattern):
            return machine.succeed(
                f"journalctl -b -t rime-greet --no-pager -o cat | grep -F {json.dumps(pattern)} || true"
            ).splitlines()

        def picker_lines():
            out = []
            for l in journal("rime-greet: picker session="):
                m = PICKER.search(l)
                if m:
                    out.append({"id": m.group(1), "name": json.loads(m.group(2)), "logo": m.group(3), "state": m.group(4)})
            return out

        def settled_after(n):
            """The picker's last line, once lines after the first n have stopped arriving."""
            machine.wait_until_succeeds(
                f"test $(journalctl -b -t rime-greet --no-pager -o cat | grep -cF 'rime-greet: picker session=') -gt {n}",
                timeout=120,
            )
            last = None
            for _ in range(20):
                lines = picker_lines()
                if last is not None and len(lines) == last:
                    break
                last = len(lines)
                machine.sleep(1)
            return picker_lines()[-1]

        def restart_greeter(last_session):
            n = len(picker_lines())
            s = len(journal("rime-greet: sessions "))
            machine.succeed(
                f"printf %s {last_session} > /var/lib/rime-greet/last-session",
                "printf rime > /var/lib/rime-greet/last-user",
                "chown --reference=/var/lib/rime-greet /var/lib/rime-greet/last-session /var/lib/rime-greet/last-user",
                "systemctl restart greetd",
            )
            machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=120)
            machine.wait_until_succeeds(
                f"test $(journalctl -b -t rime-greet --no-pager -o cat | grep -cF 'rime-greet: sessions ') -gt {s}",
                timeout=120,
            )
            return settled_after(n)

        def check_line(line, sid):
            want = EXPECTED[sid]
            assert line["id"] == sid, f"the picker shows {line['id']}, expected {sid}: {line}"
            assert line["name"] == want["name"], f"{sid} is shown as {line['name']!r}, expected {want['name']!r}"
            if want["logo"] is None:
                assert (line["logo"], line["state"]) == ("-", "generic"), f"{sid}: expected the generic icon, got {line}"
                machine.fail(f"grep '^Icon=/' /etc/rime/wayland-sessions/{sid}.desktop")
            else:
                assert line["state"] == "ready", f"{sid}: its logo did not load: {line}"
                assert line["logo"].startswith("/nix/store/") and line["logo"].endswith(want["logo"]), \
                    f"{sid}: the picker holds {line['logo']}, expected a store path ending {want['logo']}"
                icon = machine.succeed(f"sed -n 's/^Icon=//p' /etc/rime/wayland-sessions/{sid}.desktop").strip()
                assert icon == line["logo"], f"{sid}: the picker holds {line['logo']}, the entry's Icon= is {icon}"
                machine.succeed(f"test -s {line['logo']}")

        start_all()
        machine.wait_for_unit("multi-user.target")
        machine.wait_for_unit("greetd.service")
        machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=120)

        with subtest("the picker offers exactly the sessions this system can start"):
            print("the greeter reads /etc/rime/wayland-sessions:\n" + machine.succeed("ls -l /etc/rime/wayland-sessions/"))
            print("the system profile has: " + machine.succeed("ls /run/current-system/sw/share/wayland-sessions/ 2>&1 || true"))
            machine.wait_until_succeeds("journalctl -b -t rime-greet --no-pager -o cat | grep -F 'rime-greet: sessions '", timeout=120)
            listed = journal("rime-greet: sessions ")[-1].split("rime-greet: sessions ", 1)[1].split()
            print("the picker offers:", listed)
            assert len(listed) == len(set(listed)), f"a session is offered twice: {listed}"
            for bad in ("sway", "labwc", "hyprland-uwsm", "niri-session"):
                assert bad not in listed, f"the picker offers {bad}: {listed}"
            assert sorted(listed) == sorted(EXPECTED), f"the picker offers {sorted(listed)}, expected {sorted(EXPECTED)}"

        with subtest("a remembered session is preselected under its new name, with its logo"):
            line = restart_greeter("niri")
            print(line)
            check_line(line, "niri")
            machine.screenshot("picker-remembered-niri")
            # An id from before the APEX rename still finds its session.
            line = restart_greeter("apex-labwc")  # rime-rename: keep (an id remembered before the rename)
            print(line)
            check_line(line, "rime-labwc")

        with subtest("Alt+Right cycles every session; the name and the logo change together"):
            line = restart_greeter("hyprland")
            check_line(line, "hyprland")
            machine.sleep(2)
            machine.screenshot("picker-hyprland")
            seen = ["hyprland"]
            for step in range(len(EXPECTED)):
                n = len(picker_lines())
                machine.send_key("alt-right")
                line = settled_after(n)
                print(line)
                if step == len(EXPECTED) - 1:
                    assert line["id"] == "hyprland", f"{len(EXPECTED)} steps did not come back to hyprland: {line}"
                    check_line(line, "hyprland")
                    break
                assert line["id"] not in seen, f"cycling showed {line['id']} twice: {seen}"
                assert line["id"] in EXPECTED, f"cycling showed {line['id']}, which is not expected"
                check_line(line, line["id"])
                seen.append(line["id"])
                machine.sleep(1)
                machine.screenshot(f"picker-{line['id']}")
            assert sorted(seen) == sorted(EXPECTED), f"cycling showed {sorted(seen)}"

        if LOGIN:
            with subtest("a session remembered before the rename still starts: rime-labwc logs in to labwc"):
                line = restart_greeter("rime-labwc")
                check_line(line, "rime-labwc")
                machine.sleep(2)
                machine.send_chars("rime\n")  # last-user is set: the focus is on the password field
                machine.wait_until_succeeds("pgrep -u rime -x labwc", timeout=180)
                machine.succeed("test \"$(cat /var/lib/rime-greet/last-session)\" = rime-labwc")
      '';
    };

  mk = desktops: mkTest { inherit desktops; } // {
    mutants = lib.genAttrs (builtins.attrNames mutantModules) (mutant: mkTest { inherit desktops mutant; });
  };
in
{
  greeter-sessions = mk false;
  greeter-sessions-desktops = mk true;
}
