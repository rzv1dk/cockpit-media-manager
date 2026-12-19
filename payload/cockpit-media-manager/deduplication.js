"use strict";

const DEDUPLICATION = "/usr/local/libexec/cockpit-disk-usage-queue/deduplication.py";
const SITE_CONFIG = "/usr/local/libexec/cockpit-disk-usage-queue/site_config.py";
const ACTIONS = "/usr/local/libexec/cockpit-disk-usage-actions";
const $ = id => document.getElementById(id);
let scanProcess = null;
let groups = [];
let busy = false;
let scanned = 0;
const selected = new Set();

function size(bytes) {
    const units = ["B", "KiB", "MiB", "GiB", "TiB"];
    let value = bytes, unit = 0;
    while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit += 1 }
    return `${value.toFixed(unit && value < 10 ? 1 : 0)} ${units[unit]}`;
}

function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
        if (key === "class") node.className = value;
        else if (key === "text") node.textContent = value;
        else if (key === "style") node.style.cssText = value;  // CSSOM, which Cockpit's security policy allows; a style attribute is blocked
        else if (key in node) node[key] = value;
        else node.setAttribute(key, value);
    }
    node.append(...children.filter(child => child !== null && child !== undefined));
    return node;
}

function setStatus(id, text, error = false) {
    $(id).textContent = text || "";
    $(id).classList.toggle("error", Boolean(error));
}

function controls() {
    $("start").disabled = busy;
    $("cancel").disabled = !scanProcess;
    for (const input of $("dedup-form").querySelectorAll("input, select")) input.disabled = busy;
    $("delete").disabled = busy || selected.size === 0;
    $("select-suggested").disabled = busy || groups.length === 0;
    $("clear-selection").disabled = busy || selected.size === 0;
    $("delete").textContent = selected.size ? `Delete ${selected.size} selected…` : "Delete selected…";
    if ($("filter-value")) updateFilterCount();
}

/* A folder passed by Tree Size: /cockpit-media-manager/deduplication#/?folder=PATH */
function requestedFolder() {
    const fromCockpit = cockpit.location?.options?.folder;
    if (typeof fromCockpit === "string") return fromCockpit;
    const hash = window.location.hash, at = hash.indexOf("?");
    return at < 0 ? null : new URLSearchParams(hash.slice(at + 1)).get("folder");
}

