//! `rime anticheat enable` and `rime anticheat disable` (docs/nixos/anticheat.md, "Opting in"): the anti-cheat game
//! kernel entry is the catalogue feature `anticheat`, off unless the machine opts in.
//!
//! Enable: root; Gaming already switched on (the release builds the entry only with it, `requires`); the disk must
//! hold the floor of exactly the system the switches then select (nix/release/floors.nix), and the boot filesystem
//! two game entries (this system's and the next update's: the hook keeps the current and the booted generation's)
//! above the hook's free-space floor. Then what enrolling the vendor's certificate trusts is printed, the switch file
//! is written and the running release installs the system with it (update::install_running_release: the channel is
//! not read). Disable: the switch file goes and the running release installs the system without it; the next menu
//! has no game entry, and a pending one-shot start of it is cleared by the boot hook (rime-boot clear_stale_oneshot).
//!
//! A machine that never runs `enable` downloads nothing of it and its boot menu has no game entry.

use std::path::Path;

use super::desktop::{floor_refusal, left_out};
use super::pkg::{read_list, write_list, Catalogue, Feature};
use super::update::{install_running_release, SameRelease};
use super::variant;

pub const FEATURE: &str = "anticheat";
/// The boot hook's default free-space floor on the boot filesystem (nix/modules/boot.nix rime.boot.reserveMiB).
const BOOT_RESERVE: u64 = 32 * 1024 * 1024;
/// Where the boot hook writes kernels and initrds (rime.boot.mountPoint's default).
const BOOT_DIR: &str = "/boot";

/// What enrolling the vendor certificate trusts, said before any command that enrols it (the helper prints the same
/// text: nix/pkgs/rime-anticheat TRUST).
pub const TRUST: &str = "Enrolling Universal Blue's kernel certificate as a Machine Owner Key makes everything \
Universal Blue signs with that key trusted under Secure Boot on this machine, not only this game kernel: any kernel \
image they have signed, including old ones with known vulnerabilities, will boot, and any module they have signed \
will load into Rime's own kernel in the default entry too. Rime cannot revoke it. Only you can remove it: sudo \
mokutil --delete with the certificate file it was enrolled from, confirmed in MokManager at the next start.";

/// Where `disable` keeps a copy of the vendor certificate, so the user can still remove the key with mokutil after
/// the system without the entry (and without /etc/rime/anticheat) is installed.
const KEPT_CERT: &str = "/var/lib/rime/anticheat/ub-kernel-signing.der";
const CERT: &str = "/etc/rime/anticheat/ub-kernel-signing.der";
/// The same file in the system the next start boots: `enable` installs a system with a new kernel, which waits for
/// that start, so until then the certificate is only there.
const NEXT_CERT: &str = "/nix/var/nix/profiles/system/etc/rime/anticheat/ub-kernel-signing.der";

/// The downgrade guard installs nothing older than the newest installed release, so nothing can be switched on or
/// off on a machine behind it (desktop::newest_first, for this verb).
fn newest_first(behind: Option<(String, String)>, verb: &str) -> Result<(), String> {
    match behind {
        None => Ok(()),
        Some((running, newest)) => Err(format!(
            "this machine is running {running}, older than the newest release it has installed ({newest}). Restart \
             into {newest}, or run `sudo rime update` (and restart if it asks), then run `sudo rime anticheat {verb}` \
             again. Nothing was changed."
        )),
    }
}

fn say(msg: impl AsRef<str>) {
    eprintln!("rime: {}", msg.as_ref());
}

fn base() -> String {
    super::Config::load().map(|c| c.variant).unwrap_or_else(|_| "plain".to_string())
}

/// Free bytes on the filesystem holding `path` (what an unprivileged writer may use).
fn fs_free(path: &str) -> Option<u64> {
    let c = std::ffi::CString::new(path).ok()?;
    let mut s: libc::statvfs = unsafe { std::mem::zeroed() };
    // SAFETY: statvfs into a zeroed struct we own.
    if unsafe { libc::statvfs(c.as_ptr(), &mut s) } != 0 {
        return None;
    }
    Some(s.f_bavail as u64 * s.f_frsize as u64)
}

/// Why the boot filesystem cannot take the game entry: two entries' files (`entry_bytes` each, the catalogue's
/// measured figure) above the hook's floor must fit in what is free now. `None`: they fit, or nothing is known.
pub fn boot_refusal(entry_bytes: Option<u64>, free: Option<u64>) -> Option<String> {
    let (entry, free) = (entry_bytes?, free?);
    let need = 2 * entry + BOOT_RESERVE;
    const MB: f64 = 1_000_000.0;
    (free < need).then(|| {
        format!(
            "the boot filesystem ({BOOT_DIR}) has {:.0} MB free, and the game entry needs {:.0} MB there: its kernel \
             and initrd ({:.0} MB) for this system and again for the next update, above the boot hook's {:.0} MB \
             floor. Nothing was changed.",
            free as f64 / MB,
            need as f64 / MB,
            entry as f64 / MB,
            BOOT_RESERVE as f64 / MB
        )
    })
}

