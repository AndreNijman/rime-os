//! Where this phone's pairing keys are kept.
//!
//! One file, sealed under a passcode only the owner knows: Argon2id turns the
//! passcode into a key, and XChaCha20-Poly1305 seals everything with it, the
//! computers' names and addresses as well as the keys. Each computer has a
//! key of its own, as the Android app gives it, so one computer cannot
//! recognise this phone's key at another.
//!
//! What this does not do. The Android app's keys are wrapped by a key inside
//! the phone's security hardware, which refuses to use it without a
//! fingerprint or PIN and never lets it out. Linux has no way to reach that
//! hardware on this phone, so here the passcode is the whole protection: a
//! copy of the file can be tried against guesses, at Argon2's cost for each
//! one. And while the app is unlocked its keys are in this process's memory,
//! which root on the phone can read. That is why the passcode has a minimum
//! length, and why the app locks itself.

use std::io::Write;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};

use argon2::{Algorithm, Argon2, Params, Version};
use chacha20poly1305::aead::{Aead, KeyInit, Payload};
use chacha20poly1305::{XChaCha20Poly1305, XNonce};
use rand::TryRngCore;
use serde::{Deserialize, Serialize};
use zeroize::{Zeroize, Zeroizing};

pub const MIN_PASSCODE: usize = 8;
/// A key of a computer is an X25519 secret.
pub const KEY_LEN: usize = 32;

/// 64 MiB, three passes: above RFC 9106's second recommended setting in
/// passes, and a size this phone's 8 GB can spare for a moment.
const COST: Cost = Cost { mem_kib: 64 * 1024, passes: 3, lanes: 1 };
/// What a file may ask for. The header is not secret and not trusted: one
/// that asked for all the memory there is would stop the app opening at all,
/// and one that asked for none is not a file this program wrote.
const MOST: Cost = Cost { mem_kib: 256 * 1024, passes: 16, lanes: 4 };

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
struct Cost {
    mem_kib: u32,
    passes: u32,
    lanes: u32,
}

/// A computer this phone is paired with.
#[derive(Clone, Serialize, Deserialize)]
pub struct Computer {
    /// Made here at pairing; only this phone uses it.
    pub id: String,
    pub name: String,
    /// The computer's public key, pinned at pairing.
    pub key: String,
    /// This phone's secret key for this computer.
    secret: String,
    pub lan: Vec<String>,
    pub relay: Option<String>,
    /// The route that worked last, tried first next time.
    #[serde(default)]
    pub last: Option<String>,
}

impl Drop for Computer {
    fn drop(&mut self) {
        self.secret.zeroize();
    }
}

impl std::fmt::Debug for Computer {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Computer").field("id", &self.id).field("name", &self.name).finish_non_exhaustive()
    }
}

impl Computer {
    pub fn new(id: String, name: String, key: String, secret: &[u8; KEY_LEN], lan: Vec<String>, relay: Option<String>) -> Self {
        Computer { id, name, key, secret: rime_remote_core::b64_encode(secret), lan, relay, last: None }
    }

    pub fn secret(&self) -> Option<Zeroizing<[u8; KEY_LEN]>> {
        let raw = Zeroizing::new(rime_remote_core::b64_decode(&self.secret)?);
        Some(Zeroizing::new(raw.as_slice().try_into().ok()?))
    }
}

/// The file. Its first three fields are what sealing is bound to.
#[derive(Serialize, Deserialize)]
struct Sealed {
    v: u32,
    cost: Cost,
    salt: String,
    nonce: String,
    sealed: String,
}

#[derive(Debug, PartialEq, Eq)]
pub enum VaultError {
    /// The passcode is wrong, or the file was changed.
    Wrong,
    /// Too many wrong passcodes: seconds left to wait.
    Wait(u64),
    TooShort,
    Broken(String),
    Io(String),
}

impl std::fmt::Display for VaultError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            VaultError::Wrong => f.write_str("That passcode is not right."),
            VaultError::Wait(s) => write!(f, "Too many wrong passcodes. Try again in {s} s."),
            VaultError::TooShort => write!(f, "Use at least {MIN_PASSCODE} characters."),
            VaultError::Broken(e) => write!(f, "The file with this phone's keys cannot be read: {e}."),
            VaultError::Io(e) => write!(f, "This phone's keys could not be read or saved: {e}."),
        }
    }
}

