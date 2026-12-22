"use strict";

/* Encode's Quiet hours panel, and why the queue is waiting. The rules are kept by the queue helper. */
(() => {
    const byId = id => document.getElementById(id);
    const boxes = { hours: "quiet-hours", finish: "quiet-finish", emby: "quiet-emby" };
    let known = null;

    async function ask(settings) {
        const argv = ["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "queue", "quiet-hours"];
        return JSON.parse(await cockpit.spawn(settings ? [...argv, JSON.stringify(settings)] : argv, { err: "message" }));
    }

    function status(text, state = "") {
        byId("quiet-status").textContent = text;
        byId("quiet-status").className = `mm-status ${state}`.trim();
    }

    function controls() {
        const on = byId("quiet-hours").checked;
        for (const id of ["quiet-start", "quiet-end", "quiet-finish"]) byId(id).disabled = !on;
        byId("quiet-emby").disabled = !known?.emby && !byId("quiet-emby").checked;
        byId("quiet-no-emby").hidden = Boolean(known?.emby);
    }

    function show(reply, fill) {
        known = reply;
        byId("quiet-waiting").hidden = !reply.waiting;
        byId("quiet-waiting").textContent = reply.waiting;
        byId("quiet-clock").textContent = `The server\u2019s time is ${reply.clock}.`;
        if (!fill) return;
        for (const [name, id] of Object.entries(boxes)) byId(id).checked = reply.settings[name];
        byId("quiet-start").value = reply.settings.start;
        byId("quiet-end").value = reply.settings.end;
        controls();
    }

    byId("quiet-form").addEventListener("change", () => { controls(); status("Unsaved changes.") });
    byId("quiet-form").addEventListener("submit", async event => {
        event.preventDefault();
        byId("quiet-save").disabled = true;
        try {
            const settings = { start: byId("quiet-start").value, end: byId("quiet-end").value };
            for (const [name, id] of Object.entries(boxes)) settings[name] = byId(id).checked;
            show(await ask(settings), true);
            status("Saved.", "ok");
        } catch (error) {
            status(String(error.message || error).replace(/^Error: /, ""), "error");
        } finally {
            byId("quiet-save").disabled = false;
        }
    });
    ask().then(reply => show(reply, true), error => status(`Could not read quiet hours: ${error.message}`, "error"));
    setInterval(() => { if (!cockpit.hidden) ask().then(reply => show(reply, false), () => {}) }, 15000);
})();