/// Everything `enable` decides before it writes the switch: the feature exists in this release's catalogue, Gaming
/// is switched on (`on`), the disk floor of exactly the system it then selects, and the boot filesystem.
pub fn check_enable<'a>(
    cat: &'a Catalogue,
    base: &str,
    on: &[String],
    fs_bytes: Option<u64>,
    boot_free: Option<u64>,
) -> Result<&'a Feature, String> {
    let f = cat.features.get(FEATURE).ok_or_else(|| {
        "this release has no anti-cheat game entry (its catalogue has no 'anticheat' feature). Nothing was changed."
            .to_string()
    })?;
    if !f.offered && !f.in_system {
        return Err(NOT_OFFERED.to_string());
    }
    if let Some(missing) = f.requires.iter().find(|r| !on.iter().any(|o| o == *r)) {
        let title = cat.features.get(missing).map_or(missing.as_str(), |m| m.title.as_str());
        return Err(format!(
            "the anti-cheat game entry needs {title} switched on for this machine first (`sudo rime install steam` \
             for Gaming). Nothing was changed."
        ));
    }
    if let Some(why) = fs_bytes.and_then(|size| floor_refusal(cat, base, on, FEATURE, size)) {
        return Err(why);
    }
    if let Some(why) = boot_refusal(f.boot_bytes, boot_free) {
        return Err(why);
    }
    Ok(f)
}

/// What `enable` says once the running release installed what it could.
/// Why `enable` refuses when this system's catalogue does not offer the entry (its release does not build it).
pub const NOT_OFFERED: &str = "this release does not publish the anti-cheat game entry (its catalogue does not offer \
     it), so there is nothing to install. Nothing was changed.";

pub fn enable_message(done: &SameRelease, left_out: bool, switch: &Path) -> String {
    let later = format!(
        "selected for this machine ({}): `sudo rime update` installs it as soon as Rime's release offers a system \
         with it and the other features switched on here",
        switch.display()
    );
    match done {
        SameRelease::NewerStaged(r) => format!(
            "the anti-cheat game entry is not installed: this machine runs an older release than {r}, the newest it \
             has installed. It stays selected, and once this machine runs {r}, `sudo rime update` installs it."
        ),
        _ if left_out => format!("the anti-cheat game entry is not installed: {later}"),
        SameRelease::Live | SameRelease::NextBoot => "the anti-cheat game entry is installed. `rime anticheat \
             status` says whether it can start on this machine; `sudo rime anticheat boot-once` starts it at the next \
             restart."
            .to_string(),
        SameRelease::NotInRelease => later,
    }
}

pub fn enable(cat: &Catalogue) -> Result<(), String> {
    newest_first(super::update::behind_newest_here(), "enable")?;
    if crate::ops::effective_uid() != Some(0) {
        return Err("enabling the anti-cheat game entry changes the system: `sudo rime anticheat enable`".into());
    }
    let on = variant::switched_on(Some(cat));
    let f = check_enable(cat, &base(), &on, variant::fs_size("/nix/store"), fs_free(BOOT_DIR))?;
    // Before anything is written: the step after this one may be enrolling a certificate, and this is what it means.
    say("under Secure Boot the game entry starts only once Universal Blue's kernel certificate is enrolled.");
    say(TRUST);
    let path = Path::new(&f.switch);
    write_list(path, &[FEATURE.to_string()], false)?;
    say("the anti-cheat game entry is switched on for this machine; installing it from the release this machine runs");
    let (done, waiting) = install_running_release(false).map_err(|e| {
        format!(
            "{e}\nThe anti-cheat game entry stays switched on for this machine ({}): `sudo rime update` installs it, \
             and `sudo rime anticheat disable` switches it off again.",
            path.display()
        )
    })?;
    say(enable_message(&done, left_out(&waiting, FEATURE), path));
    Ok(())
}

/// The certificate leaves /etc with the entry; a key enrolled from it can only be removed with the file, so a copy
/// goes to /var before the switch does. None: there is no certificate in /etc (the running system has no entry).
pub fn keep_certificate() -> Option<bool> {
    std::fs::read(CERT).or_else(|_| std::fs::read(NEXT_CERT)).ok().map(|der| {
        let p = Path::new(KEPT_CERT);
        p.parent().map(std::fs::create_dir_all);
        std::fs::write(p, der).is_ok()
    })
}

