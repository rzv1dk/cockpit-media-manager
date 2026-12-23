"use strict";

/* File Health: how far the background check is, the problems it found, and its options. Kept in its own scope, as
   the navigation script shares the page. */
(() => {
    const byId = id => document.getElementById(id);
    let state = null;
    let filled = false;

    async function ask(payload) {
        const process = cockpit.spawn(["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "health"], { err: "message" });
        process.input(`${JSON.stringify(payload)}\n`);
        const reply = JSON.parse(await process);
        if (reply.error) throw new Error(reply.error);
        return reply.result;
    }

    function setStatus(node, text, kind = "") {
        node.textContent = text;
        node.className = `mm-status ${kind}`.trim();
    }

    function element(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text) node.textContent = text;
        return node;
    }

    function button(text, action, label) {
        const node = element("button", "", text);
        node.type = "button";
        node.setAttribute("aria-label", label);
        node.addEventListener("click", action);
        return node;
    }

    function note() {
        const progress = state.progress;
        if (!state.libraries) return "No libraries are set up. Add them in Settings.";
        if (!state.settings.on && !state.running) return "The background check is off. Turn it on below, or use Check now.";
        if (!progress) return "Nothing has been checked yet. The check starts within the hour, or use Check now.";
        const left = progress.left ? ` ${progress.left.toLocaleString()} of ${progress.total.toLocaleString()} videos left.` : "";
        return `${progress.note}${left}${state.running ? "" : ` Last worked ${new Date(progress.at * 1000).toLocaleString()}.`}`;
    }

    function row(problem) {
        const line = document.createElement("tr");
        const file = element("td");
        const cut = problem.path.lastIndexOf("/");
        file.append(element("div", "", problem.path.slice(cut + 1)), element("div", "sub mono", problem.path.slice(0, cut)));
        const result = element("td");
        const [kind, label] = { damaged: ["bad", "Damaged"], green: ["green", "Shows green"] }[problem.status] ?? ["warn", "Has errors"];
        result.append(element("span", `mm-badge ${kind}`, label));
        const actions = element("td", "act");
        const name = problem.path.slice(cut + 1);
        actions.append(button("Check again", () => void act({ action: "again", path: problem.path }, true), `Check ${name} again`),
            button("Ignore", () => void act({ action: "ignore", path: problem.path }), `Ignore ${name} until it changes`));
        line.append(file, element("td", "", problem.detail), result, actions);
        return line;
    }

    function show(result) {
        state = result;
        const { counts, settings } = result;
        const total = Math.max(result.progress?.total ?? 0, counts.checked);
        byId("health-tiles").replaceChildren(Kit.tiles([
            { icon: mediaIcon("film"), color: "blue", label: "Checked", value: counts.checked.toLocaleString(), sub: total ? `of ${total.toLocaleString()} videos` : "" },
            { icon: mediaIcon("shield"), color: "green", label: "Healthy", value: counts.ok.toLocaleString(), sub: "no problems" },
            { icon: mediaIcon("pulse"), color: counts.problems ? "red" : "slate", label: "Problems", value: counts.problems.toLocaleString(),
              sub: [counts.green ? `${counts.green.toLocaleString()} will show green` : "", counts.ignored ? `${counts.ignored.toLocaleString()} more ignored` : ""].filter(Boolean).join(", ") },
        ]));
        byId("health-note").textContent = note();
        byId("health-now").disabled = result.running || !result.libraries;
        byId("health-now").textContent = result.running ? "Checking…" : "Check now";
        byId("health-ignored").hidden = !counts.ignored;
        const rows = byId("health-rows");
        if (result.problems.length) {
            rows.replaceChildren(...result.problems.map(row));
        } else {
            const cell = element("td", "empty", counts.checked ? "No problems found so far." : "Nothing has been checked yet.");
            cell.colSpan = 4;
            const line = document.createElement("tr");
            line.append(cell);
            rows.replaceChildren(line);
        }
        if (!filled) {
            filled = true;
            byId("health-on").checked = settings.on;
            byId("health-depth").value = settings.depth;
            byId("health-again").value = String(settings.again);
            byId("health-green").checked = settings.green;
            byId("health-when").value = settings.when;
            byId("health-start").value = settings.start;
            byId("health-end").value = settings.end;
            byId("health-minutes").value = String(settings.minutes);
            for (const box of dayBoxes()) box.checked = settings.days.includes(Number(box.value));
            times();
        }
        byId("health-clock").textContent = `The server's time is ${state.clock}.`;
    }

    const dayBoxes = () => [...document.querySelectorAll("#health-days input")];

    /* The two times only count when the check is kept to them. */
    function times() {
        const kept = byId("health-when").value === "hours";
        byId("health-start").disabled = byId("health-end").disabled = !kept;
        byId("health-times").classList.toggle("mm-off", !kept);
    }

    /* Starts this account's background check. It is a system service, so it needs administrative access. */
    async function start() {
        const user = (await cockpit.user()).name;
        await cockpit.spawn(["systemctl", "start", "--no-block", `cockpit-media-health@${user}.service`], { superuser: "require", err: "message" });
    }

    async function act(payload, run = false) {
        const status = byId("health-status");
        try {
            show(await ask(payload));
            if (run) await start();
            setStatus(status, run ? "The check has started. It waits for Encode's quiet hours if they apply." : "", "ok");
            if (run) window.setTimeout(() => void refresh(), 1500);
        } catch (error) {
            setStatus(status, error.message, "error");
        }
    }

    async function refresh() {
        try { show(await ask({ action: "status" })) } catch (error) { setStatus(byId("health-status"), error.message, "error") }
    }

    byId("health-now").addEventListener("click", () => void act({ action: "check-now" }, true));
    byId("health-ignored").addEventListener("click", () => void act({ action: "show-ignored" }));
    byId("health-form").addEventListener("change", () => { times(); setStatus(byId("health-saved"), "Unsaved changes.") });
    byId("health-form").addEventListener("submit", async event => {
        event.preventDefault();
        byId("health-save").disabled = true;
        try {
            const on = byId("health-on").checked;
            show(await ask({ action: "save", on, depth: byId("health-depth").value, again: Number(byId("health-again").value),
                green: byId("health-green").checked, when: byId("health-when").value, start: byId("health-start").value,
                end: byId("health-end").value, days: dayBoxes().filter(box => box.checked).map(box => Number(box.value)),
                minutes: Number(byId("health-minutes").value) }));
            setStatus(byId("health-saved"), !on ? "Saved." : state.schedule ? `Saved. The check runs ${state.schedule}.` : "Saved. The check runs every hour.", "ok");
        } catch (error) {
            setStatus(byId("health-saved"), error.message, "error");
        } finally {
            byId("health-save").disabled = false;
        }
    });
    void refresh();
    window.setInterval(() => { if (!cockpit.hidden) void refresh() }, 10000);
})();
