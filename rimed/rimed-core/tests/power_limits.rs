//! CPU package power limits held by a tier (`cpu_power_limit_w`): what the
//! profile plans, and what the writer does to the RAPL zones.
//!
//! The sysfs half runs against a fixture powercap tree. `RealWriter::with_root`
//! never runs host commands, so the first tests skip the thermald half; the
//! ones under "thermald" hand the writer a stand-in `systemctl` that answers as
//! systemd does on NixOS, where the unit is in /etc and a runtime mask is
//! outranked by it.

use std::fs;
use std::path::{Path, PathBuf};

use rimed_core::profile::{Profile, ProfileSet};
use rimed_core::syswriter::{Outcome, RealWriter, SysWriter};
use rimed_core::tier::{Action, Tier};

const W: u64 = 1_000_000;

struct Fixture(PathBuf);
impl Fixture {
    fn new(tag: &str) -> Fixture {
        let root = std::env::temp_dir().join(format!("rimed-power-{tag}-{}", std::process::id()));
        fs::remove_dir_all(&root).ok();
        fs::create_dir_all(&root).unwrap();
        Fixture(root)
    }
    fn zone(&self, name: &str, pl1_w: u64, pl2_w: u64) -> PathBuf {
        let d = self.0.join("class/powercap").join(name);
        fs::create_dir_all(&d).unwrap();
        fs::write(d.join("name"), "package-0\n").unwrap();
        fs::write(d.join("constraint_0_power_limit_uw"), format!("{}\n", pl1_w * W)).unwrap();
        fs::write(d.join("constraint_1_power_limit_uw"), format!("{}\n", pl2_w * W)).unwrap();
        d
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).ok();
    }
}

fn read_w(dir: &Path, attr: &str) -> u64 {
    fs::read_to_string(dir.join(attr)).unwrap().trim().parse::<u64>().unwrap() / W
}

fn katana() -> Profile {
    ProfileSet::load(None).unwrap().get("msi-katana-gf76").unwrap().clone()
}

#[test]
fn katana_holds_45_65_on_performance_and_hands_back_on_the_other_tiers() {
    let p = katana();
    assert!(p
        .plan_tier(Tier::Performance)
        .contains(&Action::CpuPowerLimit { pl1_w: 45, pl2_w: 65 }));
    for t in [Tier::Balanced, Tier::PowerSaver] {
        let plan = p.plan_tier(t);
        assert!(plan.contains(&Action::CpuPowerFirmware), "{t}: {plan:?}");
        assert!(!plan.iter().any(|a| matches!(a, Action::CpuPowerLimit { .. })));
    }
}

#[test]
fn a_profile_that_holds_no_limits_plans_exactly_what_it_did() {
    // Every shipped profile but katana's: no power action in any tier, so
    // their tier plans are byte-for-byte what they were.
    let set = ProfileSet::load(None).unwrap();
    for id in ["intel-hybrid", "amd-zen", "generic-laptop", "generic-desktop", "thinkpad-l16-g2"] {
        let p = set.get(id).unwrap();
        for t in [Tier::Performance, Tier::Balanced, Tier::PowerSaver] {
            assert!(
                !p.plan_tier(t)
                    .iter()
                    .any(|a| matches!(a, Action::CpuPowerLimit { .. } | Action::CpuPowerFirmware)),
                "{id}/{t}"
            );
        }
    }
}

#[test]
fn nonsense_limits_are_refused_at_load() {
    let base = |v: &str| {
        format!(
            r#"
            id = "t"
            kind = "device"
            [defaults]
            ac = "performance"
            battery = "balanced"
            [tiers.performance]
            cpu_power_limit_w = {v}
            [tiers.balanced]
            [tiers.power-saver]
            "#
        )
    };
    assert!(Profile::from_toml(&base("[45, 90]")).is_ok());
    for bad in ["[90, 45]", "[0, 90]", "[45, 900]", "[3, 4]"] {
        assert!(Profile::from_toml(&base(bad)).is_err(), "{bad} must be refused");
    }
}

