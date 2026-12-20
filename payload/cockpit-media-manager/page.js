"use strict";

const form = document.getElementById("scan-form");
// The Rename page lists its folders in the #paths box; the Encode page ticks them in the shared folder picker.
const paths = document.getElementById("paths");
const encodeFolders = document.getElementById("encode-folders");
const folderPicker = encodeFolders ? MediaFolders.picker(encodeFolders, { key: "encode", downloads: true, scope: true }) : null;
const PICKER_CHOICE = "media-manager.folders.encode";  // where the picker keeps this browser's choice
let pickerReady = false;
let savedPaths = null;
const limit = document.getElementById("limit");
const ranking = document.getElementById("ranking");
const contains = document.getElementById("contains");
const extensions = document.getElementById("extensions");
const minimum = document.getElementById("minimum");
const maximum = document.getElementById("maximum");
// The Added filter is on the Encode page only; the Rename page shares this script without it.
const added = document.getElementById("added");
const addedRanges = { 7: "the last 7 days", 30: "the last 30 days", 90: "the last 90 days", 365: "the last year" };
const scan = document.getElementById("scan");
const save = document.getElementById("save");
const cancel = document.getElementById("cancel");
const status = document.getElementById("status");
const scanProgressPanel = document.getElementById("scan-progress-panel");
const scanProgress = document.getElementById("scan-progress");
const scanProgressDetail = document.getElementById("scan-progress-detail");
const results = document.getElementById("results");
const space = document.getElementById("space");
const skipped = document.getElementById("skipped");
const files = document.getElementById("files");
const comparisons = document.getElementById("comparisons");
const viewButtons = [...document.querySelectorAll("[data-view]")];
const filterSets = document.getElementById("filter-sets");
const filterName = document.getElementById("filter-name");
const saveFilter = document.getElementById("save-filter");
const removeFilter = document.getElementById("remove-filter");
const actionStatus = document.getElementById("action-status");
const dialog = document.getElementById("action-dialog");
const deleteConfirmation = document.getElementById("delete-confirmation");
const confirmAction = document.getElementById("confirm-action");
const videoTypes = /\.(mkv|mp4|m4v|avi|mov|webm|ts|m2ts|mpg|mpeg|wmv|flv|vob|ogv|3gp)$/i;
const mib = 1024 * 1024;
const renamePage = document.body.dataset.libraryView === "rename";
let libraryFolders = [];
let downloadFolders = [];
let encodedFolder = null;
let excludedFolders = [];
const insideFolder = (path, folder) => path.startsWith(`${folder.replace(/\/+$/, "")}/`);
let running = null;
let settingsFile;
let pendingAction = null;
let actionRunning = false;
let view = "all";
let presets = [];
let savedAdded = "all";

function text(tag, value, className = "") {
    const element = document.createElement(tag);
    element.textContent = value;
    element.className = className;
    return element;
}

function mediaSummary(file) {
    const media = file.media;
    if (!media || media.error) {
        return media?.error || "";
    }
    const rate = media.bitrate || media.total_bitrate;
    return [media.width && media.height ? `${media.width}×${media.height}` : "",
        media.codec?.toUpperCase(), media.hdr,
        rate ? `${(rate / 1e6).toFixed(2)} Mb/s${media.bitrate ? " video" : " total"}` : ""]
        .filter(Boolean).join(" · ");
}

function fileDetails(file) {
    const details = document.createElement("details");
    details.append(text("summary", "Full path and tracks"), text("code", file.path));
    if (file.media?.audio) {
        details.append(text("p", `Audio: ${file.media.audio.join(", ") || "None"}`, "meta-line"),
            text("p", `Embedded subtitles: ${file.media.subtitles.join(", ") || "None"}`, "meta-line"));
    }
    return details;
}

function compareGroups(groups) {
    comparisons.replaceChildren(...groups.map(group => {
        const panel = document.createElement("details");
        panel.className = "comparison";
        panel.append(text("summary", `${group.title} · ${group.count} possible versions`));
        const versions = document.createElement("div");
        versions.className = "versions";
        const labels = group.files.map(file => {
            const card = document.createElement("article");
            const label = text("p", "Possible version", "version-label");
            card.append(text("strong", cockpit.format_bytes(file.size)), label,
                text("p", mediaSummary(file), "meta-line"));
            if (added) {
                card.append(text("p", `Added ${addedDate(file)}`, "meta-line"));
            }
            card.append(fileDetails(file));
            const actions = document.createElement("div");
            actions.className = "actions";
            fileActions(actions, file, panel);
            card.append(actions);
            versions.append(card);
            return label;
        });
        panel.append(versions);
        if (group.count > group.files.length) {
            panel.append(text("p", `Showing ${group.files.length} of ${group.count} versions.`, "note"));
        }
        const verify = text("button", "Verify exact copies");
        verify.type = "button";
        const message = text("p", "Compares full SHA-256 checksums for versions of the same size.", "note");
        verify.addEventListener("click", async () => {
            verify.disabled = true;
            message.textContent = "Checking files…";
            try {
                const sameSize = group.files.filter(file => group.files.some(other => other !== file && other.size === file.size));
                const hashes = sameSize.length ? await queueCommand("hashes", JSON.stringify(sameSize)) : [];
                const duplicateHashes = [...new Set(hashes.filter((hash, index) => hashes.indexOf(hash) !== index))];
                group.files.forEach((file, index) => {
                    const match = duplicateHashes.indexOf(hashes[sameSize.indexOf(file)]);
                    labels[index].textContent = match < 0 ? "Different version" : `Exact copy · set ${match + 1}`;
                });
                message.textContent = duplicateHashes.length
                    ? "Exact copies match byte for byte. Review paths and sidecar files before choosing what to keep."
                    : "No byte-identical copies among the displayed versions.";
            } catch (error) {
                message.textContent = `Verification failed: ${error.message || error}`;
            } finally {
                verify.disabled = false;
            }
        });
        panel.append(verify, message);
        return panel;
    }));
}

