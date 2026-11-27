const DEFAULT_HASH = "#information";

const tabLinks = [...document.querySelectorAll("#v-pills-tab a")];
const allowedHashes = new Set(tabLinks.map(tab => tab.getAttribute("href")));

function showTabFromLocation() {
    if (!allowedHashes.has(window.location.hash)) {
        history.replaceState(null, "", DEFAULT_HASH);
    }

    const tab = tabLinks.find(
        t => t.getAttribute("href") === window.location.hash,
    );

    if (tab) {
        bootstrap.Tab.getOrCreateInstance(tab).show();
    }
}

// Bootstrap handles the click itself, we only keep the URL in sync
for (const tab of tabLinks) {
    tab.addEventListener("shown.bs.tab", () => {
        const hash = tab.getAttribute("href");

        if (window.location.hash !== hash) {
            history.pushState(null, "", hash);
        }
    });
}

window.addEventListener("popstate", showTabFromLocation);

showTabFromLocation();
