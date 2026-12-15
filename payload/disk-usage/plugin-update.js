"use strict";
/* Plugin version and one-click update, the same in every plugin of this collection.
   PluginUpdate.panel({ name, repo, installer, version, versionFile }) returns one element that keeps itself up to
   date: the installed version, the newest on GitHub (the latest release, or the main branch when that is newer),
   Check again, and Update now, which runs the collection's installer (installed by Updates) for this plugin only.
   The GitHub check is kept for an hour, so opening the page often doesn't run into GitHub's rate limit. */
const PluginUpdate = (() => {
    const INSTALLER = "/usr/local/sbin/cockpit-plugins-update";
    const CACHE_FOR = 60 * 60 * 1000;
    let box = null, opts = null;
    const st = { latest: null, checking: false, error: "", run: null, helper: null, user: null };

    function el(tag, attrs, ...children) {
        const e = document.createElement(tag);
        for (const [k, v] of Object.entries(attrs || {})) {
            if (v === null || v === undefined || v === false) continue;
            if (k === "class") e.className = v;
            else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
            else if (k === "disabled") e.disabled = !!v;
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
        if (!st.user) st.user = (await cockpit.user()).name;
        st.run = { output: "", running: true, ok: null };
        draw();
        const process = cockpit.spawn([INSTALLER, "--user", st.user, "--only", opts.installer],
            { superuser: "require", err: "out", environ: ["LC_ALL=C.UTF-8"] });
        process.stream(chunk => { st.run.output += chunk; draw() });
        try { await process; st.run.ok = true } catch (e) { st.run.ok = false; st.run.output += `\n${(e && e.message) || e}` }
        st.run.running = false;
        try { sessionStorage.removeItem(`plugin-update:${opts.repo}`) } catch (_) { /* fine */ }
        draw();
    }

    function draw() {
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
                available && canUpdate ? el("button", { type: "button", class: "btn primary", disabled: st.run?.running, onclick: () => {
                    const message = `Update ${opts.name} to v${latest.version}? Its settings and data are kept. Reload Cockpit afterwards to load the new version.`;
                    const asked = typeof Kit !== "undefined" ? Kit.confirm({ title: `Update ${opts.name}`, message, confirmLabel: "Update" })
                        : Promise.resolve(window.confirm(message));
                    void asked.then(yes => { if (yes) void update() });
                } }, st.run?.running ? "Updating…" : "Update now") : null),
            st.helper === false ? el("p", { class: "pu-sub" }, "One-click updates need the collection's installer, which Updates installs. Install Updates (rzv1dk/cockpit-settings), or update from the command line.") : null,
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
        document.head.append(el("style", { id: "plugin-update-css" }, `
.pu-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.pu-facts { display: flex; gap: 32px; flex-wrap: wrap; }
.pu-spacer { flex: 1; }
.pu-sub { color: var(--muted, #6b7785); font-size: 12px; }
.pu-v { font-weight: 600; margin-top: 2px; }
.pu-badge { display: inline-block; margin-top: 2px; padding: 2px 8px; border-radius: 999px; font-size: 12px; font-weight: 600;
    background: var(--panel-2, rgba(127,127,127,.12)); color: var(--muted, #6b7785); }
.pu-badge.ok { background: var(--ok-soft, rgba(46,160,67,.15)); color: var(--ok, #2ea043); }
.pu-badge.info { background: var(--accent-soft, rgba(47,125,225,.15)); color: var(--accent-hi, var(--accent, #2f7de1)); }
.pu-badge.warn { background: var(--warn-soft, rgba(210,153,34,.15)); color: var(--warn, #b7791f); }
.pu-badge.bad { background: var(--bad-soft, rgba(218,54,51,.15)); color: var(--bad, #da3633); }
.pu-out { max-height: 260px; overflow: auto; margin: 12px 0 8px; padding: 10px 12px; border-radius: 6px; font-size: 12px; white-space: pre-wrap;
    background: var(--panel-2, rgba(127,127,127,.08)); border: 1px solid var(--line, rgba(127,127,127,.25)); }`));
    }

    /* The element to place on the Overview. The same element is returned each time, so it keeps its state when the
       page redraws. */
    function panel(options) {
        if (!box) {
            opts = options;
            styles();
            box = el("div", { class: "pu" });
            spawn(["test", "-x", INSTALLER], false).then(() => { st.helper = true; draw() }, () => { st.helper = false; draw() });
            void check();
        }
        draw();
        return box;
    }
    return { panel, newer };
})();
