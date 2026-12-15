//! `rime install <desktop>` and `rime remove <desktop>` (docs/nixos/desktops.md §5): GNOME, KDE Plasma and COSMIC
//! beside Rime's own sessions, in any combination, installed from the release this machine already runs.
//!
//! Install: root; the disk must hold the floor of exactly the system the switches then select
//! (nix/release/floors.nix); the switch file is written; then the running release installs the system with it and
//! every other switched-on desktop (update::install_running_release: the channel is not read, so nothing newer comes
//! with it). A release without that system keeps the switch and says `sudo rime update` brings it later; so does one
//! whose closest system leaves this desktop out.
//!
//! Remove: the switch file goes, the running release installs the system without it and with every other desktop
//! still switched on. User files stay.
//!
//! Either way, while a session of ANY of these desktops is open (or the sessions cannot be read) the new system is
//! installed for the next restart, not switched to: stopping the removed desktop's services would end its session,
//! and switching the system under a GNOME, Plasma or COSMIC session is not proven to leave that session working.
//! Rime's own sessions do not hold it back.

use std::collections::BTreeMap;
use std::path::Path;

use rimed_core::live::SessionState;

use super::pkg::{edit_list, read_list, write_list, Catalogue, Feature};
use super::update::{install_running_release, SameRelease};
use super::variant;

fn say(msg: impl AsRef<str>) {
    eprintln!("rime: {}", msg.as_ref());
}

/// The floor of exactly the system `feature` plus the switches already on select, against the filesystem holding
/// /nix (`fs_bytes`). `None`: it fits, or no floor is recorded for that system (the release has none to install).
pub fn floor_refusal(cat: &Catalogue, base: &str, on: &[String], feature: &str, fs_bytes: u64) -> Option<String> {
    let title = cat.features.get(feature).map_or(feature, |f| f.title.as_str());
    let mut want: Vec<String> = on.to_vec();
    want.push(feature.to_string());
    want.sort_unstable();
    want.dedup();
    let floor = cat.floors.get(&variant::name(base, &want))?;
    variant::floor_refusal(title, floor, fs_bytes)
}

/// An open session of this desktop (logind `Desktop` is one of its session ids).
pub fn open_session<'a>(f: &Feature, sessions: &'a [SessionState]) -> Option<&'a SessionState> {
    sessions.iter().find(|s| f.session_ids.iter().any(|id| id.eq_ignore_ascii_case(&s.desktop)))
}

/// Why `rime install` / `rime remove` of a desktop installs for the next restart instead of switching now: an open
/// session of any desktop in the catalogue (GNOME, Plasma, COSMIC), or sessions that could not be read. `None`: only
/// Rime's own sessions, or none, are open.
pub fn waits_for_restart(cat: &Catalogue, sessions: &Result<Vec<SessionState>, String>) -> Option<String> {
    let sessions = match sessions {
        Ok(s) => s,
        Err(e) => return Some(format!("the open sessions could not be read ({e})")),
    };
    cat.features.iter().filter(|(id, _)| cat.is_desktop(id)).find_map(|(_, d)| {
        open_session(d, sessions).map(|s| format!("{}'s {} session is open", s.user, d.title))
    })
}

/// `waits_for_restart` for an update, where the catalogue may be missing: with no catalogue readable on either side
/// nothing says which sessions are desktops, so the update waits. `sessions` is read only when there is a catalogue.
pub fn waits_with(cat: Option<&Catalogue>, sessions: impl FnOnce() -> Result<Vec<SessionState>, String>) -> Option<String> {
    match cat {
        Some(c) => waits_for_restart(c, &sessions()),
        None => Some("no catalogue could be read to tell which sessions are desktops".into()),
    }
}

/// The catalogue a system was built with: `file` is its /etc/rime/catalogue.json. `Ok(None)`: it was built without
/// one, so it carries no desktop.
pub fn catalogue_of(file: &Path) -> Result<Option<Catalogue>, String> {
    match std::fs::read_to_string(file) {
        Ok(text) => Catalogue::parse(&text).map(Some).map_err(|e| format!("{}: {e}", file.display())),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(format!("{}: {e}", file.display())),
    }
}

