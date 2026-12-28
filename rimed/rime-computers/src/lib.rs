//! Rime Computers: the phone's side of Rime Remote, without its screens.
//!
//! `rime-computers-link` is started by the Rime Computers app (rime-shell,
//! `src/apps/computers`) and talks to it in lines of JSON over its standard
//! input and output. It holds this phone's pairing keys, keeps the connection
//! to a computer, and turns touches and terminal output into what each side
//! understands. The app holds no key and never sees one.
//!
//! The rules that matter for safety are in here and not in the screens:
//!
//! * [`vault`]: keys are sealed under a passcode and only opened by it;
//! * [`app`]: an approval can be answered only with the fingerprint this
//!   program itself showed, a reply goes only to the session it was written
//!   for, and there is no way to ask for a root operation to be allowed;
//! * [`net`]: the computer's key is the one pinned at pairing.
//!
//! `docs/remote-live-contract.md` is the protocol; the Android app
//! (`android/core`) is the other client of it.

pub mod app;
pub mod net;
pub mod pad;
pub mod term;
pub mod vault;
