# Rime Mobile's image set (Pixel 7a, `lynx`)

`nix/mobile/images` turns a kernel, a device tree and a NixOS system into one directory with everything the phone
needs: slot B's five boot images, the root image and a manifest. The checker reads the finished images and refuses a
set that could harm the phone. Nothing here has run on a phone yet.

## What is in a set

| File | Partition | Holds |
| --- | --- | --- |
| `boot.img` | `boot_b` | the kernel (lz4 legacy), boot image v4 |
| `init_boot.img` | `init_boot_b` | an empty ramdisk, and the OS version and patch level |
| `vendor_boot.img` | `vendor_boot_b` | the kernel command line |
| `vendor_kernel_boot.img` | `vendor_kernel_boot_b` | the device tree and Rime's early-boot ramdisk |
| `dtbo.img` | `dtbo_b` | one empty overlay with the 7a's board id |
| `rootfs.img` | `userdata` | the root file system: ext4, 4096-byte blocks, label `rime-root` |
| `manifest.json` | none | each file's partition, size and SHA-256, the rollback index, the rime-os commit |

`nix/mobile/images/lynx.json` holds every number that belongs to the phone. Slot A is never named.

## Building and checking

```nix
let mobile = import ./nix/mobile/images { inherit pkgs; hostPkgs = armPkgs; };
in mobile.forSystem { nixosSystem = …; kernel = …; sourceRevision = self.rev; }
```

`packages.aarch64-linux.rime-mobile-images-lynx` is that call for Rime's phone system and phone kernel. It needs an ARM
machine. `nix-mobile.yml` builds it on main and when started by hand, and keeps it for 14 days as the artifact
`rime-mobile-images-lynx`, with `rootfs.img` compressed. The artifact is there before the emulated boot has passed, so
take one from a green run. Run `zstd -d --rm rootfs.img.zst` before checking or flashing.

`forSystem` gives the system that kernel's modules. `mkImageSet` takes a kernel image, a device tree and a root image
directly. An x86 machine builds a set without an ARM emulator, except for the NixOS system itself.

```
nix run path:.#rime-mobile-image-check -- DIR --stock-rollback-index boot=N --stock-rollback-index init_boot=N
```

`N` is the rollback index in the stock factory image's own `boot.img` and `init_boot.img`; an image not named counts
as 0. The builder runs the same check before it gives a set its name. It reads everything out of the images, not the
manifest, and refuses among others:

- a slot other than b, or a partition that is not in the table above;
- another phone's device tree, board id, ramdisk or partition sizes;
- a rollback index above stock's, which could make the bootloader refuse stock Android for good;
- a `boot` or `init_boot` without a valid AVB footer. This bootloader refuses those on slot B;
- a root image that is not a clean ext4 file system with the expected label, or whose blocks are smaller than the
  4096-byte sectors of the phone's storage.

## The early-boot ramdisk (`nix/mobile/stage1`)

It runs before anything can write to the phone:

1. It compares the board and the slot with what the image was built for.
2. It makes every disk and partition read-only except the six in the table, and removes the whole-disk device node.
   `efs`, `persist` and `modem_userdata` hold calibration that exists nowhere else.
3. It starts a USB network interface and a USB serial port.
4. It checks that `userdata` has Rime's label, repairs it if `e2fsck -p` can, and grows it to the partition once.
5. It reads the read-only flags back, then runs `/nix/var/nix/profiles/system/init`.

If any step fails it stays in rescue, with nothing mounted and a root shell on the USB serial port. The shell has no
password: whoever holds the cable of an unlocked phone in this state is root.

## The first install (`nix/mobile/first-start`)

A built set has no account, so nobody can log in to it. Before flashing, on the owner's own computer, with the set
unpacked and writable:

```
nix run path:.#rime-mobile-set-owner -- DIR NAME --ssh-key ~/.ssh/id_ed25519.pub
```

It asks for a PIN of 4 to 16 digits (or reads it from standard input), puts the name, the PIN's hash and the public
key into `rootfs.img`, writes the new checksum into `manifest.json` and runs the checker again. A set that has an owner
is private: do not share it. The first start makes the account (uid 1000, may use `sudo`) and removes those files.

Over the USB cable the phone is `172.16.42.1`. Give the computer another address in `172.16.42.0/24`, then
`ssh NAME@172.16.42.1`. ssh takes the key only. The USB serial port also has a login, which takes the PIN.

## Telling the bootloader that a start worked (`nix/mobile/slot-success`)

After `fastboot --set-active=b` the bootloader gives slot B three starts. Each start spends one, and with none left the
phone goes back to slot A. `rime-slot-success.service` runs once the system is up and sets slot B's "successful" bit in
the `devinfo` partition, which stops the count. A system that never gets that far still falls back.

**The write is off.** The service refuses every `devinfo` version until that version is in `CONFIRMED` in
`rime_slot_success.py`, so today it fails on the phone and says why. `fastboot --set-active=b` gives three more starts.
What is known, for a 7a with the December 2026 bootloader (`devinfo` version 3.19):

- Its slot bytes agreed with `fastboot getvar` before and after stock Android marked slot A on 2026-12-28: flags `00`
  became `0a`, and `successful` went from no to yes.
- Google's boot control service (`gs-common`, `bootctrl/aidl/BootControl.cpp`) marks a slot from version 3.3 on by
  setting that one bit in the first 128 bytes and writing them back. It updates no checksum.
