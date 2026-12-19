# The first real machine: a hands-on automatic move

This is the owner's runbook for moving ONE real machine to Rime OS on NixOS through the real automatic path:
`sudo rime update`, the same code the fleet will run. Nothing in the repository turns the move on. The shipped gate
is `{"automatic": false, "payload": ""}`, and every step below that changes anything is the owner's own command.

It is written for the hardest case measured so far (2026-12-19): a development machine that boots a LOCAL image
with a kernel signed by a third party's key, under Secure Boot. A machine that already follows a published tag and
boots Rime's kernel skips steps 2 to 4.

## What has to be true first, in this order

0. **An off-disk backup exists, and you can boot something other than this disk.** The automatic move takes no
   backup of its own. Its restore point, `@pre-nixos`, is a snapshot on the same disk, so it does not survive the
   disk failing, and `rime migrate finish` deletes it. Before anything below:
   - copy home and anything else you cannot lose to another disk, and read a few files back from the copy;
   - export the keys that live only on this disk:

         sudo rime migrate key-export --to /run/media/<you>/<backup disk>/rime-keys

     It writes the LUKS2 header (read back with `luksDump`) and the Rime backup keys and recipients. It cannot
     export the LUKS recovery key, which the installer showed once and never stored, or a TPM enrolment, which is
     bound to this machine's TPM. Have the recovery key written down;
   - have a recovery USB stick (the Rime OS live ISO) that this machine boots, and try it once. With Secure Boot on
     it starts only if its loader's signer is trusted (step 2): booting it under Secure Boot on this machine was not
     tested.

1. **#226 is merged and a payload was released after it.** Until then the branch's bootc side refuses every
   published payload as `payload-without-move-units`: they predate the NixOS units the move needs. Find the
   release digest with:

       skopeo list-tags docker://ghcr.io/andrenijman/rime-os-nixos-payload
       skopeo inspect --raw docker://ghcr.io/andrenijman/rime-os-nixos-payload:<release> | sha256sum

2. **Secure Boot trusts the Rime key, or Secure Boot is off.** Read the state first:

       mokutil --sb-state
       mokutil --list-enrolled | grep Subject:
       mokutil --db | grep Subject:

   With Secure Boot on, shim starts a kernel only when its signer is in MokList or db. Rime's published bootc
   kernel and the NixOS kernel are both signed by the Rime key. If that key is in neither list, neither kernel
   starts: not the published image in step 4, and not NixOS. `rime migrate check` refuses such a machine as
   `secureboot-key-not-enrolled` before it writes anything. The owner chooses one of two fixes, and nothing in
   Rime scripts either:
   - **Enrol the key.**

         sudo mokutil --import /usr/share/rime-os/secureboot/rime-mok.der

     Choose a one-time password, restart, and in the blue MOK screen pick "Enroll MOK" and type that password.
     You lose nothing: the keys already enrolled stay, so the kernel the machine boots today still starts.
     Afterwards, `mokutil --list-enrolled` shows the Rime key.
   - **Or turn Secure Boot off in the firmware.** Any kernel then starts. You lose the firmware's check of the
     boot chain, and anything sealed to the TPM's PCR 7 (a LUKS TPM slot) stops opening on its own and asks for
     the passphrase.

3. **No filesystem of its own under the home directory, `/var/lib/flatpak`, `/var/lib/containers`, or the other
   carried paths.** The move reads those paths from the root btrfs only. `check` refuses a separate mount at,
   inside or over any of them as `separate-filesystem`, and `nofail` makes no difference. Find them with:

       findmnt -rno TARGET,SOURCE,FSTYPE | grep -E '^/var/home|^/home|^/var/lib/(flatpak|containers|libvirt)'
       grep -v '^#' /etc/fstab

   For each one, change its mount point in `/etc/fstab` to somewhere outside those paths (for example
   `/var/mnt/<name>`), `sudo umount` it, `sudo systemctl daemon-reload`, and `sudo mount <new point>`. If you
   want the old path back, put a symbolic link there. You lose nothing on the partition, which the move never
   touches. You do lose the mount after the move: NixOS mounts only what its own configuration declares, so
   declare each partition again there.