/// The desktops a system carries (its catalogue's `in_system`), as id → title.
pub fn carried(cat: Option<&Catalogue>) -> BTreeMap<String, String> {
    cat.map(|c| {
        c.features
            .iter()
            .filter(|(id, f)| c.is_desktop(id) && f.in_system)
            .map(|(id, f)| (id.clone(), f.title.clone()))
            .collect()
    })
    .unwrap_or_default()
}

/// What an update from the system carrying `running` to the one carrying `target` does to its desktops, in words
/// ("removes GNOME", "adds COSMIC and removes GNOME"). `None`: the same desktops.
pub fn desktop_change(running: &BTreeMap<String, String>, target: &BTreeMap<String, String>) -> Option<String> {
    let titles = |a: &BTreeMap<String, String>, b: &BTreeMap<String, String>| {
        a.iter().filter(|(id, _)| !b.contains_key(*id)).map(|(_, t)| t.as_str()).collect::<Vec<_>>().join(" and ")
    };
    let (added, removed) = (titles(target, running), titles(running, target));
    match (added.is_empty(), removed.is_empty()) {
        (true, true) => None,
        (false, true) => Some(format!("adds {added}")),
        (true, false) => Some(format!("removes {removed}")),
        (false, false) => Some(format!("adds {added} and removes {removed}")),
    }
}

/// Why `rime update` installs for the next restart instead of switching the running system: the update changes the
/// desktops the system carries (`change`) while a session of one is open, or the sessions cannot be read (`wait`,
/// [`waits_for_restart`], asked only when the desktops change). The rule `rime install` and `rime remove` follow,
/// kept by the update that comes after them: removing a desktop while logged in to Plasma installs the system
/// without it for the next restart, and a plain `sudo rime update` (or the Update button) must not then switch to it
/// under the session. An update that keeps the desktops is not held back.
pub fn update_waits(change: Option<String>, wait: impl FnOnce() -> Option<String>) -> Option<String> {
    let change = change?;
    wait().map(|why| format!("{why} and this update {change}"))
}

/// Whether the system the release chose leaves this desktop out (`waiting`: the switched-on features it lacks).
pub fn left_out(waiting: &[String], feature: &str) -> bool {
    waiting.iter().any(|w| w == feature)
}

/// Everything `rime install <desktop>` decides before it writes the switch: the feature, and the disk floor of exactly
/// the system it then selects with the switches already `on`. Any number of desktops may be on together.
pub fn check_install<'a>(
    cat: &'a Catalogue,
    feature: &str,
    base: &str,
    on: &[String],
    fs_bytes: Option<u64>,
) -> Result<&'a Feature, String> {
    let f = cat.features.get(feature).ok_or_else(|| format!("the catalogue describes no feature '{feature}'"))?;
    if let Some(size) = fs_bytes {
        if let Some(why) = floor_refusal(cat, base, on, feature, size) {
            return Err(why);
        }
    }
    Ok(f)
}

fn base() -> String {
    super::Config::load().map(|c| c.variant).unwrap_or_else(|_| "plain".to_string())
}

/// The refusal on a machine running an older release than the newest it has installed (`behind`: the running
/// release and that one, update::behind_newest): a newer release waiting for the restart, a machine rolled back, or
/// an older generation started from the boot menu. The downgrade guard installs nothing older than the newest
/// installed release, so a desktop could not be added or removed there: nothing is switched or installed, and the
/// way forward is said. Lifting this needs a deliberate change to the downgrade guard, not an exception here.
pub fn newest_first(behind: Option<(String, String)>, verb: &str, name: &str) -> Result<(), String> {
    match behind {
        None => Ok(()),
        Some((running, newest)) => Err(format!(
            "this machine is running {running}, older than the newest release it has installed ({newest}). Desktops \
             can only be added or removed on the newest installed release: restart into {newest}, or run \
             `sudo rime update` (and restart if it asks), then run `sudo rime {verb} {name}` again. Nothing was changed."
        )),
    }
}

pub fn install(cat: &Catalogue, name: &str, feature: &str) -> Result<(), String> {
    install_with(cat, name, feature, super::update::behind_newest_here)
}

