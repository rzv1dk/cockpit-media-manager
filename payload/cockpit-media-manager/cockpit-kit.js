"use strict";
/* cockpit-kit 1.4.1: the parts every plugin in this collection shares, so they look and behave the same:
   a styled confirm dialog, toasts, the administrative-access lock screen and its watcher, and the Overview's
   status tiles.
   The master copy is in rzv1dk/cockpit-updates (kit/); each plugin carries an identical copy, checked in CI.
   It uses the host page's colours (--panel, --text, --accent ...) and falls back to its own. */
const Kit = (() => {
    const VERSION = "1.4.1";
    function el(tag, attrs, ...children) {
        const node = document.createElement(tag);
        for (const [k, v] of Object.entries(attrs || {})) {
            if (v === null || v === undefined || v === false) continue;
            if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
            else if (k === "class") node.className = v;
            else if (k === "style") node.style.cssText = v;  // CSSOM, which Cockpit's security policy allows; a style attribute is blocked
            else node.setAttribute(k, v === true ? "" : v);
        }
        for (const c of children.flat(Infinity)) if (c !== null && c !== undefined && c !== false) node.append(c instanceof Node ? c : String(c));
        return node;
    }
    function styles() {
        if (document.getElementById("cockpit-kit-css") || document.querySelector("link[href$='cockpit-kit.css']")) return;
        (document.head || document.documentElement).append(el("link", { id: "cockpit-kit-css", rel: "stylesheet", href: "cockpit-kit.css" }));
    }

    /* A styled replacement for window.confirm. Resolves true when confirmed, false otherwise.
       Tests may set window.kitTestConfirm = ({title, message}) => true/false to answer without the dialog. */
    function confirm({ title = "Are you sure?", message = "", confirmLabel = "OK", cancelLabel = "Cancel", danger = false } = {}) {
        if (typeof window.kitTestConfirm === "function") return Promise.resolve(Boolean(window.kitTestConfirm({ title, message, confirmLabel })));
        styles();
        return new Promise(resolve => {
            const previous = document.activeElement;
            let done = false;
            const finish = answer => {
                if (done) return;
                done = true; overlay.remove(); document.removeEventListener("keydown", key, true);
                if (previous && previous.focus) previous.focus();
                resolve(answer);
            };
            const ok = el("button", { type: "button", class: "ck-btn ck-ok", onclick: () => finish(true) }, confirmLabel);
            const cancel = el("button", { type: "button", class: "ck-btn ck-cancel", onclick: () => finish(false) }, cancelLabel);
            const overlay = el("div", { class: "ck-overlay", onclick: e => { if (e.target === overlay) finish(false) } },
                el("div", { class: `ck-dialog${danger ? " danger" : ""}`, role: "alertdialog", "aria-modal": "true", "aria-label": title },
                    el("div", { class: "ck-head" }, title),
                    message ? el("div", { class: "ck-body" }, message) : null,
                    el("div", { class: "ck-foot" }, cancel, ok)));
            const key = e => {
                if (e.key === "Escape") { e.preventDefault(); finish(false) }
                else if (e.key === "Tab") { e.preventDefault(); (document.activeElement === ok ? cancel : ok).focus() }
            };
            document.addEventListener("keydown", key, true);
            document.body.append(overlay);
            (danger ? cancel : ok).focus();
        });
    }

    function toast(message, bad = false) {
        styles();
        let box = document.querySelector(".ck-toasts");
        if (!box) { box = el("div", { class: "ck-toasts", role: "status", "aria-live": "polite" }); document.body.append(box) }
        const t = el("div", { class: `ck-toast${bad ? " bad" : ""}` }, message);
        box.append(t);
        setTimeout(() => t.remove(), bad ? 8000 : 4000);
    }

    const LOCK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>';
    /* The screen shown without administrative access. */
    function lockScreen(name, why) {
        styles();
        const icon = el("div", {});
        icon.innerHTML = LOCK; // constant markup
        return el("div", { class: "ck-locked" }, el("div", { class: "ck-card" }, icon,
            el("h1", {}, "Administrative access needed"),
            el("p", {}, `${name} ${why || "reads and changes this server's settings"}, so it only opens with administrative access.`),
            el("p", { class: "ck-sub" }, "Use Turn on administrative access (Limited access) in Cockpit's top bar. This page opens as soon as it's on.")));
    }

    /* Calls back with true (administrator), false (limited access) or null (still finding out), now and on every change. */
    function watchAdmin(callback) {
        try {
            const proxy = cockpit.dbus(null, { bus: "internal" }).proxy("cockpit.Superuser", "/superuser");
            let last;
            const update = () => {
                const now = proxy.Current === "init" || proxy.Current === undefined ? null : proxy.Current !== "none";
                if (now !== last) { last = now; callback(now) }
            };
            proxy.wait(update);
            proxy.addEventListener("changed", update);
        } catch (_) { callback(false) }
    }
    /* The Overview's status tiles, the same in every plugin: [{ icon, color, label, value, sub, onclick }].
       icon is an element (the plugin's own icon); color is blue, teal, amber, red, green, slate, violet or pink. */
    /* Log retention, the same in every plugin: how long change records are kept, how many there are, and Clear logs.
       helper is the plugin helper's argv (it answers logs-info, logs-keep DAYS and logs-clear). The element is kept
       across redraws; onChange runs after a change, to reload the page's log list. */
    const logBoxes = new Map();
    function logControls({ name, helper, onChange = () => {}, buttonClass = "btn" }) {
        const key = helper.join(" ");
        if (logBoxes.has(key)) { logBoxes.get(key).refresh(); return logBoxes.get(key).box }
        const call = args => cockpit.spawn([...helper, ...args], { superuser: "require", err: "message" }).then(out => JSON.parse(out));
        const LABELS = { 7: "7 days", 30: "30 days", 90: "90 days", 180: "6 months", 365: "1 year", 0: "Forever" };
        const select = el("select", { class: "ck-keep", "aria-label": "Keep logs for", disabled: true });
        const count = el("span", { class: "ck-sub ck-count" }, "");
        const clear = el("button", { type: "button", class: `${buttonClass} ck-clear`, disabled: true }, "Clear logs");
        const box = el("div", { class: "ck-logs" },
            el("label", { class: "ck-keep-label" }, "Keep logs for ", select), count, el("span", { class: "ck-gap" }), clear);
        let info = null, busy = false;
        const draw = () => {
            select.disabled = clear.disabled = busy || !info;
            if (!info || !Array.isArray(info.choices)) return;
            select.replaceChildren(...info.choices.map(d => el("option", { value: String(d), selected: d === info.keepDays }, LABELS[d] || `${d} days`)));
            count.textContent = `${info.records} ${info.records === 1 ? "record" : "records"} kept. Older ones are deleted automatically.`;
            if (!info.keepDays) count.textContent = `${info.records} ${info.records === 1 ? "record" : "records"} kept. Nothing is deleted automatically.`;
        };
        const refresh = () => call(["logs-info"]).then(r => { info = Array.isArray(r?.choices) ? r : null; if (!info) count.textContent = "Log settings are unavailable until the helper is updated."; draw() },
            () => { count.textContent = "Log settings are unavailable until the helper is updated."; });
        select.addEventListener("change", async () => {
            const chosen = select.value;  // read before redrawing, which resets the list to the saved choice
            busy = true; draw();
            try { info = await call(["logs-keep", chosen]); toast(info.removed ? `Kept for ${LABELS[info.keepDays]}; ${info.removed} older records deleted.` : `Logs are kept for ${LABELS[info.keepDays].toLowerCase()}.`); onChange() }
            catch (e) { toast(e.message || String(e), true) }
            busy = false; draw();
        });
        clear.addEventListener("click", async () => {
            const yes = await confirm({ title: "Clear logs", danger: true, confirmLabel: "Clear logs",
                message: `Permanently delete all of ${name}'s change records? A record that the logs were cleared, and by whom, is kept. Settings are not changed.` });
            if (!yes) return;
            busy = true; draw();
            try { info = await call(["logs-clear"]); toast(`Deleted ${info.removed} records.`); onChange() }
            catch (e) { toast(e.message || String(e), true) }
            busy = false; draw();
        });
        logBoxes.set(key, { box, refresh });
        void refresh();
        return box;
    }

    /* Export and import settings, the same in every plugin: Export downloads a JSON file; Import reads one, shows what it
       holds, and loads it (replacing items with the same name only when asked). The plugin supplies exportData() and
       importData(data, replace), which returns { created, updated, skipped, failed: [{ name, error }] }. */
    const transferBoxes = new Map();
    function settingsTransfer({ name, plugin, filename, exportData, importData, describe = d => "", onDone = () => {}, buttonClass = "btn", note = "" }) {
        if (transferBoxes.has(plugin)) return transferBoxes.get(plugin);
        const file = el("input", { type: "file", accept: ".json,application/json", hidden: true, "aria-label": "Settings file" });
        const exportBtn = el("button", { type: "button", class: buttonClass }, "Export settings");
        const importBtn = el("button", { type: "button", class: buttonClass }, "Import settings");
        const status = el("span", { class: "ck-sub" }, "");
        const box = el("div", { class: "ck-transfer" },
            el("div", { class: "ck-transfer-row" }, exportBtn, importBtn, status, file),
            note ? el("p", { class: "ck-sub" }, note) : null);
        exportBtn.addEventListener("click", async () => {
            exportBtn.disabled = true;
            try {
                const data = await exportData();
                const blob = new Blob([JSON.stringify(data, null, 2) + "\n"], { type: "application/json" });
                const link = el("a", { href: URL.createObjectURL(blob), download: filename || `${plugin}-settings.json` });
                document.body.append(link); link.click(); link.remove();
                setTimeout(() => URL.revokeObjectURL(link.href), 10000);
                toast(`Exported ${name}'s settings${describe(data) ? `: ${describe(data)}` : ""}.`);
            } catch (e) { toast(`Couldn't export: ${e.message || e}`, true) }
            exportBtn.disabled = false;
        });
        importBtn.addEventListener("click", () => { file.value = ""; file.click() });
        file.addEventListener("change", async () => {
            const chosen = file.files && file.files[0];
            if (!chosen) return;
            let data;
            try {
                if (chosen.size > 4 * 1024 * 1024) throw new Error("the file is larger than 4 MB");
                data = JSON.parse(await chosen.text());
                if (!data || data.plugin !== plugin) throw new Error(`it isn't a ${name} export`);
            } catch (e) { toast(`Couldn't read ${chosen.name}: ${e.message || e}`, true); return }
            const replace = el("input", { type: "checkbox" });
            const holds = describe(data);
            const yes = await new Promise(resolve => {
                const finish = v => { overlay.remove(); resolve(v) };
                const overlay = el("div", { class: "ck-overlay", onclick: e => { if (e.target === overlay) finish(false) } },
                    el("div", { class: "ck-dialog", role: "dialog", "aria-modal": "true", "aria-label": `Import ${name} settings` },
                        el("div", { class: "ck-head" }, `Import ${name} settings`),
                        el("div", { class: "ck-body" },
                            el("p", {}, `${chosen.name}${data.exported ? `, exported ${new Date(data.exported).toLocaleString()}` : ""}${data.version ? ` from ${name} v${data.version}` : ""}${holds ? `, holds ${holds}` : ""}.`),
                            el("p", {}, "New items are added. Items with a name that is already here are left as they are, unless you choose:"),
                            el("label", { class: "ck-check" }, replace, " Replace items with the same name"),
                            note ? el("p", { class: "ck-sub" }, note) : null),
                        el("div", { class: "ck-foot" },
                            el("button", { type: "button", class: "ck-btn ck-cancel", onclick: () => finish(false) }, "Cancel"),
                            el("button", { type: "button", class: "ck-btn ck-ok", onclick: () => finish(true) }, "Import"))));
                document.body.append(overlay);
            });
            if (!yes) return;
            importBtn.disabled = exportBtn.disabled = true;
            status.textContent = "Importing…";
            try {
                const r = await importData(data, replace.checked);
                const parts = [r.created?.length ? `${r.created.length} added` : "", r.updated?.length ? `${r.updated.length} replaced` : "",
                    r.skipped?.length ? `${r.skipped.length} already here (left as they were)` : "", r.failed?.length ? `${r.failed.length} failed` : ""].filter(Boolean);
                status.textContent = r.failed?.length ? `Failed: ${r.failed.map(f => `${f.name} (${f.error})`).join("; ")}` : "";
                toast(`Imported: ${parts.join(", ") || "nothing to change"}.`, Boolean(r.failed?.length));
                onDone(r);
            } catch (e) { status.textContent = ""; toast(`Couldn't import: ${e.message || e}`, true) }
            importBtn.disabled = exportBtn.disabled = false;
        });
        transferBoxes.set(plugin, box);
        return box;
    }

    function tiles(items, title = "") {
        styles();
        const grid = el("div", { class: "ck-tiles" }, items.filter(Boolean).map(t =>
            el(t.onclick ? "button" : "div", { type: t.onclick ? "button" : null, class: "ck-tile", onclick: t.onclick || null, title: t.title || null },
                el("span", { class: `ck-tic ck-${t.color || "slate"}` }, t.icon || null),
                el("span", {}, el("div", { class: "ck-tl" }, t.label),
                    el("div", { class: /^[\d.,…%\s]+$/.test(String(t.value ?? "…")) ? "ck-tv" : "ck-tv word" }, t.value ?? "…"),
                    // Every tile keeps its third line, so the labels and values line up across the row.
                    el("div", { class: "ck-ts" }, t.sub || "\u00a0")))));
        return title ? el("div", {}, el("div", { class: "ck-sec" }, title), grid) : grid;
    }
    return { VERSION, confirm, toast, lockScreen, watchAdmin, tiles, logControls, settingsTransfer };
})();
