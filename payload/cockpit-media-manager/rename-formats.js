"use strict";

const field = id => document.getElementById(id);
const movieFormat = field("movie-format");
const tvFormat = field("tv-format");
const scanStatus = field("format-scan-status");
const rows = field("format-rows");
const recentStatus = field("recent-status");
const pageSize = 50;
const batchSize = 50; // the most the helper renames in one call
const ADDED_LABELS = { 7: "last 7 days", 30: "last 30 days", 90: "last 90 days", 365: "last year" };
const ADDED_KEY = "media-manager.rename.added";
// The Added choice is a convenience kept in this browser only.
const addedChoice = () => {
    const value = field("rename-added").value;
    return value ? Number(value) : null;
};
try {
    const saved = window.localStorage.getItem(ADDED_KEY);
    if (saved && ADDED_LABELS[saved]) field("rename-added").value = saved;
} catch (error) { /* storage unavailable */ }
field("rename-added").addEventListener("change", () => {
    try { window.localStorage.setItem(ADDED_KEY, field("rename-added").value); } catch (error) { /* storage unavailable */ }
});
let scanProcess;
let busy = false;
let preview;
let page = 0;
let selected = new Set();
let outcomes = new Map();

function draft() {
    return { movies: movieFormat.value.trim(), tvshows: tvFormat.value.trim() };
}

async function call(payload) {
    const process = cockpit.spawn([
        "/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "rename-formats",
    ], { err: "message" });
    if (payload.action === "scan") scanProcess = process;
    let pending = "";
    let reply;
    process.stream(chunk => {
        pending += chunk;
        const lines = pending.split("\n");
        pending = lines.pop();
        for (const line of lines) {
            try {
                const data = JSON.parse(line);
                if (data.progress) scanStatus.textContent = data.progress;
                else reply = data;
            } catch {
                reply = { error: "The rename helper returned an invalid response." };
            }
        }
    });
    process.input(`${JSON.stringify(payload)}\n`);
    await process;
    if (!reply || reply.error) throw new Error(reply?.error ?? "No response from the rename helper.");
    return reply.result;
}

function controls() {
    for (const control of document.querySelectorAll("#format-settings input, #format-settings button, #format-scan input, #format-scan button[type=submit]")) {
        control.disabled = busy;
    }
    field("cancel-format-scan").disabled = !scanProcess;
    const open = (preview?.entries ?? []).filter(entry => !outcomes.has(entry.id)).length;
    field("format-apply").disabled = busy || !selected.size;
    field("format-apply").textContent = selected.size ? `Rename selected (${selected.size.toLocaleString()})` : "Rename selected";
    const onPage = (preview?.entries ?? []).slice(page * pageSize, (page + 1) * pageSize).some(entry => !outcomes.has(entry.id));
    field("format-select").disabled = busy || !onPage;
    field("format-select-all").disabled = busy || !open;
    field("format-select-all").textContent = open ? `Select all (${open.toLocaleString()})` : "Select all";
    field("format-clear").disabled = busy || !selected.size;
    for (const button of document.querySelectorAll(".undo-rename")) button.disabled = busy;
}

const baseName = path => path.split("/").pop();
const dirName = path => path.slice(0, path.lastIndexOf("/"));

// The destination folder of a move that changes folders, relative to the part both paths share,
// for example "Show (2020)/Season 01/"; empty when the file stays in its folder.
function movedTo(from, to) {
    if (dirName(from) === dirName(to)) return "";
    const a = dirName(from).split("/");
    const b = dirName(to).split("/");
    let shared = 0;
    while (shared < a.length && shared < b.length && a[shared] === b[shared]) shared += 1;
    return `${b.slice(shared).join("/") || baseName(dirName(to))}/`;
}

function undoButton(id, moves, status) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "undo-rename";
    button.textContent = "Undo";
    button.disabled = busy;
    button.setAttribute("aria-label", `Undo rename of ${baseName(moves[0]?.[1] ?? "")}`);
    button.addEventListener("click", () => undoRename(id, moves, status));
    return button;
}