pub fn warn_if_not_kept(kept: Option<bool>) {
    if kept == Some(false) {
        say(format!(
            "could not keep a copy of Universal Blue's certificate in {KEPT_CERT}: if you enrolled it, copy {CERT} \
             from an older generation before removing it with sudo mokutil --delete"
        ));
    }
}

pub fn disable(cat: &Catalogue) -> Result<(), String> {
    newest_first(super::update::behind_newest_here(), "disable")?;
    if crate::ops::effective_uid() != Some(0) {
        return Err("disabling the anti-cheat game entry changes the system: `sudo rime anticheat disable`".into());
    }
    let f = cat.features.get(FEATURE).ok_or("this release has no anti-cheat game entry: nothing to disable")?;
    let path = Path::new(&f.switch);
    if read_list(path).is_empty() && !f.in_system {
        say("the anti-cheat game entry is not enabled on this machine; nothing was changed");
        return Ok(());
    }
    let kept = keep_certificate();
    write_list(path, &[], true)?;
    let done = install_running_release(false)
        .map_err(|e| {
            format!(
                "{e}\nThe anti-cheat game entry is switched off for this machine ({} is gone), but the system \
                 without it is not installed yet: `sudo rime update` installs it.",
                path.display()
            )
        })?
        .0;
    say(match done {
        SameRelease::Live | SameRelease::NextBoot => {
            "the anti-cheat game entry is removed from the boot menu; a pending boot-once of it is cleared".to_string()
        }
        SameRelease::NotInRelease => "the anti-cheat game entry is switched off for this machine".to_string(),
        SameRelease::NewerStaged(r) => format!(
            "the anti-cheat game entry is switched off; once this machine runs {r}, `sudo rime update` installs it \
             without the entry"
        ),
    });
    warn_if_not_kept(kept);
    if kept == Some(true) {
        say(format!(
            "a Machine Owner Key you enrolled for it stays enrolled, and trusted, until you remove it: sudo mokutil \
             --delete {KEPT_CERT}, then confirm it in MokManager at the next start"
        ));
    }
    Ok(())
}

