# The login screen and the lock screen have no light frame at their edges, with and without another desktop
# (checks.greet-lock-edges, -gnome, -kde, -cosmic).
#
# Both surfaces blur the wallpaper over a fallback gradient whose bottom colour is the accent. With MultiEffect's
# default padding the blur faded out over the outer ~48 px and the gradient showed through: a frame round every
# output, white for an accent of #ffffff (files/desktop/rime-greet/GreetSurface.qml; Rime Shell's
# src/windows/Lockscreen.qml). Each check boots Rime's desktop (rime-greet on sway, Hyprland, Rime Shell), with one
# other desktop on where named, and:
#   1. greeter: the user's wallpaper is one flat colour and their accent #ffffff, published by the real
#      rime-greet-publish from the files the Shell keeps (~/.curr_wall, ~/.cache/rime-shell/colors.json); QEMU's
#      screen must be the backdrop's colour on every pixel of its outermost rows and columns, read 80 px in from
#      the corners. A flat wallpaper blurs to itself, so anything else at an edge is something showing through it;
#   2. lock: logs in through the greeter with the typed password, locks Rime Shell over IPC (as hypridle and the
#      keybind do), the same assertion on the lock screen;
#   3. the Qt and GTK theme variables in the greeter's and the Shell's environment are printed, not asserted: with
#      COSMIC on, the greeter gets QT_QPA_PLATFORMTHEME=qt5ct, and its edges are still clean.
#
# Rendering: the VM has no 3D GPU. sway renders with pixman and Qt uses Mesa's llvmpipe (LIBGL_ALWAYS_SOFTWARE). The
# other VM tests set QT_QUICK_BACKEND=software, which draws no MultiEffect at all, so this one must not.
#
# The lock half needs a Rime Shell with its own fix, and the Shell is the flake's `rime-shell` input. `lockFixPinned`
# says whether the pinned Shell has it, and checks.greet-lock-edges-pin fails whenever that disagrees with the pinned
# Lockscreen.qml: a bump that brings the fix in turns it red until the lock half is switched on, and once on, a Shell
# without the fix fails the lock half at its first assertion. While it is off the four checks prove the greeter only.
#
# Mutants (checks.greet-lock-edges.mutants.greeter and .lock, each must FAIL at its own surface): GreetSurface.qml,
# or Lockscreen.qml, with the `autoPaddingEnabled: false` line removed, bind-mounted over the store file inside the
# VM before the greeter, or the Shell, starts. .mutants.lock needs a Shell with the fix (run it with
# --override-input rime-shell <a tree that has it> until the pin does). Neither is built by CI.
{ pkgs, self }:

let
  inherit (pkgs) lib;

  # Whether the pinned rime-shell input's Lockscreen.qml has `autoPaddingEnabled: false` (see the header). Not computed
  # from the pin on purpose: a computed switch would turn the lock half off, unseen, for a Shell that lost the fix.
  lockFixPinned = true;
  pinnedLockscreen = "${self.inputs.rime-shell}/src/windows/Lockscreen.qml";

  # 1920x1080 of one colour, (40, 90, 140).
  flatWall = pkgs.runCommand "rime-flat-wallpaper.png" { nativeBuildInputs = [ pkgs.python3 ]; } ''
    python3 - $out <<'PY'
    import struct, sys, zlib
    w, h = 1920, 1080
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    raw = (b"\x00" + bytes((40, 90, 140)) * w) * h
    with open(sys.argv[1], "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))
    PY
  '';

  colors = pkgs.writeText "colors.json" ''
    {
        "background": "#131313",
        "active":     "#ffffff",
        "text":       "#e2e2e2",
        "subtext":    "#c6c6c6",
        "border":     "#474747",
        "iconFont":   "#d4d4d4"
    }
  '';

  mkTest =
    {
      name,
      desktop ? null,
      # null, or the surface whose fix is taken out: "greeter" or "lock"
      mutate ? null,
      # the lock half (subtest 2) runs
      lock ? lockFixPinned,
    }:
    pkgs.testers.runNixOSTest {
      inherit name;
      node.pkgsReadOnly = false;
      extraPythonPackages = p: [ p.pillow ];

      nodes.machine =
        { lib, ... }:
        {
          imports = [ self.nixosModules.default ];

          rime.services.enable = true;
          rime.desktop.enable = true;
          rime.desktops = lib.optionalAttrs (desktop != null) { ${desktop}.enable = true; };

          users.users.rime = {
            isNormalUser = true;
            uid = 1000;
            initialPassword = "rime";
            extraGroups = [ "wheel" "video" "audio" "networkmanager" ];
          };

          virtualisation = {
            memorySize = 6144;
            cores = 4;
            qemu.options = [ "-vga none" "-device virtio-gpu-pci,xres=1280,yres=800" ];
          };
          environment.sessionVariables = {
            WLR_RENDERER = "pixman";
            LIBGL_ALWAYS_SOFTWARE = "1";
          };
          systemd.services.rime-flathub-setup.enable = lib.mkForce false;
          systemd.timers.rime-update-check.enable = lib.mkForce false;
          systemd.tmpfiles.rules = [ "f+ /var/lib/rime-greet/last-session 0644 greetd greetd - hyprland" ];
        };

      testScript = ''
        import shlex
        import time
        from PIL import Image

        MUTATE = "${toString mutate}"
        LOCK = ${if lock then "True" else "False"}
        SHELL_DIR = "/run/current-system/sw/share/rime-shell"

        def user(cmd):
            env = "export XDG_RUNTIME_DIR=/run/user/1000; "
            return "su - rime -c " + shlex.quote(env + cmd)

        # The wallpaper (40, 90, 140) as both surfaces dim it (brightness -0.30, saturation -0.10, a 0.35 black scrim):
        # (0, 8, 38), measured on llvmpipe here and on a GPU. Clean edges round any other uniform fill prove nothing
        # about the wallpaper, so the backdrop itself must be this colour.
        DIMMED = (0, 8, 38)

        def is_backdrop(ref, spread):
            return spread <= 3 and all(abs(a - b) <= 6 for a, b in zip(ref, DIMMED))

        def edges(name):
            # QEMU's screen, as the person sees it. The backdrop is read 80 px in from each corner (outside the band
            # the blur's padding faded); every pixel of the outermost rows and columns must be within 4 levels of it.
            # The surface is judged once it has settled: its dimmed, blurred wallpaper is up (the four interior points
            # agree and are DIMMED) and the outermost rows and columns are byte for byte what they were one poll
            # earlier. Before that the screen is the compositor's background, the fallback gradient alone (dark at the
            # top, #ffffff at the bottom), the desktop's own undimmed wallpaper before the lock paints, or the lock
            # still pouring in from the top (its bottom rows still black); llvmpipe can take a while, so it is polled,
            # not slept for.
            deadline = time.monotonic() + 180
            prev = None
            while True:
                machine.screenshot(name)
                im = Image.open(f"{machine.out_dir}/{name}.png").convert("RGB")
                w, h = im.size
                raw = im.tobytes()
                def at(x: int, y: int) -> tuple[int, int, int]:
                    i = 3 * (y * w + x)
                    return (raw[i], raw[i + 1], raw[i + 2])
                inner = [at(80, 80), at(w - 81, 80), at(80, h - 81), at(w - 81, h - 81)]
                ref = inner[0]
                spread = max(abs(a - b) for p in inner for a, b in zip(p, ref))
                rim = (raw[: 3 * w], raw[3 * w * (h - 1):], bytes(c for y in range(h) for c in at(0, y)),
                       bytes(c for y in range(h) for c in at(w - 1, y)))
                settled = is_backdrop(ref, spread) and rim == prev
                if settled or time.monotonic() > deadline:
                    break
                print(f"{name}: not settled yet: backdrop {ref}, interior spread {spread}, rim unchanged {rim == prev}")
                prev = rim
                time.sleep(2)
            def worst(points):
                return max((max(abs(a - b) for a, b in zip(at(x, y), ref)), (x, y), at(x, y)) for x, y in points)
            # Not where Drift's two black plates meet the edge (190 px wide at the top, 404 at the bottom, a 10 px
            # curve either side; the lock screen draws them smaller on a screen this low): those must be there, and
            # black.
            def beside(y, half):
                return [(x, y) for x in range(w) if abs(x - w / 2) > half]
            missing = [(w // 2 + dx, y) for y, half in ((0, 60), (h - 1, 130)) for dx in (-half, 0, half)
                       if at(w // 2 + dx, y) != (0, 0, 0)]
            res = {
                "top": worst(beside(0, 107)),
                "bottom": worst(beside(h - 1, 214)),
                "left": worst([(0, y) for y in range(h)]),
                "right": worst([(w - 1, y) for y in range(h)]),
            }
            print(f"{name}: {w}x{h}, backdrop {ref} (interior spread {spread}); "
                  + ", ".join(f"{k} worst {d} at {xy} {p}" for k, (d, xy, p) in res.items()))
            assert settled, \
                f"{name}: the dimmed, blurred wallpaper {DIMMED} never settled on the screen in 180 s (backdrop {ref}, interior spread {spread})"
            assert not missing, f"{name}: Drift's plates are not at the edges: {missing}"
            bad = {k: v for k, v in res.items() if v[0] > 4}
            assert not bad, f"{name}: a frame at the edges: {bad}"

        def theme_env(pid, who):
            env = machine.succeed(f"tr '\\0' '\\n' < /proc/{pid}/environ").splitlines()
            found = [l for l in env if l.split("=", 1)[0] in (
                "QT_QPA_PLATFORMTHEME", "QT_STYLE_OVERRIDE", "QT_QUICK_CONTROLS_STYLE", "QT_QUICK_BACKEND",
                "GTK_THEME", "XCURSOR_THEME", "XCURSOR_SIZE")]
            print(f"{who} theme environment: {found}")
            return found

        def mutate(path):
            # The cause put back: the one line that turns the padding off, removed, over the store file.
            tmp = "/tmp/" + path.split("/")[-1]
            machine.succeed(f"test \"$(grep -c '^ *autoPaddingEnabled: false$' {path})\" = 1"
                            f" && sed '/^ *autoPaddingEnabled: false$/d' {path} > {tmp}"
                            f" && test \"$(wc -l < {tmp})\" = \"$(($(wc -l < {path}) - 1))\""
                            f" && mount --bind {tmp} {path}"
                            f" && ! grep -q 'autoPaddingEnabled: false' {path}")

        machine.wait_for_unit("multi-user.target")

        # The user's wallpaper and accent, where Rime Shell keeps them.
        machine.succeed("install -d -o rime -g users /home/rime/.cache /home/rime/.cache/rime-shell"
                        " /home/rime/.config /home/rime/.config/rime-shell /home/rime/.config/rime-shell/src"
                        " /home/rime/.config/rime-shell/src/user_data")
        machine.succeed("install -o rime -g users -m 644 ${flatWall} /home/rime/.curr_wall")
        machine.succeed("install -o rime -g users -m 644 ${colors} /home/rime/.cache/rime-shell/colors.json")
        machine.succeed("printf '{\"currentWall\":\"/home/rime/.curr_wall\",\"wallpaperDir\":\"~/Pictures\",\"scheme\":\"content\"}'"
                        " > /home/rime/.config/rime-shell/src/user_data/wallpaper.json"
                        " && chown rime:users /home/rime/.config/rime-shell/src/user_data/wallpaper.json")
        # Rime's Hyprland config, as rime-shell-firstrun seeds it on a real first login (nix/tests/desktop.nix).
        machine.succeed("install -d -o rime -g users /home/rime/.config/hypr")
        machine.succeed("cp -r /run/current-system/sw/share/rime/hypr/. /home/rime/.config/hypr/")
        machine.succeed("grep -rl '@KB_' /home/rime/.config/hypr | xargs -r sed -i -e 's|@KB_LAYOUT@|us|g' -e 's|@KB_VARIANT@||g'")
        machine.succeed("chown -R rime:users /home/rime/.config/hypr")

        with subtest("the greeter: the published wallpaper and accent, no frame"):
            machine.wait_for_unit("greetd.service")
            machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'")
            machine.succeed("systemctl restart rime-greet-publish.service")
            machine.succeed("test \"$(cat /var/lib/rime-greet/accents/rime)\" = '#ffffff'")
            machine.succeed("cmp ${flatWall} /var/lib/rime-greet/wallpapers/rime.png")
            machine.succeed("printf rime > /var/lib/rime-greet/last-user && chown greetd:greetd /var/lib/rime-greet/last-user")
            surface = machine.succeed(
                "tr '\\0' '\\n' < /proc/$(pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml' | head -n1)/cmdline"
                " | grep -o '/nix/store/[^ ]*/share/rime-greet/' | head -n1").strip() + "GreetSurface.qml"
            machine.succeed(f"grep -q 'autoPaddingEnabled: false' {surface}")
            if MUTATE == "greeter":
                mutate(surface)
            machine.succeed("systemctl restart greetd")
            machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'")
            machine.sleep(2)
            qs = machine.succeed("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml' | head -n1").strip()
            theme_env(qs, "greeter")
            edges("greeter-edges${lib.optionalString (desktop != null) "-${desktop}"}")

        if not LOCK:
            print("the lock half is off: the pinned rime-shell has no autoPaddingEnabled fix (lockFixPinned)")
        else:
            with subtest("the lock screen: no frame"):
                lock_qml = f"{SHELL_DIR}/src/windows/Lockscreen.qml"
                machine.succeed(f"grep -q 'autoPaddingEnabled: false' $(readlink -f {lock_qml})")
                if MUTATE == "lock":
                    mutate(machine.succeed(f"readlink -f {lock_qml}").strip())
                machine.send_chars("rime\n")  # the remembered user: focus is on the password field
                machine.wait_until_succeeds("ls /run/user/1000/hypr/*/.socket.sock", timeout=180)
                machine.wait_until_succeeds(f"pgrep -u rime -f 'quickshell -c {SHELL_DIR}'", timeout=120)
                shell = machine.succeed(f"pgrep -u rime -f 'quickshell -c {SHELL_DIR}' | head -n1").strip()
                theme_env(shell, "Rime Shell")
                # At start the Shell renders theme outputs it finds missing with matugen, from the wallpaper, and that
                # rewrites colors.json (seen: active #9fcaff). Let it finish, then put the #ffffff palette back: the
                # Shell watches the file.
                machine.sleep(20)
                machine.wait_until_fails("pgrep -u rime -f 'matugen image'", timeout=120)  # uid rime: not this shell
                machine.succeed("install -o rime -g users -m 644 ${colors} /home/rime/.cache/rime-shell/colors.json")
                machine.sleep(3)
                wl = machine.succeed("cd /run/user/1000 && ls wayland-? | head -n1").strip()
                # As hypridle and the keybind lock (lock_cmd); retried until the Shell's IPC is up.
                machine.wait_until_succeeds(user(f"WAYLAND_DISPLAY={wl} qs -c {SHELL_DIR} ipc call lockscreen lock"), timeout=120)
                try:
                    # The Shell's own record that the session lock is held and engaged (nix/tests/hypr-lua.nix).
                    machine.wait_until_succeeds("grep -q '\"engaged\": *true' /run/user/1000/rime-shell/lock-held.json", timeout=60)
                    edges("lock-edges${lib.optionalString (desktop != null) "-${desktop}"}")
                    # The accent the lock was judged with is still the #ffffff one.
                    machine.succeed("grep -q '\"active\": *\"#ffffff\"' /home/rime/.cache/rime-shell/colors.json")
                finally:
                    print(machine.execute("cat /home/rime/.cache/rime-shell/colors.json /run/user/1000/rime-shell/lock-held.json")[1])
                    print(machine.execute(user(f"WAYLAND_DISPLAY={wl} qs -c {SHELL_DIR} log 2>&1 | tail -n 40"))[1])
      '';
    };

  checks = {
    greet-lock-edges = mkTest { name = "greet-lock-edges"; };
    greet-lock-edges-gnome = mkTest { name = "greet-lock-edges-gnome"; desktop = "gnome"; };
    greet-lock-edges-kde = mkTest { name = "greet-lock-edges-kde"; desktop = "kde"; };
    greet-lock-edges-cosmic = mkTest { name = "greet-lock-edges-cosmic"; desktop = "cosmic"; };

    # lockFixPinned against the pinned Shell, both ways (see the header).
    greet-lock-edges-pin = pkgs.runCommand "greet-lock-edges-pin" { } ''
      f=${pinnedLockscreen}
      test -f "$f" || { echo "the pinned rime-shell has no src/windows/Lockscreen.qml" >&2; exit 1; }
      n=$(grep -c '^ *autoPaddingEnabled: false$' "$f" || [ $? = 1 ])
      echo "pinned Lockscreen.qml: $n autoPaddingEnabled line(s); lockFixPinned = ${lib.boolToString lockFixPinned}"
      ${if lockFixPinned then ''
        [ "$n" -ge 1 ] || { echo "lockFixPinned is true but the pinned Shell's lock has no autoPaddingEnabled fix" >&2; exit 1; }
      '' else ''
        [ "$n" = 0 ] || { echo "the pinned Shell's lock has the fix: set lockFixPinned = true in nix/tests/greet-lock-edges.nix" >&2; exit 1; }
      ''}
      touch $out
    '';
  };
in
checks
// {
  # The mutants are attributes of the check (checks.x86_64-linux.greet-lock-edges.mutants.*), not checks themselves.
  greet-lock-edges = checks.greet-lock-edges // {
    mutants.greeter = mkTest { name = "greet-lock-edges-mutant-greeter"; mutate = "greeter"; };
    mutants.lock = mkTest { name = "greet-lock-edges-mutant-lock"; mutate = "lock"; lock = true; };
  };
}