4. **The machine follows a published image that carries the bridge.** A machine on a local image
   (`bootc status` shows `transport: containers-storage`, or a `localhost/` name) never receives the gate, and
   `rime update` refuses it as `origin-not-published`. Switch it:

       sudo bootc status                      # note the booted image; it stays in the boot menu
       sudo bootc switch ghcr.io/andrenijman/rime-os:edge
       sudo systemctl reboot

   After the restart, check that the switch took and that the gate is still off:

       bootc status
       cat /proc/cmdline
       /usr/libexec/rime-nixos-move status

   `bootc status` must show `ghcr.io/andrenijman/rime-os:edge`, and the status command must say the move is off.

   **What you lose:** the local image's own kernel and anything else the local image added. The published image
   ships Rime's kernel, which needs step 2. The local deployment stays in GRUB's menu as the rollback, and a
   pinned one stays until it is unpinned, so the old kernel is one menu pick away.

   **Kernel arguments:** ostree carries the booted deployment's arguments to the new one. Check them in
   `/proc/cmdline` after the restart. This was not measured on a real machine.

   **System extensions:** this was not measured after a `bootc switch`. The images stay in
   `/var/lib/extensions`, but systemd-sysext merges only an image whose release file matches the new image's
   `os-release`. After the restart, run `systemd-sysext status` and check that each one is listed. If one is
   missing, it was built for the old image: rebuild it, or leave it out until after the move. The move does not
   carry system extensions either way (see the table at the end).

5. **Space, power, one ESP, and nothing busy.** `sudo rime migrate check --explain` lists every refusal, the space
   plan included. It only reads, and it is safe on a running machine.
   - The move needs mains power.
   - Exactly one ESP may carry the partition UUID the boot loader names. A cloned disk, or a second disk with a
     copy of this one's ESP, is refused as `esp-ambiguous`: the move could not tell which one it booted from. An
     ESP that also holds another operating system's loader is refused as `esp-shared`. List every ESP with

         lsblk -o NAME,PARTTYPE,PARTUUID,FSTYPE,SIZE,MOUNTPOINTS | grep -i c12a7328-f81f-11d2-ba4b-00a0c93ec93b

     Each one must show a different PARTUUID. A second ESP on another disk is fine as long as it does.
   - Stop and disable anything that writes to the disk on its own during the move: a self-hosted CI runner, a
     backup job, a long download. The snapshot is taken while the system runs, and the resync copies only home and
     the carried paths. For example:

         systemctl list-units --type=service --state=running | grep -iE 'runner|backup|sync'
         sudo systemctl disable --now <unit>

     Turn it back on only after the move is finished, or after the old system took it back.

6. **The per-machine gate names this machine, and only this one.** This is the one step that publishes anything,
   and only the owner does it.
   1. On the machine, read its id:

          /usr/libexec/rime-nixos-move machine-id

      The id is derived from `/etc/machine-id` with a fixed application id. It does not reveal the machine id.
   2. In a pull request, set `files/system/nixos-move/nixos-move.json` to:

          {"automatic": true, "payload": "ghcr.io/andrenijman/rime-os-nixos-payload@sha256:<digest from step 1>",
           "serial": 1, "machines": ["<id>"]}

      In the same pull request, change the two checks that hold the shipped gate to off, so that each asserts
      this exact gate instead:
      - `Containerfile.base`: the line `/usr/libexec/rime-nixos-move gate-is-off /usr/share/rime-os/nixos-move.json`;
      - `tests/test-rime-migrate.sh`: the "the gate ships OFF" check, and the line that looks for the one above.

      CI's usual signing and promotion publish it. Every successful build moves `edge`, `rime` and the legacy
      tags together, so every bootc machine receives this file, and every machine but the listed one reads it
      as off.
   3. Verify what was published, from the registry rather than from the workflow's exit status:

          skopeo inspect docker://ghcr.io/andrenijman/rime-os:edge | grep -E '"Digest"|revision'
          cosign verify ghcr.io/andrenijman/rime-os@<digest> \
            --certificate-identity-regexp '^https://github\.com/AndreNijman/rime-os/\.github/workflows/build-image\.yml@' \
            --certificate-oidc-issuer https://token.actions.githubusercontent.com
          podman run --rm ghcr.io/andrenijman/rime-os@<digest> cat /usr/share/rime-os/nixos-move.json

   4. **To turn it off again:** in a new pull request, edit the gate to

          {"automatic": false, "payload": "", "serial": 2}

      (one more than the serial of the gate that turned it on), and put the two checks from step 2 back to
      `gate-is-off` as they were. `gate-is-off` accepts an off gate with a serial, so this builds with nothing else
      changed.

      **Never `git revert` the commit that turned it on.** A revert ships the off gate with no serial, which reads
      as serial 0. Every machine reads that gate as off, but none raises its recorded serial past 1. A machine that
      then rolls back to the image with the on gate (serial 1) reads the move as on again. With serial 2, every
      machine that booted the off image records 2, and the serial-1 gate on the older image is older than that, so
      it reads as off.

## The trigger

