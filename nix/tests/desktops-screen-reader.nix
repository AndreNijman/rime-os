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
#         5. Hyprland with the reader still on in GNOME: no orca, orca.service skipped by its condition
#            (Result=exec-condition); the link that replaced the system's unit is removed and logged, the wants link
#            (the user's choice) stays;
#         6. an Orca update for that user: the wants link names another Orca build than the system's. The next GNOME
#            login removes it (logged), GNOME starts the reader and enables the current build again;
#         7. Rime's switch in Hyprland, run with Hyprland's own environment: orca runs under orca.service, asked
#            in the name of the compositor's own logind session;
#         8. the session watcher sleeps while the session lives: its context switches over 60 s (printed, with its
#            CPU time) stay at 4 or fewer;
#         9. logind stops answering (SIGSTOP, so every call times out): orca, killed, comes back under orca.service,
#            the watcher keeps it, both log that logind did not answer; once logind answers the reader is still on,
#            and the switch turns it off;
#        10. no session id at all (the "none" the switch records): orca.service is skipped, and the user gets a
#            reader run directly, outside the unit;
#        11. the leaked state with the reader OFF (the laptop's links, one of them dangling as after a garbage
#            collection; a wants link to the current build), and two links that are not the leak (an orca.service
#            the user wrote, one in a store path that is not Orca's): the next login removes the three leaked links,
#            logs each with its reason, and leaves the two others alone.
#       Every login also records who writes the key: a test-only monitor of the session bus prints each
#       org.a11y.Status property write and each dconf write (sender, member, object path, arguments), with a
#       positive control (a write of its own that the monitor has to report).
#
#   desktops-screen-reader-kde     the release's plain-kde system:
#         1. Super+Alt+S at the login screen starts orca there, and again stops it;
#         2. a fresh home's first Plasma login: no reader;
#         3. Plasma's own shortcut (Meta+Alt+S, a real key press) starts orca under orca.service;
#         4. the next login has the reader on, also after an update (Plasma's link names another Orca build: it is
#            moved to the system's);
#         5. Rime's Hyprland session does not start it, and Plasma's choice is still there afterwards;
#         6. Plasma's switch turns it off, and the next login is silent.
#
#   desktops-screen-reader-cosmic  the release's plain-cosmic system, the laptop's state planted before the first
#       login (screen-reader-enabled true, GNOME's two links): COSMIC runs ONE orca (its own: the key says on), the
#       same process 10 s later, orca.service skipped with no restarts; COSMIC's own switch turns it off and it
#       stays off. Then, with logind keeping the user manager after a session ends (UserStopDelaySec): Rime's switch
#       in Hyprland, the session ends with the reader on; the reader stops with it, the asking goes, and the COSMIC
#       login that follows on the same user manager starts no orca.service, even when asked in the dead session's
#       name.
#
# Mutants (passthru.mutants; each must FAIL):
#   gnome   no-condition   orca.service without its ExecCondition (GNOME's enable starts a reader in Hyprland)
#           no-repair      no rime-screen-reader-links unit (the leaked links stay)
#           polling        the watcher as it was before: `loginctl show-session` every 2 s, any error taken as the end
#           watcher-fails-closed    the watcher takes a look logind did not answer for the session's end
#           condition-fails-closed  the condition takes three unanswered looks for the session's end
#   kde     gnome-only     the condition as it was before: Plasma's shortcut starts nothing
#   cosmic  no-condition   as gnome's (COSMIC's orca and the unit's replace each other)
#           unbound        the condition takes any value of RIME_SCREEN_READER (the watcher stays)
#           no-watcher     no rime-screen-reader-session unit (the condition stays)
{ pkgs, self }:

let
  inherit (pkgs) lib;

  mutantModules = {
    no-condition = { lib, pkgs, ... }: {
      systemd.user.services.orca.serviceConfig.ExecCondition = lib.mkForce "${pkgs.coreutils}/bin/true";
    };
    gnome-only = { config, lib, pkgs, ... }: {
      systemd.user.services.orca.serviceConfig.ExecCondition = lib.mkForce "${pkgs.writeShellScript "rime-orca-condition"
        (mutate "gnome-only" " | *:KDE:*" "" (shipped pkgs config).condition)}";
    };
    no-repair = { lib, ... }: { systemd.user.services.rime-screen-reader-links.enable = lib.mkForce false; };
    unbound = { lib, pkgs, ... }: {
      systemd.user.services.orca.serviceConfig.ExecCondition = lib.mkForce "${pkgs.writeShellScript "unbound" ''
        case "''${XDG_CURRENT_DESKTOP:-}" in GNOME) exit 0 ;; esac
        [ -n "''${RIME_SCREEN_READER:-}" ]
      ''}";
    };
    no-watcher = { lib, ... }: { systemd.user.services.rime-screen-reader-session.enable = lib.mkForce false; };
    polling = { config, lib, pkgs, ... }: {
      systemd.user.services.rime-screen-reader-session.serviceConfig.ExecStart = lib.mkForce "${pkgs.writeShellScript "rime-screen-reader-session" ''
        set -u
        s=''${RIME_SCREEN_READER:-}
        [ -n "$s" ] || exit 0
        while :; do
          state=$(${config.systemd.package}/bin/loginctl show-session "$s" -p State --value 2>/dev/null) || state=gone
          case "$state" in active|online) sleep 2 ;; *) break ;; esac
        done
        systemctl=${config.systemd.package}/bin/systemctl
        if $systemctl --user show-environment | ${pkgs.gnugrep}/bin/grep -qxF "RIME_SCREEN_READER=$s"; then
          $systemctl --user unset-environment RIME_SCREEN_READER
          echo "session $s ($state) asked for the reader: stopping it"
          $systemctl --user --no-block stop orca.service
        fi
      ''}";
    };
    watcher-fails-closed = { config, lib, pkgs, ... }: {
      systemd.user.services.rime-screen-reader-session.serviceConfig.ExecStart = lib.mkForce "${pkgs.writeShellScript "rime-screen-reader-session"
        (mutate "watcher-fails-closed" "delay=$(( delay == 0 ?" "state=unanswered; break; delay=$(( delay == 0 ?"
          (shipped pkgs config).watcher)}";
    };
    condition-fails-closed = { config, lib, pkgs, ... }: {
      systemd.user.services.orca.serviceConfig.ExecCondition = lib.mkForce "${pkgs.writeShellScript "rime-orca-condition"
        (mutate "condition-fails-closed" ''starting the reader it asked for"'' ''starting the reader it asked for"; exit 1''
          (shipped pkgs config).condition)}";
    };
  };

  # The shipped scripts' text, and one replacement in it (refused if it replaces nothing).
  shipped = pkgs': config: import ../modules/screen-reader-session.nix { pkgs = pkgs'; systemd = config.systemd.package; };
  mutate = what: from: to: text:
    let out = builtins.replaceStrings [ from ] [ to ] text; in
    if out == text then throw "mutant ${what}: ${from} is not in the shipped script" else out;

  # Another Orca build's unit, as a home has it after an update (the link GNOME made names the old build), and an
  # orca.service in a store path that is not Orca's (a decoy the repair must not take for Orca's).
  oldOrca = pkgs.runCommand "orca-49.0" { } ''
    mkdir -p $out/share/systemd/user
    cp ${pkgs.orca}/share/systemd/user/orca.service $out/share/systemd/user/
  '';
  notOrca = pkgs.runCommand "screen-reader-1.0" { } ''
    mkdir -p $out/share/systemd/user
    printf '[Service]\nExecStart=/bin/true\n' > $out/share/systemd/user/orca.service
  '';

  desktops = {
    gnome = { session = "gnome"; process = "gnome-shell"; };
    kde = { session = "plasma"; process = "kwin_wayland"; };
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

    def seat_session():
        """The logind id of the graphical login (su opens sessions of its own, without a seat)."""
        return machine.succeed("loginctl list-sessions --no-legend | awk '$3==\"rime\" && $4==\"seat0\"{print $1}'").strip()

    def compositor_session(proc="Hyprland"):
        """XDG_SESSION_ID as the compositor has it, which every keybinding it runs inherits: the graphical login's."""
        pid = machine.succeed(running(proc)).split()[0]
        env = machine.succeed(f"tr '\\0' '\\n' < /proc/{pid}/environ")
        sid = [l.split("=", 1)[1] for l in env.splitlines() if l.startswith("XDG_SESSION_ID=")]
        assert sid == [seat_session()], f"{proc} has XDG_SESSION_ID {sid}, the seat's session is {seat_session()}"
        return sid[0]

    def as_user(cmd):
        """As rime, without PAM: su opens a logind session of its own, and a check below stops logind."""
        env = "PATH=/run/current-system/sw/bin HOME=/home/rime XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus"
        return f"setpriv --reuid=rime --regid=users --init-groups env -i {env} sh -c " + shlex.quote(cmd)

    def keybind():
        """`rime-screen-reader toggle`, what Super+Alt+S runs, with the environment a keybinding of the compositor
        starts with: Hyprland's own, read from /proc, and no session id set by this check. (Rime Shell's binding
        itself is not in this VM's Hyprland: a fresh home's `hyprctl binds` did not list it within 60 s.)"""
        pid = machine.succeed(running("Hyprland")).split()[0]
        machine.succeed(
            f"mapfile -d \"\" -t e < /proc/{pid}/environ && "
            "setpriv --reuid=rime --regid=users --init-groups env -i \"''${e[@]}\" "
            "/run/current-system/sw/libexec/rime-screen-reader toggle"
        )

    def manager_env():
        """The user manager's environment. Fails when the manager does not answer, so an absent variable is never
        read off an empty answer."""
        env = machine.succeed(as_user("systemctl --user show-environment"))
        assert re.search(r"^PATH=", env, re.M), f"the user manager's environment has no PATH: {env!r}"
        return dict(l.split("=", 1) for l in env.splitlines() if "=" in l)

    def wait_asking_gone(timeout=60):
        for _ in range(timeout):
            if "RIME_SCREEN_READER" not in manager_env():
                return
            machine.sleep(1)
        raise AssertionError(f"RIME_SCREEN_READER is still in the user manager: {manager_env().get('RIME_SCREEN_READER')}")

    def running(proc):
        return f"pgrep -u rime -f -- '^([^ ]*/)?\\.?{proc}(-wrapped)?( |$)'"

    def greeter_session(session):
        machine.succeed(
            f"printf %s {session} > /var/lib/rime-greet/last-session",
            "chown --reference=/var/lib/rime-greet /var/lib/rime-greet/last-session",
            # This check's sessions can end inside rime-session-watchdog's 45 s grace. Three of those count as a
            # desktop that does not start, and the greeter preselects Rime Safe Graphics.
            "rm -f /var/lib/rime-greet/session-launch /var/lib/rime-greet/session-failures",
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
        # 150 s: a COSMIC session's scope has taken longer than 60 s to stop after terminate-user (twice in this
        # check's runs), and the user manager stays until it has.
        machine.wait_until_succeeds("! loginctl list-sessions --no-legend | awk '$3==\"rime\"' | grep .", timeout=150)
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
        # Positive control: a dconf write of this check's own, which the monitor has to report. A monitor that died
        # reports nothing at all, and "nothing wrote the key" would then pass on no evidence.
        mark = re.sub(r"[^a-z0-9]+", "-", tag.lower()).strip("-")
        machine.succeed(user(f"dconf write /org/rime/test/sentinel \"'{mark}'\""))
        for _ in range(30):
            calls = parse_writes()
            if [c for c in calls if "/org/rime/test/sentinel" in c and mark in c]:
                break
            machine.sleep(1)
        print(f"{tag}: {len(calls)} org.a11y.Status and dconf writes this boot:")
        for c in calls:
            print("   ", c)
        assert [c for c in calls if "/org/rime/test/sentinel" in c and mark in c], \
            f"{tag}: the monitor did not report the control write: {calls}"
        return calls

    def parse_writes():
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

    def unit(prop, name="orca.service"):
        return machine.succeed(as_user(f"systemctl --user show -p {prop} --value {name}")).strip()

    def repair_log():
        # By identifier: the unit's last lines often arrive after its process is gone, without the unit's name.
        return machine.succeed("journalctl -b --no-pager -o cat -t rime-screen-reader-links || true")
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
        system.extraDependencies = [ oldOrca notOrca ];
        # A user manager that outlives the session (as a second login of the user, or a quick re-login, keeps it).
        # Every logout() below ends the user instead, so the other subtests still start from a fresh manager.
        services.logind.settings.Login.UserStopDelaySec = lib.mkIf (id == "cosmic") "10min";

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
        OLD_ORCA = "${oldOrca}/share/systemd/user/orca.service"
        NOT_ORCA = "${notOrca}/share/systemd/user/orca.service"

        def current_orca():
            """The Orca store path this system runs (what /etc/systemd/user/orca.service resolves into)."""
            path = machine.succeed("readlink -f /etc/systemd/user/orca.service").strip()
            m = re.match(r"(/nix/store/[0-9a-z]{32}-orca-[^/]+)/", path)
            assert m, path
            return m.group(1)

        machine.wait_for_unit("multi-user.target")
        machine.wait_for_unit("greetd.service")
        machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=120)
        print(machine.succeed("cat /etc/systemd/user/orca.service.d/*.conf 2>&1 || true"))
      ''
      + lib.optionalString (id == "kde") ''
        WANTS = f"{UNITS}/graphical-session.target.wants/orca.service"
        GREETER_ORCA = ORCA.replace("-u rime", "-u greetd")

        with subtest("the login screen: Super+Alt+S starts the reader, and again stops it"):
            machine.sleep(8)
            machine.fail(GREETER_ORCA)
            machine.send_key("meta_l-alt-s")
            machine.wait_until_succeeds(GREETER_ORCA, timeout=60)
            machine.sleep(10)
            print(machine.succeed("ps -u greetd -o pid=,etimes=,args= | grep -i -e orca -e speech || true"))
            machine.succeed(GREETER_ORCA)
            machine.send_key("meta_l-alt-s")
            machine.wait_until_fails(GREETER_ORCA, timeout=60)

        with subtest("a fresh home's first Plasma login: no screen reader"):
            fresh_home()
            login("plasma", "kwin_wayland")
            no_screen_reader("plasma, first login")

        with subtest("Plasma's shortcut turns the reader on"):
            machine.send_key("meta_l-alt-s")
            machine.wait_until_succeeds(ORCA, timeout=60)
            machine.wait_until_succeeds(user("systemctl --user is-active orca.service"), timeout=60)
            print(links())
            assert WANTS in links(), links()
            logout()

        with subtest("the next login has it on, and so has the one after an update to another Orca build"):
            login("plasma", "kwin_wayland")
            machine.wait_until_succeeds(ORCA, timeout=60)
            logout()
            machine.succeed(f"ln -sfn {OLD_ORCA} {WANTS}", f"chown -h rime:users {WANTS}")
            login("plasma", "kwin_wayland")
            print(repair_log())
            machine.wait_until_succeeds(ORCA, timeout=60)
            assert links()[WANTS].startswith(current_orca()), links()
            logout()

        with subtest("Hyprland does not start Plasma's reader, and leaves the choice alone"):
            login("hyprland", "Hyprland")
            machine.fail(ORCA)
            assert WANTS in links(), links()
            logout()

        with subtest("Plasma's switch turns it off, and it stays off"):
            login("plasma", "kwin_wayland")
            machine.wait_until_succeeds(ORCA, timeout=60)
            machine.succeed(user("busctl --user call org.kde.kded6 /modules/screenreader org.kde.screenreader setEnabled b false"))
            machine.wait_until_fails(ORCA, timeout=60)
            logout()
            login("plasma", "kwin_wayland")
            machine.fail(ORCA)
            assert WANTS not in links(), links()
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
            print("orca processes:", repr(procs), "ActiveState:", unit("ActiveState"), "Result:", unit("Result"))
            machine.fail(ORCA)
            assert unit("ActiveState") != "active", unit("ActiveState")
            # Skipped by its condition, which means something did try to start it: the wants link did its work.
            assert unit("Result") == "exec-condition", unit("Result")
            assert key() == "true", key()
            left = links()
            print("links after the login:", left)
            log = repair_log()
            print(log)
            assert f"{UNITS}/orca.service" not in left, f"the link that replaces the system's orca.service is still there: {left}"
            assert f"removed {UNITS}/orca.service -> /nix/store/" in log, log
            assert f"{UNITS}/graphical-session.target.wants/orca.service" in left, f"the wants link (the user's choice) went: {left}"

        with subtest("an Orca update: GNOME still starts the reader, and its link follows the update"):
            # As a home has it after the system's Orca moved on: GNOME's wants link names the build it was made with.
            # GNOME's enable does not force, so it cannot replace that link ("File exists"); the repair does.
            machine.succeed(f"test -f {OLD_ORCA}")
            wants = f"{UNITS}/graphical-session.target.wants/orca.service"
            machine.succeed(f"ln -sfn {OLD_ORCA} {wants}", f"chown -h rime:users {wants}")
            logout()
            login("gnome", "gnome-shell")
            machine.wait_until_succeeds(ORCA, timeout=60)
            machine.wait_until_succeeds(user("systemctl --user is-active orca.service"), timeout=60)
            journal = repair_log()
            print(journal)
            assert f"removed {wants} -> {OLD_ORCA}: it names another Orca build" in journal, journal
            now = current_orca()
            machine.wait_until_succeeds(f"readlink {wants} | grep -q '^{now}/'", timeout=60)
            print("the wants link now:", machine.succeed(f"readlink {wants}").strip())
            print(machine.succeed("journalctl -b --no-pager -o cat | grep -F 'orca.service' | grep -iE 'enable|exists' || true"))
            logout()
            login("hyprland", "Hyprland")
            machine.fail(ORCA)

        with subtest("Rime's switch, pressed in Hyprland: orca runs under orca.service, asked in the session's name"):
            keybind()
            machine.wait_until_succeeds(ORCA, timeout=60)
            machine.wait_until_succeeds(as_user("systemctl --user is-active orca.service"), timeout=60)
            sid = compositor_session()
            asked = manager_env().get("RIME_SCREEN_READER")
            print("RIME_SCREEN_READER:", asked, "the seat's session:", sid)
            assert asked == sid, f"the switch asked in the name of {asked!r}, the session is {sid}"
            machine.wait_until_succeeds(as_user("systemctl --user is-active rime-screen-reader-session.service"), timeout=30)
            machine.succeed(as_user("/run/current-system/sw/libexec/rime-screen-reader status"))

        with subtest("the session watcher sleeps while the session lives"):
            machine.sleep(5)  # past the watcher's start
            main = unit("MainPID", "rime-screen-reader-session.service")
            pids = [main] + machine.succeed(f"pgrep -P {main} || true").split()
            cgroup = "/sys/fs/cgroup" + unit("ControlGroup", "rime-screen-reader-session.service")

            def switches():
                n = {}
                for pid in pids:
                    st = machine.succeed(f"cat /proc/{pid}/status 2>/dev/null || true")
                    if st:  # a child that has exited since is left out
                        n[pid] = sum(int(l.split()[1]) for l in st.splitlines() if "ctxt_switches:" in l)
                return n

            def cpu():
                return int(machine.succeed(f"awk '$1==\"usage_usec\"{{print $2}}' {cgroup}/cpu.stat").strip())

            before, cpu0 = switches(), cpu()
            machine.sleep(60)
            after, cpu1 = switches(), cpu()
            woke = {pid: after[pid] - before[pid] for pid in pids if pid in before and pid in after}
            print(f"rime-screen-reader-session over 60 s: context switches {woke} (pids {pids}, "
                  f"{[machine.succeed(f'cat /proc/{p}/comm 2>/dev/null || echo gone').strip() for p in pids]}), "
                  f"CPU {cpu1 - cpu0} us")
            assert sum(woke.values()) <= 4, f"the watcher woke {woke} times in 60 s"

        with subtest("logind stops answering: the reader stays, and a crashed reader comes back"):
            sid = seat_session()
            first = unit("MainPID")
            logind = machine.succeed("systemctl show -p MainPID --value systemd-logind").strip()
            # Stopped for at most about 90 s below: logind's own watchdog (WatchdogSec) is 3 min.
            print("logind:", machine.succeed("systemctl show -p WatchdogUSec systemd-logind").strip())
            machine.succeed(f"kill -STOP {logind}")
            try:
                machine.succeed(f"kill -KILL {first}")
                # What the switch does after every start, so the watcher's first look meets the outage too.
                machine.succeed(as_user("systemctl --user restart rime-screen-reader-session.service"))
                machine.wait_until_succeeds(as_user(
                    f"systemctl --user -q is-active orca.service && [ \"$(systemctl --user show -p MainPID --value orca.service)\" != {first} ]"
                ), timeout=60)
                machine.wait_until_succeeds(f"journalctl -b -o cat | grep -F 'logind did not answer about session {sid} three times: starting the reader it asked for'", timeout=10)
                machine.wait_until_succeeds(f"journalctl -b -o cat -t rime-screen-reader-session | grep -F 'logind did not answer about session {sid}'", timeout=10)
                machine.sleep(10)
                print(machine.succeed("journalctl -b --no-pager -o cat -t rime-screen-reader-session | tail -n 8"))
                print("orca.service:", unit("ActiveState"), unit("MainPID"), "NRestarts", unit("NRestarts"))
                assert unit("ActiveState") == "active", unit("ActiveState")
                machine.succeed(ORCA)
                assert unit("ActiveState", "rime-screen-reader-session.service") == "active"
                assert manager_env().get("RIME_SCREEN_READER") == sid, manager_env().get("RIME_SCREEN_READER")
            finally:
                machine.succeed(f"kill -CONT {logind}")
            again = unit("MainPID")
            machine.sleep(70)  # the watcher's next look, after its backoff
            assert unit("MainPID") == again and unit("ActiveState") == "active", (again, unit("MainPID"), unit("ActiveState"))
            assert unit("ActiveState", "rime-screen-reader-session.service") == "active"
            keybind()
            machine.wait_until_fails(ORCA, timeout=60)
            assert "RIME_SCREEN_READER" not in manager_env(), manager_env()

        with subtest("no session id at all: orca.service is skipped, and the user gets a reader run directly"):
            kept = manager_env().get("RIME_SESSION_ID")
            machine.succeed(as_user("systemctl --user unset-environment RIME_SESSION_ID"))
            print(machine.succeed(as_user(f"{SESSION} /run/current-system/sw/libexec/rime-screen-reader on 2>&1")))
            assert manager_env().get("RIME_SCREEN_READER") == "none", manager_env().get("RIME_SCREEN_READER")
            assert unit("Result") == "exec-condition", unit("Result")
            pid = machine.wait_until_succeeds(ORCA, timeout=60).split()[0]
            cg = machine.succeed(f"cat /proc/{pid}/cgroup").strip()
            print("the reader:", pid, cg)
            assert "orca.service" not in cg, cg
            # The switch finds a reader by its command line, which orca sets to "orca" once it is up (it starts as
            # .orca-wrapped on NixOS).
            machine.wait_until_succeeds(as_user("/run/current-system/sw/libexec/rime-screen-reader status"), timeout=60)
            machine.succeed(as_user(f"{SESSION} /run/current-system/sw/libexec/rime-screen-reader off"))
            machine.wait_until_fails(ORCA, timeout=60)
            if kept:
                machine.succeed(as_user(f"systemctl --user set-environment RIME_SESSION_ID={kept}"))
            # The reader off again for the next part: what GNOME's switch does to the key.
            machine.succeed(user("gsettings set org.gnome.desktop.a11y.applications screen-reader-enabled false"))
            logout()

        with subtest("the laptop's leaked links with the reader off are removed at the next login, nothing else is"):
            share = current_orca() + "/share/systemd/user/orca.service"
            machine.succeed(f"test -f {share}", f"test -f {NOT_ORCA}")
            gone = "/nix/store/" + "0" * 32 + "-orca-49.0/share/systemd/user/orca.service"
            machine.succeed(
                f"install -d -o rime -g users {UNITS}/graphical-session.target.wants {UNITS}/default.target.wants"
                f" {UNITS}/rime-test.target.wants {UNITS}/rime-test2.target.wants",
                f"rm -f {UNITS}/orca.service {UNITS}/graphical-session.target.wants/orca.service",
                f"ln -s {share} {UNITS}/orca.service",
                f"ln -s {gone} {UNITS}/graphical-session.target.wants/orca.service",
                # a wants link to the system's own build, its target there: off is off
                f"ln -s {share} {UNITS}/default.target.wants/orca.service",
                # not the leak, both named orca.service: one the user wrote, and one in a store path that is not Orca's
                "printf '[Service]\\nExecStart=/bin/true\\n' > /home/rime/my-orca.service",
                f"ln -s /home/rime/my-orca.service {UNITS}/rime-test.target.wants/orca.service",
                f"ln -s {NOT_ORCA} {UNITS}/rime-test2.target.wants/orca.service",
                f"chown -h rime:users {UNITS}/orca.service {UNITS}/*.wants/* /home/rime/my-orca.service",
            )
            print("planted:", links())
            login("hyprland", "Hyprland")
            left = links()
            journal = repair_log()
            print("links after the login:", left)
            print(journal)
            assert f"{UNITS}/orca.service" not in left, left
            assert f"{UNITS}/graphical-session.target.wants/orca.service" not in left, left
            assert f"{UNITS}/default.target.wants/orca.service" not in left, left
            assert f"removed {UNITS}/graphical-session.target.wants/orca.service -> {gone}: its target is gone" in journal, journal
            assert f"removed {UNITS}/default.target.wants/orca.service -> {share}: the screen reader is off" in journal, journal
            assert left.get(f"{UNITS}/rime-test.target.wants/orca.service") == "/home/rime/my-orca.service", left
            assert left.get(f"{UNITS}/rime-test2.target.wants/orca.service") == NOT_ORCA, left
            machine.fail(ORCA)
            logout()
      ''
      + lib.optionalString (id == "cosmic") ''

        def plant(top=True):
            """A fresh home with the laptop's state: the key on in the user's own database, GNOME's wants link to
            the system's Orca build, and (top) the link that replaces the system's unit."""
            fresh_home()
            share = current_orca() + "/share/systemd/user/orca.service"
            machine.succeed(
                "install -d -o rime -g users /home/rime/.config/dconf /tmp/rime-kf",
                "printf '[org/gnome/desktop/a11y/applications]\\nscreen-reader-enabled=true\\n' > /tmp/rime-kf/00-reader",
                "dconf compile /home/rime/.config/dconf/user /tmp/rime-kf",
                "chown rime:users /home/rime/.config/dconf/user",
                f"install -d -o rime -g users {UNITS} {UNITS}/graphical-session.target.wants",
                f"ln -s {share} {UNITS}/graphical-session.target.wants/orca.service",
                f"chown -h rime:users {UNITS}/graphical-session.target.wants/orca.service",
            )
            if top:
                machine.succeed(f"ln -s {share} {UNITS}/orca.service", f"chown -h rime:users {UNITS}/orca.service")
            assert key() == "true", key()

        with subtest("the laptop's state before the first COSMIC login: the key on, GNOME's two links"):
            plant()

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
            logout()

        with subtest("the user manager outlives a Hyprland session that had Rime's reader on: COSMIC starts clean"):
            # The key on and GNOME's wants link, so graphical-session.target asks for orca.service at each login.
            plant(top=False)
            login("hyprland", "Hyprland")
            assert unit("Result") == "exec-condition", unit("Result")
            machine.fail(ORCA)
            sid = seat_session()
            mgr = machine.succeed("systemctl show -p MainPID --value user@1000.service").strip()
            keybind()
            machine.wait_until_succeeds(ORCA, timeout=60)
            machine.wait_until_succeeds(as_user("systemctl --user is-active orca.service"), timeout=60)
            assert manager_env().get("RIME_SCREEN_READER") == sid, (manager_env().get("RIME_SCREEN_READER"), sid)
            # The session ends with the reader still on; logind keeps the user manager.
            machine.succeed(f"loginctl terminate-session {sid}")
            machine.wait_until_fails(running("Hyprland"), timeout=60)
            # Orca exits by itself when its display goes (measured: "Error reading events from display"); the unit's
            # restart, if any, is skipped by its condition. The asking goes when the watcher sees the session end.
            machine.wait_until_fails(ORCA, timeout=60)
            wait_asking_gone()
            print(machine.succeed("journalctl -b --no-pager -o cat -t rime-screen-reader-session || true"))
            print("orca.service:", unit("ActiveState"), unit("Result"), "NRestarts", unit("NRestarts"))
            login("cosmic", "cosmic-comp")
            assert machine.succeed("systemctl show -p MainPID --value user@1000.service").strip() == mgr, "a new user manager"
            # COSMIC runs its own reader (the key says on), and orca.service does not run beside it. (Its Result is
            # not asserted here: it keeps whatever ended the unit last, here orca's own exit when Hyprland's display
            # went, which the watcher's stop overtook before any restart.)
            first = machine.succeed(ORCA).split()
            machine.sleep(10)
            again = machine.succeed(ORCA).split()
            print("orca pids:", first, "then", again, "orca.service:", unit("ActiveState"), unit("Result"), "NRestarts", unit("NRestarts"))
            assert len(again) == 1 and first == again, f"orca is not one steady process: {first} then {again}"
            assert unit("ActiveState") != "active", unit("ActiveState")
            # Asked in the name of the session that has ended (what a manager kept the asking as before this check):
            # orca.service does not start beside COSMIC's.
            machine.succeed(user(f"systemctl --user set-environment RIME_SCREEN_READER={sid}"))
            machine.succeed(user("systemctl --user start orca.service"))
            machine.sleep(5)
            assert machine.succeed(ORCA).split() == first, machine.succeed("ps -u rime -o pid=,args= | grep -i orca")
            assert unit("ActiveState") != "active", unit("ActiveState")
            assert unit("Result") == "exec-condition", unit("Result")
            print(machine.succeed("journalctl -b --no-pager -o cat _SYSTEMD_USER_UNIT=orca.service | tail -n 5"))
      '';
    };

  mk = id: muts: test { inherit id; } // { mutants = lib.genAttrs muts (m: test { inherit id; mutant = m; }); };
in
{
  desktops-screen-reader-gnome = mk "gnome" [ "no-condition" "no-repair" "polling" "watcher-fails-closed" "condition-fails-closed" ];
  desktops-screen-reader-kde = mk "kde" [ "gnome-only" ];
  desktops-screen-reader-cosmic = mk "cosmic" [ "no-condition" "unbound" "no-watcher" ];
}