#[test]
fn the_writer_sets_the_mmio_zone_and_only_raises_the_msr_zone() {
    let f = Fixture::new("set");
    let mmio = f.zone("intel-rapl-mmio:0", 38, 45);
    let msr = f.zone("intel-rapl:0", 50, 200); // katana's MSR zone
    let w = RealWriter::with_root(false, &f.0);

    assert_eq!(w.apply(&Action::CpuPowerLimit { pl1_w: 45, pl2_w: 90 }).unwrap(), Outcome::Landed);
    assert_eq!((read_w(&mmio, "constraint_0_power_limit_uw"), read_w(&mmio, "constraint_1_power_limit_uw")), (45, 90));
    // MSR already allows more than asked: untouched (it never binds lower).
    assert_eq!((read_w(&msr, "constraint_0_power_limit_uw"), read_w(&msr, "constraint_1_power_limit_uw")), (50, 200));

    // A higher request raises the MSR zone's PL1 too, and handing back
    // restores it exactly.
    assert_eq!(w.apply(&Action::CpuPowerLimit { pl1_w: 60, pl2_w: 115 }).unwrap(), Outcome::Landed);
    assert_eq!(read_w(&msr, "constraint_0_power_limit_uw"), 60);
    assert_eq!(read_w(&msr, "constraint_1_power_limit_uw"), 200);
    assert_eq!(w.apply(&Action::CpuPowerFirmware).unwrap(), Outcome::Landed);
    assert_eq!(read_w(&msr, "constraint_0_power_limit_uw"), 50);
}

#[test]
fn a_machine_without_rapl_refuses_and_writes_nothing() {
    let f = Fixture::new("none");
    let w = RealWriter::with_root(false, &f.0);
    assert!(matches!(
        w.apply(&Action::CpuPowerLimit { pl1_w: 45, pl2_w: 90 }).unwrap(),
        Outcome::Refused(_)
    ));
    // Handing back with nothing held is a no-op that landed.
    assert_eq!(w.apply(&Action::CpuPowerFirmware).unwrap(), Outcome::Landed);
}

#[test]
fn a_zone_that_is_not_the_package_is_left_alone() {
    let f = Fixture::new("notpkg");
    let d = f.zone("intel-rapl-mmio:0", 38, 45);
    fs::write(d.join("name"), "psys\n").unwrap();
    let w = RealWriter::with_root(false, &f.0);
    assert!(matches!(w.apply(&Action::CpuPowerLimit { pl1_w: 45, pl2_w: 90 }).unwrap(), Outcome::Refused(_)));
    assert_eq!(read_w(&d, "constraint_0_power_limit_uw"), 38);
}

// ── thermald ─────────────────────────────────────────────────────────────────

#[test]
fn an_msr_zone_on_its_own_is_the_one_that_binds() {
    let f = Fixture::new("msr-only");
    let msr = f.zone("intel-rapl:0", 200, 200);
    let w = RealWriter::with_root(false, &f.0);
    assert_eq!(w.apply(&HOLD).unwrap(), Outcome::Landed);
    assert_eq!((read_w(&msr, "constraint_0_power_limit_uw"), read_w(&msr, "constraint_1_power_limit_uw")), (45, 65));

    // The MMIO zone registers later. It binds from then on, and the MSR zone
    // goes back to what it was so that it caps nothing.
    let mmio = f.zone("intel-rapl-mmio:0", 80, 121);
    assert_eq!(w.apply(&HOLD).unwrap(), Outcome::Landed);
    assert_eq!((read_w(&mmio, "constraint_0_power_limit_uw"), read_w(&mmio, "constraint_1_power_limit_uw")), (45, 65));
    assert_eq!((read_w(&msr, "constraint_0_power_limit_uw"), read_w(&msr, "constraint_1_power_limit_uw")), (200, 200));

    w.apply(&Action::CpuPowerFirmware).unwrap();
    assert_eq!((read_w(&mmio, "constraint_0_power_limit_uw"), read_w(&mmio, "constraint_1_power_limit_uw")), (80, 121));
}

/// A machine with thermald on it, played by tests/fixtures/systemctl: files
/// under `ctl/` are its state, and `log` has every call.
struct Machine {
    f: Fixture,
    mmio: PathBuf,
    msr: PathBuf,
}

