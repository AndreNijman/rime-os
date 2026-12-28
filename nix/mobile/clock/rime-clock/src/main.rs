//! Rime Clock's service: keeps alarms and timers, and rings. docs/nixos/clock.md.
//!
//!     rime-clock                            what is set
//!     rime-clock alarm 7:30 [mon-fri] [label]
//!     rime-clock timer 10m [label]
//!     rime-clock stop | snooze | on ID | off ID | remove ID
//!     rime-clock daemon                     the user service

mod desk;
mod model;
mod timer;

use std::os::fd::FromRawFd;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use anyhow::{bail, Context, Result};
use serde::{Deserialize, Serialize};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::{UnixListener, UnixStream};
use tokio::sync::{broadcast, mpsc};

use desk::{Desk, Press};
use model::{Ask, Clock, Item, Kind};
use timer::Fired;

/// Everything there is, sent to a client when it joins and on every change.
#[derive(Debug, Serialize, Deserialize)]
#[serde(tag = "t", rename_all = "snake_case")]
enum Tell {
    Clock { items: Vec<Item>, ringing: Vec<String> },
    Refused { why: String },
}

enum Event {
    Joined,
    Ask(Ask),
    Press(Press),
}

fn home(var: &str, fallback: &str) -> PathBuf {
    std::env::var_os(var).filter(|v| !v.is_empty()).map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(std::env::var_os("HOME").unwrap_or_default()).join(fallback))
}

fn socket_path() -> PathBuf {
    home("XDG_RUNTIME_DIR", ".").join("rime-clock.sock")
}

fn now() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis() as u64
}

fn load(path: &Path) -> Vec<Item> {
    let Ok(bytes) = std::fs::read(path) else { return vec![] };
    serde_json::from_slice(&bytes).unwrap_or_else(|e| {
        eprintln!("rime-clock: {} is damaged and was set aside: {e}", path.display());
        let _ = std::fs::rename(path, path.with_extension("damaged"));
        vec![]
    })
}

/// On the disk before anybody is told, whatever happens to the battery next.
fn save(path: &Path, items: &[Item]) -> Result<()> {
    use std::io::Write;
    std::fs::create_dir_all(path.parent().context("no data directory")?)?;
    let new = path.with_extension("new");
    let mut f = std::fs::File::create(&new)?;
    f.write_all(&serde_json::to_vec(items)?)?;
    f.sync_all()?;
    Ok(std::fs::rename(new, path)?)
}

async fn client(stream: UnixStream, events: mpsc::UnboundedSender<Event>, mut news: broadcast::Receiver<Arc<Vec<u8>>>) {
    let (r, mut w) = stream.into_split();
    let mut lines = BufReader::new(r).lines();
    let _ = events.send(Event::Joined);
    loop {
        tokio::select! {
            l = lines.next_line() => match l {
                Ok(Some(l)) => match serde_json::from_str(&l) {
                    Ok(m) => drop(events.send(Event::Ask(m))),
                    Err(e) => eprintln!("rime-clock: a message on the socket made no sense: {e}"),
                },
                _ => return,
            },
            n = news.recv() => match n {
                Ok(n) => if w.write_all(&n).await.is_err() { return },
                // Too slow to keep up. It reconnects and gets the present state.
                Err(_) => return,
            },
        }
    }
}