impl From<std::io::Error> for VaultError {
    fn from(e: std::io::Error) -> Self {
        VaultError::Io(e.to_string())
    }
}

/// The open vault: what is in it, and the key that seals it again.
pub struct Vault {
    path: PathBuf,
    key: Zeroizing<[u8; KEY_LEN]>,
    salt: Vec<u8>,
    cost: Cost,
    pub computers: Vec<Computer>,
}

fn random<const N: usize>() -> Result<[u8; N], VaultError> {
    let mut b = [0u8; N];
    // The operating system's generator, not one seeded from it.
    rand::rngs::OsRng.try_fill_bytes(&mut b).map_err(|e| VaultError::Io(e.to_string()))?;
    Ok(b)
}

fn derive(passcode: &str, salt: &[u8], c: Cost) -> Result<Zeroizing<[u8; KEY_LEN]>, VaultError> {
    let broken = |e: argon2::Error| VaultError::Broken(e.to_string());
    let params = Params::new(c.mem_kib, c.passes, c.lanes, Some(KEY_LEN)).map_err(broken)?;
    let mut key = Zeroizing::new([0u8; KEY_LEN]);
    Argon2::new(Algorithm::Argon2id, Version::V0x13, params)
        .hash_password_into(passcode.as_bytes(), salt, key.as_mut_slice())
        .map_err(broken)?;
    Ok(key)
}

fn bound(c: Cost, salt: &str) -> Vec<u8> {
    format!("rime-computers vault 1 {} {} {} {salt}", c.mem_kib, c.passes, c.lanes).into_bytes()
}

pub fn exists(dir: &Path) -> bool {
    // An unreadable file is still a file: offering to start again over it
    // would lose every pairing.
    std::fs::symlink_metadata(file(dir)).is_ok()
}

fn file(dir: &Path) -> PathBuf {
    dir.join("vault.json")
}

fn long_enough(passcode: &str) -> Result<(), VaultError> {
    if passcode.chars().count() < MIN_PASSCODE {
        return Err(VaultError::TooShort);
    }
    Ok(())
}

impl Vault {
    /// A new, empty vault. Never over one that is there.
    pub fn create(dir: &Path, passcode: &str) -> Result<Vault, VaultError> {
        long_enough(passcode)?;
        if exists(dir) {
            return Err(VaultError::Broken("there is one already".into()));
        }
        let salt = random::<16>()?.to_vec();
        let v = Vault { path: file(dir), key: derive(passcode, &salt, COST)?, salt, cost: COST, computers: Vec::new() };
        rime_agent_core::paths::ensure_private_dir(dir)?;
        v.save()?;
        Tries::clear(dir);
        Ok(v)
    }

    pub fn open(dir: &Path, passcode: &str, wall_ms: u64) -> Result<Vault, VaultError> {
        let path = file(dir);
        let mut tries = Tries::load(dir);
        if let Some(left) = tries.wait(wall_ms) {
            return Err(VaultError::Wait(left));
        }
        let text = std::fs::read_to_string(&path)?;
        let broken = |what: &str| VaultError::Broken(what.to_string());
        let f: Sealed = serde_json::from_str(&text).map_err(|e| broken(&e.to_string()))?;
        let within = |c: Cost| {
            (COST.mem_kib..=MOST.mem_kib).contains(&c.mem_kib)
                && (COST.passes..=MOST.passes).contains(&c.passes)
                && (1..=MOST.lanes).contains(&c.lanes)
        };
        if f.v != 1 || !within(f.cost) {
            return Err(broken("it was not made by this version"));
        }
        let b64 = |s: &str| rime_remote_core::b64_decode(s).ok_or_else(|| broken("it is damaged"));
        let (salt, nonce, sealed) = (b64(&f.salt)?, b64(&f.nonce)?, b64(&f.sealed)?);
        if nonce.len() != 24 || salt.len() != 16 {
            return Err(broken("it is damaged"));
        }
        // Counted before the passcode is tried, so stopping the app in the
        // middle of a guess does not make the guess free.
        tries.count(dir, wall_ms)?;
        let key = derive(passcode, &salt, f.cost)?;
        let aad = bound(f.cost, &f.salt);
        let plain = XChaCha20Poly1305::new(key.as_slice().into())
            .decrypt(XNonce::from_slice(&nonce), Payload { msg: &sealed, aad: &aad })
            .map_err(|_| VaultError::Wrong)?;
        let plain = Zeroizing::new(plain);
        let computers = serde_json::from_slice(&plain).map_err(|e| broken(&e.to_string()))?;
        Tries::clear(dir);
        Ok(Vault { path, key, salt, cost: f.cost, computers })
    }

