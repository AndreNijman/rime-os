# What a desktop starts behind a person's back, in a VM (docs/nixos/desktops.md §12.14).
#
#   desktops-background-{gnome,kde,cosmic}   the release's plain-<desktop> system (the shipped profile, as
#       checks.desktops-typing builds it). A first login through rime-greet with the typed password, then:
#     - a census of the first three minutes, printed: the user's processes (RSS, CPU time, command line), the
#       user slice's CPU-seconds and memory, and the journal lines at warning or worse in the first minute;
#     - KDE: no Baloo file indexer (baloo_file, baloo_file_extractor) and nothing of Akonadi (akonadi_*,
#       its MariaDB) runs 60 s after the login or at three minutes; Akonadi is still installed for KMail and
#       Kontact and starts when asked (`akonadictl start`); Baloo's indexing default reads off
#       (/etc/xdg/baloofilerc). Then a user who turns indexing on in their own baloofilerc gets the indexer at the
#       next login.
#     - GNOME and COSMIC: no software store (gnome-software, cosmic-store; Rime leaves both out, Flathub and
#       `rime install` are the stores) runs 60 s after the login or at three minutes, and no packagekitd runs at
#       three minutes. Nothing else is turned off there; desktops.md §12.14 says why.
#
# Mutants (passthru.mutants; each must FAIL):
#   kde    merkuro    nixpkgs' default back: Merkuro installed with Plasma (its tray widget starts Akonadi)
#          baloo-on   Rime's /etc/xdg/baloofilerc gone (Baloo's own default: index the whole home)
#   gnome  software   GNOME Software installed and PackageKit on, as GNOME ships elsewhere
# COSMIC has no mutant: cosmic-store ships no autostart entry, user unit or D-Bus service (measured in the pinned
# package), so putting it back starts nothing. The COSMIC assertion guards against a later default doing so.
{ pkgs, self }:

