# Rime Apps

Rime Apps is the phone's app store: it finds, installs, updates and removes apps by touch. The screens are in
rime-shell (`src/apps/store`, started by `bin/rime-apps`). The other half is here, in `nix/mobile/store`:

| File | What it is |
| --- | --- |
| `default.nix` | The module: `rime.mobile.store`, on in `rime-mobile` |
| `rime-apps-helper.py` | The program the screens start. It speaks JSON lines on standard input and output, lives as long as the app is open, and never runs as root |
| `rime_apps_catalogue.py` | Flathub's list: reading it, searching it, what fits a phone, what an app may reach |
| `rime_apps_android.py` | Android apps: what is installed, repositories and their signatures, installing through `rime-android-pm` |
| `rime_apps_apk.py` | App files: what an APK is, what it may do, who signed it, and which parts of a split package this phone needs |
| `test_store.py`, `test_apk.py` | Tests of these, run in the package's build |
| `app-files.xml` | The file type of split packages |

## Where apps come from

**Flathub.** Flatpak keeps the list on the phone, so searching asks nobody. The first copy is about 60 MB; on a metered
connection the store waits for a tap before fetching it. Installing goes into the system's Flatpak installation, the
one `rime install` uses, through Flatpak's own system helper. Its polkit rule lets a member of `wheel` install from
the phone's own session without a password.

About 3,000 of Flathub's apps have an ARM build. An app counts as made for phones when its own metadata names touch and
a screen no wider than 432; about 450 do. The rest are shown with a word of warning, because some of them work.

**Android**, only where Rime's Android layer is on ([android-apps.md](android-apps.md)). Google Play opens as itself. Apps
also come from repositories in F-Droid's form: F-Droid is on from the start, IzzyOnDroid is one switch away, and a person
can add another by its address and its key's fingerprint. Linux and Android apps share the search and the lists, and the
Android ones say so.

A repository's list is signed. The fingerprints of the two it comes with are pinned in `default.nix`; an added one needs
its fingerprint before anything is fetched. The entry file must be signed by that certificate, the list must match the
entry, and an app must match the list, or nothing reaches Android. An older list than the one at hand is refused. The
lists are fetched when the store is open, at most once a day, and on mobile data only when asked. When a repository's own
server is slower than 60 kB/s, another copy it names is tried, held to the same signature.

F-Droid's list took 6 seconds to fetch and read here, and kept 5,147 apps that Android 13 on ARM can run in 10 MB;
IzzyOnDroid's 11 seconds and 1,397 apps. Reading F-Droid's takes about 650 MB for a moment, so it is done in a process
that ends with it.

## App files

An APK, or a split package (`.apks`, `.apkm`, `.xapk`), opens in the store from Files, Firefox or `rime install app.apk`.
The page shows the app's name, icon, version, size, what it can use and who signed it, and whether a repository that is
on has the app with the same signature. Nothing is installed without a tap there. Of a split package only the parts for
this processor, screen and language are handed to Android.

It is refused, with the reason, when the signature is wrong or missing, when it needs another processor or a newer
Android, when a newer version is installed, when there is no room, and when the installed version was signed by someone
else. Then the page offers to remove that one first, which deletes its data. Android checks everything again.

Game data in an `.xapk` (`.obb` files) is not put in place; the page says so.

## What an app costs

The first Flatpak brings the runtime it shares with the others: about 1.1 GB to download and 3.7 GB on disk for a GNOME
app. After that most apps are a few megabytes. An app's page says what it would take on this phone, now, before
anything is fetched. Removing an app removes the parts nothing else uses.

## `rime install` on the phone

It reads the same catalogue as on a PC, except that:

- packages that are part of a PC's system, or that Rime builds for PCs only, are refused with that reason;
- so are Discord, Spotify, Blender and OBS Studio, which have no ARM build on Flathub;
- AppImages and nix-ld are off;
- an Android app file opens in the store, and `sudo` is refused for it, because the screens belong to the person.

## Options

`rime.mobile.store.picks` are the first page's shelves. `comesWith` maps a Flathub id to the launcher of Rime's own copy
where the two are named differently, so the store opens that one and offers no second. `hide` leaves apps that are no
use on the phone out of the lists. `repos` are the Android repositories it comes with.

## Not proven yet

- Nothing has run on a phone. Flatpak apps use the runtime's own Mesa. If that does not know the phone's GPU, they are
  drawn by the processor, whatever Rime's own Mesa can do.
- The Android half has only met a stand-in for Android. The reader of app files gave the same names, versions,
  permissions and signers as Google's own tools for 47 real apps.
- Nothing updates by itself. The store looks for updates when it opens, and not on mobile data.