    /// Seal under a new passcode. The old one has to be known.
    pub fn change(&mut self, old: &str, new: &str) -> Result<(), VaultError> {
        long_enough(new)?;
        let same = derive(old, &self.salt, self.cost)?;
        if !rime_remote_core::constant_time_eq(same.as_slice(), self.key.as_slice()) {
            return Err(VaultError::Wrong);
        }
        let salt = random::<16>()?.to_vec();
        let key = derive(new, &salt, COST)?;
        let was = (std::mem::replace(&mut self.key, key), std::mem::replace(&mut self.salt, salt), self.cost);
        self.cost = COST;
        let r = self.save();
        if r.is_err() {
            (self.key, self.salt, self.cost) = was;
        }
        r
    }

    /// Write the file whole or not at all, readable by this user only.
    pub fn save(&self) -> Result<(), VaultError> {
        let plain = Zeroizing::new(serde_json::to_vec(&self.computers).map_err(|e| VaultError::Io(e.to_string()))?);
        let nonce = random::<24>()?;
        let salt = rime_remote_core::b64_encode(&self.salt);
        let aad = bound(self.cost, &salt);
        let sealed = XChaCha20Poly1305::new(self.key.as_slice().into())
            .encrypt(XNonce::from_slice(&nonce), Payload { msg: &plain, aad: &aad })
            .map_err(|_| VaultError::Io("sealing failed".into()))?;
        let f = Sealed {
            v: 1,
            cost: self.cost,
            salt,
            nonce: rime_remote_core::b64_encode(&nonce),
            sealed: rime_remote_core::b64_encode(&sealed),
        };
        let text = serde_json::to_vec(&f).map_err(|e| VaultError::Io(e.to_string()))?;
        write_private(&self.path, &text)?;
        Ok(())
    }
}

fn write_private(path: &Path, bytes: &[u8]) -> std::io::Result<()> {
    let dir = path.parent().unwrap_or(Path::new("."));
    let tmp = path.with_extension("new");
    match std::fs::remove_file(&tmp) {
        Err(e) if e.kind() != std::io::ErrorKind::NotFound => return Err(e),
        _ => {}
    }
    let mut f = std::fs::OpenOptions::new().write(true).create_new(true).mode(0o600).open(&tmp)?;
    f.write_all(bytes)?;
    f.sync_all()?;
    std::fs::rename(&tmp, path)?;
    std::fs::File::open(dir)?.sync_all()
}

/// Remove every key: the way out of a forgotten passcode. The computers keep
/// listing this phone until it is revoked there, but nothing can use the key.
pub fn erase(dir: &Path) -> Result<(), VaultError> {
    match std::fs::remove_file(file(dir)) {
        Err(e) if e.kind() != std::io::ErrorKind::NotFound => return Err(e.into()),
        _ => {}
    }
    Tries::clear(dir);
    Ok(())
}

/// Wrong passcodes in a row. This slows down somebody holding the phone; it
/// does nothing about a copied file, which is what the passcode's length and
/// Argon2 are for.
#[derive(Default, Serialize, Deserialize)]
struct Tries {
    wrong: u32,
    last_ms: u64,
}

impl Tries {
    const FREE: u32 = 5;

    fn path(dir: &Path) -> PathBuf {
        dir.join("tries.json")
    }