async function undoRename(id, moves, status) {
    const [from, to] = moves[0] ?? ["", ""];
    const others = moves.length - 1;
    const folders = movedTo(from, to)
        ? "Files go back to their previous folder, and folders the rename created are removed once empty. "
        : "";
    if (busy || !await Kit.confirm({
        title: "Undo rename",
        message: `${baseName(to)} goes back to ${baseName(from)}${others ? `, and ${others} sidecar ${others === 1 ? "file goes" : "files go"} back to ${others === 1 ? "its" : "their"} previous ${others === 1 ? "name" : "names"}` : ""}. ` +
            folders + "Nothing is changed if a file was modified since the rename, a previous name is in use, or a folder the rename created now holds other files.",
        confirmLabel: "Undo rename",
    })) return;
    busy = true;
    listMatches();
    status.textContent = "Restoring the previous names…";
    try {
        const result = await call({ action: "undo", id });
        status.textContent = result.restored
            ? `Previous names restored for ${result.restored} ${result.restored === 1 ? "file" : "files"}.`
            : "The files already had their previous names.";
        for (const outcome of outcomes.values()) if (outcome.journal === id) outcome.undone = true;
    } catch (error) {
        status.textContent = error.message;
    } finally {
        busy = false;
        listMatches();
        if (status === recentStatus) recentStatus.dataset.keep = "1";
        loadRecent();
    }
}

function folderNote(text, className = "note") {
    const line = document.createElement("div");
    line.className = className;
    line.textContent = text;
    return line;
}

// folder: the preview's folder change ({ to, create, removes, notes }); without it (Recent
// renames) the destination folder is worked out from the paths.
function changeList(cell, moves, before, after, folder) {
    const destination = folder?.to || (moves.length ? movedTo(moves[0][0], moves[0][1]) : "");
    if (destination) {
        const change = document.createElement("div");
        change.className = "filename-change folder-change";
        change.append(folderNote(`Moves to ${destination}`, "proposed-filename"));
        if (folder?.create?.length) {
            change.append(folderNote(`New ${folder.create.length === 1 ? "folder" : "folders"}: ${folder.create.join(", ")}`));
        }
        if (folder?.removes) change.append(folderNote(`Removes ${folder.removes} once it is empty`));
        for (const note of folder?.notes ?? []) change.append(folderNote(note));
        cell.append(change);
    }
    for (const [from, to] of moves) {
        const change = document.createElement("div");
        change.className = "filename-change";
        const oldName = document.createElement("div");
        oldName.textContent = `${before}: ${baseName(from)}`;
        oldName.title = from;
        const newName = document.createElement("div");
        newName.className = "proposed-filename";
        newName.textContent = `${after}: ${baseName(to)}`;
        newName.title = to;
        change.append(oldName, newName);
        cell.append(change);
    }
}

function renderRecent(renames) {
    const body = field("recent-rows");
    body.replaceChildren();
    field("recent-table").hidden = !renames.length;
    if (!recentStatus.dataset.keep) {
        recentStatus.textContent = renames.length
            ? `The ${renames.length} most recent ${renames.length === 1 ? "rename" : "renames"}, newest first.`
            : "No renames yet. Renames you apply are listed here so you can undo them.";
    }
    delete recentStatus.dataset.keep;
    for (const entry of renames) {
        const row = body.insertRow();
        const when = row.insertCell();
        when.textContent = entry.at ? new Date(entry.at * 1000).toLocaleString() : "Unknown";
        const origin = document.createElement("div");
        origin.className = "note";
        origin.textContent = entry.origin === "file" ? "Single file" : "Rename page";
        when.append(origin);
        changeList(row.insertCell(), entry.moves, "Before", "After");
        const state = row.insertCell();
        if (entry.status === "applied") {
            state.append("Renamed ", undoButton(entry.id, entry.moves, recentStatus));
        } else if (entry.status === "undone") {
            state.textContent = `Undone${entry.undoneAt ? ` ${new Date(entry.undoneAt * 1000).toLocaleString()}` : ""}`;
        } else {
            state.textContent = "Renamed · the undo record was removed, so it cannot be undone here";
        }
    }
    controls();
}

async function loadRecent() {
    try {
        renderRecent((await call({ action: "recent" })).renames);
    } catch (error) {
        recentStatus.textContent = `Could not load recent renames: ${error.message}`;
    }
}

