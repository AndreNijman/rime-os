//! `rime-roblox`: sets Roblox up from the user's own copy of the Android app, and opens it.
//!
//! One account, one build (the newest), nothing downloaded and nothing changed. Built inside Cordial's
//! `cordial-update`, which checks who signed the app and stores it.

use cordial_update::install::{Store, SPLIT_APK};
use cordial_update::provider::{import, import_and_tidy, Cancel};
use cordial_update::store::{self, Source};
use cordial_update::Unreachable;
use std::fs::File;
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Stdio};

const TITLE: &str = "Roblox";

const SET_UP: &str = "Roblox needs a copy of its own Android app, from a phone that has it from Google Play. \
Choose the exported app file, or base.apk with the arm64 file beside it.\n\n\
Use a spare Roblox account. Roblox doesn't support this way of playing and could ban the account.";

/// The most one app file may unpack to.
const MOST: u64 = 1 << 30;

fn main() -> ExitCode {
    // Nothing from the session may choose another store, signer or client.
    for (name, _) in std::env::vars_os() {
        if name.to_str().is_some_and(|n| n.starts_with("CORDIAL_") && n != "CORDIAL_LOG") {
            std::env::remove_var(name);
        }
    }
    let args: Vec<String> = std::env::args().skip(1).collect();
    let args: Vec<&str> = args.iter().map(String::as_str).collect();
    let done = match args[..] {
        [] => open(None),
        ["import", path] => add(Path::new(path)).map(|version| {
            println!("Roblox {version}");
            0
        }),
        ["version"] => match newest() {
            Some(entry) => {
                println!("{}", entry.version);
                Ok(0)
            }
            None => Err("Roblox isn't set up.".into()),
        },
        [link] if is_link(link) => open(Some(link)),
        _ => {
            eprintln!("usage: rime-roblox [LINK | import FILE | version]");
            return ExitCode::from(2);
        }
    };
    match done {
        Ok(code) => ExitCode::from(code),
        Err(why) => {
            eprintln!("rime-roblox: {why}");
            if args.first() != Some(&"import") && args.first() != Some(&"version") {
                say("--error", &why);
            }
            ExitCode::FAILURE
        }
    }
}

fn is_link(text: &str) -> bool {
    let scheme = text.split_once(':').map(|(scheme, _)| scheme.to_ascii_lowercase());
    matches!(scheme.as_deref(), Some("roblox" | "roblox-player"))
}

/// The build a launch uses. Only one whose signature was checked counts.
fn newest() -> Option<store::Entry> {
    store::latest(&store::list_in(&store::root())).cloned()
}

fn open(link: Option<&str>) -> Result<u8, String> {
    let entry = match newest() {
        Some(entry) => entry,
        None => {
            if !set_up()? {
                return Ok(0);
            }
            newest().ok_or("Roblox was added, but it can't be opened.")?
        }
    };
    let client = client()?;
    let mut run = Command::new(client);
    run.arg("--lib-dir")
        .arg(&entry.dir)
        .arg("--apk")
        .arg(entry.dir.join("base.apk"))
        .args(["--host-libc", "--game-activity", "--run", "0", "--profile", "default"])
        // Frames wait for the screen. Cordial's own choice draws ones nobody sees, which costs battery.
        .env("CORDIAL_PRESENT_MODE", "fifo");
    if let Some(link) = link {
        run.args(["--join-url", link]);
    }
    let status = run.status().map_err(|e| format!("Roblox didn't start: {e}"))?;
    match status.code() {
        Some(0) => Ok(0),
        // Cordial's code for a profile that is in use.
        Some(3) => Err("Roblox is already open. Close it first, then open the link again.".into()),
        code => {
            let why = code.map_or_else(|| status.to_string(), |c| format!("code {c}"));
            Err(format!("Roblox stopped unexpectedly ({why}). If it says it's out of date, add a newer copy of the app."))
        }
    }
}

/// `cordial-run`, installed beside this program's own directory.
fn client() -> Result<PathBuf, String> {
    let own = std::env::current_exe().map_err(|e| e.to_string())?;
    own.ancestors()
        .nth(2)
        .map(|prefix| prefix.join("libexec/cordial-run"))
        .filter(|path| path.is_file())
        .ok_or_else(|| "The part that runs Roblox is missing.".into())
}