async fn daemon() -> Result<()> {
    if std::env::var("LISTEN_FDS").as_deref() != Ok("1") {
        bail!("rime-clock daemon is started by its systemd socket");
    }
    // SAFETY: systemd passed descriptor 3 to this process, and nothing else here uses it.
    let listener = unsafe { std::os::unix::net::UnixListener::from_raw_fd(3) };
    listener.set_nonblocking(true)?;
    let listener = UnixListener::from_std(listener)?;

    let file = home("XDG_DATA_HOME", ".local/share").join("rime/clock.json");
    let mut clock = Clock::new(load(&file));
    let mut saved = clock.items();
    let mut told: Vec<String> = vec![];
    let timer = timer::Timer::new()?;
    if !timer.wakes {
        eprintln!("rime-clock: not allowed to wake the phone (CAP_WAKE_ALARM), so alarms wait until it is awake");
    }
    let (events, mut inbox) = mpsc::unbounded_channel();
    let (news, _) = broadcast::channel::<Arc<Vec<u8>>>(64);
    let tell = |m: Tell| {
        let mut line = serde_json::to_vec(&m).expect("a message always serialises");
        line.push(b'\n');
        let _ = news.send(Arc::new(line));
    };
    let presses = events.clone();
    let mut desk = Desk::new(move |p| drop(presses.send(Event::Press(p))));
    let mut zone = desk::zone_changes().await;
    let mut end = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
    let mut joined = false;
    // The zone may have changed while this was not running.
    clock.retune(now());
    loop {
        let missed = clock.tick(now());
        let items = clock.items();
        let ringing: Vec<Item> = clock.ringing(now()).into_iter().cloned().collect();
        let ids: Vec<String> = ringing.iter().map(|i| i.id.clone()).collect();
        if items != saved {
            if let Err(e) = save(&file, &items) {
                eprintln!("rime-clock: alarms were not saved: {e:#}");
            }
        }
        if joined || items != saved || ids != told {
            tell(Tell::Clock { items: items.clone(), ringing: ids.clone() });
        }
        desk.show(&ringing, &missed).await;
        (saved, told, joined) = (items, ids, false);
        timer.set(clock.wake(now()))?;

        let event = tokio::select! {
            Ok((s, _)) = listener.accept() => {
                tokio::spawn(client(s, events.clone(), news.subscribe()));
                continue;
            }
            f = timer.fired() => {
                if f? == Fired::ClockSet {
                    clock.retune(now());
                }
                continue;
            }
            _ = zone.recv() => {
                clock.retune(now());
                continue;
            }
            Some(e) = inbox.recv() => e,
            _ = end.recv() => {
                desk.show(&[], &[]).await;
                return Ok(());
            }
        };
        let ask = match event {
            Event::Joined => {
                joined = true;
                continue;
            }
            Event::Ask(a) => a,
            Event::Press(Press::Stop) => Ask::Stop,
            Event::Press(Press::Snooze) => Ask::Snooze,
        };
        if let Err(why) = clock.ask(now(), ask) {
            tell(Tell::Refused { why: why.into() });
        }
    }
}

const DAYS: [&str; 7] = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];

/// `daily`, `mon-fri`, `sat,sun`, or any mix.
fn days(text: &str) -> Option<u8> {
    if text == "daily" {
        return Some(127);
    }
    let day = |d: &str| DAYS.iter().position(|n| *n == d);
    let mut out = 0;
    for part in text.split(',') {
        let (from, to) = part.split_once('-').unwrap_or((part, part));
        let (mut d, to) = (day(from)?, day(to)?);
        out |= 1 << d;
        while d != to {
            d = (d + 1) % 7;
            out |= 1 << d;
        }
    }
    Some(out)
}

/// `90`, `90s`, `10m`, `1h30m`; milliseconds.
fn span(text: &str) -> Option<u64> {
    let mut total = 0u64;
    let mut n = String::new();
    for c in text.chars() {
        let unit = match c {
            '0'..='9' => {
                n.push(c);
                continue;
            }
            'h' => 3600,
            'm' => 60,
            's' => 1,
            _ => return None,
        };
        total = total.checked_add(n.parse::<u64>().ok()?.checked_mul(unit)?)?;
        n.clear();
    }
    if !n.is_empty() {
        total = total.checked_add(n.parse().ok()?)?;
    }
    total.checked_mul(1000)
}

fn parse(args: &[String]) -> Option<Ask> {
    let words: Vec<&str> = args.iter().map(String::as_str).collect();
    Some(match words[..] {
        ["stop"] => Ask::Stop,
        ["snooze"] => Ask::Snooze,
        ["on", id] => Ask::On { id: id.into(), on: true },
        ["off", id] => Ask::On { id: id.into(), on: false },
        ["remove", id] => Ask::Remove { id: id.into() },
        ["timer", length, ref label @ ..] => Ask::Timer { length: span(length)?, label: label.join(" ") },
        ["alarm", time, ref rest @ ..] => {
            let (h, m) = time.split_once(':')?;
            let days = rest.first().and_then(|d| days(d));
            Ask::Alarm {
                id: String::new(), hour: h.parse().ok()?, minute: m.parse().ok()?, days: days.unwrap_or(0),
                label: rest[usize::from(days.is_some())..].join(" "),
            }
        }
        _ => return None,
    })
}

