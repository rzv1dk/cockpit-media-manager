"use strict";

const ENTRY = "/usr/local/libexec/cockpit-media-manager";
const $ = id => document.getElementById(id);
let scanProcess = null;
let groups = [];
let busy = false;
let scanned = 0;
let seedingCheck = "none";
let addedLabel = "";
const selected = new Set();
const ADDED_KEY = "media-manager.deduplication.added";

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
        const process = cockpit.spawn(["/usr/bin/python3", "-I", ENTRY, "site-config", "--show"], { err: "message" });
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
        container.append(el("p", { class: "empty", text: addedLabel
            ? `No duplicates with a copy added in the ${addedLabel} found in the selected folders.`
            : "No duplicates found in the selected folders." }));
        controls();
        return;
    }
    if (result.truncated) container.append(el("p", { class: "mm-banner warn", text: "Only the 2,000 groups that free the most space are shown. Delete some, then scan again." }));
    if (seedingCheck === "failed") container.append(el("p", { class: "mm-banner warn", text: "Could not check qBittorrent, so copies it is still seeding are not marked. Copies in a downloads folder are not deleted until qBittorrent can be checked." }));
    const table = el("table", { class: "mm-grid" });
    table.append(el("thead", {}, el("tr", {},
        el("th", { class: "chk" }), el("th", { text: "File" }), el("th", { text: "Size" }), el("th", { text: "Added" }), el("th", { text: "Modified" }), el("th", { text: "" }))));
    for (const [index, group] of groups.entries()) {
        const body = el("tbody", { class: "dedup-group" });
        body.append(el("tr", { class: "group-head" }, el("td", { colSpan: 6 },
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
                    file.inDownloads ? el("div", { class: "sub", text: file.seeding
                        ? "In the downloads folder and still in qBittorrent's queue, so it is not deleted until the torrent is removed there"
                        : "In the downloads folder" }) : null,
                    file.error && !file.deleted ? el("div", { class: "sub", text: `Not deleted: ${file.error}` }) : null),
                el("td", { text: size(file.size) }),
                el("td", { text: new Date(file.added * 1000).toLocaleDateString() }),
                el("td", { text: new Date(file.mtime * 1000).toLocaleDateString() }),
                el("td", { class: "act" }, file.deleted ? el("span", { class: "mm-badge", text: "Deleted" }) : null,
                    !file.deleted && file.error ? el("span", { class: "mm-badge bad", text: "Not deleted" }) : null,
                    !file.deleted && file.recent ? el("span", { class: "mm-badge", text: "New", title: `Added in the ${addedLabel}` }) : null,
                    !file.deleted && file.seeding ? el("span", { class: "mm-badge warn", text: "Seeding" }) : null,
                    !file.deleted && file.keep ? el("span", { class: "mm-badge ok", text: "Keep" }) : null));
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
        added: $("added").value === "all" ? "all" : Number($("added").value),
    };
    addedLabel = request.added === "all" ? "" : $("added").selectedOptions[0].text.toLowerCase();
    busy = true;
    groups = [];
    selected.clear();
    setStatus("action-status", "");
    setStatus("scan-status", "Starting scan…");
    scanProcess = cockpit.spawn(["/usr/bin/python3", "-I", ENTRY, "deduplication"], { err: "message" });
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
        seedingCheck = reply.result.seedingCheck || "none";
        setStatus("scan-status", `Scan finished: ${groups.length.toLocaleString()} duplicate groups`
            + (addedLabel ? ` with a copy added in the ${addedLabel}.` : "."));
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

/* The Added choice is remembered in this browser. */
try {
    const saved = localStorage.getItem(ADDED_KEY);
    if ([...$("added").options].some(option => option.value === saved)) $("added").value = saved;
} catch { /* storage unavailable */ }
$("added").addEventListener("change", () => {
    try { localStorage.setItem(ADDED_KEY, $("added").value) } catch { /* storage unavailable */ }
});

$("select-suggested").addEventListener("click", () => {
    let seeding = 0;
    for (const group of groups)
        for (const file of group.files) {
            if (file.keep || file.deleted) continue;
            if (file.seeding) seeding++;
            else selected.add(file.path);
        }
    render({ groups, scanned,
        reclaimable: groups.reduce((sum, g) => sum + g.reclaimable, 0) });
    setStatus("action-status", seeding
        ? `${seeding} suggested ${seeding === 1 ? "copy is" : "copies are"} still in qBittorrent, so ${seeding === 1 ? "it was" : "they were"} left unselected.`
        : "");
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
    const seeding = files.filter(file => file.seeding).length;
    $("confirm-text").textContent = `Delete ${files.length} ${files.length === 1 ? "file" : "files"} (${size(total)})?`
        + (seeding ? ` ${seeding} ${seeding === 1 ? "is" : "are"} still in qBittorrent and will not be deleted.` : "");
    $("confirm-list").replaceChildren(...files.slice(0, 20).map(file => el("li", { text: file.path })),
        ...(files.length > 20 ? [el("li", { text: `…and ${files.length - 20} more` })] : []));
    $("confirm").returnValue = "";  // Escape keeps the previous value, which must never be "delete"
    $("confirm").showModal();
});

/* One request per group: the helper deletes nothing unless a copy to keep is still there, unchanged. */
async function deleteGroup(keep, remove) {
    const entry = file => ({ path: file.path, fingerprint: file.fingerprint });
    const process = cockpit.spawn(["/usr/bin/python3", "-I", ENTRY, "actions", "delete-group"], { err: "message" });
    process.input(`${JSON.stringify({ keep: keep.map(entry), delete: remove.map(entry) })}\n`);
    const reply = JSON.parse((await process).trim().split("\n").at(-1));
    return new Map(reply.results.map(result => [result.path, result]));
}

$("confirm").addEventListener("close", async () => {
    if ($("confirm").returnValue !== "delete") return;
    const work = [];
    for (const group of groups) {
        const live = group.files.filter(file => !file.deleted);
        const remove = live.filter(file => selected.has(file.path));
        if (remove.length) work.push({ keep: live.filter(file => !selected.has(file.path)), remove });
    }
    const total = work.reduce((sum, item) => sum + item.remove.length, 0);
    busy = true;
    controls();
    let deleted = 0;
    const failures = [];
    for (const { keep, remove } of work) {
        setStatus("action-status", `Deleting ${deleted + failures.length + 1} of ${total}…`);
        let results = new Map(), refused = "";
        if (!keep.length) refused = "Keep at least one file in each group.";
        else {
            try {
                results = await deleteGroup(keep, remove);
            } catch (error) {
                refused = (error.message || "No response from the delete helper.").replace(/^Error:\s*/, "").trim();
            }
        }
        for (const file of remove) {
            const result = results.get(file.path);
            if (result?.deleted) {
                file.deleted = true;
                file.error = "";
                deleted += 1;
            } else {
                file.error = refused || result?.message || "No result from the delete helper.";
                failures.push(file);
            }
            selected.delete(file.path);
        }
    }
    for (const group of groups)
        group.reclaimable = group.files.filter(f => !f.keep && !f.deleted).reduce((sum, f) => sum + f.size, 0);
    busy = false;
    render({ groups, scanned,
        reclaimable: groups.reduce((sum, g) => sum + g.reclaimable, 0) });
    const name = file => file.path.slice(file.path.lastIndexOf("/") + 1);
    setStatus("action-status", failures.length
        ? `Deleted ${deleted} ${deleted === 1 ? "file" : "files"}. ${failures.length} not deleted (marked below): `
            + failures.slice(0, 3).map(file => `${name(file)}: ${file.error}`).join(" ")
            + (failures.length > 3 ? ` …and ${failures.length - 3} more.` : "")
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
    $("added").value = "all";  // every duplicate in that folder, without changing the remembered choice
    setStatus("scan-status", `Scanning ${folder} from Tree Size…`);
    $("dedup-form").requestSubmit();
});