/// `rime anticheat status` on a machine without the helper (not enabled): what enabling needs.
pub fn status_not_enabled(cat: Option<&Catalogue>) -> String {
    let Some(cat) = cat else {
        return "the anti-cheat game entry is not enabled (no catalogue on this system)".into();
    };
    let Some(f) = cat.features.get(FEATURE) else {
        return "this release has no anti-cheat game entry".into();
    };
    if !f.offered && !f.in_system {
        return "the anti-cheat game entry is not enabled: this release does not publish it".into();
    }
    if !read_list(Path::new(&f.switch)).is_empty() {
        return "the anti-cheat game entry is selected for this machine but not installed: `sudo rime update` \
                installs it when Rime's release offers it"
            .into();
    }
    "the anti-cheat game entry is not enabled. `sudo rime anticheat enable` adds it (needs Gaming switched on); a \
     machine that does not enable it downloads nothing of it"
        .into()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cat() -> Catalogue {
        let mut c = Catalogue::parse(
            r#"{
              "schema": 1, "flathub_remote": "flathub", "switch_dir": "/var/lib/rime/switch",
              "apps_profile": "/nix/var/nix/profiles/rime-apps", "outs_file": "/var/lib/rime/nix/catalogue-outs.json",
              "features": {
                "gaming": {"title": "Gaming", "offered": true, "in_system": false, "unit": "rime-feature@gaming.target",
                           "switch": "/x/rime-feature@gaming.target.on"},
                "anticheat": {"title": "Anti-cheat game kernel", "offered": true, "in_system": false,
                              "unit": "rime-feature@anticheat.target", "switch": "/x/rime-feature@anticheat.target.on",
                              "requires": ["gaming"], "boot_bytes": 60000000}
              },
              "entries": {}
            }"#,
        )
        .expect("parses");
        c.floors.insert("plain-anticheat-gaming".into(), variant::Floor { disk_gb: 21, store_bytes: 19_000_000_000 });
        c
    }

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    #[test]
    fn enable_needs_gaming_switched_on() {
        let c = cat();
        let e = check_enable(&c, "plain", &[], None, None).unwrap_err();
        assert!(e.contains("needs Gaming switched on") && e.contains("Nothing was changed"), "{e}");
        assert!(check_enable(&c, "plain", &s(&["gaming"]), None, None).is_ok());
    }

    #[test]
    fn enable_refuses_a_disk_below_the_opted_in_floor() {
        let c = cat();
        let e = check_enable(&c, "plain", &s(&["gaming"]), Some(18_999_999_999), None).unwrap_err();
        assert!(e.contains("at least 21 GB"), "{e}");
        assert!(check_enable(&c, "plain", &s(&["gaming"]), Some(19_000_000_000), None).is_ok());
    }

    #[test]
    fn enable_refuses_a_boot_filesystem_that_cannot_hold_two_game_entries() {
        let c = cat();
        let need = 2 * 60_000_000 + 32 * 1024 * 1024;
        let e = check_enable(&c, "plain", &s(&["gaming"]), None, Some(need - 1)).unwrap_err();
        assert!(e.contains("boot filesystem") && e.contains("next update"), "{e}");
        assert!(check_enable(&c, "plain", &s(&["gaming"]), None, Some(need)).is_ok());
    }

    #[test]
    fn a_release_without_the_feature_is_refused_by_name() {
        let mut c = cat();
        c.features.remove(FEATURE);
        let e = check_enable(&c, "plain", &s(&["gaming"]), None, None).unwrap_err();
        assert!(e.contains("no anti-cheat game entry"), "{e}");
    }

    #[test]
    fn the_trust_statement_names_what_enrolling_trusts_and_how_to_undo_it() {
        for needle in ["everything", "old ones with known vulnerabilities", "Rime's own kernel in the default entry",
                       "Rime cannot revoke it", "mokutil --delete"] {
            assert!(TRUST.contains(needle), "{needle}");
        }
    }

    #[test]
    fn without_gaming_the_switch_waits_and_the_machine_keeps_a_released_system() {
        // A switch left on without Gaming (`rime remove steam` clears it, pkg::clear_dependents, but a switch file can
        // still be written by hand): the release has no plain-anticheat, so the update picks plain and the switch
        // waits (variant::choose, the largest subset the release has); nothing unbuilt is chosen.
        let has = |v: &str| ["plain", "plain-gaming", "plain-anticheat-gaming"].contains(&v);
        let c = variant::choose("plain", &s(&["anticheat"]), has).expect("a released system");
        assert_eq!(c.chosen, "plain");
        assert_eq!(c.waiting, s(&["anticheat"]));
        let c = variant::choose("plain", &s(&["anticheat", "gaming"]), has).expect("a released system");
        assert_eq!(c.chosen, "plain-anticheat-gaming");
    }

    #[test]
    fn switching_gaming_off_switches_the_entry_off_too() {
        // `rime remove steam` takes the last name out of Gaming's switch: the anti-cheat switch goes with it, so Gaming
        // coming back does not bring the entry back without `enable` (and its trust statement) again.
        let dir = std::env::temp_dir().join(format!("rime-anticheat-deps-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let mut c = cat();
        for f in c.features.values_mut() {
            f.switch = f.switch.replacen("/x", &dir.display().to_string(), 1);
        }
        let on = dir.join("rime-feature@anticheat.target.on");
        let gaming = dir.join("rime-feature@gaming.target.on");
        std::fs::write(&on, "anticheat\n").unwrap();
        std::fs::write(&gaming, "steam\nheroic\n").unwrap();
        assert!(super::super::pkg::clear_dependents(&c, "virtualization").unwrap().is_empty());
        assert!(on.exists(), "a feature the entry does not need leaves it alone");
        // The path `rime remove` takes: Gaming stays on while another name holds it ...
        super::super::pkg::deselect_feature(&c, "steam", "gaming").unwrap();
        assert!(gaming.exists() && on.exists(), "Gaming is still on for heroic: the entry stays");
        // ... and the last name out switches Gaming off, and the entry with it.
        super::super::pkg::deselect_feature(&c, "heroic", "gaming").unwrap();
        assert!(!gaming.exists(), "Gaming is switched off");
        assert!(!on.exists(), "the entry's switch is gone with Gaming's");
        std::fs::write(&on, "anticheat\n").unwrap();
        let cleared = super::super::pkg::clear_dependents(&c, "gaming").unwrap();
        assert_eq!(cleared, vec![("anticheat".to_string(), "Anti-cheat game kernel".to_string())]);
        assert!(!on.exists(), "the entry's switch is gone");
        assert!(super::super::pkg::clear_dependents(&c, "gaming").unwrap().is_empty(), "nothing left to clear");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn enable_refuses_while_the_entry_is_not_offered() {
        let mut c = cat();
        c.features.get_mut(FEATURE).unwrap().offered = false;
        let e = check_enable(&c, "plain", &s(&["gaming"]), None, None).unwrap_err();
        assert!(e.contains("does not publish") && e.contains("Nothing was changed"), "{e}");
        assert!(status_not_enabled(Some(&c)).contains("does not publish"));
    }

    #[test]
    fn a_release_that_leaves_it_out_says_so() {
        let p = Path::new("/x/rime-feature@anticheat.target.on");
        assert!(enable_message(&SameRelease::Live, true, p).contains("is not installed"));
        assert!(enable_message(&SameRelease::NextBoot, false, p).contains("is installed"));
        assert!(enable_message(&SameRelease::NotInRelease, false, p).contains("sudo rime update"));
    }
}
