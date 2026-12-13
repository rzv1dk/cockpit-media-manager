"use strict";

const mediaPages = [
    { route: "/disk-usage/prowlarr", file: "prowlarr.html", label: "Prowlarr" },
    { route: "/disk-usage/qbittorrent", file: "qbittorrent.html", label: "qBittorrent" },
    { route: "/disk-usage", file: "index.html", label: "Encode" },
    { route: "/disk-usage/rename", file: "rename.html", label: "Rename" },
    { route: "/disk-usage/audio-languages", file: "audio-languages.html", label: "Audio Languages" },
    { route: "/disk-usage/youtube", file: "youtube.html", label: "YouTube" },
];

const mediaNav = document.createElement("nav");
mediaNav.className = "media-manager-nav";
mediaNav.setAttribute("aria-label", "Media Manager");
const currentMediaPage = window.location.pathname.split("/").pop();
const mediaRoot = document.documentElement;
mediaRoot.classList.add("media-manager",
    ["index.html", "rename.html", "audio-languages.html", "youtube.html"].includes(currentMediaPage) ? "media-library" : "media-service");
const mediaSystemTheme = window.matchMedia("(prefers-color-scheme: dark)");
function updateMediaTheme(style = localStorage.getItem("shell:style") || "auto") {
    mediaRoot.classList.toggle("media-dark", style === "dark" || (style === "auto" && mediaSystemTheme.matches));
}
window.addEventListener("storage", event => {
    if (event.key === "shell:style") updateMediaTheme();
});
window.addEventListener("cockpit-style", event => updateMediaTheme(event.detail?.style));
mediaSystemTheme.addEventListener("change", () => updateMediaTheme());
updateMediaTheme();

for (const { route, file, label } of mediaPages) {
    const link = document.createElement("a");
    link.textContent = label;
    link.href = route;
    link.target = "_parent";
    if (currentMediaPage === file) link.setAttribute("aria-current", "page");
    link.addEventListener("click", event => {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        cockpit.jump(route);
    });
    mediaNav.append(link);
}

const mediaMain = document.querySelector("main");
const mediaHeader = mediaMain.querySelector(":scope > header");
mediaHeader.after(mediaNav);


const connectionPanel = mediaMain.querySelector(".media-connection");
const primaryPanel = mediaMain.querySelector(".search-panel, #queue-panel");
if (connectionPanel && primaryPanel) {
    connectionPanel.before(primaryPanel);
    const queueCleanup = mediaMain.querySelector("#cleanup-panel");
    if (queueCleanup) primaryPanel.after(queueCleanup);
}
