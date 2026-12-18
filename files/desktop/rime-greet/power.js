// power.js — the decisions behind the login screen's power key, as plain
// functions (GreetContext.qml "The power key at the login screen").
//
// Kept apart from GreetContext.qml so tests/greet-a11y-test.qml can import the
// shipped code itself: GreetContext needs Quickshell, which qmltestrunner does
// not have, and a stub that reimplemented these rules would only test the stub.
.pragma library

// Whether the greeter should hold logind's handle-power-key lock: only when the
// feature is on AND a window exists that can show the menu. With no window
// (every output gone) the key would reach nothing, and a lock held then would
// leave the machine with a power key that does nothing.
function lockWanted(enabled, surfaces) {
    return enabled === true && surfaces > 0
}

// The systemctl verb for a choice made in the menu, or "" for nothing at all:
// nothing unless the menu is open (Qt keeps a closed menu's buttons on the
// accessibility bus, where their press action can still be called), and
// nothing for a name that is not one of the three. A switch, not an object
// lookup: `({...})["constructor"]` is a function, not undefined.
function actionFor(menuOpen, choice) {
    if (menuOpen !== true) return ""
    switch (choice) {
    case "suspend":  return "suspend"
    case "reboot":   return "reboot"
    case "poweroff": return "poweroff"
    default:         return ""
    }
}
