# The screen reader starts where somebody asked for it, and nowhere else (docs/nixos/desktops.md §12.9).
#
# A laptop's GNOME started Orca at its first login: screen-reader-enabled was already true in the user's dconf, and
# GNOME's settings daemon (gsd-a11y-settings) answers that key with a persistent enable of orca.service, two links in
# ~/.config/systemd/user into the Orca store path. orca.service is WantedBy=graphical-session.target, so every later
# session of that user started a reader too: Rime's Hyprland, and COSMIC, where cosmic-session runs its own orca and
# the two `orca --replace` replaced each other until the unit's restart limit.
#
#   desktops-screen-reader-gnome   the release's plain-gnome system (nix/hosts/profile.nix, GNOME on). One account,
#       logged in through rime-greet with the typed password:
#         1. a fresh home's first login to Rime's Hyprland session: screen-reader-enabled is not true, no orca runs,
#            no orca.service link in ~/.config/systemd/user;
#         2. the same home's first GNOME login: the same three;
#         3. a fresh home's first GNOME login: the same three;
#         4. the user turns the reader on in GNOME: orca runs, and GNOME leaves its links (printed, with targets);
#         5. Hyprland with the reader still on in GNOME: no orca, orca.service skipped by its condition; the link
#            that replaced the system's unit is removed and logged, the wants link (the user's choice) stays;
#            Rime's own switch still works there: `rime-screen-reader on` runs orca under orca.service, `off` stops it;
#         6. the leaked state with the reader OFF (the laptop's links, one of them dangling as after a garbage
#            collection, plus two links that are not the leak): the next login removes both leaked links, logs them,
#            and leaves the other two alone.
#       Every login also records who writes the key: a test-only monitor of the session bus prints each
#       org.a11y.Status property write and each dconf write (sender, member, object path, arguments).
#
#   desktops-screen-reader-cosmic  the release's plain-cosmic system, the laptop's state planted before the first
#       login (screen-reader-enabled true, GNOME's two links): COSMIC runs ONE orca (its own: the key says on), the
#       same process 10 s later, orca.service skipped with no restarts; COSMIC's own switch turns it off and it
#       stays off.
#
# Mutants (passthru.mutants; each must FAIL):
#   gnome   no-condition   orca.service without the drop-in condition (GNOME's enable starts a reader in Hyprland)
#           no-repair      no rime-screen-reader-links unit (the leaked links stay)
#   cosmic  no-condition   as gnome's (COSMIC's orca and the unit's replace each other)
{ pkgs, self }:

let
  inherit (pkgs) lib;

  mutantModules = {
    no-condition = { lib, ... }: { systemd.user.services.orca.unitConfig.ConditionEnvironment = lib.mkForce [ ]; };
    no-repair = { lib, ... }: { systemd.user.services.rime-screen-reader-links.enable = lib.mkForce false; };
  };

  desktops = {
    gnome = { session = "gnome"; process = "gnome-shell"; };
    cosmic = { session = "cosmic"; process = "cosmic-comp"; };
  };

  # What the checks below share: logging in through the greeter, and the three facts about a screen reader.
  common = ''
    import re, shlex

    KEY = "/org/gnome/desktop/a11y/applications/screen-reader-enabled"
    UNITS = "/home/rime/.config/systemd/user"
    ORCA = "pgrep -u rime -x 'orca|[.]orca-wrapped'"  # orca names itself "orca" (orca_bin.py set_process_name)

    def user(cmd):
        env = "export XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus; "
        return "su - rime -c " + shlex.quote(env + cmd)

    SESSION = "env $(systemctl --user show-environment | grep -E '^(WAYLAND_DISPLAY|DISPLAY|XDG_CURRENT_DESKTOP)=')"

    def running(proc):
        return f"pgrep -u rime -f -- '^([^ ]*/)?\\.?{proc}(-wrapped)?( |$)'"

    def greeter_session(session):
        machine.succeed(
            f"printf %s {session} > /var/lib/rime-greet/last-session",
            "chown --reference=/var/lib/rime-greet /var/lib/rime-greet/last-session",
            "systemctl restart greetd",
        )
        machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=120)
        machine.sleep(8)

    def login(session, process):
        greeter_session(session)
        machine.send_chars("rime\n")
        machine.sleep(2)
        machine.send_chars("rime\n")
        machine.wait_until_succeeds(running(process), timeout=300)
        machine.sleep(30)  # autostart, gsd, cosmic-session's a11y watch, the repair unit
        machine.screenshot(f"{session}-{machine.succeed('date +%s').strip()}")

    def logout():
        machine.succeed("loginctl terminate-user rime")
        machine.wait_until_succeeds("! loginctl list-sessions --no-legend | awk '$3==\"rime\"' | grep .", timeout=60)
        machine.wait_until_fails("pgrep -u rime", timeout=60)

    def fresh_home():
        """The account as a new user has it: an empty home (and Rime's Hyprland config, which rime-shell-firstrun
        seeds at a real first login: checks.desktop)."""
        machine.succeed("rm -rf /home/rime && install -d -o rime -g users -m 700 /home/rime")
        machine.succeed("install -d -o rime -g users /home/rime/.config /home/rime/.config/hypr")
        machine.succeed("cp -r /run/current-system/sw/share/rime/hypr/. /home/rime/.config/hypr/")
        machine.succeed("grep -rl '@KB_' /home/rime/.config/hypr | xargs -r sed -i -e 's|@KB_LAYOUT@|us|g' -e 's|@KB_VARIANT@||g'")
        machine.succeed("chown -R rime:users /home/rime/.config")

    def key():
        """The key in the user's own dconf database, the one GNOME and Hyprland read."""
        return machine.succeed(user(f"dconf read {KEY}")).strip()

    def session_key():
        """The key as the running session reads it: COSMIC's start-cosmic sets DCONF_PROFILE to a profile whose
        writable database is "cosmic", over the user's, and imports it into the user manager."""
        return machine.succeed(user(f"env $(systemctl --user show-environment | grep ^DCONF_PROFILE=) dconf read {KEY}")).strip()

    def links():
        """Every orca.service under the user's unit directory: path -> link target, empty for a file."""
        out = machine.succeed(f"find {UNITS} -name orca.service -printf '%p\\t%l\\n' 2>/dev/null || true")
        return dict(l.split("\t", 1) for l in out.splitlines() if l)

    def writers(tag):
        """Who wrote what, as the test-only monitor saw it: each org.a11y.Status property write and each dconf write
        on the session bus this boot, one line each (sender, member, the readable strings of its arguments: the
        dconf key paths and the property names)."""
        raw = machine.succeed("journalctl -b --no-pager -o cat _SYSTEMD_USER_UNIT=rime-test-a11y-watch.service || true")
        # One block per call: its header line, then its arguments (strings, variants, dconf's byte arrays in hex).
        blocks: list[list[str]] = []
        for line in raw.splitlines():
            if line.startswith(("method call ", "signal ", "method return ", "error ")):
                blocks.append([line])
            elif blocks:
                blocks[-1].append(line)
        calls: list[str] = []
        for b in blocks:
            if not b[0].startswith("method call "):
                continue
            m = re.search(r"sender=(\S+) .*path=([^;]+); .*member=(\S+)", b[0])
            head = f"{m.group(1)} {m.group(3)} {m.group(2)}" if m else b[0]
            words = [l.strip() for l in b[1:] if l.strip().startswith(("string", "variant", "boolean"))]
            hexbytes = bytes.fromhex("".join(l.strip() for l in b[1:] if re.fullmatch(r"\s*([0-9a-f]{2} ?)+", l)))
            text = [t.decode() for t in re.findall(rb"[ -~]{4,}", hexbytes)]
            calls.append(" ".join([head] + words + text))
        print(f"{tag}: {len(calls)} org.a11y.Status and dconf writes this boot:")
        for c in calls:
            print("   ", c)
        return calls

    def no_screen_reader(tag):
        k, l, procs = session_key(), links(), machine.succeed("ps -u rime -o pid=,args= | grep -i orca || true")
        print(f"{tag}: screen-reader-enabled={k!r} orca links={l} orca processes={procs.strip()!r}")
        calls = writers(tag)
        assert k != "true", f"{tag}: screen-reader-enabled is true and nobody asked for it"
        assert not [c for c in calls if "ScreenReaderEnabled" in c and "boolean true" in c], \
            f"{tag}: something switched the screen reader on over org.a11y.Status: {calls}"
        machine.fail(ORCA)
        assert l == {}, f"{tag}: orca.service links in the user's unit directory: {l}"

    def unit(prop):
        return machine.succeed(user(f"systemctl --user show -p {prop} --value orca.service")).strip()

    def repair_log():
        return machine.succeed("journalctl -b --no-pager -o cat _SYSTEMD_USER_UNIT=rime-screen-reader-links.service || true")
  '';

  test = { id, mutant ? null }:
    let d = desktops.${id}; in
    pkgs.testers.runNixOSTest {
      name = "rime-desktops-screen-reader-${id}" + lib.optionalString (mutant != null) "-mutant-${mutant}";
      node.pkgsReadOnly = false;
      globalTimeout = 2 * 3600;

      nodes.machine = { lib, pkgs, ... }: {
        imports = [ self.nixosModules.default ../hosts/profile.nix ] ++ lib.optional (mutant != null) mutantModules.${mutant};
        rime.gaming.enable = lib.mkForce false;
        rime.desktops.${id}.enable = true;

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

        # Test-only: who writes the key. Every org.a11y.Status property write (at-spi-bus-launcher stores
        # ScreenReaderEnabled in the key) and every dconf write, from the start of the user manager.
        systemd.user.services.rime-test-a11y-watch = {
          wantedBy = [ "default.target" ];
          unitConfig.ConditionUser = "rime";
          serviceConfig.ExecStart = lib.escapeShellArgs [
            "${pkgs.dbus}/bin/dbus-monitor" "--session"
            "type='method_call',interface='org.freedesktop.DBus.Properties',member='Set',path='/org/a11y/bus'"
            "type='method_call',interface='ca.desrt.dconf.Writer'"
          ];
        };
      };

      testScript = common + ''

        machine.wait_for_unit("multi-user.target")
        machine.wait_for_unit("greetd.service")
        machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=120)
        print(machine.succeed("cat /etc/systemd/user/orca.service.d/*.conf 2>&1 || true"))
      ''
      + lib.optionalString (id == "gnome") ''

        with subtest("a fresh home's first login to Rime's Hyprland session: no screen reader"):
            fresh_home()
            login("hyprland", "Hyprland")
            no_screen_reader("hyprland, first login")
            logout()

        with subtest("the same home's first GNOME login: no screen reader"):
            login("gnome", "gnome-shell")
            print("XDG_CURRENT_DESKTOP:", machine.succeed(user("systemctl --user show-environment | grep ^XDG_CURRENT_DESKTOP= || true")))
            no_screen_reader("gnome after hyprland, first GNOME login")
            logout()

        with subtest("a fresh home's first GNOME login: no screen reader"):
            fresh_home()
            login("gnome", "gnome-shell")
            no_screen_reader("gnome, first login")

        with subtest("the user turns the reader on in GNOME: orca runs, and GNOME enables orca.service in the home"):
            machine.succeed(user("gsettings set org.gnome.desktop.a11y.applications screen-reader-enabled true"))
            machine.wait_until_succeeds(ORCA, timeout=60)
            machine.wait_until_succeeds(f"test -L {UNITS}/graphical-session.target.wants/orca.service", timeout=30)
            enabled = links()
            print("GNOME's links:", enabled)
            machine.wait_until_succeeds(user("systemctl --user is-active orca.service"), timeout=60)
            print(machine.succeed(user("systemctl --user status orca.service --no-pager | head -n 12 || true")))
            logout()

        with subtest("Hyprland with the reader on in GNOME: no orca; the store pin goes, the user's choice stays"):
            login("hyprland", "Hyprland")
            print("XDG_CURRENT_DESKTOP:", machine.succeed(user("systemctl --user show-environment | grep ^XDG_CURRENT_DESKTOP= || true")))
            procs = machine.succeed("ps -u rime -o pid=,args= | grep -i orca || true")
            print("orca processes:", repr(procs), "ActiveState:", unit("ActiveState"), "ConditionResult:", unit("ConditionResult"))
            machine.fail(ORCA)
            assert unit("ActiveState") != "active", unit("ActiveState")
            assert key() == "true", key()
            left = links()
            print("links after the login:", left)
            log = repair_log()
            print(log)
            assert f"{UNITS}/orca.service" not in left, f"the link that replaces the system's orca.service is still there: {left}"
            assert f"removed {UNITS}/orca.service -> /nix/store/" in log, log
            assert f"{UNITS}/graphical-session.target.wants/orca.service" in left, f"the wants link (the user's choice) went: {left}"

        with subtest("Rime's own switch still works in Hyprland: on runs orca under orca.service, off stops it"):
            machine.succeed(user(f"{SESSION} /run/current-system/sw/libexec/rime-screen-reader on"))
            machine.wait_until_succeeds(ORCA, timeout=60)
            assert unit("ActiveState") == "active", unit("ActiveState")
            machine.succeed(user("/run/current-system/sw/libexec/rime-screen-reader status"))
            machine.succeed(user(f"{SESSION} /run/current-system/sw/libexec/rime-screen-reader off"))
            machine.wait_until_fails(ORCA, timeout=60)
            machine.fail(user("systemctl --user show-environment | grep ^RIME_SCREEN_READER="))
            # The reader off again for the next part: what GNOME's switch does to the key.
            machine.succeed(user("gsettings set org.gnome.desktop.a11y.applications screen-reader-enabled false"))
            logout()

        with subtest("the laptop's leaked links with the reader off are removed at the next login, nothing else is"):
            share = machine.succeed("dirname $(dirname $(readlink -f /run/current-system/sw/bin/orca))").strip() + "/share/systemd/user/orca.service"
            machine.succeed(f"test -f {share}")
            gone = "/nix/store/" + "0" * 32 + "-orca-49.0/share/systemd/user/orca.service"
            decoy = machine.succeed("readlink -f /etc/systemd/user/rime-shell-firstrun.service").strip()
            machine.succeed(
                f"install -d -o rime -g users {UNITS}/graphical-session.target.wants {UNITS}/default.target.wants {UNITS}/rime-test.target.wants",
                f"rm -f {UNITS}/orca.service {UNITS}/graphical-session.target.wants/orca.service",
                f"ln -s {share} {UNITS}/orca.service",
                f"ln -s {gone} {UNITS}/graphical-session.target.wants/orca.service",
                # not the leak: a store link that is not Orca's, and an orca.service the user wrote
                f"ln -s {decoy} {UNITS}/default.target.wants/rime-test-decoy.service",
                "printf '[Service]\\nExecStart=/bin/true\\n' > /home/rime/my-orca.service",
                f"ln -s /home/rime/my-orca.service {UNITS}/rime-test.target.wants/orca.service",
                f"chown -h rime:users {UNITS}/orca.service {UNITS}/*.wants/* /home/rime/my-orca.service",
            )
            print("planted:", links())
            login("hyprland", "Hyprland")
            left = links()
            log = repair_log()
            print("links after the login:", left)
            print(log)
            assert f"{UNITS}/orca.service" not in left, left
            assert f"{UNITS}/graphical-session.target.wants/orca.service" not in left, left
            assert f"removed {UNITS}/graphical-session.target.wants/orca.service -> {gone}" in log, log
            assert left.get(f"{UNITS}/rime-test.target.wants/orca.service") == "/home/rime/my-orca.service", left
            machine.succeed(f"test -L {UNITS}/default.target.wants/rime-test-decoy.service")
            machine.fail(ORCA)
            logout()
      ''
      + lib.optionalString (id == "cosmic") ''

        with subtest("the laptop's state before the first COSMIC login: the key on, GNOME's two links"):
            fresh_home()
            share = machine.succeed("dirname $(dirname $(readlink -f /run/current-system/sw/bin/orca))").strip() + "/share/systemd/user/orca.service"
            machine.succeed(
                "install -d -o rime -g users /home/rime/.config/dconf /tmp/rime-kf",
                "printf '[org/gnome/desktop/a11y/applications]\\nscreen-reader-enabled=true\\n' > /tmp/rime-kf/00-reader",
                "dconf compile /home/rime/.config/dconf/user /tmp/rime-kf",
                "chown rime:users /home/rime/.config/dconf/user",
                f"install -d -o rime -g users {UNITS} {UNITS}/graphical-session.target.wants",
                f"ln -s {share} {UNITS}/orca.service",
                f"ln -s {share} {UNITS}/graphical-session.target.wants/orca.service",
                f"chown -h rime:users {UNITS}/orca.service {UNITS}/graphical-session.target.wants/orca.service",
            )
            assert key() == "true", key()

        with subtest("COSMIC runs one orca, its own, and orca.service stays out of it"):
            login("cosmic", "cosmic-comp")
            first = machine.succeed(ORCA).split()
            machine.sleep(10)
            again = machine.succeed(ORCA).split()
            print("orca pids:", first, "then", again)
            print(machine.succeed("ps -u rime -o pid=,ppid=,args= | grep -i orca || true"))
            print("orca.service:", unit("ActiveState"), "NRestarts", unit("NRestarts"), "ConditionResult", unit("ConditionResult"))
            assert len(again) == 1 and first == again, f"orca is not one steady process: {first} then {again}"
            assert unit("ActiveState") != "active", unit("ActiveState")
            assert unit("NRestarts") in ("", "0"), unit("NRestarts")
            print(machine.succeed("journalctl -b --no-pager -o cat _SYSTEMD_USER_UNIT=orca.service | tail -n 20 || true"))

        with subtest("COSMIC's switch turns the reader off, and it stays off"):
            machine.succeed(user("busctl --user set-property org.a11y.Bus /org/a11y/bus org.a11y.Status ScreenReaderEnabled b false"))
            machine.wait_until_fails(ORCA, timeout=60)
            machine.sleep(10)
            machine.fail(ORCA)
            calls = writers("cosmic")
            off = [c for c in calls if "screen-reader-enabled" in c and c.split()[1:3] == ["Change", "/ca/desrt/dconf/Writer/cosmic"]]
            print("the session's key:", repr(session_key()), "the user's own database:", repr(key()))
            assert session_key() == "false", session_key()
            # Measured, not wanted: the switch writes COSMIC's database only, so the user's own still says on, and
            # GNOME and Hyprland, which read only that one, still see the reader on.
            assert key() == "true", key()
            assert off, calls
      '';
    };

  mk = id: muts: test { inherit id; } // { mutants = lib.genAttrs muts (m: test { inherit id; mutant = m; }); };
in
{
  desktops-screen-reader-gnome = mk "gnome" [ "no-condition" "no-repair" ];
  desktops-screen-reader-cosmic = mk "cosmic" [ "no-condition" ];
}
