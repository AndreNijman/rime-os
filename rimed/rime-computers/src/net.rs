//! Reaching a paired computer: pairing with it, and opening a session.
//!
//! This phone is an ordinary device to `rime-remoted`: `Noise_NK` to pair,
//! `Noise_IK` for a session, frames after that. In both the computer proves
//! it holds the key that was in its pairing code, so nothing else that
//! answers at an address, and nothing at the relay, can stand in for it.

use std::io::{Read, Write};
use std::net::{Shutdown, TcpStream, ToSocketAddrs};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::time::{Duration, Instant};

use rime_remote_core::noise::{Channel, Handshake, MAX_MESSAGE};
use rime_remote_core::pairing::{PairingOffer, PairingRequest};
use rime_remote_core::relay::{Endpoint, Notice, Op, Opening, Receiver, Role, Sender};
use rime_remote_core::tls::Trust;
use rime_remote_core::wire::Frame;
use rime_remote_core::REMOTE_PROTOCOL_VERSION;
use zeroize::Zeroizing;

/// The byte that says which handshake follows.
const HELLO_PAIR: u8 = b'P';
const HELLO_SESSION: u8 = b'S';

const CONNECT: Duration = Duration::from_secs(4);
const STEP: Duration = Duration::from_secs(10);
/// The computer pings every 15 s. Three missed and a bit is a dead link.
const SILENT: Duration = Duration::from_secs(50);
/// The relay's answer when the computer is between two waiting connections.
const RELAY_RETRIES_MS: [u64; 5] = [100, 250, 500, 1000, 2000];
/// The address used last goes first; the others follow after this, and the
/// relay after that: a phone at home should not pay for the relay, and one
/// away from home should not wait for every home address to time out.
const OTHER_AFTER: Duration = Duration::from_millis(150);
const RELAY_AFTER: Duration = Duration::from_millis(300);

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum NetError {
    /// Nothing answered.
    Unreachable(String),
    /// The computer answered and does not accept this phone.
    NotAccepted,
    /// The computer said why it refused.
    Refused(String),
}

impl std::fmt::Display for NetError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            NetError::Unreachable(why) => write!(f, "The computer could not be reached ({why})."),
            NetError::NotAccepted => f.write_str(
                "The computer answered but does not accept this phone. If it was removed there, pair it again.",
            ),
            NetError::Refused(why) => f.write_str(why),
        }
    }
}

type In = Box<dyn Read + Send>;
type Out = Box<dyn Write + Send>;

struct Wire {
    read: In,
    write: Out,
    socket: TcpStream,
}

/// Text from another machine, made safe to show.
pub fn printable(text: &str) -> String {
    text.chars()
        .filter(|c| !c.is_control() && !matches!(*c as u32, 0x202A..=0x202E | 0x2066..=0x2069))
        .take(200)
        .collect()
}

fn tcp(address: &str) -> Result<TcpStream, String> {
    let mut why = "no address".to_string();
    for a in address.to_socket_addrs().map_err(|e| e.to_string())? {
        match TcpStream::connect_timeout(&a, CONNECT) {
            Ok(s) => {
                s.set_nodelay(true).ok();
                s.set_read_timeout(Some(STEP)).map_err(|e| e.to_string())?;
                s.set_write_timeout(Some(STEP)).map_err(|e| e.to_string())?;
                return Ok(s);
            }
            Err(e) => why = e.to_string(),
        }
    }
    Err(why)
}

fn lan(address: &str) -> Result<Wire, String> {
    let s = tcp(address)?;
    let half = |s: &TcpStream| s.try_clone().map_err(|e| e.to_string());
    Ok(Wire { read: Box::new(half(&s)?), write: Box::new(half(&s)?), socket: s })
}

/// The relay's two halves as a byte stream. Both ends of the relay's own
/// keepalive are answered here.
struct RelayRead {
    rx: Receiver<In>,
    tx: Arc<Mutex<Sender<Out>>>,
    spare: Vec<u8>,
    at: usize,
}

impl Read for RelayRead {
    fn read(&mut self, out: &mut [u8]) -> std::io::Result<usize> {
        while self.at >= self.spare.len() {
            let m = self.rx.message().map_err(std::io::Error::other)?;
            match m.op {
                Op::Binary | Op::Continuation => (self.spare, self.at) = (m.payload, 0),
                Op::Close => return Ok(0),
                Op::Ping => {
                    let mut tx = self.tx.lock().map_err(|_| std::io::Error::other("relay sender poisoned"))?;
                    tx.pong(&m.payload)?;
                }
                Op::Text | Op::Pong => {}
            }
        }
        let n = (self.spare.len() - self.at).min(out.len());
        out[..n].copy_from_slice(&self.spare[self.at..self.at + n]);
        self.at += n;
        Ok(n)
    }
}

