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
        const cell = element("td", "act");
        const actions = cell.appendChild(element("div", "health-acts"));
        const name = problem.path.slice(cut + 1);
        actions.append(button("Check again", () => void act({ action: "again", path: problem.path }, true), `Check ${name} again`),
            button("Ignore", () => void act({ action: "ignore", path: problem.path }), `Ignore ${name} until it changes`));
        const problemCell = element("td", "", problem.detail);
        const fix = problem.fix;
        if (problem.fixing) {
            // How far the fix on the Encode queue is, kept up to date while the page is open.
            const going = fix.status === "running";
            const box = problemCell.appendChild(element("div", "health-fix"));
            const bar = box.appendChild(document.createElement("progress"));
            bar.max = 100;
            if (going) bar.value = fix.percent;
            bar.setAttribute("aria-label", going ? `Fixing ${name}: ${fix.percent}%` : `Fix for ${name} is waiting`);
            box.append(element("span", "sub", fix.status === "cancelling" ? "Stopping the fix…"
                : going ? `Being fixed: ${fix.message || "Re-encoding"}, ${fix.percent}%` : "Waiting on the Encode queue to be fixed"));
        } else if (fix && fix.status === "done") {
            problemCell.append(element("div", "health-fix sub", "Fixed by re-encoding. It is checked again on the next run, or use Check again."));
        } else if (fix && fix.status === "failed") {
            problemCell.append(element("div", "health-fix sub error", `The fix did not work: ${fix.message || "see the Encode page"}`));
        }
        if (!problem.fixing && problem.fixable && !(fix && fix.status === "done")) {
            actions.append(button("Fix…", () => confirmFirst({
                title: "Fix by re-encoding?", go: "Fix", path: problem.path,
                text: "The video is re-encoded to HEVC, skipping over what can't be read, and the new copy takes this file's place as an MKV once it decodes without errors.",
                note: "It joins the Encode queue and can take hours. Whatever was missing or unreadable stays missing. The original is kept in a rollback folder beside it until you delete it on the Encode page.",
            }, () => act({ action: "fix", path: problem.path }, false, "Added to the Encode queue. Follow it on the Encode page.")), `Fix ${name} by re-encoding`));
        }
        if (problem.fingerprint) {
            const remove = button("Delete…", () => confirmFirst({
                title: "Permanently delete file?", go: "Delete", danger: true, path: problem.path, tidy: true,
                text: "The file is deleted from the library.", note: "It cannot be recovered from here.",
            }, tidy => deleteFiles([problem], tidy)), `Delete ${name}`);
            remove.className = "danger";
            actions.append(remove);
        }
        line.append(file, problemCell, result, cell);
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
        byId("health-delete-damaged").hidden = !damaged().length;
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

    /* Asks before a file is changed. Escape or Cancel leaves it alone. */
    let confirmed = null;
    function confirmFirst(words, action) {
        const dialog = byId("health-confirm");
        byId("health-confirm-title").textContent = words.title;
        byId("health-confirm-text").textContent = words.text;
        byId("health-confirm-path").textContent = words.path ?? "";
        byId("health-confirm-path").hidden = !words.path;
        const names = words.list ?? [];
        byId("health-confirm-list").replaceChildren(...names.slice(0, 30).map(text => element("li", "", text)),
            ...(names.length > 30 ? [element("li", "", `and ${(names.length - 30).toLocaleString()} more`)] : []));
        byId("health-confirm-list").hidden = !names.length;
        byId("health-confirm-tidy-row").hidden = !words.tidy;
        byId("health-confirm-tidy").checked = Boolean(words.tidy);
        byId("health-confirm-note").textContent = words.note;
        byId("health-confirm-go").textContent = words.go;
        byId("health-confirm-go").className = words.danger ? "danger" : "primary";
        confirmed = action;
        dialog.returnValue = "";  // Escape keeps the previous value, which must never be "go"
        dialog.showModal();
    }
    byId("health-confirm").addEventListener("close", () => {
        const action = confirmed;
        confirmed = null;
        if (action && byId("health-confirm").returnValue === "go") void action(byId("health-confirm-tidy").checked);
    });

    const helper = (...args) => cockpit.spawn(["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "actions", ...args], { err: "message" });
    const plain = error => String(error.message || error).replace(/^Error: /, "");
    const damaged = () => (state?.problems ?? []).filter(problem => problem.status === "damaged" && problem.fingerprint && !problem.fixing);
    const many = (count, word) => `${count.toLocaleString()} ${word}${count === 1 ? "" : "s"}`;

    function size(bytes) {
        const units = ["bytes", "KB", "MB", "GB"];
        let value = bytes, unit = 0;
        while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit += 1 }
        return `${unit ? value.toFixed(1) : value} ${units[unit]}`;
    }

    /* Removes folders with nothing to play in them; the helper checks each again first. Returns how many went. */
    async function removeFolders(folders) {
        if (!folders.length) return 0;
        const process = helper("tidy-remove");
        process.input(`${JSON.stringify({ folders })}\n`);
        return JSON.parse(await process).results.filter(result => result.removed).length;
    }

    /* Deletes files one by one through the checked helper, then, if asked, the folders they leave with nothing to play. */
    async function deleteFiles(problems, tidy) {
        const status = byId("health-status");
        const gone = [], failed = [];
        for (const [index, problem] of problems.entries()) {
            if (problems.length > 1) setStatus(status, `Deleting ${index + 1} of ${problems.length}…`);
            try {
                await helper("delete", problem.path, problem.fingerprint);
                gone.push(problem.path);
            } catch (error) {
                failed.push(plain(error));
            }
        }
        let folders = 0, trouble = "";
        try {
            if (tidy) folders = await removeFolders([...new Set(gone.map(path => path.slice(0, path.lastIndexOf("/"))))]);
            if (gone.length) show(await ask({ action: "deleted", paths: gone }));
        } catch (error) {
            trouble = ` ${plain(error)}`;
        }
        const done = gone.length === 1 && problems.length === 1 ? `Deleted ${gone[0]}.` : `Deleted ${many(gone.length, "file")}.`;
        setStatus(status, `${gone.length ? done : ""}${folders ? ` Removed ${many(folders, "folder")}.` : ""}`
            + `${failed.length ? ` ${problems.length === 1 ? "Not deleted" : `${failed.length} not deleted`}: ${failed[0]}` : ""}${trouble}`.trim(),
            failed.length || trouble ? "error" : "ok");
        if (failed.length) void refresh();
    }

    byId("health-delete-damaged").addEventListener("click", () => {
        const files = damaged();
        confirmFirst({
            title: `Permanently delete ${many(files.length, "damaged file")}?`, go: `Delete ${many(files.length, "file")}`, danger: true, tidy: true,
            text: "Every file listed as Damaged is deleted from the library. Files with errors or that show green are left alone.",
            list: files.map(problem => problem.path), note: "They cannot be recovered from here.",
        }, tidy => deleteFiles(files, tidy));
    });

    byId("health-tidy").addEventListener("click", async () => {
        const status = byId("health-status");
        setStatus(status, "Looking for folders with nothing to play in them…");
        try {
            const found = JSON.parse(await helper("tidy-list"));
            if (!found.folders.length) return setStatus(status, "No folders to clean up: every film and show folder has video or audio in it, and none is empty.", "ok");
            setStatus(status, "");
            const files = found.folders.reduce((sum, folder) => sum + folder.files, 0);
            const bytes = found.folders.reduce((sum, folder) => sum + folder.bytes, 0);
            confirmFirst({
                title: `Remove ${many(found.folders.length, "folder")}${found.more ? " (the first found)" : ""}?`, go: "Remove", danger: true,
                text: files ? `These library folders hold no video or audio, or nothing at all. They are removed with what is left in them: ${many(files, "other file")} such as artwork, subtitles and notes, ${size(bytes)} in all.`
                    : "These library folders are empty.",
                list: found.folders.map(folder => folder.files ? `${folder.path} (${many(folder.files, "file")})` : folder.path),
                note: "They cannot be recovered from here.",
            }, async () => {
                try {
                    const removed = await removeFolders(found.folders.map(folder => folder.path));
                    setStatus(status, `Removed ${many(removed, "folder")}.${removed < found.folders.length ? ` ${found.folders.length - removed} changed meanwhile and were kept.` : ""}`, "ok");
                } catch (error) {
                    setStatus(status, plain(error), "error");
                }
            });
        } catch (error) {
            setStatus(status, plain(error), "error");
        }
    });

    async function act(payload, run = false, done = "") {
        const status = byId("health-status");
        try {
            show(await ask(payload));
            if (run) await start();
            setStatus(status, run ? "The check has started. It waits for Encode's quiet hours if they apply." : done, done || run ? "ok" : "");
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
