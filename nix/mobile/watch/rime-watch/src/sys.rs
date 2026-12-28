//! Bluetooth sockets, which the standard library does not have. Layouts: linux/include/net/bluetooth/{l2cap,hci_sock}.h.

use std::io::{Error, ErrorKind, Result};
use std::mem::size_of;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};

use tokio::io::unix::AsyncFd;

const BTPROTO_L2CAP: i32 = 0;
const BTPROTO_HCI: i32 = 1;
const SOL_BLUETOOTH: i32 = 274;
const BT_SECURITY: i32 = 4;
const BT_SNDMTU: i32 = 12;
const BT_RCVMTU: i32 = 13;
/// Encrypted, with keys both people confirmed (man-in-the-middle protection).
const BT_SECURITY_HIGH: u8 = 3;

#[repr(C)]
struct SockaddrL2 {
    family: u16,
    psm: u16,
    bdaddr: [u8; 6],
    cid: u16,
    bdaddr_type: u8,
}

#[repr(C)]
struct SockaddrHci {
    family: u16,
    dev: u16,
    channel: u16,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Address {
    /// Least significant byte first, as every Bluetooth structure has it.
    pub bytes: [u8; 6],
    /// `BDADDR_LE_PUBLIC` (1), `BDADDR_LE_RANDOM` (2), or `BDADDR_BREDR` (0) for classic Bluetooth.
    pub kind: u8,
}

impl Address {
    pub fn parse(text: &str, kind: &str) -> Option<Address> {
        let mut bytes = [0; 6];
        let mut parts = text.split(':');
        for b in bytes.iter_mut().rev() {
            *b = u8::from_str_radix(parts.next()?, 16).ok()?;
        }
        let kind = match kind {
            "public" => 1,
            "random" => 2,
            _ => return None,
        };
        parts.next().is_none().then_some(Address { bytes, kind })
    }
}

fn check(r: i32) -> Result<i32> {
    if r < 0 { Err(Error::last_os_error()) } else { Ok(r) }
}

fn socket(kind: i32, proto: i32) -> Result<OwnedFd> {
    let flags = libc::SOCK_CLOEXEC | libc::SOCK_NONBLOCK;
    // SAFETY: a new descriptor that nothing else owns.
    unsafe { Ok(OwnedFd::from_raw_fd(check(libc::socket(libc::AF_BLUETOOTH, kind | flags, proto))?)) }
}

fn set<T>(fd: &OwnedFd, name: i32, value: T) -> Result<()> {
    // SAFETY: `value` outlives the call and its size is passed.
    check(unsafe { libc::setsockopt(fd.as_raw_fd(), SOL_BLUETOOTH, name, (&raw const value).cast(), size_of::<T>() as u32) }).map(drop)
}

fn with_addr<T>(fd: &OwnedFd, call: unsafe extern "C" fn(i32, *const libc::sockaddr, u32) -> i32, addr: &T) -> Result<()> {
    // SAFETY: `addr` is a whole socket address of the family it names.
    check(unsafe { call(fd.as_raw_fd(), (&raw const *addr).cast(), size_of::<T>() as u32) }).map(drop)
}

/// An LE connection-oriented channel: a reliable byte stream, as Android's `BluetoothSocket` has it at the other end.
pub struct Channel {
    fd: AsyncFd<OwnedFd>,
    mtu: usize,
}

impl Channel {
    pub async fn connect(to: Address, psm: u16) -> Result<Channel> {
        let fd = socket(libc::SOCK_SEQPACKET, BTPROTO_L2CAP)?;
        let addr = |psm: u16, a: Address| SockaddrL2 {
            family: libc::AF_BLUETOOTH as u16, psm: psm.to_le(), bdaddr: a.bytes, cid: 0, bdaddr_type: a.kind,
        };
        with_addr(&fd, libc::bind, &addr(0, Address { bytes: [0; 6], kind: 1 }))?;
        set(&fd, BT_SECURITY, [BT_SECURITY_HIGH, 0])?;
        set(&fd, BT_RCVMTU, 2048u16)?;
        match with_addr(&fd, libc::connect, &addr(psm, to)) {
            Err(e) if e.raw_os_error() != Some(libc::EINPROGRESS) => return Err(e),
            _ => {}
        }
        // SAFETY: the AsyncFd owns the descriptor, so it stays open and the same until it is dropped.
        let fd = unsafe { AsyncFd::register(fd) }?;
        fd.writable().await?.retain_ready();
        let mut error = 0i32;
        let mut len = size_of::<i32>() as u32;
        // SAFETY: both pointers are to locals of the sizes given.
        check(unsafe { libc::getsockopt(fd.as_raw_fd(), libc::SOL_SOCKET, libc::SO_ERROR, (&raw mut error).cast(), &mut len) })?;
        if error != 0 {
            return Err(Error::from_raw_os_error(error));
        }
        let mut mtu = 0u16;
        let mut len = size_of::<u16>() as u32;
        // SAFETY: as above.
        check(unsafe { libc::getsockopt(fd.as_raw_fd(), SOL_BLUETOOTH, BT_SNDMTU, (&raw mut mtu).cast(), &mut len) })?;
        Ok(Channel { fd, mtu: usize::from(mtu.max(23)) })
    }

