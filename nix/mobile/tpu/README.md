# The Pixel 7a's TPU

The Tensor G2's AI core (Google's name for it is Janeiro). The kernel has its driver and it is switched off. Nothing here
has run on a 7a.

## The kernel driver

`nix/mobile/kernel/patches/tpu/` is the TPU series from OmaMobile's kernel pull request 349 at commit
`495cbd3ba6fcb259983e680a17d10cb772941203` (Robert Z, GPL-2.0), rebased without conflicts onto our pinned commit. The
patches keep their author and sign-off; the lines in their messages that name authoring tools are left out, and the
originals are at that commit. Patch 0022 is ours.

- `gs201.dtsi` describes the TPU with every node disabled, and `gs201-lynx.dts` does not enable any of them.
- `gs201-lynx-tpu.dtbo` turns on the TPU, its SysMMU, the SysMMU's group, its power domain, Trusty and the GSA. No boot
  image applies it.
- `mobile-kernel-gate` checks that the base device tree has all six off and that the overlay changes those six only.

Their author reports 1,000 power cycles and 1,063,774 inferences with no wrong answer on a Pixel 7 Pro.

## Are the 7a's own files usable?

Yes. Google ships the same TPU firmware, runtime and compiler on the 7a and the Pixel 7 Pro. Compared on 2026-12-28 from
Google's factory images:

| Build | 7a (`lynx`) | 7 Pro (`cheetah`) |
|---|---|---|
| `CP2A.260705.006` (July 2026) | compared | compared, supported by the runtime package |
| `CP4A.261105.040.A1` (November 2026) | compared | compared, supported by the runtime package |
| `CP4A.261205.008.B2` (December 2026) | compared | not compared |

The three files that matter have the same SHA-256 on both phones in each build, and the 7a's December files are its
November ones:

| File in `/vendor` | July | November and December |
|---|---|---|
| `firmware/google/edgetpu-janeiro.fw` | `52c1cccdf0e243d1` | `38cd904a1ee22e0b` |
| `lib64/libedgetpu_util.so` (runtime) | `90908694f78f8b87` | `1403649b848b6ac4` |
| `lib64/libedgetpu_tflite_compiler.so` | `a302ab50ea03acc3` | `3b12d70598cb4e1d` |

(First 16 digits.) The two compiler hashes are the ones the runtime package's compiler patch accepts, so its two patches
fit the 7a's own copies.

The rest of what the runtime loads is 93 to 97 files: the libraries those three need, `servicemanager` and its libraries,
the service manifests and Android's C library. Between the two phones, in both builds:

- `vendor/etc/vintf/manifest.xml` differs, in its Bluetooth and NFC entries only.
- The 7 Pro has two more manifests, for UWB and for Dolby codecs. The 7a has no UWB.
- `com.android.runtime.apex` differs as a file. The five files the runtime takes from it (`linker64`, `libc.so`, `libm.so`,
  `libdl.so`, `libdl_android.so`) are the same.
- Everything else is the same.

So the TPU's files can come from the 7a's own factory image. The runtime package names two accepted builds by the 7 Pro's
fingerprint and refuses any other phone; ours should accept files by hash instead, which also admits the December build.

## The hardware description

The TPU nodes in Google's device tree for the 7a (`B0_IPOP` in `vendor_kernel_boot`) match ours: registers, interrupts,
memory carve-outs, DMA window, frequency table and SysMMU settings.

- **Heat limit.** Google starts slowing the TPU at 90 °C on this chip package, against 95 and 100 °C on the other two. The
  series already uses 90 °C.
- **Firmware checks.** The phone's security chip (GSA) checks the TPU firmware. The 7a's GSA and Trusty images are the 7
  Pro's apart from 511 bytes in the first 4 KB of each, and this same firmware file is the one in the 7a's own image.
- **Battery limits.** Google's kernel caps the TPU when the battery sags, with the same settings on both phones. The
  series leaves that code out, so Linux does not set those limits here. Test the TPU on battery before leaving it on.

## Before the TPU is switched on

1. Keep `janeiro` from loading by itself. It has to load after Trusty and the GSA are ready, and loading it twice in one
   boot crashes the kernel.
2. Leave the TPU off on the next boot if a boot hangs while starting it.
3. Take the firmware and the runtime from the owner's factory image, with `rime-mobile-provision firmware`. They are
   Google's and stay out of the Nix store.
