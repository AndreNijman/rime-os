//! `rime-computers-link`: started by the Rime Computers app, and spoken to in
//! lines of JSON on standard input and output. See the crate's own page.
//!
//! There is no socket and no service: only the program that started this one
//! can speak to it, and it ends when that program does.

use std::collections::HashMap;
use std::io::{BufRead, Read, Write};
use std::os::unix::net::UnixStream;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc};
use std::time::{Duration, Instant};

use rime_computers::app::{App, World};
use rime_computers::net::{self, Heard, Line, NetError, Session};
use rime_computers::vault::{self, Computer};
use rime_remote_core::identity::Identity;
use rime_remote_core::pairing::PairingOffer;
use rime_remote_core::wire::Frame;
use serde_json::Value;

/// The longest line the screens may send: a paste of a large file is refused
/// rather than held in memory.
const MAX_LINE: u64 = 1024 * 1024;

enum In {
    Line(Value),
    Gone,
    Dialled(String, u64, Result<Box<Session>, NetError>),
    Heard(String, u64, Heard),
    Paired(Result<(), NetError>),
    Here(u64, Result<Value, String>),
}

struct Real {
    start: Instant,
    tx: mpsc::Sender<In>,
    lines: HashMap<String, Line>,
    /// Set to stop an attempt that is no longer wanted.
    stops: HashMap<String, Arc<AtomicBool>>,
    runtime: std::path::PathBuf,
}

impl World for Real {
    fn now(&self) -> u64 {
        self.start.elapsed().as_millis() as u64
    }

    fn wall(&self) -> u64 {
        rime_remote_core::now_ms()
    }

    fn emit(&mut self, v: Value) {
        let mut out = std::io::stdout().lock();
        if writeln!(out, "{v}").and_then(|()| out.flush()).is_err() {
            // The app is gone. The next read of standard input says so too,
            // and lets go of what is held.
            let _ = self.tx.send(In::Gone);
        }
    }

    fn dial(&mut self, c: &Computer, attempt: u64) {
        self.hang_up(&c.id);
        let stop = Arc::new(AtomicBool::new(false));
        self.stops.insert(c.id.clone(), Arc::clone(&stop));
        let (c, tx) = (c.clone(), self.tx.clone());
        std::thread::spawn(move || {
            let r = match c.secret() {
                Some(secret) => net::connect(&c.lan, c.relay.as_deref(), c.last.as_deref(), &c.key, secret, &stop),
                None => Err(NetError::Refused("This phone's key for the computer is damaged. Pair again.".into())),
            };
            let _ = tx.send(In::Dialled(c.id.clone(), attempt, r.map(Box::new)));
        });
    }

    fn send(&mut self, computer: &str, f: Frame) {
        if let Some(l) = self.lines.get(computer) {
            l.send(f);
        }
    }

    fn hang_up(&mut self, computer: &str) {
        if let Some(s) = self.stops.remove(computer) {
            s.store(true, Ordering::Relaxed);
        }
        self.lines.remove(computer);
    }

    fn pair(&mut self, offer: PairingOffer, public_key: String, name: String) {
        let tx = self.tx.clone();
        std::thread::spawn(move || {
            let _ = tx.send(In::Paired(net::pair(&offer, &public_key, &name)));
        });
    }

    fn ask_here(&mut self, line: Value, asked: u64) {
        let (tx, socket) = (self.tx.clone(), self.runtime.join("rime-remoted/control.sock"));
        std::thread::spawn(move || {
            let _ = tx.send(In::Here(asked, ask_remoted(&socket, &line)));
        });
    }

    fn locked(&self) -> bool {
        vault::phone_locked(&self.runtime)
    }

    fn keypair(&mut self) -> Option<([u8; 32], String)> {
        let id = Identity::generate().ok()?;
        Some((id.secret_bytes_for_handshake(), id.public_key()))
    }

    fn unique(&mut self) -> String {
        format!("{:032x}", rand::random::<u128>())
    }
}

/// One request to this phone's own `rime-remoted`, which decides by itself
/// whether whoever runs this may ask it. Pairing waits on another computer,
/// so it is given a minute, as `rime remote computers add` gives it.
fn ask_remoted(socket: &std::path::Path, line: &Value) -> Result<Value, String> {
    let mut s = UnixStream::connect(socket).map_err(|_| "Rime Remote is not running on this phone.".to_string())?;
    let io = |e: std::io::Error| format!("Rime Remote on this phone did not answer ({e}).");
    s.set_read_timeout(Some(Duration::from_secs(60))).map_err(io)?;
    writeln!(s, "{line}").map_err(io)?;
    let mut reply = String::new();
    std::io::BufReader::new(s.take(MAX_LINE)).read_line(&mut reply).map_err(io)?;
    serde_json::from_str(&reply).map_err(|e| io(e.into()))
}

