//! `rime-watch radio`: the two radio settings only the kernel's management socket has, set for the paired watch.
//!
//! * How often the two radios meet. The kernel's default is every 30 to 50 ms, for as long as the watch is connected.
//!   That is right while connecting and wrong for the rest of the day.
//! * Whether the watch may wake the phone from sleep. BlueZ offers that for keyboards and mice only.
//!
//! The wake-up goes to the watch's classic Bluetooth address and never to its LE one. Suspend drops every connection,
//! and the watch then advertises over LE until the phone is back: with LE allowed to wake it, the phone would wake a
//! second after every suspend. A classic page is something the watch app sends on purpose, when its wearer has
//! answered a message or is looking for the phone.
//!
//! A system service with CAP_NET_ADMIN and nothing else. It takes no requests: BlueZ says when a watch has connected.

use std::collections::HashMap;
use std::time::Duration;

use anyhow::Result;
use tokio::time::{sleep_until, Instant};
use zbus::zvariant::OwnedObjectPath;

use crate::bluez::{changes, objects, watches};
use crate::sys::{Address, Mgmt};

const LOAD_CONNECTION_PARAMETERS: u16 = 0x0035;
const ADD_DEVICE: u16 = 0x0033;
const GET_DEVICE_FLAGS: u16 = 0x004f;
const SET_DEVICE_FLAGS: u16 = 0x0050;
const REMOTE_WAKEUP: u32 = 1;

/// Interval (1.25 ms units, least and most), events the watch may skip, supervision timeout (10 ms units).
type Pace = [u16; 4];
/// 30 to 50 ms: connecting takes some twenty round trips.
const QUICK: Pace = [24, 40, 0, 500];
/// 400 to 480 ms, and the watch may sleep through two of three. News reaches it within 1.5 s.
const CALM: Pace = [320, 384, 2, 600];
const SETTLE: Duration = Duration::from_secs(10);

fn index(path: &OwnedObjectPath) -> Option<u16> {
    path.as_str().strip_prefix("/org/bluez/hci")?.split('/').next()?.parse().ok()
}

fn target(a: Address) -> Vec<u8> {
    let mut out = a.bytes.to_vec();
    out.push(a.kind);
    out
}

fn pace(mgmt: &Mgmt, index: u16, a: Address, pace: Pace) -> std::io::Result<()> {
    let mut p = 1u16.to_le_bytes().to_vec();
    p.extend(target(a));
    p.extend(pace.iter().flat_map(|v| v.to_le_bytes()));
    mgmt.call(LOAD_CONNECTION_PARAMETERS, index, &p).map(drop)
}

fn may_wake(mgmt: &Mgmt, index: u16, a: Address) -> std::io::Result<()> {
    if a.kind != 1 {
        // A random address is no classic one.
        return Ok(());
    }
    let a = Address { kind: 0, ..a };
    let mut p = target(a);
    p.push(1); // allow it to connect
    match mgmt.call(ADD_DEVICE, index, &p) {
        Err(e) if e.raw_os_error() != Some(libc::EEXIST) => return Err(e),
        _ => {}
    }
    // Address, type, supported flags, current flags.
    let r = mgmt.call(GET_DEVICE_FLAGS, index, &target(a))?;
    let word = |at: usize| r.get(at..at + 4).map_or(0, |b| u32::from_le_bytes(b.try_into().unwrap()));
    if word(7) & REMOTE_WAKEUP == 0 || word(11) & REMOTE_WAKEUP != 0 {
        return Ok(());
    }
    let mut p = target(a);
    p.extend((word(11) | REMOTE_WAKEUP).to_le_bytes());
    mgmt.call(SET_DEVICE_FLAGS, index, &p).map(drop)
}

pub async fn run() -> Result<()> {
    let mgmt = Mgmt::open()?;
    let bus = zbus::Connection::system().await?;
    let changed = changes(&bus).await?;
    // Connected watches, and when each may slow down (`None`: it has).
    let mut seen: HashMap<OwnedObjectPath, Option<Instant>> = HashMap::new();
    let say = |what: &str, r: std::io::Result<()>| {
        if let Err(e) = r {
            eprintln!("rime-watch radio: {what}: {e}");
        }
    };
    loop {
        let now: Vec<_> = watches(&objects(&bus).await.unwrap_or_default()).into_iter().filter(|d| d.paired)
            .filter_map(|d| Some((index(&d.path)?, d.address?, d))).collect();
        seen.retain(|p, _| now.iter().any(|(_, _, d)| &d.path == p));
        for (hci, address, d) in &now {
            if !d.connected {
                // The next connection starts quick.
                if seen.remove(&d.path).is_some() {
                    say("connection speed", pace(&mgmt, *hci, *address, QUICK));
                }
                continue;
            }
            let at = seen.entry(d.path.clone()).or_insert_with(|| {
                // The kernel only changes the pace of a live connection to a device it has been told a pace for
                // before (load_conn_param() in net/bluetooth/mgmt.c). This is the telling.
                say("connection speed", pace(&mgmt, *hci, *address, QUICK));
                say("waking the phone", may_wake(&mgmt, *hci, *address));
                Some(Instant::now() + SETTLE)
            });
            if at.is_some_and(|t| t <= Instant::now()) {
                *at = None;
                say("connection speed", pace(&mgmt, *hci, *address, CALM));
                say("waking the phone", may_wake(&mgmt, *hci, *address));
            }
        }
        let next = seen.values().flatten().min().copied();
        tokio::select! {
            () = changed.next() => {}
            () = async { match next { Some(t) => sleep_until(t).await, None => std::future::pending().await } } => {}
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn both_paces_are_ones_the_kernel_accepts() {
        // hci_check_conn_params() in include/net/bluetooth/hci_core.h.
        for [min, max, latency, timeout] in [QUICK, CALM] {
            assert!(min <= max && min >= 6 && max <= 3200 && (10..=3200).contains(&timeout));
            assert!(u32::from(max) < u32::from(timeout) * 8);
            assert!(latency <= 499 && u32::from(latency) < u32::from(timeout) * 4 / u32::from(max));
        }
    }

    #[test]
    fn the_controller_is_read_from_the_path() {
        let p = |s: &str| OwnedObjectPath::try_from(s).unwrap();
        assert_eq!(index(&p("/org/bluez/hci3/dev_00_11")), Some(3));
        assert_eq!(index(&p("/org/bluez")), None);
    }
}
