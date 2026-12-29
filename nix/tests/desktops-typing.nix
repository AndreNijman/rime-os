# Typing and the default wallpaper in the other desktops, in a VM (docs/nixos/desktops.md §8.1).
#
#   desktops-typing-{gnome,kde,cosmic}   the release's plain-<desktop> system: the shipped profile
#   desktops-typing-gnome-gaming         (nix/hosts/profile.nix) with the variant's features as variants.nix states
#   desktops-typing-gnome-screen-reader  them; -gaming is plain-gaming-gnome. Logs in through rime-greet with the
#                                        typed password, then types where a person types:
#     - a GTK 4 text field on Wayland and the same field through Xwayland: "abc", Left, Left, Backspace, Right, "X",
#       End, then every printable ASCII character and Enter. The field must hold exactly "bXc" + the characters, and
#       Enter must activate it. Each key is sent once the window has seen the previous ones released (send_in_step).
#       The log names every character that did not arrive and every key press the window saw;
#     - the desktop's own terminal (GNOME Console, Konsole, COSMIC Terminal): a command that writes a file.
#     The login proves only that the greeter gets keys: under GNOME every key then goes through fcitx5 (GNOME Shell
#     talks to it as IBus), and an application can get none.
#   The first login starts no screen reader: screen-reader-enabled is not true, no orca runs, and the user's
#   ~/.config/systemd/user has no orca.service (checks.desktops-screen-reader-* for the rest).
#   -screen-reader: GNOME with the screen reader on the way a laptop had it before its first GNOME login
#     (screen-reader-enabled true in the user's dconf, GNOME's two orca.service links in the home): orca runs, and
#     every key above still arrives. Its journal lines are printed (that laptop's said "AT-SPI: Unable to open bus
#     connection").
#   GNOME also:
#     - kimpanel@kde.org and rime@rimeos.org are ACTIVE, and GNOME Shell owns org.kde.impanel (fcitx5's panel);
#     - with Pinyin switched on in fcitx5, "nihao" then Space commits 你好 (screenshot of the candidate window);
#     - org.gnome.desktop.background picture-uri and picture-uri-dark and org.gnome.desktop.screensaver picture-uri
#       are Rime's wallpaper, the file exists, and a wallpaper the user sets wins over it (and reset brings it back).
#   COSMIC also: the screen shows Rime's wallpaper (cosmic-bg's system default; nothing in the user's config).
#   GNOME and COSMIC compare a strip of the screenshot with the wallpaper scaled to the screen.
#   KDE: Plasma's wallpaper is recorded only (screenshot, appletsrc): Rime sets no Plasma default yet.
#
# Mutants (passthru.mutants; each must FAIL):
#   gnome   kimpanel-latest   kimpanel from pkgs.gnomeExtensions again (the build for GNOME 51: OUT OF DATE on 50)
#           nixos-wallpaper   a dconf database ahead of Rime's with nixpkgs' NixOS artwork values
#           slow-keys         a dconf database ahead of Rime's with Slow Keys on (keys must be held 300 ms)
#   kde     slow-keys         Plasma's Slow Keys on (/etc/xdg/kaccessrc)
#   cosmic  cosmic-wallpaper  cosmic-bg's own system default ahead of Rime's (unparseable, so the nebula shows)
{ pkgs, self }:

let
  inherit (pkgs) lib;

  # A GTK 4 window with one text field, the field focused. It records:
  #   argv[1]        the field's text, rewritten on every change (what the person sees in the field);
  #   argv[1].keys   one line per key press and per key release the window received, in the capture phase (before the
  #                  field or an input method sees it): "press|release keyval-name hardware-keycode";
  #   argv[1].enter  created when Enter activates the field;
  #   argv[1].ready  created once the window is shown with the field focused.
  probe =
    let
      py = pkgs.python3.withPackages (p: [ p.pygobject3 ]);
      typelibs = lib.makeSearchPath "lib/girepository-1.0" (with pkgs; [
        gtk4 glib.out pango.out gdk-pixbuf harfbuzz graphene gobject-introspection
      ]);
      script = pkgs.writeText "rime-typing-probe.py" ''
        import os
        import sys
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Gdk", "4.0")
        from gi.repository import Gdk, Gio, Gtk

        out = sys.argv[1]
        keys = open(out + ".keys", "w", buffering=1)

        def write(path, text):
            with open(path + ".tmp", "w") as f:
                f.write(text)
            os.replace(path + ".tmp", path)

        def activate(app):
            win = Gtk.ApplicationWindow(application=app, title="rime-typing-probe")
            win.set_default_size(900, 200)
            entry = Gtk.Entry()
            win.set_child(entry)

            ctl = Gtk.EventControllerKey()
            ctl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            def pressed(_c, kv, code, _state):
                keys.write(f"press {Gdk.keyval_name(kv)} {code}\n")
                return False

            def released(_c, kv, code, _state):
                keys.write(f"release {Gdk.keyval_name(kv)} {code}\n")

            ctl.connect("key-pressed", pressed)
            ctl.connect("key-released", released)
            win.add_controller(ctl)

            entry.connect("changed", lambda e: write(out, e.get_text()))
            entry.connect("activate", lambda e: write(out + ".enter", e.get_text()))
            win.present()
            entry.grab_focus()
            write(out + ".ready", "ready\n")

        app = Gtk.Application(application_id="org.rimeos.TypingProbe", flags=Gio.ApplicationFlags.NON_UNIQUE)
        app.connect("activate", activate)
        app.run([])
      '';
    in
    pkgs.runCommand "rime-typing-probe" { nativeBuildInputs = [ pkgs.makeWrapper ]; } ''
      makeWrapper ${py}/bin/python3 $out/bin/rime-typing-probe \
        --add-flags ${script} --prefix GI_TYPELIB_PATH : ${typelibs}
    '';

  desktops = {
    gnome = { session = "gnome"; process = "gnome-shell"; terminal = "kgx"; };
    kde = { session = "plasma"; process = "plasmashell"; terminal = "konsole"; };
    cosmic = { session = "cosmic"; process = "cosmic-comp"; terminal = "cosmic-term"; };
  };

  wallpaper = "/run/current-system/sw/share/backgrounds/rime/default.jpg";

  mutantModules = {
    kimpanel-latest = { pkgs, lib, ... }: { environment.systemPackages = [ (lib.hiPrio pkgs.gnomeExtensions.kimpanel) ]; };
    nixos-wallpaper = { pkgs, lib, ... }: {
      programs.dconf.profiles.user.databases = lib.mkBefore [
        {
          settings."org/gnome/desktop/background" = {
            picture-uri = "file://${pkgs.nixos-artwork.wallpapers.simple-blue.gnomeFilePath}";
            picture-uri-dark = "file://${pkgs.nixos-artwork.wallpapers.simple-dark-gray.gnomeFilePath}";
          };
          settings."org/gnome/desktop/screensaver".picture-uri =
            "file://${pkgs.nixos-artwork.wallpapers.simple-dark-gray.gnomeFilePath}";
        }
      ];
    };
    slow-keys = { lib, ... }: {
      programs.dconf.profiles.user.databases = lib.mkBefore [
        { settings."org/gnome/desktop/a11y/keyboard" = { enable = true; slowkeys-enable = true; }; }
      ];
      environment.etc."xdg/kaccessrc".text = "[Keyboard]\nSlowKeys=true\nSlowKeysDelay=300\n";
    };
    cosmic-wallpaper = { pkgs, lib, ... }: {
      environment.systemPackages = [
        (lib.setPrio (-20) (pkgs.runCommand "cosmic-bg-default" { } ''
          for m in Dark Light; do
            mkdir -p $out/share/cosmic/com.system76.CosmicBackground.$m/v1
            cp ${pkgs.cosmic-bg}/share/cosmic/com.system76.CosmicBackground.$m/v1/all $out/share/cosmic/com.system76.CosmicBackground.$m/v1/
          done
        ''))
      ];
    };
  };

  typingTest = { id, name, gaming, screenReader ? false, mutant ? null }:
    let d = desktops.${id}; in
    pkgs.testers.runNixOSTest {
      name = name + lib.optionalString (mutant != null) "-mutant-${mutant}";
      node.pkgsReadOnly = false;
      extraPythonPackages = p: [ p.pillow ];

      nodes.machine = { lib, pkgs, ... }: {
        # The release's system: the shipped profile (desktop, services, gaming, security, catalogue) with the
        # variant's features stated as nix/release/variants.nix states them.
        imports = [ self.nixosModules.default ../hosts/profile.nix ] ++ lib.optional (mutant != null) mutantModules.${mutant};
        rime.gaming.enable = lib.mkForce gaming;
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
        # checks.desktop's VM graphics knobs: the greeter's sway renders with pixman, Qt Quick in software; Plasma
        # reads its own environment scripts and gets its normal Qt Quick back (as checks.desktops-install).
        environment.sessionVariables = {
          WLR_RENDERER = "pixman";
          QT_QUICK_BACKEND = "software";
        };
        environment.etc."xdg/plasma-workspace/env/rime-test-qtquick.sh".text = "unset QT_QUICK_BACKEND\n";
        systemd.services.rime-flathub-setup.enable = lib.mkForce false;
        systemd.timers.rime-update-check.enable = lib.mkForce false;
        systemd.tmpfiles.rules = [ "f+ /var/lib/rime-greet/last-session 0644 greetd greetd - ${d.session}" ];
        environment.systemPackages = [ probe ];
      };

      testScript = ''
        import datetime
        import shlex

        ID = "${id}"
        PROCESS = "${d.process}"
        TERMINAL = "${d.terminal}"
        WALLPAPER = "${wallpaper}"

        def user(cmd):
            env = "export XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus; "
            return "su - rime -c " + shlex.quote(env + cmd)

        # The session's own display variables, as its user manager holds them (each desktop exports its own).
        SESSION = "env $(systemctl --user show-environment | grep -E '^(WAYLAND_DISPLAY|DISPLAY|XAUTHORITY)=')"
        X11 = SESSION + " GDK_BACKEND=x11"

        def running(proc):
            return f"pgrep -u rime -f -- '^([^ ]*/)?\\.?{proc}(-wrapped)?( |$)'"

        def environ_of(proc):
            pid = machine.succeed(running(proc) + " | head -n1").strip()
            return dict(l.split("=", 1) for l in machine.succeed(f"tr '\\0' '\\n' < /proc/{pid}/environ").splitlines() if "=" in l)

        def gsettings(key):
            return machine.succeed(user(f"gsettings get {key}")).strip()

        def shows_wallpaper(tag):
            """The screen shows Rime's wallpaper: a strip down the left edge, where no window is, matches the same
            strip of the image scaled to cover the screen (zoom, the default in both desktops) within 30 per channel.
            What the desktop draws, not what its configuration says."""
            from PIL import Image, ImageOps
            machine.screenshot(tag)
            machine.succeed(f"cp -L {WALLPAPER} /tmp/rime-wallpaper.jpg")  # the image, not the profile's symlink
            machine.copy_from_machine("/tmp/rime-wallpaper.jpg")
            shot = Image.open(machine.out_dir / f"{tag}.png").convert("RGB")
            ref = ImageOps.fit(Image.open(machine.out_dir / "rime-wallpaper.jpg").convert("RGB"), shot.size)
            box = (0, shot.size[1] // 8, shot.size[0] // 9, shot.size[1] * 7 // 8)
            def mean(im):
                px = list(im.crop(box).getdata())
                return [round(sum(p[i] for p in px) / len(px)) for i in range(3)]
            got, want = mean(shot), mean(ref)
            print(f"{tag}: the left strip's mean colour is {got}; Rime's wallpaper there is {want}")
            assert max(abs(a - b) for a, b in zip(got, want)) < 30, f"the screen does not show Rime's wallpaper: {got} vs {want}"

        machine.wait_for_unit("multi-user.target")
        machine.wait_for_unit("greetd.service")
        machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=120)
        machine.sleep(8)

        SCREEN_READER = ${if screenReader then "True" else "False"}
        KEY = "/org/gnome/desktop/a11y/applications/screen-reader-enabled"
        UNITS = "/home/rime/.config/systemd/user"
        ORCA = "pgrep -u rime -x 'orca|[.]orca-wrapped'"  # orca names itself "orca" (orca_bin.py set_process_name)

        def orca_links():
            out = machine.succeed(f"find {UNITS} -name orca.service -printf '%p\t%l\n' 2>/dev/null || true")
            return dict(l.split("\t", 1) for l in out.splitlines() if l)

        if SCREEN_READER:
            with subtest("before the first login: the screen reader on, as GNOME's switch and GNOME's enable leave it"):
                share = machine.succeed("dirname $(dirname $(readlink -f /run/current-system/sw/bin/orca))").strip() + "/share/systemd/user/orca.service"
                machine.succeed(
                    "install -d -o rime -g users /home/rime/.config /home/rime/.config/dconf /tmp/rime-kf",
                    "printf '[org/gnome/desktop/a11y/applications]\\nscreen-reader-enabled=true\\n' > /tmp/rime-kf/00-reader",
                    "dconf compile /home/rime/.config/dconf/user /tmp/rime-kf",
                    "chown rime:users /home/rime/.config/dconf/user",
                    f"install -d -o rime -g users {UNITS} {UNITS}/graphical-session.target.wants",
                    f"ln -s {share} {UNITS}/orca.service",
                    f"ln -s {share} {UNITS}/graphical-session.target.wants/orca.service",
                    f"chown -h rime:users {UNITS}/orca.service {UNITS}/graphical-session.target.wants/orca.service",
                )
                print("planted:", orca_links())

        with subtest(f"log in to {ID} through rime-greet, typing the password"):
            machine.send_chars("rime\n")
            machine.sleep(2)
            machine.send_chars("rime\n")
            machine.wait_until_succeeds(running(PROCESS), timeout=300)
            machine.wait_until_succeeds("ls /run/user/1000/wayland-*", timeout=120)
            machine.sleep(30)  # autostart entries, fcitx5, the panel
            machine.screenshot(f"{ID}-session")
            env = environ_of(PROCESS)
            print("session environment:", {k: v for k, v in sorted(env.items())
                                            if k.startswith(("XDG_", "GTK_IM", "QT_IM", "XMODIFIERS", "SDL_IM", "XKB_"))})
            print(machine.succeed(user("systemctl --user show-environment | grep -E '^(WAYLAND_DISPLAY|DISPLAY|XKB_|XMODIFIERS)'")))
            print(machine.succeed("ps -u rime -o pid,args --no-headers | cut -c1-160"))
            print(machine.succeed(user("busctl --user list --no-pager --no-legend | awk '{print $1, $3}' | grep -iE 'ibus|fcitx|impanel'")))
            print(machine.succeed("localectl status"))
            if ID == "gnome":
                for k in ("org.gnome.desktop.input-sources sources", "org.gnome.desktop.input-sources xkb-options",
                          "org.gnome.desktop.a11y.keyboard enable", "org.gnome.desktop.a11y.keyboard slowkeys-enable",
                          "org.gnome.desktop.a11y.keyboard bouncekeys-enable", "org.gnome.desktop.a11y.keyboard stickykeys-enable",
                          "org.gnome.desktop.a11y.applications screen-keyboard-enabled"):
                    print(k, "=", gsettings(k))

        with subtest("the screen reader: " + ("on, as it was asked for" if SCREEN_READER else "off at the first login")):
            # Read through the session's dconf profile: COSMIC's (DCONF_PROFILE, start-cosmic) keeps its own writable
            # database over the user's, and at-spi-bus-launcher stores ScreenReaderEnabled in the first.
            k = machine.succeed(user(f"env $(systemctl --user show-environment | grep ^DCONF_PROFILE=) dconf read {KEY}")).strip()
            procs = machine.succeed("ps -u rime -o pid=,args= | grep -i -e orca -e speech-dispatcher || true")
            print(f"screen-reader-enabled={k!r}; orca links {orca_links()}; processes:\n{procs}")
            if SCREEN_READER:
                machine.wait_until_succeeds(ORCA, timeout=60)
                print(machine.succeed(user("systemctl --user status orca.service --no-pager 2>&1 | head -n 15 || true")))
                print(machine.succeed("journalctl -b --no-pager -o cat _SYSTEMD_USER_UNIT=orca.service | tail -n 40 || true"))
                print(machine.succeed(user("busctl --user get-property org.a11y.Bus /org/a11y/bus org.a11y.Status IsEnabled")))
            else:
                assert k != "true", f"screen-reader-enabled is {k!r} at the first login"
                if ID == "cosmic":  # at-spi2-core 2.62 has it only where Rime puts it back (nix/desktops/default.nix)
                    status = machine.succeed(user("busctl --user get-property org.a11y.Bus /org/a11y/bus org.a11y.Status ScreenReaderEnabled")).strip()
                    print("org.a11y.Status ScreenReaderEnabled:", status)
                    assert status == "b false", status
                machine.fail(ORCA)
                assert orca_links() == {}, orca_links()

        # Every printable ASCII character, after an edit with the arrows and Backspace: "abc", Left, Left, Backspace
        # (removes the a), Right, "X", End gives "bXc".
        PRINTABLE = "".join(chr(c) for c in range(0x20, 0x7F))
        EXPECTED = "bXc" + PRINTABLE

        OVERVIEW = user("busctl --user get-property org.gnome.Shell /org/gnome/Shell org.gnome.Shell OverviewActive")

        def leave_overview():
            """GNOME opens its overview at login and it keeps the keyboard: a window started from outside the shell does
            not take it (measured: everything typed went into the overview's search). Escape clears the search, then
            closes the overview, as it does for a person."""
            if ID != "gnome":
                return
            for _ in range(4):
                if machine.succeed(OVERVIEW).strip() == "b false":
                    return
                machine.send_key("esc")
                machine.sleep(2)
            raise Exception("GNOME's overview did not close on Escape: " + machine.succeed(OVERVIEW))

        def open_probe(path, env):
            leave_overview()
            machine.succeed(f"rm -f {path} {path}.ready {path}.keys {path}.enter")
            unit = "rime-typing-" + path.rsplit("/", 1)[1]
            machine.succeed(user(f"{env} systemd-run --user --scope --unit {unit} rime-typing-probe {path} >{path}.log 2>&1 &"))
            machine.wait_until_succeeds(f"test -e {path}.ready", timeout=60)
            machine.sleep(5)
            return unit

        from test_driver.machine import CHAR_TO_KEY

        def send_in_step(path, keys):
            """Send each key (the driver's names: "a", "shift-a", "left") only once the window has seen every key
            sent before it released. The driver's sendkey presses a key's modifiers and the key, holds them 100 ms and
            releases them, 10 ms before the next; on a loaded runner the compositor then got them in bursts and applied
            a modifier to the wrong key (COSMIC: Shift from "X" on the Right before it, so "b" was selected and
            replaced: "Xc" for "bXc"). Waiting for the releases makes each key reach the field on its own, as a
            person's do; what is asserted about the field is unchanged. A key the window never sees (the slow-keys
            mutants) stops the waiting after 10 s, and the rest is sent as before, so a dropped key still fails."""
            sent = 0
            waiting = True
            for k in keys:
                machine.send_key(k, log=False)
                sent += len(k.split("-"))  # "shift-a": Shift and A, each pressed and released
                if not waiting:
                    continue
                rc, _ = machine.execute(f"timeout 10 sh -c 'until [ \"$(grep -c ^release {path}.keys)\" -ge {sent} ]; do sleep 0.02; done'")
                if rc != 0:
                    waiting = False
                    print(f"{path}: the window did not see {k!r} released within 10 s; the rest is sent without waiting")

        def type_round(path, env=SESSION):
            """Open the probe, type, and return (field text, text at Enter or None, keys the window saw)."""
            unit = open_probe(path, env)
            keys = ([CHAR_TO_KEY.get(c, c) for c in "abc"] + ["left", "left", "backspace", "right", CHAR_TO_KEY["X"], "end"]
                    + [CHAR_TO_KEY.get(c, c) for c in PRINTABLE])
            with machine.nested(f"typing {len(keys)} keys, each once the window has seen the one before released"):
                send_in_step(path, keys)
            machine.sleep(2)
            machine.send_key("ret")
            machine.sleep(5)
            machine.screenshot(f"{ID}-{unit}")
            text = machine.execute(f"cat {path}")[1]
            rc, at_enter = machine.execute(f"cat {path}.enter")
            keys = [l.split()[1] for l in machine.execute(f"cat {path}.keys")[1].splitlines() if l.startswith("press ")]
            machine.succeed(user(f"systemctl --user stop {unit}.scope"))
            missing = "".join(c for c in EXPECTED if c not in text)
            print(f"{path}: the field has {text!r}")
            print(f"{path}: expected   {EXPECTED!r}")
            print(f"{path}: characters that never arrived: {missing!r}; Enter {'activated' if rc == 0 else 'did NOT activate'}")
            print(f"{path}: {len(keys)} key presses reached the window: {' '.join(keys)}")
            return text, (at_enter if rc == 0 else None)

        with subtest("a GTK 4 text field (Wayland) gets every printable character, Backspace, the arrows and Enter"):
            got, at_enter = type_round("/tmp/typed-gtk")
            assert got == EXPECTED, f"the GTK 4 field got {got!r}, not {EXPECTED!r}"
            assert at_enter == EXPECTED, f"Enter did not activate the GTK 4 field with the typed text: {at_enter!r}"

        with subtest("the same field through Xwayland (an X11 client: games, Steam, older apps)"):
            got, at_enter = type_round("/tmp/typed-x11", env=X11)
            assert got == EXPECTED, f"the Xwayland field got {got!r}, not {EXPECTED!r}"
            assert at_enter == EXPECTED, f"Enter did not activate the Xwayland field with the typed text: {at_enter!r}"

        with subtest(f"the desktop's terminal ({TERMINAL}) gets what is typed"):
            leave_overview()
            machine.succeed("rm -f /tmp/typed-term")
            machine.succeed(user(f"{SESSION} systemd-run --user --scope --unit rime-typing-term {TERMINAL} >/tmp/term.log 2>&1 &"))
            machine.sleep(15)
            # Enter first: in GNOME Console the greeting's terminal queries (rime-term-graphics: CSI 14 t, DA1) were
            # answered after its 35 ms deadline in this VM, and the late replies ("480;720t61;1;21;22;28c") sat in
            # the first prompt's input line. That is the greeting's, not the keyboard's: an empty Enter runs it as its
            # own failed command, and what is typed next is a line of its own.
            machine.send_chars("\n")
            machine.sleep(2)
            # At a person's pace, 60 ms a key, not the driver's 10 ms: a defect of cosmic-term under fast typing, not a
            # slow VM. At 10 ms COSMIC 1.12's wrote "typed-in-terminaL" or "typed-in-terminAL" in 3 of 60 lines. The
            # reading that fits (not proven in its source): running behind, it applies the Shift of the ">" two keys
            # later to letters still waiting. The fields above keep 10 ms.
            machine.send_chars("echo typed-in-terminal > /tmp/typed-term\n", delay=datetime.timedelta(milliseconds=60))
            machine.sleep(5)
            machine.screenshot(f"{ID}-terminal")
            machine.wait_until_succeeds("test -e /tmp/typed-term", timeout=30)
            got = machine.succeed("cat /tmp/typed-term").strip()
            assert got == "typed-in-terminal", f"the terminal got {got!r}"
            # Konsole moves itself into a scope of its own (app-org.kde.konsole-<pid>.scope), leaving the test's empty.
            rc, _ = machine.execute(user("systemctl --user is-active -q rime-typing-term.scope"))
            machine.succeed(user("systemctl --user stop " + ("rime-typing-term.scope" if rc == 0 else f"'app-*{TERMINAL}*.scope'")))
      ''
      + lib.optionalString (id == "gnome") ''

        with subtest("fcitx5's panel in GNOME: kimpanel is ACTIVE and GNOME Shell owns org.kde.impanel"):
            for uuid in ("kimpanel@kde.org", "rime@rimeos.org"):
                info = machine.succeed(user(f"gnome-extensions info {uuid}"))
                print(info)
                assert "State: ACTIVE" in info, f"{uuid} is not active: {info}"
            owner = machine.succeed(user("busctl --user status org.kde.impanel | grep -E '^(PID|Comm)='"))
            print(owner)
            shell_pid = machine.succeed(running(PROCESS) + " | head -n1").strip()
            assert f"PID={shell_pid}" in owner, f"org.kde.impanel is not GNOME Shell's ({shell_pid}): {owner}"

        with subtest("Pinyin in GNOME: the candidate window shows and Space commits the first candidate"):
            # fcitx5's group as a person who uses Pinyin has it. fcitx5 saves its profile as it exits, so it is stopped
            # (and gone) before the file is written, then started again to read it.
            machine.succeed(user("fcitx5-remote -e"))
            machine.wait_until_fails("pgrep -u rime fcitx5", timeout=30)
            machine.succeed(
                "install -d -o rime -g users /home/rime/.config/fcitx5",
                "printf '[Groups/0]\\nName=Default\\nDefault Layout=us\\nDefaultIM=pinyin\\n\\n"
                "[Groups/0/Items/0]\\nName=keyboard-us\\nLayout=\\n\\n[Groups/0/Items/1]\\nName=pinyin\\nLayout=\\n\\n"
                "[GroupOrder]\\n0=Default\\n' > /home/rime/.config/fcitx5/profile",
                "chown rime:users /home/rime/.config/fcitx5/profile",
            )
            machine.succeed(user(f"{SESSION} systemd-run --user --scope --unit rime-typing-fcitx5 fcitx5 -d -r >/tmp/fcitx5.log 2>&1"))
            machine.wait_until_succeeds(user("busctl --user status org.freedesktop.IBus"), timeout=60)
            # GNOME Shell takes up the new owner of org.freedesktop.IBus and gives the next focused window an input
            # context there (measured: a window that took focus a second after fcitx5 started had none, and
            # fcitx5-remote had nothing to switch). fcitx5-remote switches the focused context's method.
            machine.sleep(10)
            unit = open_probe("/tmp/typed-pinyin", SESSION)
            for _ in range(30):
                rc, out = machine.execute(user("fcitx5-remote -s pinyin; fcitx5-remote; fcitx5-remote -n"))
                if out.split()[-1:] == ["pinyin"]:
                    break
                machine.sleep(2)
            print("fcitx5-remote state, method:", out.split())
            assert out.split()[-1:] == ["pinyin"], f"fcitx5 did not switch the field to Pinyin: {out!r}"
            machine.send_chars("nihao")
            machine.sleep(3)
            machine.screenshot("gnome-pinyin-candidates")
            machine.send_chars(" ")
            machine.sleep(3)
            got = machine.execute("cat /tmp/typed-pinyin")[1]
            print("Pinyin nihao + Space:", repr(got))
            assert got == "你好", f"Pinyin committed {got!r}"
            machine.succeed(user(f"systemctl --user stop {unit}.scope"))

        with subtest("Rime's wallpaper is GNOME's default, light and dark and on the lock screen; the user's choice wins"):
            uri = f"'file://{WALLPAPER}'"
            for k in ("org.gnome.desktop.background picture-uri", "org.gnome.desktop.background picture-uri-dark",
                      "org.gnome.desktop.screensaver picture-uri"):
                v = gsettings(k)
                print(k, "=", v)
                assert v == uri, f"{k} is {v}, not {uri}"
            machine.succeed(f"test -s {WALLPAPER}")
            shows_wallpaper("gnome-wallpaper")
            mine = "'file:///home/rime/my-wallpaper.jpg'"
            machine.succeed(user(f"gsettings set org.gnome.desktop.background picture-uri {mine}"))
            assert gsettings("org.gnome.desktop.background picture-uri") == mine
            machine.succeed(user("gsettings reset org.gnome.desktop.background picture-uri"))
            assert gsettings("org.gnome.desktop.background picture-uri") == uri
      ''
      + lib.optionalString (id == "cosmic") ''

        with subtest("Rime's wallpaper is what COSMIC shows by default (cosmic-bg's system default)"):
            sysdefault = "/run/current-system/sw/share/cosmic/com.system76.CosmicBackground.Dark/v1/all"
            print(machine.succeed(f"cat {sysdefault}"))
            machine.succeed(f"test -s {WALLPAPER}")
            # Nothing of the user's names a wallpaper: what shows is the system default.
            machine.fail("grep -rs 'source:' /home/rime/.config/cosmic/ --include=all | grep CosmicBackground")
            shows_wallpaper("cosmic-wallpaper")
      ''
      + lib.optionalString (id == "kde") ''

        with subtest("Plasma's wallpaper (recorded: Rime sets no Plasma default)"):
            print(machine.succeed("grep -s -E '^Image=' /home/rime/.config/plasma-org.kde.plasma.desktop-appletsrc /home/rime/.config/kscreenlockerrc || true"))
            machine.screenshot("kde-wallpaper")
      '';
    };

  mk = id: name: gaming: muts:
    typingTest { inherit id name gaming; } // { mutants = lib.genAttrs muts (m: typingTest { inherit id name gaming; mutant = m; }); };
in
{
  desktops-typing-gnome = mk "gnome" "rime-desktops-typing-gnome" false [ "kimpanel-latest" "nixos-wallpaper" "slow-keys" ];
  desktops-typing-gnome-gaming = mk "gnome" "rime-desktops-typing-gnome-gaming" true [ ];
  desktops-typing-gnome-screen-reader =
    typingTest { id = "gnome"; name = "rime-desktops-typing-gnome-screen-reader"; gaming = false; screenReader = true; };
  desktops-typing-kde = mk "kde" "rime-desktops-typing-kde" false [ "slow-keys" ];
  desktops-typing-cosmic = mk "cosmic" "rime-desktops-typing-cosmic" false [ "cosmic-wallpaper" ];
}
