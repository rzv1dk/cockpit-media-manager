"use strict";

const TVSHOWS = "/usr/local/libexec/cockpit-disk-usage-queue/tvshows.py";
const $ = id => document.getElementById(id);
const QUALITY_LABELS = { 2160: "4K", 1080: "1080p", 720: "720p" };
const STATE_BADGES = {
    have: ["Have", "ok"], missing: ["Missing", "bad"], unaired: ["Not aired", ""],
    requested: ["Requested", "warn"], downloading: ["Downloading", "warn"], downloaded: ["Downloaded", "ok"],
};
let state = { shows: [], settings: null, connections: {}, open: null, status: null, filter: "missing", library: null, libraryAll: false };
try { if (localStorage.getItem("media-manager.tvshows.filter") === "all") state.filter = "all" } catch { /* storage unavailable */ }
let busy = false;

function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
        if (key === "text") node.textContent = value;
        else if (key === "class") node.className = value;
        else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
        else if (value === true) node.setAttribute(key, "");
        else if (key === "style") node.style.cssText = value;  // CSSOM, which Cockpit's security policy allows; a style attribute is blocked
        else if (value !== false && value !== null && value !== undefined) node.setAttribute(key, value);
    }
    node.append(...children.filter(child => child !== null && child !== undefined && child !== false));
    return node;
}

function setStatus(id, text, error = false) {
    $(id).textContent = text;
    $(id).classList.toggle("error", error);
}