fn describe(i: &Item, ringing: bool, now: u64) -> String {
    let left = |ms: u64| {
        let s = ms.div_ceil(1000);
        format!("{}:{:02}:{:02}", s / 3600, s / 60 % 60, s % 60)
    };
    let mut out = match i.kind {
        Kind::Alarm => {
            let on: Vec<&str> = (0..7).filter(|d| i.days >> d & 1 == 1).map(|d| DAYS[d]).collect();
            let when = if i.days == 127 { "daily".into() } else if on.is_empty() { "once".into() } else { on.join(",") };
            format!("{:<10} alarm {:02}:{:02} {when}", i.id, i.hour, i.minute)
        }
        Kind::Timer => format!("{:<10} timer {}", i.id, left(if i.next == 0 { i.left } else { i.next.saturating_sub(now) })),
    };
    let state = if ringing { "ringing" } else if i.snoozed { "snoozed" } else if i.next != 0 { "" } else if i.kind == Kind::Alarm { "off" } else { "paused" };
    for more in [state, &i.label] {
        if !more.is_empty() {
            out += "  ";
            out += more;
        }
    }
    out
}

async fn ctl(args: &[String]) -> Result<()> {
    let ask = if args.is_empty() { None } else {
        Some(parse(args).context("usage: rime-clock [alarm HH:MM [mon-fri] [LABEL] | timer 10m [LABEL] | stop | snooze | on ID | off ID | remove ID]")?)
    };
    let (r, mut w) = UnixStream::connect(socket_path()).await.context("rime-clock is not running")?.into_split();
    let mut lines = BufReader::new(r).lines();
    let mut next = async || -> Result<Tell> { Ok(serde_json::from_str(&lines.next_line().await?.context("rime-clock closed the connection")?)?) };
    let mut state = next().await?;
    if let Some(ask) = ask {
        w.write_all(format!("{}\n", serde_json::to_string(&ask)?).as_bytes()).await?;
        // Something to answer even when there was nothing to change.
        match tokio::time::timeout(std::time::Duration::from_secs(1), next()).await {
            Ok(Ok(Tell::Refused { why })) => bail!("{why}"),
            Ok(s) => state = s?,
            Err(_) => {}
        }
    }
    if let Tell::Clock { items, ringing } = state {
        for i in items.iter().filter(|i| !i.gone) {
            println!("{}", describe(i, ringing.contains(&i.id), now()));
        }
    }
    Ok(())
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args == ["daemon"] { daemon().await } else { ctl(&args).await }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn what_a_person_types() {
        assert_eq!((days("mon-fri"), days("sat,sun"), days("sat-mon"), days("daily"), days("wake")), (Some(31), Some(96), Some(97), Some(127), None));
        assert_eq!((span("90"), span("10m"), span("1h30m"), span("5x"), span("m")), (Some(90_000), Some(600_000), Some(5_400_000), None, None));
        let args = |s: &str| parse(&s.split(' ').map(String::from).collect::<Vec<_>>());
        assert_eq!(args("alarm 7:30 mon-fri Get up"), Some(Ask::Alarm { id: String::new(), hour: 7, minute: 30, days: 31, label: "Get up".into() }));
        assert_eq!(args("alarm 7:30 Get up"), Some(Ask::Alarm { id: String::new(), hour: 7, minute: 30, days: 0, label: "Get up".into() }));
        assert_eq!(args("alarm soon"), None);
    }

    #[test]
    fn a_damaged_file_does_not_stop_the_clock() {
        let dir = std::env::temp_dir().join(format!("rime-clock-{}", std::process::id()));
        let file = dir.join("clock.json");
        save(&file, &[]).unwrap();
        std::fs::write(&file, "[{\"id\"").unwrap();
        assert!(load(&file).is_empty() && dir.join("clock.damaged").exists());
        std::fs::remove_dir_all(dir).unwrap();
    }
}