function fileActions(controls, file, row) {
    const remove = text("button", "Delete…", "danger");
    remove.type = "button";
    remove.addEventListener("click", () => openDelete(file, row));
    controls.append(remove);
    if (!videoTypes.test(file.path)) return;
    if (renamePage) {
        if (libraryFolders.some(folder => insideFolder(file.path, folder)) &&
            !downloadFolders.some(folder => insideFolder(file.path, folder)) &&
            !excludedFolders.some(folder => insideFolder(file.path, folder)) &&
            !(encodedFolder && insideFolder(file.path, encodedFolder)) &&
            !file.path.split("/").some(part => [".cockpit-originals", ".cockpit-audio-originals"].includes(part) ||
                part.startsWith(".cockpit-encode-") || part.startsWith(".cockpit-audio-"))) {
            const rename = text("button", "Rename…");
            rename.type = "button";
            rename.addEventListener("click", () => openRename(file, row));
            controls.append(rename);
        }
    } else {
        const encode = text("button", "Re-encode…");
        encode.type = "button";
        encode.addEventListener("click", () => openEncode(file));
        controls.append(encode);
    }
}

function addedDate(file) {
    return typeof file.added === "number" ? new Date(file.added * 1000).toLocaleDateString() : "Unknown";
}

function addedDays(value) {
    return Object.hasOwn(addedRanges, value) ? Number(value) : null;
}

function list(container, values) {
    container.replaceChildren(...values.map(value => {
        const item = document.createElement("li");
        item.textContent = value;
        return item;
    }));
    container.hidden = values.length === 0;
}

function render(report, rankBy, currentView, days = null) {
    space.replaceChildren(...report.locations.map(location => {
        const card = document.createElement("li");
        const title = document.createElement("strong");
        title.textContent = location.path;
        const detail = document.createElement("span");
        detail.textContent = `${cockpit.format_bytes(location.disk_used)} used · ` +
            `${cockpit.format_bytes(location.disk_available)} available · ` +
            `${cockpit.format_bytes(location.disk_total)} total`;
        const bar = document.createElement("progress");
        bar.max = Math.max(1, location.disk_total);
        bar.value = location.disk_used;
        bar.setAttribute("aria-label", `Used space for ${location.path}`);
        card.append(title, bar, detail);
        return card;
    }));
    space.hidden = report.locations.length === 0;
    list(skipped, report.skipped.map(({ path, error }) => `Could not scan ${path}: ${error}`));

    const rows = report.files.map((file, index) => {
        const row = document.createElement("tr");
        const values = [index + 1, file.title || file.path, cockpit.format_bytes(file.size),
            cockpit.format_bytes(file.allocated)];
        if (added) {
            values.push(addedDate(file));
        }
        for (const [column, value] of values.entries()) {
            const cell = row.insertCell();
            const content = document.createElement(column === 1 ? "strong" : "span");
            content.textContent = value;
            cell.append(content);
            if (column === 1) {
                const summary = mediaSummary(file);
                if (summary) {
                    cell.append(text("p", summary, "media-detail"));
                }
                cell.append(fileDetails(file));
            }
        }
        const controls = row.insertCell();
        controls.className = "actions";
        fileActions(controls, file, row);
        return row;
    });
    files.replaceChildren(...rows);
    const grouped = currentView === "duplicates";
    compareGroups(report.comparisons || []);
    comparisons.hidden = !grouped;
    document.getElementById("file-table").hidden = grouped;
    results.hidden = false;

    const order = rankBy === "allocated" ? "allocated size" : "file size";
    const count = report.matched.toLocaleString();
    const range = days ? ` added in ${addedRanges[days]}` : "";
    if (grouped) {
        status.textContent = `Showing ${(report.comparisons || []).length} of ${count} groups based on filenames` +
            (days ? `, each with a version${range}.` : ".");
    } else if (rows.length) {
        status.textContent = report.bounded ? `Showing the ${rows.length} largest matches${range}, ranked by ${order}.`
            : `Showing ${rows.length} of ${count} matches${range}, ranked by ${order}.`;
    } else {
        status.textContent = report.bounded ? "No matches in the first 1,000 candidates. Narrow the folders or filters and try again."
            : `No readable regular files${range} matched the filters.`;
    }
    status.textContent += ` Checked ${report.scanned.toLocaleString()} file entries.`;
    if (report.bounded && rows.length && rows.length < Number(limit.value)) {
        status.textContent += " Media probing was limited to the first 1,000 candidates.";
    }
    if (report.errors) {
        status.textContent += ` Partial results: ${report.errors.toLocaleString()} entries or directories could not be read.`;
    }
}

