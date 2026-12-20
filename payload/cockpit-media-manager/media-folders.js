"use strict";

/* The one folder picker used by Encode, Rename, Audio Languages, Deduplication and Tree Size.
   Folders come from Settings: custom libraries, Emby's libraries when Settings follows them,
   and downloads folders. When following Emby, the list is brought up to date in the background
   (at most every five minutes) and every picker on the page is redrawn if it changed.

   const picker = MediaFolders.picker(element, {
       key: "encode",          // remembers the choice per page, in this browser
       downloads: true,        // offer downloads folders (unticked unless remembered)
       types: ["movies", "tvshows"],  // which libraries to offer
       single: false,          // true: choose one folder from a list (Tree Size)
       scope: true,            // offer "Limit to a folder" with a folder browser
       onChange: picker => {},
   });
   await picker.ready;
   picker.paths()    -> chosen folder paths, in list order
   picker.chosen()   -> [{ name, type: "movies" | "tvshows" | "downloads", path, source }]
   picker.scope()    -> the folder to limit to, or ""
   picker.setScope(path), picker.select(paths, { remember }), picker.remembers(), picker.disable(true | false)
*/
window.MediaFolders = (() => {
    const TOOL = ["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager"];
    const SYNC_KEY = "media-manager.emby-sync";
    const SYNC_EVERY = 5 * 60 * 1000;
    const LABELS = { movies: "Movies", tvshows: "TV shows", downloads: "Downloads" };
    const pickers = new Set();
    let state = null;
    let loading = null;
    let note = "";

    async function run(argv, payload, superuser = false) {
        const options = { err: "message" };
        if (superuser) options.superuser = "require";
        const process = cockpit.spawn([...TOOL, ...argv], options);
        if (payload !== undefined) process.input(`${JSON.stringify(payload)}\n`);
        const output = await process;
        const reply = JSON.parse(output.trim().split("\n").filter(Boolean).at(-1));
        if (reply?.error) throw new Error(reply.error);
        return reply && "result" in reply ? reply.result : reply;
    }

    function shape(described) {
        const config = described.config;
        const states = Object.fromEntries([...described.libraries, ...described.downloads].map(item => [item.path, item]));
        return {
            follow: Boolean(config.embyLibraries?.follow),
            error: described.error || "",
            folders: [
                ...config.libraries.map(item => ({ name: item.name, type: item.type, path: item.path,
                    source: item.source || "custom", available: Boolean(states[item.path]?.available) })),
                ...config.downloads.map(path => ({ name: path.split("/").filter(Boolean).pop() || path, type: "downloads",
                    path, source: "downloads", available: Boolean(states[path]?.available) })),
            ],
        };
    }

    function syncDue() {
        try { return Date.now() - Number(window.sessionStorage.getItem(SYNC_KEY) || 0) > SYNC_EVERY } catch { return true }
    }

    async function syncEmby() {
        try { window.sessionStorage.setItem(SYNC_KEY, String(Date.now())) } catch { /* storage unavailable */ }
        try {
            const { libraries } = await run(["rename-formats"], { action: "emby-libraries" });
            const result = await run(["site-config", "--emby-sync"], { libraries }, true);
            if (result.changed) {
                state = shape(result);
                note = "Libraries were updated from Emby.";
                for (const picker of pickers) picker.redraw();
            }
        } catch (error) {
            // Emby unreachable: keep the libraries as last saved.
            note = `Emby could not be checked, so its libraries are shown as last saved (${error.message}).`;
            for (const picker of pickers) picker.redraw();
        }
    }

    function load() {
        loading ??= run(["site-config", "--show"]).then(described => {
            state = shape(described);
            if (state.follow && syncDue()) void syncEmby();
            return state;
        });
        return loading;
    }

    const make = (tag, attrs = {}, ...children) => {
        const node = document.createElement(tag);
        for (const [key, value] of Object.entries(attrs)) {
            if (key === "class") node.className = value;
            else if (key === "text") node.textContent = value;
            else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
            else if (key in node) node[key] = value;
            else node.setAttribute(key, value);
        }
        node.append(...children.filter(child => child !== null && child !== undefined && child !== false));
        return node;
    };

    const inside = (path, folder) => path === folder || path.startsWith(`${folder.replace(/\/$/, "")}/`);

    function settingsLink() {
        return make("a", { href: "#", text: "Manage folders in Settings", onclick: event => {
            event.preventDefault();
            cockpit.jump("/cockpit-media-manager/settings");
        } });
    }

    /* ---------- folder browser for "Limit to a folder" ---------- */

    let dialog = null;
    function browser() {
        if (dialog) return dialog;
        const path = make("input", { class: "mf-browser-path", "aria-label": "Folder", spellcheck: false });
        const list = make("ul", { class: "mf-browser-list" });
        const status = make("p", { class: "mf-browser-status", role: "status" });
        const up = make("button", { type: "button", text: "Up" });
        const choose = make("button", { type: "button", class: "primary", text: "Choose this folder" });
        const cancel = make("button", { type: "button", text: "Cancel" });
        const element = make("dialog", { class: "mf-browser", "aria-label": "Choose a folder" },
            make("h2", { text: "Choose a folder" }),
            make("div", { class: "mf-browser-bar" }, up, path),
            list, status,
            make("div", { class: "actions" }, choose, cancel));
        document.body.append(element);
        let resolve = null;
        let roots = [];
        async function open(folder) {
            status.textContent = "Loading…";
            try {
                const listing = await run(["site-config", "--list", folder]);
                path.value = listing.path;
                up.disabled = !listing.parent || roots.some(root => listing.path === root);
                up.dataset.parent = listing.parent || "";
                list.replaceChildren(...listing.folders.map(name => make("li", {}, make("button", {
                    type: "button", class: "mm-folder", text: name,
                    onclick: () => void open(`${listing.path.replace(/\/$/, "")}/${name}`) }))));
                if (!listing.folders.length) list.append(make("li", { class: "sub", text: "No subfolders." }));
                status.textContent = listing.truncated ? "Showing the first 2,000 folders." : "";
            } catch (error) {
                status.textContent = error.message;
            }
        }
        up.addEventListener("click", () => { if (up.dataset.parent) void open(up.dataset.parent) });
        path.addEventListener("keydown", event => { if (event.key === "Enter") { event.preventDefault(); void open(path.value.trim()) } });
        choose.addEventListener("click", () => {
            const value = path.value.trim();
            if (!roots.some(root => inside(value, root))) {
                status.textContent = "Choose a folder inside one of the ticked folders.";
                return;
            }
            element.close("choose");
        });
        cancel.addEventListener("click", () => element.close(""));
        element.addEventListener("close", () => {
            resolve?.(element.returnValue === "choose" ? path.value.trim() : null);
            resolve = null;
        });
        dialog = {
            pick(start, allowed) {
                roots = allowed;
                element.returnValue = "";
                element.showModal();
                void open(start);
                return new Promise(done => { resolve = done });
            },
        };
        return dialog;
    }

    /* ---------- the picker ---------- */

    function picker(container, options = {}) {
        const settings = { key: "default", downloads: false, types: ["movies", "tvshows"], single: false, scope: false, ...options };
        const storage = `media-manager.folders.${settings.key}`;
        let remembered = null;
        try { remembered = JSON.parse(window.localStorage.getItem(storage) || "null") } catch { remembered = null }
        let chosen = new Set(remembered?.paths || []);
        let fresh = !remembered;
        let scope = "";
        let disabled = false;
        const root = make("div", { class: `mf-picker${settings.single ? " mf-single" : ""}` });
        container.replaceChildren(root);
        const scopeInput = make("input", { class: "mf-scope-input", placeholder: "Absolute path inside a ticked folder", spellcheck: false,
            oninput: () => { scope = scopeInput.value.trim(); remember(); settings.onChange?.(api) } });

        const offered = () => (state?.folders || []).filter(folder =>
            settings.types.includes(folder.type) || (settings.downloads && folder.type === "downloads"));

        function remember() {
            try { window.localStorage.setItem(storage, JSON.stringify({ paths: [...chosen] })) } catch { /* storage unavailable */ }
        }

        function defaults() {
            const usable = offered().filter(folder => folder.available);
            if (settings.single) return new Set(usable.slice(0, 1).map(folder => folder.path));
            return new Set(usable.filter(folder => folder.type !== "downloads").map(folder => folder.path));
        }

        function redraw(notify = true) {
        const changed = () => { if (notify) settings.onChange?.(api) };
        // Before the folders have loaded there is nothing to draw, and the remembered choice
        // must not be replaced by an empty one: the first draw after loading uses it.
        if (!state) return;
            const folders = offered();
            const known = new Set(folders.filter(folder => folder.available).map(folder => folder.path));
            const kept = new Set([...chosen].filter(path => known.has(path)));
            chosen = fresh || (!kept.size && chosen.size && !settings.single) ? defaults() : kept;
            if (settings.single && !chosen.size) chosen = defaults();
            if (settings.single && chosen.size > 1) chosen = new Set([...chosen].slice(0, 1));
            fresh = false;
            root.replaceChildren();
            if (state?.error) root.append(make("p", { class: "mm-banner bad", text: `Library settings could not be read: ${state.error}` }));
            if (!folders.length) {
                root.append(make("p", { class: "note" }, "No folders are set up yet. ", settingsLink(), "."));
                changed();
                return;
            }
            if (settings.single) {
                const select = make("select", { class: "mf-select", "aria-label": "Folder", disabled,
                    onchange: () => { chosen = new Set([select.value]); remember(); settings.onChange?.(api) } });
                for (const type of ["movies", "tvshows", "downloads"]) {
                    const group = folders.filter(folder => folder.type === type);
                    if (!group.length) continue;
                    select.append(make("optgroup", { label: LABELS[type] }, ...group.map(folder => make("option", {
                        value: folder.path, disabled: !folder.available,
                        text: `${folder.type === "downloads" ? folder.path : `${folder.name} · ${folder.path}`}${folder.available ? "" : " (not available)"}`,
                    }))));
                }
                select.value = [...chosen][0] || "";
                root.append(select);
            } else {
                for (const type of ["movies", "tvshows", "downloads"]) {
                    const group = folders.filter(folder => folder.type === type);
                    if (!group.length) continue;
                    const items = group.map(folder => {
                        const box = make("input", { type: "checkbox", checked: chosen.has(folder.path), disabled: disabled || !folder.available,
                            onchange: () => {
                                if (box.checked) chosen.add(folder.path); else chosen.delete(folder.path);
                                remember();
                                settings.onChange?.(api);
                            } });
                        return make("label", { class: "mf-item" }, box,
                            make("span", { class: "mf-name", text: folder.type === "downloads" ? "Downloads" : folder.name }),
                            make("span", { class: "mf-path", text: folder.path }),
                            folder.source === "emby" ? make("span", { class: "mm-badge", text: "Emby", title: "Followed from Emby's libraries" }) : null,
                            folder.available ? null : make("span", { class: "mm-badge warn", text: "Not available",
                                title: "Missing or empty, for example because its disk is not mounted." }));
                    });
                    root.append(make("div", { class: "mf-group", role: "group", "aria-label": LABELS[type] },
                        make("div", { class: "mf-group-head", text: LABELS[type] }), ...items));
                }
                const all = folders.filter(folder => folder.available);
                root.append(make("div", { class: "mf-tools" },
                    make("button", { type: "button", class: "mf-all", text: "Tick all", disabled, onclick: () => {
                        chosen = new Set(all.map(folder => folder.path)); remember(); redraw(); } }),
                    make("button", { type: "button", class: "mf-none", text: "Untick all", disabled, onclick: () => {
                        chosen = new Set(); remember(); redraw(); } })));
            }
            if (settings.scope) {
                scopeInput.value = scope;
                scopeInput.disabled = disabled;
                root.append(make("div", { class: "mf-scope" },
                    make("label", {}, "Limit to a folder (optional)", scopeInput),
                    make("button", { type: "button", text: "Browse…", disabled, onclick: async () => {
                        const roots = [...chosen];
                        if (!roots.length) return;
                        const picked = await browser().pick(scope || roots[0], roots);
                        if (picked) { scope = picked; scopeInput.value = picked; settings.onChange?.(api) }
                    } })));
            }
            root.append(make("p", { class: "mf-foot note" },
                state?.follow ? "Libraries follow Emby. " : "", note ? `${note} ` : "", settingsLink(), "."));
            changed();
        }

        const api = {
            ready: null,
            redraw,
            paths: () => offered().filter(folder => chosen.has(folder.path)).map(folder => folder.path),
            chosen: () => offered().filter(folder => chosen.has(folder.path))
                .map(({ name, type, path, source }) => ({ name, type, path, source })),
            folders: () => offered(),
            scope: () => scope,
            setScope(path) { scope = path || ""; scopeInput.value = scope; },
            // remember: true keeps the choice for next time; a deep link's one-visit choice doesn't.
            select(paths, { remember: keep = false } = {}) { chosen = new Set(paths); fresh = false; if (keep) remember(); redraw(); },
            remembers() { try { return window.localStorage.getItem(storage) !== null } catch { return true } },
            disable(value) { disabled = Boolean(value); redraw(false); },
        };
        pickers.add(api);
        root.append(make("p", { class: "note", text: "Loading folders…" }));
        api.ready = load().then(() => { redraw(); return api; }, error => {
            root.replaceChildren(make("p", { class: "mm-banner bad", text: `Could not read the library folders: ${error.message}` }));
            return api;
        });
        return api;
    }

    return { picker, load, inside };
})();