    fn load(dir: &Path) -> Tries {
        std::fs::read(Self::path(dir)).ok().and_then(|b| serde_json::from_slice(&b).ok()).unwrap_or_default()
    }

    /// Seconds left to wait: 30 s after five, doubling to a quarter hour.
    fn wait(&self, now: u64) -> Option<u64> {
        let over = self.wrong.checked_sub(Self::FREE)?;
        let hold = (30u64 << over.min(5)).min(900) * 1000;
        // A clock set back makes the wait start again, not end. Setting it
        // forward does end it, and takes an administrator.
        let since = now.saturating_sub(self.last_ms);
        (since < hold).then(|| (hold - since).div_ceil(1000))
    }

    fn count(&mut self, dir: &Path, now: u64) -> Result<(), VaultError> {
        self.wrong = self.wrong.saturating_add(1);
        self.last_ms = now;
        let bytes = serde_json::to_vec(self).map_err(|e| VaultError::Io(e.to_string()))?;
        Ok(write_private(&Self::path(dir), &bytes)?)
    }

    fn clear(dir: &Path) {
        // Best effort: a count that stays only makes the owner wait.
        let _ = std::fs::remove_file(Self::path(dir));
    }
}

/// Whether the phone's own screen lock says locked: the file the phone shell
/// writes for `rime-remoted`, read by its rules (contract §2.16). Anything
/// there that is not a plain private file saying `false` counts as locked.
/// No file at all is not a lock: nothing has said so, and the passcode still
/// stands in the way.
pub fn phone_locked(runtime: &Path) -> bool {
    use std::io::Read;
    let path = runtime.join("rime-remote/lock.json");
    let f = std::fs::OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK).open(path);
    let f = match f {
        Ok(f) => f,
        Err(e) => return e.kind() != std::io::ErrorKind::NotFound,
    };
    let Ok(m) = f.metadata() else { return true };
    if !m.is_file() || m.uid() != rime_agent_core::paths::uid() || m.mode() & 0o022 != 0 {
        return true;
    }
    let mut text = String::new();
    if f.take(4096).read_to_string(&mut text).is_err() {
        return true;
    }
    serde_json::from_str::<serde_json::Value>(&text).map_or(true, |v| v["locked"] != false)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;

    struct Dir(PathBuf);
    impl Dir {
        fn new(name: &str) -> Dir {
            let d = std::env::temp_dir().join(format!("rime-computers-{name}-{}", std::process::id()));
            let _ = std::fs::remove_dir_all(&d);
            Dir(d)
        }
    }
    impl Drop for Dir {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    fn one() -> Computer {
        Computer::new("c1".into(), "desk-of-mine".into(), "k".into(), &[7; 32], vec!["10.0.0.2:7443".into()], None)
    }

    #[test]
    fn what_is_saved_comes_back_with_the_passcode_and_only_with_it() {
        let d = Dir::new("roundtrip");
        let mut v = Vault::create(&d.0, "correct horse").expect("create");
        v.computers.push(one());
        v.save().expect("save");
        assert_eq!(Vault::open(&d.0, "correct horsf", 0).err(), Some(VaultError::Wrong));
        let v = Vault::open(&d.0, "correct horse", 0).expect("open");
        assert_eq!(v.computers[0].name, "desk-of-mine");
        assert_eq!(*v.computers[0].secret().expect("secret"), [7; 32]);
        // Nothing in the file names the computer or holds its key in clear.
        let raw = std::fs::read_to_string(file(&d.0)).expect("read");
        assert!(!raw.contains("desk") && !raw.contains(&rime_remote_core::b64_encode(&[7; 32])), "{raw}");
        assert_eq!(std::fs::metadata(file(&d.0)).expect("stat").permissions().mode() & 0o777, 0o600);
        assert_eq!(std::fs::metadata(&d.0).expect("stat").permissions().mode() & 0o777, 0o700);
    }

    #[test]
    fn a_changed_file_does_not_open_and_a_weakened_one_is_refused() {
        let d = Dir::new("tamper");
        Vault::create(&d.0, "correct horse").expect("create");
        let raw = std::fs::read_to_string(file(&d.0)).expect("read");
        let mut v: serde_json::Value = serde_json::from_str(&raw).expect("json");
        v["cost"]["passes"] = 4.into();
        std::fs::write(file(&d.0), v.to_string()).expect("write");
        assert_eq!(Vault::open(&d.0, "correct horse", 0).err(), Some(VaultError::Wrong));
        for (k, n) in [("mem_kib", 8u64), ("mem_kib", 4_000_000), ("passes", 1), ("lanes", 200)] {
            let mut v: serde_json::Value = serde_json::from_str(&raw).expect("json");
            v["cost"][k] = n.into();
            std::fs::write(file(&d.0), v.to_string()).expect("write");
            assert!(matches!(Vault::open(&d.0, "correct horse", 0), Err(VaultError::Broken(_))), "{k}={n}");
        }
    }

    #[test]
    fn a_short_passcode_is_refused_and_a_vault_is_never_made_over_another() {
        let d = Dir::new("short");
        assert_eq!(Vault::create(&d.0, "1234567").err(), Some(VaultError::TooShort));
        assert!(!exists(&d.0));
        Vault::create(&d.0, "12345678").expect("create");
        assert!(matches!(Vault::create(&d.0, "87654321"), Err(VaultError::Broken(_))));
        Vault::open(&d.0, "12345678", 0).expect("still the first one");
    }

    #[test]
    fn the_passcode_can_be_changed_by_somebody_who_knows_it() {
        let d = Dir::new("change");
        let mut v = Vault::create(&d.0, "first passcode").expect("create");
        v.computers.push(one());
        assert_eq!(v.change("not it at all", "second passcode"), Err(VaultError::Wrong));
        v.change("first passcode", "second passcode").expect("change");
        assert_eq!(Vault::open(&d.0, "first passcode", 0).err(), Some(VaultError::Wrong));
        assert_eq!(Vault::open(&d.0, "second passcode", 0).expect("open").computers.len(), 1);
    }

    #[test]
    fn wrong_passcodes_have_to_wait_even_after_a_restart_or_a_changed_clock() {
        let d = Dir::new("tries");
        Vault::create(&d.0, "correct horse").expect("create");
        let now = 1_000_000;
        for _ in 0..5 {
            assert_eq!(Vault::open(&d.0, "guess guess", now).err(), Some(VaultError::Wrong));
        }
        assert_eq!(Vault::open(&d.0, "correct horse", now).err(), Some(VaultError::Wait(30)));
        assert_eq!(Vault::open(&d.0, "correct horse", 5).err(), Some(VaultError::Wait(30)));
        assert_eq!(Vault::open(&d.0, "guess guess", now + 30_000).err(), Some(VaultError::Wrong));
        assert_eq!(Vault::open(&d.0, "correct horse", now + 60_000).err(), Some(VaultError::Wait(30)));
        Vault::open(&d.0, "correct horse", now + 90_000).expect("open");
        assert_eq!(Vault::open(&d.0, "guess guess", now).err(), Some(VaultError::Wrong), "and the count starts again");
    }

    #[test]
    fn the_phones_lock_file_is_believed_only_when_it_is_what_the_shell_writes() {
        let d = Dir::new("lock");
        assert!(!phone_locked(&d.0), "nothing has said locked");
        let dir = d.0.join("rime-remote");
        std::fs::create_dir_all(&dir).expect("mkdir");
        let f = dir.join("lock.json");
        let put = |text: &str, mode: u32| {
            std::fs::write(&f, text).expect("write");
            std::fs::set_permissions(&f, std::fs::Permissions::from_mode(mode)).expect("chmod");
        };
        put(r#"{"locked":false}"#, 0o600);
        assert!(!phone_locked(&d.0));
        for (text, mode) in [(r#"{"locked":true}"#, 0o600), ("", 0o600), ("{}", 0o600), (r#"{"locked":false}"#, 0o622)] {
            put(text, mode);
            assert!(phone_locked(&d.0), "{text} {mode:o}");
        }
        std::fs::remove_file(&f).expect("rm");
        std::os::unix::fs::symlink("/dev/null", &f).expect("symlink");
        assert!(phone_locked(&d.0));
    }
}