function selectedPaths() {
    return paths.value.split("\n").filter(path => path.trim() !== "");
}

// The folders the Encode page scans: the "Limit to a folder" path alone when one is set, otherwise the ticked
// folders. The Downloads view scans the downloads folders, ticking them first when none are ticked.
function pickedFolders(currentView) {
    const scope = folderPicker.scope();
    if (scope) {
        if (!scope.startsWith("/")) {
            return { problem: "Limit to a folder needs an absolute path, such as /srv/media/Movies/Arrival (2016)." };
        }
        if (!folderPicker.paths().some(folder => MediaFolders.inside(scope, folder))) {
            return { problem: "The folder to limit to must be inside a ticked folder." };
        }
        return { folders: [scope] };
    }
    if (currentView === "downloads") {
        const ticked = folderPicker.chosen().filter(folder => folder.type === "downloads");
        if (!ticked.length) {
            const available = folderPicker.folders().filter(folder => folder.type === "downloads" && folder.available);
            if (!available.length) {
                return { problem: "No downloads folder is set up or available. Add one in Settings." };
            }
            folderPicker.select([...folderPicker.paths(), ...available.map(folder => folder.path)]);
            return { folders: available.map(folder => folder.path) };
        }
        return { folders: ticked.map(folder => folder.path) };
    }
    const ticked = folderPicker.paths();
    return ticked.length ? { folders: ticked } : { problem: "Tick at least one folder to scan." };
}

// The configured folder holding a path (the innermost, if folders are nested), or null.
function containingFolder(path) {
    return folderPicker.folders().filter(folder => folder.available && MediaFolders.inside(path, folder.path))
        .map(folder => folder.path).sort((a, b) => b.length - a.length)[0] || null;
}

// Earlier versions saved the Encode folders as a list of paths. While this browser has no choice of its own in
// the picker, the saved paths that are configured folders are ticked; any others are ignored.
function useSavedFolders(saved) {
    savedPaths = Array.isArray(saved) ? saved : null;
    let remembered = true;
    try { remembered = window.localStorage.getItem(PICKER_CHOICE) !== null } catch { /* storage unavailable */ }
    if (!savedPaths || remembered) {
        return;
    }
    const trim = path => String(path).length > 1 ? String(path).replace(/\/+$/, "") : String(path);
    const wanted = new Set(savedPaths.map(trim));
    const matching = folderPicker.folders().filter(folder => folder.available && wanted.has(trim(folder.path)))
        .map(folder => folder.path);
    if (matching.length) {
        folderPicker.select(matching);
    }
}

function setBusy(busy) {
    for (const input of [paths, limit, ranking, contains, extensions, minimum, maximum, added, scan, save,
        filterSets, filterName, saveFilter, removeFilter, ...viewButtons]) {
        if (input) {
            input.disabled = busy;
        }
    }
    if (pickerReady) {
        folderPicker.disable(busy);
    }
}

function currentFilters() {
    // The Rename page keeps the Encode page's Added choice when it saves the shared settings.
    return { contains: contains.value, extensions: extensions.value,
        minimum: minimum.value, maximum: maximum.value, added: added ? added.value : savedAdded };
}

function showScanProgress(update) {
    const count = update.count.toLocaleString();
    if (update.stage === "walk") {
        scanProgress.removeAttribute("value");
        scanProgressDetail.textContent = `Folder ${update.folder} of ${update.folders}: ${update.path} · ${count} files checked`;
    } else {
        scanProgress.max = update.total;
        scanProgress.value = update.count;
        scanProgressDetail.textContent = `Checking media details: ${count} of ${update.total.toLocaleString()} candidates · ` +
            `${update.scanned.toLocaleString()} files found`;
    }
}

