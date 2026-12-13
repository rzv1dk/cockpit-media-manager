"use strict";

const get = id => document.getElementById(id);
const compare = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
const queueRefreshMs = 8000;
let torrents = [];
let selectedHash;
let queueRequest = 0;
let queueRequestsPending = 0;
let detailsRequest = 0;
let working = false;
let connection;
let sort = { key: "added_on", direction: -1 };

async function request(payload) {
    const process = cockpit.spawn(
        ["/usr/bin/timeout", "82s", "/usr/local/libexec/qbittorrent-cockpit", "--cockpit"], { err: "message" }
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

function status(id, text, error = false) {
    const element = get(id);
    if (element.textContent !== text) element.textContent = text;
    element.classList.toggle("error", error);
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
    stoppedDL: "Stopped", stoppedUP: "Completed · stopped", checkingDL: "Checking files",
    checkingUP: "Checking files", checkingResumeData: "Checking resume data",
    error: "Error", missingFiles: "Missing files", moving: "Moving files", allocating: "Allocating",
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
    get("count").textContent = `Showing ${visible.length} of ${torrents.length} torrents`;
    if (!visible.length) {
        queue.textContent = torrents.length ? "No torrents match these filters." : "The queue is empty.";
        return;
    }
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
        const actions = node("div", null, "row-actions");
        const verb = isStopped(row.state) ? "Start" : "Stop";
        const toggle = button(verb, () => mutate({ action: verb.toLowerCase(), hash: row.hash },
            `${verb} request accepted for ${row.name}.`), `${verb}: ${row.name}`);
        toggle.disabled = working;
        const remove = button("Remove", () => removeTorrent(row), `Remove torrent: ${row.name}`);
        remove.classList.add("remove-torrent");
        remove.disabled = working;
        const details = button("Details", () => showDetails(row.hash), `Details: ${row.name}`);
        for (const [control, action] of [[details, "details"], [toggle, "toggle"], [remove, "remove"]]) {
            control.dataset.hash = row.hash;
            control.dataset.action = action;
        }
        actions.append(details, toggle, remove);
        return [...columns.map(([, , render]) => render(row)), actions];
    });
    const wrapper = table([...headers, "Actions"], rows);
    queue.replaceChildren(wrapper);
    wrapper.scrollLeft = scrollLeft;
    const next = activeKey ? headers.find(header => header.dataset.key === activeKey) :
        activeHash && queue.querySelector(`[data-hash="${CSS.escape(activeHash)}"][data-action="${activeAction}"]`);
    next?.focus({ preventScroll: true });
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
        status("connection-status", "Connected");
        if (get("queue-refresh-status")) {
            get("queue-refresh-status").textContent = `Updated ${new Date().toLocaleTimeString()} · Refreshes automatically while visible`;
        }
    } catch (error) {
        if (sequence === queueRequest && !(automatic && (working || cockpit.hidden))) {
            status("connection-status", "Disconnected", true);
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
        status("status", success);
        if (followup) await followup(data);
    } catch (error) {
        status("status", error.message, true);
    } finally {
        working = false;
        await refresh(false);
    }
}

function removeTorrent(torrent) {
    if (working || !connection) return;
    const stateNote = isStopped(torrent.state) ? "" : " Any downloading or seeding for this torrent will stop.";
    if (!window.confirm(`Remove this torrent from qBittorrent?\n\n${torrent.name}\n\nFiles on disk will be kept.${stateNote}`)) return;
    void mutate({ action: "remove", hash: torrent.hash }, `Removed ${torrent.name} from the queue. Files kept.`, () => {
        if (selectedHash === torrent.hash) get("close-details").click();
        get("cleanup-panel").hidden = true;
        get("cleanup").replaceChildren();
    });
}

const priorities = { 0: "Skip", 1: "Normal", 6: "High", 7: "Maximum" };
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
        target.append(node("h3", data.torrent.name), node("p", `Save path: ${data.torrent.save_path}`, "path"));
        target.append(node("h3", "Trackers"));
        target.append(data.trackers.length ? table(["Host", "Status", "Seeds", "Leeches"], data.trackers.map(row => [
            row.host, trackerStates[row.status] ?? "Unknown", row.num_seeds >= 0 ? row.num_seeds : "—",
            row.num_leeches >= 0 ? row.num_leeches : "—",
        ])) : node("p", "No trackers reported."));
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