struct RelayWrite(Arc<Mutex<Sender<Out>>>);

impl Write for RelayWrite {
    fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
        self.0.lock().map_err(|_| std::io::Error::other("relay sender poisoned"))?.binary(bytes)?;
        Ok(bytes.len())
    }
    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

/// Meet the computer at the relay named in its pairing code.
fn relay(url: &str, key: &[u8; 32], stop: &AtomicBool) -> Result<Wire, String> {
    let to = Endpoint::parse(url).map_err(|e| e.to_string())?;
    let trust = if to.secure { Some(Trust::system().map_err(|e| e.to_string())?) } else { None };
    let place = rime_remote_core::rendezvous::rendezvous_id(key);
    let mut waits = RELAY_RETRIES_MS.iter();
    let (rx, tx, socket) = loop {
        let host = to.host.trim_start_matches('[').trim_end_matches(']');
        let socket = tcp(&if host.contains(':') { format!("[{host}]:{}", to.port) } else { format!("{host}:{}", to.port) })?;
        let io = |e: std::io::Error| e.to_string();
        let (mut read, mut write): (In, Out) = match &trust {
            // TLS first: the request's path names the meeting place.
            Some(t) => {
                let (r, w) = t.connect(socket.try_clone().map_err(io)?, &to.host).map_err(|e| e.to_string())?;
                (Box::new(r), Box::new(w))
            }
            None => (Box::new(socket.try_clone().map_err(io)?), Box::new(socket.try_clone().map_err(io)?)),
        };
        let opening = Opening::new();
        write.write_all(&opening.request(&to, &place, Role::Guest)).and_then(|()| write.flush()).map_err(io)?;
        match opening.accept(&mut read) {
            Ok(()) => break (Receiver::new(read), Arc::new(Mutex::new(Sender::new(write))), socket),
            Err(e) if e.refused_with() == Some(409) => match waits.next() {
                Some(ms) if !stop.load(Ordering::Relaxed) => std::thread::sleep(Duration::from_millis(*ms)),
                _ => return Err("it is not waiting at the relay".into()),
            },
            Err(e) => return Err(e.to_string()),
        }
    };
    let mut read = RelayRead { rx, tx: Arc::clone(&tx), spare: Vec::new(), at: 0 };
    loop {
        let m = read.rx.message().map_err(|e| e.to_string())?;
        match m.op {
            Op::Text if Notice::parse(&m.payload) == Some(Notice::Paired) => break,
            Op::Text | Op::Pong => {}
            Op::Ping => {
                let mut tx = tx.lock().map_err(|_| "relay sender poisoned".to_string())?;
                tx.pong(&m.payload).map_err(|e| e.to_string())?;
            }
            Op::Close => return Err("the relay closed the connection".into()),
            Op::Binary | Op::Continuation => return Err("the relay sent data too early".into()),
        }
    }
    Ok(Wire { read: Box::new(read), write: Box::new(RelayWrite(tx)), socket })
}

fn put(w: &mut Out, message: &[u8]) -> std::io::Result<()> {
    let mut framed = Vec::with_capacity(4 + message.len());
    framed.extend_from_slice(&(message.len() as u32).to_be_bytes());
    framed.extend_from_slice(message);
    w.write_all(&framed)?;
    w.flush()
}

fn get(r: &mut In) -> std::io::Result<Vec<u8>> {
    let mut len = [0u8; 4];
    r.read_exact(&mut len)?;
    let n = u32::from_be_bytes(len) as usize;
    if n > MAX_MESSAGE {
        return Err(std::io::Error::new(std::io::ErrorKind::InvalidData, "message too long"));
    }
    let mut buf = vec![0u8; n];
    r.read_exact(&mut buf)?;
    Ok(buf)
}

/// The computer hangs up instead of answering a key it does not accept.
fn hung_up(e: &std::io::Error) -> bool {
    matches!(e.kind(), std::io::ErrorKind::UnexpectedEof | std::io::ErrorKind::ConnectionReset)
}

fn lost(e: impl std::fmt::Display) -> NetError {
    NetError::Unreachable(printable(&e.to_string()))
}

/// Pair: hand the computer this phone's new key and the code's one-time
/// token, inside a handshake only that computer can read.
///
/// Each way there is tried in turn and never twice: the token is spent by the
/// first computer that reads it.
pub fn pair(offer: &PairingOffer, public_key: &str, name: &str) -> Result<(), NetError> {
    let key = rime_remote_core::device::check_key(&offer.key).map_err(lost)?;
    let mut why = Vec::new();
    let go = AtomicBool::new(false);
    let ways = offer.lan.iter().take(8).map(|a| (a.clone(), false)).chain(offer.relay.iter().map(|r| (r.clone(), true)));
    for (way, by_relay) in ways {
        match if by_relay { relay(&way, &key, &go) } else { lan(&way) } {
            Ok(w) => return pair_over(w, &key, offer, public_key, name),
            Err(e) => why.push(if by_relay { format!("relay: {e}") } else { format!("{way}: {e}") }),
        }
    }
    Err(lost(if why.is_empty() { "the code names no address".into() } else { why.join("; ") }))
}

