# Rime's desktop in a VM: boots to rime-greet (greetd, sway, VT 1), logs in through the greeter with the
# keyboard, and Hyprland starts as the user with Rime's own Lua config. Also checks the keyring PAM
# wiring, the session list and the portal/audio services the sessions rely on, and that a user whose
# Hyprland last ran an older version (a machine moved from bootc, or any Hyprland bump) gets no
# "updated to 0.57.0" window: appearance.lua's ecosystem.no_update_news (docs/nixos/bridge.md). And default
# applications in every Rime session (Hyprland, niri, labwc): with an app in the system Flatpak export dir claiming
# the types, folders still open in Thunar and each listed type in its listed app, by xdg-mime and gio alike, and a
# user's ~/.config/mimeapps.list choice still wins.
# Mutants (checks.x86_64-linux.desktop.mutants.<name>; each must FAIL):
#   update-news       the shipped appearance.lua without the knob
#   session-defaults  no /etc/xdg/<desktop>-mimeapps.list for Rime's sessions (folders open in the Flatpak app)
{ pkgs, self }:

let
  # A gnome-keyring binary keyring with no items whose password is "rime" (the test account's), in the
  # format rime-keyring-login reads (gkm-secret-binary.c: header, salt, iterated SHA-256 -> AES-128-CBC,
  # MD5 of the plaintext up front). Seeded as the user's DEFAULT keyring so the login has to move it.
  keyringFixture = pkgs.runCommand "rime-test-keyring" { nativeBuildInputs = [ pkgs.python3 pkgs.openssl ]; } ''
    python3 - "$out" <<'PY'
    import hashlib, struct, subprocess, sys
    password, salt, iterations = b"rime", bytes(range(1, 9)), 1953
    def string(b): return struct.pack(">I", len(b)) + b
    plain = bytearray(16)                      # MD5 placeholder, then the items' data (none)
    plain[:16] = hashlib.md5(bytes(plain[16:])).digest()
    digest = hashlib.sha256(password + salt).digest()
    for _ in range(iterations - 1):
        digest = hashlib.sha256(digest).digest()
    blob = subprocess.run(["openssl", "enc", "-aes-128-cbc", "-nopad", "-K", digest[:16].hex(),
                           "-iv", digest[16:32].hex()], input=bytes(plain), capture_output=True, check=True).stdout
    data = (b"GnomeKeyring\n\r\0\n" + b"\0\0\0\0" + string(b"Default keyring") + bytes(16)
            + struct.pack(">II", 0, 0) + struct.pack(">I", iterations) + salt + bytes(16)
            + struct.pack(">I", 0) + struct.pack(">I", len(blob)) + blob)
    open(sys.argv[1], "wb").write(data)
    PY
  '';
  test = pkgs.testers.runNixOSTest {
    name = "rime-desktop";

    node.pkgsReadOnly = false;

    nodes.machine = { lib, ... }: {
      imports = [ self.nixosModules.default ];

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
        # virtio-gpu: a KMS device Mesa's software rasteriser can drive (GBM + EGL on llvmpipe).
        qemu.options = [ "-vga none" "-device virtio-gpu-pci,xres=1280,yres=800" ];
      };

      # VM-only graphics knobs, through pam_env so they reach the greeter session and the user session.
      # sway's GLES2 renderer does not run on QEMU's GPU (nixpkgs nixos/tests/sway.nix), so the greeter
      # host renders with pixman, and Qt Quick then draws into shared memory instead of EGL.
      environment.sessionVariables = {
        WLR_RENDERER = "pixman";
        QT_QUICK_BACKEND = "software";
      };

      # No network in the test VM: the Flathub oneshot would only retry.
      systemd.services.rime-flathub-setup.enable = lib.mkForce false;
    };

    testScript =
      { nodes, ... }:
      ''
      import re
      import shlex
      ${builtins.readFile ./lib/mime-defaults.py}
      MIME_GIO = "${pkgs.glib.bin}/bin/gio"

      def as_rime(cmd):
          return "su - rime -c " + shlex.quote("export XDG_RUNTIME_DIR=/run/user/1000; " + cmd)

      machine.wait_for_unit("multi-user.target")

      with subtest("PAM: greetd's stack unlocks gnome-keyring and runs rime-keyring-login"):
          machine.succeed("grep -E '^auth .*pam_gnome_keyring.so' /etc/pam.d/login")
          machine.succeed("grep -E '^session .*pam_gnome_keyring.so.*auto_start' /etc/pam.d/login")
          machine.succeed("grep -E '^auth substack login' /etc/pam.d/greetd")
          machine.succeed("grep -E '^auth optional .*pam_exec.so quiet expose_authtok .*rime-keyring-login' /etc/pam.d/greetd")
          # the hook sits after the password check, never before it
          machine.succeed("awk '/^auth substack login/{s=NR} /rime-keyring-login/{h=NR} END{exit !(s && h > s)}' /etc/pam.d/greetd")

      with subtest("a Flatpak launcher written on bootc Rime starts flatpak (Exec=/usr/bin/flatpak run …)"):
          machine.succeed("test \"$(readlink /usr/bin/flatpak)\" = /run/current-system/sw/bin/flatpak")
          machine.succeed("/usr/bin/flatpak --version | grep -E '^Flatpak [0-9]'")

      with subtest("sessions: only Rime's, under their product names"):
          out = machine.succeed("grep -h '^Name=' /etc/rime/wayland-sessions/*.desktop | sort")
          print(out)
          names = sorted(l.strip() for l in out.strip().splitlines())
          assert names == ["Name=Rime Floating", "Name=Rime Safe Graphics", "Name=Rime Scrolling", "Name=Rime Tiling"], names
          # One word per Exec: greetd joins rime-greet's `sh -lc <Exec>` with spaces, so `sh -lc` would run only the
          # first word of a longer one. Rime's environment comes from the session's wrapper.
          machine.fail("grep -E '^Exec=.*[[:space:]]' /etc/rime/wayland-sessions/*.desktop")
          wrapper = machine.succeed("sed -n 's/^Exec=//p' /etc/rime/wayland-sessions/hyprland.desktop").strip()
          machine.succeed(f"grep -E '^exec /nix/store/[^ ]*/bin/start-hyprland \"\\$@\"$' {wrapper}")
          machine.succeed(f"grep -x 'export QT_QPA_PLATFORMTHEME=qt6ct ELECTRON_OZONE_PLATFORM_HINT=auto' {wrapper}")

      with subtest("Rime's Hyprland config is seeded for the user (rime-shell-firstrun's job on a real login)"):
          machine.succeed("install -d -o rime -g users /home/rime/.config /home/rime/.config/hypr")
          machine.succeed("cp -r /run/current-system/sw/share/rime/hypr/. /home/rime/.config/hypr/")
          # firstrun's render_hypr_tmpl: no system keymap set here, so its fallback (us, no variant)
          machine.succeed("grep -rl '@KB_' /home/rime/.config/hypr | xargs -r sed -i -e 's|@KB_LAYOUT@|us|g' -e 's|@KB_VARIANT@||g'")
          machine.fail("grep -r '@KB_' /home/rime/.config/hypr")
          machine.succeed("chown -R rime:users /home/rime/.config/hypr")
          # The user's Hyprland last ran 0.56 (bootc before 2026.11.01, or any machine before a Hyprland bump):
          # 0.57's VersionKeeper takes its "updated" path at this login and opens hyprland-update-screen unless
          # ecosystem.no_update_news is set.
          machine.succeed("install -d -o rime -g users /home/rime/.local /home/rime/.local/share /home/rime/.local/share/hyprland")
          machine.succeed("printf 0.56.2 > /home/rime/.local/share/hyprland/lastVersion && chown rime:users /home/rime/.local/share/hyprland/lastVersion")

      with subtest("greeter state: the greeter owns its memory, root owns the published wallpapers"):
          machine.succeed("install -d -o root -g root /var/lib/rime-greet/wallpapers")
          machine.succeed("touch /var/lib/rime-greet/wallpapers/1000.jpg /var/lib/rime-greet/rime-test-state")
          machine.succeed("chown 4242:4242 /var/lib/rime-greet/rime-test-state")  # a bootc machine's greetd uid
          machine.succeed("systemd-tmpfiles --create --prefix=/var/lib/rime-greet")
          machine.succeed("test \"$(stat -c %U /var/lib/rime-greet/rime-test-state)\" = greetd")
          machine.succeed("test \"$(stat -c %U:%G /var/lib/rime-greet/wallpapers/1000.jpg)\" = root:root")
          machine.succeed("test \"$(stat -c %U:%G /var/lib/rime-greet/wallpapers)\" = root:root")
          machine.succeed("rm -f /var/lib/rime-greet/wallpapers/1000.jpg /var/lib/rime-greet/rime-test-state")

      with subtest("the user's default keyring opens with the login password (rime-keyring-login moves it)"):
          kr = "/home/rime/.local/share/keyrings"
          machine.succeed(f"install -d -m 700 -o rime -g users /home/rime/.local /home/rime/.local/share {kr}")
          machine.succeed(f"install -m 600 -o rime -g users ${keyringFixture} {kr}/Default_keyring.keyring")
          machine.succeed(f"printf Default_keyring > {kr}/default && chown rime:users {kr}/default")
          machine.fail(f"test -e {kr}/login.keyring")

      with subtest("boots to rime-greet on VT 1"):
          machine.wait_for_unit("greetd.service")
          # Type=simple, as Fedora's unit: nixpkgs' Type=idle held the greeter until the boot's job queue drained
          # (a median 6 s on a laptop, nix/modules/desktop.nix).
          machine.succeed("systemctl show greetd.service -p Type | grep -x Type=simple")
          # ...and held, bounded, until a real graphics driver has a card (rime-greet-wait-gpu), ahead of rime-greetd.
          pre = machine.succeed("systemctl show greetd.service -p ExecStartPre")
          assert pre.index("rime-greet-wait-gpu") < pre.index("libexec/rime-greetd"), pre
          machine.wait_until_succeeds("pgrep -u greetd -x sway")
          machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'")
          machine.succeed("test \"$(cat /sys/class/tty/tty0/active)\" = tty1")
          # the greeter owns tty1: its logind session sits on VT 1 with class greeter
          machine.wait_until_succeeds(
              "loginctl list-sessions --no-legend | awk '$3==\"greetd\"{print $1}' | head -n1 | "
              "xargs -r -I{} loginctl show-session {} -p VTNr -p Class | tr '\\n' ' ' | grep 'VTNr=1' | grep 'Class=greeter'"
          )
          # 50-rime-keymap: the system keymap (services.xserver.xkb -> 00-keyboard.conf) reaches the
          # manager environment and from there the greeter's sway (NixOS default options, not sway's)
          machine.succeed("systemctl show-environment | grep -x XKB_DEFAULT_LAYOUT=us")
          machine.succeed("systemctl show-environment | grep -x XKB_DEFAULT_OPTIONS=terminate:ctrl_alt_bksp")
          print("greetd's own XKB environment:", machine.succeed(
              "tr '\\0' '\\n' < /proc/$(pgrep -u root -x greetd | head -n1)/environ | grep XKB_ || true"))
          machine.succeed(
              "tr '\\0' '\\n' < /proc/$(pgrep -u greetd -x sway | head -n1)/environ "
              "| grep -x XKB_DEFAULT_OPTIONS=terminate:ctrl_alt_bksp"
          )
          machine.sleep(8)  # let the greeter paint before the screenshot
          machine.screenshot("greeter")
          print(machine.succeed("journalctl -b -u greetd --no-pager | tail -n 40"))

      with subtest("logs in through the greeter and Hyprland starts as the user"):
          machine.send_chars("rime\n")   # no last-user yet: focus starts on the username field
          machine.sleep(2)
          machine.send_chars("rime\n")   # password field
          # Hyprland's IPC socket is the proof it is up (the process name depends on how start-hyprland
          # execs it, so it is printed, not matched)
          machine.wait_until_succeeds("ls /run/user/1000/hypr/*/.socket.sock", timeout=180)
          print(machine.succeed("ps -u rime -o pid,comm,args --no-headers | cut -c1-200"))
          # the user's graphical session is greetd's: on VT 1, class user
          print(machine.succeed("loginctl list-sessions --no-legend"))
          machine.succeed(
              "for s in $(loginctl list-sessions --no-legend | awk '$3==\"rime\"{print $1}'); do "
              "loginctl show-session $s -p VTNr -p Class -p Service | tr '\\n' ' '; echo; done | "
              "grep 'VTNr=1' | grep 'Class=user' | grep 'Service=greetd'"
          )
          sig = machine.succeed("basename \"$(ls -d /run/user/1000/hypr/*/ | head -n1)\"").strip()
          out = machine.wait_until_succeeds(as_rime(f"HYPRLAND_INSTANCE_SIGNATURE={sig} hyprctl version"), timeout=60)
          print(out)
          assert "Hyprland 0.57" in out, out
          # Rime's session environment reached the compositor (D7: set by the session, not globally).
          hypr_env = machine.succeed("tr '\\0' '\\n' < /proc/$(pgrep -u rime -f '^Hyprland --watchdog-fd' | head -n1)/environ")
          assert "QT_QPA_PLATFORMTHEME=qt6ct" in hypr_env.splitlines(), hypr_env
          assert "ELECTRON_OZONE_PLATFORM_HINT=auto" in hypr_env.splitlines(), hypr_env
          errs = machine.succeed(as_rime(f"HYPRLAND_INSTANCE_SIGNATURE={sig} hyprctl configerrors"))
          print("configerrors:", errs)
          assert "ecosystem" not in errs, errs
          machine.sleep(3)
          machine.screenshot("hyprland")

      with subtest("default applications in Rime's sessions: an app claiming a type in a Flatpak export dir does not take it"):
          # Each session's XDG_CURRENT_DESKTOP is its file's DesktopNames (rime-greet passes it, GreetContext.qml);
          # labwc sets labwc:wlroots itself when started without one.
          names = machine.succeed("sed -n 's/^DesktopNames=//p' /etc/rime/wayland-sessions/*.desktop").split()
          desktops = sorted({n.strip(";").replace(";", ":") for n in names} | {"labwc:wlroots"})
          assert desktops == ["Hyprland", "labwc", "labwc:wlroots", "niri"], desktops
          # What each session must resolve: the module's list (nix/modules/desktop.nix rimeSessionMimeapps), taken from
          # the configuration, so a machine missing the file still has every entry checked against it.
          listed = """${nodes.machine.environment.etc."xdg/hyprland-mimeapps.list".text}"""
          want = {k: v for k, v in (l.split("=", 1) for l in listed.splitlines() if "=" in l)}
          assert want.get("inode/directory") == "thunar.desktop", want
          for d in desktops:
              f = f"/etc/xdg/{d.split(':')[0].lower()}-mimeapps.list"
              print(f, machine.succeed(f"cat {f} 2>/dev/null || true"))
          types = sorted(want)
          for t in types:  # shared-mime-info's canonical name: xdg-mime compares the string a file's type query returns
              machine.succeed(f"grep -qx {shlex.quote(t)} /run/current-system/sw/share/mime/types")
          mime_plant(machine, types)
          # The session's environment: Rime Shell's (Hyprland exports XDG_CURRENT_DESKTOP to what it starts).
          shell = "pgrep -u rime -f -- '^([^ ]*/)?\\.?quickshell(-wrapped)?( |$)'"
          machine.wait_until_succeeds(shell, timeout=120)
          env = mime_session_env(machine, machine.succeed(shell + " | head -n1").strip())
          assert env.get("XDG_CURRENT_DESKTOP") == "Hyprland", env.get("XDG_CURRENT_DESKTOP")
          mime_baseline(machine, env, "inode/directory")
          misses = [m for d in desktops for t in types if (m := mime_check(machine, env, t, want[t], d))]
          assert not misses, f"{len(misses)} of {len(desktops) * len(types)} defaults wrong:\n" + "\n".join(misses)
          for d in desktops:
              mime_user_choice(machine, env, "inode/directory", d)
          # And the real thing: the open Rime Shell runs for a folder starts Thunar.
          mime_open_folder(machine, env, "/home/rime/Rime test folder", "thunar")
          mime_unplant(machine)

      with subtest("no Hyprland 'updated' window after a version change (ecosystem.no_update_news)"):
          # VersionKeeper ran (it wrote the running version over the seeded 0.56.2) ...
          machine.wait_until_succeeds("grep -x '0.57.*' /home/rime/.local/share/hyprland/lastVersion", timeout=30)
          opt = ""
          for key in ("ecosystem:no_update_news", "ecosystem.no_update_news"):
              opt = machine.succeed(as_rime(f"HYPRLAND_INSTANCE_SIGNATURE={sig} hyprctl getoption {key}"))
              if "no such option" not in opt:
                  break
          print("ecosystem no_update_news:", opt)
          # ... with the knob set from Rime's appearance.lua ...
          assert re.search(r"^(int|bool): (1|true)$", opt, re.M) and "set: true" in opt, opt
          # ... so it opened no window (its doLater runs on the first event-loop pass; give it time anyway).
          machine.sleep(5)
          machine.fail("ps -u rime -o args= | grep '[h]yprland-update-screen'")
          # ps alone cannot fail here: in this VM (no GPU buffers) hyprland-update-screen SEGFAULTS in
          # hyprtoolkit at its first configure, ~1.5 s after it starts, so it is gone before ps looks (seen with
          # the knob cut AND the getoption assertion above skipped: the check still passed). A launch leaves
          # systemd-coredump's record of process "hyprland-update" in the journal, and nothing else names it.
          machine.fail("journalctl -b --no-pager -o cat | grep -F hyprland-update")
          machine.screenshot("hyprland-no-update-news")

      with subtest("the login password opened the keyring"):
          # the daemon is a nix-wrapped binary (comm ".gnome-keyring-"), so match its path
          machine.wait_until_succeeds("pgrep -u rime -f '/bin/gnome-keyring-daemon .*--login'", timeout=60)
          machine.wait_until_succeeds("test -s /home/rime/.local/share/keyrings/login.keyring", timeout=60)
          # the seeded default keyring became the login keyring, so the login password opens it
          machine.succeed(f"test ! -e {kr}/Default_keyring.keyring")
          machine.succeed(f"test \"$(cat {kr}/default)\" = login")
          print(machine.succeed("journalctl -b -t rime-keyring-login --no-pager"))
          machine.succeed("journalctl -b -t rime-keyring-login --no-pager | grep \"'Default_keyring' keyring is now the login keyring\"")

      with subtest("rime-keyring-login moves nothing while the user's keyring daemon runs"):
          pid = machine.succeed("pgrep -u rime -f '/bin/gnome-keyring-daemon .*--login' | head -n1").strip()
          comm = machine.succeed(f"cat /proc/{pid}/comm").strip()
          print("keyring daemon comm:", comm, machine.succeed(f"stat -c %U /proc/{pid}").strip())
          # the comm the helper's guard is patched to know (nix/modules/desktop.nix keyringLogin)
          assert comm == ".gnome-keyring-", comm
          hook = machine.succeed("grep -o '/nix/store/[^ ]*/libexec/rime-keyring-login' /etc/pam.d/greetd").strip()
          machine.succeed(f"install -m 600 -o rime -g users ${keyringFixture} {kr}/Other.keyring")
          machine.succeed(f"printf Other > {kr}/default && chown rime:users {kr}/default")
          # what pam_exec does at the next login: the password on stdin, as root
          machine.succeed(f"printf 'rime\\0' | env PAM_TYPE=auth PAM_USER=rime {hook}")
          machine.succeed(f"test -e {kr}/Other.keyring")
          machine.succeed(f"test \"$(cat {kr}/default)\" = Other")
          machine.succeed("journalctl -b -t rime-keyring-login --no-pager | grep 'a keyring daemon is already running'")

      with subtest("the session's user services"):
          machine.wait_until_succeeds(as_rime("systemctl --user is-active pipewire.socket"))
          machine.wait_until_succeeds(as_rime("systemctl --user is-active wireplumber.service"))
          # no X11 bell module (it crashes pipewire when Xwayland exits at logout): the merged config says so
          bell = machine.succeed(as_rime("pw-config merge context.properties"))
          print("pipewire context.properties:", bell)
          assert re.search(r'"module\.x11\.bell"\s*:\s*false', bell), "pipewire still loads the X11 bell module"
          machine.succeed("test -e /etc/xdg/xdg-desktop-portal/hyprland-portals.conf")
          machine.succeed("grep -x 'org.freedesktop.impl.portal.Secret=gnome-keyring' /etc/xdg/xdg-desktop-portal/hyprland-portals.conf")
          machine.succeed("fc-list | grep 'JetBrainsMono Nerd Font'")
          # GTK reads settings.ini from $XDG_CONFIG_DIRS (its sysconfdir is a store path)
          machine.succeed(as_rime("test -n \"$XDG_CONFIG_DIRS\" && for d in $(echo $XDG_CONFIG_DIRS | tr : ' '); do "
                                  "grep -x gtk-application-prefer-dark-theme=1 $d/gtk-3.0/settings.ini && exit 0; done; exit 1"))
    '';
  };

  # The mutant: the same system with the shipped appearance.lua minus its ecosystem table, so Hyprland's
  # VersionKeeper opens hyprland-update-screen. This build must FAIL (getoption says unset).
  noUpdateNewsDropped = {
    environment.extraSetup = ''
      f=$out/share/rime/hypr/rime/appearance.lua
      # buildEnv may link a whole directory from one package: copy the links down to the file
      for d in $out/share $out/share/rime; do
        if [ -L "$d" ]; then
          t=$(readlink -f "$d"); rm "$d"; mkdir "$d"
          for x in "$t"/*; do ln -s "$x" "$d/"; done
        fi
      done
      # the hypr tree as real files: the test copies it with cp -r, which keeps symlinks (and grep -r skips them)
      cp -rL --no-preserve=mode,ownership $out/share/rime/hypr $out/share/rime/hypr.real
      rm -rf $out/share/rime/hypr; mv $out/share/rime/hypr.real $out/share/rime/hypr
      t=$(mktemp); cp "$f" "$t"; rm "$f"
      sed '/^    ecosystem = {/,/^    },/d' "$t" > "$f"
      if grep no_update_news "$f"; then echo "mutant: knob still there" >&2; exit 1; fi
    '';
  };

  sessionDefaultsDropped =
    { lib, ... }:
    {
      environment.etc = lib.genAttrs (map (d: "xdg/${d}-mimeapps.list") [ "hyprland" "niri" "labwc" ]) (
        _: { enable = lib.mkForce false; }
      );
    };
in
# The mutants are attributes of the check (checks.x86_64-linux.desktop.mutants.<name>), not checks themselves.
test
// {
  mutants = {
    update-news = test.extendNixOS { module = noUpdateNewsDropped; };
    session-defaults = test.extendNixOS { module = sessionDefaultsDropped; };
  };
}
