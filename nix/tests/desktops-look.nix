# Rime's look and the keypad in the other desktops, in a VM (docs/nixos/desktops.md §12.17, §12.18).
#
#   desktops-look-{gnome,kde,cosmic}   one desktop on the shipped profile, and a user whose home is empty. A first
#       login through rime-greet with the typed password, then every value read the way an app reads it, in the
#       session's own environment:
#     - the portal (org.freedesktop.portal.Settings ReadOne, what a Flatpak app asks): org.freedesktop.appearance
#       color-scheme is prefer-dark (1); accent-color is GNOME's blue in GNOME (look.nix gnomeAccent: GNOME offers a
#       fixed set), Plasma's selection colour derived from Rime Blue in Plasma, COSMIC's own accent in COSMIC (its
#       theme files are COSMIC's, none of Rime's);
#     - a Qt 6 app (PyQt6, desktops-look-probe.py): the palette's window colour is dark;
#     - a GTK 3 app: the theme's window colour is dark;
#     - a GTK 4 app with libadwaita: AdwStyleManager is dark, and in GNOME and Plasma its accent is blue (the member
#       of libadwaita's fixed set it picks for Rime Blue, or GNOME's setting);
#     - the desktop's own configuration through its own reader: gsettings (GNOME: colour scheme, accent, cursor,
#       wallpaper for the desktop, its dark variant and the lock screen); kreadconfig6 (Plasma: Rime's global theme,
#       Breeze Dark, Rime Blue as the accent, the focus colour and the selection Plasma derives from it, the Adwaita
#       cursor) and the screen (Rime's wallpaper on Plasma's desktop); COSMIC: the cursor the session exports;
#     - screenshots of the desktop with its settings window and file manager open, and of the lock screen.
#   The keypad (§12.18): after the first login, and after a login with Num Lock switched on at the greeter, the Num
#   Lock light is on, the keypad types 2580 into a GTK 4 field, and a password of 2580 typed on the keypad (Enter on
#   the keypad) unlocks the lock screen; a user who turns Num Lock off the desktop's own way keeps it off after a
#   re-login.
#   Then the user's own choice wins: light mode and another accent, set the way the desktop's own settings set them,
#   survive a re-login and a simulated update (a rebuilt system with the same defaults, switched to while the user's
#   settings stay in their home), read the same way.
#   Last, Rime's own Hyprland session on the same machine: a Qt app is dark there (qt6ct's palette).
#
# Every check in a subtest runs and the subtest fails with all that did not hold, so a mutant's log names each.
# Mutants (passthru.mutants; each must FAIL):
#   gnome   teal       GNOME's accent default set to teal
#           light      the dconf colour-scheme default dropped (GNOME's own default, light)
#           cursor     another cursor default (gsettings, and GTK 3's cursor)
#           wallpaper  GNOME's own wallpaper for the desktop and the lock screen
#           seeded     a file in the home before the first login (the empty-home precondition)
#   kde     breeze     Plasma's stock global theme (Breeze, light) instead of Rime's
#           accent     Plasma's accent default another colour
#           qt6ct      qt6ct.conf as the repository has it (its palette at the bootc path): Qt in Hyprland afterwards
#   cosmic  light      COSMIC's mode default light
#           cursor     another XCURSOR_THEME in the session's environment
#           cosmic-accent  another accent in COSMIC's dark theme, from a package named rime-*
#   all three:
#           logout-hang      a user service that ignores SIGTERM and SIGHUP, with no stop timeout
#           numlock          each desktop's own Num Lock default (GNOME numlock-state false, Plasma NumLock=2,
#                            cosmic-comp BootOff)
#           numlock-forced   Rime's Num Lock default over the user's (GNOME: a dconf lock; Plasma and COSMIC: the
#                            user's kcminputrc or keyboard_config removed at each login)
#           reset-at-login   the user's colour choice reset at each login (GNOME: dconf reset; Plasma: kdeglobals
#                            removed; COSMIC: their Mode and Light theme removed)
#           reset-on-update  the same files removed by the update's activation
{ pkgs, self }:

let
  inherit (pkgs) lib;
  look = import ../desktops/look.nix;

  desktops = {
    gnome = { session = "gnome"; process = "gnome-shell"; env = "gnome-shell"; };
    kde = { session = "plasma"; process = "plasmashell"; env = "plasmashell"; };
    cosmic = { session = "cosmic"; process = "cosmic-comp"; env = "cosmic-panel"; };
  };

  # What an app of each toolkit sees (desktops-look-probe.py). Test-only: none of it is in the shipped system.
  probe =
    let
      py = pkgs.python3.withPackages (ps: [ ps.pygobject3 ps.pyqt6 ]);
      typelibs = lib.makeSearchPath "lib/girepository-1.0" (with pkgs; [
        gtk3 gtk4 libadwaita pango.out gdk-pixbuf harfbuzz graphene glib.out gobject-introspection at-spi2-core
      ]);
    in
    pkgs.writeShellScript "rime-look-probe" ''
      export GI_TYPELIB_PATH=${typelibs}
      exec ${py}/bin/python3 -I ${./desktops-look-probe.py} "$@"
    '';

  mutantModules = {
    teal = { lib, ... }: {
      programs.dconf.profiles.user.databases = lib.mkBefore [ { settings."org/gnome/desktop/interface".accent-color = "teal"; } ];
    };
    light = { lib, ... }: {
      programs.dconf.profiles.user.databases = lib.mkBefore [ { settings."org/gnome/desktop/interface".color-scheme = "default"; } ];
      environment.systemPackages = [
        (lib.hiPrio (pkgs.writeTextDir "share/cosmic/com.system76.CosmicTheme.Mode/v1/is_dark" "false\n"))
      ];
    };
    breeze = { lib, ... }: {
      environment.etc."xdg/kdeglobals".text = lib.mkForce "[KDE]\nLookAndFeelPackage=org.kde.breeze.desktop\n";
    };
    accent = { lib, ... }: {
      environment.etc."xdg/kdeglobals".text = lib.mkAfter "[General]\nAccentColor=233,84,32\n";
    };
    # qt6ct.conf as the repository has it: its dark palette named by the bootc path.
    qt6ct = { lib, ... }: {
      environment.etc."xdg/qt6ct/qt6ct.conf".source = lib.mkForce ../../files/system/qt6ct/qt6ct.conf;
    };
    # Num Lock left to each desktop's own default (off at start).
    numlock = { lib, ... }: {
      programs.dconf.profiles.user.databases = lib.mkBefore [
        { settings."org/gnome/desktop/peripherals/keyboard".numlock-state = false; }
      ];
      environment.etc."xdg/kcminputrc".text = lib.mkForce "[Keyboard]\nNumLock=2\n";
      environment.systemPackages = [
        (lib.hiPrio (pkgs.writeTextDir "share/cosmic/com.system76.CosmicComp/v1/keyboard_config" "(numlock_state: BootOff)"))
      ];
    };
    cursor = { lib, ... }: {
      programs.dconf.profiles.user.databases = lib.mkBefore [ { settings."org/gnome/desktop/interface".cursor-theme = "breeze_cursors"; } ];
      environment.sessionVariables.XCURSOR_THEME = lib.mkForce "breeze_cursors";
    };
    wallpaper = { lib, ... }: {
      programs.dconf.profiles.user.databases = lib.mkBefore [
        {
          settings."org/gnome/desktop/background" = {
            picture-uri = "file:///run/current-system/sw/share/backgrounds/gnome/adwaita-l.jxl";
            picture-uri-dark = "file:///run/current-system/sw/share/backgrounds/gnome/adwaita-d.jxl";
          };
          settings."org/gnome/desktop/screensaver".picture-uri = "file:///run/current-system/sw/share/backgrounds/gnome/adwaita-l.jxl";
        }
      ];
    };
    seeded = {
      systemd.tmpfiles.rules = [ "d /home/rime/.config 0700 rime users -" "d /home/rime/.config/gtk-3.0 0700 rime users -" ];
    };
    # Another accent in COSMIC's dark theme, from a package of Rime's: what the removed Rime Blue theme did, in one file.
    cosmic-accent = { lib, ... }: {
      environment.systemPackages = [
        (lib.hiPrio (pkgs.runCommand "rime-cosmic-accent-mutant" { } ''
          d=$out/share/cosmic/com.system76.CosmicTheme.Dark/v2
          mkdir -p $d
          sed 's/#63D0DF/#E95420/g' ${pkgs.cosmic-settings}/share/cosmic/com.system76.CosmicTheme.Dark/v2/accent > $d/accent
          grep -q 'base: "#E95420' $d/accent
        ''))
      ];
    };
    # A user service that ignores SIGTERM and SIGHUP and has no stop timeout: the session does not end. (An XDG
    # autostart program doing the same did not fail desktops-look-gnome: measured once, why not was not looked into.)
    logout-hang = {
      systemd.user.services.rime-test-hang = {
        wantedBy = [ "default.target" ];
        script = "trap '' TERM HUP; exec sleep infinity";
        serviceConfig.TimeoutStopSec = "infinity";
      };
    };
    numlock-forced = { lib, ... }: {
      programs.dconf.profiles.user.databases = lib.mkBefore [
        {
          settings."org/gnome/desktop/peripherals/keyboard".numlock-state = true;
          locks = [ "/org/gnome/desktop/peripherals/keyboard/numlock-state" ];
        }
      ];
      # Plasma: the user's file removed at each login. (Marking /etc/xdg's key immutable instead stops the test
      # before the assertion: kwriteconfig6 then refuses to write the user's choice, measured.)
      systemd.user.tmpfiles.rules = [
        "r %h/.config/kcminputrc"
        "r %h/.config/cosmic/com.system76.CosmicComp/v1/keyboard_config"
      ];
    };
    reset-at-login = {
      systemd.user.services.rime-test-reset = {
        wantedBy = [ "default.target" ];
        after = [ "dbus.socket" ];
        environment.DBUS_SESSION_BUS_ADDRESS = "unix:path=%t/bus";
        serviceConfig.Type = "oneshot";
        script = ''
          ${pkgs.dconf}/bin/dconf reset /org/gnome/desktop/interface/color-scheme
          ${pkgs.dconf}/bin/dconf reset /org/gnome/desktop/interface/accent-color
        '';
      };
      systemd.user.tmpfiles.rules = [
        "r %h/.config/kdeglobals"
        "R %h/.config/cosmic/com.system76.CosmicTheme.Mode"
        "R %h/.config/cosmic/com.system76.CosmicTheme.Light"
      ];
    };
    reset-on-update = {
      specialisation.update.configuration.system.activationScripts.rime-test-reset = ''
        rm -rf /home/rime/.config/dconf /home/rime/.config/kdeglobals \
          /home/rime/.config/cosmic/com.system76.CosmicTheme.Mode /home/rime/.config/cosmic/com.system76.CosmicTheme.Light
      '';
    };
  };

  lookTest = { id, mutant ? null }:
    let d = desktops.${id}; in
    pkgs.testers.runNixOSTest {
      name = "rime-desktops-look-${id}" + lib.optionalString (mutant != null) "-mutant-${mutant}";
      node.pkgsReadOnly = false;
      globalTimeout = 2 * 3600;
      extraPythonPackages = p: [ p.pillow ];

      nodes.machine = { lib, ... }: {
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
          qemu.options = [ "-vga none" "-device virtio-gpu-pci,xres=1920,yres=1080" ];
        };
        environment.sessionVariables = {
          WLR_RENDERER = "pixman";
          QT_QUICK_BACKEND = "software";
        };
        environment.etc."xdg/plasma-workspace/env/rime-test-qtquick.sh".text = "unset QT_QUICK_BACKEND\n";
        systemd.services.rime-flathub-setup.enable = lib.mkForce false;
        systemd.timers.rime-update-check.enable = lib.mkForce false;
        # No network in the VM: fwupd's refresh fails, and when its timer fires during the simulated update
        # switch-to-configuration reports it and exits 4 (measured once in COSMIC).
        systemd.timers.fwupd-refresh.enable = lib.mkForce false;
        systemd.tmpfiles.rules = [ "f+ /var/lib/rime-greet/last-session 0644 greetd greetd - ${d.session}" ];

        # The simulated update: the same system rebuilt (one more file), switched to with the user's settings in place.
        specialisation.update.configuration.environment.etc."rime-test-update".text = "a rebuilt system\n";
      };

      testScript = ''
        import json, re, shlex

        ID = "${id}"
        PROCESS = "${d.process}"
        LOOK = json.loads('${builtins.toJSON look}')
        PROBE = "${probe}"
        GDBUS = "${pkgs.glib.bin}/bin/gdbus"
        GSETTINGS = "${pkgs.glib.bin}/bin/gsettings"
        CURSOR = (LOOK["cursor"]["theme"], str(LOOK["cursor"]["size"]))
        # The user's own choice in the second half: light, and pink as the accent (Rime's rose, palette.json, where a
        # desktop takes any colour; GNOME's pink where it offers a fixed set).
        USER_ACCENT_RGB = (228, 112, 139)
        USER_ACCENT = [c / 255 for c in USER_ACCENT_RGB]

        def running(proc):
            return f"pgrep -u rime -f -- '^([^ ]*/)?\\.?{proc}(-wrapped)?( |$)'"

        def greeter_up():
            machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=120)
            machine.sleep(8)

        def login():
            machine.send_chars("rime\n")
            machine.sleep(2)
            machine.send_chars("rime\n")
            machine.wait_until_succeeds(running(PROCESS), timeout=150)
            machine.wait_until_succeeds(running("${d.env}"), timeout=120)
            machine.sleep(40)  # autostart entries, the settings daemons, the panel

        def logout():
            machine.succeed("loginctl terminate-user rime")
            try:
                machine.wait_until_fails("pgrep -u rime", timeout=60)
            except Exception:
                # A session that has not ended a minute after terminate-user fails the check. Seen with Rime's COSMIC
                # accent theme, since taken out (docs/nixos/desktops.md §12.17, COSMIC's accent): cosmic-settings-daemon
                # outlived the session until systemd's stop timeout (90 s) killed it. Print what is left and why.
                print("still running 60 s after terminate-user:", machine.succeed(
                    "ps -u rime -o pid=,stat=,wchan:32=,cgroup:60=,comm= || true; loginctl list-sessions || true;"
                    " systemctl list-jobs || true; systemctl status user@$(id -u rime).service --no-pager || true"))
                raise AssertionError("the session did not end within 60 s of terminate-user")
            greeter_up()

        def session_env():
            pid = machine.succeed(running("${d.env}") + " | head -n1").strip()
            out = machine.succeed(f"tr '\\0' '\\n' < /proc/{pid}/environ")
            return dict(l.split("=", 1) for l in out.splitlines() if "=" in l)

        def as_session(env, cmd):
            e = dict(env, LC_ALL="C")
            return "runuser -u rime -- env -i " + " ".join(shlex.quote(f"{k}={v}") for k, v in sorted(e.items())) + " " + cmd

        def portal(env, key):
            status, out = machine.execute(as_session(env,
                f"{GDBUS} call --session --dest org.freedesktop.portal.Desktop --object-path /org/freedesktop/portal/desktop"
                f" --method org.freedesktop.portal.Settings.ReadOne org.freedesktop.appearance {key} 2>&1"))
            print(f"portal {key}: {out.strip()}")
            if status != 0 or "<" not in out:
                return []
            inner = re.sub(r"\b(u?int(16|32|64)|double|byte)\b", "", out[out.index("<") + 1:out.rindex(">")])
            return [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?(?:e-?\d+)?", inner)]

        def probe(env, kit):
            status, out = machine.execute(as_session(env, f"{PROBE} {kit} 2>/tmp/probe-{kit}.err"))
            print(f"{kit}: {out.strip()}")
            if status != 0:
                print(machine.succeed(f"cat /tmp/probe-{kit}.err"))
                raise Exception(f"the {kit} probe failed")
            return json.loads(out)

        FAILS = []

        def expect(ok, what):
            """Every look and keypad check runs; the subtest fails at its end with all that did not hold."""
            if not ok:
                print("FAILED:", what)
                FAILS.append(str(what))

        def settle(tag):
            if FAILS:
                raise AssertionError(f"{tag}: " + " | ".join(FAILS))

        def near(got, want, tol=2.5 / 255):
            return len(got) == 3 and all(abs(a - b) <= tol for a, b in zip(got, want))

        def read(env):
            """Everything asserted, read the way an app reads it."""
            r = {
                "scheme": portal(env, "color-scheme"),
                "accent": portal(env, "accent-color"),
                "qt": probe(env, "qt"),
                "gtk3": probe(env, "gtk3"),
                "gtk4": probe(env, "gtk4"),
                "xcursor": (env.get("XCURSOR_THEME"), env.get("XCURSOR_SIZE")),
            }
            r[ID] = read_desktop(env)
            return r
      ''
      + {
        gnome = ''

          def read_desktop(env):
              def gs(schema, key):
                  v = machine.succeed(as_session(env, f"{GSETTINGS} get {schema} {key}")).strip()
                  print(f"gsettings {schema} {key} = {v}")
                  return v.strip("'")
              g = {k: gs("org.gnome.desktop.interface", k)
                   for k in ("color-scheme", "accent-color", "cursor-theme", "cursor-size", "gtk-theme", "icon-theme")}
              g["picture-uri"] = gs("org.gnome.desktop.background", "picture-uri")
              g["picture-uri-dark"] = gs("org.gnome.desktop.background", "picture-uri-dark")
              g["lock-picture-uri"] = gs("org.gnome.desktop.screensaver", "picture-uri")
              return g

          def check_first(first):
              g = first["gnome"]
              expect(g["color-scheme"] == LOOK["colorScheme"], g)
              expect(g["accent-color"] == LOOK["gnomeAccent"], g)
              expect((g["cursor-theme"], g["cursor-size"]) == CURSOR, g)
              for k in ("picture-uri", "picture-uri-dark", "lock-picture-uri"):
                  expect(g[k] == "file://" + LOOK["wallpaper"], (k, g))
              # GNOME's portal answers its own accent setting as RGB: blue is #3584e4.
              expect(near(first["accent"], (0x35 / 255, 0x84 / 255, 0xe4 / 255), 1.5 / 255), first["accent"])

          def turn_numlock_off(env):
              machine.send_key("num_lock")  # mutter writes numlock-state to the user's database

          def set_user_choice(env):
              machine.succeed(as_session(env, f"{GSETTINGS} set org.gnome.desktop.interface color-scheme prefer-light"))
              machine.succeed(as_session(env, f"{GSETTINGS} set org.gnome.desktop.interface accent-color pink"))
              return (0xd5 / 255, 0x61 / 255, 0x99 / 255), "pink"
        '';

        kde = ''

          def read_desktop(env):
              def kread(f, group, key):
                  groups = " ".join(f"--group {shlex.quote(g)}" for g in group.split("/"))
                  v = machine.succeed(as_session(env, f"kreadconfig6 --file {f} {groups} --key {key}")).strip()
                  print(f"kreadconfig6 {f} [{group}] {key} = {v}")
                  return v
              k = {
                  "lnf": kread("kdeglobals", "KDE", "LookAndFeelPackage"),
                  "scheme": kread("kdeglobals", "General", "ColorScheme"),
                  "accent": kread("kdeglobals", "General", "AccentColor"),
                  "fromWallpaper": kread("kdeglobals", "General", "accentColorFromWallpaper"),
                  "selection": kread("kdeglobals", "Colors:Selection", "BackgroundNormal"),
                  "view": kread("kdeglobals", "Colors:View", "BackgroundNormal"),
                  "focus": kread("kdeglobals", "Colors:Window", "DecorationFocus"),
                  "window": kread("kdeglobals", "Colors:Window", "BackgroundNormal"),
                  "cursor": kread("kcminputrc", "Mouse", "cursorTheme"),
                  "plasmaStyle": kread("plasmarc", "Theme", "name"),
              }
              return k

          def check_first(first):
              k = first["kde"]
              expect(k["lnf"] == "org.rimeos.desktop", k)
              expect(k["scheme"] == "BreezeDark", k)
              expect(k["accent"] == ",".join(map(str, LOOK["accentRgb"])) and k["fromWallpaper"] == "false", k)
              # Plasma applied the accent to the scheme at the first login, as System Settings does when a person
              # picks it (plasma-workspace colorsapplicator.cpp): the focus colour is Rime Blue and the selection is
              # Rime Blue mixed 70 % over the view's background.
              expect(k["focus"] == ",".join(map(str, LOOK["accentRgb"])), k)
              view = [int(x) for x in k["view"].split(",")]
              sel = [int(x) for x in k["selection"].split(",")]
              want = [v + 0.7 * (a - v) for v, a in zip(view, LOOK["accentRgb"])]
              expect(all(abs(a - b) <= 1 for a, b in zip(sel, want)), (sel, want))
              expect(k["cursor"] == LOOK["cursor"]["theme"], k)
              # The portal hands apps the selection colour.
              expect(near(first["accent"], [c / 255 for c in sel]), f"the portal's accent-color is {first['accent']}, not {sel}")
              # (Plasma keeps the cursor in kcminputrc, asserted above, and exports no XCURSOR_* to plasmashell.)

          def turn_numlock_off(env):
              # What System Settings > Keyboard > NumLock on startup: Turn off writes.
              machine.succeed(as_session(env, "kwriteconfig6 --file kcminputrc --group Keyboard --key NumLock 1"))

          def set_user_choice(env):
              # What System Settings > Colors writes: the accent, then the scheme applied with it.
              machine.succeed(as_session(env, "kwriteconfig6 --file kdeglobals --group General --key AccentColor "
                                         + ",".join(map(str, USER_ACCENT_RGB))))
              machine.succeed(as_session(env, "plasma-apply-colorscheme BreezeLight"))
              # The portal hands apps the selection colour: the accent mixed 70 % over the view's background.
              view = [int(x) for x in machine.succeed(as_session(env,
                  "kreadconfig6 --file kdeglobals --group Colors:View --key BackgroundNormal")).strip().split(",")]
              return [(v + 0.7 * (a - v)) / 255 for v, a in zip(view, USER_ACCENT_RGB)], "pink"
        '';

        cosmic = ''

          SYSD = "/run/current-system/sw/share/cosmic"
          # COSMIC's own dark accent, from the package that ships it (cosmic-settings).
          OWN_ACCENT = "${pkgs.cosmic-settings}/share/cosmic/com.system76.CosmicTheme.Dark/v2/accent"
          BASE = r'base: "#([0-9A-Fa-f]{6})'

          def read_desktop(env):
              c = {
                  "mode": machine.succeed(f"cat {SYSD}/com.system76.CosmicTheme.Mode/v1/is_dark 2>&1 || true").strip(),
                  "themes": machine.succeed(f"ls -d {SYSD}/com.system76.CosmicTheme.*/v* 2>&1 || true").split(),
                  "accent": machine.succeed(f"head -c 300 {SYSD}/com.system76.CosmicTheme.Dark/v2/accent 2>&1 || true"),
                  "accentFrom": machine.succeed(f"readlink -f {SYSD}/com.system76.CosmicTheme.Dark/v2/accent 2>&1 || true").strip(),
                  "own": machine.succeed(f"head -c 300 {OWN_ACCENT} 2>&1 || true"),
              }
              print("COSMIC:", c)
              return c

          def check_first(first):
              expect(first["xcursor"] == CURSOR, first["xcursor"])
              c = first["cosmic"]
              expect(c["mode"] == "true", f"COSMIC's mode default is_dark is {c['mode']!r}")
              # The accent is COSMIC's own: the system's dark theme is cosmic-settings' file, not one of Rime's, its
              # accent is cosmic-settings' accent, and the portal hands apps that accent.
              expect("rime" not in c["accentFrom"], f"COSMIC's dark theme comes from {c['accentFrom']}")
              own = re.search(BASE, c["own"])
              m = re.search(BASE, c["accent"])
              expect(own is not None, f"no accent in cosmic-settings' dark theme: {c['own']!r}")
              expect(m is not None and own is not None and m.group(1).upper() == own.group(1).upper(),
                     f"the system's dark accent is {m and m.group(1)}, cosmic-settings' is {own and own.group(1)}")
              if own:
                  rgb = [int(own.group(1)[i:i + 2], 16) / 255 for i in (0, 2, 4)]
                  expect(near(first["accent"], rgb), f"the portal's accent-color is {first['accent']}, not COSMIC's #{own.group(1)}")

          def turn_numlock_off(env):
              # What COSMIC Settings > Keyboard writes for Num Lock off at start.
              u = "/home/rime/.config/cosmic/com.system76.CosmicComp"
              machine.succeed(
                  f"install -d -o rime -g users {u} {u}/v1",
                  f"printf %s '(numlock_state: BootOff)' > {u}/v1/keyboard_config",
                  f"chown -R rime:users {u}",
              )

          def set_user_choice(env):
              # What COSMIC Settings > Appearance writes: light mode, and the light theme rebuilt with the accent.
              u = "/home/rime/.config/cosmic"
              src = machine.succeed(f"cat {SYSD}/com.system76.CosmicTheme.Light/v2/accent")
              mine, n = re.subn(r'base: "#[0-9A-Fa-f]{8}"', 'base: "#{:02X}{:02X}{:02X}FF"'.format(*USER_ACCENT_RGB), src, count=1)
              assert n == 1, src
              machine.succeed(
                  f"install -d -o rime -g users {u} {u}/com.system76.CosmicTheme.Mode {u}/com.system76.CosmicTheme.Mode/v1"
                  f" {u}/com.system76.CosmicTheme.Light {u}/com.system76.CosmicTheme.Light/v2",
                  f"printf false > {u}/com.system76.CosmicTheme.Mode/v1/is_dark",
                  f"printf %s {shlex.quote(mine)} > {u}/com.system76.CosmicTheme.Light/v2/accent",
                  f"chown -R rime:users {u}",
              )
              return USER_ACCENT, "pink"
        '';
      }.${id}
      + ''

        def shows_wallpaper(tag):
            """The screen shows Rime's wallpaper: a strip down the left edge, where no window is, matches the same
            strip of the image scaled to cover the screen within 30 per channel (desktops-typing's check)."""
            from PIL import Image, ImageOps
            machine.screenshot(tag)
            machine.succeed(f"cp -L {LOOK['wallpaper']} /tmp/rime-wallpaper.jpg")
            machine.copy_from_machine("/tmp/rime-wallpaper.jpg")
            shot = Image.open(machine.out_dir / f"{tag}.png").convert("RGB")
            ref = ImageOps.fit(Image.open(machine.out_dir / "rime-wallpaper.jpg").convert("RGB"), shot.size)
            box = (0, shot.size[1] // 8, shot.size[0] // 9, shot.size[1] * 7 // 8)
            def mean(im):
                px = list(im.crop(box).getdata())
                return [round(sum(p[i] for p in px) / len(px)) for i in range(3)]
            got, want = mean(shot), mean(ref)
            print(f"{tag}: the left strip's mean colour is {got}; Rime's wallpaper there is {want}")
            expect(max(abs(a - b) for a, b in zip(got, want)) < 30, f"the screen does not show Rime's wallpaper: {got} vs {want}")

        def numlock_leds(tag):
            out = machine.succeed("for f in /sys/class/leds/*numlock*/brightness; do echo $f $(cat $f); done")
            print(f"Num Lock LEDs, {tag}:", out.strip())
            return [l.split()[-1] for l in out.splitlines() if l.strip()]

        LOCKED_HINT = ("loginctl show-session $(loginctl list-sessions --no-legend | awk '$3 == \"rime\" {print $1}' | head -n1)"
                       " -p LockedHint --value")

        def keypad_in_field(env, tag, desktop=True):
            """Type 2580 on the keypad into a GTK 4 field in the session: (text, keyvals the app got). desktop=False:
            the session is Rime's Hyprland, not the desktop under test."""
            path = "/tmp/kp-" + re.sub(r"[^a-z0-9]+", "-", tag)
            if ID == "gnome" and desktop:
                # GNOME opens in the overview, which keeps the keyboard: a window started from outside the shell
                # does not get it until the overview closes (desktops-typing's leave_overview).
                overview = as_session(env, "busctl --user get-property org.gnome.Shell /org/gnome/Shell org.gnome.Shell OverviewActive")
                for _ in range(4):
                    if machine.succeed(overview).strip() == "b false":
                        break
                    machine.send_key("esc")
                    machine.sleep(2)
                else:
                    raise Exception("GNOME's overview did not close on Escape: " + machine.succeed(overview))
            machine.succeed(as_session(env, f"setsid -f {PROBE} field {path} >{path}.log 2>&1"))
            machine.wait_for_file(f"{path}.ready", timeout=60)
            machine.sleep(3)
            for d in "2580":
                machine.send_key(f"kp_{d}")
                machine.succeed("sleep 0.4")
            machine.sleep(2)
            text = machine.succeed(f"cat {path} 2>/dev/null || true").strip()
            keys = machine.succeed(f"cat {path}.keys").split()
            machine.succeed(f"kill $(cat {path}.pid)")
            machine.sleep(2)
            print(f"keypad in a field, {tag}: text {text!r}, keys {keys}")
            return text, keys

        def typed_into_session(tag):
            """COSMIC's locker sets no LockedHint (measured: "no" 60 s after lock-sessions) and its process outlives the
            lock, so there "unlocked" is what a person sees: a letter typed reaches a window in the session."""
            path = "/tmp/ul-" + re.sub(r"[^a-z0-9]+", "-", tag)
            machine.succeed(as_session(session_env(), f"setsid -f {PROBE} field {path} >{path}.log 2>&1"))
            machine.wait_for_file(f"{path}.ready", timeout=60)
            machine.sleep(3)
            machine.send_key("x")
            machine.sleep(2)
            got = machine.succeed(f"cat {path} 2>/dev/null || true").strip()
            machine.succeed(f"kill $(cat {path}.pid)")
            return got == "x"

        def wait_unlocked(tag):
            if ID == "cosmic":
                for _ in range(6):
                    if typed_into_session(tag):
                        return
                    machine.sleep(5)
                raise Exception(f"{tag}: the session is still locked")
            machine.wait_until_succeeds(f"[ \"$({LOCKED_HINT})\" = no ]", timeout=60)

        def is_unlocked(tag):
            return typed_into_session(tag) if ID == "cosmic" else machine.succeed(LOCKED_HINT).strip() == "no"

        def keypad_unlock(tag):
            """Lock, type a password of digits on the keypad, Enter on the keypad. True when the session unlocked."""
            machine.succeed("echo rime:2580 | chpasswd")
            machine.succeed("loginctl lock-sessions")
            if ID != "cosmic":
                machine.wait_until_succeeds(f"[ \"$({LOCKED_HINT})\" = yes ]", timeout=60)
            machine.sleep(10 if ID != "cosmic" else 20)
            if ID == "gnome":
                machine.send_key("shift")  # lifts GNOME's curtain without typing
                machine.sleep(3)
            numlock_leds(f"at the lock screen, {tag}")
            for d in "2580":
                machine.send_key(f"kp_{d}")
                machine.succeed("sleep 0.4")
            machine.screenshot("${id}-keypad-" + re.sub(r"[^a-z0-9]+", "-", tag))
            machine.send_key("kp_enter")
            machine.sleep(10)
            unlocked = is_unlocked(f"{tag} keypad")
            print(f"keypad unlock, {tag}: unlocked={unlocked}")
            if not unlocked:
                for _ in range(10):
                    machine.send_key("backspace")
                machine.send_chars("2580\n")
                wait_unlocked(f"{tag} typed")
            machine.succeed("echo rime:rime | chpasswd")
            return unlocked

        def open_windows(env):
            """The desktop's settings window and file manager, for the screenshot."""
            for cmd in ${builtins.toJSON ({
              gnome = [ "gnome-control-center background" "nautilus --new-window /home/rime" ];
              kde = [ "systemsettings kcm_colors" "dolphin /home/rime" ];
              cosmic = [ "cosmic-settings appearance" "cosmic-files /home/rime" ];
            }.${id})}:
                machine.succeed(as_session(env, f"setsid -f {cmd} >/dev/null 2>&1"))
                machine.sleep(15)
            if ID == "gnome":
                machine.send_key("esc")  # GNOME opens in the overview
                machine.sleep(3)

        def user_choice(tag, want_accent, want_adw):
            r = read(session_env())
            print(f"after {tag}:", json.dumps(r, indent=1))
            expect(r["scheme"] == [2.0], f"{tag}: the portal's color-scheme is {r['scheme']}, not the user's prefer-light (2)")
            expect(near(r["accent"], want_accent, 1.5 / 255), f"{tag}: the portal's accent is {r['accent']}")
            expect(r["gtk4"]["dark"] is False and r["gtk4"]["accent"] == want_adw, f"{tag}: {r['gtk4']}")
            # Plasma's colour scheme drives Qt and (kde-gtk-config) GTK 3 apps; in COSMIC Qt follows the portal. GTK 3
            # stays dark in GNOME and COSMIC, and Qt in GNOME with it: Rime's /etc/xdg/gtk-3.0/settings.ini says
            # prefer-dark for every desktop, GTK 3 has no color-scheme, and Qt's GTK 3 theme takes that (desktops.md
            # §12.17, not covered).
            if ID in ("kde", "cosmic"):
                expect(r["qt"]["windowLuminance"] > 0.5, f"{tag}: a Qt app is not light: {r['qt']}")
            if ID == "kde":
                expect(r["gtk3"]["windowLuminance"] > 0.5, f"{tag}: a GTK 3 app is not light: {r['gtk3']}")
            settle(tag)
            return r

        start_all()
        machine.wait_for_unit("multi-user.target")
        machine.wait_for_unit("greetd.service")
        greeter_up()

        with subtest("the home is empty before the first login"):
            print(machine.succeed("find /home/rime -mindepth 1 | head -n 20; echo end"))
            for f in (".config/dconf/user", ".config/kdeglobals", ".config/cosmic", ".config/gtk-3.0", ".config/gtk-4.0"):
                machine.succeed(f"test ! -e /home/rime/{f}")

        greeter_numlock = numlock_leds("at the greeter")

        with subtest(f"a first login to {ID}: Rime's look, as apps read it"):
            login()
            env = session_env()
            first = read(env)
            print(json.dumps(first, indent=1))
            first_numlock = numlock_leds("after the first login")
            if ID == "kde":
                shows_wallpaper("kde-wallpaper")
            open_windows(env)
            machine.screenshot("${id}")
            machine.succeed("loginctl lock-sessions")
            machine.sleep(15)
            machine.screenshot("${id}-lock")

            expect(first["scheme"] == [1.0], f"the portal's color-scheme is {first['scheme']}, not prefer-dark (1)")
            expect(first["qt"]["windowLuminance"] < 0.1, f"a Qt app's window is light: {first['qt']}")
            expect(first["gtk3"]["windowLuminance"] < 0.1, f"a GTK 3 app's window is light: {first['gtk3']}")
            expect(first["gtk4"]["dark"] is True, f"a libadwaita app is light: {first['gtk4']}")
            if ID != "cosmic":  # COSMIC: its own accent (check_first)
                expect(first["gtk4"]["accent"] == LOOK["gnomeAccent"], f"a libadwaita app's accent: {first['gtk4']}")
            if ID != "cosmic":  # COSMIC: GTK 3's own cursor setting is unset; check_first asserts XCURSOR_*
                expect((first["gtk3"]["cursorTheme"], str(first["gtk3"]["cursorSize"])) == CURSOR, first["gtk3"])
            check_first(first)
            settle("the first login")

        def keypad_on(tag, leds):
            """Num Lock on, as the light, as an app gets the keypad, and at the lock screen."""
            env = session_env()
            text, keys = keypad_in_field(env, tag)
            unlocked = keypad_unlock(tag)
            if ID == "cosmic":
                # Known, not fixed (desktops.md §12.18): with fcitx5, the first key typed in COSMIC turns Num Lock off
                # (cosmic-comp resets the keyboard state when keys alternate between the keyboard and fcitx5's
                # virtual keyboard), so the keypad types one digit and the keypad password fails. At the first login
                # the light also stays off (Num Lock itself is on). Only the light after a later login is asserted;
                # the rest is printed, and a change in it is a reason to revisit §12.18.
                print(f"COSMIC keypad, {tag}: light {leds}, field {text!r}, unlocked {unlocked} (known: §12.18)")
                if tag != "first login":
                    expect(leds and all(x == "1" for x in leds), f"{tag}: the Num Lock light is {leds}")
                settle(tag)
                return
            expect(leds and all(x == "1" for x in leds), f"{tag}: the Num Lock light is {leds}")
            expect(text == "2580", f"{tag}: the keypad typed {text!r} into a field ({keys})")
            expect(unlocked, f"{tag}: a password typed on the keypad did not unlock the lock screen")
            settle(tag)

        with subtest("the keypad types digits after the first login, in an app and at the lock screen"):
            if ID == "gnome":
                machine.send_key("shift")
                machine.sleep(3)
            machine.send_chars("rime\n")  # unlock the screenshot's lock
            wait_unlocked("unlock")
            print("Num Lock light at the greeter:", greeter_numlock)
            keypad_on("first login", first_numlock)

        with subtest("Num Lock left on at the greeter: the desktop agrees with the light"):
            logout()
            machine.send_key("num_lock")
            machine.sleep(2)
            numlock_leds("at the greeter after one press")
            login()
            keypad_on("on at the greeter", numlock_leds("after logging in with it on"))

        with subtest("a user who turns Num Lock off keeps it off"):
            env = session_env()
            turn_numlock_off(env)
            machine.sleep(3)
            logout()
            login()
            leds = numlock_leds("after a re-login with the user's off")
            text, keys = keypad_in_field(session_env(), "user-off")
            expect(leds and all(x == "0" for x in leds), f"the user's Num Lock off: the light is {leds}")
            expect(text == "", f"the user's Num Lock off: the keypad typed {text!r} ({keys})")
            settle("the user's Num Lock off")
            machine.send_key("num_lock")  # on again for the rest

        with subtest("the user's own light mode and accent win, and survive a re-login"):
            logout()
            login()
            want_accent, want_adw = set_user_choice(session_env())
            machine.sleep(10)
            user_choice("setting it", want_accent, want_adw)
            logout()
            login()
            user_choice("a re-login", want_accent, want_adw)

        with subtest("the user's choice survives an update that brings the same defaults again"):
            logout()
            machine.succeed("/run/current-system/specialisation/update/bin/switch-to-configuration test")
            machine.succeed("test -e /etc/rime-test-update")
            machine.succeed("systemctl restart greetd")
            greeter_up()
            login()
            user_choice("the update", want_accent, want_adw)
            machine.screenshot("${id}-user-light")

        with subtest("Rime's own Hyprland session after it: Qt apps dark (qt6ct's palette), and the keypad"):
            logout()
            # Rime's Hyprland config, as rime-shell-firstrun seeds it at a real first login (checks.desktop).
            machine.succeed("install -d -o rime -g users /home/rime/.config /home/rime/.config/hypr")
            machine.succeed("cp -r /run/current-system/sw/share/rime/hypr/. /home/rime/.config/hypr/")
            machine.succeed("grep -rl '@KB_' /home/rime/.config/hypr | xargs -r sed -i -e 's|@KB_LAYOUT@|us|g' -e 's|@KB_VARIANT@||g'")
            machine.succeed("chown -R rime:users /home/rime/.config/hypr")
            machine.succeed(
                "printf %s hyprland > /var/lib/rime-greet/last-session",
                "chown --reference=/var/lib/rime-greet /var/lib/rime-greet/last-session",
                "systemctl restart greetd",
            )
            greeter_up()
            # Measured, not asserted (Rime's sessions set no Num Lock; desktops.md §12.18): switched on at the greeter.
            machine.send_key("num_lock")
            machine.sleep(2)
            numlock_leds("at the greeter, switched on, before Hyprland")
            machine.send_chars("rime\n")
            machine.sleep(2)
            machine.send_chars("rime\n")
            machine.wait_until_succeeds(running("Hyprland"), timeout=300)
            machine.wait_until_succeeds(running("quickshell"), timeout=120)
            machine.sleep(40)
            pid = machine.succeed(running("quickshell") + " | head -n1").strip()
            henv = dict(l.split("=", 1) for l in machine.succeed(f"tr '\\0' '\\n' < /proc/{pid}/environ").splitlines() if "=" in l)
            hqt = probe(henv, "qt")
            hyprland = {"LEDs": numlock_leds("in Hyprland"), "field": keypad_in_field(henv, "hyprland", desktop=False), "qt": hqt}
            # Measured, not asserted: one Num Lock press in Hyprland, then the keypad (fcitx5 runs here too).
            machine.send_key("num_lock")
            machine.sleep(2)
            hyprland["LEDs after one press"] = numlock_leds("in Hyprland after one press")
            hyprland["field after one press"] = keypad_in_field(henv, "hyprland after one press", desktop=False)
            hyprland["LEDs after typing"] = numlock_leds("in Hyprland after typing")
            print("Hyprland:", json.dumps(hyprland))
            print("Hyprland qt6ct.conf:", machine.succeed("ls -la /home/rime/.config/qt6ct; cat /home/rime/.config/qt6ct/qt6ct.conf || true"))
            machine.screenshot("${id}-then-hyprland")
            if ID == "cosmic":
                # Measured, not asserted (desktops.md §12.17, Not covered): COSMIC left an empty qt6ct.conf in the
                # home, which qt6ct reads instead of Rime's default.
                print("Hyprland after COSMIC, Qt window luminance:", hqt["windowLuminance"])
            else:
                assert hqt["windowLuminance"] < 0.1, f"a Qt app in Rime's Hyprland is light: {hqt}"
      '';
    };

  mk = id: muts: lookTest { inherit id; } // { mutants = lib.genAttrs muts (m: lookTest { inherit id; mutant = m; }); };
  all = [ "numlock" "numlock-forced" "reset-at-login" "reset-on-update" "logout-hang" ];
in
{
  desktops-look-gnome = mk "gnome" ([ "teal" "light" "cursor" "wallpaper" "seeded" ] ++ all);
  desktops-look-kde = mk "kde" ([ "breeze" "accent" "qt6ct" ] ++ all);
  desktops-look-cosmic = mk "cosmic" ([ "light" "cursor" "cosmic-accent" ] ++ all);
}
