//! The window's texts that depend on the image this build is pinned to: one
//! that holds everything it installs, or one whose installer downloads Rime OS.

/// The first page. `size`: " (5.5 GB)", or nothing when no image is pinned.
pub fn welcome(offline: bool, size: &str) -> String {
    let rest = if offline {
        "Everything it needs is on the disk by then, so no internet connection is needed."
    } else {
        "It downloads Rime OS then, so it needs the internet."
    };
    format!(
        "This puts Rime OS on this computer beside Windows. Windows stays exactly as it is.\n\n\
         What happens:\n\
         1.  You choose free space on a disk (make some first by shrinking C: in Disk Management).\n\
         2.  This program downloads the Rime OS installer{size}, checks it, and puts it in \
         new partitions of its own in that space. Windows' own boot files are never written.\n\
         3.  You restart. Rime OS's installer starts once, by itself, and you create your account \
         there. {rest}\n\n\
         Afterwards your computer starts Rime OS, and Windows is still there to choose.\n\n\
         Back up anything important before changing a disk. That is good advice for any installer, \
         and this one is no exception."
    )
}

/// What to do after the restart, on the last page.
pub fn after_restart(offline: bool) -> &'static str {
    if offline {
        "Restart the computer. It starts Rime OS's installer once, by itself: choose your keyboard, \
         create your account, and confirm. The installer then installs Rime OS into the space you chose. \
         It does not need the internet; connect to Wi-Fi there if you want it ready afterwards."
    } else {
        "Restart the computer. It starts Rime OS's installer once, by itself: choose your keyboard, \
         connect to the internet, create your account, and confirm. The installer then downloads \
         and installs Rime OS into the space you chose. That takes a while, depending on your connection."
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_offline_image_needs_no_internet_and_says_so() {
        let (w, r) = (welcome(true, " (5.5 GB)"), after_restart(true));
        assert!(w.contains("installer (5.5 GB), checks it") && w.contains("no internet connection is needed"), "{w}");
        assert!(r.contains("does not need the internet") && !r.contains("download"), "{r}");
    }

    #[test]
    fn a_network_image_never_says_that_no_internet_is_needed() {
        let (w, r) = (welcome(false, ""), after_restart(false));
        assert!(w.contains("installer, checks it") && w.contains("needs the internet"), "{w}");
        assert!(r.contains("connect to the internet") && r.contains("downloads"), "{r}");
        for t in [w.as_str(), r] {
            assert!(!t.contains("no internet") && !t.contains("not need"), "{t}");
        }
    }
}