async function previewCleanup() {
    if (working || !connection || connection.custom || get("preview").disabled) return;
    const target = get("cleanup");
    target.replaceChildren();
    get("cleanup-panel").hidden = false;
    get("preview").disabled = true;
    get("include-seeding").disabled = true;
    status("cleanup-status", "Checking completed torrents and their saved files…");
    get("cleanup-status").focus();
    try {
        const includeSeeding = get("include-seeding").checked;
        const { entries, seedingCount } = await request({ action: "cleanup-preview", includeSeeding });
        if (!entries.length) return status("cleanup-status", !includeSeeding && seedingCount
            ? `No stopped torrents are 100% complete. ${seedingCount} completed torrents are still seeding or available to seed. Check the box above to review them.`
            : "No eligible torrents are 100% complete.");
        const checks = entries.map(entry => {
            const check = node("input");
            check.type = "checkbox";
            check.disabled = !entry.token;
            check.setAttribute("aria-label", `Remove from queue: ${entry.name}`);
            return check;
        });
        target.append(table(["Torrent", "Select", "State", "Saved files", "Verification"],
            entries.map((entry, index) => [entry.name, checks[index], entry.seeding ? "Seeding or available to seed" : "Stopped",
                entry.files, entry.reason ?? "Verified"])));
        const selectAll = node("input");
        selectAll.type = "checkbox";
        const verified = checks.filter(check => !check.disabled);
        const allLabel = node("label");
        allLabel.append(selectAll, " Select all verified");
        const actions = node("div", null, "actions");
        const remove = button("Remove from queue (keep files)", () => {
            const selection = entries.filter((_, index) => checks[index].checked);
            if (!selection.length) return status("cleanup-status", "Select at least one verified torrent.", true);
            const names = selection.map(entry => entry.name).join("\n");
            const seeding = selection.some(entry => entry.seeding) ? " Selected torrents will stop seeding." : "";
            if (!window.confirm(`Remove ${selection.length} torrent entries from qBittorrent? Downloaded files will stay on disk.${seeding}\n\n${names}`)) return;
            void mutate({ action: "cleanup", selection: selection.map(({ hash, expiry, token, seeding }) => ({ hash, expiry, token, seeding })) },
                "Cleanup finished. See results below.", data => {
                    target.replaceChildren(table(["Torrent", "Outcome"], data.results.map(result => [
                        selection.find(entry => entry.hash === result.hash)?.name,
                        result.warning ?? (result.removed ? "Removed from queue · files verified" : result.error),
                    ])));
                    status("cleanup-status", `${data.results.filter(row => row.removed).length} removed from the queue. See verification results above.`);
                });
        });
        remove.classList.add("remove-torrent");
        const updateSelection = () => {
            const count = verified.filter(check => check.checked).length;
            remove.disabled = count === 0;
            selectAll.checked = verified.length > 0 && count === verified.length;
            selectAll.indeterminate = count > 0 && count < verified.length;
        };
        selectAll.disabled = verified.length === 0;
        selectAll.addEventListener("change", () => {
            for (const check of verified) check.checked = selectAll.checked;
            updateSelection();
        });
        for (const check of verified) check.addEventListener("change", updateSelection);
        for (const check of verified) check.checked = true;
        updateSelection();
        actions.append(allLabel, remove);
        target.append(actions);
        status("cleanup-status", verified.length
            ? `${verified.length} verified torrent entries selected. Review the selection and confirm removal within five minutes.`
            : "None of these torrents passed file verification. See the reasons below.");
    } catch (error) {
        status("cleanup-status", error.message, true);
    } finally {
        get("preview").disabled = false;
        get("include-seeding").disabled = false;
    }
}

get("refresh").addEventListener("click", () => {
    void refresh();
    if (selectedHash) void showDetails(selectedHash);
});
function showConnection(settings) {
    connection = settings;
    get("open-server").href = `${settings.server}/`;
    get("server-url").value = settings.server;
    get("api-key").value = "";
    get("api-key").placeholder = settings.custom ? "Saved key · enter a replacement" : "";
    get("connection-mode").textContent = settings.custom
        ? `Using the saved ${new URL(settings.server).protocol === "https:" ? "HTTPS" : "HTTP"} Web API connection. The API key is stored on this server.`
        : "Using the built-in connection over restricted SSH. Its API key stays on the qBittorrent host.";
    get("restore-connection").hidden = !settings.custom;
    get("preview").hidden = settings.custom;
    get("cleanup-unavailable").hidden = !settings.custom;
}

async function connectionAction(action) {
    if (working) return;
    const controls = ["test-connection", "save-connection", "restore-connection", "server-url", "api-key"];
    const payload = { action, server: get("server-url").value.trim(), key: get("api-key").value.trim() };
    const testing = action === "test-connection";
    const testingDefault = testing && connection && !connection.custom && payload.server === connection.server && !payload.key;
    if (action !== "restore-connection" && !testingDefault && /^http:\/\//i.test(payload.server)
            && !window.confirm("HTTP sends your qBittorrent API key unencrypted. Continue with this HTTP connection?")) return;
    working = true;
    for (const id of controls) get(id).disabled = true;
    status("connection-result", testing ? "Testing connection…" : "Saving connection…");
    try {
        if (testing) {
            const data = await request(testingDefault ? { action: "overview" } : payload);
            status("connection-result", `Connected to qBittorrent ${data.version}. No settings changed.`);
        } else {
            const settings = await request(payload);
            detailsRequest += 1;
            selectedHash = undefined;
            torrents = [];
            get("details-panel").hidden = true;
            get("cleanup-panel").hidden = true;
            get("cleanup").replaceChildren();
            showConnection(settings);
            renderQueue();
            await refresh();
            status("connection-result", "Connection saved.");
        }
    } catch (error) {
        status("connection-result", error.message, true);
    } finally {
        working = false;
        for (const id of controls) get(id).disabled = false;
        renderQueue();
    }
}

get("test-connection").addEventListener("click", () => void connectionAction("test-connection"));
get("connection-form").addEventListener("submit", event => {
    event.preventDefault();
    void connectionAction("save-connection");
});
get("restore-connection").addEventListener("click", () => void connectionAction("restore-connection"));
get("filter").addEventListener("input", () => renderQueue());
for (const id of ["state", "category", "tag"]) get(id).addEventListener("change", () => renderQueue());
get("close-details").addEventListener("click", () => {
    selectedHash = undefined;
    detailsRequest += 1;
    get("details-panel").hidden = true;
});
get("add").addEventListener("submit", addTorrent);
get("preview").addEventListener("click", previewCleanup);
get("include-seeding").addEventListener("change", previewCleanup);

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
        showConnection(await request({ action: "connection" }));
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