function listMatches() {
    const entries = preview?.entries ?? [];
    field("format-results").hidden = !entries.length;
    const visible = entries.slice(page * pageSize, (page + 1) * pageSize);
    rows.replaceChildren();
    for (const entry of visible) {
        const row = rows.insertRow();
        const check = document.createElement("input");
        check.type = "checkbox";
        check.checked = selected.has(entry.id);
        check.disabled = busy || outcomes.has(entry.id);
        check.setAttribute("aria-label", `Rename ${entry.source.split("/").pop()}`);
        check.addEventListener("change", () => {
            if (check.checked) selected.add(entry.id);
            else selected.delete(entry.id);
            controls();
        });
        row.insertCell().append(check);
        changeList(row.insertCell(), entry.moves, "Current", "Proposed", entry.folder);
        const outcome = outcomes.get(entry.id);
        const state = row.insertCell();
        if (!outcome) state.textContent = "Ready";
        else if (outcome.error) state.textContent = `Not renamed: ${outcome.error}`;
        else if (outcome.undone) state.textContent = "Undone · previous names restored";
        else if (outcome.undo === false) state.textContent = "Renamed · could not be added to Recent renames";
        else {
            state.append("Renamed ", undoButton(outcome.journal, outcome.moves || entry.moves, scanStatus));
            if (outcome.note) {
                const note = document.createElement("div");
                note.className = "sub";
                note.textContent = outcome.note;
                state.append(note);
            }
        }
    }
    field("format-back").disabled = busy || page === 0;
    field("format-next").disabled = busy || (page + 1) * pageSize >= entries.length;
    field("format-page").textContent = entries.length
        ? `${page * pageSize + 1}–${Math.min((page + 1) * pageSize, entries.length)} of ${entries.length}` : "";
    controls();
}

function invalidate() {
    preview = undefined;
    selected.clear();
    outcomes.clear();
    field("format-skips").hidden = true;
    listMatches();
}

field("format-settings").addEventListener("submit", async event => {
    event.preventDefault();
    if (busy) return;
    busy = true;
    controls();
    try {
        await call({ action: "save", formats: draft(), options: RenameOptions.read() });
        field("format-status").textContent = "Filename formats and naming options saved.";
    } catch (error) {
        field("format-status").textContent = error.message;
    } finally {
        busy = false;
        controls();
    }
});
// Template fields: chips insert a field at the cursor, and each format shows an example name.
// The technical fields mirror rename_tags.py: a style after the colon changes how one shows.
const FIELD_GROUPS = [
    { label: "Movies", kinds: ["movies"], fields: [["title", "Example Film"], ["year", "2001"]] },
    { label: "TV shows", kinds: ["tvshows"], fields: [["show", "Example Show"], ["year", "2020"], ["episodeCode", "S01E02"],
        ["episodeTitle", "Pilot"], ["season", "01"], ["episode", "02"]] },
    { label: "Technical details", kinds: ["movies", "tvshows"], fields: [
        ["resolution", "2160p"], ["resolution:4K", "4K"], ["hdr", "HDR10", "HDR10, HDR10+, DV, HLG or SDR"],
        ["videoCodec", "HEVC"], ["videoCodec:hdr", "HEVC HDR", "adds HDR or HLG for HDR files"],
        ["audioCodec", "EAC3"], ["audioCodec:detail", "EAC3 Atmos", "also DTS-HD MA, DTS-X, TrueHD Atmos"],
        ["audioChannels", "5.1"], ["bitrate", "18.2Mbps"], ["bitrate:kbps", "18200kbps"]] },
];
const SAMPLE = {
    movies: Object.fromEntries([...FIELD_GROUPS[0].fields, ...FIELD_GROUPS[2].fields]),
    tvshows: Object.fromEntries([...FIELD_GROUPS[1].fields, ...FIELD_GROUPS[2].fields]),
};
let lastFormat = movieFormat;

// The example name for a format, or a note naming a field it doesn't know.
function exampleName(template, kind) {
    let out = "";
    const unknown = [];
    const pattern = /\{\{|\}\}|\{([^{}]*)\}|[{}]/g;
    let at = 0;
    for (const match of template.matchAll(pattern)) {
        out += template.slice(at, match.index);
        at = match.index + match[0].length;
        if (match[0] === "{{") out += "{";
        else if (match[0] === "}}") out += "}";
        else if (match[1] !== undefined && SAMPLE[kind][match[1]] !== undefined) out += SAMPLE[kind][match[1]];
        else unknown.push(match[0]);
    }
    out += template.slice(at);
    return unknown.length ? `Not a ${kind === "movies" ? "movie" : "TV"} field: ${unknown.join(", ")}` : `Example: ${out}.mkv`;
}

