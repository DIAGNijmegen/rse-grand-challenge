const tabLinks = [...document.querySelectorAll("#v-pills-tab a")].filter(link =>
    link.getAttribute("href")?.startsWith("#"),
);

function showTabFromLocation() {
    const hash = window.location.hash;
    let tab = tabLinks.find(t => t.getAttribute("href") === hash);

    if (!tab) {
        const noTabShown = !tabLinks.some(t => t.classList.contains("active"));
        if (hash === "" || noTabShown) {
            tab = tabLinks[0];
        }
    }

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