// only: folders to scan this once instead of the chosen ones (a Tree Size folder outside the configured folders).
async function run(shouldScan, nextPresets = presets, persist = true, only = null) {
    if (scan.disabled) {
        return;
    }
    let folders = [];
    if (paths) {
        folders = selectedPaths();
        paths.setCustomValidity(folders.length && folders.every(path => path.startsWith("/"))
            ? "" : "Enter one or more absolute folder paths, one per line.");
    }
    const min = minimum.value ? minimum.valueAsNumber : 0;
    const max = maximum.value ? maximum.valueAsNumber : null;
    maximum.setCustomValidity(max !== null && max < min ? "Maximum must be at least the minimum." : "");
    if (!form.reportValidity()) {
        return;
    }
    const count = limit.valueAsNumber;
    const rankBy = ranking.value;
    const currentView = view;
    if (folderPicker && shouldScan) {
        const picked = only ? { folders: only } : pickedFolders(currentView);
        if (picked.problem) {
            status.textContent = picked.problem;
            return;
        }
        folders = picked.folders;
    }
    const days = added ? addedDays(added.value) : null;
    setBusy(true);
    let action = "Save";

    try {
        const filters = currentFilters();
        if (persist) {
            // The Encode page keeps its folders in the picker; the saved list is left as it was.
            await settingsFile.replace({ paths: folderPicker ? savedPaths ?? folderPicker.paths() : folders,
                limit: count, ranking: rankBy, filters, view: currentView, presets: nextPresets });
            if (nextPresets !== presets) {
                presets = nextPresets;
                renderPresets();
            }
            status.textContent = "Scan settings saved.";
        }
        if (!shouldScan) {
            return;
        }
        action = "Scan";
        results.hidden = true;
        status.textContent = "Scan in progress…";
        scanProgress.removeAttribute("value");
        scanProgressDetail.textContent = "Opening scan folders…";
        scanProgressPanel.hidden = false;
        running = cockpit.spawn([
            "/usr/bin/nice", "-n", "10", "/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "scan",
            String(count), rankBy, "--progress", "--filters",
            JSON.stringify({ contains: filters.contains, extensions: filters.extensions,
                min: min * mib, max: max === null ? null : max * mib, view: currentView, added: days }),
            "--", ...folders,
        ], { err: "message" });
        let report;
        let pending = "";
        let streamError;
        running.stream(chunk => {
            const lines = (pending + chunk).split("\n");
            pending = lines.pop();
            for (const line of lines) {
                try {
                    const update = JSON.parse(line);
                    if (update.report) {
                        report = update.report;
                    } else {
                        showScanProgress(update);
                    }
                } catch (error) {
                    streamError = error;
                }
            }
            return chunk.length;
        });
        cancel.hidden = false;
        await running;
        if (streamError) {
            throw streamError;
        }
        if (!report) {
            throw new Error("The scanner did not return results.");
        }
        render(report, rankBy, currentView, days);
    } catch (error) {
        status.textContent = error.problem === "cancelled"
            ? "Scan cancelled."
            : `${action} failed: ${error.message || error}`;
    } finally {
        running = null;
        cancel.hidden = true;
        scanProgressPanel.hidden = true;
        setBusy(false);
    }
}

paths?.addEventListener("input", () => paths.setCustomValidity(""));
for (const input of [minimum, maximum]) {
    input.addEventListener("input", () => maximum.setCustomValidity(""));
}
form.addEventListener("submit", event => {
    event.preventDefault();
    void run(true);
});
save.addEventListener("click", () => void run(false));
cancel.addEventListener("click", () => running?.close("cancelled"));

function selectView(selected) {
    view = viewButtons.some(button => button.dataset.view === selected) ? selected : "all";
    for (const button of viewButtons) {
        button.setAttribute("aria-pressed", String(button.dataset.view === view));
    }
}

function renderPresets() {
    const placeholder = text("option", "Choose a saved filter set");
    placeholder.value = "";
    filterSets.replaceChildren(placeholder, ...presets.map(({ name }) => {
        const option = text("option", name);
        option.value = name;
        return option;
    }));
    filterSets.value = presets.some(item => item.name === filterName.value) ? filterName.value : "";
}

function applyFilters(filters) {
    contains.value = filters?.contains ?? "";
    extensions.value = filters?.extensions ?? "";
    minimum.value = filters?.minimum ?? "";
    maximum.value = filters?.maximum ?? "";
    savedAdded = addedDays(filters?.added) ? String(filters.added) : "all";
    if (added) {
        added.value = savedAdded;
    }
}

filterSets.addEventListener("change", () => {
    const saved = presets.find(item => item.name === filterSets.value);
    if (saved) {
        filterName.value = saved.name;
        applyFilters(saved.filters);
        selectView(saved.view);
        void run(true);
    }
});
saveFilter.addEventListener("click", () => {
    const name = filterName.value.trim();
    if (!name) {
        status.textContent = "Enter a name for the filter set.";
        filterName.focus();
        return;
    }
    filterName.value = name;
    void run(false, [...presets.filter(item => item.name !== name), { name, view, filters: currentFilters() }]);
});
removeFilter.addEventListener("click", () => {
    if (filterSets.value) {
        void run(false, presets.filter(item => item.name !== filterSets.value));
    }
});

for (const button of viewButtons) {
    button.addEventListener("click", () => {
        selectView(button.dataset.view);
        void run(true);
    });
}

function openDelete(file, row) {
    if (actionRunning || scan.disabled) {
        return;
    }
    pendingAction = { file, row };
    dialog.returnValue = "";
    document.getElementById("action-heading").textContent = "Permanently delete file?";
    document.getElementById("action-path").textContent = file.path;
    document.getElementById("action-description").textContent =
        "This removes the file immediately, without sending it to Trash.";
    document.getElementById("delete-check").hidden = false;
    deleteConfirmation.value = "";
    confirmAction.disabled = true;
    confirmAction.className = "danger";
    confirmAction.textContent = "Permanently delete";
    dialog.showModal();
}

deleteConfirmation.addEventListener("input", () => {
    confirmAction.disabled = deleteConfirmation.value !== "DELETE";
});

