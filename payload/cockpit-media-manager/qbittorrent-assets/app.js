"use strict";

const get = id => document.getElementById(id);
const compare = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
const queueRefreshMs = 8000;
let torrents = [];
let selectedHash;
const selected = new Set(); // torrents ticked for bulk actions
let shown = new Set(); // torrents the filters show
let queueRequest = 0;
let queueRequestsPending = 0;
let detailsRequest = 0;
let working = false;
let connection;
let sort = { key: "added_on", direction: -1 };

async function request(payload) {
    const process = cockpit.spawn(
        ["/usr/bin/timeout", "82s", "/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "qbittorrent", "--cockpit"], { err: "message" }
    );
    process.input(`${JSON.stringify({ ...payload, revision: connection?.revision })}\n`);
    let output;
    try {
        output = await process;
    } catch {
        throw new Error("The qBittorrent request did not complete. Refresh the queue before retrying a change.");
    }
    const data = JSON.parse(output);
    if (data.error) throw new Error(data.error);
    return data;
}

function node(tag, text, className) {
    const item = document.createElement(tag);
    if (text != null) item.textContent = text;
    if (className) item.className = className;
    return item;
}

/* state: true or "error" shows red, "ok" shows green (connected / working). */
function status(id, text, state = false) {
    const element = get(id);
    if (element.textContent !== text) element.textContent = text;
    element.classList.toggle("error", state === true || state === "error");
    element.classList.toggle("ok", state === "ok");
}

/* The kit's styled confirm, or the browser's if the kit didn't load. */
function confirmChange(title, message, confirmLabel, danger = false) {
    if (typeof Kit !== "undefined" && Kit.confirm) return Kit.confirm({ title, message, confirmLabel, danger });
    return Promise.resolve(window.confirm(`${title}\n\n${message}`));
}

function button(text, action, label) {
    const item = node("button", text);
    item.type = "button";
    if (label) item.setAttribute("aria-label", label);
    item.addEventListener("click", action);
    return item;
}

function table(headers, rows) {
    const wrapper = node("div", null, "table-wrap");
    const grid = node("table");
    const head = grid.createTHead().insertRow();
    for (const header of headers) {
        const cell = node("th");
        cell.scope = "col";
        if (header instanceof Node) {
            cell.append(header);
            if (header.dataset.key === sort.key) cell.setAttribute("aria-sort", sort.direction > 0 ? "ascending" : "descending");
        } else cell.textContent = header;
        head.append(cell);
    }
    const body = grid.createTBody();
    for (const row of rows) {
        const line = body.insertRow();
        for (const value of row) {
            const cell = line.insertCell();
            if (value instanceof Node) cell.append(value);
            else cell.textContent = value ?? "—";
        }
    }
    wrapper.append(grid);
    return wrapper;
}

function size(bytes) {
    if (!Number.isFinite(bytes) || bytes < 0) return "—";
    const units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
    let unit = 0;
    while (bytes >= 1024 && unit < units.length - 1) {
        bytes /= 1024;
        unit += 1;
    }
    return `${bytes.toLocaleString(undefined, { maximumFractionDigits: 1 })} ${units[unit]}`;
}

function eta(seconds) {
    if (!Number.isFinite(seconds) || seconds < 0 || seconds >= 8640000) return "—";
    if (seconds >= 86400) return `${Math.floor(seconds / 86400)}d ${Math.floor(seconds / 3600) % 24}h`;
    if (seconds >= 3600) return `${Math.floor(seconds / 3600)}h ${Math.floor(seconds / 60) % 60}m`;
    if (seconds >= 60) return `${Math.floor(seconds / 60)}m`;
    return `${seconds}s`;
}

const states = {
    downloading: "Downloading", forcedDL: "Forced download", stalledDL: "Stalled download",
    queuedDL: "Queued download", metaDL: "Fetching metadata", forcedMetaDL: "Fetching metadata",
    uploading: "Seeding", forcedUP: "Forced seeding", stalledUP: "Stalled seeding", queuedUP: "Queued to seed",
    stoppedDL: "Stopped", stoppedUP: "Completed · stopped", pausedDL: "Stopped", pausedUP: "Completed · stopped",
    checkingDL: "Checking files", queuedForChecking: "Queued for checking",
    checkingUP: "Checking files", checkingResumeData: "Checking resume data",
    error: "Error", missingFiles: "Missing files", moving: "Moving files", allocating: "Allocating", unknown: "Unknown",
};
const isStopped = state => ["stoppedDL", "stoppedUP", "pausedDL", "pausedUP"].includes(state);
const tags = torrent => (torrent.tags || "").split(",").map(tag => tag.trim()).filter(Boolean);
function matchesState(torrent, state) {
    if (state === "download") return ["downloading", "forcedDL", "stalledDL", "queuedDL", "metaDL", "forcedMetaDL"].includes(torrent.state);
    if (state === "seed") return ["uploading", "forcedUP", "stalledUP", "queuedUP"].includes(torrent.state);
    if (state === "stopped") return isStopped(torrent.state);
    if (state === "complete") return torrent.progress === 1 && torrent.completion_on > 0;
    if (state === "error") return ["error", "missingFiles"].includes(torrent.state);
    return true;
}

function progress(value) {
    const result = node("div", Number.isFinite(value) ? `${(100 * value).toFixed(1)}%` : "—");
    if (Number.isFinite(value)) {
        const bar = node("progress");
        bar.max = 1;
        bar.value = value;
        bar.setAttribute("aria-label", "Download progress");
        result.append(bar);
    }
    return result;
}

const columns = [
    ["Name", "name", row => row.name], ["State", "state", row => states[row.state] ?? row.state],
    ["Progress", "progress", row => progress(row.progress)], ["Size", "size", row => size(row.size)],
    ["Down", "dlspeed", row => `${size(row.dlspeed)}/s`], ["Up", "upspeed", row => `${size(row.upspeed)}/s`],
    ["ETA", "eta", row => eta(row.eta)], ["Ratio", "ratio", row => row.ratio?.toFixed(2)],
    ["Added", "added_on", row => row.added_on > 0 ? new Date(row.added_on * 1000).toLocaleDateString() : "—"],
    ["Category", "category", row => row.category || "—"], ["Tags", "tags", row => row.tags || "—"],
];

function updateOptions(id, values, all) {
    const select = get(id);
    const previous = select.value;
    const options = [...new Set(values.filter(Boolean))].sort(compare.compare);
    if (select.options.length === options.length + 1 &&
        options.every((value, index) => select.options[index + 1].value === value)) return;
    select.replaceChildren(new Option(all, ""), ...options.map(value => new Option(value, value)));
    if (options.includes(previous)) select.value = previous;
}

function renderQueue(focus) {
    const queue = get("queue");
    const active = queue.contains(document.activeElement) ? document.activeElement : null;
    const activeKey = focus || active?.dataset.key;
    const activeHash = active?.dataset.hash;
    const activeAction = active?.dataset.action;
    const scrollLeft = queue.firstElementChild?.scrollLeft ?? 0;
    const needle = get("filter").value.trim().toLowerCase();
    const category = get("category").value;
    const tag = get("tag").value;
    const visible = torrents.filter(row => row.name.toLowerCase().includes(needle)
        && matchesState(row, get("state").value) && (!category || category === row.category)
        && (!tag || tags(row).includes(tag)));
    visible.sort((a, b) => {
        const left = a[sort.key], right = b[sort.key];
        if (left == null) return right == null ? 0 : 1;
        if (right == null) return -1;
        return sort.direction * (typeof left === "number" && typeof right === "number"
            ? left - right : compare.compare(left, right));
    });
    for (const hash of [...selected]) if (!torrents.some(row => row.hash === hash)) selected.delete(hash);
    shown = new Set(visible.map(row => row.hash));
    updateBulk();
    get("count").textContent = `Showing ${visible.length} of ${torrents.length} torrents`;
    if (!visible.length) {
        queue.textContent = torrents.length ? "No torrents match these filters." : "The queue is empty.";
        return;
    }
    const visibleHashes = visible.map(row => row.hash);
    const ticked = visibleHashes.filter(hash => selected.has(hash)).length;
    const all = node("input");
    all.type = "checkbox";
    all.checked = ticked > 0 && ticked === visible.length;
    all.indeterminate = ticked > 0 && ticked < visible.length;
    all.disabled = working;
    all.dataset.action = "select-all";
    all.setAttribute("aria-label", "Select all shown torrents");
    all.addEventListener("change", () => {
        for (const hash of visibleHashes) all.checked ? selected.add(hash) : selected.delete(hash);
        renderQueue();
    });
    const headers = columns.map(([label, key]) => {
        const arrow = sort.key === key ? (sort.direction > 0 ? " ↑" : " ↓") : "";
        const control = button(`${label}${arrow}`, () => {
            sort = { key, direction: sort.key === key ? -sort.direction : 1 };
            renderQueue(key);
        }, label);
        control.className = "sort";
        control.dataset.key = key;
        return control;
    });
    const rows = visible.map(row => {
        const pick = node("input");
        pick.type = "checkbox";
        pick.checked = selected.has(row.hash);
        pick.disabled = working;
        pick.dataset.hash = row.hash;
        pick.dataset.action = "select";
        pick.setAttribute("aria-label", `Select ${row.name}`);
        pick.addEventListener("change", () => {
            pick.checked ? selected.add(row.hash) : selected.delete(row.hash);
            renderQueue();
        });
        const actions = node("div", null, "row-actions");
        const verb = isStopped(row.state) ? "Start" : "Stop";
        const toggle = button(verb, () => mutate({ action: verb.toLowerCase(), hash: row.hash },
            `${verb} request accepted for ${row.name}.`), `${verb}: ${row.name}`);
        toggle.disabled = working;
        const remove = button("Remove", () => void removeTorrent(row), `Remove torrent: ${row.name}`);
        remove.classList.add("remove-torrent");
        remove.disabled = working;
        const details = button("Details", () => showDetails(row.hash), `Details: ${row.name}`);
        for (const [control, action] of [[details, "details"], [toggle, "toggle"], [remove, "remove"]]) {
            control.dataset.hash = row.hash;
            control.dataset.action = action;
        }
        actions.append(details, toggle, remove);
        return [pick, ...columns.map(([, , render]) => render(row)), actions];
    });
    const wrapper = table([all, ...headers, "Actions"], rows);
    for (const line of wrapper.querySelectorAll("tbody tr")) {
        line.classList.toggle("selected", selected.has(line.querySelector("input[type=checkbox]")?.dataset.hash));
    }
    queue.replaceChildren(wrapper);
    wrapper.scrollLeft = scrollLeft;
    const next = activeAction === "select-all" ? all : activeKey ? headers.find(header => header.dataset.key === activeKey) :
        activeHash && queue.querySelector(`[data-hash="${CSS.escape(activeHash)}"][data-action="${activeAction}"]`);
    next?.focus({ preventScroll: true });
}

/* Health checks from the queue and qBittorrent's own state: errors are red, warnings amber. */
const LOW_SPACE = 20 * 1024 ** 3, VERY_LOW_SPACE = 5 * 1024 ** 3;
function healthChecks(data) {
    const checks = [];
    const server = data.server || {};
    const network = server.connection_status;
    if (network === "disconnected") checks.push(["error", "Network: disconnected. qBittorrent can't reach peers or trackers."]);
    else if (network === "firewalled") checks.push(["warning", "Network: firewalled. Incoming connections are blocked, so downloads may be slow."]);
    else if (network === "connected") checks.push(["ok", `Network: connected${server.dht_nodes != null ? ` · ${server.dht_nodes} DHT nodes` : ""}`]);
    else checks.push(["warning", "Network: qBittorrent didn't report its connection state."]);
    const free = server.free_space;
    if (free == null) checks.push(["warning", "Free space: not reported."]);
    else if (free < VERY_LOW_SPACE) checks.push(["error", `Free space: only ${size(free)} left on the download disk.`]);
    else if (free < LOW_SPACE) checks.push(["warning", `Free space: ${size(free)} left on the download disk.`]);
    else checks.push(["ok", `Free space: ${size(free)} on the download disk`]);
    const count = states => data.torrents.filter(row => states.includes(row.state)).length;
    const errored = count(["error", "missingFiles"]);
    const stalled = count(["stalledDL"]);
    const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
    checks.push(errored ? ["error", `${plural(errored, "torrent has", "torrents have")} errors or missing files.`]
        : ["ok", "No torrents with errors"]);
    checks.push(stalled ? ["warning", `${plural(stalled, "download is", "downloads are")} stalled (no peers sending data).`]
        : ["ok", "No stalled downloads"]);
    return checks;
}

function showHealth(checks) {
    const details = get("health-details");
    details.hidden = false;
    const errors = checks.filter(([level]) => level === "error").length;
    const warnings = checks.filter(([level]) => level === "warning").length;
    const alerts = errors + warnings;
    status("health-summary", alerts ? `${alerts} health ${alerts === 1 ? "alert" : "alerts"}` : "Healthy",
        errors ? "error" : warnings ? false : "ok");
    get("health-summary").classList.toggle("warning", !errors && warnings > 0);
    get("health").replaceChildren(...checks.map(([level, text]) => {
        const item = node("li", text);
        if (level !== "ok") item.className = level;
        return item;
    }));
    get("health-refreshed").textContent = `Checked ${new Date().toLocaleTimeString()}`;
}

function hideHealth(text) {
    get("health-details").hidden = !text;
    if (text) {
        status("health-summary", text, "error");
        get("health").replaceChildren(node("li", text, "error"));
    }
}

async function refresh(announce = true, automatic = false) {
    if (!connection) return;
    const sequence = ++queueRequest;
    queueRequestsPending += 1;
    if (announce) {
        status("status", "");
        status("connection-status", "Refreshing…");
    }
    try {
        const data = await request({ action: "overview" });
        if (sequence !== queueRequest || (automatic && (working || cockpit.hidden))) return;
        torrents = data.torrents;
        get("version").textContent = `qBittorrent ${data.version}`;
        updateOptions("category", torrents.map(row => row.category), "All categories");
        updateOptions("tag", torrents.flatMap(tags), "All tags");
        renderQueue();
        status("connection-status", "Connected", "ok");
        showHealth(healthChecks(data));
        if (get("queue-refresh-status")) {
            get("queue-refresh-status").textContent = `Updated ${new Date().toLocaleTimeString()} · Refreshes automatically while visible`;
        }
    } catch (error) {
        if (sequence === queueRequest && !(automatic && (working || cockpit.hidden))) {
            status("connection-status", "Disconnected", true);
            hideHealth("Health unavailable");
            if (automatic && get("queue-refresh-status")) {
                get("queue-refresh-status").textContent = `Auto-refresh failed: ${error.message} Showing the last loaded queue; will retry.`;
            } else {
                status("status", error.message, true);
            }
        }
    } finally {
        queueRequestsPending -= 1;
    }
}

function refreshVisibleQueue() {
    if (connection && !cockpit.hidden && !working && !queueRequestsPending) {
        void refresh(false, true);
    }
}

async function mutate(payload, success, followup) {
    if (working || !connection) return;
    working = true;
    renderQueue();
    status("status", "Applying change…");
    try {
        const data = await request(payload);
        status("status", success, "ok");
        if (followup) await followup(data);
    } catch (error) {
        status("status", error.message, true);
    } finally {
        working = false;
        await refresh(false);
    }
}

/* Ticked torrents the filters hide: bulk actions still apply to them, so the bar says how many. */
function hiddenSelected() {
    return [...selected].filter(hash => !shown.has(hash)).length;
}

function updateBulk() {
    const count = selected.size;
    const hidden = count ? hiddenSelected() : 0;
    get("bulk-count").textContent = count
        ? `${count} selected${hidden ? ` (${hidden} hidden by the filters)` : ""}` : "Tick torrents to act on several at once.";
    for (const id of ["bulk-start", "bulk-stop", "bulk-remove", "bulk-delete", "bulk-clear"]) {
        get(id).disabled = working || !connection?.configured || count === 0;
    }
}

async function bulk(action, deleteFiles = false) {
    if (working || !connection) return;
    const chosen = torrents.filter(row => selected.has(row.hash));
    if (!chosen.length) return;
    const count = chosen.length;
    const noun = count === 1 ? "torrent" : "torrents";
    const names = chosen.slice(0, 12).map(row => `• ${row.name}`).join("\n") +
        (count > 12 ? `\n…and ${count - 12} more` : "");
    const hidden = hiddenSelected();
    const hiddenNote = hidden ? `\n\n${hidden} of them ${hidden === 1 ? "is" : "are"} hidden by the current filters.` : "";
    if (action === "remove") {
        const [title, question, label] = deleteFiles
            ? [`Delete ${count} ${noun} and their files?`, "The downloaded files are deleted from disk permanently. This can't be undone.", "Delete with files"]
            : [`Remove ${count} ${noun} from qBittorrent?`, "Downloaded files stay on disk. Downloading and seeding stop.", "Remove"];
        if (!await confirmChange(title, `${question}${hiddenNote}\n\n${names}`, label, true)) return;
    } else if (hidden && !await confirmChange(`${action === "start" ? "Start" : "Stop"} ${count} ${noun}?`,
        `${hidden} of the selected torrents ${hidden === 1 ? "is" : "are"} hidden by the current filters.\n\n${names}`,
        action === "start" ? "Start" : "Stop")) return;
    const done = { start: `Started ${count} ${noun}.`, stop: `Stopped ${count} ${noun}.`,
        remove: deleteFiles ? `Deleted ${count} ${noun} and their files.` : `Removed ${count} ${noun} from the queue. Files kept.` }[action];
    void mutate({ action, hashes: chosen.map(row => row.hash), deleteFiles }, done, () => {
        if (action !== "remove") return;
        if (selectedHash && selected.has(selectedHash)) get("close-details").click();
        selected.clear();
    });
}

async function removeTorrent(torrent) {
    if (working || !connection) return;
    const stateNote = isStopped(torrent.state) ? "" : " Any downloading or seeding for this torrent will stop.";
    if (!await confirmChange("Remove this torrent from qBittorrent?", `${torrent.name}\n\nFiles on disk will be kept.${stateNote}`, "Remove", true)) return;
    void mutate({ action: "remove", hash: torrent.hash }, `Removed ${torrent.name} from the queue. Files kept.`, () => {
        if (selectedHash === torrent.hash) get("close-details").click();
        selected.delete(torrent.hash);
    });
}

const priorities = { 0: "Skip", 1: "Normal", 6: "High", 7: "Maximum" };

function duration(seconds) {
    if (!Number.isFinite(seconds) || seconds < 0) return null;
    return seconds < 60 ? `${seconds}s` : eta(seconds);
}

/* The torrent's state and transfer totals at a glance, as a two-column table (empty values are
   shown as the table's usual placeholder). */
function facts(torrent, properties) {
    const date = seconds => seconds > 0 ? new Date(seconds * 1000).toLocaleString() : null;
    const of = (have, total) => Number.isFinite(have) && have >= 0
        ? `${have}${Number.isFinite(total) && total >= 0 ? ` of ${total}` : ""}` : null;
    const rows = [
        ["State", states[torrent.state] ?? torrent.state],
        ["Progress", progress(torrent.progress)],
        ["Size", size(torrent.size)],
        ["Remaining", size(torrent.amount_left)],
        ["Downloaded", size(properties?.total_downloaded)],
        ["Uploaded", size(properties?.total_uploaded)],
        ["Ratio", Number.isFinite(torrent.ratio) ? torrent.ratio.toFixed(2) : null],
        ["Seeds", of(properties?.seeds ?? torrent.num_seeds, properties?.seeds_total)],
        ["Peers", of(properties?.peers ?? torrent.num_leechs, properties?.peers_total)],
        ["Pieces", of(properties?.pieces_have, properties?.pieces_num)],
        ["Time active", duration(properties?.time_elapsed)],
        ["Seeding time", duration(properties?.seeding_time)],
        ["Added", date(torrent.added_on)],
        ["Completed", date(torrent.completion_on)],
        ["Category", torrent.category || null],
        ["Tags", torrent.tags || null],
    ];
    if (torrent.has_metadata === false) rows.splice(1, 0, ["Metadata", "Still fetching: files appear once it arrives"]);
    const wrapper = table(["Detail", "Value"], rows);
    wrapper.classList.add("facts");
    return wrapper;
}
const trackerStates = ["Disabled", "Not contacted", "Working", "Updating", "Not working"];
async function showDetails(hash) {
    const sequence = ++detailsRequest;
    selectedHash = hash;
    get("details-panel").hidden = false;
    get("details").replaceChildren();
    status("details-status", "Loading torrent details…");
    try {
        const data = await request({ action: "details", hash });
        if (sequence !== detailsRequest) return;
        status("details-status", "");
        const target = get("details");
        const torrent = data.torrent;
        target.append(node("h3", torrent.name), node("p", `Save path: ${torrent.save_path}`, "path"));
        target.append(facts(torrent, data.properties));
        if (data.properties?.comment) target.append(node("p", `Comment: ${data.properties.comment}`, "path muted"));
        target.append(node("h3", "Trackers"));
        target.append(data.trackers.length ? table(["Host", "Status", "Seeds", "Leeches", "Message"], data.trackers.map(row => {
            const state = node("span", trackerStates[row.status] ?? "Unknown");
            if (row.status === 4) state.className = "error";
            return [row.host, state, row.num_seeds >= 0 ? row.num_seeds : null, row.num_leeches >= 0 ? row.num_leeches : null,
                row.message || null];
        })) : node("p", "No trackers reported."));
        target.append(node("h3", "Files"));
        if (!data.files.length) {
            target.append(node("p", "No files available yet. Magnet links need metadata before files can be selected."));
            return;
        }
        const checks = data.files.map(file => {
            const input = node("input");
            input.type = "checkbox";
            input.setAttribute("aria-label", `Select ${file.name}`);
            return input;
        });
        const selectAll = node("input");
        selectAll.type = "checkbox";
        selectAll.setAttribute("aria-label", "Select all files");
        selectAll.addEventListener("change", () => {
            for (const input of checks) input.checked = selectAll.checked;
        });
        const selector = node("select");
        selector.setAttribute("aria-label", "File priority");
        selector.append(...Object.entries(priorities).map(([id, name]) => new Option(name, id)));
        selector.value = "1";
        const controls = node("div", null, "actions");
        const allLabel = node("label");
        allLabel.append(selectAll, " Select all files");
        controls.append(allLabel, selector, button("Apply file priority", () => {
            const indexes = data.files.filter((_, index) => checks[index].checked).map(file => file.index);
            if (!indexes.length) return status("details-status", "Select at least one file.", true);
            void mutate({ action: "file-priority", hash, indexes, priority: Number(selector.value) }, "File priority updated.",
                () => selectedHash === hash ? showDetails(hash) : undefined);
        }));
        target.append(controls, table(["File", "Selected", "Size", "Progress", "Priority"],
            data.files.map((file, index) => [file.name, checks[index], size(file.size),
                progress(file.progress), priorities[file.priority] ?? file.priority])));
    } catch (error) {
        if (sequence === detailsRequest) status("details-status", error.message, true);
    }
}

async function addTorrent(event) {
    event.preventDefault();
    if (working) return;
    const magnet = get("magnet").value.trim();
    const file = get("torrent-file").files[0];
    if (Boolean(magnet) === Boolean(file)) return status("status", "Enter a magnet link or choose one .torrent file.", true);
    const payload = { action: "add", stopped: get("stopped").checked };
    if (magnet) {
        payload.magnet = magnet;
    } else {
        if (file.size > 2 * 1024 * 1024) return status("status", "Choose a .torrent file up to 2 MiB.", true);
        try {
            const bytes = new Uint8Array(await file.arrayBuffer());
            let text = "";
            for (let offset = 0; offset < bytes.length; offset += 16384) {
                text += String.fromCharCode(...bytes.subarray(offset, offset + 16384));
            }
            payload.torrent = btoa(text);
        } catch {
            return status("status", "Could not read the .torrent file.", true);
        }
    }
    await mutate(payload, "qBittorrent accepted the add request.", () => {
        get("magnet").value = "";
        get("torrent-file").value = "";
    });
}

/* qBittorrent's version against the newest release. qBittorrent can't update itself (its Web API has no such request),
   so the panel says how to, for the way it's installed when that can be told. */
const installedAs = { docker: "Docker container", podman: "Podman container", package: "Ubuntu or Debian package", other: "Installed by hand", unknown: "Not known" };
const backup = "Stop or finish active downloads first; the queue and settings are kept.";

function updateHelp(data) {
    const compose = tool => `Pull the newer image and recreate the container, for example: ${tool} compose pull qbittorrent && ${tool} compose up -d qbittorrent. ${backup}`;
    if (data.method === "docker" || data.method === "podman") return compose(data.method);
    if (data.method === "package") {
        return data.candidate
            ? `apt offers ${data.candidate}. Install it from the Updates page, or with: sudo apt install --only-upgrade ${data.package}. ${backup}`
            : `apt doesn’t offer a newer version yet. Refresh the package lists in Updates; Ubuntu and Debian often stay on an older qBittorrent, and its developers’ package source (ppa:qbittorrent-team/qbittorrent-stable, for Ubuntu) has newer ones.`;
    }
    if (data.method === "other") return `Replace the program with the newer one, the same way it was installed, then restart it. ${backup}`;
    return `qBittorrent runs on another server, or how it’s installed can’t be seen from here. Update its Docker image, or its package, on that server. ${backup}`;
}

function versionBadge(text, kind = "") {
    get("version-status").textContent = text;
    get("version-status").className = `pu-badge ${kind}`.trim();
}

let versionRequest = 0;
async function checkVersion(force = false) {
    const sequence = ++versionRequest;
    get("version-check").disabled = true;
    get("version-help").hidden = true;
    versionBadge("Checking…");
    try {
        const data = await request({ action: "version-status", force });
        if (sequence !== versionRequest) return;
        get("version-installed").textContent = data.version;
        get("version-newest").textContent = data.newest;
        get("version-method").textContent = installedAs[data.method] ?? installedAs.unknown;
        versionBadge(data.outdated ? `Update available: ${data.newest}` : "Up to date", data.outdated ? "info" : "ok");
        get("version-help").textContent = data.outdated ? updateHelp(data) : "";
        get("version-help").hidden = !data.outdated;
    } catch (error) {
        if (sequence !== versionRequest) return;
        for (const id of ["version-installed", "version-newest", "version-method"]) get(id).textContent = "…";
        versionBadge(error.message, "warn");
    } finally {
        if (sequence === versionRequest) get("version-check").disabled = false;
    }
}
get("version-check").addEventListener("click", () => void checkVersion(true));

get("refresh").addEventListener("click", () => {
    void refresh();
    if (selectedHash) void showDetails(selectedHash);
});
/* Shows the API key or the username and password fields, for the chosen sign-in. */
function showAuth() {
    for (const group of document.querySelectorAll("#connection-form [data-auth]")) group.hidden = group.dataset.auth !== get("auth").value;
}

function showConnection(settings) {
    connection = settings;
    const password = settings.auth === "password";
    get("open-server").hidden = !settings.configured;
    if (settings.configured) get("open-server").href = `${settings.server}/`;
    get("server-url").value = settings.server || "";
    get("auth").value = password ? "password" : "key";
    get("username").value = settings.username || "";
    get("api-key").value = "";
    get("password").value = "";
    // Saved secrets are never shown again; the placeholder says one is kept.
    get("api-key").placeholder = settings.configured && !password ? "Saved key · enter a replacement" : "";
    get("password").placeholder = settings.configured && password ? "Saved password · enter a replacement" : "";
    showAuth();
    const scheme = settings.configured && new URL(settings.server).protocol === "https:" ? "HTTPS" : "HTTP";
    get("connection-mode").textContent = !settings.configured
        ? "No connection is saved yet. Enter qBittorrent's Web UI URL and how to sign in below."
        : password
            ? `Saved ${scheme} Web API connection, signing in as ${settings.username}. The password is stored on this server for your account.`
            : `Saved ${scheme} Web API connection with an API key. The key is stored on this server for your account.`;
    updateBulk();
}

async function connectionAction(action) {
    if (working) return;
    const controls = ["test-connection", "save-connection", "server-url", "auth", "api-key", "username", "password"];
    const auth = get("auth").value;
    const payload = auth === "password"
        ? { action, server: get("server-url").value.trim(), auth, username: get("username").value.trim(), password: get("password").value }
        : { action, server: get("server-url").value.trim(), auth, key: get("api-key").value.trim() };
    const testing = action === "test-connection";
    const secret = auth === "password" ? "password" : "API key";
    if ((payload.key || payload.password) && /^http:\/\//i.test(payload.server)
            && !await confirmChange(`Send the ${secret} unencrypted?`, `HTTP sends your qBittorrent ${secret} unencrypted. Use HTTPS unless this is a private network.`, "Continue", true)) return;
    working = true;
    for (const id of controls) get(id).disabled = true;
    status("connection-result", testing ? "Testing connection…" : "Saving connection…");
    try {
        if (testing) {
            const data = await request(payload);
            status("connection-result", `Connected to qBittorrent ${data.version}. No settings changed.`, "ok");
        } else {
            const settings = await request(payload);
            detailsRequest += 1;
            selectedHash = undefined;
            torrents = [];
            get("details-panel").hidden = true;
            selected.clear();
            showConnection(settings);
            renderQueue();
            await refresh();
            status("connection-result", "Connection saved and working.", "ok");
            void checkVersion();
        }
    } catch (error) {
        status("connection-result", error.message, true);
    } finally {
        working = false;
        for (const id of controls) get(id).disabled = false;
        renderQueue();
    }
}

get("auth").addEventListener("change", showAuth);
get("test-connection").addEventListener("click", () => void connectionAction("test-connection"));
get("connection-form").addEventListener("submit", event => {
    event.preventDefault();
    void connectionAction("save-connection");
});
get("bulk-start").addEventListener("click", () => void bulk("start"));
get("bulk-stop").addEventListener("click", () => void bulk("stop"));
get("bulk-remove").addEventListener("click", () => void bulk("remove"));
get("bulk-delete").addEventListener("click", () => void bulk("remove", true));
get("bulk-clear").addEventListener("click", () => { selected.clear(); renderQueue() });
get("filter").addEventListener("input", () => renderQueue());
for (const id of ["state", "category", "tag"]) get(id).addEventListener("change", () => renderQueue());
get("close-details").addEventListener("click", () => {
    selectedHash = undefined;
    detailsRequest += 1;
    get("details-panel").hidden = true;
});
get("add").addEventListener("submit", addTorrent);

const systemTheme = window.matchMedia("(prefers-color-scheme: dark)");
function theme(style = localStorage.getItem("shell:style") || "auto") {
    document.documentElement.classList.toggle("pf-v6-theme-dark",
        style === "dark" || (style === "auto" && systemTheme.matches));
}
window.addEventListener("storage", event => {
    if (event.key === "shell:style") theme();
});
window.addEventListener("cockpit-style", event => theme(event.detail?.style));
systemTheme.addEventListener("change", () => theme());
theme();
async function init() {
    try {
        const settings = await request({ action: "connection" });
        showConnection(settings);
        if (!settings.configured) {
            status("connection-status", "Not connected", true);
            get("connection-form").closest("details").open = true;
            get("queue").textContent = "Save a qBittorrent connection to see the queue.";
            return;
        }
        void checkVersion();
        await refresh();
    } catch (error) {
        status("connection-status", "Disconnected", true);
        status("connection-result", error.message, true);
        get("connection-form").closest("details").open = true;
    }
}
void init();
window.setInterval(refreshVisibleQueue, queueRefreshMs);
cockpit.addEventListener("visibilitychange", refreshVisibleQueue);