    /// `Ok(0)` when the other end has gone.
    pub async fn read(&self, buf: &mut [u8]) -> Result<usize> {
        self.fd.async_io(tokio::io::Interest::READABLE, |fd| {
            // SAFETY: `buf` is writable for its whole length.
            let n = unsafe { libc::recv(fd.as_raw_fd(), buf.as_mut_ptr().cast(), buf.len(), 0) };
            if n < 0 { Err(Error::last_os_error()) } else { Ok(n as usize) }
        }).await
    }

    pub async fn write_all(&self, bytes: &[u8]) -> Result<()> {
        for part in bytes.chunks(self.mtu) {
            self.fd.async_io(tokio::io::Interest::WRITABLE, |fd| {
                // SAFETY: `part` is readable for its whole length. One send is one packet, never a part of one.
                let n = unsafe { libc::send(fd.as_raw_fd(), part.as_ptr().cast(), part.len(), libc::MSG_NOSIGNAL) };
                if n < 0 { Err(Error::last_os_error()) } else { Ok(()) }
            }).await?;
        }
        Ok(())
    }
}

/// The kernel's Bluetooth management socket (BlueZ doc/mgmt-protocol). Needs CAP_NET_ADMIN.
pub struct Mgmt(OwnedFd);

impl Mgmt {
    pub fn open() -> Result<Mgmt> {
        let fd = socket(libc::SOCK_RAW, BTPROTO_HCI)?;
        with_addr(&fd, libc::bind, &SockaddrHci { family: libc::AF_BLUETOOTH as u16, dev: 0xffff, channel: 3 })?;
        Ok(Mgmt(fd))
    }

    /// One command; its return parameters. The kernel answers these at once.
    pub fn call(&self, op: u16, index: u16, params: &[u8]) -> Result<Vec<u8>> {
        let mut out = Vec::with_capacity(6 + params.len());
        for v in [op, index, params.len() as u16] {
            out.extend(v.to_le_bytes());
        }
        out.extend(params);
        // SAFETY: `out` is readable for its whole length.
        if unsafe { libc::send(self.0.as_raw_fd(), out.as_ptr().cast(), out.len(), 0) } < 0 {
            return Err(Error::last_os_error());
        }
        let mut buf = [0u8; 1024];
        loop {
            let mut p = libc::pollfd { fd: self.0.as_raw_fd(), events: libc::POLLIN, revents: 0 };
            // SAFETY: one pollfd, and a buffer writable for its whole length.
            let n = unsafe {
                if check(libc::poll(&mut p, 1, 2000))? == 0 {
                    return Err(ErrorKind::TimedOut.into());
                }
                libc::recv(self.0.as_raw_fd(), buf.as_mut_ptr().cast(), buf.len(), 0)
            };
            let n = if n < 0 { return Err(Error::last_os_error()) } else { n as usize };
            // Command Complete (1) and Command Status (2) start: event, index, length, opcode, status.
            if n >= 9 && matches!(buf[0], 1 | 2) && buf[1] == 0 && buf[6..8] == op.to_le_bytes() {
                return match buf[8] {
                    0 => Ok(buf[9..n].to_vec()),
                    s => Err(Error::other(format!("mgmt command {op:#06x} failed with status {s:#04x}"))),
                };
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_address_is_stored_backwards() {
        let a = Address::parse("01:02:03:0A:0B:FF", "random").unwrap();
        assert_eq!((a.bytes, a.kind), ([0xff, 0x0b, 0x0a, 3, 2, 1], 2));
        for bad in ["01:02:03:0A:0B", "01:02:03:0A:0B:FF:00", "x"] {
            assert!(Address::parse(bad, "public").is_none());
        }
        assert!(Address::parse("01:02:03:0A:0B:FF", "").is_none());
    }

    #[test]
    fn socket_addresses_have_the_kernels_layout() {
        assert_eq!((size_of::<SockaddrL2>(), size_of::<SockaddrHci>()), (14, 6));
        assert_eq!(std::mem::offset_of!(SockaddrL2, bdaddr_type), 12);
    }
}
