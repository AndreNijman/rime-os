# Rime Apps

Rime Apps is the phone's app store: it finds, installs, updates and removes apps by touch. The screens are in
rime-shell (`src/apps/store`, started by `bin/rime-apps`). The other half is here, in `nix/mobile/store`:

| File | What it is |
| --- | --- |
| `default.nix` | The module: `rime.mobile.store`, on in `rime-mobile` |
| `rime-apps-helper.py` | The program the screens start. It speaks JSON lines on standard input and output, lives as long as the app is open, and never runs as root |
| `rime_apps_catalogue.py` | Flathub's list: reading it, searching it, what fits a phone, what an app may reach |
| `rime_apps_android.py` | Android apps: what is installed in Waydroid, F-Droid's list and its signatures |
| `test_store.py` | Tests of the last two, run in the package's build |

## Where apps come from

**Flathub.** Flatpak keeps the list on the phone, so searching asks nobody. The first copy is about 60 MB; on a metered
connection the store waits for a tap before fetching it. Installing goes into the system's Flatpak installation, the
one `rime install` uses, through Flatpak's own system helper. Its polkit rule lets a member of `wheel` install from
the phone's own session without a password.

About 3,000 of Flathub's apps have an ARM build. An app counts as made for phones when its own metadata names touch and
a screen no wider than 432; about 450 do. The rest are shown with a word of warning, because some of them work.

**Android**, only where `virtualisation.waydroid.enable` is on. Google Play opens as itself. F-Droid's list is off until
the person turns it on. It is signed, and the certificate's fingerprint is pinned in `default.nix`: the entry file must
be signed by it, the list must match the entry, and an app must match the list, or nothing reaches Android. An older
list than the one at hand is refused.

## What an app costs

The first Flatpak brings the runtime it shares with the others: about 1.1 GB to download and 3.7 GB on disk for a GNOME
app. After that most apps are a few megabytes. An app's page says what it would take on this phone, now, before
anything is fetched. Removing an app removes the parts nothing else uses.

## `rime install` on the phone

It reads the same catalogue as on a PC, except that:

- packages that are part of a PC's system, or that Rime builds for PCs only, are refused with that reason;
- so are Discord, Spotify, Blender and OBS Studio, which have no ARM build on Flathub;
- AppImages and nix-ld are off.

## Options

`rime.mobile.store.picks` are the first page's shelves. `comesWith` maps a Flathub id to the launcher of Rime's own copy
where the two are named differently, so the store opens that one and offers no second. `hide` leaves apps that are no
use on the phone out of the lists.

## Not proven yet

- Nothing has run on a phone. Flatpak apps use the runtime's own Mesa. If that does not know the phone's GPU, they are
  drawn by the processor, whatever Rime's own Mesa can do.
- The Android half has only met a stand-in for Waydroid.
- Nothing updates by itself. The store looks for updates when it opens, and not on mobile data.
