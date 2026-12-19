"use strict";

const ytField = id => document.getElementById(`youtube-${id}`);
const ytSettings = ytField("settings");
const ytPreview = ytField("preview");
const ytChannels = ytField("channels");
let ytPlan;
let ytBusy = false;
let ytDirty = false;

async function ytRequest(action, fields = {}) {
    const process = cockpit.spawn([
        "/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "youtube",
    ], { err: "message" });
    process.input(JSON.stringify({ action, ...fields }) + "\n");
    const reply = JSON.parse(await process);
    if (reply.error) throw new Error(reply.error);
    return reply.result;
}

function ytButtons() {
    ytField("create").disabled = ytBusy || ytDirty || !ytPlan?.entries.length;
    ytPreview.querySelector("[type=submit]").disabled = ytBusy || ytDirty;
    ytSettings.querySelector("[type=submit]").disabled = ytBusy;
    ytField("refresh").disabled = ytBusy;
}

async function ytAction(work) {
    if (ytBusy) return;
    ytBusy = true;
    ytButtons();
    try {
        await work();
    } catch (error) {
        ytField("message").textContent = error.message || String(error);
    } finally {
        ytBusy = false;
        ytButtons();
    }
}

function ytList(element, lines) {
    element.replaceChildren(...lines.map(line => {
        const li = document.createElement("li");
        li.textContent = line;
        return li;
    }));
}

function ytTime(text) {
    const time = new Date(text);
    return Number.isNaN(time.getTime()) ? text : time.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
}

function ytPlural(count, word) {
    return `${count} ${word}${count === 1 ? "" : "s"}`;
}

function ytStatus(state) {
    const last = state.last;
    const badge = ytField("last-badge");
    const issues = last?.issues?.length ?? 0;
    badge.className = `mm-badge ${!last ? "" : last.failed ? "bad" : issues ? "warn" : "ok"}`.trim();
    badge.textContent = !last ? "" : last.failed ? "Failed" : issues ? ytPlural(issues, "issue") : "OK";
    if (!last) ytField("last").textContent = "No runs yet.";
    else if (last.failed) ytField("last").textContent = `${ytTime(last.finished)} · ${last.mode} run stopped`;
    else {
        const range = last.start && last.end ? ` · uploads from ${last.start} through ${last.end}` : "";
        const shorts = last.shorts ? ` · ${last.shorts} Shorts skipped` : "";
        ytField("last").textContent = `${ytTime(last.finished)} · ${last.mode}${range} · ${last.created ?? 0} created · ${last.existing ?? 0} already present · ${last.excluded ?? 0} excluded${shorts}`;
    }
    ytField("next").textContent = state.next
        ? `Next scheduled run: ${ytTime(state.next)}.`
        : "Automatic runs are off.";
    ytList(ytField("issues"), last?.issues ?? []);
}

function ytSettingsData() {
    const data = Object.fromEntries(new FormData(ytSettings));
    for (const field of ytSettings.querySelectorAll("input[type=checkbox]")) data[field.name] = field.checked;
    return data;
}

function ytResetPreview() {
    ytPlan = null;
    ytField("results").hidden = true;
    ytButtons();
}

function ytChanged() {
    ytDirty = true;
    ytResetPreview();
    ytCount();
    ytField("message").textContent = "Save to use these settings for an import.";
}

function ytCount() {
    ytField("count").textContent = `(${ytChannels.value.split("\n").filter(line => line.trim()).length})`;
}

ytSettings.addEventListener("input", ytChanged);
ytChannels.addEventListener("input", ytChanged);