/// What the computers will list this phone as.
fn phone_name() -> String {
    let given = std::env::args().skip_while(|a| a != "--name").nth(1);
    let host = || std::fs::read_to_string("/proc/sys/kernel/hostname").ok();
    given
        .or_else(host)
        .and_then(|n| rime_remote_core::device::check_name(n.trim()).ok())
        .unwrap_or_else(|| "Rime phone".into())
}

fn main() -> anyhow::Result<()> {
    // The keys are in this process while the app is unlocked. No core file
    // of it is written, and no other program of this user can read its
    // memory.
    // SAFETY: two calls with constant arguments that touch no memory of ours.
    unsafe {
        let none = libc::rlimit { rlim_cur: 0, rlim_max: 0 };
        anyhow::ensure!(libc::prctl(libc::PR_SET_DUMPABLE, 0, 0, 0, 0) == 0, "could not close this process's memory");
        anyhow::ensure!(libc::setrlimit(libc::RLIMIT_CORE, &none) == 0, "could not turn core files off");
    }

    let (tx, rx) = mpsc::channel::<In>();
    let world = Real {
        start: Instant::now(),
        tx: tx.clone(),
        lines: HashMap::new(),
        stops: HashMap::new(),
        runtime: rime_agent_core::paths::runtime_dir(),
    };
    let dir = rime_agent_core::paths::data_home().join("rime-computers");
    let mut app = App::new(world, dir, phone_name());

    let ui = tx.clone();
    std::thread::spawn(move || {
        let mut stdin = std::io::stdin().lock();
        loop {
            let mut line = Vec::new();
            match stdin.by_ref().take(MAX_LINE).read_until(b'\n', &mut line) {
                Ok(n) if n > 0 && line.ends_with(b"\n") => {}
                // The end, an error, or a line with no end in sight.
                _ => break,
            }
            match serde_json::from_slice(&line) {
                Ok(v) => {
                    if ui.send(In::Line(v)).is_err() {
                        break;
                    }
                }
                Err(e) => eprintln!("rime-computers-link: not a command: {e}"),
            }
        }
        let _ = ui.send(In::Gone);
    });

    app.show();
    loop {
        let heard = match app.due() {
            Some(at) => match rx.recv_timeout(Duration::from_millis(at.saturating_sub(app.world.now()))) {
                Ok(i) => Some(i),
                Err(mpsc::RecvTimeoutError::Timeout) => None,
                Err(mpsc::RecvTimeoutError::Disconnected) => break,
            },
            None => match rx.recv() {
                Ok(i) => Some(i),
                Err(_) => break,
            },
        };
        match heard {
            None => {}
            Some(In::Gone) => break,
            Some(In::Line(v)) => app.command(&v),
            Some(In::Paired(r)) => app.paired(r),
            Some(In::Here(asked, r)) => app.here(asked, r),
            Some(In::Heard(id, attempt, Heard::Frame(f))) => app.frame(&id, attempt, f),
            Some(In::Heard(id, attempt, Heard::Lost(why))) => app.lost(&id, attempt, &why),
            Some(In::Dialled(id, attempt, r)) => {
                if !app.wants(&id, attempt) {
                    continue;
                }
                let r = r.and_then(|s| {
                    let (machine, route) = (s.machine.clone(), s.route.clone());
                    let (tx, of) = (tx.clone(), id.clone());
                    let line = s
                        .run(move |h| {
                            let _ = tx.send(In::Heard(of.clone(), attempt, h));
                        })
                        .map_err(|e| NetError::Unreachable(e.to_string()))?;
                    app.world.lines.insert(id.clone(), line);
                    Ok((machine, route))
                });
                app.dialled(&id, attempt, r);
            }
        }
        // Whatever else is due by now, once per turn: a busy terminal must
        // not starve the clock.
        if app.due().is_some_and(|d| d <= app.world.now()) {
            app.tick();
        }
    }
    app.quit();
    // The last frames let go of anything held; give them their moment.
    drop(app);
    std::thread::sleep(Duration::from_millis(250));
    Ok(())
}