fn pair_over(mut w: Wire, key: &[u8; 32], offer: &PairingOffer, public_key: &str, name: &str) -> Result<(), NetError> {
    let request = PairingRequest {
        key: public_key.into(),
        name: name.into(),
        token: offer.token.clone(),
        // True in the sense the flag has: the key opens with something only
        // the person knows. The computer records it and cannot check it.
        user_verification: true,
    };
    let payload = serde_json::to_vec(&request).map_err(lost)?;
    let mut hs = Handshake::pairing_initiator(key, REMOTE_PROTOCOL_VERSION).map_err(lost)?;
    let m1 = hs.write(&payload).map_err(lost)?;
    w.write.write_all(&[HELLO_PAIR]).and_then(|()| put(&mut w.write, &m1)).map_err(lost)?;
    let m2 = get(&mut w.read).map_err(|e| {
        if hung_up(&e) {
            NetError::Refused("The computer did not take that code. Make a new one there and try again.".into())
        } else {
            lost(e)
        }
    })?;
    let answer = hs.read(&m2).map_err(lost)?;
    let v: serde_json::Value = serde_json::from_slice(&answer).map_err(lost)?;
    if v["ok"] == true {
        return Ok(());
    }
    let said = printable(v["error"].as_str().unwrap_or("it did not say why"));
    Err(NetError::Refused(format!("The computer refused: {said}")))
}

/// An open session, not yet split into its two halves.
pub struct Session {
    wire: Wire,
    channel: Channel,
    /// What the computer calls itself.
    pub machine: String,
    /// `relay`, or the address that answered.
    pub route: String,
}

fn session_over(mut w: Wire, secret: &[u8; 32], key: &[u8; 32], route: String) -> Result<Session, NetError> {
    let mut hs = Handshake::session_initiator(secret, key, REMOTE_PROTOCOL_VERSION).map_err(lost)?;
    let m1 = hs.write(b"").map_err(lost)?;
    w.write.write_all(&[HELLO_SESSION]).and_then(|()| put(&mut w.write, &m1)).map_err(lost)?;
    let m2 = get(&mut w.read).map_err(|e| if hung_up(&e) { NetError::NotAccepted } else { lost(e) })?;
    let machine = hs.read(&m2).map_err(lost)?;
    let channel = hs.into_transport().map_err(lost)?;
    Ok(Session { wire: w, channel, machine: printable(&String::from_utf8_lossy(&machine)), route })
}

/// Where to try, and how long after the start.
fn plan(lan: &[String], relay: Option<&str>, last: Option<&str>) -> Vec<(String, bool, Duration)> {
    let mut out: Vec<(String, bool, Duration)> = Vec::new();
    let relay_first = last == Some("relay") && relay.is_some();
    for a in lan {
        let first = last == Some(a) || !relay_first && last.map_or(true, |l| !lan.iter().any(|a| a == l));
        out.push((a.clone(), false, if first { Duration::ZERO } else { OTHER_AFTER }));
    }
    if let Some(r) = relay {
        out.push((r.into(), true, if relay_first || lan.is_empty() { Duration::ZERO } else { RELAY_AFTER }));
    }
    out
}

/// Try every way at once, a little apart, and keep the first the computer
/// answers on.
pub fn connect(
    lan_addresses: &[String],
    relay_url: Option<&str>,
    last: Option<&str>,
    key: &str,
    secret: Zeroizing<[u8; 32]>,
    stop: &Arc<AtomicBool>,
) -> Result<Session, NetError> {
    let key = rime_remote_core::device::check_key(key).map_err(lost)?;
    let ways = plan(lan_addresses, relay_url, last);
    let n = ways.len();
    let (tx, rx) = mpsc::channel();
    // Set when a route has won, so the others do not start.
    let done = Arc::new(AtomicBool::new(false));
    for (way, by_relay, after) in ways {
        let (tx, stop, done, secret) = (tx.clone(), Arc::clone(stop), Arc::clone(&done), secret.clone());
        std::thread::spawn(move || {
            let off = || stop.load(Ordering::Relaxed) || done.load(Ordering::Relaxed);
            std::thread::sleep(after);
            if off() {
                return;
            }
            let r = if by_relay { relay(&way, &key, &done) } else { lan(&way) }
                .map_err(|e| NetError::Unreachable(format!("{}: {}", if by_relay { "relay" } else { &way }, printable(&e))))
                .and_then(|w| {
                    session_over(w, &secret, &key, if by_relay { "relay".into() } else { way.clone() })
                });
            // The receiver is gone once a route won; this one is dropped
            // here, which closes it.
            let _ = tx.send(r);
        });
    }
    drop(tx);
    let mut why = Vec::new();
    let mut not_accepted = false;
    let end = Instant::now() + Duration::from_secs(30);
    for _ in 0..n {
        match rx.recv_timeout(end.saturating_duration_since(Instant::now())) {
            Ok(Ok(s)) => {
                done.store(true, Ordering::Relaxed);
                return Ok(s);
            }
            Ok(Err(NetError::NotAccepted)) => not_accepted = true,
            Ok(Err(NetError::Unreachable(e) | NetError::Refused(e))) => why.push(e),
            Err(_) => break,
        }
    }
    done.store(true, Ordering::Relaxed);
    if not_accepted {
        return Err(NetError::NotAccepted);
    }
    Err(NetError::Unreachable(if why.is_empty() { "nothing answered".into() } else { why.join("; ") }))
}