dialog.addEventListener("close", async () => {
    const selected = pendingAction;
    pendingAction = null;
    if (!selected || dialog.returnValue !== "confirm") {
        return;
    }
    const { file, row } = selected;
    if (deleteConfirmation.value !== "DELETE") {
        return;
    }
    actionRunning = true;
    actionStatus.hidden = false;
    actionStatus.textContent = "Deleting selected file…";
    for (const button of files.querySelectorAll("button")) {
        button.disabled = true;
    }
    setBusy(true);
    try {
        const output = await cockpit.spawn([
            "/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "actions",
            "delete", file.path, file.fingerprint,
        ], { err: "message" });
        actionStatus.textContent = output.trim();
        row.remove();
        status.textContent = "Results changed. Scan again to refresh the ranking.";
    } catch (error) {
        actionStatus.textContent = `Delete failed: ${error.message || error}`;
    } finally {
        actionRunning = false;
        setBusy(false);
        for (const button of files.querySelectorAll("button")) {
            button.disabled = false;
        }
    }
});

async function loadMediaRoots() {
    try {
        const output = await cockpit.spawn(["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "site-config", "--show"], { err: "message" });
        const reply = JSON.parse(output.trim().split("\n").at(-1));
        if (reply.error) throw new Error(reply.error);
        const config = reply.result.config;
        libraryFolders = config.libraries.map(library => library.path);
        downloadFolders = config.downloads;
        encodedFolder = config.encodedFolder;
        excludedFolders = config.excluded;
    } catch (error) {
        libraryFolders = [];
        downloadFolders = [];
        encodedFolder = null;
        console.warn("Media Manager configuration unavailable", error);
    }
}

async function loadSettings() {
    await loadMediaRoots();
    if (paths) {
        paths.value = (libraryFolders.length ? [...libraryFolders, ...downloadFolders] : ["/"]).join("\n");
    } else {
        await folderPicker.ready;
        pickerReady = true;
    }
    try {
        const user = await cockpit.user();
        settingsFile = cockpit.file(`${user.home}/.local/share/cockpit-disk-usage-settings.json`,
            { syntax: JSON });
        const saved = await settingsFile.read();
        if (saved) {
            if (paths) {
                paths.value = saved.paths.join("\n");
            } else {
                useSavedFolders(saved.paths);
            }
            limit.value = saved.limit;
            ranking.value = saved.ranking;
            applyFilters(saved.filters);
            selectView(saved.view);
            presets = Array.isArray(saved.presets) ? saved.presets : [];
            renderPresets();
        }
        status.textContent = paths ? "Edit the folders or select Save and scan." : "Tick the folders to scan, then select Save and scan.";
    } catch (error) {
        status.textContent = `Could not load scan settings: ${error.message || error}`;
    }
    if (settingsFile) {
        setBusy(false);
    }
    // An Added range passed with the address (#/?added=30) is used for this visit until saved.
    const range = requestedOption("added");
    if (added && addedDays(range)) {
        added.value = range;
    }
    // A folder passed by Tree Size (/cockpit-media-manager/encode#/?folder=PATH) is scanned once,
    // without replacing the saved folder list. On the Encode page the configured folder holding it is
    // ticked and the scan is limited to it for this visit; a folder outside them is scanned on its own.
    const folder = requestedOption("folder");
    if (folder && folder.startsWith("/") && settingsFile) {
        const note = document.getElementById("scan-note");
        if (paths) {
            paths.value = folder;
            note.textContent = `Scanning ${folder} from Tree Size. Your saved folders are unchanged; select Save to keep this folder instead.`;
            note.hidden = false;
            await run(true, presets, false);
        } else {
            const holder = containingFolder(folder);
            if (holder) {
                folderPicker.select([...new Set([...folderPicker.paths(), holder])]);
                folderPicker.setScope(folder);
                note.textContent = `Scanning ${folder} from Tree Size, limited to it for this visit. Your saved folders are unchanged; clear Limit to a folder to scan every ticked folder.`;
            } else {
                note.textContent = `Scanning ${folder} from Tree Size. It is not inside a folder set up in Settings, so it is scanned this once on its own.`;
            }
            note.hidden = false;
            await run(true, presets, false, holder ? null : [folder]);
        }
    }
}

function requestedOption(name) {
    const fromCockpit = cockpit.location?.options?.[name];
    if (typeof fromCockpit === "string") return fromCockpit;
    const hash = window.location.hash, at = hash.indexOf("?");
    return at < 0 ? null : new URLSearchParams(hash.slice(at + 1)).get(name);
}

setBusy(true);
void loadSettings();

const encodeDialog = document.getElementById("encode-dialog");
const encodeForm = document.getElementById("encode-form");
const bitrate = document.getElementById("bitrate");
const preset = document.getElementById("preset");
const replaceSource = document.getElementById("replace-source");
const estimateText = document.getElementById("encode-estimate");
const enqueueButton = document.getElementById("enqueue");
const jobs = document.getElementById("jobs");
const queueStatus = document.getElementById("queue-status");
let selection;
let refreshing = false;
let previousQueue = "";
let previousReview = "";

async function queueCommand(...args) {
    return JSON.parse(await cockpit.spawn([
        "/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "queue", ...args,
    ], { err: "message" }));
}

function showEstimate() {
    if (!selection?.info) {
        return;
    }
    const info = selection.info;
    const warning = info.unsupported ? `This file can’t be queued: ${info.unsupported}` : "";
    if (!bitrate.validity.valid) {
        estimateText.textContent = warning || "Enter a valid bitrate for an estimate.";
        return;
    }
    const bytes = info.duration * bitrate.valueAsNumber * 1000 / 8 + info.copied_bytes;
    const delta = info.original_bytes - bytes;
    const estimate = `${info.mode} · ${cockpit.format_bytes(info.original_bytes)} original → ${cockpit.format_bytes(bytes)} estimated. ` +
        (delta >= 0 ? `Potential savings: ${cockpit.format_bytes(delta)}.` : `Estimated increase: ${cockpit.format_bytes(-delta)}.`);
    estimateText.textContent = [
        warning, estimate,
        info.unknown_tracks ? "Some copied track sizes aren’t included." : "",
        "Actual size can vary.",
    ].filter(Boolean).join(" ");
}

async function openEncode(file) {
    if (actionRunning || scan.disabled) {
        return;
    }
    const current = { file };
    selection = current;
    document.getElementById("encode-path").textContent = file.path;
    const note = document.getElementById("replace-note");
    note.hidden = false;
    note.textContent = encodedFolder
        ? `A separate output will be saved in ${encodedFolder}.`
        : "No folder for re-encoded copies is set, so a separate output cannot be saved. Choose one in Settings.";
    replaceSource.checked = false;
    replaceSource.disabled = true;
    enqueueButton.disabled = true;
    estimateText.textContent = "Reading media information…";
    encodeDialog.showModal();
    try {
        current.info = await queueCommand("estimate", file.path, file.fingerprint);
        if (selection !== current || !encodeDialog.open) {
            return;
        }
        replaceSource.disabled = !current.info.replace_allowed;
        note.hidden = Boolean(current.info.unsupported);
        note.textContent += current.info.replace_allowed
            ? " If replaced, the original is kept in .cockpit-originals beside the file, so its disk space is still in use."
            : " In-place replacement is available only for writable library MKVs outside Downloads.";
        enqueueButton.disabled = Boolean(current.info.unsupported);
        showEstimate();
    } catch (error) {
        if (selection === current) {
            estimateText.textContent = `Could not estimate output: ${error.message || error}`;
        }
    }
}

bitrate.addEventListener("input", showEstimate);
document.getElementById("close-encode").addEventListener("click", () => encodeDialog.close());
encodeForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (enqueueButton.disabled || !selection?.info || !encodeForm.reportValidity()) {
        return;
    }
    const current = selection;
    enqueueButton.disabled = true;
    try {
        const args = ["--bitrate", bitrate.value, "--preset", preset.value];
        if (replaceSource.checked) {
            args.push("--replace");
        }
        await queueCommand("enqueue", ...args, current.file.path, current.file.fingerprint);
        if (selection === current) {
            encodeDialog.close();
        }
        void refreshQueue();
    } catch (error) {
        if (selection === current) {
            estimateText.textContent = `Could not queue file: ${error.message || error}`;
            enqueueButton.disabled = false;
        }
    }
});