- Between the same two readings `0x6d`, `0x6f`, `0x70`, `0x1020` and `0x1021` changed too. That service changes none of
  them. The bootloader ran several times in between, but what they mean is not known.

The first write on a phone is a test of its own, with fastboot within reach. It has not been done.

## Rescue images

`mkRescueSet { kernelImage, dtb, tools, sourceRevision }` builds the five boot images alone, for a test that needs a
kernel and nothing mounted. Their ramdisk always opens the USB root shell, even with Rime on userdata, and leaves every
partition read-only. `tools` are files for its `/tools`. A crash log that the last restart kept is in
`/sys/fs/pstore`. The manifest's format is `rime-mobile-rescue`, so the flasher and the checker refuse it as a system;
check it with `rime-mobile-image-check --kind rescue DIR`.

They are written to slot B like any others, so the slot's own five images have to be written back afterwards. There is
no root image and userdata is not part of it.

`reboot-to bootloader` in any rescue shell restarts into fastboot. The kernel must have the `nvmem-reboot-mode` driver
(kernels after `rime1`); with an older one hold Volume Down and Power. BusyBox's `reboot` can hang on the 7a.

## Updating a phone that runs Rime

`rime-mobile-update` (`nix/mobile/update`) changes a phone over ssh. userdata is not rewritten, so accounts, the PIN and
files stay, and so does firmware in `/lib/firmware/updates`.

`forUpdate { nixosSystem, kernel, sourceRevision, bases }` builds its three inputs: `system`, the new Rime without the
paths that `bases` hold already; `boot`, the boot images for its kernel; and `bootDisplay`, the same with the 7a's own
display driver instead of the bootloader's framebuffer.

```
rime-mobile-update phone@172.16.42.1 --system system --boot boot
rime-mobile-update phone@172.16.42.1 --boot bootDisplay
rime-mobile-update phone@172.16.42.1 --confirm
rime-mobile-update phone@172.16.42.1 --back
```

It checks everything before it writes. The system is added beside the running one, only the boot images that differ are
written, each is read back from the storage, and the system profile changes last. What it replaces is kept on the phone
in `/var/lib/rime-mobile-update`, so `--back` undoes the newest update, and again the one before it. A step that fails
undoes the whole update. Nothing changes until the phone restarts.

After that restart, `--confirm` says that the phone came up well. Unlocking its screen says the same. When neither comes
within 15 minutes of the start, `rime-update-unconfirmed.service` restarts the phone into fastboot, once, so a phone
without a picture or ssh can be put right over its cable. That needs a kernel with the `nvmem-reboot-mode` driver, and it does not help when the kernel hangs.

`rime-display.service` starts the display driver before the session. It leaves a marker while the driver loads, so a
driver that hangs the phone is skipped at the next start. `rime-gpu.service` gives the GPU 10 seconds; without it the
session draws in software.

Boot images for a kernel that the system was not made for still start it, and ssh over USB works because the kernel has
USB built in. Its modules do not load, so touch does not work. That is the way in when a new kernel is bad: write the
old boot images in fastboot, start, then use `--back`.

## What has been verified

- `checks.mobile-images`: a set from the real builder passes, and is refused after each of the changes above. Its
  structure equals that of OmaMobile's signed Pixel 7 Pro release 2026.11.24, apart from the board id and the number
  of device trees.
- `checks.mobile-stage1`: the ramdisk runs in an emulated arm64 machine with a disk laid out like the phone's. The disk
  is compared from outside afterwards. A wrong slot, a wrong board and an Android `userdata` each change nothing, and
  the rescue shell answers over an emulated USB cable.
- `checks.mobile-slot-success`, and the same tool in `checks.mobile-stage1`: as shipped it leaves `devinfo` unchanged.
  Told that 3.19 is confirmed, it changes one bit of a made-up partition and leaves it read-only again.
- `checks.aarch64-linux.mobile-image-boot`: the set for the phone, plus one reporting unit, starts Rime in the emulator
  with its own kernel, ramdisk and root image. `rimed` runs, no unit fails but the slot service, and only `userdata`
  changes.
- `checks.mobile-first-start`: the owner tool on a built set, then its files in an x86 virtual machine with an emulated
  USB cable: the account, ssh by key, the PIN on the serial port, a login
  on that port with no computer there, and a second start.
- By hand, 2026-12-28, not in CI: a set with an owner started in the emulator on a 1080x2400 framebuffer described in
  the device tree, as the phone's bootloader leaves one, with no GPU and no computer on the USB port. The account, the
  PIN and the phone shell's lock screen worked. The session's first three tries came before udev had set up the screen.
- By hand, 2026-12-28, not in CI: OmaMobile's four Pixel 7 Pro boot, init_boot, vendor_boot and vendor_kernel_boot
  images came back byte for byte from their own parts with this recipe's commands. A set with OmaMobile's published 7a
  kernel and a plain NixOS root image booted to the login prompt in the emulator, with the Nix database loaded and the
  protected partitions read-only.

## Limits

- The footers are signed with AOSP's public test key. An unlocked phone accepts any key. A locked one needs Rime's own,
  which does not exist yet.
- There is no way to pick an older system generation at boot.
- The AoC device tree overlay is not applied, so there is no audio.
- The first start grows the root file system, and that needs a full `e2fsck` first.
