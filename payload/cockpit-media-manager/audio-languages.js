"use strict";

const audioField = id => document.getElementById(`audio-${id}`);
const audioForm = audioField("scan");
const audioStatus = audioField("status");
const audioDialog = audioField("confirm");
const audioPicker = audioField("picker");
const libraryForm = audioField("config");
const audioFolders = audioForm.elements.folders;
const audioPageSize = 25;
const audioSelected = new Set();
const audioOutcomes = new Map();
let audioPreview;
let audioPage = 0;
let audioBusy = false;
let audioScanProcess;
let audioDirectory;
let audioBrowseRequest = 0;
let pickerSelection = new Set();
let currentAudioJob;
let jobPolling = false;
const audioJobActive = () => ["queued", "running"].includes(currentAudioJob?.status);
const audioReady = entry => (entry.torrent ?? "clear") === "clear";
const audioAddedLabels = { 7: "the last 7 days", 30: "the last 30 days", 90: "the last 90 days", 365: "the last year" };

function audioSize(bytes) {
    const units = ["B", "KiB", "MiB", "GiB", "TiB"];
    let value = bytes, unit = 0;
    while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit += 1 }
    return `${value.toFixed(unit && value < 10 ? 1 : 0)} ${units[unit]}`;
}

function resultText(outcome) {
    if (outcome.backup) return `Updated · original kept for restore: ${outcome.backup}`;
    const reasons = [
        ["packet data and timing", "Packet data and timing mismatch"],
        ["packet data", "Packet data mismatch"],
        ["packet timing", "Packet timing mismatch"],
        ["stream metadata", "Stream metadata mismatch"],
        ["chapters or container", "Chapter or container metadata mismatch"],
        ["torrent queue", "Torrent queue check"],
    ];
    const type = reasons.find(([word]) => outcome.error.toLowerCase().includes(word))?.[1];
    return `Unchanged${type ? ` · ${type}` : ""}: ${outcome.error}`;
}

function describeTrack(track) {
    return `#${track.index} · ${track.language} · ${track.codec}${track.title ? ` · ${track.title}` : ""}`;
}

async function audioRequest(payload) {
    const process = cockpit.spawn([
        "/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "audio-languages",
    ], { err: "message" });
    if (payload.action === "scan") audioScanProcess = process;
    let pending = "";
    let response;
    process.stream(chunk => {
        pending += chunk;
        const lines = pending.split("\n");
        pending = lines.pop();
        for (const line of lines) {
            let message;
            try {
                message = JSON.parse(line);
            } catch {
                response = { error: "The audio language helper returned an invalid response." };
                continue;
            }
            if (message.progress) audioStatus.textContent = message.progress;
            else if (message.outcome) {
                audioOutcomes.set(message.outcome.id, message.outcome);
                audioSelected.delete(message.outcome.id);
                renderAudioPreview();
            } else response = message;
        }
    });
    process.input(`${JSON.stringify(payload)}\n`);
    await process;
    if (!response || !Object.hasOwn(response, "result")) throw new Error(response?.error ?? "No response from the audio language helper.");
    return response.result;
}

function addLines(element, lines, tag = "span") {
    for (const line of lines) {
        const child = document.createElement(tag);
        child.className = "audio-track";
        child.textContent = line;
        element.append(child);
    }
}

function visibleAudioEntries() {
    return (audioPreview?.entries ?? []).slice(audioPage * audioPageSize, (audioPage + 1) * audioPageSize);
}

function renderAudioPreview() {
    const count = audioPreview?.entries.length ?? 0;
    audioField("results").hidden = !count;
    const rows = audioField("rows");
    rows.replaceChildren();
    for (const entry of visibleAudioEntries()) {
        const row = rows.insertRow();
        const outcome = audioOutcomes.get(entry.id);
        const check = document.createElement("input");
        check.type = "checkbox";
        check.checked = audioSelected.has(entry.id);
        check.disabled = audioBusy || Boolean(outcome) || !audioReady(entry);
        check.setAttribute("aria-label", `Select ${entry.path}`);
        check.addEventListener("change", () => {
            if (check.checked && audioSelected.size < 50) audioSelected.add(entry.id);
            else {
                audioSelected.delete(entry.id);
                check.checked = false;
            }
            updateAudioControls();
        });
        row.insertCell().append(check);
        const slash = entry.path.lastIndexOf("/");
        const name = row.insertCell();
        name.textContent = entry.path.slice(slash + 1);
        addLines(name, [entry.path.slice(0, slash),
            ...(entry.added ? [`Added ${new Date(entry.added * 1000).toLocaleDateString()}`] : [])], "small");
        addLines(row.insertCell(), entry.removed.map(describeTrack));
        addLines(row.insertCell(), entry.retained.map(track =>
            describeTrack(track) + (track.index === entry.default ? " (new default)" : "")));
        const status = row.insertCell();
        if (outcome?.backup) {
            status.textContent = "Updated";
            addLines(status, [`Original: ${outcome.backup}`], "small");
        } else status.textContent = outcome ? resultText(outcome) : ({
            queued: "Still in qBittorrent queue", unchecked: "Torrent queue could not be verified",
        })[entry.torrent] ?? "Ready";
    }
    updateAudioControls();
}

