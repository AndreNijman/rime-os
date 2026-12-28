//! Rime Watch, the phone's end. docs/nixos/watch.md.
//!
//!     rime-watch daemon    the user service: joins the watch to the shell, players, calls and battery
//!     rime-watch radio     the system service: two radio settings (radio.rs)
//!     rime-watch status|pair|forget|find|quiet

mod bluez;
mod clock;
mod desk;
mod hub;
mod proto;
mod radio;
mod sys;

use std::os::fd::FromRawFd;
use std::path::PathBuf;
use std::sync::Arc;

use anyhow::{bail, Context, Result};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::{UnixListener, UnixStream};
use tokio::sync::{broadcast, mpsc};

use hub::{Do, Event, FromShell, Hub, Share, ToShell};
use proto::ToWatch;

fn home(var: &str, fallback: &str) -> PathBuf {
    std::env::var_os(var).filter(|v| !v.is_empty()).map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(std::env::var_os("HOME").unwrap_or_default()).join(fallback))
}

fn socket_path() -> PathBuf {
    std::env::var_os("RIME_WATCH_SOCKET").map(PathBuf::from).unwrap_or_else(|| home("XDG_RUNTIME_DIR", ".").join("rime-watch.sock"))
}

/// The socket systemd opened, or one of our own.
fn listener() -> Result<UnixListener> {
    let ours = std::env::var("LISTEN_PID").ok().and_then(|p| p.parse().ok()) == Some(std::process::id());
    if ours && std::env::var("LISTEN_FDS").as_deref() == Ok("1") {
        // SAFETY: systemd passed descriptor 3 to this process, and nothing else here uses it.
        let l = unsafe { std::os::unix::net::UnixListener::from_raw_fd(3) };
        l.set_nonblocking(true)?;
        return Ok(UnixListener::from_std(l)?);
    }
    let path = socket_path();
    if std::os::unix::net::UnixStream::connect(&path).is_ok() {
        bail!("already running");
    }
    let _ = std::fs::remove_file(&path);
    UnixListener::bind(&path).with_context(|| path.display().to_string())
}

