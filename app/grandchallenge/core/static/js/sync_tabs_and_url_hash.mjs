const DEFAULT_HASH = "#information";

const tabLinks = [...document.querySelectorAll("#v-pills-tab a")];
const tabHashes = new Set(tabLinks.map(tab => tab.getAttribute("href")));

function showTabFromLocation() {
    if (window.location.hash === "") {
        // No hash: show the default tab and reflect it in the URL, without
        // adding a history entry. Any other hash, such as an in-page anchor,
        // is left untouched.
        history.replaceState(null, "", DEFAULT_HASH);
    }

    const hash = tabHashes.has(window.location.hash)
        ? window.location.hash
        : DEFAULT_HASH;
    const tab = tabLinks.find(t => t.getAttribute("href") === hash);

    if (tab) {
        bootstrap.Tab.getOrCreateInstance(tab).show();
    }
}

// Bootstrap shows the tab on click, we only keep the URL in sync.
for (const tab of tabLinks) {
    tab.addEventListener("click", () => {
        const hash = tab.getAttribute("href");

        if (window.location.hash !== hash) {
            history.pushState(null, "", hash);
        }
    });
}

window.addEventListener("popstate", showTabFromLocation);

showTabFromLocation();