async function loadRoots() {
    const box = $("roots");
    try {
        const process = cockpit.spawn(["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "site-config", "--show"], { err: "message" });
        const reply = JSON.parse((await process).trim().split("\n").at(-1));
        if (reply.error) throw new Error(reply.error);
        const { libraries, downloads } = reply.result.config;
        box.replaceChildren();
        if (!libraries.length && !downloads.length) {
            box.append(el("span", { class: "help", text: "No libraries are configured. Add them under Settings, Library folders." }));
            $("start").disabled = true;
            return;
        }
        const option = (path, label, checked) => el("label", { class: "check" },
            el("input", { type: "checkbox", name: "root", value: path, checked }),
            el("span", { text: label }), el("span", { class: "help mono", text: path }));
        for (const library of libraries) {
            const kind = library.type === "tvshows" ? "TV shows" : "Movies";
            box.append(option(library.path, library.name.toLowerCase() === kind.toLowerCase() ? library.name : `${library.name} · ${kind}`, true));
        }
        for (const folder of downloads) box.append(option(folder, "Downloads", false));
    } catch (error) {
        box.replaceChildren(el("span", { class: "help", text: `Could not read media roots: ${error.message}` }));
    }
}

function render(result) {
    $("summary").hidden = false;
    $("sum-groups").textContent = result.groups.length.toLocaleString();
    $("sum-files").textContent = result.scanned.toLocaleString();
    $("sum-space").textContent = size(result.reclaimable);
    $("results-panel").hidden = false;
    const container = $("groups");
    container.replaceChildren();
    if (!groups.length) {
        container.append(el("p", { class: "empty", text: "No duplicates found in the selected folders." }));
        controls();
        return;
    }
    if (result.truncated) container.append(el("p", { class: "mm-banner warn", text: "Only the 2,000 groups that free the most space are shown. Delete some, then scan again." }));
    const table = el("table", { class: "mm-grid" });
    table.append(el("thead", {}, el("tr", {},
        el("th", { class: "chk" }), el("th", { text: "File" }), el("th", { text: "Size" }), el("th", { text: "Modified" }), el("th", { text: "" }))));
    for (const [index, group] of groups.entries()) {
        const body = el("tbody", { class: "dedup-group" });
        body.append(el("tr", { class: "group-head" }, el("td", { colSpan: 5 },
            el("b", { text: group.label }),
            el("span", { class: "sub", text: ` · ${group.files.length} files · ${size(group.reclaimable)} reclaimable` }))));
        for (const file of group.files) {
            const box = el("input", { type: "checkbox", checked: selected.has(file.path) });
            box.setAttribute("aria-label", `Select ${file.path} for deletion`);
            box.addEventListener("change", () => {
                if (box.checked) selected.add(file.path); else selected.delete(file.path);
                const remaining = group.files.filter(f => !selected.has(f.path) && !f.deleted).length;
                if (box.checked && remaining === 0) {
                    selected.delete(file.path);
                    box.checked = false;
                    setStatus("action-status", "Keep at least one file in each group.", true);
                }
                controls();
            });
            const row = el("tr", { class: file.keep ? "keep" : "" },
                el("td", { class: "chk" }, file.deleted ? null : box),
                el("td", {}, el("div", { class: "mono", text: file.path }),
                    file.inDownloads ? el("div", { class: "sub", text: "In the downloads folder" }) : null),
                el("td", { text: size(file.size) }),
                el("td", { text: new Date(file.mtime * 1000).toLocaleDateString() }),
                el("td", { class: "act" }, file.deleted ? el("span", { class: "mm-badge", text: "Deleted" })
                    : file.keep ? el("span", { class: "mm-badge ok", text: "Keep" }) : null));
            body.append(row);
        }
        body.dataset.index = index;
        table.append(body);
    }
    container.append(table);
    controls();
}

$("dedup-form").addEventListener("submit", async event => {
    event.preventDefault();
    if (busy) return;
    const roots = [...document.querySelectorAll("input[name=root]:checked")].map(input => input.value);
    if (!roots.length) { setStatus("scan-status", "Select at least one folder.", true); return }
    const request = {
        mode: document.querySelector("input[name=mode]:checked").value,
        roots,
        minSize: Number($("min-size").value),
    };
    busy = true;
    groups = [];
    selected.clear();
    setStatus("action-status", "");
    setStatus("scan-status", "Starting scan…");
    scanProcess = cockpit.spawn(["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "deduplication"], { err: "message" });
    controls();
    let pending = "", reply = null;
    scanProcess.stream(chunk => {
        pending += chunk;
        const parts = pending.split("\n");
        pending = parts.pop();
        for (const line of parts) {
            try {
                const data = JSON.parse(line);
                if (data.progress) setStatus("scan-status", data.progress);
                else reply = data;
            } catch {
                reply = { error: "The deduplication helper returned an invalid response." };
            }
        }
    });
    scanProcess.input(`${JSON.stringify(request)}\n`);
    try {
        await scanProcess;
        if (!reply || reply.error) throw new Error(reply?.error || "No response from the deduplication helper.");
        groups = reply.result.groups;
        scanned = reply.result.scanned;
        setStatus("scan-status", `Scan finished: ${groups.length.toLocaleString()} duplicate groups.`);
        render(reply.result);
    } catch (error) {
        setStatus("scan-status", error.problem === "cancelled" ? "Scan cancelled." : error.message, error.problem !== "cancelled");
    } finally {
        scanProcess = null;
        busy = false;
        controls();
    }
});

$("cancel").addEventListener("click", () => scanProcess?.close("cancelled"));

$("select-suggested").addEventListener("click", () => {
    for (const group of groups)
        for (const file of group.files) if (!file.keep && !file.deleted) selected.add(file.path);
    render({ groups, scanned,
        reclaimable: groups.reduce((sum, g) => sum + g.reclaimable, 0) });
});

/* Select by filter: which files a field and test match, case-insensitively. */
function filterField(file, field) {
    const slash = file.path.lastIndexOf("/");
    const name = file.path.slice(slash + 1);
    if (field === "name") return name;
    if (field === "folder") return file.path.slice(0, Math.max(slash, 0)) || "/";
    if (field === "ext") return name.includes(".") ? name.slice(name.lastIndexOf(".") + 1) : "";
    return file.path;
}

function filterMatcher() {
    const field = $("filter-field").value, test = $("filter-test").value;
    let value = $("filter-value").value.trim().toLowerCase();
    if (!value) return null;
    if (field === "ext" && test !== "glob") value = value.replace(/^\./, "");
    let pattern = null;
    if (test === "glob") {
        const source = value.replace(/[.+^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*").replace(/\?/g, ".");
        pattern = new RegExp(`^${source}$`, "s");
    }
    return file => {
        const text = filterField(file, field).toLowerCase();
        switch (test) {
            case "not": return !text.includes(value);
            case "starts": return text.startsWith(value);
            case "ends": return text.endsWith(value);
            case "glob": return pattern.test(text);
            default: return text.includes(value);
        }
    };
}

function filterMatches() {
    const match = filterMatcher();
    return match ? groups.flatMap(group => group.files.filter(file => !file.deleted && match(file))) : [];
}

function updateFilterCount() {
    const has = $("filter-value").value.trim() !== "";
    const count = has ? filterMatches().length : 0;
    $("filter-count").textContent = has ? `${count.toLocaleString()} ${count === 1 ? "file matches" : "files match"}` : "";
    $("filter-select").disabled = busy || count === 0;
    $("filter-unselect").disabled = busy || count === 0;
}

function applyFilter(select) {
    const match = filterMatcher();
    if (!match) return;
    let changed = 0, kept = 0;
    for (const group of groups) {
        const live = group.files.filter(file => !file.deleted);
        for (const file of live) {
            if (!match(file)) continue;
            if (select && !selected.has(file.path)) { selected.add(file.path); changed++; }
            if (!select && selected.delete(file.path)) changed++;
        }
        if (select && live.length && live.every(file => selected.has(file.path))) {
            const keep = live.find(file => file.keep) || live[0];
            selected.delete(keep.path);
            changed--;
            kept++;
        }
    }
    render({ groups, scanned, reclaimable: groups.reduce((sum, g) => sum + g.reclaimable, 0) });
    setStatus("action-status", `${select ? "Selected" : "Unselected"} ${changed} ${changed === 1 ? "file" : "files"}.`
        + (kept ? ` Every copy matched in ${kept} ${kept === 1 ? "group" : "groups"}, so one was left unselected there.` : ""));
}

for (const id of ["filter-field", "filter-test", "filter-value"]) $(id).addEventListener("input", updateFilterCount);
$("filter-value").addEventListener("keydown", event => {
    if (event.key === "Enter") { event.preventDefault(); if (!$("filter-select").disabled) applyFilter(true); }
});
$("filter-select").addEventListener("click", () => applyFilter(true));
$("filter-unselect").addEventListener("click", () => applyFilter(false));

$("clear-selection").addEventListener("click", () => {
    selected.clear();
    for (const box of $("groups").querySelectorAll("input[type=checkbox]")) box.checked = false;
    controls();
});

$("delete").addEventListener("click", () => {
    const files = groups.flatMap(group => group.files).filter(file => selected.has(file.path) && !file.deleted);
    const total = files.reduce((sum, file) => sum + file.size, 0);
    $("confirm-text").textContent = `Delete ${files.length} ${files.length === 1 ? "file" : "files"} (${size(total)})?`;
    $("confirm-list").replaceChildren(...files.slice(0, 20).map(file => el("li", { text: file.path })),
        ...(files.length > 20 ? [el("li", { text: `…and ${files.length - 20} more` })] : []));
    $("confirm").showModal();
});

$("confirm").addEventListener("close", async () => {
    if ($("confirm").returnValue !== "delete") return;
    const files = groups.flatMap(group => group.files).filter(file => selected.has(file.path) && !file.deleted);
    busy = true;
    controls();
    let deleted = 0;
    const failures = [];
    for (const file of files) {
        setStatus("action-status", `Deleting ${deleted + failures.length + 1} of ${files.length}…`);
        try {
            await cockpit.spawn(["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "actions", "delete", file.path, file.fingerprint], { err: "message" });
            file.deleted = true;
            deleted += 1;
        } catch (error) {
            failures.push(`${file.path}: ${(error.message || "").replace(/^Error:\s*/, "")}`);
        }
        selected.delete(file.path);
    }
    for (const group of groups)
        group.reclaimable = group.files.filter(f => !f.keep && !f.deleted).reduce((sum, f) => sum + f.size, 0);
    busy = false;
    render({ groups, scanned,
        reclaimable: groups.reduce((sum, g) => sum + g.reclaimable, 0) });
    setStatus("action-status", failures.length
        ? `Deleted ${deleted}. ${failures.length} not deleted: ${failures.slice(0, 3).join("; ")}${failures.length > 3 ? "; …" : ""}`
        : `Deleted ${deleted} ${deleted === 1 ? "file" : "files"}.`, failures.length > 0);
});

controls();
loadRoots().then(() => {
    const folder = requestedFolder();
    if (!folder || !folder.startsWith("/")) return;
    // Scan just this folder: tick it (adding it when it's inside a library) and start.
    const box = $("roots");
    for (const input of box.querySelectorAll("input[name=root]")) input.checked = input.value === folder;
    if (![...box.querySelectorAll("input[name=root]")].some(input => input.value === folder)) {
        box.prepend(el("label", { class: "check" },
            el("input", { type: "checkbox", name: "root", value: folder, checked: true }),
            el("span", { text: "From Tree Size" }), el("span", { class: "help mono", text: folder })));
    }
    $("min-size").value = "1048576";
    setStatus("scan-status", `Scanning ${folder} from Tree Size…`);
    $("dedup-form").requestSubmit();
});
