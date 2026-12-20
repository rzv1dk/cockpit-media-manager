"use strict";

/* Media Manager overview: the shared status tiles, library folders, recent activity and the version panel,
   in the same layout as every plugin's Overview. */

const QUEUE_DIR = "/usr/local/libexec/cockpit-disk-usage-queue";
const $ = id => document.getElementById(id);

const ICONS = {
    film: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 4v16M17 4v16M3 9h4M3 15h4M17 9h4M17 15h4"/>',
    edit: '<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M13 7l4 4"/>',
    audio: '<path d="M4 10v4M8 7v10M12 4v16M16 8v8M20 11v2"/>',
    copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
    tree: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="3.5"/><path d="M12 3v5.5M20.5 14.5l-5.2-1.4M7.5 19.5l2.6-4.4"/>',
    search: '<circle cx="11" cy="11" r="6"/><path d="M20 20l-4.5-4.5"/>',
    download: '<path d="M12 4v11M7 10l5 5 5-5M5 20h14"/>',
    play: '<rect x="3" y="5" width="18" height="14" rx="3"/><path d="M10 9v6l5-3z"/>',
    tv: '<rect x="3" y="6" width="18" height="13" rx="2"/><path d="M8 2l4 4 4-4M8 22h8"/>',
    gear: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.9 4.9 7 7M17 17l2.1 2.1M2 12h3M19 12h3M4.9 19.1 7 17M17 7l2.1-2.1"/>',
};

function icon(name) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("class", "ic");
    svg.setAttribute("aria-hidden", "true");
    svg.innerHTML = ICONS[name]; // constant strings only
    return svg;
}

function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
}

function jump(route) {
    return event => {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        cockpit.jump(route);
    };
}

async function helper(argv, payload) {
    const process = cockpit.spawn(argv, { err: "message" });
    if (payload !== undefined) process.input(`${JSON.stringify(payload)}\n`);
    const output = await process;
    const reply = JSON.parse(output.trim().split("\n").at(-1));
    if (reply?.error) throw new Error(reply.error);
    return reply && "result" in reply ? reply.result : reply;
}

const plural = (count, one, many) => `${count} ${count === 1 ? one : many}`;

/* The status tiles (the same as every plugin's Overview), filled in as each part loads. */
const stat = {};
const sink = () => ({ textContent: "" });  // the summaries the earlier link tiles showed; the status tiles replace them
const [tvshows, encode, rename, audio, dedupe, treeSize, prowlarr, qbittorrent, youtube, settings] = Array.from({ length: 10 }, sink);
const go = route => () => cockpit.jump(route);
function drawTiles() {
    const lib = stat.libraries, q = stat.queue, tv = stat.tv;
    const conn = c => !c ? "…" : c.error ? "Unavailable" : c.configured ? "Connected" : "Not set up";
    const connColor = c => !c ? "slate" : c.error ? "red" : c.configured ? "green" : "slate";
    $("status-tiles").replaceChildren(Kit.tiles([
        { icon: icon("gear"), color: !lib ? "slate" : lib.error ? "red" : lib.available < lib.total ? "amber" : "blue", label: "Libraries",
          value: !lib ? "…" : lib.error ? "?" : `${lib.available}/${lib.total}`, sub: !lib ? "" : lib.error ? "settings unavailable" : "available", onclick: go("/cockpit-media-manager/settings") },
        { icon: icon("film"), color: q?.running ? "teal" : "slate", label: "Encode queue", value: !q ? "…" : q.error ? "?" : String(q.running + q.queued),
          sub: !q ? "" : q.error ? "status unavailable" : q.running ? `${q.running} encoding` : q.queued ? "queued" : "queue is empty", onclick: go("/cockpit-media-manager/encode") },
        { icon: icon("tv"), color: tv?.missing ? "amber" : "green", label: "TV Shows", value: !tv ? "…" : tv.error ? "?" : String(tv.shows),
          sub: !tv ? "" : tv.error ? "watch list unavailable" : `watched${tv.missing ? ` · ${tv.missing} missing` : ""}`, onclick: go("/cockpit-media-manager/tvshows") },
        { icon: icon("download"), color: connColor(stat.qb), label: "qBittorrent", value: conn(stat.qb), sub: stat.qb?.host || "", onclick: go("/cockpit-media-manager/qbittorrent") },
        { icon: icon("search"), color: connColor(stat.pr), label: "Prowlarr", value: conn(stat.pr), sub: stat.pr?.host || "", onclick: go("/cockpit-media-manager/prowlarr") },
    ], "Status"));
}
drawTiles();