function updateAudioControls() {
    for (const control of audioForm.elements) control.disabled = audioBusy;
    audioForm.querySelector('button[type="submit"]').disabled = audioBusy || !selectedAudioFolders().length;
    audioField("cancel").disabled = !audioScanProcess;
    audioField("back").disabled = audioBusy || audioPage === 0;
    const count = audioPreview?.entries.length ?? 0;
    audioField("next").disabled = audioBusy || (audioPage + 1) * audioPageSize >= count;
    audioField("select").disabled = audioBusy || audioSelected.size >= 50 ||
        !visibleAudioEntries().some(entry => audioReady(entry) && !audioOutcomes.has(entry.id) && !audioSelected.has(entry.id));
    audioField("apply").disabled = audioBusy || audioJobActive() || !audioSelected.size;
    for (const button of audioField("folder-list").querySelectorAll("button")) button.disabled = audioBusy;
    audioField("page").textContent = count
        ? `Page ${audioPage + 1} of ${Math.ceil(count / audioPageSize)} · ${audioSelected.size}/50 selected` : "";
}

function selectedAudioFolders() {
    return [...new Set(audioFolders.value.split(/\r?\n/).map(folder => folder.trim()).filter(Boolean))];
}

function changeAudioFolders(folders) {
    audioFolders.value = folders.join("\n");
    audioFolders.dispatchEvent(new Event("input", { bubbles: true }));
}

function renderAudioFolders() {
    const folders = selectedAudioFolders();
    const list = audioField("folder-list");
    list.replaceChildren();
    list.hidden = !folders.length;
    audioField("folders-empty").hidden = Boolean(folders.length);
    for (const folder of folders) {
        const row = document.createElement("li");
        row.textContent = folder;
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = "Remove";
        button.setAttribute("aria-label", `Remove ${folder} from search`);
        button.disabled = audioBusy;
        button.onclick = () => changeAudioFolders(selectedAudioFolders().filter(path => path !== folder));
        const open = pickerButton("Open folder", () => openAudioPicker(folder), `Open ${folder}`);
        open.disabled = audioBusy;
        const actions = document.createElement("div");
        actions.className = "actions";
        actions.append(open, button);
        row.append(actions);
        list.append(row);
    }
}

function pickerButton(label, action, accessibleLabel = label) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.setAttribute("aria-label", accessibleLabel);
    button.onclick = action;
    return button;
}

function togglePickerFolder(path) {
    if (pickerSelection.has(path)) pickerSelection.delete(path);
    else if (pickerSelection.size < 100) pickerSelection.add(path);
    renderPickerSelection();
    renderPickerFolders(path);
}

function renderPickerSelection() {
    const list = audioField("picker-selected");
    list.replaceChildren();
    audioField("picker-count").textContent = `(${pickerSelection.size}/100)`;
    audioField("picker-empty").hidden = pickerSelection.size > 0;
    for (const path of pickerSelection) {
        const row = document.createElement("li");
        const label = document.createElement("span");
        const slash = path.lastIndexOf("/");
        label.textContent = path.slice(slash + 1);
        addLines(label, [path.slice(0, slash)], "small");
        const open = pickerButton("Open", () => browseAudioFolders(path), `Browse ${path}`);
        row.append(label, open, pickerButton("Remove", () => {
            togglePickerFolder(path);
            (list.querySelector("button") ?? audioField("picker-filter")).focus();
        }, `Remove ${path}`));
        list.append(row);
    }
}

