"use strict";

/* Builds the shared Media Manager shell, laid out like Storage Console: a top bar,
   a sectioned sidebar and a content area holding the page heading and panels. */

const mediaSections = [
    [null, [
        { route: "/cockpit-media-manager", file: "index.html", label: "Overview", icon: "grid" },
    ]],
    ["Library", [
        { route: "/cockpit-media-manager/tvshows", file: "tvshows.html", label: "TV Shows", icon: "tv" },
        { route: "/cockpit-media-manager/encode", file: "encode.html", label: "Encode", icon: "film" },
        { route: "/cockpit-media-manager/rename", file: "rename.html", label: "Rename", icon: "edit" },
        { route: "/cockpit-media-manager/audio-languages", file: "audio-languages.html", label: "Audio Languages", icon: "audio" },
        { route: "/cockpit-media-manager/deduplication", file: "deduplication.html", label: "Deduplication", icon: "copy" },
        { route: "/cockpit-media-manager/tree-size", file: "tree-size.html", label: "Tree Size", icon: "tree" },
    ]],
    ["Downloads", [
        { route: "/cockpit-media-manager/prowlarr", file: "prowlarr.html", label: "Prowlarr", icon: "search" },
        { route: "/cockpit-media-manager/qbittorrent", file: "qbittorrent.html", label: "qBittorrent", icon: "download" },
        { route: "/cockpit-media-manager/youtube", file: "youtube.html", label: "YouTube", icon: "play" },
    ]],
    ["System", [
        { route: "/cockpit-media-manager/logs", file: "logs.html", label: "Logs", icon: "log" },
        { route: "/cockpit-media-manager/settings", file: "settings.html", label: "Settings", icon: "gear" },
    ]],
];

const mediaIcons = {
    log: '<path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5M9 13h7M9 17h7"/>',
    logo: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M10 9.5v5l4-2.5z"/>',
    grid: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    film: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 4v16M17 4v16M3 9h4M3 15h4M17 9h4M17 15h4"/>',
    edit: '<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M13 7l4 4"/>',
    audio: '<path d="M4 10v4M8 7v10M12 4v16M16 8v8M20 11v2"/>',
    copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
    search: '<circle cx="11" cy="11" r="6"/><path d="M20 20l-4.5-4.5"/>',
    download: '<path d="M12 4v11M7 10l5 5 5-5M5 20h14"/>',
    tv: '<rect x="3" y="6" width="18" height="13" rx="2"/><path d="M8 2l4 4 4-4M8 22h8"/>',
    play: '<rect x="3" y="5" width="18" height="14" rx="3"/><path d="M10 9v6l5-3z"/>',
    tree: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="3.5"/><path d="M12 3v5.5M20.5 14.5l-5.2-1.4M7.5 19.5l2.6-4.4"/>',
    shield: '<path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z"/>',
    lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
    refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>',
    gear: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.9 4.9 7 7M17 17l2.1 2.1M2 12h3M19 12h3M4.9 19.1 7 17M17 7l2.1-2.1"/>',
};

function mediaIcon(name) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("class", "ic");
    svg.setAttribute("aria-hidden", "true");
    svg.innerHTML = mediaIcons[name]; // constant strings only
    return svg;
}

const mediaRoot = document.documentElement;
const currentMediaPage = window.location.pathname.split("/").pop() || "index.html";
const standaloneShell = document.body.dataset.mediaShell === "standalone";
mediaRoot.classList.add("media-manager",
    ["index.html", "tvshows.html", "encode.html", "rename.html", "audio-languages.html", "youtube.html", "deduplication.html", "tree-size.html", "logs.html", "settings.html"]
        .includes(currentMediaPage) || standaloneShell ? "media-library" : "media-service");

const mediaSystemTheme = window.matchMedia("(prefers-color-scheme: dark)");
function updateMediaTheme(style) {
    let chosen = style;
    if (!chosen) {
        try { chosen = localStorage.getItem("shell:style") } catch { chosen = null }
    }
    chosen = chosen || "auto";
    mediaRoot.classList.toggle("media-dark", chosen === "dark" || (chosen === "auto" && mediaSystemTheme.matches));
}
window.addEventListener("storage", event => {
    if (event.key === "shell:style") updateMediaTheme();
});
window.addEventListener("cockpit-style", event => updateMediaTheme(event.detail?.style));
mediaSystemTheme.addEventListener("change", () => updateMediaTheme());
updateMediaTheme();

function mediaElement(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
}

const mediaMain = document.querySelector("main");
const mediaHeader = mediaMain.querySelector(":scope > header");

