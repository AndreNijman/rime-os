# The development kernel (`nix/dev/dev-kernel.sh`)

From an edit in a kernel C file to a booted VM, without a Nix build of the kernel. `dev-kernel` keeps a normal kernel
build tree, so make rebuilds only what an edit touches, and boots the result in QEMU with a small initramfs.

**What it is not.** Not a release gate, and never a kernel for a real machine: nothing is signed, installed, written to
the Nix store or sent to a cache. A change that works here still needs `checks.kernel-gate`, `checks.kernel-vm` and a
real build.

```
nix run .#dev-kernel -- setup          # source, patches, config; in a tree that exists, the config alone (after a bump: another --name)
$EDITOR "$(nix run .#dev-kernel -- path)/drivers/char/random.c"
nix run .#dev-kernel -- run            # build what changed, boot it
nix run .#dev-kernel -- run --test ./my-test.sh    # my-test.sh runs in the guest, under busybox sh
```

`boot` passes when the guest has loaded the modules for its devices, the test script exits 0 and the kernel log has no
warning or oops.

Its version ends in `-qemu-only`, in `uname -r` and in every module, and `build` and `boot` refuse a tree without that.
It is never a derivation, so it cannot get into a binary cache or a system profile by itself. The shipped kernels'
store paths do not depend on any of these files.

## What differs from the shipped kernel

The source, patches, compiler and config are those of `packages.rime-kernel`, except:

| Left out | Why | Effect |
|---|---|---|
| Debug information, and with it BTF | most of the compiler's output and a slow step in every link | no sched_ext and no BPF CO-RE; `setup --btf` keeps them |
| Module compression and signatures | a VM test does not need them | modules load unsigned |
| Modules a VM test does not need | about 6,400 modules become about 40 | `setup --keep drivers/hid` adds a directory |
| `bzImage` | QEMU starts `vmlinux` itself (`CONFIG_PVH`) | the EFI stub and the decompressor are not tested |

Mitigations, scheduler, LSMs and all other built-in options stay, except built-in options that belong to a module that
is left out. `dev-kernel diff` prints every difference.

## When it builds what

`dev-kernel-quick.py` compares the source files with the last finished build. If only `.c` files changed, and each is
the source of exactly one object in vmlinux or in a module, it runs the compile commands Kbuild saved and lets make do
the link alone. In every other case (a header, a new or deleted file, a `.c` file that another one includes, another
config) make does a complete build. `checks.dev-kernel` tests that choice, against a mutant.

State is in `~/.cache/rime-dev-kernel/NAME` (`RIME_DEVKERNEL_ROOT`); a tree takes 3 to 4 GB. `RIME_DEVKERNEL_MIN_AVAIL_MB`
sets the free memory it wants before it starts a VM.

A build uses every core by default. On a desktop in use, set `RIME_DEVKERNEL_JOBS`, for example to 8.
