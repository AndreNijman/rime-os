# Plasma users who were there before Rime's look, after the update that brings it (docs/nixos/desktops.md §12.20,
# "Existing Plasma users").
#
#   desktops-plasma-upgrade   Plasma on the shipped profile, booted first WITHOUT Rime's look (no /etc/xdg/kdeglobals:
#       Plasma's own Breeze, as before docs §12.17), with three users who have logged in there:
#         alice  never picked anything;
#         bob    picked Breeze Light, which was then the default (plasma-apply-colorscheme, what System Settings >
#                Colours runs);
#         carol  picked Breeze Classic, which was not.
#       Then the update: a specialisation with Rime's kdeglobals back, switched to with `switch-to-configuration test`
#       and greetd restarted, the homes kept. At the next login, read with Plasma's own reader (kreadconfig6) and by a
#       Qt 6 app and the portal in the session:
#         alice  Rime's global theme, Breeze Dark, Rime Blue as the accent, Adwaita cursor; a Qt app dark; the portal's
#                color-scheme prefer-dark (startplasma rebuilt ~/.config/kdedefaults for the new global theme);
#         carol  Breeze Classic kept, a Qt app light, the portal's prefer-light;
#         bob    measured, not asserted: Plasma writes a choice to the home only when it differs from the default, so
#                picking Breeze Light left nothing there and the new default applies. The user's own [General] and [KDE]
#                groups are printed before and after. bob then picks Breeze Light again, and it must stay: at the next
#                login, and after a second update (another specialisation, one more file).
#       Before the update alice is asserted on Plasma's own global theme and light, bob on Breeze Light, carol on
#       Breeze Classic, so the check proves a change.
#
# Mutants (passthru.mutants; each must FAIL):
#   stale   neither update brings /etc/xdg/kdeglobals: nothing changes for alice
{ pkgs, self }:

let
  inherit (pkgs) lib;
  look = import ../desktops/look.nix;
  probe =
    let py = pkgs.python3.withPackages (ps: [ ps.pyqt6 ]);
    in pkgs.writeShellScript "rime-look-probe" ''exec ${py}/bin/python3 -I ${./desktops-look-probe.py} "$@"'';

  upgradeTest = { mutant ? false }:
    pkgs.testers.runNixOSTest {
      name = "rime-desktops-plasma-upgrade" + lib.optionalString mutant "-mutant-stale";
      node.pkgsReadOnly = false;
      globalTimeout = 2 * 3600;

      nodes.machine = { lib, ... }: {
        imports = [ self.nixosModules.default ../hosts/profile.nix ];
        rime.gaming.enable = lib.mkForce false;
        rime.desktops.kde.enable = true;
        users.users = lib.genAttrs [ "alice" "bob" "carol" ] (u: {
          isNormalUser = true;
          initialPassword = u;
          extraGroups = [ "video" "audio" ];
        });
        virtualisation = {
          memorySize = 4096;
          cores = 4;
          qemu.options = [ "-vga none" "-device virtio-gpu-pci,xres=1920,yres=1080" ];
        };
        environment.sessionVariables.QT_QUICK_BACKEND = "software";
        environment.etc."xdg/plasma-workspace/env/rime-test-qtquick.sh".text = "unset QT_QUICK_BACKEND\n";
        systemd.services.rime-flathub-setup.enable = lib.mkForce false;
        systemd.timers.rime-update-check.enable = lib.mkForce false;
        systemd.timers.fwupd-refresh.enable = lib.mkForce false;
        systemd.tmpfiles.rules = [ "f+ /var/lib/rime-greet/last-session 0644 greetd greetd - plasma" ];

        # Before: Plasma's own look (no Rime kdeglobals). The update brings it back.
        environment.etc."xdg/kdeglobals".enable = lib.mkForce false;
        specialisation.update.configuration.environment.etc."xdg/kdeglobals".enable = lib.mkOverride 10 (!mutant);
        # The second update: the same, rebuilt with one more file.
        specialisation.update2.configuration = {
          environment.etc."xdg/kdeglobals".enable = lib.mkOverride 10 (!mutant);
          environment.etc."rime-test-update2".text = "a second update\n";
        };
      };

      testScript = ''
        import json, re, shlex

        LOOK = json.loads('${builtins.toJSON look}')
        PROBE = "${probe}"
        GDBUS = "${pkgs.glib.bin}/bin/gdbus"
        RIME_BLUE = ",".join(map(str, LOOK["accentRgb"]))
        failed = []

        def expect(ok, what):
            print(("ok: " if ok else "FAILED: ") + str(what))
            if not ok:
                failed.append(str(what))

        def running(user, proc):
            return f"pgrep -u {user} -f -- '^([^ ]*/)?\\.?{proc}(-wrapped)?( |$)'"

        def greeter_up():
            machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=120)
            machine.sleep(8)

        def login(user):
            # rime-greet fills in the last user who logged in and puts the cursor in the password field, so typing a
            # second user's name there is a wrong password (measured: bob's login after alice's timed out). Name the
            # user the way the greeter remembers one, restart it, and type only the password.
            machine.succeed(
                f"printf %s {user} > /var/lib/rime-greet/last-user",
                "chown --reference=/var/lib/rime-greet /var/lib/rime-greet/last-user",
                "systemctl restart greetd",
            )
            greeter_up()
            machine.send_chars(f"{user}\n")
            try:
                machine.wait_until_succeeds(running(user, "plasmashell"), timeout=200)
            except Exception:
                machine.screenshot(f"login-failed-{user}")
                print(machine.execute("loginctl list-sessions; journalctl -b -q -u greetd --no-pager | tail -n 40")[1])
                raise
            machine.sleep(50)  # Plasma's first-login work, and past the greeter watchdog's 45 s grace

        def logout(user):
            machine.succeed(f"loginctl terminate-user {user}")
            machine.wait_until_fails(f"pgrep -u {user}", timeout=60)
            greeter_up()

        def env_of(user):
            pid = machine.succeed(running(user, "plasmashell") + " | head -n1").strip()
            out = machine.succeed(f"tr '\\0' '\\n' < /proc/{pid}/environ")
            return dict(l.split("=", 1) for l in out.splitlines() if "=" in l)

        def as_user(user, env, cmd):
            e = dict(env, LC_ALL="C")
            return f"runuser -u {user} -- env -i " + " ".join(shlex.quote(f"{k}={v}") for k, v in sorted(e.items())) + " " + cmd

        def read(user):
            env = env_of(user)
            def kread(f, group, key):
                return machine.succeed(as_user(user, env, f"kreadconfig6 --file {f} --group {shlex.quote(group)} --key {key}")).strip()
            status, out = machine.execute(as_user(user, env,
                f"{GDBUS} call --session --dest org.freedesktop.portal.Desktop --object-path /org/freedesktop/portal/desktop"
                " --method org.freedesktop.portal.Settings.ReadOne org.freedesktop.appearance color-scheme"))
            m = re.search(r"uint32 (\d+)", out)
            r = {
                "lnf": kread("kdeglobals", "KDE", "LookAndFeelPackage"),
                "scheme": kread("kdeglobals", "General", "ColorScheme"),
                "accent": kread("kdeglobals", "General", "AccentColor"),
                "view": kread("kdeglobals", "Colors:View", "BackgroundNormal"),
                "selection": kread("kdeglobals", "Colors:Selection", "BackgroundNormal"),
                "focus": kread("kdeglobals", "Colors:Window", "DecorationFocus"),
                "kdedefaults": machine.succeed(f"cat /home/{user}/.config/kdedefaults/package 2>/dev/null || echo none").strip(),
                "cursor": kread("kcminputrc", "Mouse", "cursorTheme"),
                "portalScheme": int(m.group(1)) if m else None,
                "qt": json.loads(machine.succeed(as_user(user, env, f"{PROBE} qt"))),
                # The user's own [General] and [KDE] groups: which choices Plasma wrote to the home.
                "ownKdeglobals": machine.succeed(f"sed -n '/^\\[General\\]/,/^$/p;/^\\[KDE\\]/,/^$/p' /home/{user}/.config/kdeglobals 2>/dev/null || true"),
            }
            print(f"{user}:", json.dumps(r, indent=1))
            return r

        def light(r):
            return r["qt"]["windowLuminance"] > 0.5

        start_all()
        machine.wait_for_unit("multi-user.target")
        machine.wait_for_unit("greetd.service")
        greeter_up()

        def pick(user, scheme):
            machine.succeed(as_user(user, env_of(user), f"plasma-apply-colorscheme {scheme}"))
            machine.sleep(5)

        def switch(spec):
            # From the booted system's specialisations: once switched, /run/current-system has none of its own.
            machine.succeed(f"/run/booted-system/specialisation/{spec}/bin/switch-to-configuration test")
            machine.succeed("systemctl restart greetd")
            greeter_up()

        def keeps(user, scheme, tag):
            r = read(user)
            expect(r["scheme"] == scheme, f"{tag}: {user}'s colour scheme is {r['scheme']!r}, not {scheme}")
            expect(light(r), f"{tag}: a Qt app is dark for {user}: {r['qt']}")
            expect(r["portalScheme"] == 2, f"{tag}: the portal's color-scheme for {user} is {r['portalScheme']}")
            return r

        with subtest("before the update: Plasma's own look; bob picks Breeze Light, carol Breeze Classic"):
            machine.fail("test -e /etc/xdg/kdeglobals")
            login("alice")
            a = read("alice")
            expect(a["lnf"] != "org.rimeos.desktop" and light(a), f"alice before the update: {a['lnf']}, Qt {a['qt']}")
            logout("alice")
            for user, scheme in (("bob", "BreezeLight"), ("carol", "BreezeClassic")):
                login(user)
                pick(user, scheme)
                keeps(user, scheme, "before the update")
                logout(user)
            assert not failed, f"the state before the update is not what it should be: {failed}"

        with subtest("the update brings Rime's look, the homes kept"):
            switch("update")
            print(machine.succeed("cat /etc/xdg/kdeglobals 2>&1 || true"))

        with subtest("alice, who never picked anything: Rime's look"):
            login("alice")
            a = read("alice")
            expect(a["lnf"] == "org.rimeos.desktop", f"alice's global theme is {a['lnf']!r}")
            expect(a["scheme"] == "BreezeDark", f"alice's colour scheme is {a['scheme']!r}")
            expect(a["accent"] == RIME_BLUE, f"alice's accent is {a['accent']!r}")
            expect(a["cursor"] == LOOK["cursor"]["theme"], f"alice's cursor is {a['cursor']!r}")
            expect(not light(a), f"a Qt app is light for alice: {a['qt']}")
            expect(a["portalScheme"] == 1, f"the portal's color-scheme for alice is {a['portalScheme']}")
            machine.screenshot("alice-after")
            logout("alice")

        with subtest("carol, who picked Breeze Classic (not the default): kept"):
            login("carol")
            keeps("carol", "BreezeClassic", "after the update")
            logout("carol")

        with subtest("bob, who picked Breeze Light while it was the default: measured, then picks it again"):
            login("bob")
            b = read("bob")
            print(f"MEASURED bob after the update: scheme {b['scheme']}, Qt light {light(b)}, portal {b['portalScheme']}")
            machine.screenshot("bob-after")
            pick("bob", "BreezeLight")
            keeps("bob", "BreezeLight", "bob's second pick")
            logout("bob")
            login("bob")
            keeps("bob", "BreezeLight", "bob's next login")
            logout("bob")

        with subtest("a second update: bob's Breeze Light stays"):
            switch("update2")
            machine.succeed("test -e /etc/rime-test-update2")
            login("bob")
            keeps("bob", "BreezeLight", "after the second update")

        assert not failed, f"{len(failed)} check(s) did not hold: {failed}"
      '';
    };
in
{
  desktops-plasma-upgrade = upgradeTest { } // { mutants.stale = upgradeTest { mutant = true; }; };
}