for (const link of document.querySelectorAll("[data-jump]")) link.addEventListener("click", jump(link.dataset.jump));

function badge(text, kind) {
    const span = el("span", `mm-badge ${kind || ""}`.trim(), text);
    return span;
}

async function loadFolders() {
    const rows = $("folder-rows");
    try {
        const described = await helper(["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "site-config", "--show"]);
        const { libraries, downloads: downloadFolders, excluded } = described.config;
        const state = new Map([...described.libraries, ...described.downloads].map(item => [item.path, item]));
        const available = libraries.filter(item => state.get(item.path)?.available).length;
        const movies = libraries.filter(item => item.type === "movies").length;
        $("setup-banner").hidden = libraries.length > 0;
        stat.libraries = { available, total: libraries.length }; drawTiles();
        rename.textContent = libraries.length
            ? `${plural(available, "library", "libraries")} available of ${libraries.length}` : "No libraries set up";
        dedupe.textContent = libraries.length
            ? `${plural(movies, "movie library", "movie libraries")}, ${plural(libraries.length - movies, "TV library", "TV libraries")}`
            : "No libraries set up";
        audio.textContent = libraries.length ? "Uses the libraries from Settings" : "No libraries set up";
        settings.textContent = `${plural(libraries.length, "library", "libraries")}, ${plural(downloadFolders.length, "downloads folder", "downloads folders")}, ${plural(excluded.length, "excluded folder", "excluded folders")}`;
        rows.replaceChildren();
        const entries = [
            ...libraries.map(item => [item.name, item.type === "tvshows" ? "TV shows" : "Movies", item.path]),
            ...downloadFolders.map(path => ["Downloads", "Downloads", path]),
        ];
        if (!entries.length) {
            const cell = el("td", "empty", "No folders are set up.");
            cell.colSpan = 4;
            const row = el("tr");
            row.append(cell);
            rows.append(row);
        }
        for (const [name, type, path] of entries) {
            const item = state.get(path);
            const status = item?.available ? badge("Available", "ok") : item?.exists ? badge("Empty", "warn") : badge("Not found", "bad");
            const row = el("tr");
            const statusCell = el("td");
            statusCell.append(status);
            row.append(el("td", "", name), el("td", "", type), el("td", "mono", path), statusCell);
            rows.append(row);
        }
        if (described.error) {
            $("setup-banner").hidden = false;
            $("setup-banner").firstChild.textContent = "The library settings could not be read, so media changes are switched off. ";
        }
    } catch (error) {
        rows.replaceChildren();
        const cell = el("td", "empty", `Could not read the library settings: ${error.message}`);
        cell.colSpan = 4;
        const row = el("tr");
        row.append(cell);
        rows.append(row);
        for (const node of [rename, dedupe, audio, settings]) node.textContent = "Settings unavailable";
        stat.libraries = { error: true }; drawTiles();
    }
}

async function loadQueue() {
    try {
        const jobs = await helper(["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "queue", "list"]);
        const running = jobs.filter(job => job.status === "running").length;
        const queued = jobs.filter(job => job.status === "queued").length;
        stat.queue = { running, queued }; drawTiles();
        encode.textContent = running || queued
            ? [running ? `${running} encoding` : "", queued ? `${queued} queued` : ""].filter(Boolean).join(", ")
            : "Queue is empty";
    } catch {
        stat.queue = { error: true }; drawTiles();
        encode.textContent = "Queue status unavailable";
    }
}

async function loadConnections() {
    const host = url => { try { return new URL(url).host } catch { return url } };
    const [qb, pr] = await Promise.allSettled([
        helper(["/usr/bin/timeout", "20s", "/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "qbittorrent", "--cockpit"], { action: "connection" }),
        helper(["/usr/bin/timeout", "20s", "/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "prowlarr"], { action: "settings" }),
    ]);
    qbittorrent.textContent = qb.status === "fulfilled"
        ? (qb.value.configured ? `Server: ${host(qb.value.server)}` : "Not set up")
        : "Connection unavailable";
    prowlarr.textContent = pr.status === "fulfilled"
        ? (pr.value.server ? `Server: ${host(pr.value.server)}` : "Not set up")
        : "Connection unavailable";
    youtube.textContent = "Shortcuts for an Emby library";
    stat.qb = qb.status === "fulfilled" ? { configured: !!qb.value.configured, host: qb.value.configured ? host(qb.value.server) : "" } : { error: true };
    stat.pr = pr.status === "fulfilled" ? { configured: !!pr.value.server, host: pr.value.server ? host(pr.value.server) : "" } : { error: true };
    drawTiles();
}

async function loadTvShows() {
    try {
        const result = await helper(["/usr/bin/timeout", "20s", "/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "tvshows"], { action: "settings" });
        const missing = result.shows.reduce((sum, show) => sum + (show.missing || 0), 0);
        stat.tv = { shows: result.shows.length, missing }; drawTiles();
        tvshows.textContent = result.shows.length
            ? `${plural(result.shows.length, "show", "shows")} watched${missing ? `, ${missing} missing` : ""}`
            : "No shows watched";
    } catch {
        stat.tv = { error: true }; drawTiles();
        tvshows.textContent = "Watch list unavailable";
    }
}

/* The installed version beside the newest on GitHub, with a one-click update through Updates' installer. */
async function loadVersion() {
    const holder = document.getElementById("version-panel");
    if (!holder || typeof PluginUpdate === "undefined") return;
    try {
        const output = await cockpit.spawn(["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "site-config", "--version"], { err: "ignore" });
        const version = JSON.parse(output.trim().split("\n").at(-1)).result?.version;
        if (!version) throw new Error("no version");
        holder.replaceChildren(PluginUpdate.panel({ name: "Media Manager", repo: "rzv1dk/cockpit-media-manager", installer: "media-manager",
            version, versionFile: "VERSION" }));
    } catch {
        const note = holder.querySelector(".empty") || holder.appendChild(el("p", "empty"));
        note.textContent = "The installed version couldn't be read. Updates > Plugins can still update Media Manager.";
    }
}

/* Recent activity: the newest entries from Logs. */
async function loadRecent() {
    const rows = $("recent-rows");
    try {
        // Change records are root-only, so read them with administrative access when it is on (as Logs does).
        const out = JSON.parse(await cockpit.spawn(["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "logs", "168"],
            { err: "message", superuser: "try" }));
        const list = (Array.isArray(out.entries) ? out.entries : []).slice(0, 6);
        const zone = out.timezone || undefined;  // the server's time zone, like Logs
        if (!list.length) { const td = el("td", "empty", "Nothing in the last 7 days."); td.colSpan = 3; const tr = el("tr"); tr.append(td); rows.replaceChildren(tr); return }
        rows.replaceChildren(...list.map(e => {
            const tr = el("tr");
            const what = el("td", "", e.title);
            if (e.message) what.append(el("div", "ts", e.message));
            const st = el("td");
            if (e.level === "error") st.append(badge("Failed", "bad"));
            let when;
            try { when = new Date(e.at * 1000).toLocaleString([], { timeZone: zone, day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) }
            catch { when = new Date(e.at * 1000).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) }
            tr.append(what, el("td", "nowrap", when), st);
            return tr;
        }));
    } catch (error) {
        const td = el("td", "empty", `Activity unavailable: ${error.message || error}`); td.colSpan = 3; const tr = el("tr"); tr.append(td); rows.replaceChildren(tr);
    }
}

void loadRecent();
void loadVersion();
void loadFolders();
void loadQueue();
void loadConnections();
void loadTvShows();
