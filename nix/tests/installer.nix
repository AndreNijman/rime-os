# The NixOS install path of installer/rime-install (rime-install-nixos.sh; PLAN.md D9), in a VM.
#
#   installer-nixos       the SAME engine the ISO runs (`rime-install --headless ANSWERS`), from a NixOS VM acting as
#                         the live environment. Before writing a byte it proves the system is a signed release
#                         (rime-install-nixos-release: the release manifest's cosign signature over a TEST Fulcio CA,
#                         the toplevel, every path's narinfo bound to the manifest, then `nix store verify` with the
#                         trusted key itself) and refuses, by name: a disk below the plain floor and a disk below
#                         the gaming floor when gaming is chosen, a partition below the gaming partition floor (the
#                         plain system fits it: dry run) (all from nix/release/floors.nix through the ISO's
#                         nixos-choices.json, nix/installer/choices.nix), an ISO with no choices list, gaming chosen
#                         on a release with no plain-gaming system, no timezone, no release record, a release signed
#                         by another identity, a tampered manifest, a release whose system is not the ISO's, a cache
#                         whose copy is not the release's (NarHash), an ISO key the release does not name, a cache
#                         signed by another key of the SAME name, another disk carrying Rime's labels, no network
#                         route and no DNS for an https-style cache, and Windows' own ESP in partition mode. Then it
#                         installs five times:
#                           whole disk from a file:// cache (GPT, btrfs subvolumes, Fedora's shim/GRUB layout with
#                             fixture binaries, the boot hook's BLS entry, host.toml, the account, the NVRAM entry, the
#                             installed release recorded the way `rime update` records one, /var/log/journal No_COW),
#                             and `rime trust --gate` passes on the installed system (nixos-enter: its own
#                             /run/current-system) against the signed release served from a registry;
#                           whole disk with gaming chosen: the release's plain-gaming toplevel (a stand-in variant of
#                             the small target), the gaming switch `rime install steam` writes, the gate passes;
#                           whole disk over http from TWO caches, Rime's and an upstream one holding the libc closure
#                             (the production cache.rimeos.com + cache.nixos.org split, rime update's per-origin copy),
#                             with the production netinstall MARKER file present (the bootc netinstall steps stay off);
#                           LUKS with a German keymap (the unlock prompt's keymap reaches the BLS entry; the D9
#                             refusal is gone), then the recovery key saved to another stick (rime-install-save-key);
#                           partition mode on a Windows-shaped disk, from a live medium on Rime's own ESP (what the
#                             Windows app stages): Windows' ESP and NTFS partition byte-identical afterwards, a GRUB
#                             entry for Windows, the one-shot "Rime OS Setup" NVRAM entry removed, the ESP named RIME-ESP.
#   installer-target-eval nixosConfigurations.rime (the base every release variant extends: what the ISO installs is
#                         the release's plain or plain-gaming toplevel built on it) evaluates, with the layout above.
#   installer-choices     the ISO's nixos-choices.json is floors.nix's published figures for plain and plain-gaming,
#                         names release variants, the shipped catalogue's gaming switch and `steam`; the engine and the
#                         ISO build state no floor of their own; the GUI shows the stamped floors and passes gaming.
#
# The real chain (Fedora shim -> GRUB -> the signed kernel, Secure Boot on, LUKS) is proven by nix/installer/lab
# (docs/nixos/installer.md), not here.
{ pkgs, self }:

let
  inherit (pkgs) lib;

  # THROWAWAY Fulcio CA, signing identities and cache keys (nix/release/fixture-keys.nix).
  keys = pkgs.callPackage ../release/fixture-keys.nix { };

  # Where the test's release is served (a registry on the installer VM), as `rime update` / `rime trust --gate` of
  # the installed system read it from /etc/rime/update.toml.
  repo = "localhost:5000/rime/os";

  # A small system with the installer's target layout and the boot hook: what the engine installs here.
  # Through nixpkgs' flake lib (as nixosConfigurations are), so system.nixos.revision is set (base.nix's registry).
  # It trusts the TEST release identity and registry, and carries `rime`, so the installed system's own
  # `rime trust --gate` can be run on it.
  targetSystem = self.inputs.nixpkgs.lib.nixosSystem {
    modules = [
      self.nixosModules.default
      ../installer/target.nix
      {
        nixpkgs.hostPlatform = pkgs.stdenv.hostPlatform.system;
        rime.installTarget.enable = true;
        rime.boot.enable = true;
        documentation.enable = false;
        system.stateVersion = "26.11";
        rime.update = {
          repository = repo;
          fulcioRoot = "${keys}/ca.pem";
        };
        virtualisation.containers.registries.settings.registry = [ { location = "localhost:5000"; insecure = true; } ];
      }
      # `rime trust --gate` on the installed disk. Its own module: the outer `pkgs` has no overlay, and this
      # system's `pkgs` cannot set nixpkgs.hostPlatform (it is computed from it).
      ({ pkgs, ... }: { environment.systemPackages = [ pkgs.rime.rimed ]; })
    ];
  };
  target = targetSystem.config.system.build.toplevel;
  # The release's plain-gaming system, stood in for by the small target under that variant's name (the real one,
  # nix/release/variants.nix, is installed and booted by the OVMF lab): what the installer must install when gaming is
  # chosen is the release's toplevel of that variant, whatever it holds.
  targetGaming = (targetSystem.extendModules {
    modules = [
      {
        system.name = "rime-plain-gaming";
        environment.etc."rime-test-variant".text = "plain-gaming";
      }
    ];
  }).config.system.build.toplevel;

  # What build-live-iso.sh stamps as nixos-choices.json (NIXOS_CHOICES).
  choicesData = import ../installer/choices.nix;
  choices = pkgs.writeText "nixos-choices.json" (builtins.toJSON choicesData);

  # The engine exactly as the ISO carries it (Containerfile.installer + build-live-iso.sh), shebangs made to work on
  # NixOS; the release verifier beside the checker, as /usr/lib/rime-installer holds both.
  engine = pkgs.runCommand "rime-install-under-test" { } ''
    mkdir -p $out/bin $out/libexec
    cp ${../../installer/rime-install} $out/bin/rime-install
    cp ${../../installer/rime-install-nixos.sh} $out/bin/rime-install-nixos.sh
    cp ${../../installer/rime-install-nixos-release.py} $out/bin/rime-install-nixos-release.py
    cp ${../release/rime_nix_release.py} $out/bin/rime_nix_release.py
    cp ${../../installer/rime-install-save-key} $out/bin/rime-install-save-key
    cp ${../installer/mint-test-release.py} $out/libexec/mint-test-release.py
    chmod +x $out/bin/rime-install $out/bin/rime-install-save-key
    patchShebangs $out/bin
  '';

  # rime-luks-enroll's contract (--device, --recovery-out; the passphrase in $PASSWORD) with a cheap key slot: the
  # real helper is the OVMF lab's (it needs no TPM there either). Its recovery key has systemd-cryptenroll's shape.
  enrolStub = pkgs.writeShellScript "rime-luks-enroll-TEST" ''
    set -eu
    dev=$2 out=$4
    key=$(head -c 32 /dev/urandom | od -An -v -tx1 | tr -d ' \n' | tr 0123456789abcdef cbdefghijklnrtuv \
          | sed 's/.\{8\}/&-/g; s/-$//')
    umask 077
    printf %s "$PASSWORD" > /run/enrol-pass; printf %s "$key" > /run/enrol-key
    ${pkgs.cryptsetup}/bin/cryptsetup luksAddKey --batch-mode --key-file /run/enrol-pass --pbkdf pbkdf2 \
      --pbkdf-force-iterations 1000 "$dev" /run/enrol-key
    printf %s "$key" > "$out"
    rm -f /run/enrol-pass /run/enrol-key
  '';