async function refreshQueue() {
    if (refreshing) {
        return;
    }
    refreshing = true;
    try {
        const entries = await queueCommand("list");
        queueStatus.textContent = entries.length ? "One video encodes at a time." : "No encodes queued.";
        const snapshot = JSON.stringify(entries);
        if (snapshot === previousQueue) {
            await refreshReview();
            return;
        }
        previousQueue = snapshot;
        const active = document.activeElement?.dataset.cancelJob;
        jobs.replaceChildren(...entries.map(job => {
            const row = document.createElement("li");
            const title = document.createElement("strong");
            title.textContent = job.path;
            const detail = document.createElement("p");
            const label = job.status === "done" ? "Complete" : job.status[0].toUpperCase() + job.status.slice(1);
            detail.textContent = `${label} · ${job.bitrate} kb/s · ${job.preset}` +
                (job.message ? ` · ${job.message}` : "");
            row.append(title, detail);
            if (["running", "cancelling"].includes(job.status)) {
                const progress = document.createElement("progress");
                progress.max = 100;
                progress.value = job.percent;
                progress.setAttribute("aria-label", `Encoding progress: ${job.percent}%`);
                detail.append(` · ${job.percent}%`);
                row.append(progress);
            }
            if (["queued", "running", "failed", "cancelled"].includes(job.status)) {
                const retry = ["failed", "cancelled"].includes(job.status);
                const button = document.createElement("button");
                button.type = "button";
                button.textContent = retry ? "Retry" : job.status === "running" ? "Cancel encoding" : "Remove from queue";
                button.dataset.cancelJob = String(job.id);
                button.addEventListener("click", async () => {
                    button.disabled = true;
                    try {
                        await queueCommand(retry ? "retry" : "cancel", String(job.id));
                        void refreshQueue();
                    } catch (error) {
                        actionStatus.hidden = false;
                        actionStatus.textContent = `Could not ${retry ? "retry" : "cancel"}: ${error.message || error}`;
                        button.disabled = false;
                    }
                });
                row.append(button);
            }
            return row;
        }));
        if (active) {
            jobs.querySelector(`[data-cancel-job="${active}"]`)?.focus();
        }
        await refreshReview();
    } catch (error) {
        queueStatus.textContent = `Could not load encoding queue: ${error.message || error}`;
    } finally {
        refreshing = false;
    }
}

