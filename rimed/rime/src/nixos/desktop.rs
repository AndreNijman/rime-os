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

pub fn install(cat: &Catalogue, name: &str, feature: &str) -> Result<(), String> {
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
        SameRelease::NewerStaged(r) => format!(
            "release {r} is installed for the next restart; restart into it, then `sudo rime update` installs {title} \
             (it stays selected for this machine)"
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
    match install_running_release(wait.is_some())?.0 {
        SameRelease::Live => say(format!("{} is removed.", f.title)),
        SameRelease::NextBoot => say(format!("{} is removed from the next restart.", f.title)),
        SameRelease::NotInRelease => say(format!("{} is switched off for this machine.", f.title)),
        SameRelease::NewerStaged(r) => say(format!(
            "{} is switched off; release {r}, installed for the next restart, is installed without it by the next \
             `sudo rime update` after that restart",
            f.title
        )),
    }
    say("your files, and the settings this desktop kept in your home folder, are kept");
    Ok(())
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
            .starts_with("release 2026.12.20 is installed for the next restart"));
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
    fn an_open_session_of_the_desktop_is_found_by_its_session_id() {
        let c = cat();
        let sess = |d: &str| SessionState { user: "alex".into(), uid: 1000, session_id: "2".into(), desktop: d.into(), locked: Some(false) };
        let list = vec![sess("hyprland"), sess("gnome")];
        assert_eq!(open_session(&c.features["gnome"], &list).map(|s| s.desktop.as_str()), Some("gnome"));
        assert!(open_session(&c.features["kde"], &list).is_none());
        assert!(open_session(&c.features["kde"], &[sess("plasma")]).is_some());
    }
}