const shell = mediaElement("div", "mm-shell");
const topbar = mediaElement("div", "mm-topbar");
const brand = mediaElement("div", "mm-brand");
const logo = mediaElement("span", "mm-logo");
logo.append(mediaIcon("logo"));
const versionLabel = mediaElement("span", "mm-version");
brand.append(logo, mediaElement("span", "", standaloneShell ? document.title : "Media Manager"), versionLabel);
cockpit.spawn(["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "site-config", "--version"], { err: "ignore" })
    .then(output => {
        const reply = JSON.parse(output.trim().split("\n").at(-1));
        if (reply.result?.version) {
            versionLabel.textContent = `v${reply.result.version}`;
            brand.title = `Media Manager ${reply.result.version}`;
            mediaVersion = reply.result.version;
            addUpdateBadge();
        }
    })
    .catch(() => {});
/* Administrative access, shown the same way as in Settings, Storage Console and Cloud Sync:
   Administrator when it is on, Limited access when it is off. */
/* The title bar's version check and one-click update, once the version is known and administrative access is on. */
let mediaVersion = "", mediaAdmin = false, badgeAdded = false;
function addUpdateBadge() {
    if (badgeAdded || !mediaVersion || !mediaAdmin || standaloneShell || typeof PluginUpdate === "undefined") return;
    badgeAdded = true;
    brand.append(PluginUpdate.badge({ name: "Media Manager", repo: "rzv1dk/cockpit-media-manager", installer: "media-manager",
        version: mediaVersion, versionFile: "VERSION" }));
}
const adminChip = mediaElement("span", "mm-chip");
adminChip.hidden = true;
function showAdmin(current) {
    adminChip.hidden = current === "init" || current === undefined;
    if (adminChip.hidden) return;
    const admin = current !== "none";
    mediaAdmin = admin;
    addUpdateBadge();
    adminChip.className = admin ? "mm-chip" : "mm-chip warn";
    adminChip.title = admin ? "Administrative access is on" : "Turn on administrative access in Cockpit's top bar";
    adminChip.replaceChildren(mediaIcon(admin ? "shield" : "lock"), mediaElement("span", "", admin ? "Administrator" : "Limited access"));
    // Without administrative access only the lock screen shows, as in the other plugins; turning it on reloads the page.
    if (!admin && typeof Kit !== "undefined") {
        mediaRoot.classList.add("mm-locked");
        content.replaceChildren(Kit.lockScreen("Media Manager", "changes your media libraries and their connections"));
    } else if (admin && mediaRoot.classList.contains("mm-locked")) {
        window.location.reload();
    }
}
try {
    const superuser = cockpit.dbus(null, { bus: "internal" }).proxy("cockpit.Superuser", "/superuser");
    superuser.wait(() => showAdmin(superuser.Current));
    superuser.addEventListener("changed", () => showAdmin(superuser.Current));
} catch (error) {
    console.warn("Administrative access state unavailable", error);
}
const reload = mediaElement("button", "mm-iconbtn");
reload.type = "button";
reload.title = "Reload";
reload.setAttribute("aria-label", "Reload");
reload.append(mediaIcon("refresh"));
reload.addEventListener("click", () => window.location.reload());
topbar.append(brand, mediaElement("span", "mm-spacer"), adminChip, reload);
const row = mediaElement("div", "mm-main");
const content = mediaElement("div", "mm-content");

if (!standaloneShell) {
    const sidebar = mediaElement("nav", "mm-sidebar");
    sidebar.setAttribute("aria-label", "Media Manager");
    for (const [title, pages] of mediaSections) {
        if (title) sidebar.append(mediaElement("div", "mm-sec", title));
        for (const { route, file, label, icon } of pages) {
            const link = mediaElement("a");
            link.append(mediaIcon(icon), mediaElement("span", "", label));
            link.href = route;
            link.target = "_parent";
            if (currentMediaPage === file) {
                link.setAttribute("aria-current", "page");
                link.classList.add("active");
            }
            link.addEventListener("click", event => {
                if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                event.preventDefault();
                cockpit.jump(route);
            });
            sidebar.append(link);
        }
    }
    row.append(sidebar);
}

mediaMain.before(shell);
content.append(mediaMain);
row.append(content);
shell.append(topbar, row);
if (mediaHeader) mediaHeader.classList.add("mm-page-head");

/* Service pages keep their search or queue panel above the connection settings. */
const connectionPanel = mediaMain.querySelector(".media-connection");
const primaryPanel = mediaMain.querySelector(".search-panel, #queue-panel");
if (connectionPanel && primaryPanel) {
    connectionPanel.before(primaryPanel);
    const queueCleanup = mediaMain.querySelector("#cleanup-panel");
    if (queueCleanup) primaryPanel.after(queueCleanup);
}