/// `install`, with the question "is this machine behind its newest installed release?" passed in, so a test can
/// answer it.
fn install_with(
    cat: &Catalogue,
    name: &str,
    feature: &str,
    behind: impl FnOnce() -> Option<(String, String)>,
) -> Result<(), String> {
    // First, before the switch file: on a machine behind its newest release nothing below could install anything.
    newest_first(behind(), "install", name)?;
    if crate::ops::effective_uid() != Some(0) {
        return Err(format!("installing a desktop changes the system: `sudo rime install {name}`"));
    }
    let on = variant::switched_on(Some(cat));
    let f = check_install(cat, feature, &base(), &on, variant::fs_size("/nix/store"))?;
    let path = Path::new(&f.switch);
    write_list(path, &edit_list(&read_list(path), &[name.to_string()], &[]), false)?;
    say(format!("{} is switched on for this machine; installing it from the release this machine runs", f.title));
    let wait = waits_for_restart(cat, &crate::live::sessions());
    if let Some(why) = &wait {
        // Not "installed for the next restart": after a remove that waits, the system chosen here is the one running.
        say(format!("{why}, so the running system is not switched for {}", f.title));
    }
    let (done, waiting) = install_running_release(wait.is_some())?;
    say(install_message(&f.title, path, &done, left_out(&waiting, feature)));
    Ok(())
}

/// What `rime install <desktop>` says once the running release installed what it could. `left_out`: the system
/// installed does not carry this desktop (the release builds none with it and the other switches), so whatever
/// changed, the desktop is not installed and the user is told so.
pub fn install_message(title: &str, switch: &Path, done: &SameRelease, left_out: bool) -> String {
    let later = format!(
        "selected for this machine ({}): `sudo rime update` installs the system that carries it as soon as Rime's \
         release offers one for this machine",
        switch.display()
    );
    match done {
        // newest_first refused this before anything changed; this is a newer release installed in between.
        SameRelease::NewerStaged(r) => format!(
            "{title} is not installed: this machine runs an older release than {r}, the newest it has installed. It \
             stays selected for this machine, and once this machine runs {r}, `sudo rime update` installs it."
        ),
        _ if left_out => format!("{title} is not installed: this release has no system with it and the other \
                                  features switched on for this machine. {later}"),
        SameRelease::Live => format!("{title} is installed. Log out and choose {title} at the login screen."),
        SameRelease::NextBoot => {
            format!("{title} is installed for the next restart. Restart, then choose {title} at the login screen.")
        }
        SameRelease::NotInRelease => later,
    }
}

pub fn remove(cat: &Catalogue, name: &str, feature: &str) -> Result<(), String> {
    remove_with(cat, name, feature, super::update::behind_newest_here)
}

/// `remove`, with the behind-the-newest question passed in (install_with).
fn remove_with(
    cat: &Catalogue,
    name: &str,
    feature: &str,
    behind: impl FnOnce() -> Option<(String, String)>,
) -> Result<(), String> {
    newest_first(behind(), "remove", name)?;
    if crate::ops::effective_uid() != Some(0) {
        return Err(format!("removing a desktop changes the system: `sudo rime remove {name}`"));
    }
    let f = cat.features.get(feature).ok_or_else(|| format!("the catalogue describes no feature '{feature}'"))?;
    let path = Path::new(&f.switch);
    // Every name for this desktop goes: the desktop is one switch, whichever alias put it there.
    write_list(path, &[], true)?;
    let wait = waits_for_restart(cat, &crate::live::sessions());
    if let Some(why) = &wait {
        say(format!("{why}, so {} is removed at the next restart (the session keeps the system it runs on)", f.title));
    }
    let done = install_running_release(wait.is_some())?.0;
    say("your files, and the settings this desktop kept in your home folder, are kept");
    // Last, so it is the line a caller showing one line (Settings → Desktops) shows.
    say(remove_message(&f.title, &done));
    Ok(())
}