function showExamples() {
    field("movie-example").textContent = exampleName(movieFormat.value, "movies");
    field("tv-example").textContent = exampleName(tvFormat.value, "tvshows");
}

function insertField(name) {
    const input = lastFormat;
    const text = `{${name}}`;
    const start = input.selectionStart ?? input.value.length, end = input.selectionEnd ?? start;
    input.setRangeText(text, start, end, "end");
    input.focus();
    input.dispatchEvent(new Event("input"));
}

(() => {
    const box = field("format-fields");
    for (const group of FIELD_GROUPS) {
        const row = document.createElement("div");
        row.className = "format-field-group";
        const label = document.createElement("span");
        label.className = "format-field-label";
        label.textContent = group.label;
        const chips = document.createElement("div");
        chips.className = "format-field-chips";
        row.append(label, chips);
        for (const [name, sample, hint] of group.fields) {
            const chip = document.createElement("button");
            chip.type = "button";
            chip.className = "field-chip";
            chip.textContent = `{${name}}`;
            chip.title = `${sample}${hint ? ` (${hint})` : ""}`;
            chip.setAttribute("aria-label", `Insert {${name}}, for example ${sample}`);
            chip.dataset.kinds = group.kinds.join(" ");
            chip.addEventListener("mousedown", event => event.preventDefault());
            chip.addEventListener("click", () => insertField(name));
            chips.append(chip);
        }
        box.append(row);
    }
})();

// Fields that don't belong to the format being edited are greyed out.
function markFields() {
    const kind = lastFormat === movieFormat ? "movies" : "tvshows";
    for (const chip of field("format-fields").querySelectorAll(".field-chip")) {
        chip.disabled = !chip.dataset.kinds.split(" ").includes(kind);
    }
}

for (const input of [movieFormat, tvFormat]) {
    input.addEventListener("focus", () => { lastFormat = input; markFields(); });
    input.addEventListener("input", () => {
        invalidate();
        showExamples();
        field("format-status").textContent = "Format edited. Save to keep it for next time.";
        scanStatus.textContent = "";
    });
}
markFields();