1. On the machine, run:

       sudo rime update

   If the new image with the gate is not yet installed, this run installs it and says the move follows after a
   restart (`bootc-first`). Restart, then run `sudo rime update` again.
2. Before downloading, the second run prints every refusal by name. If it refuses, it names the fix, nothing is
   written, and the bootc update goes ahead.
3. Then it downloads the payload (about 4.4 GB; 568 s in the lab), checks its digest and signature, and installs
   NixOS beside the old system. It ends with `restart the computer to start Rime OS on NixOS`.

## What you will see

1. **GRUB's default is now Rime OS on NixOS.** The old system is still in the menu.
2. **Rime OS on NixOS starts and shows the greeter.** Log in with your old password. Your files are there. Before
   the greeter, a resync copies anything written on the old system after the snapshot.
3. **A login at the greeter blesses the start.** From then on, NixOS stays the default.
4. **If NixOS does not reach the blessing**, the old system starts on its own on the third start, with no key
   pressed. There it takes the move back. `rime update` then says why and does not retry the same payload.

## How to abort

- **During the start, before NixOS is in the menu:** `sudo systemctl stop rime-nixos-move-start.service`. The start
  rolls itself back. A power cut at that point is rolled back at the next start.
- **After "restart the computer", before NixOS is used:** pick the old system in GRUB's menu, then run
  `sudo rime migrate undo --yes`.
- **On NixOS:** run `sudo rime migrate back`. Without `--yes` it only says what it would do. The old system takes
  the move back at its next start.

## The point of no return

Everything before `sudo rime migrate finish` can be taken back: a start that stops rolls itself back, `undo` takes a
move back before NixOS is used, and `back` takes it back from NixOS. **`sudo rime migrate finish` is the point of no
return.** It deletes the old side (`@pre-nixos`, `ostree/` and the old home) and the old system's GRUB entries, and
after it the only way back is the off-disk backup from step 0. It runs only after NixOS has started well three
times; `sudo rime migrate finish --dry-run` lists what it would delete. Do not run it until NixOS has been used for a
while.

## How long the way back stays

The old system is a read-only snapshot, `@pre-nixos`, together with its home and its GRUB entries. It stays until the
owner runs `sudo rime migrate finish`. There is no timer. Once `finish` has run, the way back is gone. `bootc_until`
is not a deadline for the way back. It is the last day of bootc security releases for machines that did not move.

## What to send back if it fails

- `sudo rime migrate check --explain`
- `sudo cat /var/lib/rime/nixos-move/attempt.json /var/lib/rime/nixos-bridge/state.json`
- `sudo journalctl -b -u rime-nixos-move-start -u rime-migrate-recover` (on the old system)
- `sudo journalctl -b -u rime-migrate-resync -u rime-migrate-first-login -u rime-boot-good` (on NixOS, if it started)
- `bootc status`, `efibootmgr -v`, `mokutil --sb-state`, `cat /proc/cmdline`
- a photo of the screen if a start stopped before a login prompt

## What carries and what does not

| On the old system | After the move |
| --- | --- |
| home on the root btrfs | carried (`@home`), with a resync before the greeter |
| a partition mounted under home or a carried path | refused before any write (step 3); the partition itself is never touched |
| a partition mounted elsewhere (`/var/<name>`) | not refused, not carried, not mounted by NixOS until declared there |
| system units under `/etc/systemd/system` | not carried |
| system and user accounts, passwords | carried |
| SSH host keys, NetworkManager profiles, `/etc/machine-id` | carried (`nix/tests/hostlayer-common.nix`) |
| `/var/lib/flatpak`, `/var/lib/containers`, `/var/lib/libvirt` | carried (reflinked) |
| system extensions | not carried: NixOS has no sysext |
| the old system | kept as `@pre-nixos` and in the menu until `rime migrate finish` |

## Not tested

Everything above was tested in KVM guests only. These were not, and the first real machine is where they are first
seen:

- a real third-party-signed kernel under Secure Boot (the lab re-signs the published kernel with an ephemeral key);
- hybrid graphics (an integrated GPU together with a discrete NVIDIA one);
- real disks: the lab disks are image files, and its extra partitions stand in for real ones;
- NetworkManager profiles carried on real hardware (Wi-Fi with real credentials, VPNs);
- pinned deployments after the move, and `rime migrate finish` with a pinned deployment present;
- kernel arguments surviving `bootc switch` (step 4);
- system extensions after `bootc switch` (step 4);
- the whole sequence end to end on one machine: switch (step 4), enrol the key (step 2), then the move;
- booting the recovery USB under Secure Boot (step 0).
