// What Rime's look for Firefox needs and a stylesheet can't do: a "New Tab" button in the list of open tabs, which is
// where the strip that held it went.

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

export const Rime = {
    init() {
        Services.obs.addObserver(window => {
            window.addEventListener("load", () => {
                if (window.location.href === "chrome://browser/content/browser.xhtml") {
                    window.addEventListener("ViewShowing", addNewTab);
                }
            }, { once: true });
        }, "domwindowopened");
    },
};
