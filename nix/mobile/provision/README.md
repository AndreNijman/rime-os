# rime-mobile-provision

Prepares a Pixel 7a (`lynx`) for Rime Mobile from the owner's computer. `backup` has run
on a real 7a from the RAM rescue (2026-12-28, about 45 seconds over USB). `flash` has not, by either route: the tests use made-up images,
a made-up partition tree and a stand-in `fastboot`. `firmware` has run on the real July,
November and December 2026 factory images (2026-12-28).

```
nix run .#rime-mobile-provision -- firmware lynx-…-factory-1a2b3c4d.zip ~/rime-7a/firmware
nix run .#rime-mobile-provision -- backup root@ADDRESS ~/rime-7a/backup \
    [--identity KEY] [--known-hosts FILE]
nix run .#rime-mobile-provision -- verify ~/rime-7a/backup \
    [--phone root@ADDRESS [--identity KEY] [--known-hosts FILE]]
nix run .#rime-mobile-provision -- flash IMAGES --stock ~/rime-7a/firmware/stock.json --backup ~/rime-7a/backup \
    --serial SERIAL --slot-b-bootloader VERSION --backup-is-current [--keep-userdata] [--reinstall] [--write]
nix run .#rime-mobile-provision -- flash IMAGES --stock ~/rime-7a/firmware/stock.json --backup ~/rime-7a/backup \
    --serial SERIAL --rescue root@ADDRESS [--identity KEY] [--known-hosts FILE] [--keep-userdata] [--write]
```

`firmware` and `backup` only create new directories. They refuse one that exists or is inside a git work tree.

## What may be written

`flash` is the only command that changes a phone. `flasher.check_partition` stands in front of every partition write, by
fastboot or over SSH, and lets through these six and nothing else. The only other change is `fastboot --set-active=b`.

`boot_b`, `init_boot_b`, `vendor_boot_b`, `vendor_kernel_boot_b`, `dtbo_b`, `userdata`

There is no code for erasing, locking, unlocking, slot A, or the bootloader, radio and calibration partitions, and none
for flashing a factory image.

`flash` is a dry run unless `--write` is given, and `--write` asks for the phone's serial number first. Both run the same
checks, and refuse when an answer is missing. With fastboot:

- The image set passes the image builder's own checker (see Image set). Each image is hashed again just before it is sent.
- No image's AVB rollback index is above stock's. A higher one could make the bootloader refuse stock Android for good.
  Stock's values come from `stock.json`, which counts only if the phone's bootloader version is that factory image's.
- The backup is of this phone, is complete, and matches its checksums. Fastboot can't show whether it is still current,
  so the owner says so with `--backup-is-current`: stock Android has not started since it was taken or last passed
  `verify --phone`.
- Exactly one phone is in fastboot mode. It has the given serial, is a `lynx`, is unlocked, and is not in fastbootd.
- Both slots have the same bootloader version. The phone reports only the current slot's, so the owner reads slot b's
  and gives it with `--slot-b-bootloader`.
- Slot b is not in use, unless `--reinstall` says that it holds Rime.
- Every image fits its partition. `boot` and `init_boot` fill theirs, because the bootloader wants their footer there.

A failed write stops the run before the slot switch. The tool never restarts the phone.

### From the rescue

A slot that is never marked successful gets a few starts, then the bootloader falls back to slot a, and a start of
stock Android makes the backup stale. `flash --rescue` avoids that: it writes from the RAM rescue (see Backup) over
SSH. The phone answers what fastboot leaves to the owner, so `--backup-is-current`, `--slot-b-bootloader` and
`--reinstall` are refused. The image set checks are the same, and:

- `/proc/bootconfig` says that the phone started from slot b, is unlocked, and has `stock.json`'s bootloader version.
- No image's rollback index is above the one in slot a's own images, read from the backup.
- Each of the six partitions is found once by its GPT name, writable and not in use. All others are read-only.
- The phone still matches the backup, as in `verify --phone`. If it doesn't, take a new backup from the same rescue.

`userdata` is written first, so until a boot image is replaced a restart still leads back to the rescue. The phone checks
the partition's name again before each 16 MiB piece. Each image is read back from storage and compared with its
checksum. If a run stops, leave the phone on and run it again: the rescue runs from memory.

