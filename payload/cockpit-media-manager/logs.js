"use strict";
/* Logs: Media Manager's background job runs and change records, from its entry point. */
const MM_ENTRY = ["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager"];
const rows = document.getElementById("log-rows");
const hours = document.getElementById("log-hours");
const search = document.getElementById("log-search");
const detail = document.getElementById("log-detail");
let entries = [];
let zone = "";

function cell(text, className) {
    const td = document.createElement("td");
    if (className) td.className = className;
    td.textContent = text;
    return td;
}
function draw() {
    const q = search.value.trim().toLowerCase();
    const list = entries.filter(e => !q || `${e.title} ${e.message}`.toLowerCase().includes(q));
    if (!list.length) {
        const tr = document.createElement("tr");
        tr.append(cell("Nothing in this time range.", "empty"));
        tr.firstChild.colSpan = 4;
        rows.replaceChildren(tr);
        return;
    }
    rows.replaceChildren(...list.slice(0, 500).map(e => {
        const tr = document.createElement("tr");
        const when = new Date(e.at * 1000).toLocaleString([], { timeZone: zone || undefined, day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
        const type = cell(e.type === "change" ? "Change" : "Job");
        if (e.level === "error") {
            const bad = document.createElement("span");
            bad.className = "status-badge failed";
            bad.textContent = "Failed";
            type.append(" ", bad);
        }
        const what = cell(e.title);
        if (e.message) {
            const sub = document.createElement("div");
            sub.className = "note";
            sub.textContent = e.message;
            what.append(sub);
        }
        const act = cell("");
        if (e.ref) {
            const button = document.createElement("button");
            button.type = "button";
            button.textContent = "Details";
            button.addEventListener("click", async () => {
                detail.hidden = false;
                detail.textContent = "Loading…";
                try { detail.textContent = JSON.parse(await cockpit.spawn([...MM_ENTRY, "log", e.ref], { err: "message" })).text }
                catch (error) { detail.textContent = error.message || String(error) }
            });
            act.append(button);
        }
        tr.append(cell(when, "nowrap"), type, what, act);
        return tr;
    }));
}
async function load() {
    try {
        const reply = JSON.parse(await cockpit.spawn([...MM_ENTRY, "logs", hours.value], { err: "message" }));
        entries = reply.entries;
        zone = reply.timezone || "";
        document.getElementById("log-zone").textContent = zone ? `Times are in the server's time zone, ${zone}.` : "";
    } catch (error) {
        entries = [];
        rows.replaceChildren();
        const tr = document.createElement("tr");
        tr.append(cell(error.message || String(error), "empty"));
        tr.firstChild.colSpan = 4;
        rows.append(tr);
        return;
    }
    draw();
}
hours.addEventListener("change", () => void load());
search.addEventListener("input", draw);
document.getElementById("log-refresh").addEventListener("click", () => void load());
void load();

/* How long change records are kept, and Clear logs: the same control as every other plugin. */
if (typeof Kit !== "undefined" && Kit.logControls) {
    document.getElementById("log-keep").append(Kit.logControls({ name: "Media Manager", helper: MM_ENTRY, buttonClass: "button",
        onChange: () => document.getElementById("log-refresh").click() }));
}