impl Machine {
    fn new(tag: &str) -> Machine {
        let f = Fixture::new(tag);
        let mmio = f.zone("intel-rapl-mmio:0", 80, 121);
        let msr = f.zone("intel-rapl:0", 50, 200);
        let ctl = f.0.join("ctl");
        fs::create_dir_all(&ctl).unwrap();
        fs::write(ctl.join("active"), "").unwrap();
        fs::write(ctl.join("enabled"), "enabled\n").unwrap();
        std::os::unix::fs::symlink(
            Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/systemctl"),
            f.0.join("systemctl"),
        )
        .unwrap();
        Machine { f, mmio, msr }
    }

    /// A rimed process: a new writer knows only what is on disk.
    fn rimed(&self) -> RealWriter {
        RealWriter::for_fixture(&self.f.0, self.f.0.join("run"), self.f.0.join("systemctl"))
    }

    fn thermald_runs(&self) -> bool {
        self.f.0.join("ctl/active").exists()
    }

    fn set(&self, flag: &str, on: bool) {
        let p = self.f.0.join("ctl").join(flag);
        if on {
            fs::write(p, "").unwrap();
        } else {
            fs::remove_file(p).unwrap();
        }
    }

    /// What `systemctl is-enabled thermald.service` answers.
    fn answer(&self, state: &str) {
        fs::write(self.f.0.join("ctl/enabled"), format!("{state}\n")).unwrap();
    }

    /// As the rimed before /run/rimed paused thermald.
    fn mask(&self) {
        let mut c = std::process::Command::new(self.f.0.join("systemctl"));
        assert!(c.args(["mask", "--runtime", "--now", "thermald.service"]).status().unwrap().success());
    }

    fn masked(&self) -> bool {
        self.f.0.join("run/systemd/system/thermald.service").is_symlink()
    }

    fn calls(&self, verb: &str) -> usize {
        let log = fs::read_to_string(self.f.0.join("ctl/log")).unwrap_or_default();
        log.lines().filter(|l| l.split(' ').next() == Some(verb)).count()
    }

    fn limits(&self, zone: &Path) -> (u64, u64) {
        (read_w(zone, "constraint_0_power_limit_uw"), read_w(zone, "constraint_1_power_limit_uw"))
    }

    fn records(&self) -> Vec<String> {
        let mut v: Vec<String> = fs::read_dir(self.f.0.join("run/rimed"))
            .map(|d| d.flatten().map(|e| e.file_name().to_string_lossy().into_owned()).collect())
            .unwrap_or_default();
        v.sort();
        v
    }

    fn assert_handed_back(&self, when: &str) {
        assert!(self.thermald_runs(), "{when}: thermald runs");
        assert_eq!(self.limits(&self.mmio), (80, 121), "{when}: the MMIO zone is back");
        assert_eq!(self.limits(&self.msr), (200, 200), "{when}: the MSR zone is the firmware's");
        assert!(self.records().is_empty(), "{when}: nothing recorded as held: {:?}", self.records());
    }
}

const HOLD: Action = Action::CpuPowerLimit { pl1_w: 45, pl2_w: 65 };

#[test]
fn thermald_is_stopped_while_the_limits_are_held_and_started_when_they_are_not() {
    let m = Machine::new("thermald");
    let w = m.rimed();
    assert_eq!(w.apply(&HOLD).unwrap(), Outcome::Landed);
    assert!(!m.thermald_runs());
    assert_eq!(m.limits(&m.mmio), (45, 65));
    // thermald's own exit raised it; rimed neither wrote nor recorded it.
    assert_eq!(m.limits(&m.msr), (200, 200));
    // Nothing else can start it meanwhile (a configuration switch, a person).
    std::process::Command::new(m.f.0.join("systemctl")).args(["start", "thermald.service"]).status().unwrap();
    assert!(!m.thermald_runs(), "the marker keeps it stopped");

    // The same tier again: no second stop, and what is remembered is still the
    // firmware's value, not 45/65.
    assert_eq!(w.apply(&HOLD).unwrap(), Outcome::Landed);
    assert_eq!(m.calls("stop"), 1);

    assert_eq!(w.apply(&Action::CpuPowerFirmware).unwrap(), Outcome::Landed);
    m.assert_handed_back("tier change");
    // And once is enough.
    let starts = m.calls("start");
    w.apply(&Action::CpuPowerFirmware).unwrap();
    assert_eq!(m.calls("start"), starts);
}

