# Several desktops on one machine (docs/nixos/desktops.md D3, superseded 2026-12-14: any combination of GNOME, KDE
# Plasma and COSMIC, beside Rime's own sessions).
#
#   desktops-together-install  `rime install` and `rime remove` of two desktops on a running machine, against a
#       release stand-in (checks.desktops-install's server: OCI registry + RustFS, THROWAWAY keys):
#         2026.11.10  plain (A) and plain-kde (AK) only: a release with no GNOME system.
#         2026.11.11  plain, plain-gnome, plain-kde, plain-gnome-kde (B, BG, BK, BGK; a marker file makes them newer).
#       1. `rime install gnome` on 2026.11.10 switches GNOME on and says it is not installed and why.
#       2. `rime update` on that up-to-date machine still names GNOME as switched on and not installed, with the release
#          that lacks it (it used to return "up to date" before printing that line).
#       3. `rime install kde` with GNOME switched on (the half-state: switched on, never installed) installs KDE Plasma
#          live; nothing refuses it because GNOME is on (it used to: "GNOME is installed").
#       4. 2026.11.11 on the channel: `rime update` installs plain-gnome-kde; after a restart both desktops' sessions
#          are offered.
#       5. `rime remove gnome` (logged out) leaves KDE Plasma installed; `rime install gnome` puts GNOME back beside it.
#       6. Logged in to KDE Plasma through rime-greet: `rime remove gnome`, then `rime install gnome`, are installed for
#          the next restart, not switched to: the running system, kwin_wayland's and plasmashell's PIDs, the session
#          and plasmashell's bus name are what they were before each. The install leaves the running system the one
#          installed: it says nothing waits for a restart, and status.json says remaining "nothing".
#       7. Still in Plasma: `rime remove gnome`, then a plain `rime update`, which finds plain-kde installed and not
#          running: it is not switched to either (the same five facts), it says so, and status.json owes a restart.
#       8. With the greeter's last-session naming GNOME, the restart runs plain-kde, GNOME's session is gone, and the
#          greeter preselects Hyprland (its named default): the typed login starts Hyprland and is remembered.
#
#   desktops-together-login  One system with GNOME, KDE Plasma and COSMIC all installed (no release machinery: the
#       configuration the release builds as plain-cosmic-gnome-kde). A login through rime-greet into GNOME, Plasma,
#       COSMIC and Rime's Hyprland session in turn; in each:
#         - the session's own portal backend answers (Settings.ReadAll), and no other desktop's backend runs;
#         - exactly one notification daemon (one owner of org.freedesktop.Notifications, nobody queued), the session's;
#         - its own polkit agent, and no other desktop's;
#         - one Secret Service, gnome-keyring, its login collection unlocked (D12); KWallet's daemon only in Plasma;
#         - no other desktop's autostart: none of another session's processes run;
#         - Rime unstyled: no qt6ct or Rime's Electron hint in the session's environment, and none of Rime's session
#           programs in another desktop; COSMIC's qt5ct is in COSMIC's session only;
#         - org.freedesktop.UPower.PowerProfiles is rimed's (D6);
#         - with an app in the system Flatpak export dir claiming inode/directory, the session's own file manager is
#           the default (xdg-mime and gio), opening a folder with xdg-open starts it, and a user's
#           ~/.config/mimeapps.list choice still wins: each desktop's own <desktop>-mimeapps.list (GNOME's, Plasma's,
#           COSMIC's, in the system profile) and Rime's in /etc/xdg are read only in their own session.
#
# Mutants (passthru.mutants.<name>; each must FAIL):
#   install  no-waiting-line      rime update's OS step prints no waiting line (the up-to-date return comes first)
#            second-desktop       rime install refuses a desktop while another desktop is switched on
#            session-ignored      an open Plasma session does not hold back a change to GNOME (it switches live)
#            update-ignores-session  rime update switches to a system without GNOME under the Plasma session
#   login    cosmic-theme-global  COSMIC's qt5ct back in /etc/set-environment (its module's default restored)
#            push-everywhere      KUnifiedPush's distributor starts in every graphical session again
#            global-defaults      Rime's folder default in /etc/xdg/mimeapps.list, read in every session, in place of
#                                 its per-session lists (folders open in Thunar under GNOME)
#            desktop-lists        no /etc/xdg/{kde,cosmic}-mimeapps.list (GNOME's list on XDG_DATA_DIRS wins in Plasma)
{ pkgs, self }:

let
  lib = pkgs.lib;
  keys = pkgs.callPackage ../release/fixture-keys.nix { };
  repo = "server:5000/rime/os";
  publisher = pkgs.callPackage ../release/fixture-publish.nix { inherit keys repo; };
  s3key = "rimetestkey";
  s3secret = "rimetestsecret-TEST-only";

  variantsPublish = pkgs.runCommand "rime-variants-publish-TEST" { nativeBuildInputs = [ pkgs.makeWrapper ]; } ''
    mkdir -p $out/bin
    makeWrapper ${pkgs.python3}/bin/python3 $out/bin/rime-variants-publish \
      --add-flags "-I ${./update-variants-publish.py} ${publisher}/share/fixture-publish.py" \
      --prefix PATH : ${lib.makeBinPath [ pkgs.skopeo pkgs.openssl pkgs.nix pkgs.rustfs-cli ]} \
      --set FIXTURE_KEYS ${keys} \
      --set FIXTURE_REPO ${repo} \
      --set FIXTURE_CACHE /srv/rime-cache \
      --set FIXTURE_BUCKET local/rime-cache
  '';

  rimedMutant =
    rimed: name: file: from: to:
    rimed.overrideAttrs (o: {
      pname = "rimed-mutant-${name}";
      doCheck = false;
      postPatch = (o.postPatch or "") + ''
        grep -F ${lib.escapeShellArg from} ${file} >/dev/null
        substituteInPlace ${file} --replace-fail ${lib.escapeShellArg from} ${lib.escapeShellArg to}
      '';
    });

  # The client of both tests: Rime's desktop and services, the account rime/rime, VM graphics (checks.desktop).
  clientBase =
    { lib, pkgs, ... }:
    {
      imports = [ self.nixosModules.default ];
      virtualisation.memorySize = 4096; # checks.desktops-install's client
      virtualisation.cores = 4;
      virtualisation.qemu.options = [ "-vga none" "-device virtio-gpu-pci,xres=1280,yres=800" ];
      rime.services.enable = true;
      rime.catalogue.enable = true;
      rime.desktop.enable = true;
      users.users.rime = {
        isNormalUser = true;
        uid = 1000;
        initialPassword = "rime";
        extraGroups = [ "wheel" "video" "audio" "networkmanager" ];
      };
      environment.sessionVariables = {
        WLR_RENDERER = "pixman";
        QT_QUICK_BACKEND = "software";
      };
      environment.etc."xdg/plasma-workspace/env/rime-test-qtquick.sh".text = "unset QT_QUICK_BACKEND\n";
      systemd.services.rime-flathub-setup.enable = lib.mkForce false;
    };

  # ── desktops-together-install ─────────────────────────────────────────────────────────────────────────────────
  mkInstall =
    mutant:
    let
      mutantModule =
        { lib, pkgs, ... }:
        lib.mkMerge [
          (lib.mkIf (mutant == "no-waiting-line") {
            rime.services.rimed.package = rimedMutant pkgs.rime.rimed mutant "rimed/rime/src/nixos/update.rs"
              "*chosen = Some((target.clone(), rel.variant.waiting.clone()));\n    if let Some(line) = waiting_notice(&rel.variant.waiting,"
              "*chosen = Some((target.clone(), rel.variant.waiting.clone()));\n    if let Some(line) = waiting_notice(&[],";
          })
          (lib.mkIf (mutant == "session-ignored") {
            rime.services.rimed.package = rimedMutant pkgs.rime.rimed mutant "rimed/rime/src/nixos/desktop.rs"
              "cat.features.iter().filter(|(id, _)| cat.is_desktop(id)).find_map"
              "cat.features.iter().filter(|(id, _)| cat.is_desktop(id) && id.as_str() != \"kde\").find_map";
          })
          (lib.mkIf (mutant == "update-ignores-session") {
            rime.services.rimed.package = rimedMutant pkgs.rime.rimed mutant "rimed/rime/src/nixos/update.rs"
              "    if let Some(why) = desktops_hold_back(&target) {"
              "    if let Some(why) = None::<String> {";
          })
          (lib.mkIf (mutant == "second-desktop") {
            rime.services.rimed.package = rimedMutant pkgs.rime.rimed mutant "rimed/rime/src/nixos/desktop.rs"
              "    let on = variant::switched_on(Some(cat));\n"
              "    let on = variant::switched_on(Some(cat));\n    if let Some(o) = on.iter().find(|o| *o != feature && cat.is_desktop(o)) {\n        return Err(format!(\"{o} is installed\"));\n    }\n";
          })
        ];
    in
    pkgs.testers.runNixOSTest {
      name = "rime-desktops-together-install${lib.optionalString (mutant != "") "-mutant-${mutant}"}";
      node.pkgsReadOnly = false;
      globalTimeout = 3 * 3600;

      nodes.server =
        { nodes, pkgs, ... }:
        {
          nix.enable = true;
          nix.settings.experimental-features = [ "nix-command" ];
          services.dockerRegistry = {
            enable = true;
            listenAddress = "0.0.0.0";
            openFirewall = true;
          };
          services.rustfs = {
            enable = true;
            environmentFile = toString (
              pkgs.writeText "rustfs-TEST.env" ''
                RUSTFS_ACCESS_KEY=${s3key}
                RUSTFS_SECRET_KEY=${s3secret}
              ''
            );
          };
          networking.firewall.allowedTCPPorts = [ 9000 ];
          virtualisation.containers.enable = true;
          environment.systemPackages = [ publisher variantsPublish pkgs.rustfs-cli ];
          system.extraDependencies = builtins.attrValues nodes.client.system.build.rimeReleases;
          virtualisation.memorySize = 4096;
          virtualisation.cores = 4;
          virtualisation.diskSize = 24576;
        };

      nodes.client =
        { config, lib, pkgs, extendModules, ... }:
        let
          ext = m: (extendModules { modules = [ m ]; }).config.system.build.toplevel;
          gnome = { rime.desktops.gnome.enable = true; };
          kde = { rime.desktops.kde.enable = true; };
          newer = { environment.etc."rime-test-release".text = "2026.11.11\n"; };
        in
        {
          imports = [ clientBase mutantModule ];
          system.build.rimeReleases = {
            A = config.system.build.toplevel;
            AK = ext kde;
            B = ext newer;
            BG = ext { imports = [ gnome newer ]; };
            BK = ext { imports = [ kde newer ]; };
            BGK = ext { imports = [ gnome kde newer ]; };
          };
          virtualisation.useBootLoader = true;
          boot.growPartition = true;
          virtualisation.useEFIBoot = true;
          boot.loader.systemd-boot.enable = true;
          boot.loader.efi.canTouchEfiVariables = true;
          system.switch.enable = true;
          nix.enable = true;
          environment.etc."machine-id".text = "a7c1f00dba5e4f6a9d3c2b1e0f9a8b7c\n";
          virtualisation.diskSize = 32768;
          virtualisation.containers.registries.settings.registry = [ { location = "server:5000"; insecure = true; } ];
          rime.update = {
            repository = repo;
            cacheUrl = "http://server:9000/rime-cache";
            fulcioRoot = "${keys}/ca.pem";
          };
        };

      testScript =
        { nodes, ... }:
        let
          r = nodes.client.system.build.rimeReleases;
        in
        ''
          import json
          import shlex
          A, AK, B, BG, BK, BGK = "${r.A}", "${r.AK}", "${r.B}", "${r.BG}", "${r.BK}", "${r.BGK}"
          SWITCH = "/var/lib/rime/switch/rime-feature@gnome.target.on"

          def link(p):
              return client.succeed(f"readlink -f {p}").strip()

          def sessions():
              return set(client.succeed("ls /etc/rime/wayland-sessions").split())

          def run(cmd):
              code, out = client.execute(cmd + " 2>&1")
              print(f"$ {cmd} (exit {code})\n{out}")
              return code, out

          start_all()
          server.wait_for_unit("docker-registry.service")
          server.wait_for_unit("rustfs.service")
          server.wait_for_open_port(9000)
          server.succeed("rc alias set local http://127.0.0.1:9000 ${s3key} ${s3secret}")
          server.succeed("rc bucket create local/rime-cache")
          server.succeed("rc anonymous set download local/rime-cache")
          client.wait_for_unit("multi-user.target")
          client.wait_for_unit("growpart.service")
          client.succeed("resize2fs /dev/disk/by-label/nixos")
          assert link("/run/current-system") == A

          with subtest("release 2026.11.10 (plain and plain-kde, no GNOME system): the machine records it"):
              server.succeed(f"rime-fixture-publish cache {A} {AK} {B} {BG} {BK} {BGK}", timeout=7200)
              r1 = server.succeed(f"rime-variants-publish --release 2026.11.10 --variant plain={A} --variant plain-kde={AK}").strip()
              server.succeed(f"rime-fixture-publish channel --serial 1 --entry edge={r1}=2026.11.10")
              code, out = run("rime update --skip-firmware")
              assert code == 0 and "up to date" in out, out

          with subtest("rime install gnome from a release with no GNOME system: switched on, not installed, and why"):
              code, out = run("rime install gnome")
              assert code == 0, out
              assert "GNOME is not installed: this release has no system with it" in out, out
              assert "rime: gnome is switched on for this machine, and release 2026.11.10 builds no plain-gnome system yet" in out, out
              client.succeed(f"grep -qx gnome {SWITCH}")
              assert link("/run/current-system") == A

          with subtest("rime update on that up-to-date machine still says GNOME is switched on and not installed"):
              code, out = run("rime update --skip-firmware")
              assert code == 0 and "up to date" in out, out
              assert "rime: gnome is switched on for this machine, and release 2026.11.10 builds no plain-gnome system yet; it is not installed" in out, out

          with subtest("rime install kde with GNOME switched on but not installed: KDE Plasma installs, nothing refuses it"):
              code, out = run("rime install kde")
              assert code == 0, out
              assert "GNOME is installed" not in out, out
              assert "KDE Plasma is installed. Log out and choose KDE Plasma at the login screen." in out, out
              assert "release 2026.11.10 builds no plain-gnome-kde system yet" in out, out
              assert link("/run/current-system") == AK, f"running {link('/run/current-system')}, not plain-kde"
              assert "plasma.desktop" in sessions(), sessions()
              client.succeed(f"grep -qx gnome {SWITCH}")  # still selected

          with subtest("release 2026.11.11 builds plain-gnome-kde: rime update installs both, a restart runs them"):
              r2 = server.succeed(
                  f"rime-variants-publish --release 2026.11.11 --variant plain={B} --variant plain-gnome={BG}"
                  f" --variant plain-kde={BK} --variant plain-gnome-kde={BGK}"
              ).strip()
              server.succeed(f"rime-fixture-publish channel --serial 2 --entry edge={r2}=2026.11.11")
              code, out = run("rime update --skip-firmware")
              assert code == 0, out
              assert "builds no" not in out, out
              assert link("/nix/var/nix/profiles/system") == BGK, link("/nix/var/nix/profiles/system")
              if link("/run/current-system") != BGK:
                  client.shutdown()
                  client.start()
                  client.wait_for_unit("multi-user.target")
              assert link("/run/current-system") == BGK
              have = sessions()
              assert {"gnome.desktop", "plasma.desktop", "hyprland.desktop"} <= have, have

          # Taking a desktop away, or giving it back, can change a system service (GNOME's accounts-daemon: measured,
          # "rule 3"), so the client may stage it for the next restart. Either way the staged system is the point.
          def live_or_restarted(expected, live_line, staged_line, out):
              assert link("/nix/var/nix/profiles/system") == expected, link("/nix/var/nix/profiles/system")
              if link("/run/current-system") == expected:
                  assert live_line in out, out
              else:
                  assert staged_line in out, out
                  client.shutdown()
                  client.start()
                  client.wait_for_unit("multi-user.target")
              assert link("/run/current-system") == expected, link("/run/current-system")

          with subtest("rime remove gnome leaves KDE Plasma installed"):
              code, out = run("rime remove gnome")
              assert code == 0, out
              assert "installing the plain-kde system" in out, out
              live_or_restarted(BK, "GNOME is removed.", "GNOME is removed at the next restart; until then it stays at the login screen.", out)
              have = sessions()
              assert "plasma.desktop" in have and "gnome.desktop" not in have, have
              client.succeed("test -e /var/lib/rime/switch/rime-feature@kde.target.on")  # KDE stays selected
              client.fail(f"grep -qx gnome {SWITCH}")  # GNOME does not

          with subtest("rime install gnome beside KDE Plasma: both installed"):
              code, out = run("rime install gnome")
              assert code == 0, out
              live_or_restarted(BGK, "GNOME is installed. Log out and choose GNOME at the login screen.",
                                "GNOME is installed for the next restart. Restart, then choose GNOME at the login screen.", out)
              have = sessions()
              assert {"gnome.desktop", "plasma.desktop"} <= have, have

          def as_rime(cmd):
              return "su - rime -c " + shlex.quote("export XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus; " + cmd)

          def plasma_pids():
              return {p: client.succeed(f"pgrep -u rime -f -- '^([^ ]*/)?\\.?{p}(-wrapped)?( |$)' | sort").split()
                      for p in ("kwin_wayland", "plasmashell")}

          def plasma_session():
              """rime's graphical session (logind id and properties): the one the Plasma login opened."""
              for sid in client.succeed("loginctl list-sessions --no-legend | awk '{print $1}'").split():
                  out = client.succeed(f"loginctl show-session {sid} -p Name -p Class -p Type -p State -p Desktop")
                  props = dict(l.split("=", 1) for l in out.splitlines() if "=" in l)
                  if props.get("Name") == "rime" and props.get("Class") == "user" and props.get("Type") == "wayland":
                      return sid, props
              raise Exception("rime has no graphical session: " + client.succeed("loginctl list-sessions --no-legend"))

          def plasma_unchanged(before, session):
              assert link("/run/current-system") == BGK, f"the open Plasma session's system was switched to {link('/run/current-system')}"
              now = plasma_pids()
              assert now == before, f"Plasma's processes changed under its session: {before} -> {now}"
              now_session = plasma_session()
              assert now_session[0] == session[0] and now_session[1]["State"] == "active", f"{session} -> {now_session}"
              client.succeed(as_rime("busctl --user status org.kde.plasmashell >/dev/null"))

          with subtest("logged in to KDE Plasma, rime remove gnome and rime install gnome wait for the restart"):
              assert link("/run/current-system") == BGK
              client.succeed(
                  "printf %s plasma > /var/lib/rime-greet/last-session",
                  "chown --reference=/var/lib/rime-greet /var/lib/rime-greet/last-session",
                  "systemctl restart greetd",
              )
              client.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=120)
              client.sleep(8)
              client.send_chars("rime\n")
              client.sleep(2)
              client.send_chars("rime\n")
              client.wait_until_succeeds("pgrep -u rime -f -- '^([^ ]*/)?\\.?plasmashell(-wrapped)?( |$)'", timeout=300)
              client.wait_until_succeeds(as_rime("busctl --user status org.kde.plasmashell >/dev/null"), timeout=120)
              client.sleep(20)
              before = plasma_pids()
              session = plasma_session()
              print("Plasma before:", before, "session", session)
              client.screenshot("plasma-before")

              code, out = run("rime remove gnome")
              assert code == 0, out
              assert "KDE Plasma session is open, so GNOME is removed at the next restart" in out, out
              assert "GNOME is removed at the next restart; until then it stays at the login screen." in out, out
              assert link("/nix/var/nix/profiles/system") == BK, link("/nix/var/nix/profiles/system")
              client.fail(f"grep -qx gnome {SWITCH}")
              plasma_unchanged(before, session)

              code, out = run("rime install gnome")
              assert code == 0, out
              assert "KDE Plasma session is open, so the running system is not switched for GNOME" in out, out
              # The system running is the one with GNOME again: it is installed, and the profile boots it. Nothing
              # waits for a restart, and the update status says so (Rime Shell shows no "Restart recommended").
              assert "GNOME is installed. Log out and choose GNOME at the login screen." in out, out
              assert "nothing waits for a restart" in out and "installs at the next restart" not in out, out
              st = json.loads(client.succeed("cat /run/rime-live/status.json"))
              assert (st["state"], st["remaining"]) == ("active", "nothing"), st
              assert link("/nix/var/nix/profiles/system") == BGK, link("/nix/var/nix/profiles/system")
              client.succeed(f"grep -qx gnome {SWITCH}")
              plasma_unchanged(before, session)
              client.sleep(5)
              client.screenshot("plasma-after")

          with subtest("logged in to KDE Plasma, rime remove gnome then rime update: the update waits for the restart too"):
              code, out = run("rime remove gnome")
              assert code == 0 and "GNOME is removed at the next restart; until then it stays at the login screen." in out, out
              assert link("/nix/var/nix/profiles/system") == BK, link("/nix/var/nix/profiles/system")
              # A plain update (the Update button runs the same) finds plain-kde installed and not running. Nothing in
              # the update path held it back for the session. In this VM the classifier refuses the switch on its own
              # as well (rule 3: GNOME's removal would restart accounts-daemon; measured with the mutant
              # update-ignores-session, which fails here only at the message), so the message is what proves the rule;
              # desktop.rs's unit test proves the decision, and the facts below that nothing moved.
              code, out = run("rime update --skip-firmware")
              assert code == 0, out
              assert "KDE Plasma session is open and this update removes GNOME, so it is not switched to now" in out, out
              assert "this update installs for the next restart." in out, out
              st = json.loads(client.succeed("cat /run/rime-live/status.json"))
              assert (st["state"], st["remaining"], st["staged_for_boot"]) == ("active", "reboot", True), st
              plasma_unchanged(before, session)
              client.screenshot("plasma-after-update")

          with subtest("the restart applies it; the greeter offers Rime's session in place of the removed GNOME"):
              # The greeter remembers GNOME (its last login), which the restart removes: it must preselect a session
              # that exists (its named default, Hyprland), not one that is gone or whatever sorts first.
              client.succeed(
                  "printf %s gnome > /var/lib/rime-greet/last-session",
                  "chown --reference=/var/lib/rime-greet /var/lib/rime-greet/last-session",
              )
              client.shutdown()
              client.start()
              client.wait_for_unit("multi-user.target")
              assert link("/run/current-system") == BK, link("/run/current-system")
              have = sessions()
              assert "gnome.desktop" not in have and {"plasma.desktop", "hyprland.desktop"} <= have, have
              client.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=120)
              client.sleep(8)
              client.screenshot("greeter-after-remove")
              client.send_chars("rime\n")
              client.sleep(2)
              client.send_chars("rime\n")
              client.wait_until_succeeds("pgrep -u rime -f -- '^([^ ]*/)?\\.?Hyprland(-wrapped)?( |$)'", timeout=300)
              client.fail("pgrep -u rime -f -- '^([^ ]*/)?\\.?(gnome-shell|plasmashell)(-wrapped)?( |$)'")
              client.wait_until_succeeds("test \"$(cat /var/lib/rime-greet/last-session)\" = hyprland", timeout=60)
              client.sleep(10)
              client.screenshot("hyprland-after-remove")
        '';
    };

  # ── desktops-together-login ───────────────────────────────────────────────────────────────────────────────────
  # What each session looks like from outside: its main process, XDG_CURRENT_DESKTOP, its portal backend, the owner of
  # org.freedesktop.Notifications (comm, as `ps -o comm=` prints it: 15 characters), its polkit agent (null: the
  # shell itself is the agent), and processes only it starts (another session running one is a leak).
  sessionsUnderTest = {
    gnome = {
      session = "gnome"; process = "gnome-shell"; env = "gnome-shell"; xdg = "GNOME"; portal = "xdg-desktop-portal-gnome";
      notifier = "gnome-shell"; agent = null; files = "org.gnome.Nautilus.desktop"; filesProc = "nautilus";
      own = [ "gnome-shell" "gsd-power" "gsd-media-keys" "gsd-color" "evolution-alarm-notify" ];
    };
    kde = {
      session = "plasma"; process = "plasmashell"; env = "plasmashell"; xdg = "KDE"; portal = "xdg-desktop-portal-kde";
      notifier = "plasmashell"; agent = "polkit-kde-authentication-agent-1"; files = "org.kde.dolphin.desktop";
      filesProc = "dolphin";
      own = [ "plasmashell" "kded6" "ksmserver" "kwin_wayland" "xdg-desktop-portal-kde" "polkit-kde-authentication-agent-1"
              "kunifiedpush-distributor" "baloo_file" ];
    };
    cosmic = {
      session = "cosmic"; process = "cosmic-comp"; env = "cosmic-comp"; xdg = "COSMIC"; portal = "xdg-desktop-portal-cosmic";
      notifier = "cosmic-notifications"; agent = "cosmic-osd"; files = "com.system76.CosmicFiles.desktop";
      filesProc = "cosmic-files";
      own = [ "cosmic-comp" "cosmic-panel" "cosmic-osd" "cosmic-notifications" "cosmic-settings-daemon" "xdg-desktop-portal-cosmic" ];
    };
    hyprland = {
      # Hyprland sets XDG_CURRENT_DESKTOP for what it starts, not in its own environment: read the Shell's.
      session = "hyprland"; process = "Hyprland"; env = "quickshell"; xdg = "Hyprland"; portal = "xdg-desktop-portal-hyprland";
      notifier = null; agent = "polkit-mate-authentication-agent-1"; files = "thunar.desktop"; filesProc = "thunar";
      own = [ "Hyprland" "quickshell" "hypridle" "polkit-mate-authentication-agent-1" "xdg-desktop-portal-hyprland" ];
    };
  };

  mkLogin =
    mutant:
    pkgs.testers.runNixOSTest {
      name = "rime-desktops-together-login${lib.optionalString (mutant != "") "-mutant-${mutant}"}";
      node.pkgsReadOnly = false; # Rime's modules set nixpkgs.config
      globalTimeout = 2 * 3600;
      nodes.machine =
        { lib, ... }:
        {
          imports = [ clientBase ]
            # The mutant: Plasma and COSMIC left with only their packages' lists, in a data dir.
            ++ lib.optional (mutant == "desktop-lists") {
              environment.etc."xdg/kde-mimeapps.list".enable = lib.mkForce false;
              environment.etc."xdg/cosmic-mimeapps.list".enable = lib.mkForce false;
            };
          rime.desktops = {
            gnome.enable = true;
            kde.enable = true;
            cosmic.enable = true;
          };
          # The mutant: COSMIC's module default back (the D7 assertion dropped so it evaluates).
          qt.platformTheme = lib.mkIf (mutant == "cosmic-theme-global") (lib.mkOverride 10 "qt5ct");
          assertions = lib.mkIf (mutant == "cosmic-theme-global") (lib.mkForce [ ]);
          # The mutant: a condition every session meets (the variable exists in every user manager).
          systemd.user.services.kunifiedpush-distributor.unitConfig.ConditionEnvironment =
            lib.mkIf (mutant == "push-everywhere") (lib.mkForce "XDG_RUNTIME_DIR");
          # The mutant: the folder default every session reads, the obvious fix that breaks the other desktops.
          environment.etc = lib.mkIf (mutant == "global-defaults") (
            lib.genAttrs (map (d: "xdg/${d}-mimeapps.list") [ "hyprland" "niri" "labwc" ]) (_: { enable = lib.mkForce false; })
          );
          xdg.mime.defaultApplications = lib.mkIf (mutant == "global-defaults") { "inode/directory" = "thunar.desktop"; };
        };

      testScript = ''
        import json, shlex
        ${builtins.readFile ./lib/mime-defaults.py}
        MIME_GIO = "${pkgs.glib.bin}/bin/gio"

        S = json.loads('${builtins.toJSON sessionsUnderTest}')
        PPD = "org.freedesktop.UPower.PowerProfiles"

        def as_rime(cmd):
            return "su - rime -c " + shlex.quote("export XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus; " + cmd)

        def greeter_up():
            machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=120)

        def greeter_session(session):
            machine.succeed(
                f"printf %s {session} > /var/lib/rime-greet/last-session",
                "chown --reference=/var/lib/rime-greet /var/lib/rime-greet/last-session",
                "systemctl restart greetd",
            )
            greeter_up()
            machine.sleep(8)

        def login():
            machine.send_chars("rime\n")
            machine.sleep(2)
            machine.send_chars("rime\n")

        def logout():
            machine.succeed("loginctl terminate-user rime")
            machine.wait_until_succeeds("! loginctl list-sessions --no-legend | awk '$3==\"rime\"' | grep .", timeout=60)
            machine.wait_until_fails("pgrep -u rime", timeout=60)

        def running(proc):
            return f"pgrep -u rime -f -- '^([^ ]*/)?\\.?{proc}(-wrapped)?( |$)'"

        def is_running(proc):
            return machine.execute(running(proc))[0] == 0

        def environ_of(proc):
            pid = machine.succeed(running(proc) + " | head -n1").strip()
            return dict(l.split("=", 1) for l in machine.succeed(f"tr '\\0' '\\n' < /proc/{pid}/environ").splitlines() if "=" in l)

        def bus_owner(name, user=True):
            bus = "--user" if user else "--system"
            cmd = f"busctl {bus} status {name} 2>&1 | grep -E '^(PID|Comm|CommandLine)=' || true"
            out = machine.succeed(as_rime(cmd) if user else cmd)
            return dict(l.split("=", 1) for l in out.splitlines() if "=" in l)

        def queued(name):
            out = machine.succeed(as_rime(f"busctl --user call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus ListQueuedOwners s {name}"))
            return out.split()

        start_all()
        machine.wait_for_unit("multi-user.target")
        machine.wait_for_unit("greetd.service")
        greeter_up()

        with subtest("no Qt platform theme in /etc/set-environment: COSMIC's is its session's"):
            env = machine.succeed("cat /etc/set-environment")
            assert "QT_QPA_PLATFORMTHEME" not in env and "qt6ct" not in env, env

        # Rime's Hyprland config, as rime-shell-firstrun seeds it at a real first login (checks.desktop).
        machine.succeed("install -d -o rime -g users /home/rime/.config /home/rime/.config/hypr")
        machine.succeed("cp -r /run/current-system/sw/share/rime/hypr/. /home/rime/.config/hypr/")
        machine.succeed("grep -rl '@KB_' /home/rime/.config/hypr | xargs -r sed -i -e 's|@KB_LAYOUT@|us|g' -e 's|@KB_VARIANT@||g'")
        machine.succeed("chown -R rime:users /home/rime/.config/hypr")

        # A Flatpak app claiming folders (Filelight did, on a laptop), in front of every desktop's file manager.
        mime_plant(machine, ["inode/directory"])
        folder_misses = []  # asserted after every session has been measured

        for id in ["gnome", "kde", "cosmic", "hyprland"]:
            d = S[id]
            with subtest(f"a login into {id} with GNOME, KDE Plasma and COSMIC installed"):
                greeter_session(d["session"])
                login()
                machine.wait_until_succeeds(running(d["process"]), timeout=300)
                machine.sleep(40)  # autostart entries, the keyring, the panel
                machine.screenshot(f"together-{id}")
                procs = machine.succeed("ps -u rime -o comm=,args=")
                print(procs)

                env = environ_of(d["env"])
                assert env.get("XDG_CURRENT_DESKTOP", "").split(":")[0] == d["xdg"], env.get("XDG_CURRENT_DESKTOP")
                # Rime unstyled: no Rime session environment outside Rime's own sessions; COSMIC's theme in COSMIC only.
                theme = env.get("QT_QPA_PLATFORMTHEME")
                want_theme = {"hyprland": "qt6ct", "cosmic": "xdgdesktopportal"}.get(id)
                assert theme == want_theme, f"{id}: QT_QPA_PLATFORMTHEME={theme!r}, expected {want_theme!r}"
                if id != "hyprland":
                    assert "ELECTRON_OZONE_PLATFORM_HINT" not in env, f"{id}: Rime's Electron hint is set"
                    for bad in ("quickshell", "/rime-shell/", "qs -p", "hypridle", "polkit-mate-authentication-agent", "blueman-applet"):
                        assert bad not in procs, f"{bad} runs in the {id} session"

                # No other session's own processes (autostart leaks, a second shell, another desktop's daemons).
                for other, o in S.items():
                    if other == id:
                        continue
                    for p in o["own"]:
                        if p in d["own"]:
                            continue
                        assert not is_running(p), f"{p} ({other}'s) runs in the {id} session"

                if id == "kde":
                    # Gated to Plasma (nix/desktops), not turned off.
                    machine.wait_until_succeeds(running("kunifiedpush-distributor"), timeout=60)

                # The portal: the session's own backend answers, no other desktop's runs.
                print(machine.succeed(as_rime(
                    "gdbus call --session --dest org.freedesktop.portal.Desktop --object-path /org/freedesktop/portal/desktop"
                    " --method org.freedesktop.portal.Settings.ReadOne org.freedesktop.appearance color-scheme"
                )))
                machine.wait_until_succeeds(running(d["portal"]), timeout=60)
                for other, o in S.items():
                    if other != id:
                        assert not is_running(o["portal"]), f"{o['portal']} runs in the {id} session"

                # One notification daemon, the session's.
                owner = bus_owner("org.freedesktop.Notifications")
                print("org.freedesktop.Notifications:", owner)
                q = queued("org.freedesktop.Notifications")
                print("queued owners:", q)
                assert len([x for x in q if x.startswith('":')]) == 1, f"{id}: notification daemons queued: {q}"
                if d["notifier"] is not None:
                    assert d["notifier"] in owner.get("CommandLine", "") or owner.get("Comm", "") == d["notifier"][:15], owner
                else:
                    # Rime's session: Rime Shell (quickshell) is the notification server.
                    assert "quickshell" in owner.get("CommandLine", "") or owner.get("Comm", "").startswith(("qs", ".quickshell")), owner

                # The polkit agent: the session's own, nobody else's.
                if d["agent"] is not None:
                    machine.wait_until_succeeds(running(d["agent"]), timeout=60)
                for other, o in S.items():
                    if other != id and o["agent"] is not None and o["agent"] != d["agent"]:
                        assert not is_running(o["agent"]), f"{o['agent']} runs in the {id} session"

                # One Secret Service, gnome-keyring, unlocked (D12).
                sec = bus_owner("org.freedesktop.secrets")
                print("org.freedesktop.secrets:", sec)
                cl = sec.get("CommandLine", "")
                assert "gnome-keyring" in cl and "kwallet" not in cl and "ksecretd" not in cl, sec
                locked = machine.succeed(as_rime(
                    "busctl --user get-property org.freedesktop.secrets /org/freedesktop/secrets/collection/login"
                    " org.freedesktop.Secret.Collection Locked"
                )).strip()
                assert locked == "b false", f"{id}: the login keyring is locked: {locked}"
                # KWallet's daemon serves the KWallet API inside Plasma (desktops.md §4, Secret Service); it must not
                # own org.freedesktop.secrets there (above), and must not run in any other session.
                if id != "kde":
                    for bad in ("kwalletd", "ksecretd"):
                        assert not is_running(bad), f"{bad} runs in the {id} session"

                # Power profiles: rimed's, whatever session asks (D6).
                ppd = bus_owner(PPD, user=False)
                print(PPD, ppd)
                assert "rimed" in ppd.get("CommandLine", "") or ppd.get("Comm") == "rimed", ppd
                allp = machine.succeed("ps -eo comm=")
                for bad in ("power-profiles-", "system76-power"):
                    assert bad not in allp, f"{bad} runs"

                # Folders open in the session's own file manager, whatever else claims them; the user's choice wins.
                menv = mime_session_env(machine, machine.succeed(running(d["env"]) + " | head -n1").strip())
                # No resolution baseline here (checks.desktop has one): with GNOME installed, nixpkgs' GNOME module puts
                # a mimeapps.list naming Nautilus on every session's XDG_DATA_DIRS, so nothing reaches the competitor.
                mime_exports_first(menv)
                miss = mime_check(machine, menv, "inode/directory", d["files"])
                mime_user_choice(machine, menv, "inode/directory")
                if miss is None:
                    mime_open_folder(machine, menv, f"/home/rime/Folder from {id}", d["filesProc"])
                    machine.screenshot(f"together-{id}-folder")
                else:
                    folder_misses.append(miss)  # opening would start another file manager: no launch to wait for

                logout()

        assert not folder_misses, "folders resolve to another desktop's file manager:\n" + "\n".join(folder_misses)
      '';
    };
in
{
  desktops-together-install = mkInstall "" // {
    mutants = lib.genAttrs [ "no-waiting-line" "second-desktop" "session-ignored" "update-ignores-session" ] mkInstall;
  };
  desktops-together-login = mkLogin "" // {
    mutants = lib.genAttrs [ "cosmic-theme-global" "push-everywhere" "global-defaults" "desktop-lists" ] mkLogin;
  };
}
