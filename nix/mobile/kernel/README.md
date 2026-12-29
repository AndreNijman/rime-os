# Rime Mobile's kernel (Pixel 7a, `lynx`)

One pinned OmaMobile commit (7.3-rc6), built with nixpkgs' `linuxManualConfig`, clang and lld. It produces the uncompressed
arm64 `Image`, the modules and the 7a's device tree. Builds 1, 4 and 6 have run Rime on a 7a (2026-12-28).
With build 6 Wi-Fi came up and scanned, next to Bluetooth; it has not joined a network there yet.

| File | What it is |
|---|---|
| `pin.nix` | the commit, its hash, OmaMobile's config fragment and Rime's build number |
| `series.nix` | Rime's patches (`patches/`) and config fragments, in order |
| `patches/tpu/`, `tpu.config` | the Tensor G2's TPU driver and its options (`../tpu/README.md`) |
| `patches/display/` | the 7a's panel driver, its 90 Hz mode and the GPU's node |
| `patches/wifi/` | the 7a's Wi-Fi chip on PCIe, held back until the AoC's firmware runs |
| `patches/video/` | the video decoder behind its SysMMUs, off until an overlay turns it on |
| `patches/camera/` | the 7a's three cameras, off until an overlay turns them on |
| `patches/sound/` | the speakers start muted, and a fix for the recording position |
| `patches/charging/` | the charger sends no false events and obeys a limit that the source advertised, reads nothing while the phone sleeps, and wakes it for a cable |
| `patches/resume/` | what a firmware sleep takes away from the storage, pins, GPU, display and Wi-Fi link, and how it comes back |
| `patches/power/` | `gs201-unused-blocks`, a module that turns off the camera and picture blocks nothing uses |
| `rime.config` | Rime's options: reproducible module signing, NixOS's needs, boot drivers built in |
| `patches/sleep/` | firmware sleep for the Tensor G2 |
| `gen-gs201-sleep.py` | writes the register tables in `patches/sleep/0003-gs201-sleep.patch` from Google's published sources; `--check` compares |
| `config.nix` | generates the .config: arm64 defconfig, OmaMobile's fragment, then `series.nix`'s |
| `config` | the generated .config, committed; the kernel is built from THIS file |
| `check-config.py` | refuses a requested option that did not take effect |
| `toolchain.nix` | clang and lld, and why not GCC |
| `default.nix` | the kernel |
| `gate.py`, `checks.nix` | the checks |

```
nix build path:.#rime-mobile-kernel            # Image, System.map, dtbs/exynos/google/gs201-lynx.dtb
nix build path:.#rime-mobile-kernel.modules    # lib/modules/<release>
nix build path:.#checks.x86_64-linux.mobile-kernel-gate
```

Those are cross builds from x86-64. `import ./nix/mobile/kernel { inherit pkgs; }` with a native aarch64 `pkgs` builds
the same source and config natively, as a different store path.

`uname -r` is `7.3.0-rc6-rime<build>-g<commit>`. Read it from `kernel.modDirVersion`.

## Changing it

- **Move the pin:** edit `rev` and both hashes in `pin.nix`, then regenerate the config.
- **Add a patch or an option:** add it to `series.nix`, raise `build` in `pin.nix`, then regenerate the config.
- **Regenerate:** `nix build path:.#rime-mobile-kernel-config`, copy the result over `config`, review the diff.
- **Check that it is reproducible:** `nix build path:.#rime-mobile-kernel`, then the same command with `--rebuild`,
  which fails if any output differs.

`mobile-kernel-config-fresh` fails while `config` is stale. CI runs it. CI does not run `mobile-kernel-gate`, because it
needs the built kernel (`nix/ci/checks-not-in-ci.txt`).

## What to know about this kernel

- **Suspend defaults to s2idle,** because the phone cannot wake from firmware sleep yet.
- **A panic restarts warm, everything else cold.** After a cold restart the ramoops region was empty on the 7a, so the log
  of the panic was gone. The bootloader writes its own log to the start of that region, so look for the panic in
  `console-ramoops-0`; there is no `dmesg-ramoops` file. After a hang the watchdog's reset left no log either.