/// What a running session tells its owner.
pub enum Heard {
    Frame(Frame),
    /// The session is over. Always the last thing said, and said once.
    Lost(String),
}

/// The sending half of a running session. Dropping it hangs up.
pub struct Line {
    frames: Option<mpsc::Sender<Frame>>,
    socket: TcpStream,
}

impl Line {
    pub fn send(&self, f: Frame) {
        if let Some(tx) = &self.frames {
            // A failure is a session that is over, which `Heard::Lost` says.
            let _ = tx.send(f);
        }
    }
}

impl Drop for Line {
    fn drop(&mut self) {
        // What was sent just before hanging up (letting go of a held button)
        // is still leaving, so the socket is shut a moment later. That ends
        // the reader, and with it the writer.
        self.frames = None;
        let Ok(s) = self.socket.try_clone() else { return };
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(300));
            let _ = s.shutdown(Shutdown::Both);
        });
    }
}

impl Session {
    /// Start reading and writing on threads of their own, so a slow network
    /// never holds up the screen.
    pub fn run(self, hear: impl Fn(Heard) + Send + 'static) -> std::io::Result<Line> {
        let Session { wire: Wire { mut read, mut write, socket }, channel, .. } = self;
        socket.set_read_timeout(Some(SILENT))?;
        let channel = Arc::new(Mutex::new(channel));
        let (tx, rx) = mpsc::channel::<Frame>();
        let (sealing, closing) = (Arc::clone(&channel), socket.try_clone()?);
        // One writer: frames are sealed in the order they are sent, because
        // the cipher counts them.
        std::thread::spawn(move || {
            for f in rx {
                let sealed = f.encode().ok().and_then(|b| sealing.lock().ok()?.seal(&b).ok());
                let Some(sealed) = sealed else { break };
                if put(&mut write, &sealed).is_err() {
                    break;
                }
            }
            let _ = closing.shutdown(Shutdown::Both);
        });
        let pongs = tx.clone();
        std::thread::spawn(move || {
            let why = loop {
                let sealed = match get(&mut read) {
                    Ok(b) => b,
                    Err(e) => break e.to_string(),
                };
                let opened = channel.lock().map_err(|_| "broken".to_string()).and_then(|mut c| {
                    let plain = c.open(&sealed).map_err(|e| e.to_string())?;
                    Frame::decode(&plain).map_err(|e| e.to_string())
                });
                match opened {
                    Ok(Frame::Ping { token }) => {
                        if pongs.send(Frame::Pong { token }).is_err() {
                            break "closed".into();
                        }
                    }
                    Ok(f) => hear(Heard::Frame(f)),
                    Err(e) => break e,
                }
            };
            hear(Heard::Lost(printable(&why)));
        });
        Ok(Line { frames: Some(tx), socket })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_route_that_worked_last_goes_first_and_the_relay_waits_its_turn() {
        let l = ["a:1".to_string(), "b:1".to_string()];
        let show = |last| {
            plan(&l, Some("wss://r"), last).into_iter().map(|(w, _, d)| (w, d.as_millis())).collect::<Vec<_>>()
        };
        let want = |a, b, r| vec![("a:1".to_string(), a), ("b:1".to_string(), b), ("wss://r".to_string(), r)];
        assert_eq!(show(None), want(0, 0, 300));
        assert_eq!(show(Some("b:1")), want(150, 0, 300));
        assert_eq!(show(Some("relay")), want(150, 150, 0));
        assert_eq!(show(Some("gone:1")), want(0, 0, 300), "an address it no longer has");
        assert_eq!(plan(&[], Some("wss://r"), None)[0].2, Duration::ZERO);
    }

    #[test]
    fn words_from_a_computer_cannot_reorder_the_line_they_are_shown_in() {
        assert_eq!(printable("a\u{202e}b\nc\u{2066}"), "abc");
        assert_eq!(printable(&"x".repeat(999)).len(), 200);
    }
}
