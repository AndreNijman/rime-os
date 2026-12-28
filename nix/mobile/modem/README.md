# The Pixel 7a's modem

A Samsung S5300 on its own PCIe port. Linux drives it natively: the kernel has Google's modem interface driver (`cpif`,
from the pinned OmaMobile kernel), and OmaMobile (MIT) has the programs that start the modem and speak its protocol.
Nothing here has run on our 7a yet. Two owners of a 7a have reached the running state with the same pieces, and one had a
data connection.

## The parts

| Part | What it does |
| --- | --- |
| `gs201-lynx.dtb` with `../images/overlays/modem.dtso` | switches on the modem's PCIe port and describes it to `cpif` |
| `cpif`, `shm_ipc`, `pcie-gs201-cp` | the drivers. They must not load by themselves |
| `cbd` | Google's program that sends the modem its firmware, once per start of the phone |
| `rfsd` | Google's program that hands the modem its stored settings while it runs |
| `omamobile-fp-shim.so` (`shim.nix`) | gives those two programs Android's properties and log, without Android |
| `omamobile-vendor-chroot`, `omamobile-modem-cp`, `profiles/modem.conf` | run the two in a chroot, start and stop the modem |
| `rime-modem-setup` | puts Google's programs and this phone's own data in `/var/lib/rime/modem` |

`package.nix` takes the scripts from OmaMobile at the commit in `source.nix` and changes only their paths.

## The rules it keeps

- **The radio partitions are never written.** The programs work on copies in RAM of `modem_a`, `efs`, `efs_backup`,
  `modem_userdata` and `persist`. The partitions have to be read-only and unmounted, or nothing starts.
- **Each copy must have the checksum of the owner's backup.** If one differs, the phone's settings changed after the
  backup, so take a new one first (`rime-mobile-provision backup`). What the modem writes is lost when it stops.
- **Its own firmware and calibration.** Both come from the phone's own partitions. Nothing changes the phone's identity.
- **Once per start.** A second start of the modem without a restart of the phone has hung other Pixels.
- **No sleep while the drivers are loaded.** Nobody has shown that a 7a can sleep with the modem up.
- **Google's files stay out** of this repository, the Nix store and Rime's caches. `rime-mobile-provision firmware` takes
  them out of the owner's factory image, by hash.
- Never read the modem's, its PCIe port's or a SysMMU's registers from a program (`lspci` too). It resets the phone.

The modem's radio is off after its start. Only the radio software turns it on, and that isn't here yet.

## Facts from the 7a's own files

- `cbd` and `rfsd` are the same in the November and December 2026 images, and different in July's.
- The modem needs the board's hardware id. Without it the firmware hangs. The bootloader gives it as
  `androidboot.cdt_hwid`, and `rime-modem-setup board` never prints it.
- Without the packet processor (`pktproc_…` in the overlay) the modem starts but answers nothing.