/// Ask for the app. `false` is a user who changed their mind.
fn set_up() -> Result<bool, String> {
    let asked = Command::new("zenity")
        .args(["--question", "--no-markup", "--title", TITLE, "--ok-label=Choose file", "--cancel-label=Not now"])
        .arg(format!("--text={SET_UP}"))
        .status()
        .map_err(|e| format!("zenity: {e}"))?;
    if !asked.success() {
        return Ok(false);
    }
    let chosen = Command::new("zenity")
        .args(["--file-selection", "--title", TITLE])
        .stderr(Stdio::null())
        .output()
        .map_err(|e| format!("zenity: {e}"))?;
    let path = String::from_utf8_lossy(&chosen.stdout);
    let path = path.trim_end_matches('\n');
    if !chosen.status.success() || path.is_empty() {
        return Ok(false);
    }
    // Checking and copying takes a while and says nothing itself.
    let mut wait = Command::new("zenity")
        .args(["--progress", "--pulsate", "--no-cancel", "--title", TITLE, "--text=Checking and adding Roblox"])
        .stdin(Stdio::piped())
        .spawn()
        .ok();
    let added = add(Path::new(path));
    if let Some(wait) = &mut wait {
        let _ = wait.kill();
        let _ = wait.wait();
    }
    added.map(|_| true)
}

fn say(kind: &str, text: &str) {
    let _ = Command::new("zenity").args([kind, "--no-markup", "--title", TITLE]).arg(format!("--text={text}")).status();
}

/// Check the app at `path` and store it, keeping only it. Returns its version.
fn add(path: &Path) -> Result<String, String> {
    let root = store::root();
    std::fs::create_dir_all(&root).map_err(|e| format!("{}: {e}", root.display()))?;
    // Unpacked beside the store: /tmp may be memory, and this is hundreds of megabytes.
    let unpacked = Unpacked(root.with_file_name(format!("roblox-import-{}", std::process::id())));
    let found = if path.is_dir() {
        import::from_dir(path)
    } else if unpack(path, &unpacked.0).map_err(|e| format!("{} can't be read: {e}", path.display()))? {
        import::from_dir(&unpacked.0)
    } else {
        import::from_file(path)
    }
    .map_err(|why| format!("That isn't a Roblox app this phone can use. {why}"))?;

    let live = Store { root: root.clone(), protect: Vec::new };
    let version = import_and_tidy(&found, Source::File, &live, &Cancel::new(), &mut |_| {})
        .map_err(|why| match why {
            Unreachable::Refused { what, why } => {
                eprintln!("rime-roblox: {what}: {why}");
                "That copy wasn't signed by Roblox, so it wasn't added. Use one from a phone that has it from Google Play."
                    .into()
            }
            why => format!("Roblox wasn't added. {why}"),
        })?;
    store::gc_in(&root, &[], 0);
    Ok(version)
}

struct Unpacked(PathBuf);

impl Drop for Unpacked {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

/// Take the two files that matter out of an exported app (.apks, .xapk or .zip). `false` if `path` isn't one.
fn unpack(path: &Path, into: &Path) -> io::Result<bool> {
    let mut bundle = zip::ZipArchive::new(io::BufReader::new(File::open(path)?)).map_err(io::Error::other)?;
    let half = SPLIT_APK.trim_start_matches("split_");
    let names: Vec<String> = bundle.file_names().flatten().map(|name| name.into_owned()).collect();
    let find = |wanted: &dyn Fn(&str) -> bool| {
        names.iter().find(|name| wanted(name.rsplit('/').next().unwrap_or_default())).cloned()
    };
    let Some(base) = find(&|name| name == "base.apk" || name == "com.roblox.client.apk") else {
        return Ok(false);
    };
    std::fs::create_dir_all(into)?;
    for (from, to) in [(Some(base), "base.apk"), (find(&|name| name.ends_with(half)), SPLIT_APK)] {
        let Some(from) = from else { continue };
        let entry = bundle.by_name(&from).map_err(io::Error::other)?;
        let size = io::copy(&mut entry.take(MOST), &mut File::create(into.join(to))?)?;
        if size == MOST {
            return Err(io::Error::other(format!("{from} is too big")));
        }
    }
    Ok(true)
}
