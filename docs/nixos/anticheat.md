# The anti-cheat game kernel (NixOS, experimental)

**Available, experimental, opt-in.** Rime's releases build it (the catalogue offers the `anticheat` feature) and a
gaming machine gets it only with `sudo rime anticheat enable`. It is experimental: no game protected by Easy
Anti-Cheat has been seen running on it, and the checker's measured-boot line has passed only in an OVMF lab with the
firmware's dbx deleted ("What is not proven"). Switching it off for every machine is one reviewed line,
`offered = false` in `nix/catalogue/catalogue.nix` ("How the release builds it").

A second boot entry, "Rime (generation N, game kernel, anti-cheat, …)", that is built to meet what Easy Anti-Cheat
(EAC) Linux v2 requires. It is the same system as the default entry (same users, desktop, Steam, settings), started on
a different kernel with a different command line.

**Off unless the machine opts in** (`sudo rime anticheat enable`, "Opting in" below). A machine that does not opt in
downloads nothing of it, its boot menu has no game entry and no one-shot block, and its disk floors are unchanged.
On a machine that opts in, the default entry's kernel, initrd, modules and command line do not change; its GRUB menu
gains the game entry and the one-shot block ("The TPM event log"). Code: `nix/modules/anticheat.nix`,
`nix/pkgs/anticheat-kernel`, `nix/pkgs/rime-anticheat`, `nix/pkgs/rime-boot` (menu entry and one-shot start),
`rime anticheat` in `rimed/rime` (`src/nixos/anticheat.rs` for `enable` and `disable`).

`checks.boot-hook-unit` holds the "byte for byte" claim: on fixtures without a listed specialisation it compares the
SHA-256 of every menu and loader file this hook writes with the values main's hook wrote (`MainParityTest`; mutant
`block-without-entry` fails it).

Nobody has played an EAC-protected game on this entry yet. What is measured is listed in "What is proven" below.

## What EAC Linux v2 requires

Epic's announcement lists eight requirements. A separate boot entry is allowed: "You can maintain a separate boot
entry with the required kernel and command line, and select that entry when you want to play a protected game."

| # | Requirement (Epic's wording, shortened) | How this entry meets it |
|---|---|---|
| 1 | The kernel is signed with a well-known key; out-of-tree modules are "built by an organization and signed with a well-known key" | Universal Blue's signed kernel image, its signed in-tree modules, and the NVIDIA, xone and xpadneo modules Universal Blue built and signed for that kernel, all used unmodified. Universal Blue is on Epic's list. |
| 2 | TPM 2.0 enabled | Hardware; `rime anticheat check` reports it. |
| 3 | Secure Boot on, "only well-known keys are used to boot" | Microsoft UEFI CA → Fedora's shim → Fedora's GRUB → the kernel, verified by shim against the "ublue kernel" MOK. See "Keys" for the MOK list. |
| 4 | Measured boot: the boot manager's measurements "to be present" | Fedora's GRUB measures every command into PCR 8 (including `kernel_cmdline:`) and every file it loads into PCR 9. |
| 5 | IOMMU on, passthrough off (non-handheld) | `intel_iommu=on iommu.passthrough=0`. This kernel has `CONFIG_INTEL_IOMMU_DEFAULT_ON` unset, so Intel needs the parameter; AMD's driver is built in (`CONFIG_AMD_IOMMU=y`) and Linux enables it when the firmware reports one (not measured on AMD hardware). |
| 6 | Lockdown integrity "explicitly enabled at boot time" | `lockdown=integrity` |
| 7 | Kexec "explicitly disabled at boot time" | `sysctl.kernel.kexec_load_disabled=1` |
| 8 | The BPF LSM loaded and active | `bpf` is in Rime's `lsm=` list already (`security.lsm`), and in this kernel (`CONFIG_BPF_LSM=y`). |

The entry also sets `module.sig_enforce=1`, so a module without a valid signature is refused (lockdown integrity
already refuses unsigned modules; the parameter makes it explicit, as the bootc image this kernel came from does).

## Opting in

The entry is the catalogue feature `anticheat` (`nix/catalogue/catalogue.nix`), which `requires` Gaming. It is not a
`rime install` name: `sudo rime anticheat enable` selects it, after it has

0. refused when the running release's catalogue does not offer it ("this release does not publish the anti-cheat
   game entry");
1. refused unless Gaming is switched on for this machine;
2. refused when the filesystem holding `/nix` is below the floor of exactly the system the switches then select
   (`nix/release/floors.nix`, the same rule as `rime install steam`);