in
{
  installer-target-eval = pkgs.runCommand "rime-installer-target-eval" { } ''
    echo ${builtins.unsafeDiscardStringContext self.nixosConfigurations.rime.config.system.build.toplevel.drvPath} > $out
    ${lib.concatStringsSep "\n" (lib.mapAttrsToList (mp: fs: ''
      echo "${mp} ${fs.device} ${fs.fsType} ${lib.concatStringsSep "," fs.options}" >> $out
    '') (lib.filterAttrs (mp: _: lib.elem mp [ "/" "/nix" "/var/home" "/boot" ])
      self.nixosConfigurations.rime.config.fileSystems))}
    grep -x '/ /dev/disk/by-label/rime-root btrfs x-initrd.mount,subvol=@nixos,compress-force=zstd:3' $out
    grep -x '/nix /dev/disk/by-label/rime-root btrfs x-initrd.mount,subvol=@nix,compress-force=zstd:3' $out
    grep -x '/var/home /dev/disk/by-label/rime-root btrfs subvol=@home,compress-force=zstd:3' $out
    # /boot is the generator's (host.toml [boot] layout = "bls" -> RIME-ESP), never a build-time fstab line: the same
    # toplevel boots a machine moved from bootc (nix/tests/bridge.nix published-boot).
    if grep '^/boot ' $out; then echo "/boot is in fileSystems"; exit 1; fi
    test -n "${self.nixosConfigurations.rime.config.systemd.generators.rime-rootfs-boot or ""}"
    test "${self.nixosConfigurations.rime.config.rime.boot.layout}" = auto
    cat $out
  '';

  # The ISO's production caches (installer/nixos-production.env, build-live-iso.sh's defaults) are the ones an
  # installed system's `rime update` uses: one release, one cache, one key, whether it is installed or updated.
  # The installer's floors and its one choice are floors.nix's and the catalogue's, never numbers of its own.
  installer-choices =
    let
      floors = import ../release/floors.nix;
      variants = import ../release/variants.nix { inherit self; };
      catalogueJson = builtins.fromJSON (builtins.unsafeDiscardStringContext self.nixosConfigurations.rime.config.environment.etc."rime/catalogue.json".text);
      c = choicesData;
      eq = what: a: b: lib.optionalString (a != b) ''
        echo ${lib.escapeShellArg "installer-choices: ${what} is ${builtins.toJSON a}, expected ${builtins.toJSON b}"}; exit 1
      '';
    in
    pkgs.runCommand "rime-installer-choices" { } ''
      ${lib.concatStrings (lib.mapAttrsToList (n: v: ''
        ${eq "${n} disk_gb" v.disk_gb floors.published.${n}}
        ${eq "${n} partition_gb" v.partition_gb floors.publishedPartition.${n}}
        ${eq "${n} is a release variant" (variants ? ${n}) true}
        ${eq "${n} features" v.features (variants.${n}.selected or null)}
      '') c.variants)}
      ${eq "the variants offered" (lib.attrNames c.variants) [ "plain" "plain-gaming" ]}
      ${eq "the gaming switch" c.features.gaming.switch catalogueJson.features.gaming.switch}
      ${eq "the gaming names" (map (n: catalogueJson.entries.${n}.feature or null) c.features.gaming.names) [ "gaming" ]}
      # No floor of the engine's or the ISO build's own: the numbers come from the stamp only.
      for f in ${../../installer/rime-install-nixos.sh} ${../../installer/build-live-iso.sh}; do
        if grep -En '(MIN_GB|MIN_BYTES)=[0-9"$(]*[0-9]' "$f"; then echo "installer-choices: $f states a floor"; exit 1; fi
      done
      grep -F 'nixos-choices.json' ${../../installer/build-live-iso.sh} >/dev/null
      grep -F '"$NIXOS_STAMPS/nixos-choices.json"' ${../../installer/rime-install-nixos.sh} >/dev/null
      # The GUI shows these floors (it states none of its own) and offers gaming only when the stamp offers it.
      # Its gaming_offer() is exec'd alone: importing the GUI needs GTK.
      RIME_NIXOS_CHOICES=${choices} ${pkgs.python3}/bin/python3 -I - ${../../installer/rime-installer-gui} <<'PY'
      import json, os, re, sys
      src = open(sys.argv[1]).read()
      g = {"os": os, "json": json}
      exec(compile(src[src.index("NIXOS_CHOICES = "):src.index("def netinstall")], "gui", "exec"), g)
      o = g["gaming_offer"]()
      assert o and o["plain"] == (${toString c.variants.plain.disk_gb}, ${toString c.variants.plain.partition_gb}), o
      assert o["gaming"] == (${toString c.variants.plain-gaming.disk_gb}, ${toString c.variants.plain-gaming.partition_gb}), o
      g["NIXOS_CHOICES"] = "/nonexistent"
      assert g["gaming_offer"]() is None
      assert re.search(r'"confirm_esp_id", "gaming"\)', src), "spawn_engine does not pass gaming"
      PY
      cp ${choices} $out
    '';

  installer-production-defaults =
    let u = self.nixosConfigurations.rime.config.rime.update;
    in pkgs.runCommand "rime-installer-production-defaults" { } ''
      env=${../../installer/nixos-production.env}
      want() { grep -Fx "$1=$2" "$env" >/dev/null || { echo "nixos-production.env: $1 is not $2 (rime.update)"; exit 1; }; }
      want NIXOS_DEFAULT_CACHE_URL ${lib.escapeShellArg u.cacheUrl}
      want NIXOS_DEFAULT_CACHE_KEY ${lib.escapeShellArg (lib.head u.cacheKeys)}
      want NIXOS_DEFAULT_UPSTREAM_URL ${lib.escapeShellArg u.upstreamCacheUrl}
      want NIXOS_DEFAULT_UPSTREAM_KEY ${lib.escapeShellArg (lib.head u.upstreamCacheKeys)}
      want NIXOS_DEFAULT_RELEASE_REPO ${lib.escapeShellArg u.repository}
      test ${toString (lib.length u.cacheKeys)} = 1 && test ${toString (lib.length u.upstreamCacheKeys)} = 1
      # build-live-iso.sh reads these, and only https production URLs leave the build without a TEST seam.
      grep -F '. "$HERE/nixos-production.env"' ${../../installer/build-live-iso.sh} >/dev/null
      # The offline ISO trusts those two keys and no other: an override, a lab key or an unsigned kernel stops the
      # build before it reads anything else. The script runs up to that refusal; `sudo` and podman are never reached.
      cp -r ${../../installer} installer && chmod -R u+w installer && mkdir -p c w && : > c/nix-cache-info
      offline() { env HOME=$PWD WORK=$PWD/w NIXOS_OFFLINE=1 NIXOS_KERNEL_SIGNED=signed NIXOS_CACHE_DIR=$PWD/c \
          NIXOS_SYSTEM=/nix/store/${lib.concatStrings (lib.genList (_: "0") 32)}-x "$@" \
          ${pkgs.bash}/bin/bash installer/build-live-iso.sh 2>&1; }
      says() { w=$1; shift; said=$(offline "$@") && { echo "not refused: $*"; exit 1; }
        case $said in *"$w"*) echo "refused: $w";; *) echo "$* said: $said"; exit 1;; esac; }
      for v in NIXOS_CACHE_PUB NIXOS_UPSTREAM_PUB NIXOS_CACHE_URL NIXOS_UPSTREAM_URL; do
        says "$v is set: the offline ISO trusts the production keys only" $v=x
      done
      says "production build" PRODUCTION=0
      says "NIXOS_KERNEL_SIGNED=signed" NIXOS_KERNEL_SIGNED=unsigned
      # A release record that names another signer is not a production record.
      mkdir -p rel/manifest rel/sig; : > rel/manifest/manifest.json; : > rel/sig/manifest.json; : > rel/fulcio-root.pem
      echo ${lib.escapeShellArg u.repository} > rel/repo; echo someone-else > rel/signers; echo x > rel/issuer
      says "is not a record of this repository's release workflow" NIXOS_RELEASE_DIR=$PWD/rel
      cp $env $out
    '';

  # rime-root-grow runs on every Rime PC, so: with no marker it runs nothing at all, even where the root filesystem
  # IS smaller than its partition (an owner may want that); with the marker it grows the root once and is done.
  root-grow =
    let unit = self.nixosConfigurations.rime.config.systemd.services.rime-root-grow;
    in pkgs.testers.runNixOSTest {
      name = "rime-root-grow";
      nodes.machine = { lib, ... }: {
        virtualisation = {
          # A blank disk: the driver makes the default one (vda) ext4.
          emptyDiskImages = [ 3072 ];
          fileSystems."/" = lib.mkForce { device = "/dev/vdb"; fsType = "btrfs"; autoFormat = true; };
        };
        # The release configuration's own unit, unchanged.
        systemd.services.rime-root-grow = {
          inherit (unit) description unitConfig wantedBy;
          serviceConfig = { inherit (unit.serviceConfig) Type ExecStart; };
        };
      };
      testScript = ''
        MARK = "/var/lib/rime/install/grow-root"

        def size():
            return int(machine.succeed("findmnt -bno SIZE /"))

        def unit():
            out = machine.succeed("systemctl show rime-root-grow -p ConditionResult,ActiveState,ExecMainStartTimestampMonotonic,Result")
            return dict(line.split("=", 1) for line in out.split())

        def restart():
            machine.succeed("sync")
            machine.shutdown()
            machine.start()
            machine.wait_for_unit("multi-user.target")

        def idle():
            u = unit()
            assert u["ConditionResult"] == "no" and u["ActiveState"] == "inactive" and u["ExecMainStartTimestampMonotonic"] == "0", u
            machine.fail("journalctl -b -o cat _SYSTEMD_UNIT=rime-root-grow.service | grep .")

        machine.wait_for_unit("multi-user.target")
        full = size()
        with subtest("a root that fills its disk, no marker: skipped, nothing run"):
            idle()

        with subtest("a root smaller than its disk, no marker, and what an old install leaves behind: skipped, the size stays"):
            machine.succeed("btrfs filesystem resize 2G /", "mkdir -p /boot/rimeinst /var/lib/rime/nix", "touch /boot/rimeinst/handoff.cfg")
            small = size()
            assert small < full
            restart()
            idle()
            assert size() == small

        with subtest("with the installer's marker: grown at the next start, the marker gone"):
            machine.succeed(f"install -Dm0644 /dev/null {MARK}")
            restart()
            assert unit()["Result"] == "success" and unit()["ExecMainStartTimestampMonotonic"] != "0", unit()
            assert size() >= full, (size(), full)
            machine.fail(f"test -e {MARK}")

        with subtest("and never again"):
            machine.succeed("btrfs filesystem resize 2G /")
            restart()
            idle()
            assert size() == small
      '';
    };

  # The copy of Rime OS that the Windows app leaves at the END of the partition it is installed to, and nixos_mkroot
  # making the root filesystem in front of it: the engine's own functions, on a disk that really discards, with the
  # copy hashed from the HOST's side of the disk before anything in the machine reads it again.
  installer-staged-copy = pkgs.testers.runNixOSTest {
    name = "rime-installer-staged-copy";
    nodes.machine = {
      virtualisation.qemu.options = [
        "-drive if=none,id=staged,file=staged.raw,format=raw,cache=writeback,discard=unmap,detect-zeroes=off"
        "-device virtio-blk-pci,drive=staged,serial=staged"
      ];
      environment.systemPackages = with pkgs; [ btrfs-progs squashfsTools python3 lvm2 gptfdisk ];
      environment.etc."engine.sh".source = ../../installer/rime-install-nixos.sh;
      # What rime-install brings for these functions, and a mkfs.btrfs that waits once it has made the filesystem.
      environment.etc."lab.sh".text = ''
        LOG=/tmp/engine.log; NIXOS_STAMPS=/tmp/stamps; TROOT=/mnt; P=/dev/disk/by-id/virtio-staged-part1
        export RIME_NIXOS_STAMPS=/tmp/stamps RIME_LIVE_MEDIUM=/tmp/live
        note() { echo "$*"; }; log() { echo "$*" >> $LOG; }; die() { echo "DIE: $1"; exit 1; }
        . /etc/engine.sh
        INSTALL_MODE=partition; TARGET=$(realpath $P); DISK=''${TARGET%1}; ESP_IS_LIVE=1; NIXOS_TAIL_MIN=1000000000
        mkfs.btrfs() {
          command mkfs.btrfs "$@"; local rc=$?
          sync; touch /tmp/made; while [ -e /tmp/hold ]; do sleep 0.2; done; return $rc
        }
      '';
    };
    testScript = ''
      import hashlib, os

      MiB = 1048576
      raw = machine.state_dir / "staged.raw"
      with open(raw, "wb") as f:
          f.truncate(3072 * MiB)

      def engine(script):
          return machine.execute(f"rm -f /tmp/engine.log; bash -c '. /etc/lab.sh; {script}' 2>&1; rc=$?; cat /tmp/engine.log >&2; exit $rc")

      def host(at, n):
          """The bytes on the host's side, where no cache of the machine's can answer for the disk."""
          h = hashlib.sha256()
          with open(raw, "rb") as f:
              f.seek(MiB + at)
              while n:
                  b = f.read(min(n, MiB))
                  assert b, "the disk ended"
                  h.update(b)
                  n -= len(b)
          return h.hexdigest()

      machine.wait_for_unit("multi-user.target")
      machine.succeed(
          "sgdisk -n 1:2048:0 -t 1:8304 /dev/disk/by-id/virtio-staged && udevadm settle",
          "mkdir -p /mnt /tmp/stamps /tmp/live/rimeinst /tmp/c && touch /tmp/stamps/nixos-system",
          "echo StoreDir: /nix/store > /tmp/c/nix-cache-info && head -c 300M /dev/urandom > /tmp/c/nar",
          "mksquashfs /tmp/c /tmp/copy -no-progress >&2 && rm /tmp/c/nar")
      dev = machine.succeed("realpath /dev/disk/by-id/virtio-staged-part1").strip()
      size = int(machine.succeed(f"blockdev --getsize64 {dev}"))
      clen = int(machine.succeed("stat -c %s /tmp/copy"))
      want = machine.succeed("sha256sum < /tmp/copy").split()[0]
      off = (size // MiB - 1 - (clen + MiB - 1) // MiB) * MiB
      guid = machine.succeed(f"blkid -s PARTUUID -o value {dev}").strip()
      machine.succeed(
          f"echo '{want} {clen}' > /tmp/stamps/nixos-cache-image",
          f"printf 'version=1\\nroot_partuuid={guid}\\ncache_offset={off}\\ncache_bytes={clen}\\n' > /tmp/live/rimeinst/handoff.cfg")

      def fill():
          """No filesystem, every block in front of the copy written, the copy, zeros in the last MiB."""
          machine.succeed(
              f"dd if=/dev/urandom of={dev} bs=1M count={off // MiB} oflag=direct status=none",
              f"dd if=/tmp/copy of={dev} bs=1M seek={off // MiB} conv=notrunc,fsync status=none",
              f"dd if=/dev/zero of={dev} bs=1M seek={size // MiB - 1} count=1 oflag=direct status=none")
          assert host(off, clen) == want

      def blocks():
          return os.stat(raw).st_blocks * 512 // MiB

      with subtest("the disk really discards, and mkfs.btrfs keeps its discard inside --byte-count"):
          fill()
          full = blocks()
          out = machine.succeed(f"mkfs.btrfs -f --byte-count {off} {dev} 2>&1; sync")
          assert full - blocks() > off // MiB * 9 // 10, (full, blocks(), out)
          assert host(off, clen) == want

      with subtest("control: without --byte-count the copy is gone, so the hash would have shown it"):
          machine.succeed(f"mkfs.btrfs -f {dev}; sync")
          assert host(off, clen) != want

      with subtest("the old order: mkfs.btrfs refuses because the copy is mounted, and for no other reason"):
          fill()
          rc, out = engine(f'nixos_medium_attach {want} $TARGET {off} {clen} || exit 9; command mkfs.btrfs -f --byte-count {off} --nodiscard $TARGET; echo "mkfs $?"; nixos_medium_close; command mkfs.btrfs -f --byte-count {off} --nodiscard $TARGET >/dev/null; echo "then $?"')
          print(out)
          assert f"ERROR: {dev} is mounted" in out and "mkfs 1" in out and "then 0" in out, out

      with subtest("the engine's order: opened, let go, formatted, and the copy whole before anything reads it"):
          fill()
          machine.succeed("rm -f /tmp/made /tmp/out; touch /tmp/hold")
          machine.succeed("(bash -c '. /etc/lab.sh; nixos_medium_open; nixos_mkroot $TARGET $TARGET; test -f $NIXOS_WORK/cache/nix-cache-info && sha256sum < $NIXOS_WORK/cache/nar; echo END' > /tmp/out 2>&1 &)")
          machine.wait_until_succeeds("test -e /tmp/made", timeout=300)
          machine.succeed(f"test -z \"$(losetup --associated {dev})\"", f"test \"$(blkid -p -s LABEL -o value {dev})\" = rime-root")
          assert host(off, clen) == want
          machine.succeed("rm /tmp/hold")
          machine.wait_until_succeeds("grep -E 'END|DIE' /tmp/out", timeout=300)
          out = machine.succeed("cat /tmp/out /tmp/engine.log")
          print(out)
          assert "END" in out and "DIE" not in out and "is unchanged after mkfs" in out, out
          machine.succeed(f"bash -c '. /etc/lab.sh; nixos_medium_close; mount {dev} /mnt && test $(findmnt -bno SIZE /mnt) -le {off} && umount /mnt && btrfs check --readonly {dev}' >&2")
          assert host(off, clen) == want

      with subtest("a copy that changed while the partition was formatted is not used"):
          fill()
          machine.succeed("rm -f /tmp/made /tmp/out; touch /tmp/hold")
          machine.succeed("(bash -c '. /etc/lab.sh; nixos_medium_open; nixos_mkroot $TARGET $TARGET; echo USED' > /tmp/out 2>&1 &)")
          machine.wait_until_succeeds("test -e /tmp/made", timeout=300)
          machine.succeed(f"printf damaged! | dd of={dev} bs=1 seek={off + clen // 2} conv=notrunc,fsync status=none", "rm /tmp/hold")
          machine.wait_until_succeeds("grep -E 'USED|DIE' /tmp/out", timeout=300)
          out = machine.succeed("cat /tmp/out")
          print(out)
          assert "changed while the partition was being prepared" in out and "USED" not in out, out
          machine.fail("mountpoint -q /run/rime-installer/nixos/medium")

      # Everything that can hold the partition is found by the preflight, with the disk as it was.
      for what, hold, free in (
          ("a loop device", f"losetup --find --read-only {dev}", "losetup -D"),
          ("device-mapper", f"dmsetup create held --table '0 2048 linear {dev} 0'", "dmsetup remove held")):
          with subtest(f"held by {what}: refused before anything is erased"):
              fill()
              before = host(0, size)
              machine.succeed(hold)
              rc, out = engine("nixos_medium_open; echo OPEN")
              print(out)
              assert rc == 1 and f"another program holds {dev} open" in out and "Nothing has been erased" in out and "OPEN" not in out, out
              assert host(0, size) == before
              machine.succeed(free)
              rc, out = engine("nixos_check_copy $TARGET")
              assert rc == 0 and "RIME-COPY-OK" in out, out
              assert host(0, size) == before

      with subtest("held by a mount in another namespace: it is not let go"):
          rc, out = engine(f"nixos_medium_attach {want} $TARGET {off} {clen} || exit 9; unshare --mount --propagation private sleep 60 & sleep 2; nixos_tail_release $TARGET && echo FREE; kill %1; wait; nixos_tail_release $TARGET && echo LATER")
          print(out)
          assert "FREE" not in out and "LATER" in out, out
    '';
  };

  # What the installed system looks like on its first boot, from the configuration a release ISO installs:
  # `splash` once on the kernel command line (plymouth adds it; desktop.nix only says quiet), a Fedora-style
  # ~/.zshrc for every new account (no zsh-newuser-install wizard on first login), the staged Windows installer
  # removed from the ESP on first boot.
  installer-polish-eval =
    let c = self.nixosConfigurations.rime.config;
    in pkgs.runCommand "rime-installer-polish-eval" { } ''
      test ${toString (lib.count (p: p == "splash") c.boot.kernelParams)} = 1 \
        || { echo "splash is on the kernel command line ${toString (lib.count (p: p == "splash") c.boot.kernelParams)} times"; exit 1; }
      test ${toString (lib.count (p: p == "quiet") c.boot.kernelParams)} = 1
      ${lib.optionalString c.programs.zsh.enable ''
        test "${c.environment.etc."skel/.zshrc".mode or "missing"}" = 0644
        grep -Fx 'autoload -U compinit' ${c.environment.etc."skel/.zshrc".source}
      ''}
      test ${lib.boolToString c.programs.zsh.enable} = true
      grep -F 'rimeinst' ${c.systemd.units."rime-staged-cleanup.service".unit}/rime-staged-cleanup.service
      grep -Fx 'ConditionPathExists=/boot/rimeinst/handoff.cfg' ${c.systemd.units."rime-staged-cleanup.service".unit}/rime-staged-cleanup.service
      test -z "${c.networking.hostName}"   # the name is host.toml's (rime-hostlayer apply), never the image's
      # ... so hostnamed reads that file, not NixOS' /etc/static/hostname (absent): `hostnamectl --static`
      # said "(unset)" on the OVMF first boot until this was set.
      grep -Fx 'Environment="SYSTEMD_ETC_HOSTNAME=/etc/hostname"' \
        ${c.systemd.units."systemd-hostnamed.service".unit}/systemd-hostnamed.service \
        || { echo "systemd-hostnamed does not read /etc/hostname"; exit 1; }
      echo ok > $out
    '';

  installer-nixos = pkgs.testers.runNixOSTest {
    name = "rime-installer-nixos";
    globalTimeout = 2 * 3600; # a dozen installs and five power cuts

    nodes.installer = { pkgs, ... }: {
      virtualisation = {
        useEFIBoot = true;
        memorySize = 4096;
        cores = 4;
        diskSize = 12288;
        # vdb: the whole-disk target (21.5 GB, above every floor); vdc: 16 GiB = 17.2 GB, above the plain floor
        # (17 GB) and below the gaming one (19 GB); vdd: a Windows-shaped disk for partition mode; vde: a small stick
        # for the recovery key; vdf: 15 GiB = 16.1 GB, below the plain floor.
        emptyDiskImages = [ 20480 16384 24576 64 15360 ];
        additionalPaths = [ target targetGaming ];
      };
      nix.settings.experimental-features = [ "nix-command" ];
      # The release registry the installed system's `rime trust --gate` reads (update.toml repository).
      services.dockerRegistry.enable = true;
      virtualisation.containers.enable = true; # skopeo's policy.json, to publish the release into it
      # The caches the http installs fetch from, served on this machine (the engine resolves their names first).
      networking.hosts."127.0.0.1" = [ "rime-cache.test" "upstream-cache.test" ];
      environment.systemPackages = [
        engine
        pkgs.gptfdisk
        pkgs.parted
        pkgs.dosfstools
        pkgs.btrfs-progs
        pkgs.cryptsetup
        pkgs.efibootmgr
        pkgs.mtools
        pkgs.util-linux
        pkgs.python3
        pkgs.openssl
        pkgs.ntfs3g
        pkgs.findutils
        pkgs.e2fsprogs
        pkgs.skopeo
        pkgs.squashfsTools
        pkgs.zstd
      ];
    };

    testScript = ''
      import json, re, shlex
      SYSTEM = "${target}"
      GAMING = "${targetGaming}"
      KEYS = "${keys}"
      REPO = "${repo}"
      PY = "${pkgs.python3}/bin/python3"
      MINT = f"{PY} -I ${engine}/libexec/mint-test-release.py --lib ${engine}/bin/rime_nix_release.py"
      ENV = ("RIME_NIXOS_STAMPS=/tmp/stamps RIME_NIXOS_EFI_SRC=/tmp/efi "
             "RIME_NIXOS_GRUB_STATIC=/tmp/grub-static")

      installer.wait_for_unit("multi-user.target")
      installer.succeed("rm -f /etc/localtime")  # no timezone in the live env: the answer has to name one

      def mint(out, *extra, key=f"{KEYS}/good.key", cert=f"{KEYS}/good.pem"):
          print(installer.succeed(
              f"{MINT} --system {SYSTEM} --also-variant plain-gaming={GAMING} --repo {REPO} --cache file:///tmp/cache "
              f"--key \"$(cat {KEYS}/cache.pub)\" --sign-key {key} --sign-cert {cert} --ca {KEYS}/ca.pem --out {out} "
              + " ".join(extra)))

      def stamps(d, release=None):
          # A copy of the ISO's stamps; RELEASE: another release record in place of the good one.
          installer.succeed(f"rm -rf {d} && cp -r /tmp/stamps {d}")
          if release:
              installer.succeed(f"rm -rf {d}/nixos-release && cp -r {release} {d}/nixos-release")

      with subtest("a TEST-signed cache holding the system, its signed release record, and the ISO's stamps"):
          installer.succeed(
              "mkdir -p /tmp/stamps /tmp/efi /tmp/grub-static/configs.d",
              f"nix copy --to 'file:///tmp/cache?compression=zstd&secret-key={KEYS}/cache.sec' {SYSTEM} {GAMING}",
              f"cp {KEYS}/cache.pub /tmp/stamps/nixos-cache.pub",
              "cp ${choices} /tmp/stamps/nixos-choices.json",
              f"echo {SYSTEM} > /tmp/stamps/nixos-system",
              "echo file:///tmp/cache > /tmp/stamps/nixos-cache",
              "echo unsigned > /tmp/stamps/kernel-signed",
              "for f in shimx64.efi grubx64.efi mmx64.efi BOOTX64.CSV; do echo fixture-$f > /tmp/efi/$f; done",
              "echo 'fixture: static efi' > /tmp/grub-static/grub-static-efi.cfg",
              "echo 'fixture: static pre' > /tmp/grub-static/grub-static-pre.cfg",
              "echo 'fixture: blscfg' > /tmp/grub-static/configs.d/10_blscfg.cfg",
          )
          mint("/tmp/stamps/nixos-release")

      with subtest("the release is served from a registry, as `rime trust --gate` of an installed system fetches it"):
          installer.wait_for_unit("docker-registry.service")
          installer.wait_for_open_port(5000)
          d = installer.succeed("sha256sum /tmp/stamps/nixos-release/manifest/manifest.json | cut -d' ' -f1").strip()
          installer.succeed(
              f"skopeo copy --quiet --preserve-digests --dest-tls-verify=false dir:/tmp/stamps/nixos-release/manifest docker://{REPO}:nix-test",
              f"skopeo copy --quiet --preserve-digests --dest-tls-verify=false dir:/tmp/stamps/nixos-release/sig docker://{REPO}:sha256-{d}.sig",
              f"test \"$(skopeo inspect --raw --tls-verify=false docker://{REPO}@sha256:{d} | sha256sum | cut -d' ' -f1)\" = {d}",
          )

      def gate(variant, top):
          # The installed system's own `rime trust --gate`, with its own /run/current-system (nixos-enter activates
          # it) and update.toml: the signed release it was installed as names this toplevel.
          installer.succeed(
              "mkdir -p /mnt && mount -o subvol=@nixos /dev/vdb2 /mnt && mount -o subvol=@nix /dev/vdb2 /mnt/nix")
          rc, out = installer.execute("nixos-enter --root /mnt -- rime trust --gate 2>&1")
          installer.succeed("umount -R /mnt")
          print(out)
          assert rc == 0, out
          assert f"system:    {top} is the signed {variant} system of 2026.11.02" in out, out
          assert "signature: verified" in out, out

      def answers(disk, **over):
          fp = installer.succeed(f"lsblk -bdnP -o MAJ:MIN,SIZE,WWN,SERIAL,PTUUID,PARTUUID,PARTTYPE {disk} | head -1").strip()
          a = dict(mode="disk", disk=disk, username="alex", password="checkpass1", hostname="rime-check",
                   timezone="Australia/Perth", locale="en_AU.UTF-8", keymap="de", encrypt="no",
                   confirmed="ERASE", confirm_target=disk, confirm_disk_id=fp)
          if over.get("mode") == "partition":
              for k, dev in (("confirm_target_id", over["target"]), ("confirm_esp_id", over["esp"])):
                  a[k] = installer.succeed(f"lsblk -bdnP -o MAJ:MIN,SIZE,WWN,SERIAL,PTUUID,PARTUUID,PARTTYPE {dev} | head -1").strip()
              a["confirm_target"] = over["target"]
          a.update(over)
          body = "".join(f"{k}={v}\n" for k, v in a.items() if v is not None)
          installer.succeed(f"printf %s {shlex.quote(body)} > /tmp/answers")

      def run(extra=""):
          return installer.execute(f"{ENV} {extra} rime-install --headless /tmp/answers 2>&1")

      def untouched(disk):
          # blkid -p exits 2 when it finds no signature at all: no partition table, no filesystem.
          installer.succeed(f"rc=0; blkid -p {disk} || rc=$?; test $rc -eq 2")

      def refused(disk, extra, *want):
          rc, out = run(extra)
          print(out)
          assert rc != 0 and "Nothing has been erased" in out, out
          for w in want:
              assert w in out, (w, out)
          untouched(disk)

      with subtest("refused by name, nothing written: a disk below the plain floor (floors.nix: ${toString choicesData.variants.plain.disk_gb} GB)"):
          answers("/dev/vdf")
          refused("/dev/vdf", "", "/dev/vdf is too small for Rime OS: 16 GB",
                  "Rime OS needs a disk of at least ${toString choicesData.variants.plain.disk_gb} GB")

      with subtest("refused by name, nothing written: gaming chosen on a disk below the gaming floor (${toString choicesData.variants.plain-gaming.disk_gb} GB)"):
          answers("/dev/vdc", gaming="yes")
          refused("/dev/vdc", "", "/dev/vdc is too small for Rime OS with gaming (Steam): 17 GB",
                  "needs a disk of at least ${toString choicesData.variants.plain-gaming.disk_gb} GB",
                  "Without gaming Rime OS needs ${toString choicesData.variants.plain.disk_gb} GB")

      with subtest("refused by name, nothing written: gaming chosen on a partition below the gaming partition floor (${toString choicesData.variants.plain-gaming.partition_gb} GB); plain fits it (dry run)"):
          # vdf2 is about 15.6 GB: above the plain partition floor (15 GB), below the gaming one (17 GB).
          installer.succeed(
              "sgdisk -n 1:0:+512M -t 1:ef00 -n 2:0:0 -t 2:8304 /dev/vdf", "udevadm settle",
              "mkfs.vfat -F 32 -n ESPTEST /dev/vdf1")
          answers("/dev/vdf", mode="partition", target="/dev/vdf2", esp="/dev/vdf1", gaming="yes")
          rc, out = run()
          print(out)
          assert rc != 0 and "Nothing has been erased" in out, out
          for w in ("/dev/vdf2 is too small for Rime OS with gaming (Steam): 15 GB",
                    "needs a partition of at least ${toString choicesData.variants.plain-gaming.partition_gb} GB",
                    "Without gaming Rime OS needs ${toString choicesData.variants.plain.partition_gb} GB"):
              assert w in out, (w, out)
          installer.succeed("t=$(blkid -p -s TYPE -o value /dev/vdf2 || true); test -z \"$t\"")
          answers("/dev/vdf", mode="partition", target="/dev/vdf2", esp="/dev/vdf1")
          rc, out = run("RIME_DRY_RUN=1")
          print(out)
          assert rc == 0 and "RIME-INSTALL-DRYRUN-OK" in out, out
          installer.succeed("t=$(blkid -p -s TYPE -o value /dev/vdf2 || true); test -z \"$t\"",
                            "wipefs -a /dev/vdf1 /dev/vdf2 /dev/vdf", "udevadm settle")

      with subtest("the same disk passes every check for the plain system (dry run: nothing written)"):
          answers("/dev/vdc")
          rc, out = run("RIME_DRY_RUN=1")
          print(out)
          assert rc == 0 and "RIME-INSTALL-DRYRUN-OK" in out, out
          untouched("/dev/vdc")

      with subtest("refused by name, nothing written: an ISO with no list of its systems and their floors"):
          stamps("/tmp/s-nochoices")
          installer.succeed("rm /tmp/s-nochoices/nixos-choices.json")
          answers("/dev/vdb")
          refused("/dev/vdb", "RIME_NIXOS_STAMPS=/tmp/s-nochoices", "carries no list of the systems it installs")

      with subtest("refused by name, nothing written: gaming chosen, and the release has no plain-gaming system"):
          print(installer.succeed(
              f"{MINT} --system {SYSTEM} --repo {REPO} --cache file:///tmp/cache --key \"$(cat {KEYS}/cache.pub)\" "
              f"--sign-key {KEYS}/good.key --sign-cert {KEYS}/good.pem --ca {KEYS}/ca.pem --out /tmp/rel-plain"))
          stamps("/tmp/s-plainonly", "/tmp/rel-plain")
          answers("/dev/vdb", gaming="yes")
          refused("/dev/vdb", "RIME_NIXOS_STAMPS=/tmp/s-plainonly", "release 2026.11.02 has no plain-gaming system")

      with subtest("refused by name, nothing written: a gaming answer that is neither yes nor no"):
          answers("/dev/vdb", gaming="maybe")
          refused("/dev/vdb", "", "bad gaming 'maybe'")

      with subtest("refused by name, nothing written: no timezone"):
          answers("/dev/vdb", timezone=None)
          rc, out = run()
          print(out)
          assert rc != 0 and "timezone" in out.lower() and "Nothing has been erased" in out, out
          untouched("/dev/vdb")

      answers("/dev/vdb")

      with subtest("refused by name, nothing written: an ISO with no release record"):
          stamps("/tmp/s-norel")
          installer.succeed("rm -rf /tmp/s-norel/nixos-release")
          refused("/dev/vdb", "RIME_NIXOS_STAMPS=/tmp/s-norel", "carries no signed release record")

      with subtest("refused by name, nothing written: a release signed by another identity"):
          mint("/tmp/rel-wrong", key=f"{KEYS}/wrong.key", cert=f"{KEYS}/wrong.pem")
          stamps("/tmp/s-wrong", "/tmp/rel-wrong")
          refused("/dev/vdb", "RIME_NIXOS_STAMPS=/tmp/s-wrong", "failed its release check",
                  "signed by https://github.com/AndreNijman/rime-os/.github/workflows/build-image.yml@refs/heads/main")

      with subtest("refused by name, nothing written: a release manifest changed after it was signed"):
          stamps("/tmp/s-tamper")
          # The manifest names its layer by digest; a layer edited after signing no longer matches it.
          installer.succeed(
              "cd /tmp/s-tamper/nixos-release/manifest && "
              f"{PY} -c 'import json,sys; m=json.load(open(\"manifest.json\")); print(m[\"layers\"][0][\"digest\"].split(\":\")[1])' > /tmp/layer",
              "sed -i 's/\"release\":\"2026.11.02\"/\"release\":\"2026.11.03\"/' /tmp/s-tamper/nixos-release/manifest/$(cat /tmp/layer)",
              "grep -F '2026.11.03' /tmp/s-tamper/nixos-release/manifest/$(cat /tmp/layer)",
          )
          refused("/dev/vdb", "RIME_NIXOS_STAMPS=/tmp/s-tamper", "the release manifest does not match its signed digest")

      with subtest("refused by name, nothing written: the ISO's system is not the release's"):
          stamps("/tmp/s-top")
          other = installer.succeed("readlink -f /run/current-system").strip()
          installer.succeed(f"echo {other} > /tmp/s-top/nixos-system")
          refused("/dev/vdb", "RIME_NIXOS_STAMPS=/tmp/s-top", f"this ISO installs {other}, and release 2026.11.02's plain system is {SYSTEM}")

      with subtest("refused by name, nothing written: the cache's copy of the system is not the release's"):
          mint("/tmp/rel-narhash", "--bad-narhash")
          stamps("/tmp/s-narhash", "/tmp/rel-narhash")
          refused("/dev/vdb", "RIME_NIXOS_STAMPS=/tmp/s-narhash",
                  f"file:///tmp/cache's copy of {SYSTEM} is not the one the signed release names (NarHash")

      with subtest("refused by name, nothing written: an ISO trusting a key the release does not name"):
          stamps("/tmp/s-otherkey")
          installer.succeed(f"cp {KEYS}/wrong-cache.pub /tmp/s-otherkey/nixos-cache.pub")
          refused("/dev/vdb", "RIME_NIXOS_STAMPS=/tmp/s-otherkey",
                  "the ISO trusts the cache key rime-test-wrong-cache-1, and release 2026.11.02 names other keys (rime-test-cache-1)")

      with subtest("refused by name, nothing written: a cache signed by another key OF THE SAME NAME"):
          # Same paths, same NarHash, a signature line naming the right key: only the signature itself is wrong.
          # The checker's narinfo lookup cannot see that; `nix store verify` with the trusted key does.
          installer.succeed(
              "nix key generate-secret --key-name rime-test-cache-1 > /tmp/same.sec",
              f"nix copy --to 'file:///tmp/cache-same?compression=zstd&secret-key=/tmp/same.sec' {SYSTEM}",
          )
          refused("/dev/vdb", "RIME_NIXOS_CACHE=file:///tmp/cache-same",
                  "is not signed by rime-test-cache-1 (file:///tmp/cache-same)")
          # Those words also cover a cache that does not answer; the log says which it was.
          installer.succeed("grep -F 'is untrusted' /var/log/rime-install.log")
          installer.succeed("rm -rf /tmp/cache-same")

      with subtest("refused by name, nothing written: another disk already answers to Rime's root label"):
          installer.succeed("mkfs.btrfs -q -f -L rime-root /dev/vdc")
          refused("/dev/vdb", "", "/dev/vdc already carries the label \"rime-root\"")
          installer.succeed("wipefs -a /dev/vdc")

      with subtest("installs the prebuilt system onto the whole disk"):
          answers("/dev/vdb")
          rc, out = run("RIME_EXTRA_KARGS='console=ttyS0,115200'")
          print(out)
          assert rc == 0 and "RIME-INSTALL-OK" in out, out
          print(installer.succeed("cat /var/log/rime-install.log | tail -n 40"))
          assert "System:    plain" in out, out

      with subtest("GPT: a 2 GiB ESP and a Linux root partition"):
          parts = installer.succeed("lsblk -bnrpo NAME,SIZE,PARTTYPE,FSTYPE,LABEL /dev/vdb").splitlines()
          print(parts)
          esp = parts[1].split(); root = parts[2].split()
          assert esp[0] == "/dev/vdb1" and int(esp[1]) == 2048 * 1024 * 1024, esp
          assert esp[2] == "c12a7328-f81f-11d2-ba4b-00a0c93ec93b" and esp[3:] == ["vfat", "RIME-ESP"], esp
          assert root[0] == "/dev/vdb2" and root[2] == "4f68bce3-e8cd-4db1-96e7-fbcaf984b709", root
          assert root[3:] == ["btrfs", "rime-root"], root

      installer.succeed("mkdir -p /mnt /esp && mount -o subvolid=5 /dev/vdb2 /mnt && mount /dev/vdb1 /esp")

      with subtest("btrfs: @nixos, @nix, @home; the system mounts them compressed"):
          # Top level only (-o): systemd-tmpfiles' `v` lines nest /srv, /tmp, /var/tmp, ... inside @nixos.
          subs = installer.succeed("btrfs subvolume list -o /mnt | awk '{print $NF}' | sort").split()
          assert subs == ["@home", "@nix", "@nixos"], subs
          # The installed /etc/fstab links into /etc/static (absolute): read the system's own, the profile is it.
          fstab = installer.succeed(f"cat {SYSTEM}/etc/fstab")
          for s in ("@nixos", "@nix", "@home"):
              assert f"subvol={s},compress-force=zstd:3" in fstab, fstab
          installer.succeed(f"test -e /mnt/@nix/store/{SYSTEM.removeprefix('/nix/store/')}")
          installer.succeed("test -L /mnt/@nixos/home && test \"$(readlink /mnt/@nixos/home)\" = /var/home || test \"$(readlink /mnt/@nixos/home)\" = var/home")

      with subtest("the installed system is the prebuilt one: /etc/NIXOS, the system profile"):
          installer.succeed("test -e /mnt/@nixos/etc/NIXOS")
          gen = installer.succeed("readlink /mnt/@nix/var/nix/profiles/system").strip()
          assert installer.succeed(f"readlink /mnt/@nix/var/nix/profiles/{gen}").strip() == SYSTEM

      with subtest("the installed release is recorded the way `rime update` records one"):
          applied = json.loads(installer.succeed("cat /mnt/@nixos/var/lib/rime/nix/applied.json"))
          print(applied)
          r = applied["releases"][0]
          digest = installer.succeed("sha256sum /tmp/stamps/nixos-release/manifest/manifest.json | cut -d' ' -f1").strip()
          assert r["release"] == "2026.11.02" and r["toplevel"] == SYSTEM and r["generation"] == 1, r
          assert r["digest"] == "sha256:" + digest, (r, digest)
          installer.succeed(
              f"test \"$(cat /mnt/@nixos/var/lib/rime/nix/releases/2026.11.02/digest)\" = sha256:{digest}",
              f"grep -F '{SYSTEM}' /mnt/@nixos/var/lib/rime/nix/releases/2026.11.02/manifest.json",
              "test \"$(stat -c %a /mnt/@nixos/var/lib/rime/nix/applied.json)\" = 644",
          )

      with subtest("journald's directory is No_COW before anything is written to it; no feature switched on"):
          attrs = installer.succeed("lsattr -d /mnt/@nixos/var/log/journal").split()[0]
          print(attrs)
          assert "C" in attrs, attrs
          installer.succeed("test -z \"$(ls -A /mnt/@nixos/var/log/journal)\"")
          installer.succeed("test ! -e /mnt/@nixos/var/lib/rime/switch/rime-feature@gaming.target.on")

      with subtest("ESP: Fedora's shim and GRUB, the static config, the boot hook's BLS entry"):
          installer.succeed(
              "cmp /esp/EFI/fedora/shimx64.efi /tmp/efi/shimx64.efi",
              "cmp /esp/EFI/BOOT/BOOTX64.EFI /tmp/efi/shimx64.efi",
              "cmp /esp/EFI/fedora/grubx64.efi /tmp/efi/grubx64.efi",
              "cmp /esp/EFI/fedora/grub.cfg /tmp/grub-static/grub-static-efi.cfg",
              "grep -x '### BEGIN 10_blscfg.cfg ###' /esp/grub2/grub.cfg",
          )
          uuid = installer.succeed("blkid -s UUID -o value /dev/vdb1").strip()
          installer.succeed(f"grep -x 'set BOOT_UUID=\"{uuid}\"' /esp/grub2/bootuuid.cfg /esp/EFI/fedora/bootuuid.cfg")
          entry = installer.succeed("cat /esp/loader/entries/*.conf")
          print(entry)
          assert f"init={SYSTEM}/init" in entry and "console=ttyS0,115200" in entry, entry

      with subtest("host.toml: hostname, timezone, locale, keymap"):
          toml = installer.succeed("cat /mnt/@nixos/var/lib/rime/host.toml")
          print(toml)
          vendor = installer.succeed("awk -F': *' '/^vendor_id/ { print $2; exit }' /proc/cpuinfo").strip()
          mc = {"GenuineIntel": "intel", "AuthenticAMD": "amd"}.get(vendor, "both")
          for line in ('hostname = "rime-check"', 'timezone = "Australia/Perth"', 'LANG = "en_AU.UTF-8"',
                       'xkb_layout = "de"', 'layout = "bls"', f'microcode = "{mc}"'):
              assert line in toml, (line, toml)

      with subtest("the account: a password, wheel, a home on @home"):
          installer.succeed("grep -E '^alex:[^!*:]' /mnt/@nixos/etc/shadow")
          installer.succeed("grep -E '^wheel:.*\\balex\\b' /mnt/@nixos/etc/group")
          installer.succeed("test -d /mnt/@home/alex")
          # A static name from the first activation on (nixos-install's, via rime-hostlayer apply from host.toml),
          # and the image's ~/.zshrc, so zsh's first-login wizard does not run.
          assert installer.succeed("cat /mnt/@nixos/etc/hostname").strip() == "rime-check"
          installer.succeed(f"cmp /mnt/@home/alex/.zshrc {SYSTEM}/etc/skel/.zshrc")

      with subtest("a firmware entry for shim"):
          print(installer.succeed("efibootmgr -v"))
          installer.succeed("efibootmgr -v | grep -i 'Rime OS' | grep -i 'shimx64.efi'")

      installer.succeed("umount /esp /mnt")

      with subtest("the installed system passes `rime trust --gate` before its first update"):
          gate("plain", SYSTEM)

      with subtest("gaming chosen: the release's plain-gaming system, its switch on, the gate passes"):
          answers("/dev/vdb", gaming="yes")
          rc, out = run()
          print(out)
          assert rc == 0 and "RIME-INSTALL-OK" in out and "System:    plain-gaming (Steam and Gaming Mode included)" in out, out
          installer.succeed("mkdir -p /mnt && mount -o subvolid=5 /dev/vdb2 /mnt")
          gen = installer.succeed("readlink /mnt/@nix/var/nix/profiles/system").strip()
          assert installer.succeed(f"readlink /mnt/@nix/var/nix/profiles/{gen}").strip() == GAMING
          # What boots is that system: the boot entry names its init (/etc is only set up by its first activation).
          installer.succeed("mkdir -p /esp && mount /dev/vdb1 /esp")
          entry = installer.succeed("cat /esp/loader/entries/*.conf")
          installer.succeed("umount /esp")
          assert f"init={GAMING}/init" in entry and f"init={SYSTEM}/init" not in entry, entry
          r = json.loads(installer.succeed("cat /mnt/@nixos/var/lib/rime/nix/applied.json"))["releases"][0]
          assert r["toplevel"] == GAMING, r
          sw = "/mnt/@nixos/var/lib/rime/switch/rime-feature@gaming.target.on"
          assert installer.succeed(f"cat {sw}") == "steam\n"
          installer.succeed(f"test \"$(stat -c %a {sw})\" = 644")
          installer.succeed("umount /mnt")
          gate("plain-gaming", GAMING)

      with subtest("two caches over http: Rime's paths from Rime's, the libc closure from the upstream one"):
          # The production shape (cache.rimeos.com + cache.nixos.org): the release says which cache each path comes
          # from (origin), each cache is verified with its own key, and the paths are copied per origin. Rime's
          # cache here does NOT hold the upstream paths: the install can only succeed by taking them upstream.
          installer.succeed(
              f"nix path-info -r $(nix path-info -r {SYSTEM} | grep -E -- '-glibc-[0-9][^/]*$' | sort | head -1) > /tmp/up.paths",
              "test -s /tmp/up.paths",
              "nix key generate-secret --key-name rime-test-upstream-1 > /tmp/up.sec",
              "nix key convert-secret-to-public < /tmp/up.sec > /tmp/up.pub",
              "nix copy --to 'file:///tmp/upcache?compression=zstd&secret-key=/tmp/up.sec' $(cat /tmp/up.paths)",
              "cp -al /tmp/cache /tmp/httpcache",
              "for p in $(cat /tmp/up.paths); do h=$(basename $p | cut -c1-32); rm /tmp/httpcache/$h.narinfo; done",
              f"systemd-run --unit rime-cache-http {PY} -m http.server 8080 --bind 127.0.0.1 --directory /tmp/httpcache",
              f"systemd-run --unit upstream-cache-http {PY} -m http.server 8081 --bind 127.0.0.1 --directory /tmp/upcache",
          )
          installer.wait_for_open_port(8080)
          installer.wait_for_open_port(8081)
          mint("/tmp/rel-up", "--upstream-cache file:///tmp/upcache", "--upstream-key \"$(cat /tmp/up.pub)\"",
               "--upstream-paths /tmp/up.paths")
          stamps("/tmp/s-up", "/tmp/rel-up")
          installer.succeed("cp /tmp/up.pub /tmp/s-up/nixos-upstream-cache.pub")
          HTTP = ("RIME_NIXOS_STAMPS=/tmp/s-up RIME_NIXOS_CACHE=http://rime-cache.test:8080 "
                  "RIME_NIXOS_UPSTREAM_CACHE=http://upstream-cache.test:8081")

      with subtest("refused by name, nothing written: no network route to a cache that is downloaded from"):
          installer.succeed("wipefs -a /dev/vdb2 /dev/vdb1 /dev/vdb", "udevadm settle")
          answers("/dev/vdb")
          installer.succeed("ip route del default || true")
          refused("/dev/vdb", HTTP, "not connected to any network")
          installer.succeed("ip route add default via 192.168.1.254 dev eth1")

      with subtest("refused by name, nothing written: no DNS for the cache"):
          refused("/dev/vdb", HTTP.replace("http://rime-cache.test:8080", "http://nowhere.invalid:8080"),
                  "cannot look up nowhere.invalid (no DNS)")

      with subtest("refused by name, nothing written: a release that takes paths upstream, on an ISO that names no upstream cache"):
          stamps("/tmp/s-up-none", "/tmp/rel-up")
          refused("/dev/vdb", "RIME_NIXOS_STAMPS=/tmp/s-up-none RIME_NIXOS_CACHE=http://rime-cache.test:8080",
                  "takes", "store paths from the upstream cache, and this ISO names none")

      with subtest("installs over http from both caches"):
          answers("/dev/vdb")
          # A production NixOS ISO carries the netinstall MARKER file (build-live-iso.sh writes it; the GUI's network
          # page reads it) and no pinned image digest, so rime-install starts with NETINSTALL=1 from the file itself,
          # exactly as on the ISO. The NixOS library switches it off: the bootc netinstall steps (the pinned digest,
          # skopeo, the registry) must never run on this path, or this install would die on the missing digest.
          installer.succeed("mkdir -p /usr/lib/rime-installer && touch /usr/lib/rime-installer/netinstall",
                            "test ! -e /usr/lib/rime-installer/image-digest")
          rc, out = run(HTTP)
          installer.succeed("rm -rf /usr/lib/rime-installer")
          print(out)
          assert rc == 0 and "RIME-INSTALL-OK" in out, out
          ilog = installer.succeed("cat /var/log/rime-install.log")
          assert "Network install: Rime OS will be downloaded" not in ilog, ilog
          summary = json.loads(installer.succeed("cat /run/rime-installer/nixos/release/summary.json"))
          print(summary)
          ups = len(installer.succeed("cat /tmp/up.paths").split())
          assert summary["upstream"] == ups and summary["rime"] > 0, (summary, ups)
          assert "nixos: TEST cache http://rime-cache.test:8080" in ilog, ilog
          installer.succeed(
              "mount -o subvol=@nix /dev/vdb2 /mnt",
              "for p in $(cat /tmp/up.paths); do test -e /mnt/store/$(basename $p); done",
              f"test -e /mnt/store/{SYSTEM.removeprefix('/nix/store/')}",
              "umount /mnt",
          )

      # ── the offline ISO: one cache on the medium, two signers, no network ──────────────────────────────────────
      OFF = "RIME_NIXOS_STAMPS=/tmp/s-off RIME_LIVE_MEDIUM=/tmp/live"

      def medium(cache, stamp=True):
          # nix-cache.img as build-live-iso.sh makes it, and the live environment's record of it.
          installer.succeed(
              "mkdir -p /tmp/live && rm -f /tmp/live/nix-cache.img",
              f"mksquashfs {cache} /tmp/live/nix-cache.img -comp zstd -b 1M -noD -all-root -no-progress >/dev/null",
          )
          if stamp:
              installer.succeed("echo \"$(sha256sum < /tmp/live/nix-cache.img | cut -d' ' -f1) $(stat -c %s /tmp/live/nix-cache.img)\" > /tmp/s-off/nixos-cache-image")

      def spoiled(name):
          # The medium's cache with the narinfo and NAR of one Rime-signed path its own to change.
          installer.succeed(f"rm -rf /tmp/{name} && cp -a /tmp/offcache /tmp/{name}")
          h = SYSTEM.removeprefix("/nix/store/")[:32]
          return f"/tmp/{name}/{h}.narinfo"

      with subtest("offline: an ISO whose cache mixes both signers, each path keeping its own cache's signature"):
          installer.succeed(
              "cp -a /tmp/httpcache /tmp/offcache && cp -a /tmp/upcache/. /tmp/offcache/",
              "wipefs -a /dev/vdb2 /dev/vdb1 /dev/vdb", "udevadm settle",
              "ip route del default || true",
          )
          stamps("/tmp/s-off", "/tmp/rel-up")
          installer.succeed("echo iso | tee /tmp/s-off/nixos-cache > /tmp/s-off/nixos-upstream-cache",
                            "cp /tmp/up.pub /tmp/s-off/nixos-upstream-cache.pub")
          medium("/tmp/offcache")
          answers("/dev/vdb")

      with subtest("refused by name, nothing written: a computer started in legacy BIOS mode"):
          refused("/dev/vdb", OFF + " RIME_EFI_SYSFS=/nonexistent", "legacy BIOS mode", "set the boot mode to UEFI")

      with subtest("refused by name, nothing written: no copy on the medium, a truncated one, a damaged one"):
          installer.succeed("mv /tmp/live/nix-cache.img /tmp/good.img")
          refused("/dev/vdb", OFF, "nix-cache.img is missing", "This USB stick's copy of Rime OS cannot be used")
          installer.succeed("head -c -4096 /tmp/good.img > /tmp/live/nix-cache.img")
          refused("/dev/vdb", OFF, "bytes instead of")
          installer.succeed("cp /tmp/good.img /tmp/live/nix-cache.img",
                            "printf '\\377\\376' | dd of=/tmp/live/nix-cache.img bs=1 seek=5000000 conv=notrunc status=none")
          refused("/dev/vdb", OFF, "it is damaged (its SHA-256")
          installer.succeed("rm /tmp/s-off/nixos-cache-image", "cp /tmp/good.img /tmp/live/nix-cache.img")
          refused("/dev/vdb", OFF, "does not say which copy of Rime OS it carries")

      with subtest("refused by name, nothing written: a package changed inside the ISO's cache (the ISO's own hashes agree)"):
          ni = spoiled("c-path")
          installer.succeed(
              f"nar=/tmp/c-path/$(sed -n 's/^URL: //p' {ni}); zstd -dc $nar > /tmp/x.nar && rm $nar",
              # One bit of the last file in the archive: it still unpacks, its content hash is wrong.
              f"{PY} -c 'd=bytearray(open(\"/tmp/x.nar\",\"rb\").read()); t=b\"\\x08\"+bytes(7)+b\"contents\"; i=d.index(t)+24; d[i]^=1; open(\"/tmp/x.nar\",\"wb\").write(d)'",
              f"zstd -q /tmp/x.nar -o /tmp/c-path/$(sed -n 's/^URL: //p' {ni})",
          )
          medium("/tmp/c-path")
          refused("/dev/vdb", OFF, f"{SYSTEM} was changed or damaged since it was signed")

      with subtest("refused by name, nothing written: a package in the ISO's cache signed by another key of the same name"):
          ni = spoiled("c-sig")
          installer.succeed("nix key generate-secret --key-name rime-test-cache-1 > /tmp/same2.sec",
                            f"sed -i '/^Sig: /d' {ni}",
                            f"echo \"Sig: rime-test-cache-1:$(head -c 64 /dev/urandom | base64 -w0)\" >> {ni}")
          medium("/tmp/c-sig")
          refused("/dev/vdb", OFF, "it is not signed by rime-test-cache-1")

      with subtest("refused by name, nothing written: an upstream path that only the Rime key's name vouches for"):
          installer.succeed("rm -rf /tmp/c-up && cp -a /tmp/offcache /tmp/c-up",
                            "h=$(basename $(head -1 /tmp/up.paths) | cut -c1-32); sed -i 's/^Sig: rime-test-upstream-1:/Sig: rime-test-cache-1:/' /tmp/c-up/$h.narinfo")
          medium("/tmp/c-up")
          refused("/dev/vdb", OFF, "failed its release check", "is not signed by rime-test-upstream-1")
          installer.succeed("rm -rf /tmp/c-path /tmp/c-sig /tmp/c-up /tmp/x.nar")

      with subtest("refused by name, nothing written: the manifest on an offline ISO changed after it was signed"):
          medium("/tmp/offcache")
          installer.succeed(
              "cp -a /tmp/s-off /tmp/s-off-m",
              "sed -i 's/\"release\":\"2026.11.02\"/\"release\":\"2026.11.03\"/' "
              f"/tmp/s-off-m/nixos-release/manifest/$({PY} -c 'import json; print(json.load(open(\"/tmp/s-off-m/nixos-release/manifest/manifest.json\"))[\"layers\"][0][\"digest\"].split(\":\")[1])')",
          )
          refused("/dev/vdb", OFF.replace("/tmp/s-off", "/tmp/s-off-m"), "the release manifest does not match its signed digest",
                  "download the ISO again")

      with subtest("offline: installs with no network at all, and the installed system names the normal update caches"):
          rc, out = run(OFF)
          print(out)
          assert rc == 0 and "RIME-INSTALL-OK" in out and "ownload" not in out, out
          installer.succeed(
              "mount -o subvol=@nix /dev/vdb2 /mnt",
              "for p in $(cat /tmp/up.paths); do test -e /mnt/store/$(basename $p); done",
              f"test -e /mnt/store/{SYSTEM.removeprefix('/nix/store/')}",
              "umount /mnt",
              "! findmnt /run/rime-installer/nixos/cache && ! findmnt /run/rime-installer/nixos/medium && ! losetup -l | grep nix-cache",
              # Nothing of the installer's cache is written down on the installed system.
              "mount -o subvol=@nixos /dev/vdb2 /mnt && ! grep -rIl 'rime-installer/nixos/cache' /mnt/etc /mnt/var; umount /mnt",
          )
          # The record `rime update` starts from is this release's (the TEST registry does not serve it, so no gate here;
          # the OVMF lab runs the gate and an update on a real release).
          assert installer.succeed(
              "mount -o ro,subvol=@nixos /dev/vdb2 /mnt; cat /mnt/var/lib/rime/nix/applied.json; umount /mnt"
          ).count(installer.succeed("sha256sum < /tmp/rel-up/manifest/manifest.json | cut -d' ' -f1").strip()) == 1
          installer.succeed("ip route add default via 192.168.1.254 dev eth1")

      with subtest("LUKS with a German keymap: installed, and the unlock prompt's keymap is on the boot entry"):
          # D9 refused this until the initrd carried every console keymap (nix/modules/keymap.nix): the boot hook
          # now puts host.toml's console keymap on every entry (rd.vconsole.keymap=de).
          answers("/dev/vdb", encrypt="yes", lukspass="rimecheckluks42", keymap="de")
          # As a stick the machine started from: its small EFI partition, writable.
          # `blkid -L` is how an engine finds that partition; udev learns of the new label only after mkfs has closed it.
          installer.succeed("mkfs.vfat -n RIMEEFI /dev/vde", "udevadm trigger --action=change --settle /dev/vde")
          print(installer.execute("blkid -L RIMEEFI; blkid -p /dev/vde; ls -l /dev/disk/by-label")[1])
          installer.wait_until_succeeds("test \"$(blkid -L RIMEEFI)\" = /dev/vde", timeout=60)
          rc, out = run("RIME_KBD_KEYMAPS=${pkgs.kbd}/share/keymaps RIME_LUKS_ENROLL_LOCAL=${enrolStub} "
                        "RIME_LUKS_PBKDF_MEMORY=32768")
          print(out)
          assert rc == 0 and "RIME-INSTALL-OK" in out, out
          installer.succeed("test \"$(blkid -s TYPE -o value /dev/vdb2)\" = crypto_LUKS")
          installer.succeed("mount /dev/vdb1 /esp")
          entry = installer.succeed("cat /esp/loader/entries/*.conf")
          print(entry)
          uuid = installer.succeed("cryptsetup luksUUID /dev/vdb2").strip()
          assert f"rd.luks.uuid={uuid}" in entry and "rd.vconsole.keymap=de" in entry, entry
          installer.succeed("umount /esp")
          key = installer.succeed("sed -n 's/^recovery_key=//p' /run/rime-installer/result").strip()
          assert len(key) == 71, key
          installer.succeed(f"printf %s {key} | cryptsetup open --test-passphrase --key-file - /dev/vdb2")

      with subtest("the recovery key: nothing is written that nobody asked for"):
          installer.succeed("sync", "blockdev --flushbufs /dev/vde", "mkdir -p /stick", "mount -o ro /dev/vde /stick",
                            "test -z \"$(find /stick -mindepth 1)\"", "umount /stick")
          for where in ("/dev/vde", "/dev/vdb1", "/var/log/rime-install.log"):
              rc, out = installer.execute(f"tr '\\0' '\\n' < {where} | grep -cF {key}")  # no line of zeros for grep to hold
              assert rc == 1 and out.strip() == "0", (where, rc, out)
          installer.succeed("wipefs -a /dev/vde")

      with subtest("the recovery key: saved to another stick, never to the installed disk"):
          def save(dev, extra=""):
              return installer.execute(f"printf '%s\\n' {key} | {extra} rime-install-save-key {dev} rime-check")
          rc, out = save("/dev/vdb", "RIME_RECOVERY_ALLOW_FIXED=1")
          print(out)
          assert rc == 1 and "is the disk Rime OS is installed on" in out, out
          rc, out = save("/dev/vde")
          print(out)
          assert rc == 1 and "/dev/vde is not a removable disk" in out, out
          rc, out = save("/dev/vde", "RIME_RECOVERY_ALLOW_FIXED=1")
          print(out)
          assert rc == 1 and "no filesystem the installer can write to" in out and "it formats nothing" in out, out
          # An encrypted stick with NO label: the label column is empty, and must not hide the volume's type.
          installer.succeed("printf x | cryptsetup luksFormat --batch-mode --pbkdf pbkdf2 --pbkdf-force-iterations 1000 "
                            "--key-file - /dev/vde")
          rc, out = save("/dev/vde", "RIME_RECOVERY_ALLOW_FIXED=1")
          print(out)
          assert rc == 1 and "holds an encrypted volume" in out, out
          installer.succeed("wipefs -a /dev/vde")
          installer.succeed("mkfs.vfat -n KEYSTICK /dev/vde")
          rc, out = save("/dev/vde", "RIME_RECOVERY_ALLOW_FIXED=1")
          print(out)
          assert rc == 0 and out.strip() == "RIME-RECOVERY-SAVED: rime-recovery-key-rime-check.txt on /dev/vde", out
          installer.succeed(
              "mkdir -p /stick && mount -o ro /dev/vde /stick",
              f"grep -x '    {key}' /stick/rime-recovery-key-rime-check.txt",
              "grep -x 'Anyone who has this stick can read the key and unlock the disk. Keep' /stick/rime-recovery-key-rime-check.txt",
              "umount /stick",
          )
          rc, out = save("/dev/vde", "RIME_RECOVERY_ALLOW_FIXED=1")
          assert rc == 0 and "rime-recovery-key-rime-check-2.txt" in out, out
          rc, out = installer.execute("printf 'not-a-key\\n' | RIME_RECOVERY_ALLOW_FIXED=1 rime-install-save-key /dev/vde")
          assert rc == 1 and "that is not a recovery key" in out, out

      with subtest("a Windows-shaped disk: Windows' ESP, MSR, NTFS; Rime's own ESP the Windows app staged; free space"):
          installer.succeed(
              "sgdisk -n 1:0:+260M -t 1:ef00 -c 1:'EFI system partition' -n 2:0:+16M -t 2:0c01 "
              "-n 3:0:+2G -t 3:0700 -c 3:'Basic data partition' -n 4:0:+2G -t 4:ef00 -c 4:RIME-EFI "
              "-n 5:0:+18G -t 5:8304 /dev/vdd",
              "udevadm settle",
              "mkfs.vfat -F 32 -n SYSTEM /dev/vdd1",
              "mmd -i /dev/vdd1 ::/EFI ::/EFI/Microsoft ::/EFI/Microsoft/Boot",
              "echo fixture-bootmgfw > /tmp/bootmgfw.efi && mcopy -i /dev/vdd1 /tmp/bootmgfw.efi ::/EFI/Microsoft/Boot/bootmgfw.efi",
              "mkfs.ntfs -Q -q -L Windows /dev/vdd3",
              "mkfs.vfat -F 32 -n RIME-EFI /dev/vdd4",
              "mkdir -p /stage && mount /dev/vdd4 /stage",
              "mkdir -p /stage/rimeinst /stage/EFI/rimeinst /stage/EFI/BOOT",
              "cp /tmp/efi/shimx64.efi /stage/EFI/BOOT/BOOTX64.EFI && cp /tmp/efi/shimx64.efi /stage/EFI/rimeinst/shimx64.efi",
              "echo fixture-squashfs > /stage/rimeinst/squashfs.img",
              "umount /stage",
              "efibootmgr -q --create --disk /dev/vdd --part 4 --label 'Rime OS Setup' --loader '\\EFI\\rimeinst\\shimx64.efi'",
          )
          bn = installer.succeed("efibootmgr | sed -n 's/^Boot\\([0-9A-F]\\{4\\}\\)\\*\\{0,1\\} Rime OS Setup.*/\\1/p'").strip()
          assert len(bn) == 4, bn
          installer.succeed(
              "mount /dev/vdd4 /stage",
              f"printf 'bootnum={bn}\\n' > /stage/rimeinst/handoff.cfg",
              "umount /stage",
          )
          win = installer.succeed("sha256sum /dev/vdd1 /dev/vdd2 /dev/vdd3 | cut -d' ' -f1")

      with subtest("refused by name, nothing written: partition mode onto Windows' own ESP"):
          answers("/dev/vdd", mode="partition", target="/dev/vdd5", esp="/dev/vdd1")
          rc, out = run()
          print(out)
          assert rc != 0 and "/dev/vdd1 is Windows' EFI System Partition" in out and "Nothing has been erased" in out, out
          installer.succeed("t=$(blkid -p -s TYPE -o value /dev/vdd5 || true); test -z \"$t\"")  # no filesystem (a partition always shows its GPT entry)

      # The live environment the Windows app staged boots from Rime's ESP and keeps it mounted read-only there.
      installer.succeed("mkdir -p /run/initramfs/live && mount -o ro /dev/vdd4 /run/initramfs/live")

      with subtest("refused by name, nothing written: another disk already answers to RIME-ESP"):
          answers("/dev/vdd", mode="partition", target="/dev/vdd5", esp="/dev/vdd4")
          rc, out = run()
          print(out)
          assert rc != 0 and "/dev/vdb1 already carries the label \"RIME-ESP\"" in out and "Nothing has been erased" in out, out
          installer.succeed("t=$(blkid -p -s TYPE -o value /dev/vdd5 || true); test -z \"$t\"")  # no filesystem (a partition always shows its GPT entry)
          installer.succeed("wipefs -a /dev/vdb1 /dev/vdb2 /dev/vdb", "udevadm settle")

      with subtest("installs into the free partition, beside Windows, from the staged live medium"):
          answers("/dev/vdd", mode="partition", target="/dev/vdd5", esp="/dev/vdd4")
          rc, out = run()
          print(out)
          assert rc == 0 and "RIME-INSTALL-OK" in out and "beside Windows" in out, out
          print(installer.succeed("tail -n 30 /var/log/rime-install.log"))

      with subtest("partition mode: Windows untouched, Rime's ESP named and booting, the setup entry gone"):
          assert installer.succeed("sha256sum /dev/vdd1 /dev/vdd2 /dev/vdd3 | cut -d' ' -f1") == win
          installer.succeed(
              "test \"$(blkid -p -s LABEL -o value /dev/vdd4)\" = RIME-ESP",
              "test \"$(blkid -p -s LABEL -o value /dev/vdd5)\" = rime-root",
              "findmnt -no OPTIONS /run/initramfs/live | grep -E '(^|,)ro(,|$)'",
              "umount /run/initramfs/live && mount -o ro /dev/vdd4 /esp",
              "ls /esp/loader/entries/*.conf",
              "cmp /esp/EFI/fedora/shimx64.efi /tmp/efi/shimx64.efi",
              "grep -F 'chainloader /EFI/Microsoft/Boot/bootmgfw.efi' /esp/grub2/custom.cfg",
              "grep -F \"search --no-floppy --fs-uuid --set=root $(blkid -s UUID -o value /dev/vdd1)\" /esp/grub2/custom.cfg",
              # The staged installer stays until the installed system's first boot (it ran from it).
              "test -f /esp/rimeinst/handoff.cfg",
              "umount /esp",
              f"grep -F 'rm -rf /boot/rimeinst /boot/EFI/rimeinst' {SYSTEM}/etc/systemd/system/rime-staged-cleanup.service",
          )
          nv = installer.succeed("efibootmgr -v")
          print(nv)
          assert "Rime OS Setup" not in nv, nv
          installer.succeed("efibootmgr -v | grep -F 'Rime OS' | grep -i 'shimx64.efi' | grep -iF 'HD(4,GPT'")

      # ── an offline install the Windows app staged: the cache is raw at the end of the root partition ───────────
      size = int(installer.succeed("blockdev --getsize64 /dev/vdd5"))
      clen = int(installer.succeed("stat -c %s /tmp/live/nix-cache.img"))
      MiB = 1048576
      off = (size // MiB - 1 - (clen + MiB - 1) // MiB) * MiB
      root_id = installer.succeed("blkid -s PARTUUID -o value /dev/vdd5").strip()
      STAGED = "RIME_NIXOS_STAMPS=/tmp/s-off RIME_LIVE_MEDIUM=/tmp/staged"

      def staged(offset=off, length=clen, guid=root_id):
          installer.succeed(
              "mkdir -p /tmp/staged/rimeinst",
              f"printf 'version=1\nroot_partuuid={guid}\ncache_offset={offset}\ncache_bytes={length}\n' > /tmp/staged/rimeinst/handoff.cfg")

      def put_cache():
          installer.succeed(
              "wipefs -a /dev/vdd5",
              f"dd if=/tmp/live/nix-cache.img of=/dev/vdd5 bs=1M seek={off // MiB} conv=notrunc,fsync status=none")

      def windows_same():
          assert installer.succeed("sha256sum /dev/vdd1 /dev/vdd2 /dev/vdd3 | cut -d' ' -f1") == win

      with subtest("staged by Windows: a hand-off that points elsewhere, and a damaged copy, are refused by name"):
          put_cache()
          answers("/dev/vdd", mode="partition", target="/dev/vdd5", esp="/dev/vdd4")
          for kw, want in ((dict(offset=off + 4096), "places it outside"), (dict(offset=size - MiB), "places it outside"),
                           (dict(offset=9007199254740992), "places it outside"), (dict(length=clen - 4096), "bytes instead of"),
                           (dict(offset=off - MiB), "it is damaged"), (dict(offset=0), "nix-cache.img is missing"),
                           (dict(offset=1024 * MiB), "leaves only 1 GB"),
                           (dict(guid="00000000-0000-4000-8000-000000000000"), "is gone")):
              staged(**kw)
              rc, out = run(STAGED)
              print(out)
              assert rc != 0 and want in out and "Nothing has been erased" in out, (kw, out)
          staged()
          installer.succeed(f"printf x | dd of=/dev/vdd5 bs=1 seek={off + clen // 2} conv=notrunc status=none")
          rc, out = run(STAGED)
          assert rc != 0 and "it is damaged" in out and "Nothing has been erased" in out, out
          installer.succeed("t=$(blkid -p -s TYPE -o value /dev/vdd5 || true); test -z \"$t\"")

      with subtest("staged by Windows: the whole disk is refused while it holds the installer's own copy"):
          put_cache()
          answers("/dev/vdd")
          rc, out = run(STAGED)
          print(out)
          assert rc != 0 and "/dev/vdd holds the copy of Rime OS this installer installs from. Nothing has been erased" in out, out

      with subtest("staged by Windows: the installer fails after the erase: the computer still starts Windows, and it says so"):
          order = installer.succeed("efibootmgr | grep BootOrder")
          answers("/dev/vdd", mode="partition", target="/dev/vdd5", esp="/dev/vdd4")
          installer.succeed("rm -rf /tmp/failbin; mkdir /tmp/failbin; printf '#!/bin/sh\\nexit 1\\n' > /tmp/failbin/chattr; chmod +x /tmp/failbin/chattr")
          rc, out = run(f"PATH=/tmp/failbin:$PATH {STAGED}")
          print(out)
          assert rc != 0 and "NOT completely installed" in out and "still starts Windows" in out and "Nothing was written" not in out, out
          assert installer.succeed("efibootmgr | grep BootOrder") == order
          assert installer.succeed("sha256sum /dev/vdd1 /dev/vdd2 /dev/vdd3 | cut -d' ' -f1") == win

      with subtest("staged by Windows: installs from the partition it installs into, then takes the space back"):
          answers("/dev/vdd", mode="partition", target="/dev/vdd5", esp="/dev/vdd4")
          rc, out = run(STAGED)
          print(out)
          assert rc == 0 and "RIME-INSTALL-OK" in out, out
          ilog = installer.succeed("cat /var/log/rime-install.log")
          assert "the root filesystem now fills /dev/vdd5" in ilog, ilog[-3000:]
          dev = int(installer.succeed("mount -o subvolid=5,ro /dev/vdd5 /mnt; btrfs filesystem usage -b /mnt | sed -n 's/^ *Device size:[^0-9]*//p'; umount /mnt"))
          assert size - dev < 65536, (size, dev)
          # Nothing is left for the installed system to do.
          installer.succeed("mount -o ro,subvol=@nixos /dev/vdd5 /mnt; test ! -e /mnt/var/lib/rime/install/grow-root; rc=$?; umount /mnt; exit $rc")
          assert installer.succeed("sha256sum /dev/vdd1 /dev/vdd2 /dev/vdd3 | cut -d' ' -f1") == win
          installer.succeed(
              "btrfs check --readonly /dev/vdd5",
              # One signature on the partition, btrfs', and none where the copy began.
              "test \"$(wipefs -n -p /dev/vdd5 | grep -vc '^#')\" -ge 1 && ! wipefs -n /dev/vdd5 | grep -i squashfs",
              f"test \"$(dd if=/dev/vdd5 bs=1M skip={off // MiB} count=1 status=none | head -c 4)\" != hsqs",
              f"! blkid -p -O {off} /dev/vdd5 | grep squashfs",
          )

      with subtest("staged by Windows, as on a real computer: started from Rime's own EFI partition, the copy at the end of the target"):
          put_cache()
          installer.succeed(
              "test ! -e /run/initramfs/live/nix-cache.img && ! mountpoint -q /run/initramfs/live",
              "efibootmgr -q --create --disk /dev/vdd --part 4 --label 'Rime OS Setup' --loader '\\EFI\\rimeinst\\shimx64.efi'",
              "bn=$(efibootmgr | sed -n 's/^Boot\\([0-9A-F]\\{4\\}\\)\\*\\{0,1\\} Rime OS Setup.*/\\1/p'); test ''${#bn} = 4 && mount /dev/vdd4 /stage && mkdir -p /stage/rimeinst "
              f"&& printf \"bootnum=$bn\\nversion=1\\nroot_partuuid={root_id}\\ncache_offset={off}\\ncache_bytes={clen}\\n\" > /stage/rimeinst/handoff.cfg && umount /stage",
              "mount -o ro /dev/vdd4 /run/initramfs/live",
          )
          answers("/dev/vdd", mode="partition", target="/dev/vdd5", esp="/dev/vdd4")
          rc, out = run("RIME_NIXOS_STAMPS=/tmp/s-off")
          print(out)
          assert rc == 0 and "RIME-INSTALL-OK" in out and "beside Windows" in out, out
          ilog = installer.succeed("cat /var/log/rime-install.log")
          assert f"nixos: cache: {clen} bytes at {off} of /dev/vdd5 (staged by the Windows app)" in ilog, ilog[-3000:]
          assert "the root filesystem now fills /dev/vdd5" in ilog, ilog[-3000:]
          windows_same()
          installer.succeed(
              "findmnt -no OPTIONS /run/initramfs/live | grep -E '(^|,)ro(,|$)'",
              "umount /run/initramfs/live",
              "test \"$(blkid -p -s LABEL -o value /dev/vdd4)\" = RIME-ESP",
              "mount -o ro /dev/vdd4 /esp && cmp /esp/EFI/fedora/shimx64.efi /tmp/efi/shimx64.efi && ls /esp/loader/entries/*.conf; rc=$?; umount /esp; exit $rc",
              "mount -o ro,subvol=@nixos /dev/vdd5 /mnt; test -e /mnt/etc/NIXOS; rc=$?; umount /mnt; exit $rc",
          )
          nv = installer.succeed("efibootmgr -v")
          assert "Rime OS Setup" not in nv and any("shimx64.efi" in l.lower() and "HD(4,GPT" in l for l in nv.splitlines()), nv

      # The power goes at a chosen command of a staged install: the machine is killed there, nothing is flushed. Each
      # case first proves, on the running machine, that the install is at the point its name says, so that a cut that
      # came too early or too late fails the case and does not pass for a test of something else.
      # `at`: the command and a word of its arguments; `do`: before it runs, in the middle of it, or after it ended.
      def hold(at, word, do):
          put_cache()
          answers("/dev/vdd", mode="partition", target="/dev/vdd5", esp="/dev/vdd4")
          # By its name in the profile: dd is one of coreutils' many names for one program.
          real = f"/run/current-system/sw/bin/{at}"
          body = {
              "before": "touch /tmp/cut.hit; sleep 9999",
              "during": f'touch /tmp/cut.hit; until test -e /tmp/cut.go; do sleep 0.1; done; {real} "$@"; rc=$?; touch /tmp/cut.end; exit $rc',
              "after": f'{real} "$@" && touch /tmp/cut.hit; sleep 9999',
          }[do]
          installer.succeed(
              "rm -rf /tmp/cutbin /tmp/cut.* && mkdir -p /tmp/cutbin",
              f"printf '%s\n' '#!/bin/sh' 'case \"$*\" in *\"{word}\"*) {body};; esac' "
              f"'exec {real} \"$@\"' > /tmp/cutbin/{at} && chmod +x /tmp/cutbin/{at} && sync",
          )
          installer.execute(f"PATH=/tmp/cutbin:$PATH; {{ {ENV} {STAGED} rime-install --headless /tmp/answers || true; touch /tmp/cut.over; }} >/tmp/cut.log 2>&1 &")
          installer.wait_until_succeeds("test -e /tmp/cut.hit || test -e /tmp/cut.over", timeout=900)
          rc, out = installer.execute("test -e /tmp/cut.hit || { cat /tmp/cut.log; exit 1; }")
          assert rc == 0, f"the install ended and never came to `{at} {word}`: {out}"
          if at == "nix":
              middle_of_copy()
          elif do == "during":
              middle_of_resize()
          else:
              # What the disk itself says: is the copy's squashfs still there, and how large is the filesystem?
              copy = installer.succeed(f"dd if=/dev/vdd5 bs=4096 skip={off // 4096} count=1 iflag=direct status=none | head -c 4 | od -An -c | tr -d ' \n'") == "hsqs"
              grown = at != "dd" and int(installer.succeed("btrfs filesystem usage -b /run/rime-installer/nixos/grow | sed -n 's/^ *Device size:[^0-9]*//p'")) > off
              want = {"dd before": (True, False), "btrfs before": (False, False), "btrfs after": (False, True)}[f"{at} {do}"]
              assert (copy, grown) == want, f"not {do} `{at} {word}`: the copy is there {copy}, the filesystem has grown {grown}, expected {want}"

      def cut(at, word, do):
          hold(at, word, do)
          installer.crash()
          installer.start()
          installer.wait_for_unit("multi-user.target")

      # Held in the middle, however fast this machine is: the copy is stopped once a quarter of the release's paths is
      # there, and the power goes when some of that has reached the disk.
      def middle_of_copy():
          installer.succeed("touch /tmp/cut.go")
          rc, out = installer.execute(f"""{PY} - 2>&1 <<'WATCH'
      import glob, os, subprocess, sys, time
      paths = {{l for f in glob.glob("/run/rime-installer/nixos/release/*.paths") for l in open(f).read().split()}}
      def have():
          try:
              return sum(p[0] != "." and not p.endswith(".lock") for p in os.listdir("/run/rime-target/nix/store"))
          except FileNotFoundError:
              return 0
      def written():
          return next(int(l.split()[9]) // 2048 for l in open("/proc/diskstats") if l.split()[2] == "vdd5")
      def until(ok, seconds, what):
          end = time.monotonic() + seconds
          while not ok():
              if os.path.exists("/tmp/cut.over"): sys.exit("the install ended first: " + open("/tmp/cut.log").read()[-2000:])
              if time.monotonic() > end: sys.exit(f"not in {{seconds}} s: {{what}} ({{have()}} of {{len(paths)}} paths, {{written()}} MiB)")
              time.sleep(0.02)
      base, quarter = written(), max(2, len(paths) // 4)
      until(lambda: have() >= quarter, 900, "a quarter of the paths copied")
      subprocess.run(["pkill", "-STOP", "-x", "nix"], check=True)
      time.sleep(0.5)
      n = have()
      if n >= len(paths): sys.exit(f"the copy was already finished: {{n}} of {{len(paths)}} paths")
      until(lambda: written() - base >= 8, 180, "8 MiB of the copy on the disk")
      if have() != n: sys.exit("the copy went on after it was stopped")
      print(f"cut in the middle of the copy: {{n}} of {{len(paths)}} paths, {{written() - base}} MiB on the disk")
      WATCH
      """, timeout=1200)
          print(out)
          assert rc == 0, f"not in the middle of the copy: {out}"

      # The resize is over in a blink, so the disk is slowed to one write a second first. Its writes have begun and the
      # command has not come back: that is the middle.
      def middle_of_resize():
          disk = re.search(r"(\w+) \(#block\d+\): \S*empty2\.qcow2", installer.send_monitor_command("info block"))
          assert disk, "no disk of the machine has the file empty2.qcow2"
          writes = "awk '$3 == \"vdd5\" { print $8 }' /proc/diskstats"
          installer.succeed("btrfs filesystem sync /run/rime-installer/nixos/grow", "udevadm settle")
          said = installer.send_monitor_command(f"block_set_io_throttle {disk[1]} 0 0 0 0 0 1")
          assert "rror" not in said, said
          rc, out = installer.execute(
              f"base=$({writes}); touch /tmp/cut.go; for i in $(seq 1200); do "
              "test ! -e /tmp/cut.end || { echo 'the resize was over before the cut'; exit 1; }; "
              f"now=$({writes}); if test $now -gt $base && pgrep -x btrfs >/dev/null; then echo \"cut in the middle of the resize, after $((now - base)) writes\"; test ! -e /tmp/cut.end; exit; fi; "
              "sleep 0.1; done; echo 'the resize wrote nothing in 2 minutes'; exit 1", timeout=300)
          print(out)
          assert rc == 0, f"not in the middle of the resize: {out}"

      # A window that comes back during an install asks for its checks of the copy and of a passphrase. The first waits
      # for the install and is stopped here; neither may touch what the install has mounted, and it has to finish.
      with subtest("staged by Windows: the window's checks run in the middle of the copy, and the install still finishes"):
          hold("nix", " copy ", "during")
          held = "findmnt -rno TARGET,SOURCE,OPTIONS | grep -E '^/run/(rime-target|rime-installer/nixos)' | sort"
          mounts = installer.succeed(held)
          print(mounts)
          assert "/run/rime-target/nix" in mounts and "/run/rime-installer/nixos/cache" in mounts, mounts
          ilog = installer.succeed("cat /var/log/rime-install.log")
          installer.execute(f"rm -f /tmp/check.out; {{ rc=0; {ENV} {STAGED} rime-install --check-copy /dev/vdd5 || rc=$?; echo \"rc $rc\"; }} >/tmp/check.out 2>&1 &")
          installer.wait_until_succeeds("pgrep -xf 'flock -w 900 8'", timeout=120)
          installer.succeed("pkill -xf 'flock -w 900 8'")
          installer.wait_until_succeeds("grep -x 'rc [0-9]*' /tmp/check.out", timeout=120)
          out = installer.succeed("cat /tmp/check.out")
          print(out)
          assert "rc 1" in out and "still being checked by another program" in out and "RIME-COPY-OK" not in out, out
          rc, out = installer.execute(f"echo secret | {ENV} rime-install --check-passphrase us 2>&1")
          assert rc == 0 and "typeable: yes" in out, (rc, out)
          assert installer.succeed(held) == mounts, (mounts, installer.succeed(held))
          assert installer.succeed("cat /var/log/rime-install.log").startswith(ilog), "the install's log was changed"
          installer.succeed("test ! -e /tmp/cut.over && pkill -CONT -x nix")
          installer.wait_until_succeeds("test -e /tmp/cut.over", timeout=1200)
          out = installer.succeed("cat /tmp/cut.log")
          print(out)
          assert "RIME-INSTALL-OK" in out and "RIME-INSTALL-FAILED" not in out, out
          assert "the root filesystem now fills /dev/vdd5" in installer.succeed("cat /var/log/rime-install.log")
          windows_same()
          part = set(installer.succeed("mount -o ro,subvol=@nix /dev/vdd5 /mnt; ls /mnt/store; umount /mnt").split())
          whole = {p.removeprefix("/nix/store/") for p in installer.succeed(f"nix-store -qR {SYSTEM}").split()}
          assert whole <= part, whole - part

      with subtest("staged by Windows: the power goes during the copy, and starting setup again installs"):
          cut("nix", " copy ", "during")
          windows_same()
          # What is on the disk is a part of the system, and no more.
          part = int(installer.succeed("mount -o ro,subvol=@nix /dev/vdd5 /mnt; find /mnt -mindepth 2 -maxdepth 2 -path '/mnt/store/*' | wc -l; umount /mnt"))
          whole = int(installer.succeed(f"nix-store -qR {SYSTEM} | wc -l"))
          print(f"after the cut: {part} of {whole} paths on the disk")
          assert part < whole, (part, whole)
          # The installer's own copy was never written to, so the second run needs nothing from Windows.
          answers("/dev/vdd", mode="partition", target="/dev/vdd5", esp="/dev/vdd4")
          rc, out = run(STAGED)
          print(out)
          assert rc == 0 and "RIME-INSTALL-OK" in out, out

      for at, word, do in (("dd", "seek_bytes", "before"), ("btrfs", "filesystem resize", "before"),
                           ("btrfs", "filesystem resize", "during"), ("btrfs", "filesystem resize", "after")):
          with subtest(f"staged by Windows: the power goes {do} `{at} {word}`, and the installed system is whole"):
              cut(at, word, do)
              windows_same()
              installer.succeed(
                  "btrfs check --readonly /dev/vdd5",
                  f"mount -o subvol=@nix /dev/vdd5 /mnt && test -e /mnt/store/{SYSTEM.removeprefix('/nix/store/')}; rc=$?; umount /mnt; exit $rc",
                  "mount -o ro /dev/vdd4 /esp && ls /esp/loader/entries/*.conf; rc=$?; umount /esp; exit $rc",
                  # The installed system's rime-root-grow runs on its first start unless the resize was over
                  # (checks.root-grow is that unit on a running machine).
                  "mount -o ro,subvol=@nixos /dev/vdd5 /mnt; test -e /mnt/var/lib/rime/install/grow-root; rc=$?; umount /mnt; exit $rc",
                  "mount /dev/vdd5 /mnt && btrfs filesystem resize max /mnt && umount /mnt",
                  "btrfs check --readonly /dev/vdd5",
              )
              left = size - int(installer.succeed("mount -o ro /dev/vdd5 /mnt; btrfs filesystem usage -b /mnt | sed -n 's/^ *Device size:[^0-9]*//p'; umount /mnt"))
              assert left < 65536, left

      # The engine is killed, not asked to stop, so it cleans nothing up, and the copy it started goes on without it.
      # "Try again" begins with the check, which has to wait for that copy, clear the target and find its own copy whole.
      with subtest("staged by Windows: the installer is killed in the middle of the copy, and trying again works"):
          hold("nix", " copy ", "during")
          installer.succeed("pkill -KILL -f '[r]ime-install --headless'")
          installer.succeed("findmnt /run/rime-target/nix && mountpoint /run/rime-installer/nixos/cache")
          installer.execute(f"rm -f /tmp/check.out; {{ rc=0; {ENV} {STAGED} rime-install --check-copy /dev/vdd5 || rc=$?; echo \"rc $rc\"; }} >/tmp/check.out 2>&1 &")
          installer.wait_until_succeeds("pgrep -xf 'flock -w 900 8'", timeout=120)
          installer.succeed("pkill -CONT -x nix")
          installer.wait_until_succeeds("grep -x 'rc [0-9]*' /tmp/check.out", timeout=1200)
          out = installer.succeed("cat /tmp/check.out")
          print(out)
          assert "rc 0" in out and "RIME-COPY-OK" in out, out
          installer.fail("findmnt -rno TARGET | grep -E '^/run/(rime-target|rime-installer/nixos)'")
          rc, out = run(STAGED)
          print(out)
          assert rc == 0 and "RIME-INSTALL-OK" in out, out
          windows_same()
    '';
  };
}
