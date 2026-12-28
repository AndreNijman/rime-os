# The phone edition (`nix/mobile`)

`nixosConfigurations.rime-mobile` is Rime for an aarch64 phone. It carries the parts of Rime that do not depend on
the machine: the base system, `rimed` and its daemons, the firewall and the rest of the security policy.

**What is off.** Rime's x86 kernel with its NVIDIA, MSI and controller modules, gaming, the anti-cheat entry and the
shim + GRUB boot chain. An assertion in `nix/mobile/default.nix` refuses a configuration that turns one on, and
`mobile-closure` reads the built closure for their packages. The desktop is off too; the phone gets its own shell.

**What it leaves open.** It names no kernel, module or firmware. The phone's boot image supplies them.

## The contract with a boot image

- The root filesystem is ext4 with the label `rime-root`.
- After mounting it, the boot image runs `/nix/var/nix/profiles/system/init`, the ordinary NixOS stage 2 script.
  `system.nixos-init` and the `/etc` overlay need NixOS's own initrd, so an assertion keeps both off.
- No bootloader is installed, and nothing outside the root filesystem is written.

## Updates

No aarch64 release is published. The timed update check is off. `rime update` refuses a manifest whose `system` is
not the one the client was compiled for (`rimed-core` `nixrel::HOST_SYSTEM`), so a phone cannot install a PC's
release, nor a PC a phone's.

## Checks

| Check | What it proves |
| --- | --- |
| `mobile-boot` | The system boots on an emulated Cortex-A76 (ARMv8.2, as the Tensor G2's cores are). `rimed` answers root and a user, the helper daemons, NetworkManager, sshd (keys only) and the firewall run, and no unit failed |
| `mobile-closure` | No PC-only package is in the closure. Seven altered lists must each be refused |
| `rimed-cargo-test` | `rimed`'s own tests, compiled for and run on ARM |

`.github/workflows/nix-mobile.yml` runs them on hosted ARM runners. By hand, on an ARM machine:

```
nix build path:.#checks.aarch64-linux.mobile-boot -L
```

From an x86 machine, with QEMU running natively and only the guest's packages built for ARM:

```
nix build path:.#legacyPackages.x86_64-linux.mobile-boot -L
```

That needs an aarch64 builder: a remote one, or `extra-platforms = aarch64-linux` with a binfmt handler for
`qemu-aarch64`. Under binfmt `rimed` compiles slowly; everything else comes from cache.nixos.org.

The VM boots nixpkgs' stock kernel, so these checks say nothing about a phone's hardware.