function renderPickerFolders(focusPath) {
    const list = audioField("picker-folders");
    const add = audioField("picker-add");
    const status = audioField("picker-status");
    list.replaceChildren();
    if (!audioDirectory) return;
    const selectedHere = pickerSelection.has(audioDirectory.path);
    add.textContent = selectedHere ? "Remove current folder" : "Add current folder";
    add.disabled = !audioDirectory.selectable || (!selectedHere && pickerSelection.size >= 100);
    const filter = audioField("picker-filter").value.trim().toLocaleLowerCase();
    const folders = audioDirectory.folders.filter(folder => folder.name.toLocaleLowerCase().includes(filter));
    status.textContent = folders.length ? `${folders.length} ${folders.length === 1 ? "folder" : "folders"}` :
        (filter ? "No folders match this filter." : "No searchable subfolders.");
    for (const child of folders) {
        const row = document.createElement("li");
        const open = pickerButton(`▸ ${child.name}`, () => browseAudioFolders(child.path), `Open ${child.name}`);
        open.className = "audio-folder-open";
        row.append(open);
        const selected = pickerSelection.has(child.path);
        row.classList.toggle("audio-folder-selected", selected);
        const toggle = pickerButton(selected ? "✓ Added" : "+ Add",
            () => togglePickerFolder(child.path), `${selected ? "Remove" : "Add"} ${child.name}`);
        toggle.setAttribute("aria-pressed", String(selected));
        toggle.disabled = !selected && pickerSelection.size >= 100;
        row.append(toggle);
        list.append(row);
        if (child.path === focusPath) (toggle.disabled ? open : toggle).focus();
    }
}

function renderPickerLocation(directory) {
    const location = audioField("picker-path");
    location.replaceChildren();
    const crumbs = [{ label: "Storage", path: "" }, ...(directory.breadcrumbs ?? [])];
    for (const crumb of crumbs) {
        if (crumb.path === directory.path) {
            const current = document.createElement("span");
            current.setAttribute("aria-current", "location");
            current.textContent = crumb.label;
            location.append(current);
        } else {
            location.append(pickerButton(crumb.label, () => browseAudioFolders(crumb.path)),
                document.createTextNode(" / "));
        }
    }
}

async function browseAudioFolders(folder) {
    const request = ++audioBrowseRequest;
    const list = audioField("picker-folders");
    const status = audioField("picker-status");
    const up = audioField("picker-up");
    const add = audioField("picker-add");
    const filter = audioField("picker-filter");
    list.replaceChildren();
    up.disabled = true;
    add.disabled = true;
    filter.disabled = true;
    status.textContent = "Loading folders…";
    try {
        const directory = await audioRequest({ action: "browse", folder });
        if (request !== audioBrowseRequest || !audioPicker.open) return;
        audioDirectory = directory;
        renderPickerLocation(directory);
        up.disabled = !directory.path;
        filter.disabled = false;
        filter.value = "";
        renderPickerFolders();
        if (directory.path) filter.focus();
    } catch (error) {
        if (request !== audioBrowseRequest || !audioPicker.open) return;
        status.textContent = error.message;
        up.disabled = false;
    }
}

function openAudioPicker(folder = "") {
    pickerSelection = new Set(selectedAudioFolders());
    audioDirectory = undefined;
    renderPickerSelection();
    audioPicker.returnValue = "cancel";
    audioPicker.showModal();
    browseAudioFolders(folder);
}
audioField("browse").onclick = () => openAudioPicker();
audioField("picker-filter").oninput = () => renderPickerFolders();
audioField("picker-up").onclick = () => browseAudioFolders(audioDirectory?.parent ?? "");
audioField("picker-add").onclick = () => {
    if (audioDirectory?.selectable) togglePickerFolder(audioDirectory.path);
};
audioPicker.addEventListener("close", () => {
    ++audioBrowseRequest;
    if (["apply", "save"].includes(audioPicker.returnValue)) changeAudioFolders([...pickerSelection]);
    if (audioPicker.returnValue === "save") saveAudioFolders();
});

function audioSearchSettings() {
    const values = new FormData(audioForm);
    const added = values.get("added");
    return { keep: values.get("keep"), folders: selectedAudioFolders(), added: added === "all" ? "all" : Number(added) };
}

function renderLibraryConfig(config) {
    const named = rows => rows.map(row => `${row.name} | ${row.path}${row.mount ? ` | ${row.mount}` : ""}`).join("\n");
    for (const key of ["libraries", "shortcuts"]) libraryForm.elements[key].value = named(config[key]);
    for (const key of ["excluded", "torrent"]) libraryForm.elements[key].value = config[key].join("\n");
    const managed = Boolean(config.managed);
    audioField("managed-note").hidden = !managed;
    for (const node of libraryForm.querySelectorAll("[data-own-config]")) node.hidden = managed;
    libraryForm.elements.libraries.required = !managed;
    audioField("picker-shortcuts").replaceChildren(...config.shortcuts.map(row =>
        pickerButton(row.name, () => browseAudioFolders(row.path))));
    if (!config.libraries.length) {
        audioField("library-settings").open = true;
        audioField("config-status").textContent = managed
            ? "None of the folders in Settings are available. Check them in Media Manager Settings."
            : "Add libraries in Media Manager Settings to start browsing and scanning.";
    }
}

