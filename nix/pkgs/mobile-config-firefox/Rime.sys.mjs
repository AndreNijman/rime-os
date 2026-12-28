// What Rime's look for Firefox needs and a stylesheet can't do.

// A "New Tab" button in the list of open tabs, which is where the strip that held it went.
function addNewTab(event) {
    const view = event.target;
    if (view.id !== "allTabsMenu-allTabsView" || view.querySelector("#rime-new-tab")) {
        return;
    }
    const button = view.ownerDocument.createXULElement("toolbarbutton");
    button.id = "rime-new-tab";
    button.className = "subviewbutton";
    button.setAttribute("command", "cmd_newNavigatorTab");
    // Firefox's own words for it, in the user's language
    button.setAttribute("data-l10n-id", "appmenuitem-new-tab");
    view.querySelector("#allTabsMenu-allTabsView-tabs").after(button);
}

// "Search or enter address", and "Search with Google or enter address", are too long for the field beside the back
// button. Other languages keep Firefox's words.
function shortenHint(window) {
    const input = window.document.getElementById("urlbar-input");
    if (!input || !Services.locale.appLocaleAsBCP47.startsWith("en")) {
        return;
    }
    const shorten = () => {
        if (["urlbar-placeholder", "urlbar-placeholder-with-name"].includes(input.dataset.l10nId)) {
            input.removeAttribute("data-l10n-id");
            input.removeAttribute("data-l10n-args");
            input.placeholder = "Search or address";
        }
    };
    shorten();
    new window.MutationObserver(shorten).observe(input, { attributeFilter: ["data-l10n-id"] });
}

export const Rime = {
    init() {
        Services.obs.addObserver(window => {
            window.addEventListener("load", () => {
                if (window.location.href === "chrome://browser/content/browser.xhtml") {
                    window.addEventListener("ViewShowing", addNewTab);
                    shortenHint(window);
                }
            }, { once: true });
        }, "domwindowopened");
    },
};
