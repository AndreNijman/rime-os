//! The CPU's power limit zones appearing after rimed has started.
//!
//! intel_rapl registers them when its modules load, which on katana is a coin toss against rimed: on 6 of 12 boots
//! the first zone came some hundred milliseconds after the starting tier had been refused for the lack of one, and
//! the machine ran without its limits until the next tier change. The MSR zone and the MMIO zone come from different
//! drivers, in either order, and MMIO is the one that binds. So every package zone the kernel announces applies the
//! current tier's limits again.
//!
//! The kernel's own uevents, not udev's: the zones' attributes exist before the event is sent and rimed needs
//! nothing udev adds. The socket is opened before the starting tier is applied, so a zone cannot fall between the
//! two. A machine without RAPL never hears one: the thread sleeps in recv(2), and rimed's start waited for nothing.

use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::sync::Arc;
use std::time::Duration;

use rimed_core::{Action, Outcome};

use crate::state::Ctx;

/// Without the socket (never seen; a kernel without netlink uevents) the limits are tried again after each of these
/// and then left to the next tier change. A minute covers any driver load that belongs to the boot.
const RETRIES: [Duration; 5] = [
    Duration::from_secs(2),
    Duration::from_secs(4),
    Duration::from_secs(8),
    Duration::from_secs(16),
    Duration::from_secs(32),
];

/// Whether one kernel uevent (`action@devpath`, then NUL-separated `KEY=value`) says a RAPL package zone was added.
/// A zone inside one (`intel-rapl:0:1`, the cores) carries no package limit.
pub fn package_zone_added(msg: &[u8]) -> bool {
    let get = |key: &str| {
        msg.split(|b| *b == 0)
            .filter_map(|f| std::str::from_utf8(f).ok())
            .find_map(|f| f.strip_prefix(key)?.strip_prefix('='))
    };
    get("ACTION") == Some("add")
        && get("SUBSYSTEM") == Some("powercap")
        && get("DEVPATH")
            .and_then(|p| p.rsplit('/').next())
            .is_some_and(|z| z.starts_with("intel-rapl") && z.matches(':').count() == 1)
}

/// The kernel's uevent multicast group.
fn open_uevents() -> std::io::Result<OwnedFd> {
    // SAFETY: plain syscalls; the descriptor is owned from the moment it exists, and `addr` is a zeroed, correctly
    // sized sockaddr_nl.
    unsafe {
        let fd = libc::socket(
            libc::AF_NETLINK,
            libc::SOCK_RAW | libc::SOCK_CLOEXEC,
            libc::NETLINK_KOBJECT_UEVENT,
        );
        if fd < 0 {
            return Err(std::io::Error::last_os_error());
        }
        let fd = OwnedFd::from_raw_fd(fd);
        let mut addr: libc::sockaddr_nl = std::mem::zeroed();
        addr.nl_family = libc::AF_NETLINK as libc::sa_family_t;
        addr.nl_groups = 1;
        let len = std::mem::size_of::<libc::sockaddr_nl>() as libc::socklen_t;
        if libc::bind(fd.as_raw_fd(), std::ptr::addr_of!(addr).cast(), len) < 0 {
            return Err(std::io::Error::last_os_error());
        }
        Ok(fd)
    }
}

/// Block on the socket and send one `()` per package zone added.
fn uevent_thread(fd: OwnedFd, tx: tokio::sync::mpsc::UnboundedSender<()>) {
    let mut buf = [0u8; 8192];
    loop {
        // SAFETY: `buf` and `from` are ours and the lengths passed are their sizes.
        let (n, from_kernel) = unsafe {
            let mut from: libc::sockaddr_nl = std::mem::zeroed();
            let mut len = std::mem::size_of::<libc::sockaddr_nl>() as libc::socklen_t;
            let n = libc::recvfrom(
                fd.as_raw_fd(),
                buf.as_mut_ptr().cast(),
                buf.len(),
                0,
                std::ptr::addr_of_mut!(from).cast(),
                &mut len,
            );
            (n, from.nl_pid == 0)
        };
        let news = if n < 0 {
            let e = std::io::Error::last_os_error();
            match e.raw_os_error() {
                Some(libc::EINTR) => continue,
                // Events were dropped (the socket filled up): one of them may have been a zone.
                Some(libc::ENOBUFS) => true,
                _ => {
                    eprintln!("rimed: powercap: reading uevents failed ({e}); late zones wait for a tier change");
                    return;
                }
            }
        } else {
            from_kernel && package_zone_added(&buf[..n as usize])
        };
        if news && tx.send(()).is_err() {
            return;
        }
    }
}

/// Listening since [`Watch::open`]; [`Watch::run`] acts on what was heard.
pub struct Watch(Option<tokio::sync::mpsc::UnboundedReceiver<()>>);

impl Watch {
    /// Call before the first tier is applied. Never waits.
    pub fn open() -> Watch {
        let (tx, rx) = tokio::sync::mpsc::unbounded_channel();
        let started = open_uevents().and_then(|fd| {
            std::thread::Builder::new()
                .name("rimed-powercap".into())
                .spawn(move || uevent_thread(fd, tx))
        });
        match started {
            Ok(_) => Watch(Some(rx)),
            Err(e) => {
                eprintln!("rimed: powercap: no uevents ({e}); trying the CPU power limits a few more times instead");
                Watch(None)
            }
        }
    }

