# Anti-cheat NixOS lab: the real game entry through shim and GRUB, Secure Boot on, swtpm

This lab boots the anti-cheat game entry (`nix/modules/anticheat.nix`, `docs/nixos/anticheat.md`) as a machine would. It starts a NixOS disk installed with `nixos-install` and Rime's boot hook, and goes through Fedora 45's Microsoft-signed shim and Fedora-signed GRUB (bootupd's static config, `blscfg`, `rime-nixos.cfg`). It runs OVMF with Secure Boot on and a swtpm TPM 2.0. The GRUB menu is never touched: only the default and the one-shot (`rime-anticheat boot-once`) choose what starts.

Nothing runs on the host:
- Nix runs in a rootful nix container on the rime-nix store.
- Keys, firmware, swtpm and QEMU run in `rime-ovmf-anticheat` (`../anticheat`).
- Every disk and varstore is a file under `$LAB`.
- The disk step runs under `tests/lab/nvram-guard`, with efivars masked in its container.

```
nix/probe/ovmf/anticheat-nixos/run.sh all     # prep, gens, disk, boots (about 6 min of boots)
VARIANTS=no-dbx nix/probe/ovmf/anticheat-nixos/run.sh boots
```

Prerequisites:
- `../anticheat/run.sh prep`, which builds the image and the THROWAWAY TEST db key in `/var/lab/rime-nix/scratch/anticheat/keys`.
- The OVMF probe's Fedora shim and GRUB in `/var/lab/rime-nix/artifacts/ovmf`.

Evidence goes to `/var/lab/rime-nix/artifacts/anticheat/nixos/<variant>/`:
- `bootN.serial.txt`
- `bootN.check.json` (the checker's JSON as root)
- `bootN.eventlog.bin` (the TCG2 log the kernel exposes)
- `results.tsv`

| file | what |
|---|---|
| `systems.nix` | One NixOS system with `nixosModules.default`, `rime.boot` (bls: the FAT ESP is `/boot`) and `rime.anticheat.enable` on (an opted-in machine). Its default entry runs nixpkgs' kernel with a detached signature by the TEST db key attached, the way `../boothook` links its TEST-MOK image. Its game entry runs Universal Blue's kernel unmodified, plus xone and xpadneo, as on a system with Rime's kernel. A stage-2 service prints `RIME-ACN` markers: the entry, uname, lockdown, `rime-anticheat check --json` run as root, and the event log. It then does what fw_cfg `opt/rime/action` says (`none`, `boot-once`, `boot-once-cancel`, `force-oneshot`, `force-oneshot-nofallback`, `stale-hook`) and powers off. The force and stale actions write `rime_oneshot` with `grub-editenv`, past `rime-anticheat`'s key gate. |
| `run.sh` | `prep`: the kernel signature, the varstores (TEST key in **db**, Universal Blue's certificate the **only MOK**: `docs/nixos/anticheat.md` "Keys"), Fedora's shim and GRUB. `gens`, `disk` (`../boothook/mkdisk.sh bls`), `boots`. |
| `boots.sh` | Four boots (`SEQ=oneshot`, `fallback`) or two (`nofallback`) of one qcow2 overlay, one varstore and one TPM state, carried over from boot to boot. |
| `verdict.py` | One PASS or FAIL per boot, from positive markers only. A timeout is a FAIL, except in `nofallback`, where the mutant is killed only when boot 2 does NOT reach stage 2. |

The four boots:
1. The default entry starts by default, and the checker is not ready. Then `rime-anticheat boot-once`.
2. With no key pressed, the next start is the game entry: its title, uname `7.3.8-ogc1.1.fc45.x86_64`, and `ready: true` with all 11 checks passing.
3. The one-shot is consumed, so the default entry starts again. Then `boot-once` followed by `cancel`.
4. The default entry starts.

## Result (2026-12-19, re-run on the opt-in branch's menu: shared ESP search, `set fallback=`, the checker's tightened lines; edk2-ovmf 20260812-9.fc45, qemu 11.1.2, swtpm 0.10.2, Fedora 45 shim and GRUB 2.12)

| varstore | boot1 | boot2 | boot3 | boot4 |
|---|---|---|---|---|
| `no-dbx`: Microsoft KEK + db, TEST in db, Universal Blue as MOK, dbx deleted | PASS | **PASS, ready: true, 11/11** | PASS | PASS |
| `full-dbx`: the same, with OVMF's 21,388-byte Microsoft dbx | PASS | FAIL: `measured-boot` only ("no initrd command in PCR 8") | PASS | PASS |
| `no-ub-mok` (`SEQ=fallback`): TEST in db, **no Universal Blue MOK**, dbx deleted | PASS | **PASS: fallback, unattended** | **PASS: stale one-shot cleared** | PASS |
| `no-ub-mok-nofallback` (`SEQ=nofallback`, the mutant) | PASS | **PASS: mutant killed**, stuck at the menu until killed at 300 s | | |

`tests/lab/nvram-guard` around the disk step: the host's boot entries and efivars digests before and after are identical.

## Fallback and the stale one-shot

`no-ub-mok`, Universal Blue's certificate not enrolled, so shim refuses the game kernel:

1. The default entry; the driver leaves `rime_oneshot=anticheat` pending with `grub-editenv` (what `boot-once` would
   refuse to write here: the state a key removed after `boot-once` leaves).
2. No key pressed. GRUB clears the variable, picks the game entry; shim: "bad shim signature"; GRUB: "you need to
   load the kernel first", "Press any key to continue...", and without a key "Falling back to `Rime (generation 1,
   …)'". The default entry comes up; the whole start took 30 s (an ordinary one 15-16 s). `rime_oneshot` is empty.
3. The variable is left pending again and `rime-boot install` runs under Secure Boot without the key: "generation 1:
   'anticheat' left out of the menu: Secure Boot is on and the certificate its kernel is signed with is in neither
   the MOK list nor db", then "cleared the pending one-shot start of 'anticheat'". The menu has no game entry.
4. The default entry; nothing pending.

`no-ub-mok-nofallback`: the same pending variable with the menu's `set fallback=` lines deleted. Boot 2 shows the
same refusal and "Press any key to continue...", then returns to the menu and stays there: no stage 2 within 300 s.

The game entry's checker output in `no-dbx`, boot 2:
- `secure-boot` enabled;
- `tpm` version 2;
- `kernel` is Universal Blue's signed image (sha256 `78c399674473467f...`);
- `modules`: 54 by 'Build time autogenerated kernel key' and 1 by 'ublue kernel' (`hid_xpadneo`, which the driver loads: a module only Universal Blue signed, accepted under `module.sig_enforce=1` through the MOK list; boot 2's verdict requires it);
- `sig-enforce` enforced;
- `mok`: fedoraca and ublue kernel;
- `measured-boot`: PCR 8 has 1 `kernel_cmdline:`, PCR 9 has 15 files;
- `iommu`: 1 unit, 4 groups, none identity;
- `lockdown [integrity]` from the command line;
- `kexec_load_disabled=1`;
- `bpf` in the LSM list.

## Found

- **The event log fills OVMF's 64 KiB TCG2 area before GRUB measures the game kernel's initrd** (with the full dbx).
  - First run (2026-12-19, menu before the shared ESP search): with the full dbx the log was 64,336 bytes and ended at
    the kernel file event in PCR 9; `kernel_cmdline:` was missing. Without dbx the whole log was 47,532 bytes, PCR 8
    16,565 bytes in 68 events.
  - This run: with the full dbx the log is 65,096 bytes; `kernel_cmdline:` is in it and matches `/proc/cmdline`, the
    `initrd` command and the initrd files are not. Without dbx: 45,925 bytes, PCR 8 15,175 bytes in 62 events.
  - The chain lab's one-entry `grub.cfg` (`../anticheat`) took 2,196 bytes in PCR 8 and fit at 51,727 bytes with the
    full dbx. On this firmware Rime's GRUB configuration (bootupd's static config, `blscfg`, `rime-nixos.cfg`) is
    still what pushes the measured-boot requirement over.
  - For comparison, one real laptop running Rime's default entry had a 61,643-byte log, `kernel_cmdline:` present, and
    57 `grub_cmd` events, read 2026-12-19. Whether its firmware's area would also hold the game entry's events is not
    measured.
- **The vendor kernel alone has no `modules.dep`** (evidence: `no-controllers/`).
  - With only Universal Blue's kernel in the game entry (no xone, xpadneo or NVIDIA), aggregateModules links the kernel package's own `lib/modules/<release>`. The RPM ships no `modules.dep`, `modules.alias` or the rest: depmod runs in its `%posttrans`.
  - So `modprobe` finds nothing, udev loads no module, and the checker reports "no modules loaded".
  - The shipped game entry is not affected, because Rime's kernel turns the controllers on and the extra packages make aggregateModules run depmod. Any configuration with neither controllers nor NVIDIA is affected.
  - Fixed after this run: the kernel package now runs `depmod` (`nix/pkgs/anticheat-kernel/default.nix`), which writes the index files and changes no `.ko` (`checks.anticheat-artifacts`). The `no-controllers` evidence predates the fix.
