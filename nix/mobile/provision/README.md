# rime-mobile-provision

Prepares a Pixel 7a (`lynx`) for Rime Mobile from the owner's computer. `backup` has run
on a real 7a from the RAM rescue (2026-12-28, about 45 seconds over USB). `flash` has not: the tests use made-up images,
a made-up partition tree and a stand-in `fastboot`. `firmware` has run on one real factory
image, CP4A.261205.008.B2 (2026-12-28).

```
nix run .#rime-mobile-provision -- firmware lynx-…-factory-1a2b3c4d.zip ~/rime-7a/firmware
nix run .#rime-mobile-provision -- backup root@ADDRESS ~/rime-7a/backup \
    [--identity KEY] [--known-hosts FILE]
nix run .#rime-mobile-provision -- verify ~/rime-7a/backup \
    [--phone root@ADDRESS [--identity KEY] [--known-hosts FILE]]
nix run .#rime-mobile-provision -- flash IMAGES --stock ~/rime-7a/firmware/stock.json --backup ~/rime-7a/backup \
    --serial SERIAL --slot-b-bootloader VERSION --backup-is-current [--keep-userdata] [--reinstall] [--write]
```

`firmware` and `backup` only create new directories. They refuse one that exists or is inside a git work tree.

## What may be written

`flash` is the only command that changes a phone, and `flasher.check_write` stands in front of every change. It lets
through `fastboot flash` for these six partitions and `fastboot --set-active=b`, and nothing else:

`boot_b`, `init_boot_b`, `vendor_boot_b`, `vendor_kernel_boot_b`, `dtbo_b`, `userdata`

There is no code for erasing, locking, unlocking, slot A, or the bootloader, radio and calibration partitions, and none
for flashing a factory image.

`flash` is a dry run unless `--write` is given, and `--write` asks for the phone's serial number first. Both run the same
checks, and refuse when an answer is missing:

- The image set has exactly the six images its manifest names, with matching checksums, for `lynx` and slot b. Each image
  is hashed again just before it is sent.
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
| `kernel/` | Firmware laid out like linux-firmware: always-on processor, haptics, Wi-Fi. Meant for `/var/lib/rime/firmware/kernel`, with `firmware_class.path` pointing there |
| `sensors/registry/` | The sensor registry the always-on processor's sensors need |
| `stock.json` | Build, bootloader and radio versions, and stock's rollback indexes, for `flash --stock` |
| `SHA256SUMS` | Every file above |

These files are Google's. They stay on the owner's computer and phone, and never enter the Nix store or a Rime cache.
The file list follows OmaMobile's extractor (MIT). Modem and GNSS programs, fingerprint, camera and TPU files are not
extracted yet, and nothing copies the result to the phone yet.

## Image set

One directory with exactly `manifest.json`, `boot.img`, `init_boot.img`, `vendor_boot.img`, `vendor_kernel_boot.img`,
`dtbo.img` and `rootfs.img` (raw ext4, label `rime-root`):

```json
{"format": "rime-mobile-images", "version": 1, "device": "lynx", "slot": "b",
 "rollback_index": 1783209600, "source_revision": "<40 hex>",
 "images": [{"partition": "boot_b", "file": "boot.img", "size": 67108864, "sha256": "<64 hex>"}]}
```

`images` has one entry for each of the six partitions, `userdata` being `rootfs.img`. `rollback_index` is the highest
in the set's AVB footers. Unknown keys, duplicate keys and extra files are refused.

## Tests

`nix build .#rime-mobile-provision` runs them; so does the flake check `mobile-provision`, in CI.