/* One request to the helper; progress lines go to onProgress. */
async function call(action, fields = {}, onProgress) {
    const process = cockpit.spawn(["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "tvshows"], { err: "message" });
    let pending = "", reply = null;
    process.stream(chunk => {
        pending += chunk;
        const lines = pending.split("\n");
        pending = lines.pop();
        for (const line of lines) {
            if (!line.trim()) continue;
            try {
                const data = JSON.parse(line);
                if (data.progress) onProgress?.(data.progress);
                else reply = data;
            } catch {
                reply = { error: "The TV Shows helper returned an invalid response." };
            }
        }
    });
    process.input(`${JSON.stringify({ action, ...fields })}\n`);
    await process;
    if (!reply) throw new Error("No response from the TV Shows helper.");
    if (reply.error) throw new Error(reply.error);
    return reply.result;
}

function controls() {
    for (const button of document.querySelectorAll("main button:not([data-locked])")) button.disabled = busy;
    const ready = state.connections.emby && state.connections.prowlarr && state.connections.qbittorrent;
    $("tv-fetch-all").disabled = busy || !ready || !state.shows.length;
    $("tv-show-fetch").disabled = busy || !ready;
    $("tv-library-check").disabled = busy || !state.connections.emby;
    for (const button of document.querySelectorAll("[data-fetch]")) button.disabled = busy || !ready;
}

async function work(statusId, task) {
    if (busy) return;
    busy = true;
    controls();
    try {
        await task();
    } catch (error) {
        setStatus(statusId, error.message || String(error), true);
    } finally {
        busy = false;
        controls();
    }
}

function qualityBoxes(chosen, name, onChange) {
    return ["720", "1080", "2160"].map(q => {
        const box = el("input", { type: "checkbox", value: q, name, checked: chosen.includes(q) });
        box.addEventListener("change", () => onChange?.(box));
        return el("label", { class: "check" }, box, ` ${QUALITY_LABELS[q]}`);
    });
}

const ticked = container => [...container.querySelectorAll("input[type=checkbox]:checked")].map(box => box.value);

function when(seconds) {
    return seconds ? new Date(seconds * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "Not yet";
}

/* When a search that found nothing may run again by itself: "next try in 9 h". */
function nextTry(miss) {
    const hours = Math.ceil((miss.next - Date.now() / 1000) / 3600);
    return hours > 0 ? `next try in ${hours} h` : "next try at the next check";
}

function triedNote(miss) {
    return `Not found in ${miss.tries} ${miss.tries === 1 ? "search" : "searches"}, last on ${when(miss.at)}. `
        + "Checks of the whole watch list wait longer after each one; Get searches now.";
}

function banner() {
    const labels = { emby: "Emby", prowlarr: "Prowlarr", qbittorrent: "qBittorrent" };
    const missing = Object.keys(labels).filter(name => !state.connections[name]).map(name => labels[name]);
    const box = $("tv-banner");
    box.replaceChildren();
    const names = missing.length > 1 ? `${missing.slice(0, -1).join(", ")} and ${missing.at(-1)}` : missing[0];
    if (missing.length) box.append(`Save the ${names} connection${missing.length > 1 ? "s" : ""} in `,
        el("a", { href: "/cockpit-media-manager/settings", target: "_parent", text: "Settings" }),
        " to find and fetch episodes.");
}

function renderShows() {
    const body = $("tv-shows");
    body.replaceChildren();
    $("tv-empty").hidden = state.shows.length > 0;
    for (const show of state.shows) {
        const qualities = el("div", { class: "tv-qualities" }, ...qualityBoxes(show.qualities, `q-${show.id}`, async box => {
            const chosen = ticked(qualities);
            if (!chosen.length) {
                box.checked = true;
                setStatus("tv-list-status", "Keep at least one quality ticked.", true);
                return;
            }
            await work("tv-list-status", async () => {
                state.shows = (await call("set-qualities", { id: show.id, qualities: chosen })).shows;
                setStatus("tv-list-status", `${show.name}: ${chosen.map(q => QUALITY_LABELS[q]).join(", ")}.`);
            });
        }));
        body.append(el("tr", { class: state.open === show.id ? "keep" : "" },
            el("td", {}, el("b", { text: show.name }), show.year ? el("span", { class: "sub", text: ` (${show.year})` }) : null),
            el("td", {}, qualities),
            el("td", {}, show.missing === undefined ? el("span", { class: "sub", text: "Not checked" })
                : el("span", { class: `mm-badge ${show.missing ? "bad" : "ok"}`, text: show.missing ? `${show.missing} missing` : "None" })),
            el("td", { class: "sub", text: when(show.checked) }),
            el("td", { class: "act" },
                el("button", { type: "button", text: "Episodes", onclick: () => openShow(show.id) }),
                el("button", { type: "button", text: "Get missing", "data-fetch": "", onclick: () => fetchShow(show.id) }),
                el("button", { type: "button", class: "danger", text: "Remove", onclick: () => removeShow(show) }))));
    }
    controls();
}

/* A show on the watch list, or one from the library check. */
const findShow = id => state.shows.find(s => s.id === id) || state.library?.shows.find(s => s.id === id);

function renderEpisodes() {
    const show = findShow(state.open);
    const section = $("tv-episodes");
    section.hidden = !show;
    if (!show || !state.status) return;
    $("tv-episodes-heading").textContent = `Episodes: ${show.name}`;
    const c = state.status.counts;
    $("tv-episodes-summary").replaceChildren(
        ...[["have", "on disk"], ["missing", "missing"], ["wanted", "still to fetch"], ["unaired", "not aired yet"]]
            .map(([key, label]) => el("div", { class: "mm-tile" }, el("b", { text: String(c[key]) }), el("span", { text: label }))));
    $("tv-hint").hidden = !state.status.emptyHint;
    const source = state.status.source || {};
    $("tv-source").replaceChildren(...(source.source === "TVmaze"
        ? ["Episode list from ", source.url ? el("a", { href: source.url, target: "_blank", rel: "noopener noreferrer", text: "TVmaze" }) : "TVmaze",
            source.status ? ` (${source.status})` : "", ", compared with the files Emby has."]
        : [source.problem ? `Couldn't reach the episode guide (${source.problem}), so the list is Emby's own.`
            : "TVmaze doesn't know this show, so the list is Emby's own."]));
    const watched = state.status.watched !== false;
    $("tv-show-fetch").hidden = !watched;
    $("tv-not-watched").hidden = watched;
    const missingOnly = state.filter !== "all";
    const shown = state.status.episodes.filter(e => !missingOnly || (!e.have && e.hasAired));
    const seasons = new Map();
    for (const e of state.status.episodes) {
        if (!seasons.has(e.season)) seasons.set(e.season, { all: [], shown: [] });
        seasons.get(e.season).all.push(e);
    }
    for (const e of shown) seasons.get(e.season).shown.push(e);
    const container = $("tv-seasons");
    container.replaceChildren();
    if (!shown.length) {
        container.append(el("p", { class: "empty", text: missingOnly ? "No episodes are missing." : "Emby lists no episodes for this show." }));
        controls();
        return;
    }
    // One table for every season, so the columns line up all the way down.
    const table = el("table", { class: "mm-grid tv-episodes-table" },
        el("colgroup", {}, ...["code", "title", "aired", "state", "act"].map(name => el("col", { class: `col-${name}` }))),
        el("thead", {}, el("tr", {},
            el("th", { text: "Episode" }), el("th", { text: "Title" }), el("th", { text: "Aired" }),
            el("th", { text: "Status" }), el("th", { class: "act" }))));
    for (const [season, { all, shown: rows }] of seasons) {
        if (!rows.length) continue;
        const missing = all.filter(e => !e.have && e.hasAired).length;
        const pack = state.status.packs?.[season];
        const body = el("tbody", { class: "tv-season" });
        body.append(el("tr", { class: "tv-season-head" },
            el("th", { colSpan: 4, scope: "rowgroup" }, el("b", { text: `Season ${season}` }),
                el("span", { class: "sub", text: ` · ${all.length} episodes · ${missing} missing` }),
                pack ? el("span", { class: "sub", title: triedNote(pack), text: ` · season pack not found, ${nextTry(pack)}` }) : null),
            el("th", { class: "act" }, missing && watched ? el("button", {
                type: "button", text: "Get season", "data-fetch": "", onclick: () => fetchShow(show.id, season),
            }) : null)));
        for (const e of rows) {
            const miss = e.state === "missing" ? e.notFound : null;
            const [label, kind] = miss ? ["Not found", "bad"] : STATE_BADGES[e.state] || [e.state, ""];
            const detail = e.state === "downloading" ? `${label} ${Math.floor(e.progress * 100)}%` : label;
            body.append(el("tr", {},
                el("td", { class: "mono", text: `S${String(e.season).padStart(2, "0")}E${String(e.episode).padStart(2, "0")}` }),
                el("td", { class: "tv-title" }, e.name || "", e.release ? el("div", { class: "sub mono", text: e.release }) : null),
                el("td", { class: "sub", text: e.aired || "" }),
                el("td", { title: miss ? triedNote(miss) : null }, el("span", { class: `mm-badge ${kind}`.trim(), text: detail }),
                    miss ? el("div", { class: "sub", text: nextTry(miss) }) : null),
                el("td", { class: "act" }, !e.have && e.hasAired && watched ? el("button", {
                    type: "button", text: e.state === "missing" ? "Get" : "Get again", "data-fetch": "",
                    onclick: () => fetchShow(show.id, e.season, e.episode),
                }) : null)));
        }
        table.append(body);
    }
    container.append(table);
    controls();
}

function renderLibrary() {
    const result = state.library;
    $("tv-library-when").textContent = result ? `Checked ${when(result.at)}.` : "Not checked yet.";
    const body = $("tv-library");
    body.replaceChildren();
    if (!result) return;
    const watched = new Set(state.shows.map(s => s.id));
    const rows = result.shows.filter(s => state.libraryAll || s.missing || s.error);
    $("tv-library-empty").hidden = rows.length > 0;
    $("tv-library-empty").textContent = result.shows.length ? "No show in Emby is missing episodes." : "Emby has no TV shows.";
    for (const show of rows) {
        body.append(el("tr", { class: state.open === show.id ? "keep" : "" },
            el("td", {}, el("b", { text: show.name }), show.year ? el("span", { class: "sub", text: ` (${show.year})` }) : null),
            el("td", { class: "sub", text: show.status || "" }),
            el("td", { text: show.error ? "" : String(show.have) }),
            el("td", {}, show.error ? el("span", { class: "mm-badge warn", text: "Couldn't check" })
                : el("span", { class: `mm-badge ${show.missing ? "bad" : "ok"}`, text: show.missing ? `${show.missing} missing` : "None" })),
            el("td", { class: "sub", text: show.error ? show.error : show.unaired ? `${show.unaired} to come` : "" }),
            el("td", { class: "sub", text: show.source || "" }),
            el("td", { class: "act" },
                el("button", { type: "button", text: "Episodes", disabled: Boolean(show.error), onclick: () => openShow(show.id) }),
                watched.has(show.id) ? el("span", { class: "mm-badge ok", text: "Watched" })
                    : el("button", { type: "button", class: "primary", text: "Watch", onclick: () => watchFromLibrary(show) }))));
    }
    controls();
}

async function watchFromLibrary(show) {
    await work("tv-library-status", async () => {
        const qualities = state.settings.qualities;
        state.shows = (await call("add-show", { id: show.id, name: show.name, year: show.year ?? null, qualities })).shows;
        setStatus("tv-library-status", `${show.name} added to the watch list (${qualities.map(q => QUALITY_LABELS[q]).join(", ")}).`);
        renderShows();
        renderLibrary();
    });
}

function renderLast(run) {
    const box = $("tv-last");
    box.replaceChildren();
    if (!run) {
        box.append(el("p", { class: "sub", text: "No checks yet." }));
        return;
    }
    box.append(el("p", {}, `${when(run.at)} (${run.reason === "automatic" ? "automatic" : "by hand"}): `,
        el("b", { text: `${run.sent} sent to qBittorrent` }), runNote(run) ? ` · ${runNote(run)}` : ""));
    if (run.stopped) box.append(el("p", { class: "mm-status error", text: `Stopped early: ${run.stopped}` }));
    box.append(outcomeList(run.outcomes));
}

/* What a check of the whole watch list left for later, or "". */
function runNote(run) {
    const shows = run.waiting === 1 ? "1 show waits" : `${run.waiting} shows wait`;
    if (run.stopped) return run.waiting ? `${shows} for the next check` : "";
    if (run.limited) return `search limit reached; ${run.waiting ? shows : "the rest wait"} for the next check`;
    return "";
}

function outcomeList(outcomes) {
    const list = el("ul", { class: "tv-outcomes" });
    for (const o of outcomes) {
        const parts = [];
        if (o.sent.length) parts.push(`sent ${o.sent.map(s => `${s.code} (${s.quality})`).join(", ")}`);
        if (o.notFound.length) parts.push(`not found: ${o.notFound.join(", ")}`);
        if (o.errors.length) parts.push(`problems: ${o.errors.join("; ")}`);
        if (o.waiting) parts.push(`${o.waiting} not found lately, tried again later`);
        if (o.limited) parts.push("more to search next time");
        list.append(el("li", {}, el("b", { text: o.show }), `: ${parts.join(" · ") || "nothing missing to fetch"}`));
    }
    return list;
}

async function load() {
    try { state.library = await call("library-results") } catch { state.library = null }
    const result = await call("settings");
    state.shows = result.shows;
    state.settings = result.settings;
    state.connections = result.connections;
    banner();
    $("tv-new-qualities").replaceChildren(...qualityBoxes(state.settings.qualities, "new"));
    $("tv-default-qualities").replaceChildren(...qualityBoxes(state.settings.qualities, "default"));
    $("tv-auto-on").checked = state.settings.auto;
    $("tv-interval").value = String(state.settings.interval);
    $("tv-category").value = state.settings.category;
    renderShows();
    renderLast(result.lastRun);
    renderLibrary();
    void loadLibraries();
}

function renderLibraries(libraries) {
    $("tv-emby").hidden = !libraries;
    if (!libraries) return;
    const body = $("tv-libraries");
    body.replaceChildren();
    if (!libraries.length) {
        body.append(el("tr", {}, el("td", { class: "sub", text: "Emby has no TV libraries." })));
        return;
    }
    for (const library of libraries) {
        body.append(el("tr", {},
            el("td", {}, el("b", { text: library.name })),
            el("td", {}, el("span", { class: `mm-badge ${library.missing ? "ok" : "bad"}`,
                text: library.missing ? "Missing episodes shown" : "Missing episodes not shown" })),
            el("td", { class: "act" }, library.missing ? null : el("button", {
                type: "button", class: "primary", text: "Turn on in Emby",
                onclick: () => work("tv-emby-status", async () => {
                    setStatus("tv-emby-status", `Turning it on for ${library.name}…`);
                    const result = await call("emby-enable-missing", { id: library.id });
                    renderLibraries(result.libraries);
                    setStatus("tv-emby-status", `Turned on for ${result.name}. Emby is scanning its libraries; missing episodes appear when the scan finishes.`);
                }),
            }))));
    }
    controls();
}

async function loadLibraries() {
    if (!state.connections.emby) return renderLibraries(null);
    try {
        renderLibraries((await call("emby-tv-libraries")).libraries);
    } catch (error) {
        renderLibraries([]);
        setStatus("tv-emby-status", error.message || String(error), true);
    }
}

async function openShow(id, quiet = false, refresh = false) {
    if (state.open !== id) {
        state.status = null;
        $("tv-seasons").replaceChildren();
        $("tv-episodes-summary").replaceChildren();
        $("tv-hint").hidden = true;
    }
    state.open = id;
    const show = findShow(id);
    $("tv-episodes").hidden = false;
    $("tv-episodes-heading").textContent = `Episodes: ${show ? show.name : ""}`;
    renderShows();
    await work("tv-episodes-status", async () => {
        if (!quiet) setStatus("tv-episodes-status", "Comparing Emby's files with the episode guide…");
        state.status = await call("status", { id, refresh });
        const show = state.shows.find(s => s.id === id);
        if (show) show.missing = state.status.counts.missing;
        if (!quiet) setStatus("tv-episodes-status", "");
        renderShows();
        renderEpisodes();
        $("tv-episodes").scrollIntoView({ block: "start", behavior: "smooth" });
    });
}

async function fetchShow(id, season = null, episode = null) {
    const statusId = state.open === id ? "tv-episodes-status" : "tv-list-status";
    await work(statusId, async () => {
        const outcome = await call("fetch", { id, season, episode }, text => setStatus(statusId, text));
        const sent = outcome.sent.length;
        const problems = outcome.errors.length ? ` Problems: ${outcome.errors.join("; ")}.` : "";
        setStatus(statusId, `${sent ? `Sent ${sent} to qBittorrent.` : "Nothing was sent."}`
            + (outcome.notFound.length ? ` Not found in the chosen qualities: ${outcome.notFound.join(", ")}.` : "")
            + (!sent && !outcome.notFound.length && !outcome.errors.length ? " Nothing is missing, or it was sent already." : "")
            + (outcome.limited ? " Search limit reached; run it again for the rest." : "") + problems,
            outcome.errors.length > 0 && !sent);
        state.shows = (await call("settings")).shows;
        renderShows();
    });
    if (state.open === id) await openShow(id, true);
}

async function removeShow(show) {
    if (!await Kit.confirm({ title: `Stop watching ${show.name}`, message: "Nothing is deleted from Emby, qBittorrent or your library.", confirmLabel: "Stop watching" })) return;
    await work("tv-list-status", async () => {
        state.shows = (await call("remove-show", { id: show.id })).shows;
        if (state.open === show.id) { state.open = null; state.status = null; }
        setStatus("tv-list-status", `${show.name} is no longer watched.`);
        renderShows();
        renderLibrary();
        renderEpisodes();
    });
}

$("tv-add").addEventListener("submit", event => {
    event.preventDefault();
    work("tv-add-status", async () => {
        setStatus("tv-add-status", "Searching Emby…");
        const { matches } = await call("search-series", { query: $("tv-query").value });
        const list = $("tv-matches");
        list.replaceChildren();
        setStatus("tv-add-status", matches.length ? "" : "No show by that name in Emby.");
        for (const match of matches) {
            const watched = state.shows.some(s => s.id === match.id);
            list.append(el("li", {}, el("span", {}, el("b", { text: match.name }), match.year ? ` (${match.year})` : ""),
                el("button", {
                    type: "button", text: watched ? "On the watch list" : "Add", disabled: watched, "data-locked": watched,
                    onclick: () => work("tv-add-status", async () => {
                        const qualities = ticked($("tv-new-qualities"));
                        if (!qualities.length) throw new Error("Tick at least one quality.");
                        state.shows = (await call("add-show", { ...match, qualities })).shows;
                        list.replaceChildren();
                        $("tv-query").value = "";
                        setStatus("tv-add-status", `${match.name} added.`);
                        renderShows();
                        openShow(match.id);
                    }),
                })));
        }
    });
});

$("tv-fetch-all").addEventListener("click", async () => {
    await work("tv-list-status", async () => {
        const run = await call("fetch-all", {}, text => setStatus("tv-list-status", text));
        const note = runNote(run);
        setStatus("tv-list-status", run.stopped ? `Sent ${run.sent} to qBittorrent, then stopped: ${run.stopped}`
            : `Sent ${run.sent} to qBittorrent.${note ? ` ${note[0].toUpperCase()}${note.slice(1)}.` : ""}`, Boolean(run.stopped));
        renderLast(run);
        state.shows = (await call("settings")).shows;
        renderShows();
    });
    if (state.open && state.shows.some(s => s.id === state.open)) await openShow(state.open, true);
});

$("tv-show-fetch").addEventListener("click", () => state.open && fetchShow(state.open));
$("tv-library-check").addEventListener("click", () => work("tv-library-status", async () => {
    state.library = await call("library-check", {}, text => setStatus("tv-library-status", text));
    const missing = state.library.shows.filter(s => s.missing).length;
    setStatus("tv-library-status", `Checked ${state.library.shows.length} shows; ${missing} ${missing === 1 ? "is" : "are"} missing episodes.`);
    renderLibrary();
}));
$("tv-library-all").addEventListener("change", () => { state.libraryAll = $("tv-library-all").checked; renderLibrary(); });
$("tv-show-refresh").addEventListener("click", () => state.open && openShow(state.open, false, true));
$("tv-filter").value = state.filter;
$("tv-filter").addEventListener("change", () => {
    state.filter = $("tv-filter").value;
    try { localStorage.setItem("media-manager.tvshows.filter", state.filter) } catch { /* storage unavailable */ }
    renderEpisodes();
});

$("tv-auto").addEventListener("submit", event => {
    event.preventDefault();
    work("tv-auto-status", async () => {
        const qualities = ticked($("tv-default-qualities"));
        state.settings = (await call("save-settings", {
            auto: $("tv-auto-on").checked, interval: Number($("tv-interval").value),
            category: $("tv-category").value.trim(), qualities,
        })).settings;
        $("tv-new-qualities").replaceChildren(...qualityBoxes(state.settings.qualities, "new"));
        setStatus("tv-auto-status", state.settings.auto ? "Saved. Automatic checks are on." : "Saved. Automatic checks are off.");
    });
});

load().catch(error => setStatus("tv-list-status", error.message || String(error), true));