audioField("settings-link").addEventListener("click", event => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    cockpit.jump("/cockpit-media-manager/settings");
});

libraryForm.addEventListener("submit", async event => {
    event.preventDefault();
    const status = audioField("config-status");
    const button = libraryForm.querySelector("button");
    button.disabled = true;
    try {
        const config = await audioRequest({action: "configure", ...Object.fromEntries(new FormData(libraryForm))});
        renderLibraryConfig(config);
        audioFolders.dispatchEvent(new Event("input", {bubbles: true}));
        status.textContent = "Library configuration saved.";
    } catch (error) {
        status.textContent = error.message;
    } finally {
        button.disabled = false;
    }
});

async function loadAudioSettings() {
    audioBusy = true;
    updateAudioControls();
    try {
        const settings = await audioRequest({ action: "settings" });
        renderLibraryConfig(settings.config);
        const language = audioForm.elements.keep;
        const options = (settings.languages ?? []).filter(option => option.value !== "eng");
        language.replaceChildren(new Option("English", "eng"),
            ...options.map(option => new Option(option.label, option.value)));
        if (!settings.keepCode) language.add(new Option(settings.keep, settings.keep));
        language.value = settings.keepCode ?? settings.keep;
        audioFolders.value = (settings.folders.length ? settings.folders : settings.roots).join("\n");
        const added = audioForm.elements.added;
        added.value = String(settings.added ?? "all");
        if (!added.value) added.value = "all";
        renderAudioFolders();
    } catch (error) {
        audioStatus.textContent = `Could not load saved search settings: ${error.message}`;
    } finally {
        audioBusy = false;
        updateAudioControls();
    }
}

async function saveAudioFolders() {
    const settings = audioSearchSettings();
    audioBusy = true;
    renderAudioPreview();
    try {
        await audioRequest({ action: "save", ...settings });
        audioStatus.textContent = "Search settings saved.";
    } catch (error) {
        audioStatus.textContent = error.message;
    } finally {
        audioBusy = false;
        renderAudioPreview();
    }
}
audioField("save").onclick = saveAudioFolders;

audioForm.addEventListener("input", event => {
    if (event.target === audioFolders) renderAudioFolders();
    updateAudioControls();
    if (!audioPreview) return;
    audioPreview = undefined;
    audioSelected.clear();
    audioOutcomes.clear();
    audioField("scan-summary").hidden = true;
    audioField("skips").hidden = true;
    audioStatus.textContent = "Search settings changed. Scan again to refresh the preview.";
    renderAudioPreview();
});

audioForm.addEventListener("submit", async event => {
    event.preventDefault();
    const settings = audioSearchSettings();
    audioBusy = true;
    audioPreview = undefined;
    audioPage = 0;
    audioSelected.clear();
    audioOutcomes.clear();
    audioField("skips").hidden = true;
    audioField("scan-summary").hidden = true;
    renderAudioPreview();
    audioStatus.textContent = "Starting scan…";
    try {
        const request = audioRequest({ action: "scan", ...settings });
        updateAudioControls();
        audioPreview = await request;
        const tracks = audioPreview.entries.reduce((total, entry) => total + entry.removed.length, 0);
        const range = audioAddedLabels[audioPreview.added];
        const older = audioPreview.older ?? 0;
        audioStatus.textContent = `Scanned ${audioPreview.checked.toLocaleString()} videos` +
            (range ? ` added in ${range}, ${older.toLocaleString()} older ${older === 1 ? "file" : "files"} not checked. ` : ". ") +
            `Found ${tracks.toLocaleString()} removable tracks in ${audioPreview.entries.length.toLocaleString()} videos. ` +
            `${audioPreview.errors.toLocaleString()} scan issues.`;
        const skips = audioField("skips");
        skips.hidden = !audioPreview.skips.length;
        const list = skips.querySelector("ul");
        list.replaceChildren();
        addLines(list, audioPreview.skips, "li");
        const summary = audioField("scan-summary");
        const counts = audioPreview.categories;
        summary.replaceChildren();
        addLines(summary, [
            `${counts.ready} ready`,
            `${audioPreview.entries.length - counts.ready} blocked by torrent checks`,
            `${counts.noKeep} without a matching audio language`,
            `${counts.protected} with protected or untagged audio and no safe removal`,
            `${counts.clean} already match`,
            `${audioPreview.errors} scan issues`,
            ...(range ? [`${older} older ${older === 1 ? "file" : "files"} not checked`] : []),
        ], "li");
        summary.hidden = false;
    } catch (error) {
        audioStatus.textContent = error.problem === "cancelled" ? "Scan cancelled." : error.message;
    } finally {
        audioScanProcess = null;
        audioBusy = false;
        renderAudioPreview();
    }
});