async function refreshReview() {
    const reviewStatus = document.getElementById("review-status");
    try {
        const report = await queueCommand("review");
        reviewStatus.textContent = report.items.length
            ? "Automated validation passed. Check playback, sync and visual quality before marking an encode reviewed."
            : "No completed encodes awaiting review.";
        const snapshot = JSON.stringify(report);
        if (snapshot === previousReview) {
            return;
        }
        previousReview = snapshot;
        list(document.getElementById("savings"), [
            `${cockpit.format_bytes(report.library_saved)} smaller in the library from replacements`,
            `${cockpit.format_bytes(report.retained)} still used by rollback copies${report.retained_partial ? " (partial)" : ""}`,
            `${cockpit.format_bytes(report.reclaimed)} freed by deleting rollback copies`,
        ]);
        showOriginals(report.originals || []);
        document.getElementById("review-items").replaceChildren(...report.items.map(item => {
            const row = document.createElement("li");
            const delta = item.source_bytes - item.output_bytes;
            row.append(text("strong", item.output_path),
                text("p", `${cockpit.format_bytes(item.source_bytes)} → ${cockpit.format_bytes(item.output_bytes)} · ` +
                    (delta >= 0 ? `${cockpit.format_bytes(delta)} smaller` : `${cockpit.format_bytes(-delta)} larger`)),
                text("p", `Checked HEVC decode, resolution, bit depth, video timing, copied audio/subtitle tracks and chapters${item.hdr ? ", and HDR10 metadata" : ""}.`, "meta-line"));
            if (item.backup_path) {
                row.append(text("p", `Rollback copy: ${item.backup_path}`, "meta-line"));
            }
            const button = text("button", "Mark reviewed");
            button.type = "button";
            button.addEventListener("click", async () => {
                button.disabled = true;
                try {
                    await queueCommand("reviewed", String(item.job_id));
                    void refreshQueue();
                } catch (error) {
                    actionStatus.hidden = false;
                    actionStatus.textContent = `Could not mark reviewed: ${error.message || error}`;
                    button.disabled = false;
                }
            });
            row.append(button);
            return row;
        }));
    } catch (error) {
        reviewStatus.textContent = `Could not load reviews: ${error.message || error}`;
    }
}

async function deleteOriginals(id, message) {
    if (!await Kit.confirm({ title: "Delete original", message, confirmLabel: "Delete", danger: true })) {
        return;
    }
    actionStatus.hidden = false;
    try {
        const result = await queueCommand("delete-original", id);
        actionStatus.textContent = `Deleted ${result.deleted} ${result.deleted === 1 ? "original" : "originals"}, ` +
            `freeing ${cockpit.format_bytes(result.freed)}.` +
            (result.failed.length ? ` Not deleted: ${result.failed.join("; ")}` : "");
    } catch (error) {
        actionStatus.textContent = `Could not delete the original: ${error.message || error}`;
    }
    previousReview = null;
    void refreshQueue();
}

function showOriginals(originals) {
    const section = document.getElementById("encode-originals");
    section.hidden = originals.length === 0;
    const reviewed = originals.filter(item => item.reviewed);
    const all = document.getElementById("delete-reviewed-originals");
    all.disabled = reviewed.length === 0;
    all.onclick = () => deleteOriginals("reviewed",
        `${reviewed.length} ${reviewed.length === 1 ? "original" : "originals"} of reviewed encodes ` +
        `(${cockpit.format_bytes(reviewed.reduce((sum, item) => sum + item.allocated, 0))}) will be deleted. This can't be undone.`);
    document.getElementById("original-items").replaceChildren(...originals.map(item => {
        const row = document.createElement("li");
        row.append(text("strong", item.path),
            text("p", `Original: ${item.backup_path} · ${cockpit.format_bytes(item.allocated)}` +
                (item.reviewed ? "" : " · mark the encode reviewed to delete it"), "meta-line"));
        const button = text("button", "Delete original", "danger");
        button.type = "button";
        button.disabled = !item.reviewed;
        button.addEventListener("click", () => deleteOriginals(String(item.job_id),
            `${item.backup_path} (${cockpit.format_bytes(item.allocated)}) will be deleted. The re-encoded file stays in place. This can't be undone.`));
        row.append(button);
        return row;
    }));
}

if (!renamePage) {
    void refreshQueue();
    setInterval(refreshQueue, 2500);
}

const renameDialog = document.getElementById("rename-dialog");
const renameTitle = document.getElementById("rename-title");
const renameStatus = document.getElementById("rename-status");
const renameMoves = document.getElementById("rename-moves");
const renamePreview = document.getElementById("preview-rename");
const renameApply = document.getElementById("apply-rename");
const renameClose = document.getElementById("close-rename");
// Undo for a rename applied in this dialog. Made here, so the Encode and Rename pages both get it.
const renameUndo = document.createElement("button");
renameUndo.type = "button";
renameUndo.textContent = "Undo rename";
renameUndo.hidden = true;
renameApply.before(renameUndo);
let renameSelection;

function showRenameStep(applied) {
    renamePreview.hidden = renameApply.hidden = applied;
    renameUndo.hidden = !applied;
    renameTitle.disabled = applied;
}

// Kit's confirm is drawn on the page, beneath a modal dialog, so the dialog steps aside while it is open.
async function confirmFromDialog(dialog, options) {
    dialog.close();
    try {
        return await Kit.confirm(options);
    } finally {
        dialog.showModal();
    }
}

