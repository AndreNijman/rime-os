# checks.anticheat-update (docs/nixos/anticheat.md "Opting in"): `rime anticheat enable` and `disable` on a running
# machine, end to end, through the published-variant path: the release names the gaming system and its anti-cheat
# twin, and the update client is what chooses between them.
#
# server  the release stand-in of checks.desktops-install (an OCI registry and RustFS, THROWAWAY keys): one release,
#         2026.11.10, whose variants are
#           plain                    A, the client's own system (what it boots), with Rime's boot hook
#           plain-gaming             G, A with hideMenu off and a marker file standing in for Gaming's packages
#                                    (the client chooses by variant name, not by content)
#           plain-anticheat-gaming   GA, G with rime.anticheat.enable: the game entry, Universal Blue's kernel
# client  boots A from its own disk (systemd-boot starts it, as in checks.desktops-install), so the boot filesystem is a real ESP
#         and systemd-boot's LoaderDevicePartUUID names it. No Secure Boot in this VM, so an entry is startable
#         whenever the hook can list it.
#
# First, A's own start: hideMenu on (the default), the ESP mounted on /boot, rime-boot-good.service writes the flag.
# The steps, each with the real verb: `rime install steam` and `rime update` (Gaming on: G, live) -> `rime anticheat enable` (the trust
# statement first, no key enrolled; the update picks GA; the hook lists the game entry) -> `rime anticheat boot-once`
# (EFI/rime/boot.env on the ESP) -> rime-boot-good.service with hideMenu off and the ESP mounted nowhere (a valid
# one-shot kept) -> `rime anticheat disable` (G again; no game entry; the hook clears the one-shot; the certificate
# copy kept) -> a stale one-shot cleared by rime-boot-good.service from an ESP mounted nowhere -> the generations made
# since Gaming went on deleted and the menu written again: byte for byte what it was before `enable`.
#
# Not here (no shim, GRUB or Secure Boot in a NixOS test VM): the one-shot actually starting the entry, GRUB's fallback
# when shim refuses it, and the entry left out while it cannot start. Those are nix/probe/ovmf/anticheat-nixos (the
# lab, on an extendModules system, not a published twin) and checks.boot-hook-unit.
#
# Mutants (passthru.mutants.<name>; each must FAIL):
#   entry-in-every-generation  the hook lists specialisations for every generation, not only the current and the
#                              booted one: after `disable` the twin's generation still offers the game entry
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

  # The hook with one line changed, in G and GA only (A boots through systemd-boot and has no Rime hook).
  hookMutants = {
    entry-in-every-generation = {
      from = "    with_variants = {current}\n";
      to = "    with_variants = set(raw)\n";
    };
  };
  hookModule =
    mutant:
    lib.optionalAttrs (mutant != "") {
      nixpkgs.overlays = lib.mkAfter [
        (final: prev: {
          rime = prev.rime // {
            rime-boot = prev.rime.rime-boot.overrideAttrs (o: {
              pname = "rime-boot-mutant-${mutant}";
              postPatch = (o.postPatch or "") + ''
                substituteInPlace rime-boot.py --replace-fail ${lib.escapeShellArg hookMutants.${mutant}.from} \
                  ${lib.escapeShellArg hookMutants.${mutant}.to}
              '';
            });
          };
        })
      ];
    };

  mkTest =
    mutant:
    pkgs.testers.runNixOSTest {
      name = "rime-anticheat-update${lib.optionalString (mutant != "") "-mutant-${mutant}"}";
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
          virtualisation.containers.enable = true; # /etc/containers/policy.json for skopeo
          environment.systemPackages = [ publisher variantsPublish pkgs.rustfs-cli ];
          system.extraDependencies = builtins.attrValues nodes.client.system.build.rimeReleases;
          virtualisation.memorySize = 3072;
          virtualisation.cores = 2;
          virtualisation.diskSize = 20480;
        };

      nodes.client =
        { config, lib, pkgs, extendModules, ... }:
        let
          ext = ms: (extendModules { modules = ms; }).config.system.build.toplevel;
          # systemd-boot's installer for this same system: it keeps OVMF starting systemd-boot, which sets
          # LoaderDevicePartUUID (the hook finds the ESP by it). No shim or GRUB in a test VM.
          sdboot =
            (extendModules {
              modules = [
                {
                  rime.boot.enable = lib.mkForce false;
                  boot.loader.systemd-boot.enable = true;
                }
              ];
            }).config.system.build.installBootLoader;
          # hideMenu off in the released systems, so rime-boot-good.service runs the path that only clears a stale
          # one-shot; A keeps the default (on), so its start runs the path every machine runs: the flag written.
          gaming = {
            environment.etc."rime-test-variant".text = "gaming\n";
            rime.boot.hideMenu = false;
          };
        in
        {
          imports = [ self.nixosModules.default ];

          system.build.rimeReleases = {
            A = config.system.build.toplevel;
            G = ext [ gaming (hookModule mutant) ];
            GA = ext [ gaming (hookModule mutant) { rime.anticheat.enable = true; } ];
          };

          # Rime's boot hook, as every published system has it. systemd-boot's installer runs first, at the disk image's
          # install only (it starts the VM once; nothing restarts it), and its kernel copies are deleted after that
          # start: the image's 256 MiB ESP holds two game entries above the hook's floor only without them. The
          # three systems carry the same bootloader paths, so going between them is not a bootloader change.
          rime.boot.enable = true;
          boot.loader.external.installHook = lib.mkForce (
            pkgs.writeShellScript "rime-test-install-both" ''
              if [ ! -e ${config.boot.loader.efi.efiSysMountPoint}/loader/loader.conf ]; then ${sdboot} "$@"; fi
              # The hook refuses a boot filesystem without GRUB's directory, which a Rime install has.
              mkdir -p ${config.rime.boot.mountPoint}/grub2
              exec ${config.system.build.rimeBootHook} "$@"
            ''
          );
          virtualisation.useBootLoader = true;
          boot.growPartition = true;
          virtualisation.useEFIBoot = true;
          boot.loader.efi.canTouchEfiVariables = true;
          system.switch.enable = true;
          nix.enable = true;
          environment.etc."machine-id".text = "a7c1f00dba5e4f6a9d3c2b1e0f9a8b7c\n";
          virtualisation.memorySize = 3072;
          virtualisation.cores = 2;
          # Above plain-anticheat-gaming's disk floor (21 GB, nix/release/floors.nix), which `enable` checks.
          virtualisation.diskSize = 24576;
          virtualisation.containers.registries.settings.registry = [ { location = "server:5000"; insecure = true; } ];

          rime.services.enable = true;
          rime.catalogue.enable = true;
          rime.update = {
            repository = repo;
            cacheUrl = "http://server:9000/rime-cache";
            fulcioRoot = "${keys}/ca.pem";
          };
          systemd.services.rime-flathub-setup.enable = lib.mkForce false;
        };

      testScript =
        { nodes, ... }:
        let
          r = nodes.client.system.build.rimeReleases;
        in
        ''
          import base64, re

          A, G, GA = "${r.A}", "${r.G}", "${r.GA}"
          MUTANT = "${mutant}"
          P = "/nix/var/nix/profiles/system"
          ENV = "/boot/EFI/rime/boot.env"

          def link(p):
              return client.succeed(f"readlink -f {p}").strip()

          def generation():
              m = re.fullmatch(r"system-([0-9]+)-link", client.succeed(f"readlink {P}").strip())
              assert m is not None
              return int(m.group(1))

          def menu_files():
              """{path: sha256} of what Rime's hook writes on the boot filesystem (not systemd-boot's own files)."""
              out = client.succeed(
                  "cd /boot && find grub2 rime loader/entries -type f \\( -path 'loader/entries/*' -name 'rime-*' "
                  "-o ! -path 'loader/entries/*' \\) -print0 2>/dev/null | sort -z | xargs -0 -r sha256sum"
              )
              return {l.split(None, 1)[1].strip(): l.split()[0] for l in out.splitlines()}

          def menu_text():
              return client.succeed("cat /boot/grub2/*.cfg /boot/loader/entries/rime-*.conf 2>/dev/null || true")

          def boot_env():
              return client.succeed(f"cat {ENV} 2>/dev/null || true")

          def envblock(values):
              body = "# GRUB Environment Block\n" + "".join(f"{k}={v}\n" for k, v in values.items())
              return (body + "#" * (1024 - len(body))).encode()

          def good_unit_on_unmounted_esp():
              """rime-boot-good.service with the ESP mounted nowhere: it must mount it itself (read-only first)."""
              client.succeed("umount /boot")
              client.succeed("systemctl reset-failed rime-boot-good.service || true")
              client.succeed("systemctl start rime-boot-good.service")
              result = client.succeed("systemctl show -p Result --value rime-boot-good.service").strip()
              ulog = client.succeed("journalctl -b -o cat -u rime-boot-good.service")
              print(ulog)
              assert result == "success", result
              client.fail("mountpoint -q /run/rime-boot/esp")  # its mount stayed in its own namespace
              client.succeed("mount /boot")
              return ulog

          start_all()
          server.wait_for_unit("docker-registry.service")
          server.wait_for_unit("rustfs.service")
          server.wait_for_open_port(9000)
          server.succeed("rc alias set local http://127.0.0.1:9000 ${s3key} ${s3secret}")
          server.succeed("rc bucket create local/rime-cache")
          server.succeed("rc anonymous set download local/rime-cache")
          client.wait_for_unit("multi-user.target")
          with subtest("A's start (hideMenu on, the ESP mounted on /boot): the confined rime-boot-good.service writes the flag"):
              client.wait_until_succeeds("systemctl show -p ActiveState --value rime-boot-good.service | grep -qx inactive"
                                         " && test \"$(systemctl show -p ExecMainStatus --value rime-boot-good.service)\" = 0"
                                         " && journalctl -b -o cat -u rime-boot-good.service | grep -q mark-good", timeout=300)
              ulog = client.succeed("journalctl -b -o cat -u rime-boot-good.service")
              print(ulog)
              assert "the next start hides the menu" in ulog, ulog
              assert "rime_boot_ok=1\n" in client.succeed("cat /boot/EFI/rime/boot.env"), "no flag on the ESP"
          client.wait_for_unit("growpart.service")
          client.succeed("resize2fs /dev/disk/by-label/nixos")
          print(client.succeed("find /boot -type f | sort; df -B1 /boot"))
          client.succeed("rm -r /boot/EFI/nixos; find /boot/loader/entries -name 'nixos-*' -delete")
          assert link("/run/current-system") == A
          booted = link("/run/booted-system")

          with subtest("release 2026.11.10 (plain, plain-gaming, plain-anticheat-gaming): the machine records plain"):
              server.succeed(f"rime-fixture-publish cache {A} {G} {GA}", timeout=7200)
              rel = server.succeed(
                  f"rime-variants-publish --release 2026.11.10 --variant plain={A} --variant plain-gaming={G}"
                  f" --variant plain-anticheat-gaming={GA}"
              ).strip()
              server.succeed(f"rime-fixture-publish channel --serial 1 --entry edge={rel}=2026.11.10")
              out = client.succeed("rime update --skip-firmware 2>&1")
              print(out)
              assert "up to date" in out, out

          with subtest("enable is refused before Gaming is on, and changes nothing"):
              code, out = client.execute("rime anticheat enable 2>&1")
              print(out)
              assert code != 0 and "needs Gaming" in out and "Nothing was changed" in out, out
              assert link("/run/current-system") == A

          with subtest("rime install steam, then rime update: Gaming on, the release's plain-gaming, live"):
              # Gaming is a system feature: install selects it and `rime update` installs the release's system with it.
              out = client.succeed("rime install steam 2>&1")
              print(out)
              assert "sudo rime update" in out, out
              out = client.succeed("rime update --skip-firmware 2>&1")
              print(out)
              assert link("/run/current-system") == G, f"running {link('/run/current-system')}, not plain-gaming"
              gaming_gen = generation()
              before = menu_files()
              print(before)
              assert before, "the hook wrote no menu"
              assert "anti-cheat" not in menu_text() and "rime_oneshot" not in menu_text()
              print(client.succeed("df -B1 /boot /nix/store"))
              out = client.succeed("rime anticheat status 2>&1")
              print(out)
              assert "not enabled" in out, out

          with subtest("rime anticheat enable: the trust statement first, no key enrolled, the update picks the twin"):
              out = client.succeed("rime anticheat enable 2>&1")
              print(out)
              trust = out.find("Enrolling Universal Blue's kernel certificate")
              installing = out.find("installing it from the release this machine runs")
              assert 0 <= trust < installing, out
              assert "the anti-cheat game entry is installed" in out, out
              # The twin adds a kernel (its entry's), so the switch may wait for the next start; what the menu
              # offers is the profile's system either way.
              assert link(P) == GA, f"the profile is {link(P)}, not the twin"
              print("twin live:", link("/run/current-system") == GA)
              assert link("/run/booted-system") == booted, "the machine restarted"
              # Nothing asked the firmware to enrol a key: no MokNew request, and no mokutil in the system.
              client.fail("ls /sys/firmware/efi/efivars/ | grep -q '^MokNew-'")
              client.fail("command -v mokutil")
              text = menu_text()
              print(text)
              assert "anti-cheat" in text, "the game entry is not in the menu"
              assert "rime_oneshot" in text, "the menu has no one-shot block"
              print(client.succeed("df -B1 /boot"))
              # Before the next start too: the helper of the system that start boots answers, and the certificate the
              # import command names is there.
              out = client.succeed("rime anticheat status 2>&1")
              print(out)
              assert "not enabled" not in out and "not installed" not in out, out
              client.succeed("test -s /nix/var/nix/profiles/system/etc/rime/anticheat/ub-kernel-signing.der")

          with subtest("rime anticheat boot-once: the next start only, on the ESP systemd-boot named"):
              out = client.succeed("rime anticheat boot-once 2>&1")
              print(out)
              assert "rime_oneshot=anticheat\n" in boot_env(), boot_env()

          with subtest("rime-boot-good.service, hideMenu off, ESP mounted nowhere: confined, a valid one-shot kept"):
              print(client.succeed("systemd-analyze security --no-pager rime-boot-good.service | tail -n 1"))
              flag = [l for l in boot_env().splitlines() if l.startswith("rime_boot_ok=")]
              ulog = good_unit_on_unmounted_esp()
              assert "hideMenu is off" in ulog, ulog
              assert "rime_oneshot=anticheat\n" in boot_env(), boot_env()
              assert [l for l in boot_env().splitlines() if l.startswith("rime_boot_ok=")] == flag, "hideMenu is off: the flag was written"

          with subtest("rime anticheat disable: plain-gaming again, no game entry, the one-shot cleared"):
              out = client.succeed("rime anticheat disable 2>&1")
              print(out)
              assert link(P) == G, f"the profile is {link(P)}, not plain-gaming"
              text = menu_text()
              assert "anti-cheat" not in text and "rime_oneshot" not in text, text
              assert "rime_oneshot=\n" in boot_env(), boot_env()
              client.succeed("test -s /var/lib/rime/anticheat/ub-kernel-signing.der")

          with subtest("a stale one-shot, ESP mounted nowhere: rime-boot-good.service clears it"):
              # set during this start (its boot id beside it), so what clears it is the menu not listing the entry
              boot_id = client.succeed("cat /proc/sys/kernel/random/boot_id").strip()
              b64 = base64.b64encode(envblock({"rime_oneshot": "anticheat", "rime_oneshot_boot": boot_id})).decode()
              client.succeed(f"echo {b64} | base64 -d > {ENV}")
              ulog = good_unit_on_unmounted_esp()
              assert "cleared the pending one-shot start of 'anticheat'" in ulog, ulog
              assert "rime_oneshot=\n" in boot_env(), boot_env()

          with subtest("the generations since Gaming went on dropped: the menu is byte for byte what it was before"):
              last = generation()
              client.succeed(f"nix-env -p {P} --switch-generation {gaming_gen}")
              client.succeed(f"nix-env -p {P} --delete-generations " + " ".join(str(n) for n in range(gaming_gen + 1, last + 1)))
              client.succeed(f"{P}/bin/switch-to-configuration boot")
              after = menu_files()
              print(after)
              assert after == before, {k: (before.get(k), after.get(k)) for k in set(before) | set(after) if before.get(k) != after.get(k)}
        '';
    };
in
mkTest ""
// {
  mutants = lib.mapAttrs (name: _: mkTest name) hookMutants;
}