audioField("cancel").onclick = () => audioScanProcess?.close("cancelled");
audioField("back").onclick = () => { audioPage--; renderAudioPreview(); };
audioField("next").onclick = () => { audioPage++; renderAudioPreview(); };
audioField("select").onclick = () => {
    for (const entry of visibleAudioEntries()) {
        if (audioSelected.size >= 50) break;
        if (audioReady(entry) && !audioOutcomes.has(entry.id)) audioSelected.add(entry.id);
    }
    renderAudioPreview();
};
audioField("apply").onclick = () => {
    const selected = audioPreview.entries.filter(entry => audioSelected.has(entry.id));
    const tracks = selected.reduce((total, entry) => total + entry.removed.length, 0);
    audioField("confirm-summary").textContent = `Remove ${tracks} audio tracks from ${selected.length} videos?`;
    const list = audioField("confirm-list");
    list.replaceChildren();
    addLines(list, selected.map(entry => `${entry.path}: ${entry.removed.map(describeTrack).join("; ")}`), "li");
    audioDialog.returnValue = "cancel";
    audioDialog.showModal();
};
audioDialog.addEventListener("close", async () => {
    if (audioDialog.returnValue !== "apply" || audioBusy || !audioSelected.size) return;
    audioBusy = true;
    renderAudioPreview();
    audioStatus.textContent = "Starting removal…";
    try {
        currentAudioJob = await audioRequest({ action: "apply", revision: audioPreview.revision,
            ids: [...audioSelected] });
        audioSelected.clear();
        audioStatus.textContent = "Removal queued. You can leave this page.";
        renderAudioJob();
    } catch (error) {
        audioStatus.textContent = error.message;
    } finally {
        audioBusy = false;
        renderAudioPreview();
    }
});

function renderAudioJob() {
    const job = currentAudioJob;
    audioField("job").hidden = !job;
    if (!job) return;
    const updated = job.outcomes.filter(outcome => outcome.backup).length;
    audioField("job-status").textContent = `${job.status} · ${job.outcomes.length}/${job.items.length} processed · ` +
        `${updated} updated${job.current ? ` · ${job.current}` : ""}`;
    const progress = audioField("job-progress");
    progress.max = job.items.length;
    progress.value = job.outcomes.length;
    audioField("job-cancel").disabled = !audioJobActive();
    const results = audioField("job-results");
    results.replaceChildren();
    addLines(results, job.outcomes.map(outcome => `${outcome.path}: ${resultText(outcome)}`), "li");
    if (job.revision === audioPreview?.revision) {
        for (const outcome of job.outcomes) {
            audioOutcomes.set(outcome.id, outcome);
            audioSelected.delete(outcome.id);
        }
        renderAudioPreview();
    } else updateAudioControls();
}

async function refreshAudioJob() {
    if (document.hidden || jobPolling) return;
    jobPolling = true;
    try {
        const next = await audioRequest({ action: "job" });
        if (JSON.stringify(next) !== JSON.stringify(currentAudioJob)) {
            const wasActive = audioJobActive();
            currentAudioJob = next;
            renderAudioJob();
            if (wasActive && !audioJobActive() && audioField("history").open) loadAudioHistory();
        }
    } catch (error) {
        if (currentAudioJob) audioField("job-status").textContent = `Could not refresh job: ${error.message}`;
    } finally {
        jobPolling = false;
    }
}

audioField("job-cancel").onclick = async () => {
    try {
        await audioRequest({ action: "cancel", id: currentAudioJob.id });
        audioField("job-status").textContent = "Cancellation requested. The current video will finish first.";
    } catch (error) {
        audioField("job-status").textContent = error.message;
    }
};

const historyLabels = {
    updated: "Updated · original kept", restored: "Restored to the original", "original deleted": "Updated · original deleted",
    skipped: "Unchanged", prepared: "Interrupted, not verified",
};
let historyBusy = false;