    pub async fn run(self, ctx: Arc<Ctx>) {
        let Some(mut rx) = self.0 else {
            for wait in RETRIES {
                tokio::time::sleep(wait).await;
                ctx.reapply_power_limits().await;
            }
            return;
        };
        while rx.recv().await.is_some() {
            // Whatever queued up meanwhile is covered by the one pass below, which reads every zone there is.
            while rx.try_recv().is_ok() {}
            ctx.reapply_power_limits().await;
        }
    }
}

/// rimed's first tier. A zone that registers from the moment `open` returns is heard, whichever side of the tier it
/// falls. Only a profile that sets power limits has anything to do with one.
pub async fn apply_first_tier(ctx: &Arc<Ctx>, open: impl FnOnce() -> Watch) {
    let zones = ctx.profile().sets_cpu_power_limits().then(open);
    // The user's tier for this power source wins over the profile's default (choice.rs): a restart or a live update
    // must not undo their pick.
    let tier = ctx.auto_target().await;
    if let Err(e) = ctx.apply_tier(tier).await {
        eprintln!("rimed: starting tier {tier} failed: {e:#}");
    }
    if let Some(zones) = zones {
        tokio::spawn(zones.run(ctx.clone()));
    }
}

impl Ctx {
    /// Apply the current tier's CPU power limits again, and nothing else of the tier. A tier without limits needs
    /// nothing: the zones are the firmware's already.
    pub async fn reapply_power_limits(&self) {
        // apply_tier's locks in its order, so this cannot put an older tier's limits over a newer one's.
        let _boost = self.ui_boost.lock().await;
        let tier = self.state.lock().await.tier;
        for action in self.profile().plan_tier(tier) {
            if !matches!(action, Action::CpuPowerLimit { .. }) {
                continue;
            }
            match self.writer.apply(&action) {
                Ok(Outcome::Landed) => {}
                Ok(Outcome::Refused(why) | Outcome::Unknown(why)) => {
                    eprintln!("rimed: powercap: {why}")
                }
                Err(e) => eprintln!("rimed: powercap: {e:#}"),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use std::path::{Path, PathBuf};

    use rimed_core::gpu::MockNvidiaSmi;
    use rimed_core::{ProfileSet, RealWriter, Selection, Tier};

    use super::*;
    use crate::state::State;

    #[test]
    fn only_a_package_zone_being_added_counts() {
        let ev = |action: &str, dev: &str, sub: &str| {
            format!(
                "{action}@{dev}\0ACTION={action}\0DEVPATH={dev}\0SUBSYSTEM={sub}\0SEQNUM=4242\0"
            )
            .into_bytes()
        };
        let mmio = "/devices/virtual/powercap/intel-rapl-mmio/intel-rapl-mmio:0";
        let msr = "/devices/virtual/powercap/intel-rapl/intel-rapl:0";
        assert!(package_zone_added(&ev("add", mmio, "powercap")));
        assert!(package_zone_added(&ev("add", msr, "powercap")));
        assert!(!package_zone_added(&ev("remove", mmio, "powercap")));
        assert!(
            !package_zone_added(&ev("add", &format!("{msr}/intel-rapl:0:1"), "powercap")),
            "the cores' zone"
        );
        assert!(
            !package_zone_added(&ev(
                "add",
                "/devices/virtual/powercap/intel-rapl",
                "powercap"
            )),
            "the control type"
        );
        assert!(!package_zone_added(&ev(
            "add",
            "/devices/virtual/net/intel-rapl:0",
            "net"
        )));
        assert!(!package_zone_added(b""));
    }

    /// katana's own profile on a machine whose powercap tree starts empty and whose thermald is
    /// rimed-core/tests/fixtures/systemctl.
    fn machine(tag: &str) -> (PathBuf, Arc<Ctx>) {
        let root =
            std::env::temp_dir().join(format!("rimed-powercap-{tag}-{}", std::process::id()));
        std::fs::remove_dir_all(&root).ok();
        std::fs::create_dir_all(root.join("ctl")).unwrap();
        std::fs::write(root.join("ctl/active"), "").unwrap();
        std::fs::write(root.join("ctl/enabled"), "enabled\n").unwrap();
        std::os::unix::fs::symlink(
            Path::new(env!("CARGO_MANIFEST_DIR")).join("../rimed-core/tests/fixtures/systemctl"),
            root.join("systemctl"),
        )
        .unwrap();
        let id = "msi-katana-gf76";
        let ctx = Ctx::new(
            ProfileSet::load(None).unwrap(),
            Selection {
                generic: id.into(),
                class: None,
                device: Some(id.into()),
                active: id.into(),
            },
            rimed_core::Fingerprint::detect_from(&root, &root),
            Arc::new(RealWriter::for_fixture(
                &root,
                root.join("run"),
                root.join("systemctl"),
            )),
            false,
            State {
                tier: Tier::Balanced,
                auto_switch: true,
                on_ac: true,
                travel_mode: false,
                charge_start: 0,
                charge_stop: 100,
            },
            &root,
            root.join("no-irqs"),
            root.join("proc"),
            Arc::new(MockNvidiaSmi::default()),
            root.join("state/mode"),
        );
        (root, ctx)
    }

    fn add_zone(root: &Path, zone: &str, pl1_w: u64, pl2_w: u64) {
        let d = root.join("class/powercap").join(zone);
        std::fs::create_dir_all(&d).unwrap();
        std::fs::write(
            d.join("constraint_0_power_limit_uw"),
            format!("{}\n", pl1_w * 1_000_000),
        )
        .unwrap();
        std::fs::write(
            d.join("constraint_1_power_limit_uw"),
            format!("{}\n", pl2_w * 1_000_000),
        )
        .unwrap();
        std::fs::write(d.join("name"), "package-0\n").unwrap();
    }

    fn limits(root: &Path, zone: &str) -> (u64, u64) {
        let r = |a: &str| {
            let s =
                std::fs::read_to_string(root.join("class/powercap").join(zone).join(a)).unwrap();
            s.trim().parse::<u64>().unwrap() / 1_000_000
        };
        (
            r("constraint_0_power_limit_uw"),
            r("constraint_1_power_limit_uw"),
        )
    }

    async fn until(what: &str, ok: impl Fn() -> bool) {
        for _ in 0..500 {
            if ok() {
                return;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
        panic!("never happened: {what}");
    }

    /// The boot katana had on 6 of 12: the tier is applied, then the MSR zone registers, then the MMIO zone.
    #[tokio::test]
    async fn zones_that_register_after_the_tier_was_applied_get_its_limits() {
        let (root, ctx) = machine("late");
        let (tx, rx) = tokio::sync::mpsc::unbounded_channel();
        ctx.apply_tier(Tier::Performance).await.unwrap();
        assert!(
            root.join("ctl/active").exists(),
            "no limits to hold, so thermald is left running"
        );
        let watch = tokio::spawn(Watch(Some(rx)).run(ctx.clone()));

        add_zone(&root, "intel-rapl:0", 50, 200);
        tx.send(()).unwrap();
        until("the MSR zone holds the limits while it is alone", || {
            limits(&root, "intel-rapl:0") == (45, 65)
        })
        .await;
        assert!(!root.join("ctl/active").exists());

        add_zone(&root, "intel-rapl-mmio:0", 80, 121);
        tx.send(()).unwrap();
        until("the MMIO zone holds them", || {
            limits(&root, "intel-rapl-mmio:0") == (45, 65)
        })
        .await;
        until("the MSR zone no longer caps", || {
            limits(&root, "intel-rapl:0") == (200, 200)
        })
        .await;

        // A tier without limits: a zone event must not bring them back.
        ctx.apply_tier(Tier::Balanced).await.unwrap();
        assert!(root.join("ctl/active").exists());
        ctx.reapply_power_limits().await;
        assert_eq!(limits(&root, "intel-rapl-mmio:0"), (80, 121));
        assert!(root.join("ctl/active").exists());

        drop(tx);
        watch.await.unwrap();
        std::fs::remove_dir_all(&root).ok();
    }

    /// rimed's own start: it listens before the first tier, and goes on listening after it.
    #[tokio::test]
    async fn the_start_hears_a_zone_that_registers_before_or_after_the_first_tier() {
        let (root, ctx) = machine("start");
        ctx.choice.lock().await.ac = Some(Tier::Performance);
        let (tx, rx) = tokio::sync::mpsc::unbounded_channel();
        apply_first_tier(&ctx, || {
            // Already registered when the tier is applied, had the listening begun first.
            add_zone(&root, "intel-rapl:0", 50, 200);
            Watch(Some(rx))
        })
        .await;
        assert_eq!(limits(&root, "intel-rapl:0"), (45, 65));

        add_zone(&root, "intel-rapl-mmio:0", 80, 121);
        tx.send(()).unwrap();
        until("the MMIO zone holds the limits", || limits(&root, "intel-rapl-mmio:0") == (45, 65)).await;
        std::fs::remove_dir_all(&root).ok();
    }

    /// Nothing waits for a zone that never comes: opening the watch and applying the tier return, and thermald is
    /// never touched.
    #[tokio::test]
    async fn a_machine_without_rapl_starts_at_once_and_is_left_alone() {
        let (root, ctx) = machine("none");
        let start = std::time::Instant::now();
        let watch = Watch::open();
        ctx.apply_tier(Tier::Performance).await.unwrap();
        assert!(
            start.elapsed() < Duration::from_secs(5),
            "took {:?}",
            start.elapsed()
        );
        assert!(
            watch.0.is_some(),
            "the kernel's uevents are open to an ordinary process"
        );
        let log = std::fs::read_to_string(root.join("ctl/log")).unwrap_or_default();
        assert_eq!(log, "", "systemctl was never asked anything");
        std::fs::remove_dir_all(&root).ok();
    }
}
