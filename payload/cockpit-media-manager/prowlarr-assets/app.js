"use strict";

const get = id => document.getElementById(id);
const allIndexers = get("all-indexers");
const indexerOptions = get("indexer-options");
const searchButton = get("search-button");
let searchable = [];
let selected = new Set();
let refreshing = false;
let searching = false;
let saving = false;
let downloading = 0;
let updating = false;
let checkingVersion = false;
let update = null;
let releases = [];
let releaseTotal = null;
let searchNote = "";
let searchFailed = false;
let indexerNames = new Map();
let sortColumn = null;
let sortDirection = 1;
const releaseColumns = [
    ["Title", "title", release => release.title],
    ["Indexer", "indexer", release => release.indexer ?? `#${release.indexerId}`],
    ["Size", "size", release => size(release.size)],
    ["Age", "ageMinutes", release => age(release.ageMinutes)],
    ["Protocol", "protocol", release => protocolName(release.protocol)],
    ["Seeders", "seeders", release => peers(release, release.seeders)],
    ["Leechers", "leechers", release => peers(release, release.leechers)],
];
/* Prowlarr names the protocol ("torrent", "usenet"); older versions send its number. */
function protocolName(value) {
    const name = { 1: "usenet", 2: "torrent" }[value] ?? value;
    return name === "torrent" ? "Torrent" : name === "usenet" ? "Usenet" : "Unknown";
}
const isUsenet = release => protocolName(release.protocol) === "Usenet";
function peers(release, value) {
    if (isUsenet(release)) return "n/a";
    return Number.isFinite(value) && value >= 0 ? value.toLocaleString() : null;  // the table shows its placeholder
}
const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
const codecs = {
    h264: /(?:^|[^a-z0-9])(?:[hx][. -]?264|avc)(?=$|[^a-z0-9])/i,
    h265: /(?:^|[^a-z0-9])(?:[hx][. -]?265|hevc)(?=$|[^a-z0-9])/i,
    av1: /(?:^|[^a-z0-9])av1(?=$|[^a-z0-9])/i,
    vp9: /(?:^|[^a-z0-9])vp9(?=$|[^a-z0-9])/i,
};
const resolutions = {
    4320: /\b(?:4320p|8k|7680x4320)\b/i,
    2160: /\b(?:2160p|4k|uhd|(?:3840|4096)x2160)\b/i,
    1440: /\b(?:1440p|2560x1440)\b/i,
    1080: /\b(?:1080[pi]|1920x1080)\b/i,
    720: /\b(?:720p|1280x720)\b/i,
    576: /\b576[pi]\b/i,
    480: /\b480[pi]\b/i,
};