function historyControls() {
    for (const button of audioField("history").querySelectorAll("button")) button.disabled = historyBusy;
    audioField("delete-age").disabled = historyBusy;
}

async function historyAction(payload, working) {
    const status = audioField("history-status");
    historyBusy = true;
    historyControls();
    status.textContent = working;
    try {
        return await audioRequest(payload);
    } finally {
        historyBusy = false;
        historyControls();
    }
}

async function loadAudioHistory(message = "") {
    const status = audioField("history-status");
    if (!message) status.textContent = "Loading history…";
    try {
        const history = await audioRequest({ action: "history" });
        const list = audioField("history-list");
        list.replaceChildren();
        const kept = history.filter(row => row.status === "updated");
        const space = kept.reduce((total, row) => total + (row.originalSize ?? 0), 0);
        status.textContent = message || (history.length
            ? `Showing up to 100 recent outcomes. ${kept.length} ${kept.length === 1 ? "original is" : "originals are"} kept, using ${audioSize(space)}.`
            : "No changes recorded.");
        for (const row of history) {
            const item = document.createElement("li");
            item.textContent = `${row.path} · ${historyLabels[row.status] ?? row.status ?? "Legacy backup"}`;
            const since = row.keptSince ? ` since ${new Date(row.keptSince * 1000).toLocaleDateString()}` : "";
            addLines(item, [
                ...(row.backup && row.status === "updated"
                    ? [`Original${row.originalSize ? ` (${audioSize(row.originalSize)})` : ""} kept${since}: ${row.backup}`] : []),
                ...(row.error ? [row.error] : []), ...(row.removed ?? []).map(track => `Removed: ${describeTrack(track)}`)], "small");
            if (row.status === "updated") {
                const actions = document.createElement("div");
                actions.className = "actions";
                const restore = pickerButton("Restore original", async () => {
                    if (!await Kit.confirm({ title: "Restore original audio", confirmLabel: "Restore",
                        message: `${row.path} is replaced by its original, with every audio track back.` })) return;
                    try {
                        await historyAction({ action: "restore", id: row.id }, "Restoring the original…");
                        await loadAudioHistory("Original restored.");
                    } catch (error) {
                        status.textContent = error.message;
                    }
                }, `Restore original of ${row.path}`);
                const remove = pickerButton("Delete original", async () => {
                    if (!await Kit.confirm({ title: "Delete original", confirmLabel: "Delete original", danger: true,
                        message: `The kept original of ${row.path}${row.originalSize ? ` (${audioSize(row.originalSize)})` : ""} is deleted to free its disk space. The updated video stays. This cannot be undone, and the video can no longer be restored.` })) return;
                    try {
                        const result = await historyAction({ action: "delete-originals", id: row.id }, "Deleting the original…");
                        await loadAudioHistory(`Original deleted. ${audioSize(result.freed)} freed.`);
                    } catch (error) {
                        status.textContent = error.message;
                    }
                }, `Delete original of ${row.path}`);
                remove.className = "danger";
                actions.append(restore, remove);
                item.append(actions);
            }
            list.append(item);
        }
        historyControls();
    } catch (error) {
        status.textContent = error.message;
    }
}
audioField("delete-old").onclick = async () => {
    const days = Number(audioField("delete-age").value);
    if (!await Kit.confirm({ title: "Delete old originals", confirmLabel: "Delete originals", danger: true,
        message: `Every kept original from an update at least ${days} days ago is deleted to free its disk space. The updated videos stay. ` +
            "An original is kept if its video changed since the update. This cannot be undone." })) return;
    const status = audioField("history-status");
    try {
        const result = await historyAction({ action: "delete-originals", days }, "Deleting old originals…");
        const kept = result.keptCount ? ` ${result.keptCount} kept because the video or original changed: ${result.kept.join("; ")}` : "";
        await loadAudioHistory(result.deleted || result.keptCount
            ? `${result.deleted} ${result.deleted === 1 ? "original" : "originals"} deleted, ${audioSize(result.freed)} freed.${kept}`
            : `No originals are ${days} or more days old.`);
    } catch (error) {
        status.textContent = error.message;
    }
};
audioField("history").addEventListener("toggle", () => {
    if (audioField("history").open) loadAudioHistory();
});
document.addEventListener("visibilitychange", refreshAudioJob);
setInterval(refreshAudioJob, 3500);
refreshAudioJob();
loadAudioSettings();
