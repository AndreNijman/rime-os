//! One timer that goes off at a time of day, also while the phone sleeps.

use std::io::{Error, ErrorKind, Result};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};

use tokio::io::unix::AsyncFd;
use tokio::io::Interest;

pub struct Timer {
    fd: AsyncFd<OwnedFd>,
    /// Whether it wakes a sleeping phone. That takes CAP_WAKE_ALARM and a clock chip.
    pub wakes: bool,
}

#[derive(Debug, PartialEq)]
pub enum Fired {
    Due,
    /// Somebody set the clock, so every time worked out before may be wrong.
    ClockSet,
}

impl Timer {
    pub fn new() -> Result<Timer> {
        let make = |clock| {
            // SAFETY: a new descriptor that nothing else owns.
            unsafe {
                match libc::timerfd_create(clock, libc::TFD_CLOEXEC | libc::TFD_NONBLOCK) {
                    -1 => Err(Error::last_os_error()),
                    fd => Ok(OwnedFd::from_raw_fd(fd)),
                }
            }
        };
        let (fd, wakes) = match make(libc::CLOCK_REALTIME_ALARM) {
            Ok(fd) => (fd, true),
            Err(_) => (make(libc::CLOCK_REALTIME)?, false),
        };
        // SAFETY: the AsyncFd owns the descriptor, so it stays open and the same until it is dropped.
        Ok(Timer { fd: unsafe { AsyncFd::register_with_interest(fd, Interest::READABLE) }?, wakes })
    }

    /// Unix milliseconds. With nothing to wait for it still hears the clock being set, and does not wake the phone.
    pub fn set(&self, at: Option<u64>) -> Result<()> {
        // SAFETY: zero is a valid itimerspec.
        let mut spec: libc::itimerspec = unsafe { std::mem::zeroed() };
        if let Some(ms) = at {
            // All zero would switch it off.
            let ms = ms.max(1);
            spec.it_value.tv_sec = (ms / 1000) as _;
            spec.it_value.tv_nsec = (ms % 1000 * 1_000_000) as _;
        }
        // SAFETY: `spec` outlives the call; no old value is asked for.
        let r = unsafe {
            libc::timerfd_settime(self.fd.as_raw_fd(), libc::TFD_TIMER_ABSTIME | libc::TFD_TIMER_CANCEL_ON_SET, &spec, std::ptr::null_mut())
        };
        // ECANCELED: the clock was set since the last read. The timer is armed all the same.
        match r {
            -1 if Error::last_os_error().raw_os_error() != Some(libc::ECANCELED) => Err(Error::last_os_error()),
            _ => Ok(()),
        }
    }

    pub async fn fired(&self) -> Result<Fired> {
        self.fd.async_io(Interest::READABLE, |fd| {
            let mut count = 0u64;
            // SAFETY: eight writable bytes, which is what a timerfd fills.
            match unsafe { libc::read(fd.as_raw_fd(), (&raw mut count).cast(), 8) } {
                8 => Ok(Fired::Due),
                _ => match Error::last_os_error() {
                    e if e.raw_os_error() == Some(libc::ECANCELED) => Ok(Fired::ClockSet),
                    e if e.kind() == ErrorKind::WouldBlock => Err(ErrorKind::WouldBlock.into()),
                    e => Err(e),
                },
            }
        }).await
    }
}