async function request(payload) {
    const process = cockpit.spawn(
        ["/usr/bin/timeout", "87s", "/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "prowlarr"],
        { err: "message" }
    );
    process.input(`${JSON.stringify(payload)}\n`);
    let output;
    try {
        output = await process;
    } catch (error) {
        if (payload.action === "download") {
            throw new Error("Cockpit could not confirm the download. Check your download client.");
        }
        if (payload.action === "update") {
            throw new Error("Cockpit could not confirm that the update started. Check System, Updates in Prowlarr before trying again.");
        }
        throw new Error(error.exit_status === 124
            ? "The request timed out."
            : "Could not run the local Prowlarr helper.");
    }
    let response;
    try {
        response = JSON.parse(output);
    } catch {
        throw new Error("The Prowlarr helper returned an invalid response.");
    }
    if (response.error) {
        const error = new Error(response.error);
        error.uncertain = response.uncertain === true;
        throw error;
    }
    return response;
}

function date(value) {
    const parsed = new Date(value ?? "");
    return Number.isFinite(parsed.getTime()) ? parsed.toLocaleString() : "—";
}

function words(value) {
    if (typeof value !== "string" || !value) return "—";
    return value.replace(/([a-z])([A-Z])/g, "$1 $2").replace(/^./, char => char.toUpperCase());
}

function size(bytes) {
    if (!Number.isFinite(bytes) || bytes <= 0) return "—";
    const units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
    let unit = 0;
    while (bytes >= 1024 && unit < units.length - 1) {
        bytes /= 1024;
        unit++;
    }
    return `${bytes.toLocaleString(undefined, { maximumFractionDigits: 1 })} ${units[unit]}`;
}

function age(minutes) {
    if (!Number.isFinite(minutes) || minutes < 0) return "—";
    if (minutes < 60) return `${Math.floor(minutes)} min`;
    if (minutes < 1440) return `${Math.floor(minutes / 60)} hr`;
    const days = Math.floor(minutes / 1440);
    return `${days.toLocaleString()} ${days === 1 ? "day" : "days"}`;
}

/* state: true or "error" shows red, "ok" shows green (connected / working). */
function message(target, text, state = false) {
    target.textContent = text;
    target.classList.toggle("error", state === true || state === "error");
    target.classList.toggle("ok", state === "ok");
}

function table(target, headings, records, empty, sort) {
    const container = get(target);
    if (!records.length) {
        message(container, empty);
        return;
    }
    container.classList.remove("error");
    const wrapper = document.createElement("div");
    wrapper.className = "table-wrap";
    const element = document.createElement("table");
    const header = element.createTHead().insertRow();
    for (const [index, name] of headings.entries()) {
        const cell = document.createElement("th");
        cell.scope = "col";
        if (sort && index < releaseColumns.length) {
            const key = releaseColumns[index][1];
            const button = document.createElement("button");
            button.type = "button";
            button.className = "sort";
            button.dataset.column = key;
            button.textContent = name;
            if (sortColumn === key) {
                cell.setAttribute("aria-sort", sortDirection === 1 ? "ascending" : "descending");
                const arrow = document.createElement("span");
                arrow.setAttribute("aria-hidden", "true");
                arrow.textContent = sortDirection === 1 ? " ↑" : " ↓";
                button.append(arrow);
            }
            button.addEventListener("click", () => sort(key));
            cell.append(button);
        } else {
            cell.textContent = name;
        }
        header.append(cell);
    }
    const body = element.createTBody();
    for (const values of records) {
        const row = body.insertRow();
        for (const value of values) {
            const cell = row.insertCell();
            if (value instanceof Node) cell.append(value);
            else cell.textContent = value ?? "—";
        }
    }
    wrapper.append(element);
    container.replaceChildren(wrapper);
}

function renderHealth(section) {
    const list = get("health");
    list.replaceChildren();
    const entries = section.error
        ? [{ type: "error", message: section.error }]
        : section.data;
    for (const entry of entries.length ? entries : [{ message: "No health warnings reported." }]) {
        const item = document.createElement("li");
        if (entry.type) item.className = entry.type === "error" ? "error" : "warning";
        item.textContent = entry.message || words(entry.type);
        list.append(item);
    }
}

function updateControls() {
    searchButton.disabled = refreshing || searching || saving || updating || downloading > 0 || !searchable.length
        || (!allIndexers.checked && !selected.size);
    get("refresh").disabled = refreshing || saving || updating;
    get("save-settings").disabled = refreshing || searching || saving || updating || downloading > 0;
    get("test-settings").disabled = get("save-settings").disabled;
    get("version-check").disabled = checkingVersion || saving || updating;
    for (const id of ["version-update", "update-shortcut"]) get(id).disabled = checkingVersion || searching || saving || updating || downloading > 0;
}

function updateIndexerOptions(indexers) {
    searchable = indexers.filter(indexer => indexer.enable && indexer.supportsSearch);
    selected = new Set(searchable.map(indexer => indexer.id).filter(id => selected.has(id)));
    indexerOptions.replaceChildren();
    for (const indexer of searchable) {
        const label = document.createElement("label");
        const input = document.createElement("input");
        input.type = "checkbox";
        input.checked = selected.has(indexer.id);
        input.disabled = allIndexers.checked;
        input.addEventListener("change", () => {
            if (input.checked) selected.add(indexer.id);
            else selected.delete(indexer.id);
            updateControls();
        });
        label.append(input, ` ${indexer.name}`);
        indexerOptions.append(label);
    }
    allIndexers.disabled = !searchable.length;
    if (!searchable.length) indexerOptions.textContent = "No searchable indexers available.";
    updateControls();
}

/* An indexer's health from Prowlarr's status: failing while it is held back after failures,
   a warning when it failed in the last day, otherwise working. */
function indexerHealth(indexer, status, unavailable) {
    if (!indexer.enable) return { text: "Disabled in Prowlarr", className: "" };
    if (unavailable) return { text: "Unavailable", className: "" };
    const until = Date.parse(status?.disabledTill ?? "");
    if (until > Date.now()) return { text: `Failing: skipped until ${new Date(until).toLocaleString()}`, className: "error" };
    const last = Date.parse(status?.mostRecentFailure ?? "");
    if (last > Date.now() - 86400000) return { text: "Working, failed recently", className: "warning" };
    return { text: "Working", className: "" };
}

function renderOverview(data) {
    const { system, health, indexers, indexerStatus, apps, activity } = data;
    const connected = !system.error;
    const now = new Date();
    message(get("connection-status"), connected ? `Connected · updated ${now.toLocaleTimeString()}` : "Disconnected", connected ? "ok" : "error");
    get("service-version").textContent = connected && system.data.version
        ? `Prowlarr ${system.data.version}` : "Prowlarr version unavailable";
    const warnings = health.data?.length ?? 0;
    const healthLabel = health.error ? "Health unavailable"
        : warnings ? `${warnings} health ${warnings === 1 ? "alert" : "alerts"}` : "Healthy";
    message(get("connection"), connected ? healthLabel : "Health unavailable",
        !connected || health.error ? "error" : warnings ? false : "ok");
    get("connection").classList.toggle("warning", connected && warnings > 0);
    get("refreshed").textContent = `Last refresh attempt: ${now.toLocaleString()}`;
    renderHealth(connected ? health : system);

    const configured = indexers.data ?? [];
    if (!indexers.error) indexerNames = new Map(configured.map(indexer => [indexer.id, indexer.name]));
    updateIndexerOptions(configured);
    if (indexers.error) {
        message(get("indexers"), indexers.error, true);
    } else {
        const statuses = new Map((indexerStatus.data ?? []).map(status => [status.indexerId, status]));
        let failing = 0;
        let recent = 0;
        const records = configured.map(indexer => {
            const status = statuses.get(indexer.id);
            const health = indexerHealth(indexer, status, indexerStatus.error);
            if (health.className === "error") failing += 1;
            if (health.className === "warning") recent += 1;
            const cell = document.createElement("span");
            cell.textContent = health.text;
            if (health.className) cell.className = health.className;
            return [indexer.name, protocolName(indexer.protocol), cell,
                indexerStatus.error ? "Unavailable" : date(status?.mostRecentFailure)];
        });
        table("indexers", ["Indexer", "Protocol", "Health", "Last failure"], records, "No indexers configured.");
        const enabled = configured.filter(indexer => indexer.enable).length;
        message(get("indexer-summary"), indexerStatus.error ? `Indexer failures unavailable: ${indexerStatus.error}`
            : failing ? `${failing} of ${enabled} enabled ${enabled === 1 ? "indexer is" : "indexers are"} failing. Prowlarr skips ${failing === 1 ? "it" : "them"} in searches until the time shown.`
            : recent ? `All enabled indexers are working. ${recent} failed in the last day.`
            : configured.length ? `All ${enabled} enabled ${enabled === 1 ? "indexer is" : "indexers are"} working.` : "",
        indexerStatus.error || failing ? "error" : recent ? false : configured.length ? "ok" : false);
    }

    if (apps.error) {
        message(get("apps"), apps.error, true);
    } else {
        const records = apps.data.map(app => [
            app.name, app.implementationName, app.enable ? "Enabled" : "Disabled", words(app.syncLevel),
        ]);
        table("apps", ["Application", "Type", "State", "Sync level"], records, "No applications configured.");
    }

    if (activity.error) {
        message(get("activity"), activity.error, true);
    } else {
        const names = new Map(configured.map(indexer => [indexer.id, indexer.name]));
        const eventNames = { releaseGrabbed: "Grab", indexerQuery: "Search", indexerRss: "RSS" };
        const records = activity.data.map(entry => [
            date(entry.date), names.get(entry.indexerId) ?? (entry.indexerId ? `#${entry.indexerId}` : "—"),
            eventNames[entry.eventType] ?? words(entry.eventType), entry.detail,
            entry.successful === true ? "Success" : entry.successful === false ? "Failed" : "—",
        ]);
        table("activity", ["Time", "Indexer", "Event", "Search or release", "Outcome"],
            records, "No matching activity recorded.");
    }
}

async function refresh() {
    refreshing = true;
    updateControls();
    message(get("connection-status"), "Refreshing…");
    message(get("connection"), "Refreshing…");
    get("connection").classList.remove("warning");
    try {
        renderOverview(await request({ action: "overview" }));
    } catch (error) {
        const failed = { error: error.message };
        renderOverview({
            system: failed, health: failed, indexers: failed, indexerStatus: failed,
            apps: failed, activity: failed,
        });
    } finally {
        refreshing = false;
        updateControls();
    }
}

async function search(event) {
    event.preventDefault();
    if (searchButton.disabled) return;
    const query = get("query").value.trim();
    const status = get("search-status");
    if (!query) {
        message(status, "Enter a release title or keywords.", true);
        return;
    }
    searching = true;
    updateControls();
    releases = [];
    releaseTotal = null;
    searchNote = "";
    searchFailed = false;
    get("search-results").replaceChildren();
    message(get("download-status"), "");
    message(status, "Searching Prowlarr…");
    try {
        const response = await request({
            action: "search", query, category: get("category").value,
            indexerIds: allIndexers.checked ? [] : [...selected],
        });
        const name = id => indexerNames.get(id) ?? `#${id}`;
        const failed = (response.failed ?? []).map(name);
        const skipped = (response.skipped ?? []).map(name);
        const searched = allIndexers.checked ? searchable.length : selected.size;
        const answered = (response.found ?? []).length;
        searchFailed = failed.length > 0 || skipped.length > 0;
        searchNote = [
            failed.length ? `Failed during the search, so results may be incomplete: ${failed.join(", ")}.` : "",
            skipped.length ? `Skipped because Prowlarr is holding ${skipped.length === 1 ? "it" : "them"} back after failures: ${skipped.join(", ")}.` : "",
            response.failed && !searchFailed ? `${answered} of ${searched} ${searched === 1 ? "indexer" : "indexers"} returned releases; none failed.` : "",
        ].filter(Boolean).map(text => ` ${text}`).join("");
        if (failed.length) void refresh();  // the indexer status shows the new failures
        if (!response.results.length) {
            message(status, `Prowlarr returned no releases.${searchNote || " Check Recent activity or Indexer status for failures."}`, searchFailed);
            return;
        }
        releases = response.results;
        releaseTotal = response.total;
        renderReleases();
    } catch (error) {
        message(status, error.message, true);
    } finally {
        searching = false;
        updateControls();
    }
}

function renderReleases(focusColumn) {
    if (releaseTotal === null) return;
    const codec = get("codec").value;
    const resolution = get("resolution").value;
    const minimum = get("min-size");
    const maximum = get("max-size");
    const min = minimum.value === "" ? null : minimum.valueAsNumber;
    const max = maximum.value === "" ? null : maximum.valueAsNumber;
    const seedersInput = get("min-seeders");
    const ageInput = get("max-age");
    const minSeeders = seedersInput.value === "" ? null : seedersInput.valueAsNumber;
    const maxAge = ageInput.value === "" ? null : ageInput.valueAsNumber;
    const protocol = get("protocol").value;
    const status = get("search-status");
    if (!minimum.validity.valid || !maximum.validity.valid || (min !== null && max !== null && min > max)) {
        get("search-results").replaceChildren();
        message(status, "Enter valid, non-negative sizes. Minimum size must not exceed maximum size.", true);
        return;
    }
    if (!seedersInput.validity.valid || !ageInput.validity.valid) {
        get("search-results").replaceChildren();
        message(status, "Enter a whole, non-negative number of seeders and a non-negative age in days.", true);
        return;
    }
    const ordered = releases.filter(release => {
        const title = (release.title ?? "").replaceAll("_", " ");
        if (codec && !codecs[codec].test(title)) return false;
        if (resolution && !resolutions[resolution].test(title)) return false;
        if (protocol && protocolName(release.protocol).toLowerCase() !== protocol) return false;
        if (minSeeders !== null && !(Number.isFinite(release.seeders) && release.seeders >= minSeeders)) return false;
        if (maxAge !== null && !(Number.isFinite(release.ageMinutes) && release.ageMinutes <= maxAge * 1440)) return false;
        if (min === null && max === null) return true;
        if (!Number.isFinite(release.size) || release.size <= 0) return false;
        const gib = release.size / 1024 ** 3;
        return (min === null || gib >= min) && (max === null || gib <= max);
    });
    if (sortColumn) {
        ordered.sort((left, right) => {
            const a = left[sortColumn];
            const b = right[sortColumn];
            if (a == null) return b == null ? 0 : 1;
            if (b == null) return -1;
            return sortDirection * (typeof a === "number" && typeof b === "number"
                ? a - b : collator.compare(String(a), String(b)));
        });
    }
    const records = ordered.map(release => [
        ...releaseColumns.map(([, , display]) => display(release)), downloadButton(release),
    ]);
    table("search-results", [...releaseColumns.map(([name]) => name), "Action"], records,
        "No releases match your filters.", key => {
        sortDirection = sortColumn === key ? -sortDirection : 1;
        sortColumn = key;
        renderReleases(key);
    });
    const count = ordered.length.toLocaleString();
    const loaded = releases.length.toLocaleString();
    const total = releaseTotal.toLocaleString();
    message(status, (releaseTotal > releases.length
        ? `Showing ${count} of ${loaded} loaded results. Prowlarr returned ${total}; narrow the search for more specific matches.`
        : `Showing ${count} of ${total} results.`) + searchNote, searchFailed);
    if (focusColumn) get("search-results").querySelector(`[data-column="${focusColumn}"]`)?.focus();
}

/* The Action cell: a Download button while the release can be sent, then what happened to it. */
function downloadButton(release) {
    const cell = document.createElement("div");
    cell.className = "grab";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "download-button";
    const labels = { ready: release.downloadError ? "Try again" : "Download", pending: "Check client", sending: "Sending…", sent: "Sent ✓" };
    button.textContent = labels[release.downloadState] ?? "Unavailable";
    button.disabled = !release.downloadToken || release.downloadState !== "ready";
    button.dataset.token = release.downloadToken ?? "";
    button.setAttribute("aria-label", `${button.textContent}: ${release.title ?? "release"}`);
    button.addEventListener("click", () => sendDownload(release));
    cell.append(button);
    const notes = {
        pending: ["warning", "Sent, but not confirmed. Check your download client before trying again."],
        sent: ["ok", "Sent to the download client."],
    };
    const [className, text] = release.downloadError && release.downloadState === "ready"
        ? ["error", release.downloadError] : notes[release.downloadState] ?? [];
    if (!release.downloadToken) cell.append(Object.assign(document.createElement("small"),
        { className: "muted", textContent: "Prowlarr gave no release id to send." }));
    else if (text) cell.append(Object.assign(document.createElement("small"), { className, textContent: text }));
    return cell;
}

async function sendDownload(release) {
    if (release.downloadState !== "ready" || saving) return;
    release.downloadState = "sending";
    downloading += 1;
    updateControls();
    renderReleases();
    const status = get("download-status");
    message(status, `Sending ${release.title} to Prowlarr’s download client…`);
    try {
        await request({ action: "download", token: release.downloadToken });
        release.downloadState = "sent";
        release.downloadError = "";
        message(status, `Sent ${release.title} to Prowlarr’s download client.`, "ok");
    } catch (error) {
        release.downloadState = error.uncertain === false ? "ready" : "pending";
        release.downloadError = error.message;
        message(status, `${release.title}: ${error.message}`, true);
    } finally {
        downloading -= 1;
        updateControls();
        renderReleases();
        get("search-results").querySelector(`button[data-token="${CSS.escape(release.downloadToken)}"]`)?.focus();
    }
}

function showSettings(connection) {
    const server = connection.server;
    const link = get("open-server");
    link.hidden = !server;
    if (server) link.href = `${server}/`;
    else get("connection-settings").open = true;
    get("server-url").value = server ?? "";
    get("api-key").placeholder = server ? "Saved key · enter a new key to replace it" : "";
    message(get("settings-status"), server ? `Saved server: ${server}` : "No server configured.");
}

async function changeConnection(action) {
    saving = true;
    updateControls();
    const key = get("api-key");
    const status = get("settings-status");
    message(status, action === "test" ? "Testing connection…" : "Saving connection…");
    const payload = { action, server: get("server-url").value.trim(), key: key.value.trim() };
    let changed = false;
    try {
        const result = await request(payload);
        if (action === "test") {
            message(status, `Connected to Prowlarr ${result.version}. No settings changed.`, "ok");
            return;
        }
        key.value = "";
        showSettings(result);
        message(status, `Saved and connected: ${result.server}`, "ok");  // the helper tests before saving
        selected.clear();
        allIndexers.checked = true;
        releases = [];
        releaseTotal = null;
        searchNote = "";
        searchFailed = false;
        get("search-results").replaceChildren();
        message(get("download-status"), "");
        message(get("search-status"), "Download sends the selected release to Prowlarr’s configured download client.");
        changed = true;
    } catch (error) {
        message(status, error.message, true);
    } finally {
        saving = false;
        updateControls();
    }
    if (changed) await Promise.all([refresh(), checkVersion()]);
}

/* Prowlarr's own version. Prowlarr installs updates itself unless it came as a Docker image or a package, which it
   reports; then the panel says how to update it and there is no button. */
const methods = { self: "Prowlarr itself", docker: "Docker image", package: "Package manager" };

function versionStatus(text, kind = "") {
    const badge = get("version-status");
    badge.textContent = text;
    badge.className = `pu-badge ${kind}`.trim();
}

function renderVersion() {
    const canUpdate = update?.method === "self" && Boolean(update.available);
    get("version-installed").textContent = update?.version ?? "—";
    get("version-newest").textContent = update ? update.available ?? update.version : "—";
    get("version-method").textContent = update ? update.script ? "Your update script" : methods[update.method] : "—";
    for (const id of ["version-update", "update-shortcut"]) get(id).hidden = !canUpdate;
    if (canUpdate) get("update-shortcut").textContent = `Update to ${update.available}`;
    const help = get("version-help");
    help.textContent = !update?.available || update.method === "self" ? ""
        : update.method === "docker"
            ? "This Prowlarr is a Docker image, so it can’t update itself. Pull the newer image and recreate the container, for example: docker compose pull prowlarr && docker compose up -d prowlarr"
            : `This Prowlarr is updated from outside Prowlarr. ${update.note || "Use the package manager it was installed with."}`;
    help.hidden = !help.textContent;
    updateControls();
}

async function checkVersion() {
    checkingVersion = true;
    versionStatus("Checking…");
    updateControls();
    try {
        update = await request({ action: "update-status" });
        versionStatus(update.available ? `Update available: ${update.available}` : "Up to date", update.available ? "info" : "ok");
    } catch (error) {
        update = null;
        versionStatus(error.message, "warn");
    } finally {
        checkingVersion = false;
        renderVersion();
    }
}

function confirmUpdate() {
    const message = [
        `Prowlarr ${update.version} will download and install ${update.available}, then restart. Searches, including those from TV Shows, Sonarr and Radarr, fail for a minute or two.`,
        update.major ? "This is a new major version. Read its release notes and back up Prowlarr first." : "",
        update.container ? "Prowlarr says it runs in a container. If that is a Docker image, update the image instead: this update would be lost when the container is recreated." : "",
    ].filter(Boolean).join("\n\n");
    const title = `Update Prowlarr to ${update.available}?`;
    if (typeof Kit !== "undefined" && Kit.confirm) return Kit.confirm({ title, message, confirmLabel: "Update" });
    return Promise.resolve(window.confirm(`${title}\n\n${message}`));
}

/* A change record for the Logs page. The update has already happened, so a failure here is only noted in the console. */
async function recordUpdate(from, to) {
    try {
        const user = (await cockpit.user())?.name ?? "";
        const process = cockpit.spawn(["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "record"],
            { superuser: "require", err: "message", environ: [`COCKPIT_MEDIA_MANAGER_USER=${user}`] });
        process.input(JSON.stringify({ action: "updated Prowlarr", details: `From ${from} to ${to}` }));
        await process;
    } catch (error) {
        console.warn("The Prowlarr update could not be recorded", error);
    }
}

const updatePoll = 3000;
const updateLimit = 5 * 60 * 1000;

async function updateProwlarr() {
    if (updating || !update?.available || !await confirmUpdate()) return;
    updating = true;
    updateControls();
    versionStatus("Starting the update…", "info");
    let failure = "";
    try {
        const started = await request({ action: "update", version: update.available });
        const until = Date.now() + updateLimit;
        let done = false;
        while (!done && !failure && Date.now() < until) {
            await new Promise(resolve => window.setTimeout(resolve, window.prowlarrTestPoll ?? updatePoll));
            let progress;
            try {
                progress = await request({ action: "update-progress", id: started.id });
            } catch {
                continue;  // one missed answer while Prowlarr restarts
            }
            if (progress.version === started.to) done = true;
            else if (progress.failed) failure = `Update failed: ${progress.failed}`;
            else versionStatus(progress.version ? `Installing ${started.to}…` : "Prowlarr is restarting…", "info");
        }
        if (done) {
            await recordUpdate(started.from, started.to);
        } else if (!failure) {
            failure = "Not confirmed after 5 minutes. Check System, Updates and the log files in Prowlarr.";
        }
    } catch (error) {
        failure = error.message;
    } finally {
        updating = false;
    }
    await Promise.all([refresh(), checkVersion()]);
    if (failure) versionStatus(failure, "bad");
}

allIndexers.addEventListener("change", () => updateIndexerOptions(searchable));
get("refresh").addEventListener("click", refresh);
get("search").addEventListener("submit", search);
get("release-filters").addEventListener("input", () => renderReleases());
get("clear-filters").addEventListener("click", () => {
    for (const id of ["codec", "resolution", "min-size", "max-size", "min-seeders", "max-age", "protocol"]) get(id).value = "";
    renderReleases();
});
get("settings").addEventListener("submit", event => {
    event.preventDefault();
    if (!get("save-settings").disabled) void changeConnection("save");
});
get("test-settings").addEventListener("click", () => void changeConnection("test"));
get("version-check").addEventListener("click", () => void checkVersion());
for (const id of ["version-update", "update-shortcut"]) get(id).addEventListener("click", () => void updateProwlarr());

async function init() {
    refreshing = true;
    updateControls();
    try {
        showSettings(await request({ action: "settings" }));
    } catch (error) {
        get("connection-settings").open = true;
        message(get("settings-status"), error.message, true);
    }
    await Promise.all([refresh(), checkVersion()]);
}

const systemTheme = window.matchMedia("(prefers-color-scheme: dark)");
function applyTheme(style = localStorage.getItem("shell:style") || "auto") {
    document.documentElement.classList.toggle("pf-v6-theme-dark",
        style === "dark" || (style === "auto" && systemTheme.matches));
}
window.addEventListener("storage", event => {
    if (event.key === "shell:style") applyTheme();
});
window.addEventListener("cockpit-style", event => applyTheme(event.detail?.style));
systemTheme.addEventListener("change", () => applyTheme());
applyTheme();
void init();