The rescue can't give slot b new tries, because that writes `devinfo`. Fastboot can, so restart the phone into fastboot
mode and run the two commands that the tool ends with. From OmaMobile's rescue, load the modules `max77759`,
`nvmem-max77759` and `nvmem-reboot-mode`, copy in OmaMobile's `reboot-to` (the rescue has none), and run `reboot-to
bootloader`. That worked on a real 7a, tried once (2026-12-28). A plain `reboot bootloader` from the rescue has not been
shown to work.

## Backup

`backup` needs Linux running on the phone, reachable over SSH as root, with every partition except the six above set
read-only (`blockdev --setro`). Stock Android can't be used: it gives no root shell and keeps `efs` and `persist`
mounted for writing.

Take it from OmaMobile's RAM rescue: a local OmaMobile build with `INITRAMFS_ROOT_MODE=ram-rescue`, of which only slot
b's five boot images are flashed. It sets the protected partitions read-only and serves SSH from memory at
`root@172.16.42.1`. A full OmaMobile install is too late for the first backup, because it erases `userdata` and its
boot-success service writes `devinfo`. The rescue has only busybox's tools, so the suite also runs every backup test
with nothing else on the phone's side.

The rescue makes a new SSH host key at every boot. Give `--known-hosts` a file that doesn't exist yet each time it
boots: the first key is recorded there, and a different one is refused. Without the option, ssh's usual known hosts
apply. `--identity` picks the key the rescue was built to accept; ssh runs without prompts, so it must not need a
passphrase typed.

It copies every partition that has a GPT name except the six above and `super`, not just the known radio ones, because a
missed calibration partition can't be downloaded again. It refuses if any is writable, mounted or in use, or if one of
`efs`, `efs_backup`, `modem_userdata`, `persist`, `modem_a`, `modem_b`, `devinfo` is not found exactly once. Each copy
is compared with a second read on the phone, then read back from disk.

`verify --phone` compares the phone with the backup later. Only `devinfo` and `misc` may differ. Stock Android's modem
software rewrites `efs`, `persist` and `modem_userdata`, so take a new backup after any stock boot.
After one stock boot on a real 7a, `devinfo`, `dram_train_b`, `efs`, `efs_backup`, `metadata`, `modem_userdata` and
`persist` had changed. Whether Android or the slot b boots changed `dram_train_b` is not known, so it still counts as a
difference.

A backup holds the phone's IMEI. It is readable only by its owner, and must never be shared or committed.

## Firmware

`firmware` checks the zip against the checksum in Google's file name (or `--sha256`), and writes:

| Path | Content |
| --- | --- |
| `kernel/` | Firmware laid out like linux-firmware: always-on processor, haptics, Wi-Fi, TPU, camera settings. Meant for `/lib/firmware/updates` on the phone, which the kernel searches after Rime's own firmware |
| `sensors/registry/` | The sensor registry the always-on processor's sensors need |
| `tpu/` | The Android programs that drive the TPU, about 80 MB, laid out as the root they run in. Meant for `/var/lib/rime/tpu` |
| `modem/` | Google's two modem programs and the Android files they need, laid out as the root they run in. `rime-modem-setup programs` puts them in `/var/lib/rime/modem` on the phone |
| `stock.json` | Build, bootloader and radio versions, and stock's rollback indexes, for `flash --stock` |
| `SHA256SUMS` | Every file above |

These files are Google's. They stay on the owner's computer and phone, and never enter the Nix store or a Rime cache.
The file list follows OmaMobile's extractor (MIT). Modem and GNSS programs and fingerprint files are not
extracted yet, and nothing copies the result to the phone yet.
The file list follows OmaMobile's extractor (MIT). GNSS programs, fingerprint and camera files are not
extracted yet, and only the modem's files have a command that installs them on the phone.
The modem's files are taken only when its two programs are ones that Rime has checked, listed by hash in
`rime_provision/modem.py`.

The TPU's files are taken only when its firmware, runtime and compiler are a set that Rime has checked, listed by hash in
`rime_provision/tpu.py`. For any other build the command says that it left them out, and writes the rest. The libraries
come from the files' own link tables, and one that is missing stops the command. `tpu/` holds Google's files only: whatever
installs it adds the links that Android has in `/system/bin` and `/system/lib64` to its linker and C library.

The cameras' settings, `kernel/rime/camera/`, are made and not copied. Google's camera software builds the sensors' and
the receiver's register lists with its own code, so OmaMobile's extractor (MIT, pinned and patched in `default.nix`) runs that code in
an ARM emulator and writes the lists down. It knows five modes of the main sensor and two of
the other one, by their exact timing. If a build's camera
software gives anything else, the command says that it left the files out and why, and writes the rest. The files have
been made from the December 2026 image, without the main camera's 4:3 mode; no camera has used them yet.

## Image set

What `nix/mobile/images` builds: `manifest.json`, five boot images and the root image. [docs/mobile/images.md](../../../docs/mobile/images.md)
describes the format. Its checker, `rime_mobile_images.check_set`, decides whether a set is good, and `flash` runs that
same code before it talks to the phone. The allowlist, the rollback comparison and hashing each image again just before
it is sent are also here, so they hold even if the checker has a fault.

## Tests

`nix build .#rime-mobile-provision` runs them; so does the flake check `mobile-provision`, in CI.
