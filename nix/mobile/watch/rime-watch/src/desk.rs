//! The rest of the phone: what is playing, calls, the battery, the ringer and the health log.

use std::collections::HashMap;
use std::io::Write;
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::path::PathBuf;
use std::time::{Duration, Instant};

use anyhow::{Context, Result};
use tokio::process::Command;
use tokio::sync::mpsc::UnboundedSender;
use zbus::message::Type;
use zbus::zvariant::{OwnedObjectPath, OwnedValue};
use zbus::{Connection, MatchRule};

use crate::bluez::signals;
use crate::hub::Event;
use crate::proto::{plain, Call, CallCmd, CallState, Media, MediaCmd, Sample};

type Props = HashMap<String, OwnedValue>;
const PLAYER: &str = "org.mpris.MediaPlayer2";
const MODEMS: &str = "org.freedesktop.ModemManager1";

fn get<T: TryFrom<OwnedValue>>(p: &Props, key: &str) -> Option<T> {
    p.get(key).and_then(|v| v.try_clone().ok()).and_then(|v| T::try_from(v).ok())
}

async fn all(bus: &Connection, name: &str, path: &str, iface: &str) -> Result<Props> {
    let r = bus.call_method(Some(name), path, Some("org.freedesktop.DBus.Properties"), "GetAll", &(iface,)).await?;
    Ok(r.body().deserialize()?)
}

