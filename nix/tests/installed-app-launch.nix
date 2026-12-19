# installed-app-launch: an app `rime install` puts in the rime-apps profile opens by its bare name from a Hyprland
# session that was already running when it was installed, and the install is the machine's first (the profile does
# not exist at login). The product session as hypr-lua.nix starts it (greetd initial_session -> start-hyprland, Rime's
# Lua config seeded as firstrun does, the Shell started by session.lua). Then, with the session up:
#
#   before   /nix/var/nix/profiles/rime-apps does not exist, and a terminal (foot, started by the compositor) is opened
#            that will look the app up only once it is installed;
#   install  `rime install rime-test-app` from a release record, offline: a program and a desktop entry whose
#            Exec= is its bare name, as claude-desktop's is;
#   then, every one of these finds and runs it by its bare name, with no new login:
#     user manager  a unit started by the user's systemd manager (systemd-run --user), whose PATH is the one
#                   imported from the compositor at its start;
#     compositor    `hyprctl dispatch` exec_cmd, as a keybinding or `hyprctl dispatch exec` runs a program;
#     terminal      the foot opened before the install;
#     launcher      Rime Shell's own launch path for a Terminal=false entry (DesktopExec.qml ->
#                   src/scripts/desktop-launch.sh <id> -- <argv>), run with the running Shell process's environment.
#
# The assertions read only processes the session started: `su - alice` is a login shell, which reads
# /etc/set-environment and found the app before the fix too (catalogue.nix's `su - alice -c hello`).
#
# Mutant: checks.x86_64-linux.installed-app-launch.mutants.session-path-without-apps (the shipped session.lua with the
# rime-apps bin directory taken out of the PATH it sets, which is the PATH every Hyprland session had before) must
# FAIL: none of the four finds the app by its bare name.
#   nix build path:.#checks.x86_64-linux.installed-app-launch -L
#   nix build path:.#checks.x86_64-linux.installed-app-launch.mutants.session-path-without-apps -L   (must fail)
{ pkgs, self }:

let
  user = "alice";
  shellDir = "/run/current-system/sw/share/rime-shell";
  appsBin = "/nix/var/nix/profiles/rime-apps/bin";

  # The class 2 app: a program that writes down that it ran, and how it was called, into /tmp/rime-test-app.<tag>.
  testApp = pkgs.runCommand "rime-test-app" { } ''
    mkdir -p $out/bin $out/share/applications
    cat > $out/bin/rime-test-app <<'EOF'
    #!${pkgs.runtimeShell}
    printf 'ran as %s\n' "$0" > "/tmp/rime-test-app.''${1:-untagged}"
    EOF
    chmod +x $out/bin/rime-test-app
    printf '[Desktop Entry]\nType=Application\nName=Rime Test App\nExec=rime-test-app %%U\n' \
      > $out/share/applications/rime-test-app.desktop
  '';

  # The mutant: session.lua as every Hyprland session had it before, the rime-apps bin directory not on its PATH.
  # firstrun refreshes rime/*.lua from this tree at login (hypr-lua.nix's mutant does the same to another file).
  sessionPathWithoutApps = {
    environment.extraSetup = ''
      f=$out/share/rime/hypr/rime/session.lua
      for d in $out/share $out/share/rime; do
        if [ -L "$d" ]; then
          t=$(readlink -f "$d"); rm "$d"; mkdir "$d"
          for x in "$t"/*; do ln -s "$x" "$d/"; done
        fi
      done
      cp -rL --no-preserve=mode,ownership $out/share/rime/hypr $out/share/rime/hypr.real
      rm -rf $out/share/rime/hypr; mv $out/share/rime/hypr.real $out/share/rime/hypr
      t=$(mktemp); cp "$f" "$t"; rm "$f"
      sed 's|:${appsBin}||' "$t" > "$f"
      if cmp -s "$t" "$f" || grep -qF '${appsBin}' "$f"; then echo "mutant: the PATH line did not change" >&2; exit 1; fi
    '';
  };

  test = pkgs.testers.runNixOSTest {
  name = "rime-installed-app-launch";
  node.pkgsReadOnly = false;

  nodes.machine = { lib, config, ... }: {
    imports = [ self.nixosModules.default ];
    rime.desktop.enable = true;
    rime.catalogue = {
      enable = true;
      extraEntries.rime-test-app = {
        kind = "nix";
        attrs = [ "hello" ]; # only its version is rendered; the release record below names the build
        summary = "the test fixture's application";
      };
    };
    environment.systemPackages = [ config.rime.services.rimed.package pkgs.foot ];

    users.users.${user} = {
      isNormalUser = true;
      uid = 1000;
      initialPassword = "rime-test";
      extraGroups = [ "wheel" "video" "audio" ];
    };

    # As hypr-lua.nix: straight into the product session, Rime's config seeded the way firstrun seeds it.
    services.greetd.settings.initial_session = {
      user = user;
      command = "${config.programs.hyprland.package}/bin/start-hyprland";
    };
    systemd.services.rime-test-seed-hypr = {
      wantedBy = [ "greetd.service" ];
      before = [ "greetd.service" ];
      serviceConfig.Type = "oneshot";
      script = ''
        h=/home/${user}
        install -d -o ${user} -g users $h/.config $h/.config/hypr $h/.local $h/.local/share $h/.local/share/hyprland
        cp -r /run/current-system/sw/share/rime/hypr/. $h/.config/hypr/
        grep -rl '@KB_' $h/.config/hypr | xargs -r sed -i -e 's|@KB_LAYOUT@|us|g' -e 's|@KB_VARIANT@||g'
        chown -R ${user}:users $h/.config $h/.local
        chmod -R u+w $h/.config/hypr
      '';
    };

    environment.sessionVariables = {
      RIME_RELEASE_JSON = "/nonexistent";
      RIME_RELEASE_OPENER = "/bin/false";
    };

    virtualisation = {
      memorySize = 4096;
      cores = 4;
      qemu.options = [ "-vga none" "-device virtio-gpu-pci,xres=1280,yres=800" ];
      additionalPaths = [ testApp ];
    };
    hardware.graphics.enable = true;
    systemd.services.rime-flathub-setup.enable = lib.mkForce false;
  };

  testScript = ''
    import json, shlex, time

    def u(cmd):
        return "su - ${user} -c " + shlex.quote(
            "export XDG_RUNTIME_DIR=/run/user/1000; "
            "export HYPRLAND_INSTANCE_SIGNATURE=$(ls /run/user/1000/hypr | head -n1); "
            "export WAYLAND_DISPLAY=$(cd /run/user/1000 && ls wayland-? | head -n1); " + cmd)

    def dispatch(cmd):
        # Hyprland's Lua dispatcher, as hypr-lua.nix spawns: the compositor execs it, with its own environment.
        out = machine.succeed(u("hyprctl dispatch " + shlex.quote('hl.dsp.exec_cmd("' + cmd + '")') + " 2>&1"))
        print("dispatch " + cmd + ": " + out)

    def path_of(environ):
        for kv in environ.split("\0"):
            if kv.startswith("PATH="):
                return kv[5:]
        return None

    def ran(tag, wait=30):
        # True when the app ran under that tag, from the rime-apps profile.
        for _ in range(wait * 2):
            rc, got = machine.execute("cat /tmp/rime-test-app." + tag)
            if rc == 0 and got.strip():
                assert got.strip() == "ran as ${appsBin}/rime-test-app", tag + ": " + got
                return True
            time.sleep(0.5)
        return False

    results = {}

    def record(name, ok, detail):
        results[name] = ok
        print(("FOUND    " if ok else "MISSING  ") + name + ": " + detail)

    def dump():
        print(machine.execute("ps -eo pid,ppid,user,args | grep -v ' \\[' | tail -n 60; "
                              "journalctl -b --no-pager -o short-monotonic | tail -n 120")[1])
        print(machine.execute(u("systemctl --user show-environment; qs -c ${shellDir} log 2>&1 | tail -n 80"))[1])

    machine.wait_for_unit("multi-user.target")
    machine.wait_until_succeeds("ls /run/user/1000/hypr/*/.socket.sock", timeout=180)
    try:
        machine.wait_until_succeeds(u("qs -c ${shellDir} ipc show | grep -q dashboard-home"), timeout=180)
        # The compositor's environment has been imported into the user manager (Hyprland does that at start; so does
        # rime-session-activate, PATH included): units started from now on get the session's PATH.
        machine.wait_until_succeeds(u("systemctl --user show-environment | grep -q '^HYPRLAND_INSTANCE_SIGNATURE='"), timeout=60)

        with subtest("before: no rime-apps profile, and a terminal opened that will look the app up after the install"):
            machine.fail("test -e /nix/var/nix/profiles/rime-apps")
            machine.succeed("printf '%s\\n' '#!/bin/sh' 'while [ ! -e /tmp/installed ]; do sleep 0.2; done' "
                            "'command -v rime-test-app > /tmp/terminal.which 2>&1' 'exec rime-test-app terminal' "
                            "> /tmp/terminal.sh; chmod 0755 /tmp/terminal.sh")
            dispatch("foot -a rime-before-install /tmp/terminal.sh")
            machine.wait_until_succeeds(u("hyprctl -j clients | grep -q rime-before-install"), timeout=30)
            out = machine.succeed(u("qs -c ${shellDir} list -j 2>&1"))
            inst = json.loads(out[out.index("["):])  # qs may print a locale warning first
            assert len(inst) == 1, "want one Shell instance, got " + repr(inst)
            shell_pid = int(inst[0]["pid"])

        with subtest("install: the machine's first rime install, from the release record, offline"):
            machine.succeed("echo '{\"apps\": {\"rime-test-app\": \"${testApp}\"}}' > /var/lib/rime/nix/catalogue-outs.json")
            out = machine.succeed("rime install rime-test-app 2>&1")
            assert "rime-test-app: installed (in /nix/var/nix/profiles/rime-apps" in out, out
            machine.succeed("test -x ${appsBin}/rime-test-app")

        with subtest("control: the compositor runs the app by its full path"):
            dispatch("${appsBin}/rime-test-app compositor-full-path")
            assert ran("compositor-full-path"), "the compositor could not run the app even by its full path"

        with subtest("the bare name, from every process the session started before the install"):
            env = machine.succeed(u("systemctl --user show-environment"))
            path = [l[5:] for l in env.splitlines() if l.startswith("PATH=")]
            rc, out = machine.execute(u("systemd-run --user --wait --pipe --quiet /bin/sh -c "
                                        "'command -v rime-test-app && rime-test-app user-manager' 2>&1"))
            record("user manager (systemd-run --user)", rc == 0 and ran("user-manager", 5),
                   "rc=" + str(rc) + " " + out.strip() + "; PATH=" + repr(path))

            # Hyprland's own PATH is the one session.lua set with setenv, which /proc/<pid>/environ does not show: a
            # program it execs writes it down.
            machine.succeed("printf '%s\\n' '#!/bin/sh' 'printf %s \"$PATH\" > /tmp/compositor.path' > /tmp/print-path.sh; "
                            "chmod 0755 /tmp/print-path.sh")
            dispatch("/tmp/print-path.sh")
            machine.wait_until_succeeds("test -e /tmp/compositor.path", timeout=30)
            dispatch("rime-test-app compositor")
            record("compositor (hyprctl dispatch exec_cmd)", ran("compositor", 10),
                   "PATH=" + machine.succeed("cat /tmp/compositor.path"))

            machine.succeed("touch /tmp/installed")
            machine.wait_until_succeeds("test -e /tmp/terminal.which", timeout=30)
            which = machine.succeed("cat /tmp/terminal.which").strip()
            record("terminal opened before the install", which == "${appsBin}/rime-test-app" and ran("terminal", 5),
                   "command -v: " + repr(which))

            machine.succeed("test -e /proc/%d" % shell_pid)
            environ = machine.succeed("cat /proc/%d/environ" % shell_pid)
            machine.succeed("cp /proc/%d/environ /tmp/shell.env && chmod 0644 /tmp/shell.env" % shell_pid)
            machine.succeed("printf '%s\\n' 'mapfile -d \"\" E < /tmp/shell.env' "
                            "'exec /run/current-system/sw/bin/env -i \"''${E[@]}\" /run/current-system/sw/bin/bash "
                            "${shellDir}/src/scripts/desktop-launch.sh rime-test-app -- rime-test-app launcher' "
                            "> /tmp/launch.sh")
            rc, out = machine.execute("runuser -u ${user} -- /run/current-system/sw/bin/bash /tmp/launch.sh 2>&1")
            record("launcher (Rime Shell's desktop-launch.sh, the Shell's environment)", rc == 0 and ran("launcher", 5),
                   "rc=" + str(rc) + " " + out.strip() + "; PATH=" + str(path_of(environ)))

            missing = [n for n, ok in results.items() if not ok]
            print("found the app by its bare name: %d of %d" % (len(results) - len(missing), len(results)))
            assert not missing, "the bare name is not found from: " + ", ".join(missing)
    except Exception:
        dump()
        raise
  '';
  };
in
# The mutant is an attribute of the check (checks.x86_64-linux.installed-app-launch.mutants.*), not a check itself.
test // { mutants.session-path-without-apps = test.extendNixOS { module = sessionPathWithoutApps; }; }
