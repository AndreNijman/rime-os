# checks.boot-good-moved: rime-boot-good.service, as the published systems ship it, records a good start on a machine
# MOVED from bootc (`rime migrate start`, docs/nixos-move.md "When Rime OS on NixOS does not start"). GRUB's automatic
# fallback takes the move back after two starts that did not record one, so a unit that runs but cannot write the flag
# costs a moved machine a start of the old system. This holds the layout the bridge leaves:
#
#   ESP       FAT, in no fstab line, already holding EFI/rime/boot.env with rime_move=armed (what `start` writes
#             before its commit point). systemd-gpt-auto-generator hangs an automount for it on /efi (seen here; the
#             rootfs generator masks only the one on /boot), so each state is run: that automount stopped (the ESP
#             mounted NOWHERE: the unit mounts it itself), armed and not triggered (what a real start has: the unit
#             mounts it read-write, so the automount still works afterwards) and triggered (the unit writes it at /efi)
#   /boot     the bind of the btrfs top level's /boot (host.toml [boot] layout = "custom-cfg", rime.rootfs's generator);
#             the hook's menu goes to its grub2/
#   top level /mnt/rime-top with ostree/ in it: rime.rootfs then skips rime-boot-good until a person logged in at the
#             greeter (first-login.json), and rime-migrate-first-login starts it then
#   hideMenu  on (the default)
#
# Asserted: the unit is skipped at a start with no login recorded and the flag is absent; once the login is recorded
# and the unit started (what rime-migrate-first-login does), rime_boot_ok=1 is in the block READ BACK FROM THE PARTITION
# (where the system has it mounted, else mounted read-only by the test itself), next to rime_move=armed, which GRUB's
# fallback block needs beside it to reach `blessed`. Mounted nowhere, it is still mounted nowhere afterwards (the
# unit's mount was its own).
#
# Then the program under the unit's mount sandbox with hideMenu off, the ESP held read-write where it cannot write:
# its read-only mount is refused (EBUSY), retried read-write, and a stale one-shot is cleared.
#
# The node's rime-boot-good unit (unitConfig, and serviceConfig but ExecStart, whose store path names this node's hook
# configuration) is asserted equal to the published `plain` variant's at evaluation: the test runs the unit a moved
# machine gets, not one of its own.
#
# The loader: OVMF starts systemd-boot here, which sets LoaderDevicePartUUID (no shim or Fedora GRUB in a test VM). On
# a real moved machine Fedora's GRUB 2.12 sets it (docs/boot-v2.md, measured on the L16), and the bridge cannot move a
# machine without it: `check` refuses `fallback-unavailable` and `start` fails before its commit point when the loader
# did not name its ESP (nix/pkgs/rime-bridge/rime-bridge.py, loader_esp), so a moved machine always has it.
#
# Mutants (passthru.mutants.<name>; each must FAIL):
#   no-cap-sys-admin   the unit's capability bounding set without CAP_SYS_ADMIN: it cannot mount the ESP mounted
#                      nowhere, so the flag is never written there
#   no-ebusy-retry     rime-boot-good's read-only mount not retried read-write when the kernel refuses it (EBUSY: the
#                      ESP is mounted read-write elsewhere): with nothing certain to write it cannot clear a stale
#                      one-shot
{ pkgs, self }:

let
  lib = pkgs.lib;
  variants = import ../release/variants.nix { inherit self; };
  unitOf = c: let u = c.systemd.services.rime-boot-good; in {
    unit = u.unitConfig;
    service = removeAttrs u.serviceConfig [ "ExecStart" ];
  };
  shipped = variants.plain.withSystem (s: let f = unitOf s.config; in builtins.deepSeq f f);

  unitMutants = {
    no-cap-sys-admin = { systemd.services.rime-boot-good.serviceConfig.CapabilityBoundingSet = lib.mkForce [ "~CAP_SYS_ADMIN" ]; };
    no-ebusy-retry = {
      nixpkgs.overlays = lib.mkAfter [
        (final: prev: {
          rime = prev.rime // {
            rime-boot = prev.rime.rime-boot.overrideAttrs (o: {
              postPatch = (o.postPatch or "") + ''
                substituteInPlace rime-boot-good.py --replace-fail "        if write or e != errno.EBUSY:" "        if True:"
              '';
            });
          };
        })
      ];
    };
  };

  mkTest =
    mutant:
    pkgs.testers.runNixOSTest {
      name = "rime-boot-good-moved${lib.optionalString (mutant != "") "-mutant-${mutant}"}";
      node.pkgsReadOnly = false;

      nodes.machine =
        { config, lib, pkgs, extendModules, ... }:
        let
          # systemd-boot's installer for this same system, run once when the disk image is made: OVMF starts it, and
          # it sets LoaderDevicePartUUID. Never again: /boot is the top level's from the first start on.
          sdboot =
            (extendModules {
              modules = [
                {
                  rime.boot.enable = lib.mkForce false;
                  boot.loader.systemd-boot.enable = true;
                }
              ];
            }).config.system.build.installBootLoader;
          mine = unitOf config;
        in
        {
          imports = [ self.nixosModules.default ] ++ lib.optional (mutant != "") unitMutants.${mutant};
          assertions = [
            {
              assertion = mutant != "" || mine == shipped;
              message = "rime-boot-good here is not the published plain variant's: ${builtins.toJSON { here = mine; plain = shipped; }}";
            }
          ];

          rime.boot.enable = true;
          rime.rootfs.enable = true;
          rime.luks.enable = false;
          boot.loader.external.installHook = lib.mkForce (
            pkgs.writeShellScript "rime-test-install-moved" ''
              # The disk image's ESP at /boot (FAT): systemd-boot first. The moved layout's /boot (btrfs): Rime's hook only.
              case "$(${pkgs.coreutils}/bin/stat -f -c %T /boot)" in msdos|vfat) ${sdboot} "$@" ;; esac
              mkdir -p /boot/grub2
              exec ${config.system.build.rimeBootHook} "$@"
            ''
          );
          virtualisation.useBootLoader = true;
          virtualisation.useEFIBoot = true;
          # A moved machine has no fstab line for its ESP: mounted nowhere.
          virtualisation.bootPartition = null;
          boot.loader.efi.canTouchEfiVariables = true;
          system.switch.enable = true;
          virtualisation.memorySize = 2048;
          virtualisation.diskSize = 8192;
          # bootc's btrfs, made by the test at the first start (top level: ostree/, boot/grub2/)
          virtualisation.emptyDiskImages = [ { size = 2048; driveConfig.deviceExtraOpts.serial = "top"; } ];
          virtualisation.fileSystems."/mnt/rime-top" = {
            device = "/dev/disk/by-label/rime-root";
            fsType = "btrfs";
            options = [ "subvolid=5" "nofail" "x-systemd.device-timeout=5s" ];
          };
          environment.systemPackages = [ pkgs.grub2 pkgs.btrfs-progs pkgs.util-linux ];
          systemd.services.rime-flathub-setup.enable = lib.mkForce false;
        };

      testScript = ''
        ENV_REL = "EFI/rime/boot.env"
        LOADER = "/sys/firmware/efi/efivars/LoaderDevicePartUUID-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f"

        def esp_dev():
            u = machine.succeed(f"tail -c +5 {LOADER} | tr -d '\\0' | tr A-F a-f").strip()
            assert u, "no LoaderDevicePartUUID"
            return f"/dev/disk/by-partuuid/{u}"

        def esp_targets():
            """Where the ESP is mounted now (systemd-gpt-auto-generator's /efi automount, once triggered)."""
            dev = machine.succeed(f"readlink -f {esp_dev()}").strip()
            rc, out = machine.execute(f"findmnt -rn -o TARGET -S {dev}")
            return out.split() if rc == 0 else []

        def read_env():
            """The ESP's boot.env as GRUB reads it, from the partition: where it is mounted, else mounted read-only
            here and unmounted again (a read-only mount of a partition mounted read-write is refused: EBUSY)."""
            held = esp_targets()
            if held:
                out = machine.succeed(f"grub-editenv {held[0]}/{ENV_REL} list")
            else:
                machine.succeed(f"mkdir -p /mnt/esp-check && mount -o ro {esp_dev()} /mnt/esp-check")
                try:
                    out = machine.succeed(f"grub-editenv /mnt/esp-check/{ENV_REL} list")
                finally:
                    machine.succeed("umount /mnt/esp-check")
            return dict(l.split("=", 1) for l in out.splitlines() if "=" in l)

        def efi_automount():
            return machine.execute("systemctl cat efi.automount")[0] == 0

        def esp_nowhere():
            """The ESP mounted nowhere: the /efi automount (if this systemd made one) stopped with its mount."""
            if efi_automount():
                machine.succeed("systemctl stop efi.automount efi.mount")
            assert esp_targets() == [], esp_targets()

        def good_start():
            machine.succeed("systemctl start rime-boot-good.service")
            res = machine.succeed("systemctl show -p Result --value rime-boot-good.service").strip()
            jlog = machine.succeed("journalctl -b -u rime-boot-good.service --no-pager")
            print(jlog)
            assert res == "success", res
            env = read_env()
            print(env)
            assert env.get("rime_boot_ok") == "1", f"the flag was not written on a moved machine: {env}"
            assert env.get("rime_move") == "armed", env
            return jlog

        machine.start()
        machine.wait_for_unit("multi-user.target")

        with subtest("make the moved layout: bootc's top level, host.toml, the fallback armed on the ESP"):
            machine.succeed("test -e " + LOADER)
            machine.succeed("mkfs.btrfs -q -L rime-root /dev/disk/by-id/virtio-top && udevadm settle"
                            " && mkdir -p /mnt/t && mount /dev/disk/by-id/virtio-top /mnt/t"
                            " && mkdir -p /mnt/t/ostree/deploy /mnt/t/boot/grub2 && umount /mnt/t")
            machine.succeed("mkdir -p /var/lib/rime && printf '[boot]\\nlayout = \"custom-cfg\"\\n' > /var/lib/rime/host.toml")
            machine.wait_until_succeeds("! systemctl is-active -q rime-boot-good.service")
            esp_nowhere()
            machine.succeed(f"mkdir -p /mnt/e && mount {esp_dev()} /mnt/e && mkdir -p /mnt/e/EFI/rime"
                            f" && rm -f /mnt/e/{ENV_REL} && grub-editenv /mnt/e/{ENV_REL} create"
                            f" && grub-editenv /mnt/e/{ENV_REL} set rime_move=armed && umount /mnt/e && sync")
            machine.shutdown()
            machine.start()
            machine.wait_for_unit("multi-user.target")

        with subtest("the moved start: /boot is the top level's, the menu written there; where the ESP is"):
            src = machine.succeed("findmnt -no SOURCE,FSTYPE /boot").strip()
            assert "[/boot]" in src and src.endswith("btrfs"), src
            machine.succeed("test -d /mnt/rime-top/ostree")
            # No fstab line names the ESP; systemd-gpt-auto-generator may hang an automount for it on /efi (the rootfs
            # generator masks only boot.automount). Both states are run below.
            print("ESP mounted at:", esp_targets(), "; efi.automount:", efi_automount())
            machine.succeed("/run/current-system/bin/switch-to-configuration boot")
            machine.succeed("test -s /boot/grub2/rime-nixos.cfg")

        with subtest("no login recorded: rime-boot-good is skipped and the flag is absent"):
            machine.wait_until_succeeds("! systemctl is-active -q rime-boot-good.service")
            cond = machine.succeed("systemctl show -p ConditionResult --value rime-boot-good.service").strip()
            assert cond == "no", cond
            env = read_env()
            assert env.get("rime_move") == "armed" and "rime_boot_ok" not in env, env

        with subtest("login recorded, the ESP mounted nowhere: the unit mounts it and writes rime_boot_ok=1"):
            machine.succeed("systemctl stop rime-migrate-first-login.service")
            machine.succeed("mkdir -p /var/lib/rime/nixos-bridge"
                            " && echo '{\"user\": \"alex\", \"uid\": 1000}' > /var/lib/rime/nixos-bridge/first-login.json")
            esp_nowhere()
            jlog = good_start()
            assert "the next start hides the menu" in jlog, jlog
            assert esp_targets() == [], "the unit's ESP mount leaked out of its namespace"

        def unset_flag():
            """rime_boot_ok removed from the ESP's block, with the ESP left mounted nowhere."""
            esp_nowhere()
            machine.succeed(f"mount {esp_dev()} /mnt/e && grub-editenv /mnt/e/{ENV_REL} unset rime_boot_ok"
                            " && umount /mnt/e")
            assert "rime_boot_ok" not in read_env()

        if efi_automount():
            with subtest("login recorded, the /efi automount armed and not triggered (a real start): flag written"):
                unset_flag()
                machine.succeed("systemctl start efi.automount")
                assert machine.succeed("findmnt -no FSTYPE /efi").strip() == "autofs"
                assert esp_targets() == [], esp_targets()
                jlog = good_start()
                # Whichever way the unit reached it (setting up its ReadWritePaths=-/efi may trigger the automount; its
                # own mount is read-write when a write is certain, so it never holds the partition read-only against
                # the automount), the automount is not failed and works afterwards.
                this = [ln for ln in jlog.splitlines() if "mark-good: EFI/rime/boot.env on " in ln][-1]
                assert " on /efi: " in this or " on /run/rime-boot/esp: " in this, this
                print("the unit wrote the flag", "at /efi" if " on /efi: " in this else "through its own mount")
                machine.fail("systemctl is-failed -q efi.mount")
                machine.succeed("ls /efi/EFI/rime")
                assert esp_targets() == ["/efi"], esp_targets()

            with subtest("login recorded, the ESP auto-mounted on /efi: rime_boot_ok=1 written there"):
                machine.succeed(f"grub-editenv /efi/{ENV_REL} unset rime_boot_ok && sync")
                assert "rime_boot_ok" not in read_env()
                good_start()
        else:
            print("no efi.automount on this system: the /efi cases do not arise")

        with subtest("held read-write where the program cannot write, hideMenu off: read-only refused (EBUSY), retried"):
            # rime-boot-good's program under the unit's mount sandbox (ProtectSystem=strict: /mnt/held is read-only
            # to it), with hideMenu off, so nothing is certain to be written and it mounts read-only first. A stale
            # one-shot (this start's, a name the menu does not list) is what it then has to write.
            import re
            m = re.search(r"argv\[\]=(\S+) --config (\S+)", machine.succeed("systemctl show -P ExecStart rime-boot-good.service"))
            assert m, "no ExecStart"
            prog, conf = m.groups()
            machine.succeed(f"sed 's/\"hideMenu\":true/\"hideMenu\":false/' {conf} > /run/rime-off.json"
                            " && grep -q '\"hideMenu\":false' /run/rime-off.json")
            esp_nowhere()
            machine.succeed(f"mkdir -p /mnt/held && mount {esp_dev()} /mnt/held"
                            f" && grub-editenv /mnt/held/{ENV_REL} set rime_oneshot=nosuch"
                            " rime_oneshot_boot=$(cat /proc/sys/kernel/random/boot_id)")
            rc, out = machine.execute(f"systemd-run --wait --pipe --quiet -p ProtectSystem=strict -p PrivateMounts=yes"
                                      f" -p RuntimeDirectory=rime-boot -p CapabilityBoundingSet=CAP_SYS_ADMIN"
                                      f" {prog} --config /run/rime-off.json 2>&1")
            print(out)
            env = read_env()
            print(env)
            machine.succeed("umount /mnt/held")
            assert rc == 0, rc
            assert "read-only was refused, EBUSY" in out, out
            assert env.get("rime_oneshot") == "", f"the stale one-shot was not cleared: {env}"
      '';
    };
in
mkTest ""
// {
  mutants = lib.mapAttrs (name: _: mkTest name) unitMutants;
}