ytField("lookup").addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const button = form.querySelector("button");
    const message = ytField("lookup-status");
    const matches = ytField("matches");
    button.disabled = true;
    matches.replaceChildren();
    message.textContent = "Looking up YouTube channels…";
    try {
        const results = await ytRequest("lookup", { query: form.elements.query.value });
        message.textContent = results.length ? "Choose a channel to add." : "No channels found.";
        for (const channel of results) {
            const item = document.createElement("li");
            const label = document.createElement("span");
            label.textContent = `${channel.title} · ${channel.handle || channel.id}`;
            const add = document.createElement("button");
            add.type = "button";
            add.textContent = "Add";
            add.setAttribute("aria-label", `Add ${channel.title}`);
            add.addEventListener("click", () => {
                const name = channel.title.replace(/[<>:"/\\|?*\x00-\x1f]/g, " ").replace(/\s+/g, " ").trim();
                const handle = /^@[\p{L}\p{N}_.-]{2,50}$/u.test(channel.handle) ? channel.handle : "";
                const duplicate = ytChannels.value.split("\n").some(line => {
                    const [folder, ...sources] = line.split("|").map(part => part.trim());
                    return folder.toLowerCase() === name.toLowerCase() || sources.includes(channel.id)
                        || (handle && sources.some(source => source.toLowerCase() === handle.toLowerCase()));
                });
                if (duplicate) {
                    message.textContent = "That channel or folder name is already in the list.";
                    return;
                }
                const row = [name, handle, channel.id].filter(Boolean).join(" | ");
                ytChannels.value = [ytChannels.value.trim(), row].filter(Boolean).join("\n");
                ytChanged();
                message.textContent = `Added ${channel.title} to the list. Select Save to keep it.`;
            });
            item.append(label, add);
            matches.append(item);
        }
    } catch (error) {
        message.textContent = error.message || String(error);
    } finally {
        button.disabled = false;
    }
});

ytSettings.addEventListener("submit", event => {
    event.preventDefault();
    ytAction(async () => {
        const form = ytSettingsData();
        const state = await ytRequest("save", { settings: form });
        if (JSON.stringify(ytSettingsData()) === JSON.stringify(form)) ytDirty = false;
        ytResetPreview();
        ytField("example").textContent = `Example: ${state.example}`;
        ytStatus(state);
        ytField("message").textContent = "Settings saved.";
    });
});

ytPreview.addEventListener("input", ytResetPreview);
ytPreview.addEventListener("submit", event => {
    event.preventDefault();
    if (ytDirty) return;
    ytAction(async () => {
        ytResetPreview();
        const dates = Object.fromEntries(new FormData(ytPreview));
        ytField("message").textContent = "Checking YouTube uploads…";
        const plan = await ytRequest("preview", dates);
        if (ytDirty || dates.start !== ytPreview.elements.start.value || dates.end !== ytPreview.elements.end.value) return;
        ytPlan = plan;
        const parts = [ytPlural(plan.entries.length, "new file"), `${plan.existing} already present`,
            `${plan.excluded} excluded (live, upcoming or members-only)`];
        if (plan.shorts) parts.push(`${plan.shorts} Shorts skipped`);
        parts.push(ytPlural(plan.issues.length, "issue"));
        let message = parts.join(" · ");
        if (plan.pinned?.length) {
            message += `. Channel IDs found and pinned for ${plan.pinned.join(", ")}.`;
            if (!ytDirty) ytChannels.value = plan.channels;
        }
        ytField("message").textContent = message;
        ytField("summary").textContent = plan.issues.length ? "Proposed files and issues" : "Proposed files";
        ytField("plan-issues-title").hidden = !plan.issues.length;
        ytList(ytField("plan-issues"), plan.issues);
        ytField("files-title").hidden = !plan.entries.length;
        ytField("files").replaceChildren(...plan.entries.map(entry => {
            const item = document.createElement("li");
            const url = document.createElement("small");
            url.textContent = entry.url;
            item.append(entry.path, url);
            return item;
        }));
        ytField("results").hidden = !(plan.entries.length || plan.issues.length);
        ytField("results").open = true;
    });
});

ytField("create").addEventListener("click", async () => {
    if (!ytPlan || ytDirty || !await Kit.confirm({ title: "Create shortcuts", message: `${ytPlan.entries.length} shortcuts are created in ${ytPlan.root}.`, confirmLabel: "Create" })) return;
    ytAction(async () => {
        const token = ytPlan.token;
        ytResetPreview();
        const state = await ytRequest("apply", { token });
        ytStatus(state);
        const issueCount = state.last.issues?.length ?? 0;
        ytField("message").textContent = `${state.last.created} shortcuts created. ${issueCount ? `See Last completed run for ${issueCount} issues.` : "Your media server picks them up on its next library scan."}`;
    });
});

ytField("refresh").addEventListener("click", () => ytAction(async () => {
    ytStatus(await ytRequest("status"));
}));

ytAction(async () => {
    const state = await ytRequest("status");
    for (const [name, value] of Object.entries(state.settings)) {
        const field = ytSettings.elements[name];
        if (field.type === "checkbox") field.checked = value;
        else field.value = value;
    }
    ytPreview.elements.start.value = state.start;
    ytPreview.elements.end.value = state.today;
    ytCount();
    ytField("example").textContent = `Example: ${state.example}`;
    ytStatus(state);
});