#[test]
fn a_killed_rimed_is_undone_by_the_next_process() {
    let m = Machine::new("killed");
    let w = m.rimed();
    // Raises the MSR zone's PL1 as well, so both zones have something to undo.
    w.apply(&Action::CpuPowerLimit { pl1_w: 210, pl2_w: 220 }).unwrap();
    assert_eq!(m.limits(&m.msr), (210, 220));
    std::mem::forget(w); // SIGKILL: no code of that process runs again

    m.rimed().release_leftovers(); // ExecStopPost=rimed --release
    m.assert_handed_back("after the kill");
    let (starts, w) = (m.calls("start"), m.rimed());
    w.release_leftovers(); // rimed's next start
    assert_eq!(m.calls("start"), starts, "released once, not twice");
    w.apply(&HOLD).unwrap();
    assert_eq!(m.limits(&m.mmio), (45, 65));
    w.apply(&Action::CpuPowerFirmware).unwrap();
    m.assert_handed_back("the next process releases to the firmware's values, not the killed one's");
}

#[test]
fn a_killed_rimed_with_a_damaged_record_still_gives_thermald_back() {
    let m = Machine::new("damaged");
    m.rimed().apply(&HOLD).unwrap();
    fs::write(m.f.0.join("run/rimed/cpu-limits.json"), "{").unwrap();
    m.rimed().release_leftovers();
    assert!(m.thermald_runs());
    assert!(m.records().is_empty());
}

#[test]
fn limits_that_cannot_be_held_leave_thermald_running() {
    // Neither one nor the other is the state that must not exist.
    let m = Machine::new("unwritable");
    for attr in ["constraint_0_power_limit_uw", "constraint_1_power_limit_uw"] {
        fs::remove_file(m.mmio.join(attr)).unwrap();
    }
    assert!(matches!(m.rimed().apply(&HOLD).unwrap(), Outcome::Refused(_)));
    assert!(m.thermald_runs());
    assert!(m.records().is_empty());

    let m = Machine::new("no-stop");
    m.set("no-stop", true);
    assert!(matches!(m.rimed().apply(&HOLD).unwrap(), Outcome::Refused(_)));
    assert!(m.thermald_runs());
    assert_eq!(m.limits(&m.mmio), (80, 121), "thermald would undo it, so nothing is written");
    assert!(m.records().is_empty());
}

#[test]
fn a_thermald_that_could_not_be_started_is_still_owed_a_start() {
    let m = Machine::new("no-start");
    let w = m.rimed();
    w.apply(&HOLD).unwrap();
    m.set("no-start", true);
    assert!(matches!(w.apply(&Action::CpuPowerFirmware).unwrap(), Outcome::Refused(_)));
    assert_eq!(m.records(), ["cpu-limits.json"], "remembered, and the marker no longer blocks it");
    m.set("no-start", false);
    m.rimed().release_leftovers();
    m.assert_handed_back("the next try");
}

#[test]
fn changing_tier_back_and_forth_does_not_run_into_thermalds_start_limit() {
    let m = Machine::new("start-limit");
    let w = m.rimed();
    for n in 1..=8 {
        w.apply(&HOLD).unwrap();
        assert!(!m.thermald_runs());
        w.apply(&Action::CpuPowerFirmware).unwrap();
        assert!(m.thermald_runs(), "after change {n}");
    }
}

#[test]
fn a_thermald_an_administrator_turned_off_is_never_started() {
    let m = Machine::new("disabled");
    m.set("active", false);
    m.set("enabled", false);
    let w = m.rimed();
    assert_eq!(w.apply(&HOLD).unwrap(), Outcome::Landed);
    w.apply(&Action::CpuPowerFirmware).unwrap();
    assert!(!m.thermald_runs());
    assert_eq!(m.calls("start"), 0);
    assert_eq!(m.limits(&m.mmio), (80, 121));
}