/// What `rime remove <desktop>` says once the running release installed the system without it.
pub fn remove_message(title: &str, done: &SameRelease) -> String {
    match done {
        SameRelease::Live => format!("{title} is removed."),
        SameRelease::NextBoot => {
            format!("{title} is removed at the next restart; until then it stays at the login screen.")
        }
        SameRelease::NotInRelease => format!("{title} is switched off for this machine."),
        // As in install_message: a newer release installed after newest_first let this through.
        SameRelease::NewerStaged(r) => format!(
            "{title} is switched off; this machine runs an older release than {r}, the newest it has installed, and \
             once it runs {r}, `sudo rime update` installs it without {title}."
        ),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cat() -> Catalogue {
        Catalogue::parse(
            r#"{
              "schema": 1, "flathub_remote": "flathub", "switch_dir": "/var/lib/rime/switch",
              "apps_profile": "/nix/var/nix/profiles/rime-apps", "outs_file": "/var/lib/rime/nix/catalogue-outs.json",
              "features": {
                "gaming": {"title": "Gaming", "offered": true, "in_system": false, "unit": "rime-feature@gaming.target",
                           "switch": "/x/rime-feature@gaming.target.on"},
                "gnome": {"title": "GNOME", "offered": true, "in_system": false, "unit": "rime-feature@gnome.target",
                          "switch": "/x/rime-feature@gnome.target.on", "group": "desktop", "session_ids": ["gnome"]},
                "kde": {"title": "KDE Plasma", "offered": true, "in_system": false, "unit": "rime-feature@kde.target",
                        "switch": "/x/rime-feature@kde.target.on", "group": "desktop", "session_ids": ["plasma"]}
              },
              "entries": {},
              "aliases": {},
              "refuse": [],
              "floors": {
                "plain-gnome": {"disk_gb": 17, "store_bytes": 14400000000},
                "plain-gaming-gnome": {"disk_gb": 19, "store_bytes": 16700000000},
                "plain-gaming": {"disk_gb": 18, "store_bytes": 15000000000}
              }
            }"#,
        )
        .expect("parses")
    }

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    #[test]
    fn desktops_are_marked_and_any_number_may_be_on() {
        let c = cat();
        assert!(c.is_desktop("gnome") && c.is_desktop("kde") && !c.is_desktop("gaming"));
        assert_eq!(c.other_desktop_sessions(), ["gnome", "plasma"].map(String::from).into());
        // KDE beside a switched-on GNOME (installed, or only switched on by an older client that refused KDE): the
        // floor asked is plain-gnome-kde's, the system both select, and nothing refuses the second desktop.
        let mut two = cat();
        two.floors.insert("plain-gnome-kde".into(), variant::Floor { disk_gb: 21, store_bytes: 18_000_000_000 });
        assert!(floor_refusal(&two, "plain", &s(&["gnome"]), "kde", 17_999_999_999).unwrap()
            .starts_with("Rime's KDE Plasma system needs a disk of at least 21 GB"));
        assert_eq!(floor_refusal(&two, "plain", &s(&["gnome"]), "kde", 18_000_000_000), None);
    }

    #[test]
    fn install_says_when_the_desktop_was_left_out() {
        let p = Path::new("/var/lib/rime/switch/rime-feature@kde.target.on");
        assert_eq!(install_message("KDE Plasma", p, &SameRelease::Live, false),
                   "KDE Plasma is installed. Log out and choose KDE Plasma at the login screen.");
        // The release's closest system leaves KDE out: whatever went live, KDE is not called installed.
        for done in [SameRelease::Live, SameRelease::NextBoot, SameRelease::NotInRelease] {
            let m = install_message("KDE Plasma", p, &done, true);
            assert!(m.starts_with("KDE Plasma is not installed: this release has no system with it"), "{m}");
            assert!(m.contains("`sudo rime update` installs the system that carries it"), "{m}");
        }
        assert!(install_message("KDE Plasma", p, &SameRelease::NewerStaged("2026.12.20".into()), true)
            .starts_with("KDE Plasma is not installed: this machine runs an older release than 2026.12.20"));
    }

    /// Every line that ends a desktop install or removal, as `rime` prints it, with the exit status. Settings →
    /// Desktops reads these lines to say what happened to a row: rime-shell src/services/desktops.js (`outcome`)
    /// parses them, and rime-shell tests/fixtures/desktops/outcomes.tsv is this file, byte for byte, which
    /// tests/desktops-test.js checks against what the page shows. Change a sentence here and that copy, and the
    /// shell's rules if needed, change with it. Columns: the row status the page shows, the exit status, the line.
    const OUTCOMES: &str = include_str!("../../tests/fixtures/desktop-outcomes.tsv");

    #[test]
    fn every_desktop_outcome_line_is_the_one_settings_parses() {
        let switch = Path::new("/var/lib/rime/switch/rime-feature@kde.target.on");
        let title = "KDE Plasma";
        let said = |m: String| format!("rime: {m}");
        let refused = |e: String| format!("rime: error: kde: {e}");
        let behind = Some(("2026.12.14.3".to_string(), "2026.12.15.10".to_string()));
        let newer = SameRelease::NewerStaged("2026.12.15.10".into());
        let got = [
            ("Installed", 0, said(install_message(title, switch, &SameRelease::Live, false))),
            ("Installs at the next restart", 0, said(install_message(title, switch, &SameRelease::NextBoot, false))),
            ("Selected", 0, said(install_message(title, switch, &SameRelease::NotInRelease, false))),
            ("Not installed", 0, said(install_message(title, switch, &SameRelease::Live, true))),
            ("Not installed", 0, said(install_message(title, switch, &newer, false))),
            ("Removed", 0, said(remove_message(title, &SameRelease::Live))),
            ("Removes at the next restart", 0, said(remove_message(title, &SameRelease::NextBoot))),
            ("Switched off", 0, said(remove_message(title, &SameRelease::NotInRelease))),
            ("Switched off", 0, said(remove_message(title, &newer))),
            ("Needs the newest release", 1, refused(newest_first(behind.clone(), "install", "kde").unwrap_err())),
            ("Needs the newest release", 1, refused(newest_first(behind, "remove", "kde").unwrap_err())),
        ]
        .iter()
        .map(|(status, code, line)| {
            assert!(!line.contains('\t') && !line.contains('\n'), "{line}");
            format!("{status}\t{code}\t{line}\n")
        })
        .collect::<String>();
        assert!(got == OUTCOMES, "tests/fixtures/desktop-outcomes.tsv is out of date; it is now:\n{got}");
    }

    #[test]
    fn remove_says_what_happened_to_the_desktop() {
        // It said "this update installs for the next restart" and "2026.12.15.10 → 2026.12.15.10" (update.rs) and
        // "KDE Plasma is removed from the next restart".
        assert_eq!(remove_message("KDE Plasma", &SameRelease::NextBoot),
                   "KDE Plasma is removed at the next restart; until then it stays at the login screen.");
        assert_eq!(remove_message("KDE Plasma", &SameRelease::Live), "KDE Plasma is removed.");
        assert_eq!(remove_message("KDE Plasma", &SameRelease::NotInRelease), "KDE Plasma is switched off for this machine.");
    }

    #[test]
    fn a_machine_behind_its_newest_release_changes_no_desktop() {
        // Running 2026.12.14.3 with 2026.12.15.10 installed (waiting for the restart, rolled back, or an older
        // generation started by hand): the downgrade guard would refuse the running release, so `rime install gnome`
        // installed nothing, exited 0 and said "selected for this machine". It now refuses before changing anything.
        let behind = || Some(("2026.12.14.3".to_string(), "2026.12.15.10".to_string()));
        assert_eq!(newest_first(None, "install", "gnome"), Ok(()));
        let why = newest_first(behind(), "install", "gnome").unwrap_err();
        assert_eq!(why, "this machine is running 2026.12.14.3, older than the newest release it has installed \
                         (2026.12.15.10). Desktops can only be added or removed on the newest installed release: \
                         restart into 2026.12.15.10, or run `sudo rime update` (and restart if it asks), then run \
                         `sudo rime install gnome` again. Nothing was changed.");
        assert!(!why.contains("--pin") && !why.contains("selected for this machine"), "{why}");
        assert!(newest_first(behind(), "remove", "plasma").unwrap_err().contains("`sudo rime remove plasma`"));
        // The command path: install and remove ask first, before the root check, the catalogue and the switch file,
        // and return the refusal (the CLI exits 1 with it). The switch file is not written.
        let dir = std::env::temp_dir().join(format!("rime-desktop-behind-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let mut c = cat();
        for f in c.features.values_mut() {
            f.switch = f.switch.replacen("/x", &dir.display().to_string(), 1);
        }
        let on = dir.join("rime-feature@kde.target.on");
        std::fs::write(&on, "kde\n").unwrap();
        for (verb, feature, got) in [("install", "gnome", install_with(&c, "gnome", "gnome", behind)),
                                     ("remove", "kde", remove_with(&c, "kde", "kde", behind))] {
            let e = got.unwrap_err();
            assert!(e.starts_with("this machine is running 2026.12.14.3, older than"), "{verb}: {e}");
            assert!(e.contains(&format!("`sudo rime {verb} {feature}`")), "{verb}: {e}");
        }
        assert!(!dir.join("rime-feature@gnome.target.on").exists(), "install wrote GNOME's switch file");
        assert_eq!(std::fs::read_to_string(&on).unwrap(), "kde\n", "remove changed KDE's switch file");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn the_floor_is_the_floor_of_exactly_the_system_selected() {
        let c = cat();
        // gaming on + GNOME: plain-gaming-gnome's floor (16.7 GB), not plain-gnome's (14.4 GB).
        let why = floor_refusal(&c, "plain", &s(&["gaming"]), "gnome", 15_000_000_000).expect("refused");
        assert!(why.starts_with("Rime's GNOME system needs a disk of at least 19 GB"), "{why}");
        assert_eq!(floor_refusal(&c, "plain", &s(&["gaming"]), "gnome", 16_700_000_000), None);
        assert_eq!(floor_refusal(&c, "plain", &[], "gnome", 15_000_000_000), None);
        assert!(floor_refusal(&c, "plain", &[], "gnome", 14_399_999_999).is_some());
        // No floor recorded for that system (the release builds none): nothing to refuse here.
        assert_eq!(floor_refusal(&c, "plain", &[], "kde", 1), None);
    }

    #[test]
    fn a_second_desktop_installs_beside_a_switched_on_one() {
        let mut c = cat();
        c.floors.insert("plain-gnome-kde".into(), variant::Floor { disk_gb: 21, store_bytes: 18_000_000_000 });
        // GNOME (and gaming) switched on, KDE asked for: nothing refuses it for being a second desktop.
        assert_eq!(check_install(&c, "kde", "plain", &s(&["gnome"]), Some(18_000_000_000)).map(|f| f.title.as_str()),
                   Ok("KDE Plasma"));
        assert_eq!(check_install(&c, "kde", "plain", &s(&["gaming", "gnome"]), None).map(|f| f.title.as_str()),
                   Ok("KDE Plasma"));
        // The floor of the system both select still refuses a disk too small for it; an unknown feature is named.
        assert!(check_install(&c, "kde", "plain", &s(&["gnome"]), Some(17_999_999_999)).unwrap_err()
            .starts_with("Rime's KDE Plasma system needs a disk of at least 21 GB"));
        assert_eq!(check_install(&c, "xfce", "plain", &[], None).unwrap_err(), "the catalogue describes no feature 'xfce'");
    }

    #[test]
    fn a_desktop_is_left_out_only_when_the_chosen_system_lacks_it() {
        assert!(left_out(&s(&["gnome", "kde"]), "kde"));
        assert!(!left_out(&s(&["gnome"]), "kde"));
        assert!(!left_out(&[], "kde"));
    }

    #[test]
    fn any_desktop_session_open_waits_for_the_restart() {
        let c = cat();
        let sess = |d: &str| SessionState { user: "alex".into(), uid: 1000, session_id: "2".into(), desktop: d.into(), locked: Some(false) };
        // Nobody, or only Rime's own sessions: the change goes live.
        assert_eq!(waits_for_restart(&c, &Ok(vec![])), None);
        assert_eq!(waits_for_restart(&c, &Ok(vec![sess("hyprland"), sess("niri")])), None);
        // Another desktop's session (installing GNOME while logged in to Plasma), or the desktop's own.
        assert_eq!(waits_for_restart(&c, &Ok(vec![sess("hyprland"), sess("plasma")])).as_deref(),
                   Some("alex's KDE Plasma session is open"));
        assert_eq!(waits_for_restart(&c, &Ok(vec![sess("GNOME")])).as_deref(), Some("alex's GNOME session is open"));
        // Sessions that cannot be read are not taken for none.
        assert_eq!(waits_for_restart(&c, &Err("loginctl: no such file".into())).as_deref(),
                   Some("the open sessions could not be read (loginctl: no such file)"));
    }

    #[test]
    fn an_update_that_changes_the_desktops_waits_while_a_desktop_session_is_open() {
        let mut gk = cat();
        for d in ["gnome", "kde"] {
            gk.features.get_mut(d).unwrap().in_system = true;
        }
        let mut k = cat();
        k.features.get_mut("kde").unwrap().in_system = true;
        let (gk, k, none) = (carried(Some(&gk)), carried(Some(&k)), carried(None));
        assert_eq!(gk.keys().collect::<Vec<_>>(), ["gnome", "kde"]);
        assert!(none.is_empty());
        assert_eq!(desktop_change(&gk, &gk), None);
        assert_eq!(desktop_change(&gk, &k).as_deref(), Some("removes GNOME"));
        assert_eq!(desktop_change(&k, &gk).as_deref(), Some("adds GNOME"));
        assert_eq!(desktop_change(&none, &gk).as_deref(), Some("adds GNOME and KDE Plasma"));
        let mut c = cat();
        c.features.get_mut("gnome").unwrap().in_system = true;
        assert_eq!(desktop_change(&k, &carried(Some(&c))).as_deref(), Some("adds GNOME and removes KDE Plasma"));

        // `rime remove gnome` while logged in to Plasma waited; a plain `rime update` afterwards waits too.
        let plasma = || Some("alex's KDE Plasma session is open".to_string());
        assert_eq!(update_waits(desktop_change(&gk, &k), plasma).as_deref(),
                   Some("alex's KDE Plasma session is open and this update removes GNOME"));
        // Nobody in a desktop session: it goes live, as every update did.
        assert_eq!(update_waits(desktop_change(&gk, &k), || None), None);
        // The same desktops: not held back, and the sessions are not even read.
        assert_eq!(update_waits(desktop_change(&gk, &gk), || panic!("sessions read for an update that keeps the desktops")), None);
    }

    #[test]
    fn a_systems_catalogue_is_read_from_its_own_etc() {
        let dir = std::env::temp_dir().join(format!("rime-desktop-cat-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        // Built without a catalogue: no desktop.
        assert!(catalogue_of(&dir.join("absent.json")).unwrap().is_none());
        // A catalogue that does not parse is not taken for "no desktops".
        std::fs::write(dir.join("bad.json"), "{").unwrap();
        assert!(catalogue_of(&dir.join("bad.json")).is_err());
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn an_update_waits_when_no_catalogue_says_which_sessions_are_desktops() {
        let c = cat();
        let sess = |d: &str| SessionState { user: "alex".into(), uid: 1000, session_id: "2".into(), desktop: d.into(), locked: Some(false) };
        // No catalogue on either side (both unreadable): held, and the sessions are not what decides it.
        assert_eq!(waits_with(None, || Ok(vec![])).as_deref(),
                   Some("no catalogue could be read to tell which sessions are desktops"));
        // With a catalogue it is waits_for_restart: only a desktop session holds the update.
        assert_eq!(waits_with(Some(&c), || Ok(vec![sess("hyprland")])), None);
        assert_eq!(waits_with(Some(&c), || Ok(vec![sess("plasma")])).as_deref(), Some("alex's KDE Plasma session is open"));
        assert!(waits_with(Some(&c), || Err("loginctl: no such file".into())).is_some());
    }

    #[test]
    fn an_open_session_of_the_desktop_is_found_by_its_session_id() {
        let c = cat();
        let sess = |d: &str| SessionState { user: "alex".into(), uid: 1000, session_id: "2".into(), desktop: d.into(), locked: Some(false) };
        let list = vec![sess("hyprland"), sess("gnome")];
        assert_eq!(open_session(&c.features["gnome"], &list).map(|s| s.desktop.as_str()), Some("gnome"));
        assert!(open_session(&c.features["kde"], &list).is_none());
        assert!(open_session(&c.features["kde"], &[sess("plasma")]).is_some());
    }
}
