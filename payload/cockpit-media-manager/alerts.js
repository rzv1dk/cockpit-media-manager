"use strict";

/* The Alerts panel in Settings: which alerts to send, and whether Updates' notifications can send them. Uses the
   helper() and setStatus() of settings.js. */
(() => {
    const form = document.getElementById("alerts-form");
    const fields = [...form.querySelectorAll("[data-alert]")];
    const status = document.getElementById("alerts-status");
    const off = document.getElementById("alerts-off");
    const ask = payload => helper(["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "alerts"], payload);

    function controls() {
        const on = name => form.querySelector(`[data-alert=${name}]`).checked;
        form.querySelector("[data-alert=freeGB]").disabled = !on("space");
        form.querySelector("[data-alert=failingHours]").disabled = !on("indexers");
    }

    function show({ settings }) {
        for (const field of fields) {
            if (field.type === "checkbox") field.checked = settings[field.dataset.alert];
            else field.value = settings[field.dataset.alert];
        }
        controls();
    }

    form.addEventListener("input", () => { controls(); setStatus(status, "Unsaved changes.") });
    form.addEventListener("submit", async event => {
        event.preventDefault();
        const payload = { action: "save" };
        for (const field of fields) payload[field.dataset.alert] = field.type === "checkbox" ? field.checked : field.valueAsNumber;
        document.getElementById("alerts-save").disabled = true;
        try {
            show(await ask(payload));
            setStatus(status, "Saved.", "ok");
        } catch (error) {
            setStatus(status, error.message, true);
        } finally {
            document.getElementById("alerts-save").disabled = false;
        }
    });
    ask({ action: "settings" }).then(show, error => setStatus(status, `Could not read the alert settings: ${error.message}`, true));

    /* cockpit-notify is Updates' own, and answers only with administrative access. */
    cockpit.spawn(["/usr/local/sbin/cockpit-notify", "status"], { superuser: "require", err: "message" }).then(output => {
        const reply = JSON.parse(output);
        off.textContent = !reply.enabled ? "Notifications are off, so no alerts are sent. Turn them on in Updates > Settings > Notifications."
            : reply.events?.media === false ? "Notifications leave out Media Manager, so no alerts are sent. Tick it in Updates > Settings > Notifications." : "";
        off.hidden = !off.textContent;
    }, () => {
        off.textContent = "Alerts need the Updates plugin with notifications turned on, and it could not be asked.";
        off.hidden = false;
    });
})();