/// Restart a watcher that lost its bus or its service, without spinning.
fn keep<F, T>(what: &'static str, make: F)
where
    F: Fn() -> T + Send + 'static,
    T: std::future::Future<Output = Result<()>> + Send + 'static,
{
    tokio::spawn(async move {
        loop {
            if let Err(e) = make().await {
                eprintln!("rime-watch: {what}: {e:#}");
            }
            tokio::time::sleep(std::time::Duration::from_secs(30)).await;
        }
    });
}

async fn client(stream: UnixStream, events: mpsc::UnboundedSender<Event>, mut news: broadcast::Receiver<Arc<Vec<u8>>>) {
    let (r, mut w) = stream.into_split();
    let mut lines = BufReader::new(r).lines();
    let _ = events.send(Event::Joined);
    loop {
        tokio::select! {
            l = lines.next_line() => match l {
                Ok(Some(l)) => match serde_json::from_str::<FromShell>(&l) {
                    Ok(m) => drop(events.send(Event::Shell(m))),
                    Err(e) => eprintln!("rime-watch: a message on the socket made no sense: {e}"),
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
    let listener = listener()?;
    let settings = home("XDG_CONFIG_HOME", ".config").join("rime/watch.json");
    let share: Share = std::fs::read(&settings).ok().and_then(|b| serde_json::from_slice(&b).ok()).unwrap_or_default();
    let health = Arc::new(desk::Health(home("XDG_DATA_HOME", ".local/share").join("rime/health")));
    let name = std::fs::read_to_string("/proc/sys/kernel/hostname").unwrap_or_default().trim().to_string();

    let (events, mut inbox) = mpsc::unbounded_channel();
    let (news, _) = broadcast::channel::<Arc<Vec<u8>>>(256);
    let system = zbus::Connection::system().await.context("the system bus")?;
    let session = zbus::Connection::session().await.context("the session bus")?;
    let bluez = bluez::Bluez::new(system.clone(), events.clone()).await?;
    let players = Arc::new(desk::Players::new());
    {
        let b = bluez.clone();
        keep("Bluetooth", move || b.clone().run());
        let (p, s, e) = (players.clone(), session.clone(), events.clone());
        keep("media", move || {
            let (p, s, e) = (p.clone(), s.clone(), e.clone());
            async move { p.watch(s, e).await }
        });
        let (s, e) = (system.clone(), events.clone());
        keep("calls", move || desk::watch_calls(s.clone(), e.clone()));
        let (s, e) = (system.clone(), events.clone());
        keep("battery", move || desk::watch_battery(s.clone(), e.clone()));
    }
    let clock = clock::Clock::new();
    {
        let (c, e) = (clock.clone(), events.clone());
        keep("alarms", move || c.clone().run(e.clone()));
    }

    let mut ringer = desk::Ringer::default();
    let mut hub = Hub::new(name, share);
    let mut end = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
    loop {
        let event = tokio::select! {
            Ok((s, _)) = listener.accept() => {
                tokio::spawn(client(s, events.clone(), news.subscribe()));
                continue;
            }
            Some(e) = inbox.recv() => e,
            _ = end.recv() => return Ok(()),
        };
        for d in hub.handle(event) {
            match d {
                Do::Watch(m) => bluez.send(proto::line(&m)),
                Do::Shell(m) => drop(news.send(Arc::new(proto::line::<ToShell>(&m)))),
                Do::Media(cmd) => {
                    let (p, s) = (players.clone(), session.clone());
                    tokio::spawn(async move { report("media", p.command(&s, cmd).await) });
                }
                Do::Call(id, cmd) => {
                    let s = system.clone();
                    tokio::spawn(async move { report("call", desk::command_call(&s, &id, cmd).await) });
                }
                Do::RingPhone(on) => ringer.set(on, events.clone()),
                Do::Health(seq, samples) => match health.add(seq, &samples) {
                    Ok(()) => bluez.send(proto::line(&ToWatch::HealthAck { seq })),
                    // Not acknowledged, so the watch keeps the batch and sends it again.
                    Err(e) => eprintln!("rime-watch: health readings were not saved: {e:#}"),
                },
                Do::Clock(items) => clock.send(items),
                Do::Remember(share) => report("settings", remember(&settings, share)),
                Do::Pair => bluez.pair(),
                Do::Confirm(ok) => bluez.confirm(ok),
                Do::Forget => {
                    let b = bluez.clone();
                    tokio::spawn(async move { report("forget", b.forget().await) });
                }
            }
        }
    }
}

fn remember(path: &std::path::Path, share: Share) -> Result<()> {
    std::fs::create_dir_all(path.parent().context("no settings directory")?)?;
    let new = path.with_extension("new");
    std::fs::write(&new, serde_json::to_vec(&share)?)?;
    Ok(std::fs::rename(new, path)?)
}

fn report(what: &str, r: Result<()>) {
    if let Err(e) = r {
        eprintln!("rime-watch: {what}: {e:#}");
    }
}

async fn ctl(verb: &str) -> Result<()> {
    let s = UnixStream::connect(socket_path()).await.context("rime-watch is not running")?;
    let (r, mut w) = s.into_split();
    let mut lines = BufReader::new(r).lines();
    // The daemon greets with the status.
    let first = lines.next_line().await?.context("rime-watch closed the connection")?;
    let message = match verb {
        "status" => {
            println!("{first}");
            return Ok(());
        }
        "pair" => r#"{"t":"pair"}"#,
        "forget" => r#"{"t":"forget"}"#,
        "find" => r#"{"t":"find","on":true}"#,
        _ => r#"{"t":"quiet"}"#,
    };
    w.write_all(format!("{message}\n").as_bytes()).await?;
    if verb != "pair" {
        return Ok(w.shutdown().await?);
    }
    let mut typed = BufReader::new(tokio::io::stdin()).lines();
    while let Some(l) = lines.next_line().await? {
        let v: serde_json::Value = serde_json::from_str(&l)?;
        match v["state"].as_str() {
            Some("searching") => println!("Looking for the watch. On the watch, open Rime and choose Pair."),
            Some("confirm") => {
                println!("Does the watch show {}? [y/n]", v["code"].as_str().unwrap_or_default());
                let yes = typed.next_line().await?.is_some_and(|a| a.trim().eq_ignore_ascii_case("y"));
                w.write_all(format!("{{\"t\":\"confirm\",\"ok\":{yes}}}\n").as_bytes()).await?;
            }
            Some("done") => {
                println!("Paired.");
                return Ok(());
            }
            Some("failed") => bail!("{}", v["why"].as_str().unwrap_or("not paired")),
            _ => {}
        }
    }
    bail!("rime-watch stopped")
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.iter().map(String::as_str).collect::<Vec<_>>()[..] {
        ["daemon"] => daemon().await,
        ["radio"] => radio::run().await,
        [verb @ ("status" | "pair" | "forget" | "find" | "quiet")] => ctl(verb).await,
        _ => bail!("usage: rime-watch status|pair|forget|find|quiet|daemon|radio"),
    }
}