let
  inherit (pkgs) lib;

  desktops = {
    gnome = { session = "gnome"; process = "gnome-shell"; store = "gnome-software"; };
    kde = { session = "plasma"; process = "plasmashell"; store = null; };
    cosmic = { session = "cosmic"; process = "cosmic-comp"; store = "cosmic-store"; };
  };

  mutantModules = {
    merkuro = { lib, ... }: { programs.kde-pim.merkuro = lib.mkForce true; };
    baloo-on = { lib, ... }: { environment.etc."xdg/baloofilerc".enable = lib.mkForce false; };
    software = { lib, pkgs, ... }: {
      environment.gnome.excludePackages = lib.mkForce [ pkgs.gnome-tour pkgs.epiphany ];
      services.packagekit.enable = true;
    };
  };

  backgroundTest = { id, mutant ? null }:
    let d = desktops.${id}; in
    pkgs.testers.runNixOSTest {
      name = "rime-desktops-background-${id}" + lib.optionalString (mutant != null) "-mutant-${mutant}";
      node.pkgsReadOnly = false;

      nodes.machine = { lib, ... }: {
        # The release's system, as checks.desktops-typing builds it.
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
        environment.etc."xdg/plasma-workspace/env/rime-test-qtquick.sh".text = "unset QT_QUICK_BACKEND\n";
        systemd.services.rime-flathub-setup.enable = lib.mkForce false;
        systemd.timers.rime-update-check.enable = lib.mkForce false;
        systemd.tmpfiles.rules = [ "f+ /var/lib/rime-greet/last-session 0644 greetd greetd - ${d.session}" ];
      };

      testScript = ''
        import re, shlex

        ID = "${id}"
        PROCESS = "${d.process}"

        def user(cmd):
            env = "export XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus; "
            return "su - rime -c " + shlex.quote(env + cmd)

        def running(proc):
            return f"pgrep -u rime -f -- '^([^ ]*/)?\\.?{proc}(-wrapped)?( |$)'"

        def now():
            return int(machine.succeed("date +%s").strip())

        def seconds(t):
            """ps TIME ([[dd-]hh:]mm:ss) in seconds."""
            days, _, t = t.rpartition("-")
            parts = [int(x) for x in t.split(":")]
            while len(parts) < 3:
                parts.insert(0, 0)
            return (int(days) if days else 0) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]

        def processes():
            """[(pid, rss KiB, cpu s, command line)] of the user's processes."""
            out = machine.succeed("ps -u rime -o pid=,rss=,time=,args= --sort=-rss")
            procs = []
            for line in out.splitlines():
                f = line.split(None, 3)
                if len(f) == 4:
                    procs.append((int(f[0]), int(f[1]), seconds(f[2]), f[3]))
            return procs

        # Each background service by the command lines its processes run (wrappers included: .x-wrapped, and
        # ps shows argv[0], which a wrapper sets to the real name).
        SERVICES = {
            "Akonadi (akonadi_*, MariaDB, kalendarac)": r"akonadi|mariadbd|mysqld|kalendarac",
            "Baloo indexer": r"baloo_file",
            "KDE Connect": r"kdeconnect",
            "Discover notifier / PackageKit": r"[Dd]iscover|packagekit",
            "plasma-browser-integration": r"plasma-browser-integration",
            "xembedsniproxy": r"xembedsniproxy",
            "DrKonqi": r"drkonqi",
            "plasma-welcome": r"plasma-welcome",
            "kde-inotify-survey": r"kde-inotify-survey",
            "LocalSearch / TinySPARQL": r"localsearch|tracker|tinysparql",
            "Evolution Data Server": r"evolution|gnome-calendar|goa-daemon|goa-identity",
            "GNOME Software": r"gnome-software",
        }

        def census(tag, t_login):
            procs = processes()
            slice_ = "/sys/fs/cgroup/user.slice/user-1000.slice"
            cpu = int(machine.succeed(f"awk '/^usage_usec/{{print $2}}' {slice_}/cpu.stat").strip()) / 1e6
            mem = int(machine.succeed(f"cat {slice_}/memory.current").strip()) / 2**20
            warn = int(machine.succeed(
                f"journalctl -q -o cat _UID=1000 -p 0..4 --since @{t_login} --until @{t_login + 60} | wc -l").strip())
            lines = int(machine.succeed(
                f"journalctl -q -o cat _UID=1000 --since @{t_login} --until @{t_login + 60} | wc -l").strip())
            print(f"== census {tag} ({ID}), {now() - t_login} s after the login")
            print(f"   processes {len(procs)}, summed RSS {sum(p[1] for p in procs) / 1024:.0f} MiB, "
                  f"CPU time of live processes {sum(p[2] for p in procs)} s")
            print(f"   user slice: {cpu:.1f} CPU-seconds since the login, memory.current {mem:.0f} MiB")
            print(f"   journal, first minute: {warn} lines at warning or worse, {lines} lines in all")
            for name, rx in SERVICES.items():
                mine = [p for p in procs if re.search(rx, p[3])]
                if mine:
                    print(f"   {name}: {len(mine)} processes, {sum(p[1] for p in mine) / 1024:.0f} MiB RSS, "
                          f"{sum(p[2] for p in mine)} s CPU")
            for pid, rss, cpu_s, args in procs:
                print(f"   {pid:>7} {rss / 1024:>7.1f} MiB {cpu_s:>5} s  {args[:150]}")
            print(machine.succeed("ps -eo user=,rss=,time=,args= --sort=-rss | grep -vE '^(rime|greetd) ' | head -n 25 || true"))
            return procs

        def matching(rx):
            return [p for p in processes() if re.search(rx, p[3])]

        def login():
            machine.send_chars("rime\n")
            machine.sleep(2)
            machine.send_chars("rime\n")
            t = now()
            machine.wait_until_succeeds(running(PROCESS), timeout=300)
            return t

        machine.wait_for_unit("multi-user.target")
        machine.wait_for_unit("greetd.service")
        machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=120)
        machine.sleep(8)

        with subtest(f"a first login to {ID}: what runs in the first three minutes"):
            t_login = login()
            machine.sleep(max(0, t_login + 60 - now()))
            at60 = census("at 60 s", t_login)
            machine.screenshot(f"{ID}-background")
            machine.sleep(max(0, t_login + 180 - now()))
            at180 = census("at 180 s", t_login)
            print(machine.succeed("ls /etc/xdg/autostart/"))
            print(machine.succeed(
                f"journalctl -q _UID=1000 --since @{t_login} -o short-monotonic | grep -iE 'akonadi|kalendarac|baloo' | head -n 30 || true"))
      ''
      + lib.optionalString (d.store != null) ''

        with subtest("no software store and no PackageKit at login"):
            for tag, procs in (("60 s", at60), ("180 s", at180)):
                bad = [p[3][:120] for p in procs if re.search(r"${d.store}", p[3])]
                assert not bad, f"${d.store} runs {tag} after the login: {bad}"
            pk = machine.execute("pgrep -x packagekitd")[1].strip()
            assert not pk, f"packagekitd runs three minutes after the login (pid {pk})"
      ''
      + lib.optionalString (id == "kde") ''

        AKONADI = r"akonadi|mariadbd|mysqld|kalendarac"
        BALOO = r"baloo_file"

        with subtest("KDE: no file indexer and no Akonadi at login"):
            for tag, procs in (("60 s", at60), ("180 s", at180)):
                bad = [p[3][:120] for p in procs if re.search(AKONADI, p[3])]
                assert not bad, f"Akonadi runs {tag} after the login: {bad}"
                bad = [p[3][:120] for p in procs if re.search(BALOO, p[3])]
                assert not bad, f"Baloo's file indexer runs {tag} after the login: {bad}"

        with subtest("KDE: Akonadi is still there for KMail and Kontact, and starts when asked"):
            machine.succeed("command -v kmail kontact akonadictl")
            machine.succeed(user("akonadictl start"))
            machine.wait_until_succeeds(running("akonadiserver"), timeout=120)
            machine.succeed(user("akonadictl stop"))
            machine.wait_until_fails(running("akonadiserver"), timeout=120)

        with subtest("KDE: Baloo's indexing default reads off, and balooctl6 says so"):
            got = machine.succeed(user("kreadconfig6 --file baloofilerc --group 'Basic Settings' --key Indexing-Enabled")).strip()
            print("Indexing-Enabled:", repr(got))
            assert got == "false", f"Baloo's indexing default is {got!r}"
            print(machine.succeed(user("balooctl6 status 2>&1 || true")))

        with subtest("KDE: a user who turns indexing on gets the indexer at the next login"):
            machine.succeed(
                "install -d -o rime -g users /home/rime/.config",
                "printf '[Basic Settings]\\nIndexing-Enabled=true\\n' > /home/rime/.config/baloofilerc",
                "chown rime:users /home/rime/.config/baloofilerc",
            )
            got = machine.succeed(user("kreadconfig6 --file baloofilerc --group 'Basic Settings' --key Indexing-Enabled")).strip()
            assert got == "true", f"the user's own baloofilerc did not win: {got!r}"
            machine.succeed("loginctl terminate-user rime")
            machine.wait_until_fails("pgrep -u rime", timeout=60)
            machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=120)
            machine.sleep(8)
            login()
            machine.wait_until_succeeds(running("baloo_file"), timeout=120)
            print(machine.succeed(user("balooctl6 status 2>&1 || true")))
      '';
    };

  mk = id: muts: backgroundTest { inherit id; } // { mutants = lib.genAttrs muts (m: backgroundTest { inherit id; mutant = m; }); };
in
{
  desktops-background-gnome = mk "gnome" [ "software" ];
  desktops-background-kde = mk "kde" [ "merkuro" "baloo-on" ];
  desktops-background-cosmic = mk "cosmic" [ ];
}