fn rule(sender: Option<&'static str>, iface: &'static str, path: Option<&'static str>) -> Result<MatchRule<'static>> {
    let mut b = MatchRule::builder().msg_type(Type::Signal).interface(iface)?;
    if let Some(s) = sender {
        b = b.sender(s)?;
    }
    if let Some(p) = path {
        b = b.path(p)?;
    }
    Ok(b.build())
}

// ── Media ────────────────────────────────────────────────────────────────────

/// A length or position; players disagree on the type.
fn micros(p: &Props, key: &str) -> u64 {
    get::<i64>(p, key).map(|v| v.max(0) as u64).or_else(|| get::<u64>(p, key)).unwrap_or(0) / 1000
}

fn media(p: &Props, app: String) -> Option<Media> {
    let status: String = get(p, "PlaybackStatus")?;
    let meta: Props = get(p, "Metadata").unwrap_or_default();
    let title = plain(&get::<String>(&meta, "xesam:title").unwrap_or_default(), 120);
    if status == "Stopped" || title.is_empty() {
        return None;
    }
    Some(Media {
        title,
        artist: plain(&get::<Vec<String>>(&meta, "xesam:artist").unwrap_or_default().join(", "), 120),
        app: plain(&app, 40),
        playing: status == "Playing",
        position: micros(p, "Position"),
        length: micros(&meta, "mpris:length"),
    })
}

/// The player to show: one that is playing, else the one shown before, else any.
async fn player(bus: &Connection, last: &str) -> Result<Option<(String, Media)>> {
    let r = bus.call_method(Some("org.freedesktop.DBus"), "/", Some("org.freedesktop.DBus"), "ListNames", &()).await?;
    let mut names: Vec<String> = r.body().deserialize()?;
    names.retain(|n| n.starts_with("org.mpris.MediaPlayer2."));
    names.sort_by_key(|n| (n != last, n.clone()));
    let mut found = None;
    for n in names {
        let read = tokio::time::timeout(Duration::from_secs(2), all(bus, &n, "/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player"));
        let Ok(Ok(p)) = read.await else { continue };
        let app = all(bus, &n, "/org/mpris/MediaPlayer2", PLAYER).await.ok().and_then(|p| get(&p, "Identity")).unwrap_or_default();
        if let Some(m) = media(&p, app) {
            if m.playing {
                return Ok(Some((n, m)));
            }
            found = found.or(Some((n, m)));
        }
    }
    Ok(found)
}

/// The watch counts the seconds itself, so a report that only says time has passed is not news.
fn same(a: &Media, at: Instant, b: &Media) -> bool {
    let expected = a.position + if a.playing { at.elapsed().as_millis() as u64 } else { 0 };
    Media { position: 0, ..a.clone() } == Media { position: 0, ..b.clone() } && expected.abs_diff(b.position) < 3000
}

pub struct Players(tokio::sync::watch::Sender<String>);

impl Players {
    pub fn new() -> Players {
        Players(tokio::sync::watch::Sender::new(String::new()))
    }

    pub async fn watch(&self, bus: Connection, events: UnboundedSender<Event>) -> Result<()> {
        let owners = MatchRule::builder().msg_type(Type::Signal).sender("org.freedesktop.DBus")?.member("NameOwnerChanged")?
            .arg0ns(PLAYER)?.build();
        let path = Some("/org/mpris/MediaPlayer2");
        let changed = signals(&bus, vec![
            owners,
            rule(None, "org.freedesktop.DBus.Properties", path)?,
            rule(None, "org.mpris.MediaPlayer2.Player", path)?,
        ]).await?;
        let mut shown: Option<(Media, Instant)> = None;
        loop {
            let last = self.0.borrow().clone();
            let now = player(&bus, &last).await?;
            if let Some((name, _)) = &now {
                self.0.send_replace(name.clone());
            }
            let now = now.map(|(_, m)| m);
            let news = match (&shown, &now) {
                (Some((a, at)), Some(b)) => !same(a, *at, b),
                (None, None) => false,
                _ => true,
            };
            if news {
                shown = now.clone().map(|m| (m, Instant::now()));
                let _ = events.send(Event::Media(now));
            }
            changed.next().await;
            // A new track is announced in several signals.
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
    }

    pub async fn command(&self, bus: &Connection, cmd: MediaCmd) -> Result<()> {
        let method = match cmd {
            MediaCmd::Play => "Play",
            MediaCmd::Pause => "Pause",
            MediaCmd::Next => "Next",
            MediaCmd::Previous => "Previous",
            MediaCmd::VolumeUp | MediaCmd::VolumeDown => {
                let step = if cmd == MediaCmd::VolumeUp { "5%+" } else { "5%-" };
                Command::new("wpctl").args(["set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", step]).status().await
                    .context("wpctl")?;
                return Ok(());
            }
        };
        let name = self.0.borrow().clone();
        if !name.is_empty() {
            bus.call_method(Some(name.as_str()), "/org/mpris/MediaPlayer2", Some("org.mpris.MediaPlayer2.Player"), method, &()).await?;
        }
        Ok(())
    }
}

// ── Calls ────────────────────────────────────────────────────────────────────

fn call(id: &str, p: &Props) -> Option<Call> {
    // MMCallState: dialing 1, ringing out 2, ringing in 3, active 4, held 5, waiting 6.
    let state = match get::<i32>(p, "State")? {
        1 | 2 => CallState::Outgoing,
        3 | 6 => CallState::Incoming,
        4 | 5 => CallState::Active,
        _ => return None,
    };
    let who = get::<String>(p, "Number").filter(|n| !n.is_empty()).unwrap_or_else(|| "Unknown number".into());
    Some(Call { id: id.into(), who: plain(&who, 60), state })
}

async fn calls(bus: &Connection) -> Result<Vec<Call>> {
    // Asking ModemManager would start it on a phone with no modem.
    let r = bus.call_method(Some("org.freedesktop.DBus"), "/", Some("org.freedesktop.DBus"), "NameHasOwner", &(MODEMS,)).await?;
    if !r.body().deserialize::<bool>()? {
        return Ok(vec![]);
    }
    let r = bus.call_method(Some(MODEMS), "/org/freedesktop/ModemManager1", Some("org.freedesktop.DBus.ObjectManager"), "GetManagedObjects", &()).await?;
    let modems: HashMap<OwnedObjectPath, HashMap<String, Props>> = r.body().deserialize()?;
    let mut out = Vec::new();
    for voice in modems.values().filter_map(|i| i.get("org.freedesktop.ModemManager1.Modem.Voice")) {
        for path in get::<Vec<OwnedObjectPath>>(voice, "Calls").unwrap_or_default() {
            out.extend(call(path.as_str(), &all(bus, MODEMS, path.as_str(), "org.freedesktop.ModemManager1.Call").await?));
        }
    }
    out.sort_by(|a, b| a.id.cmp(&b.id));
    Ok(out)
}

pub async fn watch_calls(bus: Connection, events: UnboundedSender<Event>) -> Result<()> {
    let owners = MatchRule::builder().msg_type(Type::Signal).sender("org.freedesktop.DBus")?.member("NameOwnerChanged")?.arg(0, MODEMS)?.build();
    let changed = signals(&bus, vec![
        owners,
        rule(Some(MODEMS), "org.freedesktop.ModemManager1.Modem.Voice", None)?,
        rule(Some(MODEMS), "org.freedesktop.ModemManager1.Call", None)?,
    ]).await?;
    loop {
        // A call may end between the two questions; the signal for that is already on its way.
        if let Ok(now) = calls(&bus).await {
            let _ = events.send(Event::Calls(now));
        }
        changed.next().await;
    }
}

pub async fn command_call(bus: &Connection, id: &str, cmd: CallCmd) -> Result<()> {
    let method = match cmd {
        CallCmd::Answer => "Accept",
        CallCmd::Hangup => "Hangup",
    };
    bus.call_method(Some(MODEMS), id, Some("org.freedesktop.ModemManager1.Call"), method, &()).await?;
    Ok(())
}

// ── Battery ──────────────────────────────────────────────────────────────────

pub async fn watch_battery(bus: Connection, events: UnboundedSender<Event>) -> Result<()> {
    let path = "/org/freedesktop/UPower/devices/DisplayDevice";
    let changed = signals(&bus, vec![rule(Some("org.freedesktop.UPower"), "org.freedesktop.DBus.Properties", Some(path))?]).await?;
    loop {
        if let Ok(p) = all(&bus, "org.freedesktop.UPower", path, "org.freedesktop.UPower.Device").await {
            if get::<bool>(&p, "IsPresent") == Some(true) {
                let pct = get::<f64>(&p, "Percentage").unwrap_or(0.0).clamp(0.0, 100.0).round() as u8;
                // Charging, fully charged, waiting to charge.
                let charging = matches!(get::<u32>(&p, "State"), Some(1 | 4 | 5));
                let _ = events.send(Event::Battery { pct, charging });
            }
        }
        changed.next().await;
    }
}

// ── Ringing the phone ────────────────────────────────────────────────────────

/// `rime-ring-phone` plays through the phone's own speaker until it is stopped or its minute is up.
#[derive(Default)]
pub struct Ringer(Option<tokio::sync::oneshot::Sender<()>>);

impl Ringer {
    pub fn set(&mut self, on: bool, events: UnboundedSender<Event>) {
        // Dropping the sender stops the one that is ringing.
        self.0 = None;
        if !on {
            return;
        }
        let (stop, stopped) = tokio::sync::oneshot::channel();
        self.0 = Some(stop);
        tokio::spawn(async move {
            match Command::new("rime-ring-phone").kill_on_drop(true).spawn() {
                Ok(mut child) => tokio::select! {
                    _ = child.wait() => drop(events.send(Event::RingEnded)),
                    _ = stopped => {
                        // SIGTERM, so that it puts the volume back.
                        if let Some(pid) = child.id() {
                            // SAFETY: the child has not been waited for, so its pid is still its own.
                            unsafe { libc::kill(pid as i32, libc::SIGTERM) };
                        }
                        let _ = tokio::time::timeout(Duration::from_secs(3), child.wait()).await;
                    }
                },
                Err(e) => {
                    eprintln!("rime-watch: cannot ring: {e}");
                    let _ = events.send(Event::RingEnded);
                }
            }
        });
    }
}

// ── Health ───────────────────────────────────────────────────────────────────

/// Readings, one JSON object per line and one file per UTC day of their start, readable by this account only.
pub struct Health(pub PathBuf);

impl Health {
    /// Written and flushed to storage before it returns. A batch already taken is not written twice.
    pub fn add(&self, seq: u64, samples: &[Sample]) -> Result<()> {
        std::fs::DirBuilder::new().recursive(true).mode(0o700).create(&self.0)?;
        let mark = self.0.join("last-batch");
        if std::fs::read_to_string(&mark).ok().and_then(|s| s.trim().parse().ok()) == Some(seq) {
            return Ok(());
        }
        let mut days: std::collections::BTreeMap<u64, Vec<u8>> = Default::default();
        for s in samples.iter().filter(|s| s.value.is_finite() && s.end >= s.start) {
            let day = days.entry(s.start / 86_400_000).or_default();
            serde_json::to_writer(&mut *day, s)?;
            day.push(b'\n');
        }
        let open = |name: String, append: bool| {
            std::fs::OpenOptions::new().create(true).append(append).write(true).truncate(!append).mode(0o600).open(self.0.join(name))
        };
        for (day, lines) in days {
            let mut f = open(format!("{}.jsonl", date(day)), true)?;
            f.write_all(&lines)?;
            f.sync_data()?;
        }
        let mut f = open("last-batch.new".into(), false)?;
        write!(f, "{seq}")?;
        f.sync_data()?;
        std::fs::rename(self.0.join("last-batch.new"), mark)?;
        Ok(())
    }
}

/// `YYYY-MM-DD` for a day counted from 1970 (Howard Hinnant's civil_from_days).
fn date(days: u64) -> String {
    let z = days + 719_468;
    let (era, doe) = (z / 146_097, z % 146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    format!("{:04}-{:02}-{:02}", yoe + era * 400 + u64::from(m <= 2), m, doy - (153 * mp + 2) / 5 + 1)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dates() {
        for (d, s) in [(0, "1970-01-01"), (11_016, "2000-02-29"), (20_815, "2026-12-28"), (20_819, "2027-01-01")] {
            assert_eq!(date(d), s);
        }
    }

    #[test]
    fn a_batch_sent_twice_is_kept_once_and_split_by_day() {
        let dir = std::env::temp_dir().join(format!("rime-watch-health-{}", std::process::id()));
        let h = Health(dir.join("health"));
        let s = |start, value| Sample { kind: "steps".into(), start, end: start + 1, value };
        let batch = [s(86_399_999, 1.0), s(86_400_000, 2.0), s(5, f64::NAN)];
        h.add(4, &batch).unwrap();
        h.add(4, &batch).unwrap();
        h.add(5, &batch[..1]).unwrap();
        let read = |n: &str| std::fs::read_to_string(h.0.join(n)).unwrap();
        assert_eq!(read("1970-01-01.jsonl").lines().count(), 2);
        assert_eq!(read("1970-01-02.jsonl").lines().count(), 1);
        use std::os::unix::fs::PermissionsExt;
        assert_eq!(std::fs::metadata(h.0.join("1970-01-02.jsonl")).unwrap().permissions().mode() & 0o777, 0o600);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn time_passing_is_not_news_but_a_jump_is() {
        let m = Media { title: "S".into(), artist: String::new(), app: String::new(), playing: true, position: 10_000, length: 0 };
        let at = Instant::now() - Duration::from_secs(5);
        assert!(same(&m, at, &Media { position: 15_000, ..m.clone() }));
        assert!(!same(&m, at, &Media { position: 60_000, ..m.clone() }));
        assert!(!same(&m, at, &Media { playing: false, position: 15_000, ..m.clone() }));
    }
}
