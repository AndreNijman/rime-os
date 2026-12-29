# The Pixel 7a's modem

A Samsung S5300 on its own PCIe port. Linux drives it natively: the kernel has Google's modem interface driver (`cpif`,
from the pinned OmaMobile kernel), and OmaMobile (MIT) has the programs that start the modem and speak its protocol.
On our 7a the modem starts and stays on, with its radio off (29 December 2026). Signal, data, texts and calls have only run
against a simulated modem so far. One other owner of a 7a had a data connection with the same pieces.

## The parts

| Part | What it does |
| --- | --- |
| `gs201-lynx.dtb` with `../images/overlays/modem.dtso` | switches on the modem's PCIe port and describes it to `cpif` |
| `cpif`, `shm_ipc`, `pcie-gs201-cp` | the drivers. They must not load by themselves |
| `cbd` | Google's program that sends the modem its firmware, once per start of the phone |
| `rfsd` | Google's program that hands the modem its stored settings while it runs |
| `omamobile-fp-shim.so` (`shim.nix`) | gives those two programs Android's properties and log, without Android |
| `omamobile-vendor-chroot`, `omamobile-modem-cp`, `profiles/modem.conf` | run the two in a chroot, start and stop the modem |
| `radio.nix`: `omamobile-sitd`, `omamobile-sit-data`, `omamobile-mmd` | OmaMobile's radio software, with Rime's paths and Australian numbers |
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

The modem's radio is off after its start. Only `omamobile-sitd` turns it on.

## The services

`rime.modem.enable` (`module.nix`, off by default) adds them. On a phone without the files of `rime-modem-setup`, or
without the modem in its device tree, each one is skipped and the phone sleeps as before.

| Unit | What it does |
| --- | --- |
| `rime-modem.target` | all of it. `rime.modem.startAtBoot = false` leaves the start to a person |
| `rime-modem-inhibit` | keeps the phone from sleeping while the drivers are loaded |
| `rime-modem` | the drivers, `rfsd` and `cbd` |
| `omamobile-sitd` | SIM, registration, texts and calls. `omamobile-sit status` shows its state |
| `omamobile-sit-data` | the route for mobile data, used while there is no Wi-Fi. `omamobile-sit data off` stops it |
| `omamobile-mmd` | ModemManager's D-Bus API on top of sitd, for ordinary phone apps |

None of them restarts with a system update, because the modem starts once per start of the phone.

### A line on the eSIM chip

The phone has a tray and an eSIM chip, and sitd uses one of them. `omamobile-sit-config set sim_slot esim` picks the chip,
`tray` (the default) the card. It holds from the next start of the phone. With `esim` sitd never falls back to the card.

`omamobile-esim` loads and switches the lines on the chip, over the phone's internet connection. Stop `omamobile-sitd` first.
A real code often works only once, so first run `rime-esim-practice`: it loads a free test line, lets the modem read it with
the radio off, and deletes it. It changes no other line. `rime-modem-look --esim` shows whether the modem can read the line that
is switched on. Neither has run on a phone yet.

`lpac.nix` has the program behind it. The release in nixpkgs doesn't work with `omamobile-esim`, and doesn't check the server it
loads a line from.

`omamobile-sit-config set apn NAME` picks the network's access point by hand. A reseller needs that where the database has
only the network that it uses: a SIM shows whose network it is on, not who sold it.

Numbers can be typed as in Australia (`rime.modem.countryCode`): 04.., 02.., 13.., 1300.., 1800.., 0011...

## Emergency calls don't work

sitd refuses 000, 106, 112 and 911, and says so. Placing one as an ordinary call would look right and might not arrive.
**Keep another phone for emergencies.** What is missing:

- The emergency call itself. The modem has its own requests for it, and nobody has used them outside Android: an emergency
  mark on the call, a separate emergency connection, and a search for any network that answers (Australian networks carry
  each other's emergency calls).
- A call without a SIM, with a locked SIM, or with the radio off. sitd stops when it finds no usable SIM.
- The number list that the network and the SIM add to the fixed one.
- Staying awake and reachable for the call back.
- The caller's position. Android sends it by its own service. Linux has none.
- A button on the lock screen, and a modem that is up whenever the phone is.
- A proof. Nobody may test with a real 000 call, so this needs a test network in a shielded room, or a call that was
  arranged with the emergency service first.

## Facts from the 7a's own files

- `cbd` and `rfsd` are the same in the November and December 2026 images, and different in July's.
- The modem needs the board's hardware id. Without it the firmware hangs. The bootloader gives it as
  `androidboot.cdt_hwid`, and `rime-modem-setup board` never prints it.
- Without the packet processor (`pktproc_…` in the overlay) the modem starts but answers nothing.