field("format-scan").addEventListener("submit", async event => {
    event.preventDefault();
    if (busy) return;
    invalidate();
    const libraries = [...event.target.querySelectorAll("input:checked")].map(input => input.value);
    busy = true;
    page = 0;
    scanStatus.textContent = "Reading library folders…";
    const running = call({ action: "scan", formats: draft(), options: RenameOptions.read(), libraries, scope: field("rename-scope").value.trim(), added: addedChoice() });
    controls();
    try {
        preview = await running;
        const skips = Object.entries(preview.skipped);
        const skipped = skips.reduce((sum, [, count]) => sum + count, 0);
        const range = preview.added ? ` added in the ${ADDED_LABELS[preview.added]}` : "";
        const older = preview.older ? ` · ${preview.older.toLocaleString()} older videos not checked` : "";
        scanStatus.textContent = `Checked ${preview.checked.toLocaleString()} videos${range} · ${preview.entries.length.toLocaleString()} proposed changes · ${skipped.toLocaleString()} skipped${older}.`;
        field("format-skips").hidden = !skipped;
        field("format-skips").querySelector("ul").replaceChildren(...skips.map(([reason, count]) => {
            const line = document.createElement("li");
            line.textContent = `${count} · ${reason}`;
            return line;
        }));
    } catch (error) {
        if (scanProcess) scanStatus.textContent = error.message || "Could not scan the libraries.";
    } finally {
        scanProcess = undefined;
        busy = false;
        listMatches();
    }
});
field("cancel-format-scan").addEventListener("click", () => {
    scanProcess?.close("cancelled");
    scanProcess = undefined;
    scanStatus.textContent = "Scan cancelled.";
});
// The selection is kept across pages, so a whole list can be renamed in one go.
field("format-back").addEventListener("click", () => { page -= 1; listMatches(); });
field("format-next").addEventListener("click", () => { page += 1; listMatches(); });
field("format-select").addEventListener("click", () => {
    for (const entry of preview.entries.slice(page * pageSize, (page + 1) * pageSize)) {
        if (!outcomes.has(entry.id)) selected.add(entry.id);
    }
    listMatches();
});
field("format-select-all").addEventListener("click", () => {
    selected = new Set(preview.entries.filter(entry => !outcomes.has(entry.id)).map(entry => entry.id));
    listMatches();
});
field("format-clear").addEventListener("click", () => { selected.clear(); listMatches(); });
let stopApplying = false;
field("format-stop").addEventListener("click", () => {
    stopApplying = true;
    field("format-stop").disabled = true;
    scanStatus.textContent = "Stopping after the current batch…";
});
field("format-apply").addEventListener("click", async () => {
    // Keep the list order, so renames happen top to bottom as reviewed.
    const ids = preview.entries.map(entry => entry.id).filter(id => selected.has(id) && !outcomes.has(id));
    const total = ids.length;
    if (busy || !total || !await Kit.confirm({ title: "Apply new names", message: `The previewed names are applied to ${total.toLocaleString()} selected ${total === 1 ? "entry" : "entries"} and their listed sidecars.${total > batchSize ? ` They are renamed ${batchSize} at a time; you can stop between batches.` : ""}`, confirmLabel: "Apply" })) return;
    busy = true;
    stopApplying = false;
    field("format-stop").hidden = total <= batchSize;
    field("format-stop").disabled = false;
    listMatches();
    let done = 0;
    let renamed = 0;
    let problem = "";
    try {
        for (let start = 0; start < total && !stopApplying; start += batchSize) {
            scanStatus.textContent = `Renaming ${Math.min(start + batchSize, total).toLocaleString()} of ${total.toLocaleString()}…`;
            const batch = ids.slice(start, start + batchSize);
            const result = await call({ action: "apply", revision: preview.revision, ids: batch });
            for (const outcome of result.outcomes) {
                outcomes.set(outcome.id, outcome);
                selected.delete(outcome.id);
                if (outcome.journal) renamed += 1;
            }
            done += batch.length;
            listMatches();
        }
    } catch (error) {
        problem = ` Stopped: ${error.message}`;
    } finally {
        busy = false;
        field("format-stop").hidden = true;
        const stopped = done < total && !problem ? ` Stopped with ${(total - done).toLocaleString()} still selected.` : "";
        scanStatus.textContent = `${renamed.toLocaleString()} renamed · ${(done - renamed).toLocaleString()} not renamed.${stopped}${problem} See each row for the outcome; Undo puts the previous names back.`;
        listMatches();
        loadRecent();
    }
});

field("rename-settings").addEventListener("click", event => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    cockpit.jump("/cockpit-media-manager/settings");
});

function renderLibraries(libraries) {
    const box = field("rename-libraries");
    box.replaceChildren();
    if (!libraries.length) {
        const note = document.createElement("p");
        note.textContent = "No libraries are configured. Add them under Settings, Library folders.";
        box.append(note);
        return;
    }
    for (const item of libraries) {
        const label = document.createElement("label");
        const input = document.createElement("input");
        input.type = "checkbox";
        input.name = "rename-library";
        input.value = item.path;
        input.checked = item.available !== false;
        input.disabled = item.available === false;
        const kind = item.kind === "tvshows" ? "TV shows" : "Movies";
        label.append(input, ` ${item.name || kind} (${kind})${item.available === false ? " · not available" : ""}`);
        box.append(label);
    }
}

(async () => {
    busy = true;
    controls();
    try {
        const saved = await call({ action: "settings" });
        movieFormat.value = saved.formats.movies;
        tvFormat.value = saved.formats.tvshows;
        showExamples();
        RenameOptions.render(saved.options, () => {
            invalidate();
            field("format-status").textContent = "Naming options edited. Save to keep them for next time.";
            scanStatus.textContent = "";
        });
        field("rename-emby").textContent = saved.emby
            ? "Emby titles and episodes are matched using the connection saved in Settings."
            : "No Emby connection is saved, so names come from folders and filenames only. Add one in Settings.";
        renderLibraries(saved.libraries || []);
    } catch (error) {
        field("format-status").textContent = error.message;
    } finally {
        busy = false;
        controls();
    }
    await loadRecent();
})();