3. refused when the boot filesystem (`/boot`) has less free space than two game entries (this system's and the next
   update's: the hook lists the entry for the current and the running generation) above the hook's 32 MiB floor. One
   entry is the catalogue's `boot_bytes` (64 MiB; the built kernel + initrd measure 56,346,466 B), and
   `checks.boot-esp-budget` fails when the built entry is larger;
4. printed what enrolling Universal Blue's certificate trusts ("Keys").

Then it writes the switch file and installs the system with it from the release the machine already runs
(`update::install_running_release`, the path `rime install <desktop>` uses: the channel is not read, the manifest is
verified again, the previous generation stays in the menu). That system adds a kernel (the entry's), so it is
installed for the next start rather than switched to live (`checks.anticheat-update` measures this). Its menu is
written at once, so `rime anticheat status` and `boot-once` act on it straight away: `rime` runs the helper of the
system the next start boots (the system profile), and the running system's only when that one has none. Until the
next start the certificate is in that system (`/nix/var/nix/profiles/system/etc/rime/anticheat/`), and the import
command names it there. `sudo rime anticheat disable` removes the switch and
installs the system without it; the next menu has no game entry, and a pending one-shot start is cleared by the hook
("Choosing the entry"). It keeps a copy of the certificate in `/var/lib/rime/anticheat/` so a key enrolled from it can
still be removed with `mokutil --delete`. If installing fails after the switch was written or removed, `enable` and
`disable` say which state the switch is in and that `sudo rime update` finishes the job. Switching Gaming off (`sudo
rime remove steam` taking the last name out of its switch) switches the entry off too and says so: Gaming coming back
does not bring the entry back without `enable`, which prints the trust statement again
(`pkg::clear_dependents`). It keeps the certificate copy `disable` keeps. `rime anticheat status` says whether the entry is enabled, whether it can
start on this machine and what is missing, and how old the pinned kernel is.

### How the release builds it

`nix/release/variants.nix` builds every set of offered features in which each feature's `requires` are present: the
16 sets with Gaming gain an `anticheat` twin (`plain-anticheat-gaming`, …), 48 variants in all instead of 32 (not 64:
`anticheat` without Gaming is not built). `checks.release-plan` holds both sides, each written out in
`release-plan-check.py` rather than derived: as shipped the plan is main's 32 variants plus those 16 twins, and with
`offered = false` it is main's 32. The update client already picks the largest variant whose features are all
switched on, so nothing new fetches, verifies, roots or collects the entry: it is an ordinary system closure, signed
and served like every other, traceable to the same commit.

Release cost: each twin is a leg of its own, 48 legs. Measured on a `verify` run of the release workflow on the
branch that switched it on (2026-12-19, while the cap was 16 legs at once), against a `verify` run of main's 32: the
whole run took 150.8 minutes against 64.7, 2.3 times as long. The legs took 273 runner-minutes against 168 (+105; a
median leg of 5.4 minutes, the twins' 7.1) and the matrix ran 25 minutes against 21; most of the difference is
elsewhere: the shared base job took 61 minutes against 17.5, the assemble job 62 against 19 (its deltas 51 minutes
against 14: 1,274 new paths against the previous release, where main's run had 628). How much of that recurs at every
release is not measured: the branch also rebuilt rimed and the hook, and a main release ran on the same account at
the time. With 32 legs at once (`max-parallel: 32`) main's 32 build in one wave and the 48 in two, 32 and 16, so the
legs alone add at least one leg time, 5 to 9 minutes, to every release.

Packing several related variants into one leg (a twin in its gaming set's leg among them) is a general change to
the release pipeline, not to this feature, and follows separately; until then the plan is a plain 48 variants, one leg
each, at the cost above. The twins' closures share everything with their gaming sets except the entry (below), so the cache grows by the entry's paths once, plus each variant's small top-level paths.

The alternative weighed and not taken: one separately published, signed "game closure" per gaming variant, fetched
and rooted by the client next to the system. It adds no build legs, but it needs a second fetch, verify, root and
garbage-collection path in the update client, a manifest field, release tooling and a rime-boot change to find the
closure, which is the independent update mechanism this repository's rules forbid. The decision is the owner's to
revisit (PR "Owner decisions").

## The boot chain

```
UEFI firmware (Secure Boot on)
  └ EFI/fedora/shimx64.efi   Fedora's shim, signed by the Microsoft UEFI CA (firmware db)
    └ EFI/fedora/grubx64.efi Fedora's GRUB, signed by the Fedora Secure Boot CA (shim's built-in certificate);
                             measures into PCR 8 and 9
      └ rime/nixos/<hash>-… the game kernel as rime-boot copied it next to the default entry's
                             Universal Blue's kernel image, Authenticode-signed with "ublue kernel"; GRUB asks shim
                             to verify it, and shim finds the certificate in the MOK list
        └ modules            in-tree: "Build time autogenerated kernel key" (compiled into that image);
                             NVIDIA, xone, xpadneo: "ublue kernel" (the kernel trusts it through the machine keyring,
                             which shim fills from the MOK list)
```

This is the chain Rime on NixOS already uses (`nix/pkgs/rime-boot/README.md`); only the kernel and the key that
verifies it differ from the default entry, where the kernel is signed with Rime's own key.

Measured in `nix/probe/ovmf/anticheat` (OVMF with Secure Boot on and Microsoft's keys, swtpm, the real Fedora 45 shim
and GRUB, ephemeral TEST keys; 2026-12-18):

| case | kernel | firmware db | MOK list | result |
|---|---|---|---|---|
| ub-dbub | Universal Blue's image | Microsoft + TEST | Fedora CA, ublue kernel | boots; lockdown `[integrity]`, sig_enforce `Y`, kexec_load_disabled `1`, IOMMU on (`Default domain type: Translated`), LSMs `lockdown,capability,landlock,yama,bpf,ima,evm`, TPM 2.0 |
| test-dbub | the same image re-signed with the TEST key | Microsoft + TEST | Fedora CA, ublue kernel | boots: shim accepts a kernel signed by a key in db |
| test-ub | TEST-signed | Microsoft | Fedora CA, ublue kernel | refused by shim ("bad shim signature") |
| ub-db | Universal Blue's image | Microsoft + TEST | Fedora CA | refused by shim |
| ub-mokrime | Universal Blue's image | Microsoft | Fedora CA, ublue kernel, TEST | boots, but the MOK list then holds a key that is not well-known |

In ub-dbub's TPM event log the kernel's verification is recorded in PCR 7 as an `EV_EFI_VARIABLE_AUTHORITY` event
for `MokListRT`, and GRUB's `kernel_cmdline:` event in PCR 8 carries the full command line above.

## Keys

Epic: "If you boot via shim and want to use custom keys for other boot options, enroll them in the Secure Boot
signature database (db) instead of enrolling them as Machine Owner Keys (MOKs). Because all enrolled MOKs are
typically trusted for kernel module signature verification regardless of whether they were used in the boot chain
or not, EAC Linux v2 requires that they are all well-known."

**What enrolling Universal Blue's certificate trusts.** Enrolling it as a Machine Owner Key makes everything Universal
Blue signs with that key trusted under Secure Boot on this machine, not only this game kernel: any kernel image they
have signed, including old ones with known vulnerabilities, will boot through shim, and any module they have signed
will load into Rime's own kernel in the default entry too: Rime's kernel is built with
`CONFIG_INTEGRITY_MACHINE_KEYRING=y` and `CONFIG_SECONDARY_TRUSTED_KEYRING=y` (`nix/pkgs/kernel/config`), so the
MOKs shim hands on are trusted for module signatures when shim also sets `MokListTrustedRT`, which it did in the OVMF
lab (a "ublue kernel" module loaded under `module.sig_enforce=1` there, in the game kernel built the same way). Rime cannot revoke it. Only the person at the machine can remove it:
`sudo mokutil --delete /etc/rime/anticheat/ub-kernel-signing.der` (before the first start after `enable`, the same
file in the system profile; after `disable`, the copy in `/var/lib/rime/anticheat/`), confirmed in MokManager at the next start. `rime anticheat enable`, `rime anticheat
status` and the refusal of `boot-once` print this before they show the import command.

A Rime machine today has Rime's own kernel key enrolled as a MOK (that is how the default entry's kernel boots under
Secure Boot), and not Universal Blue's. So, with Secure Boot on:

- **As a machine is set up today, the game entry does not start**, and the menu does not list it: rime-boot writes the
  entry only when Secure Boot is off or one of the certificates the entry names (`<specialisation>/rime-boot-entry-keys`)
  is in the MOK list or db. `rime anticheat status` says what is missing, and `boot-once` refuses, writing nothing.
  A one-shot that is pending anyway (the key removed after `boot-once`, Secure Boot turned on in between) meets
  shim's refusal (case ub-db above); the menu's `set fallback=` then takes GRUB to the default entry with no key
  pressed (lab: "Choosing the entry"). After an enrolment, `boot-once` rewrites the menu first, so the entry is
  listed before the one-shot is set.
- After step 2 below (Universal Blue's certificate enrolled, Rime's still a MOK), the game entry starts and
  `rime anticheat check` fails the MOK line only: Rime's key is not on Epic's list (case ub-mokrime).
- After step 3 (Rime's key moved to db), both entries start and the MOK line passes (cases test-dbub and ub-dbub).

With Secure Boot off the game entry starts on any machine, and the check fails the Secure Boot line.

Nothing in Rime enrols, deletes or moves a key. These are the steps, each started by the person at the machine:

1. Put Rime's certificate into the firmware's db. How depends on the firmware: most laptop setups have "Secure Boot →
   Key Management → Append/Enroll db key from file" (DER, from a FAT USB stick or the ESP; Rime places it at
   `EFI/rime/rime-mok.der`). A firmware that cannot add a db key cannot run both entries with only well-known MOKs.
2. Enrol Universal Blue's certificate as a MOK:
   `sudo mokutil --import /etc/rime/anticheat/ub-kernel-signing.der` (before the first start after `enable`, the same
   file under `/nix/var/nix/profiles/system`; `rime anticheat status` prints the command with the path that exists),
   then confirm in MokManager at the next start.
3. Only after the default entry has booted with step 1 in place: remove Rime's key from the MOK list with
   `sudo mokutil --delete <Rime's certificate>` and confirm in MokManager.

The certificate's SHA-256 is pinned (`nix/pkgs/anticheat-kernel/pin.nix`, `certSha256`) and checked when the package
is built.

### What changing keys costs

`nix/modules/luks-tpm.nix` binds TPM unlocking of the disk to PCR 7, which records Secure Boot's keys and the
certificate that verified each boot step. Moving a key changes PCR 7, so the next start asks for the passphrase
(`rime luks rebind` binds it again). The two entries are verified by different certificates (Rime's key and
"ublue kernel"), so their PCR 7 values differ (inferred from the OVMF event logs, not measured on a LUKS machine): the
TPM binding made in one entry does not unlock the disk in the other, and the game entry asks for the passphrase.
Re-binding from the game entry would move the binding there and make the default entry ask at every start, so in the
game entry (`/etc/rime/boot-entry`) `rime luks rebind` refuses and `rime doctor` reports a stale slot as expected
there, without suggesting a re-bind.

## Modules and drivers

All from the pinned OCI layers of Universal Blue's akmods images (`nix/pkgs/anticheat-kernel/pin.nix`), fetched by
layer digest, each RPM checked against its own SHA-256 before it is unpacked:

| what | from | signer | version |
|---|---|---|---|
| kernel image, 5,101 in-tree modules | `kernel-core`, `kernel-modules` 7.3.9-ogc2.1.fc45 | image: "ublue kernel" (Authenticode); modules: "Build time autogenerated kernel key" | 7.3.9-ogc2.1.fc45.x86_64 |
| NVIDIA open kernel modules (5) | `kmod-nvidia` | "ublue kernel" (nvidia.ko carries two appended signatures) | 620.85.02 |
| xone (8 modules), xpadneo (1) | `kmod-xone`, `kmod-xpadneo` | "ublue kernel" | |

The NVIDIA userspace of the game entry is nixpkgs' driver build at 620.85.02 (`nix/pkgs/anticheat-kernel/nvidia.nix`),
so module and userspace are the same release. The default entry has its own pin (the same release since 2026-12-29). `checks.anticheat-artifacts`
fails if the kmod's version and the userspace's differ.

The modules Rime builds (its msi-ec and xpad-noone) are not in the game entry: nothing Rime builds is signed for
this kernel, and `module.sig_enforce=1` refuses an unsigned module. The kernel's own `msi-ec`, `msi-wmi-platform`,
`msi-laptop` and `msi-wmi` are there. Rime's sched-ext schedulers (scx_loader) are not turned on in the game entry
either: they are userspace and this kernel has `CONFIG_SCHED_CLASS_EXT=y`, but they have not been tried under
lockdown. The controller modprobe rules are the ones Universal Blue ships with its xone and
xpadneo packages (`mt76x2u` blacklisted, xpadneo's HID aliases); the in-tree `xpad` is not blacklisted, as on the
bootc image that runs this kernel.

Nix never changes these files: the packages copy them out of the RPMs with `dontFixup` (no strip, no patchelf, no
patchShebangs). `checks.anticheat-artifacts` reads every one of them back: the image's SHA-256 against
`kernel-core`'s RPM header and the pin, `sbverify` against Universal Blue's certificate, every module against its
RPM's header digest, and the same bytes in the system's module tree and in the initrd (where nixpkgs runs
`nuke-refs` on each module; it changes nothing in these). Two of nixpkgs' default initrd modules (`pcips2`,
`xhci_pci_prom21`) are not built by this kernel. The game entry alone builds its initrd from the default entry's
module lists without those two (`includeDefaultModules = false`, the parent's lists minus them); the default entry's
initrd settings are not touched, and a missing module still fails the game entry's build.

## Choosing the entry

- The boot menu lists it after its generation: "Rime (generation N, game kernel, anti-cheat, <date>)", for the
  current generation and the one running now. It is never the default.
- `sudo rime anticheat boot-once` starts it at the next restart only. It rewrites the menu (as every switch does),
  then sets `rime_oneshot=anticheat` in `EFI/rime/boot.env` on the ESP GRUB was loaded from; GRUB clears the variable
  and only then picks the entry, with `fallback` set to the default entry, so the restart after that is the default
  entry again even if the game kernel never came up. No EFI variable is written. It refuses, writing nothing, when the
  menu does not list the entry (no room in `/boot`, or it cannot start), and, under Secure Boot, when Universal Blue's
  certificate is neither a MOK nor in db. `sudo rime anticheat cancel` withdraws it.
- A pending one-shot whose entry the written menu does not list is cleared by the boot hook (when the ESP is mounted)
  or at the next good start (`rime-boot-good`), so it cannot start the entry later, unasked, when a menu lists it
  again.
- A one-shot GRUB could load but not clear (it cannot write `boot.env`: the default entry starts instead) is cleared
  at the next good start too, by the boot id `boot-once` writes beside it, so it does not wait for a later start that
  can write the file. A start that never reaches `rime-boot-good` leaves it in place.
- `rime anticheat check` (or `--json`) reports each requirement as PASS, FAIL or unknown. Run it with sudo for the
  TPM event log. What it reads, exactly:
  - **kernel**: as root, the SHA-256 GRUB measured into PCR 9 for the kernel file it loaded, against the pinned
    image; without the log, the store copy this system was built from, and the line says so.
  - **mok**: a MOK passes only when its certificate's SHA-256 is one Rime measured for an organisation on Epic's
    list (Fedora's CA, Universal Blue's kernel key). A subject that names such an organisation but is not a measured
    certificate is "unknown", never passed; anything else fails. Epic does not publish how its own matching works.
  - **measured-boot**: GRUB's `kernel_cmdline:` event must equal this start's `/proc/cmdline`, and PCR 9 must hold
    the kernel image and every initrd file of the last `initrd` command. The log is read as written; nothing replays
    it against the TPM's PCRs or a quote.
  - It never runs Easy Anti-Cheat: "not ready" means a requirement on Epic's list failed or could not be read, not
    that EAC was observed refusing.

Measured in `nix/probe/ovmf/anticheat-nixos` (2026-12-19, README "Fallback and the stale one-shot"), with Universal
Blue's certificate NOT enrolled and a one-shot left pending: shim refused the game kernel, GRUB printed "Press any key
to continue...", did not wait for one, and fell back to the default entry. That start took 30 s against 15-16 s for an
ordinary one. With the menu's `set fallback=` lines removed (the mutant), GRUB returned to the menu and waited there
until the lab killed it at 300 s. In the same lab the hook, run under Secure Boot without the key, left the entry out
of the menu and cleared the pending variable.

While the game entry runs, `rime update` installs an update for the next start and does not switch to it live: the
default entry's system has a different kernel and NVIDIA release.

## Where the vendor files come from, and updates

**Trust on first use.** The OCI layer digests in `pin.nix` were read from ghcr.io with `skopeo inspect` on
2026-12-18, and every RPM's SHA-256 is pinned as read from those layers then. Nix fetches by those digests, so the bytes
cannot change after that day. What was never checked: Universal Blue signs its images with cosign, and Rime's build
does not verify that signature (a fixed-output fetch by digest has no step for it); the six RPMs carry no signature
header at all (no RPM PGP/RSA tag, read from each file), so there is no GPG check to run. What is checked on every
build is what the firmware and the kernel themselves will check: the kernel image's Authenticode signature against
Universal Blue's certificate, whose SHA-256 is pinned, and the signer of every module (`checks.anticheat-artifacts`).

**No automatic kernel security updates in the game entry.** The default entry's kernel follows Rime's releases. The
game kernel is the pinned 7.3.9-ogc2.1.fc45 until a commit moves the pin; a kernel fix Universal Blue publishes does
not reach the game entry until then. `rime anticheat status` warns when the pinned kernel's image is more than 45
days old (`pin.nix` `date`, the image's build date).

**Licences and redistribution.** An opted-in variant's closure goes into Rime's binary cache like every system
closure, so the cache redistributes these files. The licence each RPM declares (its `License` header): `kernel-core`
and `kernel-modules` "GPLv2 and Redistributable, no modifications permitted" (the latter part is firmware's wording;
Rime modifies none of the files); `kmod-xone` "GPLv2"; `kmod-xpadneo` "GPL-2.0-only"; `ublue-os-akmods-addons` "MIT";
`kmod-nvidia` "NVIDIA License". The game entry's NVIDIA userspace is nixpkgs' 620.85.02 build, under the same nixpkgs
licence as the userspace gaming variants already carry. Rime does not host the kernel's or the modules'
corresponding source; Universal Blue and Fedora publish theirs. Whether pointing at those satisfies GPL-2.0 section 3
for Rime's own redistribution, and whether "NVIDIA License" on the kmod RPM permits it, is not settled here
(`nix/redistributable.nix` governs catalogue apps, not system closures): an owner decision.

## The Easy Anti-Cheat service

The anti-cheat userspace is not part of Rime. A protected game ships Epic's `EasyAntiCheat_EOS_Setup`, which installs
`/usr/local/bin/easyanticheat_eos` and a socket-activated systemd service (on an image-based system it packs them into a
system extension). On NixOS systemd does not read `/usr/lib/systemd/system`, so the game entry declares the socket
and service itself, with the settings the setup writes (service v0.1.7: `ListenSequentialPacket=@easyanticheat_eos`,
`Type=notify`, `EAC_MODE_SERVICE=1`). Both are conditioned on the binary existing, so they do nothing until a game
has run the setup. The binary is linked against `/lib64/ld-linux-x86-64.so.2`, libsystemd, libgcc_s and libselinux;
the game entry turns on nix-ld with those libraries.

Not run: Epic's setup on NixOS, the service starting, a game connecting. See "What is not proven".

## Size

Measured 2026-12-19 on the laptop-shaped toplevels of `checks.size.measure`: `plain-gaming` (a gaming machine that has
not opted in) and `plain-anticheat-gaming` (the same with `rime.anticheat.enable`), closure NAR sizes from
`nix path-info -S`:

| | `plain-gaming` | `plain-anticheat-gaming` | the entry adds |
|---|---|---|---|
| closure, unpacked (NAR) | 13,251,348,552 B | 15,943,813,616 B | 2,692,465,064 B (2.51 GiB) |

`nix/release/floors.nix` records that difference as `anticheatDelta` and derives the 16 opted-in variants' floors from
their twins (`anticheatMeasured`, the way the desktop floors are derived), with their published disk and partition
figures; `checks.release-plan` fails if any opted-in floor is not its twin's plus that delta. The floors of every
variant without `anticheat` are the ones `main` has: `floors.nix` gains entries and changes none, and the opted-out
`plain-gaming` closure measured here (13,251,348,552 B) is under the figure its floor was computed from
(13,254,832,552 B). `checks.update-floors` (installs in a VM; not in hosted CI) was not run for this change.

Where the 2.51 GiB goes, measured at 51649cb61 (NAR bytes / zstd -19 bytes): NVIDIA 620.85.02 userspace 1,033 MB /
297 MB, its 32-bit libraries 689 MB / 156 MB, its firmware 104 MB / 63 MB; the vendor kernel and its 5,101 in-tree
modules 748 MB / 152 MB (the RPM ships the modules uncompressed, and compressing them would change the files); the
game initrd 36 MB / 36 MB; the NVIDIA kmods 9 MB / 9 MB; everything else under 21 MB each. The new paths came to
722,151,537 B (689 MiB) at zstd -19.

What a machine downloads:

- **Nothing**, unless it opts in.
- **Once**, at `sudo rime anticheat enable`: about 689 MiB on top of what gaming already costs.
- **On a later update**: the vendor kernel, the NVIDIA 620 packages and the kmods are pinned and do not change, so
  they are not downloaded again. The entry's own initrd (36 MB, already compressed) and its small system paths are
  rebuilt whenever what they contain changes, the same as the default entry's. A bump of the pins in
  `nix/pkgs/anticheat-kernel/pin.nix` downloads the kernel and NVIDIA again.

In `/boot` (the ESP on a fresh install), where rime-boot copies each kernel and initrd once by content hash: the game
kernel is 19,704,848 B and its initrd about 36 MB. rime-boot lists the game entry for the current generation and the
running one; when that file system is short of room it leaves game entries out of the menu before any plain
generation (`nix/pkgs/rime-boot/README.md`). `checks.boot-esp-budget` budgets an opted-in machine: two game entries at
the per-generation ceiling on top of `configurationLimit + 1` generations, 1,757 MiB of the fresh install's 2,048 MiB
ESP.

## What is proven

- The vendor artifacts, read out of the built packages (`checks.anticheat-artifacts`, mutants `image-byte`,
  `kmod-unsigned`, `nvidia-skew`, `rime-initrd` each fail it).
- The checker against fake machines (`checks.anticheat-checker`: 31 cases, including the measured command line that is
  not this start's, a missing initrd measurement, a kernel file GRUB loaded that is not the vendor's, a MOK whose
  subject names Fedora but is not Fedora's certificate, the trust statement before the import command, and `status`).
  Mutants `lockdown-state-only`, `moks-ignored`, `moks-by-subject` and `cmdline-not-compared` each fail it.
- The menu and the one-shot (`checks.boot-hook-unit`): `fallback` is set with the one-shot; an entry shim would
  refuse is not listed under Secure Boot and is listed with its certificate in the MOK list or db, or with Secure Boot
  off; a pending one-shot the written menu leaves out is cleared by `install` and by `mark-good` (hideMenu on or off);
  an ESP `mark-good` mounts is mounted read-write at once when a write is certain (hideMenu on, a boot-once) and
  otherwise read-only and made writable only before a write; a read-write mount it cannot write is passed over for
  one of its own; a full environment block leaves the unit at exit 0; on seven fixtures without a
  listed entry (one and two generations, an unmarked specialisation, custom.cfg, LUKS kernel parameters, the MOK
  certificate, microcode) every menu, loader and certificate file is byte for byte what `main`'s hook writes
  (`MainParityTest`). Mutants `keeps-stale-oneshot`, `keeps-stale-oneshot-at-mark-good`, `keeps-unconsumed-oneshot`,
  `writes-read-only-mount`, `uses-unwritable-mount`, `overflow-fails-unit`, `no-fallback`, `lists-unstartable` and `block-without-entry` each fail it.
- `enable` and `disable` through the published-variant path (`checks.anticheat-update`, VM): a release with
  plain-gaming and its twin; `rime install steam` and `rime update` go live to plain-gaming; `rime anticheat enable`
  prints the trust statement before it installs, enrols nothing, and the update installs the twin for the next start
  (it adds a kernel); the hook lists the game entry and the one-shot block at once, `status` answers from that system
  and the certificate it names is there; `boot-once` writes the ESP systemd-boot named, before any restart; `rime-boot-good.service` (hideMenu off, confined) mounts an ESP
  mounted nowhere, keeps a valid one-shot and clears a stale one; `disable` goes back to plain-gaming, the menu has
  no game entry, the one-shot is cleared and the certificate copy kept; with the generations since Gaming went on
  dropped, the hook's files are byte for byte what they were before `enable`. Mutant `entry-in-every-generation`
  fails it. Test systems stand in for the real variants (a marker file for Gaming's packages); no shim, GRUB or Secure
  Boot, so the one-shot starting the entry and GRUB's fallback are the OVMF lab's below.
- `rime anticheat enable` refuses without Gaming, below the opted-in floor and on a boot filesystem that cannot hold
  two game entries; `rime luks rebind` refuses in the game entry and `rime doctor` suggests no re-bind there
  (`checks.rimed-cargo-test`).
- In a VM booted directly (`checks.anticheat-entry`): the game entry runs Universal Blue's kernel with lockdown
  `[integrity]`, sig_enforce, kexec disabled, the BPF LSM and an IOMMU, refuses an unsigned module, has no failed
  unit; the default entry has none of the parameters.
- The boot chain under Secure Boot with the real Fedora shim and GRUB (`nix/probe/ovmf/anticheat`), with a minimal
  initrd rather than the NixOS system.
- **The NixOS game entry, booted as a machine boots it** (`nix/probe/ovmf/anticheat-nixos`, re-run 2026-12-19 on this
  branch's menu): a NixOS disk installed with `nixos-install` and rime-boot, OVMF with Secure Boot on and Microsoft's
  keys, the TEST key in db for the default kernel, Universal Blue's certificate as the only MOK, swtpm, the real
  Fedora 45 shim and GRUB. With dbx deleted: boot 1 the default entry, `boot-once`; boot 2, no key pressed, the game
  entry with `rime-anticheat check --json` as root `ready: true`, all 11 lines passing (its modules line counts
  `hid_xpadneo`, a module only Universal Blue signed, loaded under `module.sig_enforce=1`); boots 3 and 4 the default
  entry. Without Universal Blue's certificate: the fallback and the cleared one-shot above.
- `rime anticheat check` on a bootc machine running this same kernel and its modules: every line but the
  NixOS-only image check passed (2026-12-19, before the checker's lines were tightened).

## The TPM event log

Epic requires the boot manager's measurements "to be present", and `rime anticheat check` looks for them in the
TCG2 event log the kernel exposes: GRUB's `kernel_cmdline:` in PCR 8, and the kernel and initrd files in PCR 9.
Fedora's GRUB measures every command it runs into PCR 8. In the OVMF lab (2026-12-19, this branch's menu, where the
one-shot block and the hidden-menu block share one search for the ESP and one `load_env`):

| start | whole log | PCR 8 | PCR 8 events |
|---|---|---|---|
| game entry, dbx deleted | 45,925 B (was 47,532) | 15,175 B (was 16,565) | 62 (was 68) |
| default entry, game entry listed, nothing pending | 43,633 B | 13,528 B | 56 |
| default entry, no game entry in the menu (what a machine that has not opted in runs) | 42,950 B | 13,093 B | 54 |

So on a machine that opted in, the default entry's every start logs 683 B more than on one that did not: 435 B in
PCR 8 (the one-shot's `set` and the wider `load_env`) and 248 B in PCR 9 (GRUB's `blscfg` reads the game entry's
loader file). Before sharing the search the block alone cost 2,054 B. A machine that has not opted in writes the same
menu and loader files as `main`, byte for byte (compared with main's hook on the same fixtures).

- With OVMF's Microsoft dbx (21,388 B) in the varstore, the game entry's log reaches 65,096 bytes, OVMF's 64 KiB log
  area. `kernel_cmdline:` now fits (before this change it did not), but the `initrd` command and its files do not:
  the log stops after the command line (the PCRs are still extended). The checker's measured-boot line fails ("no
  initrd command in PCR 8"), the only line that fails.
- The chain lab's one-entry GRUB configuration measured 2,196 bytes into PCR 8 and fit with the full dbx.

**The measured-boot line has passed only in the OVMF lab, and only with the varstore's dbx deleted.** On a real
machine it has never been run in the game entry.

One real laptop running Rime's default entry (without this block) had a 61,643-byte log with `kernel_cmdline:` present
(read 2026-12-19). In the lab a game-entry start logs 2,975 B more than a start of a menu with no game entry (45,925
against 42,950 B, above). Added to that laptop's 61,643 B that is about 64,618 B, 918 B under 64 KiB (65,536 B). In
OVMF the log stopped at 65,096 B, 440 B short of 64 KiB, because the next event was larger than the room left. So if
that firmware's log area is 64 KiB, the game entry's events fit there only if that laptop's game-entry events come to
less than 918 B more than OVMF's, which is not known: its events will not match OVMF's byte for byte. Its ACPI TPM2
table is 52 bytes and carries no log-area length, so the size of its area is not known either. Whether a machine's firmware has room for the game entry's events is therefore not known until it is
run there; the check reports it either way. Measuring fewer GRUB commands (bootupd's static configuration and `blscfg`
are most of PCR 8) is the remaining lever, and is not done here.

## What is not proven

- That an EAC-protected game runs. Nobody has launched one on this entry.
- That the measured-boot line passes on a real machine, or in OVMF with the full dbx (above).
- Anything on real hardware: the full NixOS entry has only booted in OVMF.
- `enable`, `disable` and `boot-once` against the real published variants, and the one-shot started by a published
  twin through shim and GRUB: the VM test uses stand-in systems, and the OVMF lab boots an extendModules system.
- The key move on real firmware, and the LUKS prompt after it.
- Epic's setup and service on NixOS.
- NVIDIA 620.85.02 on real NVIDIA hardware under this entry.