- **Firmware sleep is built in and refused.** `gs201-sleep.deep_tries` counts the tries still allowed (0 by default, -1
  for no limit), and `mem_sleep` has to be `deep`. It has not been tried on a phone.
- **Sleep powers the GPU, the display and the Wi-Fi link down and sets them up again.** A light sleep turns the GPU's and
  display's domains off too. The Wi-Fi chip keeps its power and its firmware, because its boot ROM may stall on a second
  start. None of this has run on a phone.
- **`gs201-unused-blocks` loads by name only,** and turns the blocks off until the next restart. With the cameras' overlay
  it leaves CSIS and PDP on. It has not run on a phone.
- **The device tree carries symbols, and its bring-up nodes stay off** (Trusty, GSA, AoC, PCIe, torch, TPU,
  display). The boot image builder turns nodes on with overlays.
- **The GPU is on; the panel's nodes are off.** The display starts on simpledrm, on the framebuffer the bootloader
  leaves running. An overlay that enables `decon0` and `dsi0` hands it to the panel driver, which sends nothing to the
  panel until `gs_dsim_cmd.allow_tx=1`. Set that before `gs_decon` loads.
- **The panel starts at 60 Hz and can switch to 90 Hz.** The link timers were read on a 7a and worked out from Google's
  formula. With the screen off no frames are sent, and the panel shows black but stays awake. That saves about 0.09 W.
  `gs_decon.screen_off=2` puts the panel to sleep, which saves about 0.18 W more and woke 50 times out of 50 on a 7a. The
  panel then sleeps after 5 seconds (`gs_decon.panel_sleep_ms`), and the first key or touch starts its wake. That part
  has not run on a phone.
- **Wi-Fi needs the AoC first.** The WCN6855's boot ROM stalls unless the audio and sensor processor runs its firmware, so
  `pcie_gs201` defers until then. The nodes stay off: they go on with `../images/overlays/wifi.dtso`, together with the
  start service in `../wifi`. Nothing in the kernel holds Bluetooth back, but it is on the same chip, and side by
  side Wi-Fi stalled on one of two starts, so `../wifi` starts it second. With that, ten starts in a row were good.
- **The Wi-Fi chip can reach all of RAM.** `pcie_1_sysmmu` is off, as in the only setup that has connected on a 7a, and a
  restricted DMA pool is too small for ath11k's buffers. Close this before daily use.
- **Firmware sleep is refused while Wi-Fi's link is up,** because nothing trains the link again. s2idle with Wi-Fi up has
  not been tried.
- **The video decoder is off, and has not run on a 7a.** With `gs201-lynx-mfc.dtbo` the driver starts only if its SysMMUs
  translate. Its firmware is Google's and has to come from the owner's phone. Nothing has shown that the block has its
  clock and power at start: if it doesn't, the first register read hangs the phone.
- **The cameras are off, and have not run with this kernel.** Check that the PMU says CSIS and PDP have power before
  `gs201_csis` loads: a first register access without it hangs the phone. The sensor drivers need data files made from
  the owner's phone.
- **clang from nixpkgs, where OmaMobile's releases use Android's clang build.** GCC does not compile this tree.
- **No DWARF, BTF or function tracer.** Trace events are there (`/sys/kernel/tracing`). `CONFIG_BPF_LSM` needs BTF, so the
  `bpf` entry NixOS puts in `lsm=` has no effect here.
- **A picture that does not change is still sent at every refresh.** `gs_decon.idle_stop=1` stops that. It is off until
  it has run on a phone.
- **`/dev/mem` is unrestricted** (`STRICT_DEVMEM` is off), as in OmaMobile's bring-up config. Turn it on before daily
  use.
- **Module signatures are present and not enforced.** `modules.cer` holds the certificates; the boot image has to carry
  them before enforcement can be turned on.
