# COSMIC's logout ends the session promptly, every time (docs/nixos/desktops.md §12.19).
#
#   desktops-cosmic-logout   COSMIC on the shipped profile; ROUNDS logins through rime-greet, each followed by
#       `loginctl terminate-user`. Every round's time until no process of the user is left is measured and
#       printed; the check fails if any round took more than LIMIT seconds. A round is waited out
#       (systemd's stop timeout ends a hang at 90 s), so one run counts every hang instead of stopping at the first.
#
#   passthru.diag   the same with strace on cosmic-settings-daemon (signals, execve, exit) and inotifywait on the
#                   user's ~/.config and ~/.local from login to the end of the session, printed
#                   for every round. Never asserted: it is for finding why a logout hangs.
#
# Mutants (passthru.mutants; each must FAIL):
#   hang        a user service that ignores SIGTERM and SIGHUP, with no stop timeout
#   unpatched   COSMIC's settings daemon without Rime's logout patch. It hangs by chance: 6 of 30 rounds in three
#               runs (one, three and two per run), 5 of 29 with the COSMIC accent theme §12.17 took out. Sending the
#               daemon SIGHUP 50 ms before terminate-user did not make it hang more often (1 of 5 rounds), so the order
#               is left to the logout.
{ pkgs, self }:

let
  inherit (pkgs) lib;
  rounds = 10;
  # What it catches is the hang: the daemon outliving the session until systemd's stop timeout kills it, 90 s after
  # terminate-user (measured 90.3 to 91.5 s). A logout that ends is far below that: up to 22.5 s on an AMD laptop
  # (systemd --user waiting on the kernel's cgroup lock), 10.1 s on an Intel one, 5.8 to 18.4 s on hosted runners
  # (Nix runs 50385083007 and 50432468891). A round fails above 60 s: every hang, and 2.7 times the slowest logout
  # measured. Only terminate-user is tested, not a logout from COSMIC's own menu.
  limit = 60;

  extra = {
    # COSMIC's settings daemon without Rime's logout patch (nix/desktops). mkAfter: after Rime's overlay.
    unpatched = { lib, ... }: {
      nixpkgs.overlays = lib.mkAfter [
        (_final: prev: { cosmic-settings-daemon = prev.cosmic-settings-daemon.passthru.unpatched; })
      ];
    };
    diag = { pkgs, ... }: {
      environment.systemPackages = [ pkgs.strace pkgs.inotify-tools ];
    };
    # A user service that ignores SIGTERM and SIGHUP and has no stop timeout: the session does not end. (An XDG
    # autostart program doing the same did not fail desktops-look-gnome: measured once, why not was not looked into.)
    hang = {
      systemd.user.services.rime-test-hang = {
        wantedBy = [ "default.target" ];
        script = "trap '' TERM HUP; exec sleep infinity";
        serviceConfig.TimeoutStopSec = "infinity";
      };
    };
  };

  logoutTest = { name, modules ? [ ], diag ? false }:
    pkgs.testers.runNixOSTest {
      name = "rime-desktops-cosmic-logout" + lib.optionalString (name != "") "-${name}";
      node.pkgsReadOnly = false;
      globalTimeout = 2 * 3600;

      nodes.machine = { lib, ... }: {
        imports = [ self.nixosModules.default ../hosts/profile.nix ] ++ modules;
        rime.gaming.enable = lib.mkForce false;
        rime.desktops.cosmic.enable = true;

        users.users.rime = {
          isNormalUser = true;
          uid = 1000;
          initialPassword = "rime";
          extraGroups = [ "wheel" "video" "audio" "networkmanager" ];
        };

        virtualisation = {
          memorySize = 4096;
          cores = 4;
          qemu.options = [ "-vga none" "-device virtio-gpu-pci,xres=1920,yres=1080" ];
        };
        environment.sessionVariables = {
          WLR_RENDERER = "pixman";
          QT_QUICK_BACKEND = "software";
        };
        systemd.services.rime-flathub-setup.enable = lib.mkForce false;
        systemd.timers.rime-update-check.enable = lib.mkForce false;
        systemd.tmpfiles.rules = [ "f+ /var/lib/rime-greet/last-session 0644 greetd greetd - cosmic" ];
      };

      testScript = ''
        import time

        ROUNDS = ${toString rounds}
        LIMIT = ${toString limit}
        DIAG = ${if diag then "True" else "False"}

        def running(proc):
            return f"pgrep -u rime -f -- '^([^ ]*/)?\\.?{proc}(-wrapped)?( |$)'"

        def greeter_up():
            machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=120)
            machine.sleep(8)

        def login(tag):
            print(f"round {tag}: last-session before the login:", machine.succeed("cat /var/lib/rime-greet/last-session 2>&1 || true"))
            machine.send_chars("rime\n")
            machine.sleep(2)
            machine.send_chars("rime\n")
            try:
                machine.wait_until_succeeds(running("cosmic-comp"), timeout=150)
                machine.wait_until_succeeds(running("cosmic-panel"), timeout=120)
            except Exception:
                machine.screenshot(f"login-failed-{tag}")
                print("login failed:", machine.succeed("loginctl list-sessions; ps -eo user:10,pid,stat,comm | grep -v ' \\[' | tail -n 60;"
                                                       " journalctl -b --no-pager -n 80 -u greetd || true; cat /var/lib/rime-greet/last-session;"
                                                       " journalctl -b --no-pager -q _UID=995 | grep -iv dbus | tail -n 60 || true"))
                raise

        def daemon_pid():
            # By its full command line: comm truncates to 15 characters, and "cosmic-settings" is also the Settings app.
            return machine.succeed(running("cosmic-settings-daemon") + " || true").split()

        start_all()
        machine.wait_for_unit("multi-user.target")
        machine.wait_for_unit("greetd.service")
        greeter_up()

        times = []
        daemons = []
        for i in range(1, ROUNDS + 1):
            with subtest(f"round {i}: a COSMIC login, then terminate-user"):
                login(i)
                if DIAG:
                    machine.succeed(
                        "systemd-run --unit=rime-ino-%d inotifywait -m -r --timefmt %%s --format '%%T %%e %%w%%f'"
                        " -o /tmp/ino-%d.log /home/rime/.config /home/rime/.local" % (i, i))
                # Autostart entries, the settings daemon, the panel. And past rime-session-watchdog's 45 s grace: a
                # shorter session counts as a failed start, and after three the greeter preselects Rime Safe Graphics
                # (measured: round 4, 6 or 10 then logged in to it).
                machine.sleep(50)
                pids = daemon_pid()
                print(f"round {i}: cosmic-settings-daemon {pids}")
                daemons.append(pids)
                if DIAG and pids:
                    machine.succeed(f"systemd-run --unit=rime-strace-{i} strace -f -tt -e trace=execve,exit_group"
                                    f" -e signal=all -o /tmp/strace-{i}.log -p {pids[0]}")
                    machine.sleep(2)
                    print(machine.succeed(f"date +%s.%N; cat /proc/{pids[0]}/stat | cut -d' ' -f14,15; ls /proc/{pids[0]}/task | tr '\\n' ' '"))
                t0 = time.monotonic()
                machine.succeed("loginctl terminate-user rime")
                try:
                    machine.wait_until_fails("pgrep -u rime", timeout=LIMIT)
                except Exception:
                    print(f"round {i}: still running {LIMIT} s after terminate-user:", machine.succeed(
                        "ps -u rime -o pid=,ppid=,stat=,wchan:32=,cgroup:70=,args= | cut -c1-220 || true; systemctl list-jobs || true"))
                    machine.wait_until_fails("pgrep -u rime", timeout=150)
                took = time.monotonic() - t0
                times.append(took)
                print(f"round {i}: the session ended {took:.1f} s after terminate-user")
                if DIAG:
                    machine.execute(f"systemctl stop rime-ino-{i} rime-strace-{i}")
                    print(f"round {i} strace:", machine.succeed(f"grep -v -e '<unfinished' -e 'resumed>' /tmp/strace-{i}.log | tail -n 40 || true"))
                    print(f"round {i} inotify:", machine.succeed(f"grep -v -e ' OPEN' -e ' ACCESS' -e 'CLOSE_NOWRITE' /tmp/ino-{i}.log | tail -n 60 || true"))
                greeter_up()

        assert all(daemon for daemon in daemons), f"no cosmic-settings-daemon in some round: {daemons}"
        slow = [(i + 1, round(t, 1)) for i, t in enumerate(times) if t > LIMIT]
        print("logout times (s):", [round(t, 1) for t in times])
        assert not slow, f"{len(slow)} of {ROUNDS} logouts took more than {LIMIT} s (round, s): {slow}"
      '';
    };

  base = logoutTest { name = ""; };
in
{
  desktops-cosmic-logout = base // {
    diag = logoutTest { name = "diag"; modules = [ extra.diag ]; diag = true; };
    mutants = {
      hang = logoutTest { name = "mutant-hang"; modules = [ extra.hang ]; };
      unpatched = logoutTest { name = "mutant-unpatched"; modules = [ extra.unpatched ]; };
    };
  };
}