/// What a NixOS unit answers that nothing wants, for instance with `services.thermald.enable = false`.
#[test]
fn a_thermald_that_is_only_linked_is_not_one_that_starts() {
    let m = Machine::new("linked");
    m.set("active", false);
    m.answer("linked");
    let w = m.rimed();
    assert_eq!(w.apply(&HOLD).unwrap(), Outcome::Landed);
    assert_eq!(w.apply(&Action::CpuPowerFirmware).unwrap(), Outcome::Landed);
    assert!(!m.thermald_runs());
    assert_eq!(m.calls("start"), 0);
    assert!(m.records().is_empty(), "{:?}", m.records());

    // Started by hand, it runs now, and is started again.
    m.set("active", true);
    w.apply(&HOLD).unwrap();
    assert!(!m.thermald_runs());
    w.apply(&Action::CpuPowerFirmware).unwrap();
    m.assert_handed_back("started by hand");
}

#[test]
fn a_thermald_turned_off_while_it_was_paused_stays_off() {
    for answer in ["linked", "disabled", "masked"] {
        let m = Machine::new(&format!("off-{answer}"));
        let w = m.rimed();
        w.apply(&HOLD).unwrap();
        m.answer(answer);
        assert_eq!(w.apply(&Action::CpuPowerFirmware).unwrap(), Outcome::Landed);
        assert!(!m.thermald_runs(), "{answer}");
        assert!(m.records().is_empty(), "{answer}: nothing is owed: {:?}", m.records());
        assert_eq!(m.limits(&m.mmio), (80, 121));
    }
}

/// The firmware's value is not forgotten because writing it back failed once.
#[test]
fn a_limit_that_could_not_be_put_back_is_still_owed() {
    let m = Machine::new("refused");
    let w = m.rimed();
    w.apply(&HOLD).unwrap();
    let pl1 = m.mmio.join("constraint_0_power_limit_uw");
    let writable = |on: bool| {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(&pl1, fs::Permissions::from_mode(if on { 0o644 } else { 0o444 })).unwrap();
        assert_eq!(fs::OpenOptions::new().write(true).open(&pl1).is_ok(), on, "this test cannot run as root");
    };
    writable(false);
    assert!(matches!(w.apply(&Action::CpuPowerFirmware).unwrap(), Outcome::Refused(_)));
    assert!(m.thermald_runs(), "thermald comes back all the same");
    assert_eq!(m.limits(&m.mmio), (45, 121));
    assert_eq!(m.records(), ["cpu-limits.json"]);

    writable(true);
    // The next hold does not take 45 W for the firmware's, and neither does the next process.
    w.apply(&HOLD).unwrap();
    m.rimed().release_leftovers();
    m.assert_handed_back("the next release");

    // An attribute that is gone is not owed anything.
    let w = m.rimed();
    w.apply(&HOLD).unwrap();
    fs::remove_file(&pl1).unwrap();
    assert_eq!(w.apply(&Action::CpuPowerFirmware).unwrap(), Outcome::Landed);
    assert!(m.records().is_empty());
}

/// Both editions: the unit in /etc, where the mask did nothing, and in /usr, where it hid the unit's own state.
#[test]
fn an_update_from_a_rimed_that_masked_thermald_brings_it_back() {
    for usr in [false, true] {
        for hold_first in [false, true] {
            let m = Machine::new(&format!("old-mask-{usr}-{hold_first}"));
            if usr {
                m.set("usr", true);
            }
            m.mask();
            assert!(!m.thermald_runs());
            // What rimed's start does: the leftovers, then the first tier.
            let w = m.rimed();
            w.release_leftovers();
            if hold_first {
                w.apply(&HOLD).unwrap();
                assert!(!m.thermald_runs());
            }
            w.apply(&Action::CpuPowerFirmware).unwrap();
            assert!(m.thermald_runs(), "usr {usr}, hold first {hold_first}");
            assert!(!m.masked());
        }
    }
}

/// On a machine whose profile sets no power limits only the leftovers run, and a mask there is somebody else's.
#[test]
fn a_runtime_mask_is_lifted_only_for_a_profile_with_power_limits() {
    let m = Machine::new("foreign-mask");
    m.mask();
    m.rimed().release_leftovers();
    assert!(m.masked());
    assert!(!m.thermald_runs());
    assert_eq!(m.calls("start"), 0);
}
