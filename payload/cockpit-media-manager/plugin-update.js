"use strict";
/* Plugin version and one-click update, the same in every plugin of this collection.
   PluginUpdate.panel({ name, repo, installer, version, versionFile }) returns one element that keeps itself up to
   date: the installed version, the newest on GitHub (the latest release, or the main branch when that is newer),
   Check again, and Update now, which runs the collection's installer (installed by Updates) for this plugin only.
   PluginUpdate.badge(same options) returns the title bar's part: whether the installed version is the newest, and a
   one-click Update button when it isn't. The two share one check and one update run.
   The GitHub check is kept for an hour, so opening the page often doesn't run into GitHub's rate limit. */
const PluginUpdate = (() => {
    const INSTALLER = "/usr/local/sbin/cockpit-plugins-update";
    const CACHE_FOR = 60 * 60 * 1000;
    let box = null, chip = null, outputDialog = null, opts = null;
    const st = { latest: null, checking: false, error: "", run: null, helper: null, user: null };

    function el(tag, attrs, ...children) {
        const e = document.createElement(tag);
        for (const [k, v] of Object.entries(attrs || {})) {
            if (v === null || v === undefined || v === false) continue;
            if (k === "class") e.className = v;
            else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
            else if (k === "disabled") e.disabled = !!v;
            else if (k === "style") e.style.cssText = v;  // CSSOM, which Cockpit's security policy allows; a style attribute is blocked
            else e.setAttribute(k, v === true ? "" : v);
        }
        for (const c of children.flat(Infinity)) if (c !== null && c !== undefined && c !== false) e.append(c instanceof Node ? c : document.createTextNode(String(c)));
        return e;
    }
    const spawn = (argv, admin) => new Promise((resolve, reject) => {
        cockpit.spawn(argv, { ...(admin ? { superuser: "require" } : {}), err: "message" })
            .then(resolve, e => reject(new Error((e && e.message) || String(e))));
    });
    const newer = (a, b) => {  // true when version a is newer than b
        const pa = String(a || "").replace(/^v/, "").split(".").map(Number), pb = String(b || "").replace(/^v/, "").split(".").map(Number);
        for (let i = 0; i < 3; i++) { if ((pa[i] || 0) !== (pb[i] || 0)) return (pa[i] || 0) > (pb[i] || 0) }
        return false;
    };
    const curl = url => spawn(["curl", "-fsSL", "--connect-timeout", "10", "--max-time", "20", "--proto", "=https", "--proto-redir", "=https",
        "--max-filesize", "1048576", url], false);

    async function check(force = false) {
        const key = `plugin-update:${opts.repo}`;
        if (!force) {
            try {
                const saved = JSON.parse(sessionStorage.getItem(key) || "null");
                if (saved && Date.now() - saved.at < CACHE_FOR) { st.latest = saved.latest; draw(); return }
            } catch (_) { /* storage unavailable: check now */ }
        }
        st.checking = true; st.error = ""; draw();
        const [release, main] = await Promise.allSettled([
            curl(`https://api.github.com/repos/${opts.repo}/releases/latest`).then(out => {
                const tag = JSON.parse(out).tag_name || "";
                return /^v\d+\.\d+\.\d+$/.test(tag) ? tag.slice(1) : null;
            }),
            curl(`https://github.com/${opts.repo}/raw/main/${opts.versionFile}`).then(out => {
                const m = opts.versionFile.endsWith(".js") ? /VERSION = "(\d+\.\d+\.\d+)"/.exec(out) : /^(\d+\.\d+\.\d+)\s*$/.exec(out.trim());
                return m ? m[1] : null;
            })]);
        const rel = release.status === "fulfilled" ? release.value : null, code = main.status === "fulfilled" ? main.value : null;
        st.checking = false;
        if (!rel && !code) { st.error = "Couldn't reach GitHub to check for a newer version."; draw(); return }
        st.latest = { version: newer(code, rel) ? code : rel, from: newer(code, rel) ? "main branch" : "release", release: rel, main: code };
        try { sessionStorage.setItem(key, JSON.stringify({ at: Date.now(), latest: st.latest })) } catch (_) { /* fine */ }
        draw();
    }

    async function update() {
        if (st.run?.running) return;  // one update at a time: a second click or confirm waits for the first
        st.run = { output: "", running: true, ok: null };
        draw();
        if (!st.user) {
            try { st.user = (await cockpit.user())?.name || null } catch (_) { st.user = null }
        }
        if (!st.user) {
            st.run.output = "Update failed: the signed-in Cockpit account could not be read, so the update was not started. Reload Cockpit and try again.";
            st.run.ok = false; st.run.running = false;
            draw();
            return;
        }
        const process = cockpit.spawn([INSTALLER, "--user", st.user, "--only", opts.installer],
            { superuser: "require", err: "out", environ: ["LC_ALL=C.UTF-8"] });
        process.stream(chunk => { st.run.output += chunk; draw() });
        try { await process; st.run.ok = true } catch (e) { st.run.ok = false; st.run.output += `\n${(e && e.message) || e}` }
        st.run.running = false;
        try { sessionStorage.removeItem(`plugin-update:${opts.repo}`) } catch (_) { /* fine */ }
        draw();
    }

    function askUpdate() {
        const message = `Update ${opts.name} to v${st.latest.version}? Its settings and data are kept. Reload Cockpit afterwards to load the new version.`;
        const asked = typeof Kit !== "undefined" ? Kit.confirm({ title: `Update ${opts.name}`, message, confirmLabel: "Update" })
            : Promise.resolve(window.confirm(message));
        void asked.then(yes => { if (yes) void update() });
    }

    /* The update's output, in a dialog over the page (from the title bar, on any page). */
    function showOutput() {
        if (outputDialog) return;
        const close = () => { outputDialog?.remove(); outputDialog = null; document.removeEventListener("keydown", onKey) };
        const onKey = e => { if (e.key === "Escape") close() };
        outputDialog = el("div", { class: "ck-overlay", onclick: e => { if (e.target === outputDialog) close() } },
            el("div", { class: "ck-dialog pu-dialog", role: "dialog", "aria-modal": "true", "aria-label": `Updating ${opts.name}` },
                el("div", { class: "ck-head" }, `Updating ${opts.name}`),
                el("div", { class: "ck-body" }, el("pre", { class: "pu-out" })),
                el("div", { class: "ck-foot" }, el("button", { type: "button", class: "ck-btn ck-cancel pu-close", onclick: close }, "Close"),
                    el("button", { type: "button", class: "ck-btn ck-ok pu-reload", hidden: true, onclick: () => window.top.location.reload() }, "Reload Cockpit"))));
        document.addEventListener("keydown", onKey);
        document.body.append(outputDialog);
        draw();
    }

    function drawChip() {
        if (!chip) return;
        const latest = st.latest, current = opts.version, run = st.run;
        const available = latest && newer(latest.version, current);
        const facts = latest ? `Installed v${current} · on GitHub v${latest.version} (${latest.from})` : "";
        let part = null;
        if (run?.running) part = el("button", { type: "button", class: "pu-chip busy", title: "Show the update's progress", onclick: showOutput }, el("span", { class: "pu-spin" }), "Updating…");
        else if (run?.ok) part = el("button", { type: "button", class: "pu-chip go", title: "Reload Cockpit to load the new version", onclick: () => window.top.location.reload() }, "Reload to finish update");
        else if (run && !run.ok) part = el("button", { type: "button", class: "pu-chip bad", title: "Show what went wrong", onclick: showOutput }, "Update failed");
        else if (st.checking) part = el("span", { class: "pu-chip quiet" }, "Checking…");
        else if (st.error) part = el("button", { type: "button", class: "pu-chip quiet", title: `${st.error} Select to try again.`, onclick: () => void check(true) }, "Couldn't check");
        else if (available && st.helper === true) part = el("button", { type: "button", class: "pu-chip go", title: facts, onclick: askUpdate }, `Update to v${latest.version}`);
        else if (available) part = el("span", { class: "pu-chip info", title: `${facts}. One-click updates need Updates (rzv1dk/cockpit-updates).` }, `v${latest.version} available`);
        else if (latest) part = el("button", { type: "button", class: "pu-chip quiet", title: `${facts}. Select to check again.`, onclick: () => void check(true) }, "Up to date");
        chip.replaceChildren(...(part ? [part] : []));
    }

    function draw() {
        drawChip();
        if (outputDialog && st.run) {
            const pre = outputDialog.querySelector(".pu-out");
            pre.textContent = st.run.output || "Starting…";
            pre.scrollTop = pre.scrollHeight;
            outputDialog.querySelector(".pu-reload").hidden = !st.run.ok;
        }
        if (!box) return;
        const latest = st.latest, current = opts.version;
        const available = latest && newer(latest.version, current);
        const status = st.checking ? el("span", { class: "pu-badge" }, "Checking GitHub…")
            : st.error ? el("span", { class: "pu-badge warn" }, st.error)
            : !latest ? null
            : available ? el("span", { class: "pu-badge info" }, `Update available: v${latest.version} (${latest.from})`)
            : el("span", { class: "pu-badge ok" }, `Up to date (v${current})`);
        const canUpdate = st.helper === true;
        box.replaceChildren(...[
            el("div", { class: "pu-row" },
                el("div", { class: "pu-facts" },
                    el("div", {}, el("div", { class: "pu-sub" }, "Installed"), el("div", { class: "pu-v" }, `v${current}`)),
                    el("div", {}, el("div", { class: "pu-sub" }, "On GitHub"),
                        el("div", { class: "pu-v" }, latest ? `v${latest.version}` : "—",
                            latest ? el("span", { class: "pu-sub" }, ` · release ${latest.release ? `v${latest.release}` : "none"} · main branch ${latest.main ? `v${latest.main}` : "?"}`) : null)),
                    el("div", {}, el("div", { class: "pu-sub" }, "Status"), status)),
                el("span", { class: "pu-spacer" }),
                el("button", { type: "button", class: "btn", disabled: st.checking || st.run?.running, onclick: () => void check(true) }, "Check again"),
                available && canUpdate ? el("button", { type: "button", class: "btn primary", disabled: st.run?.running, onclick: askUpdate },
                    st.run?.running ? "Updating…" : "Update now") : null),
            st.helper === false ? el("p", { class: "pu-sub" }, "One-click updates need the collection's installer, which Updates installs. Install Updates (rzv1dk/cockpit-updates), or update from the command line.") : null,
            st.run ? el("div", {},
                el("pre", { class: "pu-out" }, st.run.output || "Starting…"),
                !st.run.running ? el("div", { class: "pu-row" },
                    el("span", { class: `pu-badge ${st.run.ok ? "ok" : "bad"}` }, st.run.ok ? "Finished: reload Cockpit to load the new version" : "The update failed; see the output above"),
                    el("span", { class: "pu-spacer" }),
                    st.run.ok ? el("button", { type: "button", class: "btn primary", onclick: () => window.top.location.reload() }, "Reload Cockpit") : null,
                    el("button", { type: "button", class: "btn", onclick: () => { st.run = null; draw() } }, "Close")) : null) : null,
        ].filter(Boolean));  // replaceChildren would show null as text
        const pre = box.querySelector(".pu-out");
        if (pre) pre.scrollTop = pre.scrollHeight;
    }

    function styles() {
        if (document.getElementById("plugin-update-css")) return;
        if (document.getElementById("cockpit-kit-css") || document.querySelector("link[href$='cockpit-kit.css']")) return;
        (document.head || document.documentElement).append(el("link", { id: "plugin-update-css", rel: "stylesheet", href: "cockpit-kit.css" }));
    }

    /* The element to place on the Overview. The same element is returned each time, so it keeps its state when the
       page redraws. */
    function start(options) {
        if (opts) return;
        opts = options;
        styles();
        spawn(["test", "-x", INSTALLER], false).then(() => { st.helper = true; draw() }, () => { st.helper = false; draw() });
        void check();
    }
    function panel(options) {
        start(options);
        if (!box) box = el("div", { class: "pu" });
        draw();
        return box;
    }
    /* The title bar's part, kept across redraws like the panel. */
    function badge(options) {
        start(options);
        if (!chip) chip = el("span", { class: "pu-badge-slot" });
        drawChip();
        return chip;
    }
    return { panel, badge, newer };
})();
