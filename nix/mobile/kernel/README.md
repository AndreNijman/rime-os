# Rime Mobile's kernel (Pixel 7a, `lynx`)

One pinned OmaMobile commit (7.3-rc6), built with nixpkgs' `linuxManualConfig`, clang and lld. It produces the uncompressed
arm64 `Image`, the modules and the 7a's device tree. It has not run on a phone yet.

| File | What it is |
|---|---|
| `pin.nix` | the commit, its hash, OmaMobile's config fragment and Rime's build number |
| `series.nix` | Rime's patches (`patches/`) and config fragments, in order |
| `patches/tpu/`, `tpu.config` | the Tensor G2's TPU driver and its options (`../tpu/README.md`) |
| `rime.config` | Rime's options: reproducible module signing, NixOS's needs, boot drivers built in |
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

- **The device tree has two Rime changes:** suspend defaults to s2idle, because the phone cannot wake from firmware
  sleep yet, and the TPU is described. It carries symbols, and its bring-up nodes (Trusty, GSA, AoC, PCIe, torch, TPU)
  stay off. The boot image builder turns nodes on with overlays.
- **There is no driver for the 7a's panel at this commit.** The picture comes from simpledrm on the framebuffer the
  bootloader leaves running. `config.nix` lists the option as an expected drop and fails when it starts to exist.
- **clang from nixpkgs, where OmaMobile's releases use Android's clang build.** GCC does not compile this tree.
- **No DWARF, BTF or ftrace.** `CONFIG_BPF_LSM` needs ftrace's events, so the `bpf` entry NixOS puts in `lsm=` has no
  effect here.
- **`/dev/mem` is unrestricted** (`STRICT_DEVMEM` is off), as in OmaMobile's bring-up config. Turn it on before daily
  use.
- **Module signatures are present and not enforced.** `modules.cer` holds the certificates; the boot image has to carry
  them before enforcement can be turned on.