async function renameUndoCommand(id) {
    const process = cockpit.spawn([
        "/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "rename-formats",
    ], { err: "message" });
    process.input(`${JSON.stringify({ action: "undo", id })}\n`);
    const lines = (await process).trim().split("\n");
    let reply;
    try {
        reply = JSON.parse(lines.pop());
    } catch {
        throw new Error("The rename helper returned an invalid response.");
    }
    if (reply.error) throw new Error(reply.error);
    return reply.result;
}

function showRenamePlan(plan) {
    renameTitle.value = plan.title;
    renameSelection.plan = plan;
    list(renameMoves, plan.moves.map(([from, to]) => `${from.split("/").pop()} → ${to.split("/").pop()}`));
    renameStatus.textContent = plan.moves.length ? "Review every change before applying." : "The names already match.";
    renameApply.disabled = !plan.moves.length;
}

async function renameCommand(operation, selection, ...options) {
    return JSON.parse(await cockpit.spawn([
        "/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "naming",
        operation, ...options, selection.file.path, selection.file.fingerprint,
    ], { err: "message" }));
}

async function openRename(file, row) {
    if (actionRunning || scan.disabled) {
        return;
    }
    const current = { file, row };
    renameSelection = current;
    document.getElementById("rename-source").textContent = file.path;
    renameTitle.value = "";
    renameMoves.replaceChildren();
    showRenameStep(false);
    renamePreview.disabled = renameApply.disabled = true;
    renameStatus.textContent = "Reading filename and technical details…";
    renameDialog.showModal();
    try {
        const plan = await renameCommand("preview", current);
        if (renameSelection === current && renameDialog.open) {
            showRenamePlan(plan);
        }
    } catch (error) {
        if (renameSelection === current) {
            renameStatus.textContent = error.message || String(error);
        }
    } finally {
        if (renameSelection === current) {
            renamePreview.disabled = false;
        }
    }
}

renameTitle.addEventListener("input", () => {
    renameApply.disabled = true;
    renameMoves.replaceChildren();
    renameStatus.textContent = "Preview the edited title before applying.";
});
renameClose.addEventListener("click", () => renameDialog.close());
document.getElementById("rename-form").addEventListener("submit", async event => {
    event.preventDefault();
    const current = renameSelection;
    renamePreview.disabled = renameApply.disabled = renameTitle.disabled = true;
    try {
        const plan = await renameCommand("preview", current, "--title", renameTitle.value);
        if (renameSelection === current && renameDialog.open) {
            showRenamePlan(plan);
        }
    } catch (error) {
        renameStatus.textContent = error.message || String(error);
    } finally {
        renamePreview.disabled = renameTitle.disabled = false;
    }
});
renameDialog.addEventListener("cancel", event => {
    if (renameClose.disabled) {
        event.preventDefault();
    }
});
renameApply.addEventListener("click", async () => {
    const current = renameSelection;
    renameApply.disabled = renamePreview.disabled = renameTitle.disabled = renameClose.disabled = true;
    try {
        const result = await renameCommand("apply", current, "--title", renameTitle.value,
            "--approval", current.plan.approval);
        current.applied = result;
        current.row.remove();
        const count = `${result.moves.length} ${result.moves.length === 1 ? "file" : "files"}`;
        const done = result.undo === false
            ? `Renamed ${count}. It could not be added to Recent renames on the Rename page; its undo record is ${result.journal}.`
            : `Renamed ${count}. Undo rename puts the previous names back; it is also under Recent renames on the Rename page.`;
        renameStatus.textContent = done;
        showRenameStep(true);
        renameUndo.disabled = result.undo === false;
        actionStatus.hidden = false;
        actionStatus.textContent = `Renamed ${count}.`;
        status.textContent = "Scan again to refresh the results.";
    } catch (error) {
        renameStatus.textContent = `${error.message || error} Preview again before retrying.`;
        renamePreview.disabled = renameTitle.disabled = false;
    } finally {
        renameClose.disabled = false;
    }
});
renameUndo.addEventListener("click", async () => {
    const current = renameSelection;
    const moves = current?.applied?.moves ?? [];
    if (!moves.length || !await confirmFromDialog(renameDialog, {
        title: "Undo rename",
        message: `${moves[0][1].split("/").pop()} goes back to ${moves[0][0].split("/").pop()}` +
            (moves.length > 1 ? `, with ${moves.length - 1} matching ${moves.length === 2 ? "sidecar" : "sidecars"}. ` : ". ") +
            "Nothing is changed if a file was modified since the rename or a previous name is in use.",
        confirmLabel: "Undo rename",
    })) return;
    renameUndo.disabled = renameClose.disabled = true;
    renameStatus.textContent = "Restoring the previous names…";
    try {
        const result = await renameUndoCommand(current.applied.journal);
        renameStatus.textContent = result.restored ? "Previous names restored." : "The files already had their previous names.";
        renameMoves.replaceChildren();
        actionStatus.hidden = false;
        actionStatus.textContent = "Rename undone. Previous names restored.";
        status.textContent = "Scan again to refresh the results.";
    } catch (error) {
        renameStatus.textContent = error.message || String(error);
        renameUndo.disabled = false;
    } finally {
        renameClose.disabled = false;
    }
});
