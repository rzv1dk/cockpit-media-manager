"use strict";

const SITE_CONFIG = "/usr/local/libexec/cockpit-disk-usage-queue/site_config.py";
const RENAME = "/usr/local/libexec/cockpit-disk-usage-queue/rename-formats.py";
const byId = id => document.getElementById(id);
let admin = null;
let saved = null;       // the configuration as last loaded or saved
let draft = null;       // the configuration being edited
let folderState = {};   // path -> {exists, available}

/* Runs a helper that reads one JSON request and prints JSON lines. Returns the final
   result, unwrapping {"result": …}; throws on {"error": …}. */
async function helper(argv, payload, { superuser = false } = {}) {
    const options = { err: "message" };
    if (superuser) options.superuser = "require";
    const process = cockpit.spawn(argv, options);
    if (payload !== undefined) process.input(`${JSON.stringify(payload)}\n`);
    let output;
    try {
        output = await process;
    } catch (error) {
        throw new Error(error.exit_status === 124 ? "The request timed out." : (error.message || "The helper did not run."));
    }
    const lines = output.trim().split("\n").filter(Boolean);
    let reply;
    try { reply = JSON.parse(lines.at(-1)) } catch { throw new Error("The helper returned an invalid response.") }
    if (reply?.error) throw new Error(reply.error);
    return reply && "result" in reply ? reply.result : reply;
}
/* A change record, with who made it (shown in Logs and in Updates > Logs). Never includes keys or passwords. */
async function recordChange(action, details = "") {
    try {
        // The helper works out who made the change on the server; this name is only its last resort.
        const user = await cockpit.user().then(u => u.name || "", () => "");
        const process = cockpit.spawn(["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "record"],
            { superuser: "require", err: "message", environ: user ? [`COCKPIT_MEDIA_MANAGER_USER=${user}`] : [] });
        process.input(JSON.stringify({ action, details }));
        await process;
    } catch (_) { /* a missing record never blocks the change */ }
}
const siteConfig = (args, payload, options) => helper(["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "site-config", ...args], payload, options);

function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
        if (key === "class") node.className = value;
        else if (key === "text") node.textContent = value;
        else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
        else if (key === "style") node.style.cssText = value;  // CSSOM, which Cockpit's security policy allows; a style attribute is blocked
        else if (key in node) node[key] = value;
        else node.setAttribute(key, value);
    }
    node.append(...children.filter(child => child !== null && child !== undefined && child !== false));
    return node;
}

/* state: true or "error" shows a red failure, "ok" a green success, anything else plain text. */
function setStatus(node, text, state = false) {
    node.textContent = text || "";
    node.classList.toggle("error", state === true || state === "error");
    node.classList.toggle("ok", state === "ok");
}

const lines = value => value.split("\n").map(line => line.trim()).filter(Boolean);

/* ---------- library folders ---------- */

/* A library as saved: custom ones have a name, type and path; Emby's also say which Emby library. */
const library = ({ name, type, path, source, emby }) => (source === "emby" ? { name, type, path, source, emby } : { name, type, path });

function normalise(config) {
    return config && {
        libraries: config.libraries.map(library),
        embyLibraries: { follow: Boolean(config.embyLibraries?.follow), types: { ...(config.embyLibraries?.types || {}) } },
        downloads: [...config.downloads],
        excluded: [...config.excluded],
        encodedFolder: config.encodedFolder || "",
        pathMap: config.pathMap.map(({ local, library }) => ({ local, library })),
        embyInstallDirs: [...config.embyInstallDirs],
    };
}

function statusBadge(path) {
    const state = folderState[path];
    if (!state) return el("span", { class: "mm-badge", text: "Not checked" });
    if (state.available) return el("span", { class: "mm-badge ok", text: "Available" });
    if (state.exists) return el("span", { class: "mm-badge warn", text: "Empty", title: "An empty folder is left alone, in case its disk is not mounted." });
    return el("span", { class: "mm-badge bad", text: "Not found" });
}

const REASONS = {
    "needs type": "Mixed content: choose a type",
    "not found": "Not found here: add an Emby path mapping in Advanced",
    "overlaps": "Overlaps",
    "unsupported": "Not a movie or TV library",
    "skipped": "Left out",
};

function renderLibraries() {
    const body = byId("library-rows");
    body.replaceChildren();
    const follow = draft.embyLibraries.follow;
    byId("emby-follow").checked = follow;
    byId("emby-refresh").hidden = !follow;
    if (!draft.libraries.length) {
        body.append(el("tr", {}, el("td", { colSpan: 5, class: "empty",
            text: follow ? "No libraries yet. Emby has no movie or TV folders found here; add a custom folder." : "No libraries yet. Use Emby's libraries, or add a custom folder." })));
    }
    draft.libraries.forEach((item, index) => {
        const fromEmby = item.source === "emby";
        const report = embyReport.find(row => row.path === item.path && row.id === item.emby);
        const typeChoice = fromEmby && report && report.embyType !== "movies" && report.embyType !== "tvshows";
        const type = el("select", { "aria-label": "Library type", "data-needs-admin": "",
            onchange: e => {
                if (fromEmby) { draft.embyLibraries.types[item.emby] = e.target.value; void mergeEmby() }
                else { item.type = e.target.value; dirty() }
            } },
            el("option", { value: "movies", text: "Movies" }), el("option", { value: "tvshows", text: "TV shows" }));
        type.value = item.type;
        const name = fromEmby
            ? el("div", { class: "mf-emby-name" }, item.name, el("span", { class: "mm-badge", text: "Emby", title: report ? `In Emby as ${report.emby}` : "From Emby" }))
            : el("input", { value: item.name, maxLength: 60, "aria-label": "Library name", "data-needs-admin": "",
                oninput: e => { item.name = e.target.value; dirty() } });
        body.append(el("tr", {},
            el("td", {}, name),
            el("td", {}, fromEmby && !typeChoice ? el("span", { text: item.type === "tvshows" ? "TV shows" : "Movies" }) : type),
            el("td", { class: "mono", text: item.path }),
            el("td", {}, statusBadge(item.path)),
            el("td", { class: "act" }, fromEmby
                ? el("button", { type: "button", text: "Leave out", "data-needs-admin": "", title: "Don't use this Emby library here",
                    onclick: () => { draft.embyLibraries.types[item.emby] = "skip"; void mergeEmby() } })
                : el("button", { type: "button", class: "danger", text: "Remove", "data-needs-admin": "",
                    onclick: () => { draft.libraries.splice(index, 1); renderAll(); dirty() } }))));
    });
    const unused = follow ? embyReport.filter(row => row.status !== "used") : [];
    byId("emby-unused").hidden = !unused.length;
    byId("emby-unused-rows").replaceChildren(...unused.map(row => {
        let action = null;
        if (row.status === "needs type") {
            action = el("select", { "aria-label": `Type for ${row.library}`, "data-needs-admin": "",
                onchange: e => { if (e.target.value) { draft.embyLibraries.types[row.id] = e.target.value; void mergeEmby() } } },
                el("option", { value: "", text: "Choose a type" }), el("option", { value: "movies", text: "Movies" }),
                el("option", { value: "tvshows", text: "TV shows" }), el("option", { value: "skip", text: "Leave out" }));
        } else if (row.status === "skipped") {
            action = el("button", { type: "button", text: "Use again", "data-needs-admin": "",
                onclick: () => { delete draft.embyLibraries.types[row.id]; void mergeEmby() } });
        }
        return el("tr", {},
            el("td", {}, el("div", { text: row.library }), el("div", { class: "sub mono", text: row.emby })),
            el("td", { class: "mono", text: row.path }),
            el("td", {}, el("span", { class: "mm-badge", text: row.status === "overlaps" ? `Overlaps ${row.overlaps}` : REASONS[row.status] || row.status })),
            el("td", { class: "act" }, action));
    }));
}

/* ---------- following Emby's libraries ---------- */

let embyCache = null;   // Emby's libraries as last read
let embyReport = [];    // what happened to each Emby folder in the last merge

/* Merges Emby's libraries into the draft (nothing is saved until Save). fetch reads Emby again. */
async function mergeEmby({ fetch = false } = {}) {
    const status = byId("emby-status");
    try {
        if (fetch || !embyCache) {
            setStatus(status, "Reading Emby's libraries…");
            embyCache = (await helper(["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "rename-formats"], { action: "emby-libraries" })).libraries;
        }
        const config = collect();
        if (!config.encodedFolder) delete config.encodedFolder;
        const merged = await siteConfig(["--emby-merge"], { config, libraries: embyCache });
        draft.libraries = merged.config.libraries.map(library);
        embyReport = merged.report;
        await checkFolders(draft.libraries.map(item => item.path));
        const used = embyReport.filter(row => row.status === "used").length;
        setStatus(status, `${used} Emby ${used === 1 ? "folder" : "folders"} in use${embyReport.length > used ? `, ${embyReport.length - used} not used (see below)` : ""}.`);
    } catch (error) {
        setStatus(status, error.message, true);
    }
    renderAll();
    dirty();
}

byId("emby-follow").addEventListener("change", async event => {
    draft.embyLibraries.follow = event.target.checked;
    if (event.target.checked) {
        await mergeEmby({ fetch: true });
    } else {
        // Emby's libraries stay as custom folders, so nothing disappears.
        draft.libraries = draft.libraries.map(({ name, type, path }) => ({ name, type, path }));
        embyReport = [];
        setStatus(byId("emby-status"), "Emby's libraries are kept as custom folders. Save to stop following Emby.");
        renderAll();
        dirty();
    }
});
byId("emby-refresh").addEventListener("click", () => void mergeEmby({ fetch: true }));

function renderFolderList(bodyId, list, emptyText) {
    const body = byId(bodyId);
    body.replaceChildren();
    if (!list.length) body.append(el("tr", {}, el("td", { colSpan: 3, class: "empty", text: emptyText })));
    list.forEach((folder, index) => {
        body.append(el("tr", {},
            el("td", { class: "mono", text: folder }),
            el("td", {}, statusBadge(folder)),
            el("td", { class: "act" }, el("button", { type: "button", class: "danger", text: "Remove", "data-needs-admin": "",
                onclick: () => { list.splice(index, 1); renderAll(); dirty() } }))));
    });
}
const renderDownloads = () => renderFolderList("download-rows", draft.downloads, "No downloads folders.");
const renderExcluded = () => renderFolderList("excluded-rows", draft.excluded, "No excluded folders.");

function renderAdvanced() {
    byId("encoded-folder").value = draft.encodedFolder;
    byId("path-map").value = draft.pathMap.map(pair => `${pair.local} | ${pair.library}`).join("\n");
    byId("emby-dirs").value = draft.embyInstallDirs.join("\n");
}

function renderAll() {
    renderLibraries();
    renderDownloads();
    renderExcluded();
    applyAdmin();
}

function parsePathMap(text) {
    return lines(text).map((line, number) => {
        const parts = line.split("|").map(part => part.trim());
        if (parts.length !== 2 || !parts[0] || !parts[1])
            throw new Error(`Emby path mapping line ${number + 1}: use "local path | path in Emby".`);
        return { local: parts[0], library: parts[1] };
    });
}

/* Reads the advanced fields into a configuration. With strict = false, a malformed
   path mapping is kept as typed so the unsaved-changes check still works. */
function collect(strict = true) {
    let pathMap;
    try { pathMap = parsePathMap(byId("path-map").value) } catch (error) { if (strict) throw error; pathMap = byId("path-map").value }
    return {
        libraries: draft.libraries.map(item => library({ ...item, name: item.name.trim() })),
        embyLibraries: { follow: draft.embyLibraries.follow, types: { ...draft.embyLibraries.types } },
        downloads: [...draft.downloads],
        excluded: [...draft.excluded],
        encodedFolder: byId("encoded-folder").value.trim(),
        pathMap,
        embyInstallDirs: lines(byId("emby-dirs").value),
    };
}

function dirty() {
    if (!saved) return;
    const changed = JSON.stringify(collect(false)) !== JSON.stringify(normalise(saved));
    setStatus(byId("library-status"), changed ? "Unsaved changes." : "");
}

async function checkFolders(paths) {
    const wanted = [...new Set(paths)].filter(path => !(path in folderState));
    if (!wanted.length) return;
    try {
        const exists = await siteConfig(["--exists"], wanted);
        for (const path of wanted) folderState[path] = { exists: Boolean(exists[path]), available: Boolean(exists[path]) };
    } catch {
        /* Status stays "Not checked". */
    }
}

function showConfig(described) {
    saved = described.config;
    draft = normalise(saved);
    folderState = {};
    for (const item of [...described.libraries, ...described.downloads, ...described.excluded])
        folderState[item.path] = { exists: item.exists, available: item.available };
    const error = byId("library-error");
    error.hidden = !described.error;
    error.textContent = described.error
        ? `The saved configuration could not be read, so media changes are switched off: ${described.error} Save valid settings to fix it.`
        : "";
    renderAdvanced();
    renderAll();
    dirty();
}

async function loadLibrary() {
    try {
        showConfig(await siteConfig(["--show"]));
        if (draft.embyLibraries.follow) void mergeEmby({ fetch: true });
    } catch (error) {
        setStatus(byId("library-status"), `Could not read library settings: ${error.message}`, true);
    }
}

byId("save-library").addEventListener("click", async () => {
    const status = byId("library-status");
    const button = byId("save-library");
    button.disabled = true;
    setStatus(status, "Saving…");
    try {
        const config = collect();
        if (!config.encodedFolder) delete config.encodedFolder;
        showConfig(await siteConfig(["--write"], config, { superuser: true }));
        void recordChange("saved library settings", JSON.stringify(config, null, 2));
        setStatus(status, "Saved. Reload other Media Manager pages to use the new folders.");
    } catch (error) {
        setStatus(status, error.message, true);
    } finally {
        button.disabled = admin === false;
    }
});

byId("revert-library").addEventListener("click", () => {
    if (!saved) return;
    draft = normalise(saved);
    renderAdvanced();
    renderAll();
    dirty();
});

for (const id of ["encoded-folder", "path-map", "emby-dirs"]) byId(id).addEventListener("input", dirty);

/* ---------- folder browser ---------- */

let browserResolve = null;

async function browse(path) {
    const status = byId("browser-status");
    setStatus(status, "Loading…");
    try {
        const listing = await siteConfig(["--list", path]);
        byId("browser-path").value = listing.path;
        byId("browser-up").disabled = !listing.parent;
        byId("browser-up").dataset.parent = listing.parent || "";
        const list = byId("browser-list");
        list.replaceChildren(...listing.folders.map(name => el("li", {},
            el("button", { type: "button", class: "mm-folder", text: name,
                onclick: () => void browse(`${listing.path.replace(/\/$/, "")}/${name}`) }))));
        if (!listing.folders.length) list.append(el("li", { class: "sub", text: "No subfolders." }));
        setStatus(status, listing.truncated ? "Showing the first 2,000 folders." : "");
    } catch (error) {
        setStatus(status, error.message, true);
    }
}

function chooseFolder(start, heading) {
    byId("browser-heading").textContent = heading;
    const dialog = byId("browser");
    dialog.returnValue = "";
    dialog.showModal();
    void browse(start || "/");
    return new Promise(resolve => { browserResolve = resolve });
}

byId("browser").addEventListener("close", () => {
    const dialog = byId("browser");
    const value = dialog.returnValue === "choose" ? byId("browser-path").value.trim() : null;
    browserResolve?.(value);
    browserResolve = null;
});
byId("browser-up").addEventListener("click", event => {
    if (event.currentTarget.dataset.parent) void browse(event.currentTarget.dataset.parent);
});
byId("browser-go").addEventListener("click", () => void browse(byId("browser-path").value.trim()));
byId("browser-path").addEventListener("keydown", event => {
    if (event.key === "Enter") { event.preventDefault(); void browse(byId("browser-path").value.trim()) }
});

const lastParent = () => {
    const last = draft.libraries.at(-1)?.path || draft.downloads.at(-1);
    return last ? last.replace(/\/[^/]+\/?$/, "") || "/" : "/";
};

function overlaps(path) {
    const all = [...draft.libraries.map(lib => lib.path), ...draft.downloads];
    const inside = (a, b) => a === b || a.startsWith(`${b.replace(/\/$/, "")}/`);
    return all.find(other => inside(path, other) || inside(other, path));
}

function uniqueName(base) {
    const taken = new Set(draft.libraries.map(lib => lib.name.toLowerCase()));
    let name = base.slice(0, 60), n = 2;
    while (taken.has(name.toLowerCase())) name = `${base.slice(0, 55)} ${n++}`;
    return name;
}

async function addFolder(kind) {
    const headings = { library: "Add a library folder", downloads: "Add a downloads folder", excluded: "Exclude a folder" };
    const path = await chooseFolder(lastParent(), headings[kind]);
    if (!path) return;
    if (kind === "excluded") {
        if (path === "/" || draft.excluded.includes(path)) {
            setStatus(byId("library-status"), path === "/" ? "/ cannot be excluded." : `${path} is already excluded.`, true);
            return;
        }
        draft.excluded.push(path);
        await checkFolders([path]);
        renderAll();
        dirty();
        return;
    }
    const clash = overlaps(path);
    if (clash) { setStatus(byId("library-status"), `${path} overlaps ${clash}. Each folder must be separate.`, true); return }
    if (kind === "library") {
        const base = path.split("/").filter(Boolean).pop() || path;
        const type = /\b(tv|shows?|series|tvshows)\b/i.test(base.replace(/[_-]/g, " ")) ? "tvshows" : "movies";
        draft.libraries.push({ name: uniqueName(base.charAt(0).toUpperCase() + base.slice(1)), type, path });
    } else {
        draft.downloads.push(path);
    }
    await checkFolders([path]);
    renderAll();
    dirty();
}

byId("add-library").addEventListener("click", () => void addFolder("library"));
byId("add-download").addEventListener("click", () => void addFolder("downloads"));
byId("add-excluded").addEventListener("click", () => void addFolder("excluded"));
byId("browse-encoded").addEventListener("click", async () => {
    const path = await chooseFolder(byId("encoded-folder").value.trim() || lastParent(), "Folder for re-encoded copies");
    if (path) { byId("encoded-folder").value = path; dirty() }
});

/* ---------- connections ---------- */

const services = {
    emby: {
        run: payload => helper(["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "rename-formats"], payload),
        load: async () => {
            const result = await services.emby.run({ action: "emby-settings" });
            return { server: result.server, hasKey: result.key };
        },
        test: (server, key) => services.emby.run({ action: "emby-test", server, key })
            .then(data => `Connected to Emby ${data.version}${data.name ? ` (${data.name})` : ""}`),
        save: (server, key) => services.emby.run({ action: "emby-save", server, key }).then(result => ({
            server: result.server, hasKey: true,
            message: `Connected to Emby ${result.version}${result.name ? ` (${result.name})` : ""}` })),
    },
    qbittorrent: {
        run: payload => helper(["/usr/bin/timeout", "82s", "/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "qbittorrent", "--cockpit"], payload),
        load: async () => {
            const result = await services.qbittorrent.run({ action: "connection" });
            return { server: result.server, hasKey: result.configured, auth: result.auth || "key", username: result.username || "" };
        },
        // An API key (qBittorrent 5.2 or newer), or the Web UI username and password for older ones.
        secret: form => {
            const value = name => form.querySelector(`[data-secret=${name}]`).value;
            const auth = value("auth");
            return auth === "password"
                ? { auth, username: value("username").trim(), password: value("password") }
                : { auth, key: value("key").trim() };
        },
        sends: secret => Boolean(secret.key || secret.password),
        secretName: secret => secret.auth === "password" ? "password" : "API key",
        saved: connection => ({ auth: connection.auth, username: connection.username }),
        show: (form, connection) => {
            form.querySelector("[data-secret=auth]").value = connection.auth || "key";
            form.querySelector("[data-secret=username]").value = connection.username || "";
            showAuth(form);
        },
        test: (server, secret) => services.qbittorrent.run({ action: "test-connection", server, ...secret })
            .then(data => `Connected to qBittorrent ${data.version}`),
        save: (server, secret) => services.qbittorrent.run({ action: "save-connection", server, ...secret })
            .then(result => ({ server: result.server, hasKey: result.configured, auth: result.auth, username: result.username })),
    },
    prowlarr: {
        run: payload => helper(["/usr/bin/timeout", "87s", "/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "prowlarr"], payload),
        load: async () => {
            const result = await services.prowlarr.run({ action: "settings" });
            return { server: result.server || "", hasKey: Boolean(result.server) };
        },
        test: (server, key) => services.prowlarr.run({ action: "test", server, key })
            .then(data => `Connected to Prowlarr ${data.version}`),
        save: (server, key) => services.prowlarr.run({ action: "save", server, key })
            .then(result => ({ server: result.server, hasKey: true })),
    },
};

/* Shows the fields for the chosen sign-in (elements marked data-auth) and hides the others. */
function showAuth(form) {
    const auth = form.querySelector("[data-secret=auth]")?.value;
    for (const field of form.querySelectorAll("[data-auth]")) field.hidden = field.dataset.auth !== auth;
}

function showConnection(form, connection) {
    form.querySelector("input[type=url]").value = connection.server || "";
    services[form.dataset.service].show?.(form, connection);
    for (const secret of form.querySelectorAll("input[type=password]")) {
        secret.value = "";
        // A saved key or password is never shown again; the placeholder says one is kept.
        const kept = connection.hasKey && (!secret.dataset.auth || secret.dataset.auth === (connection.auth || "key"));
        secret.placeholder = kept ? `Saved · enter a new ${secret.dataset.secret === "password" ? "password" : "key"} to replace it` : "";
    }
}

for (const form of document.querySelectorAll("form[data-service]")) {
    const service = services[form.dataset.service];
    const label = form.closest("section").querySelector("h2").textContent;
    const status = form.querySelector(".mm-status");
    form.querySelector("[data-secret=auth]")?.addEventListener("change", () => showAuth(form));
    async function act(kind) {
        const server = form.querySelector("input[type=url]").value.trim();
        const secret = service.secret ? service.secret(form) : form.querySelector("input[type=password]").value.trim();
        const sends = service.sends ? service.sends(secret) : Boolean(secret);
        const what = service.secretName ? service.secretName(secret) : "API key";
        if (/^http:\/\//i.test(server) && sends
                && !await Kit.confirm({ title: `Send the ${what} unencrypted?`, message: `HTTP sends your ${label} ${what} unencrypted. Use HTTPS unless this is a private network.`, confirmLabel: "Continue", danger: true })) return;
        for (const control of form.querySelectorAll("button, input, select")) control.disabled = true;
        setStatus(status, kind === "test" ? "Testing…" : "Saving…");
        try {
            if (kind === "test") setStatus(status, `${await service.test(server, secret)}. Nothing was saved.`, "ok");
            else {
                // Each helper tests the connection before saving it, so a save means it works.
                const saved = await service.save(server, secret);
                void recordChange(`saved the ${label} connection`, `Server: ${server}`);
                showConnection(form, saved);
                setStatus(status, saved.message ? `Saved. ${saved.message}.` : "Saved and connected.", "ok");
            }
        } catch (error) {
            setStatus(status, error.message, "error");
        } finally {
            for (const control of form.querySelectorAll("button, input, select")) control.disabled = false;
        }
    }
    form.addEventListener("submit", event => { event.preventDefault(); void act("save") });
    form.querySelector("[data-action=test]").addEventListener("click", () => void act("test"));
    // Check a saved connection when the page opens, so it shows green or red straight away.
    service.load().then(async connection => {
        showConnection(form, connection);
        if (!connection.server || !connection.hasKey) return;
        setStatus(status, "Checking the saved connection…");
        try {
            setStatus(status, `${await service.test(connection.server, service.saved ? service.saved(connection) : "")}.`, "ok");
        } catch (error) {
            setStatus(status, `Not working: ${error.message}`, "error");
        }
    }, error => setStatus(status, `Could not read the saved connection: ${error.message}`, "error"));
}

/* ---------- administrative access ---------- */

function applyAdmin() {
    byId("admin-banner").hidden = admin !== false;
    for (const control of document.querySelectorAll("[data-needs-admin]")) control.disabled = admin === false;
}

try {
    const proxy = cockpit.dbus(null, { bus: "internal" }).proxy("cockpit.Superuser", "/superuser");
    const update = () => {
        admin = proxy.Current === "init" ? null : proxy.Current !== "none";
        applyAdmin();
    };
    proxy.wait(update);
    proxy.addEventListener("changed", update);
} catch (error) {
    console.warn("superuser state unavailable", error);
}

void loadLibrary();

/* About: the installed version, and links that open other plugins' pages. */
for (const link of document.querySelectorAll("#alerts-panel [data-jump], #about-panel [data-jump]"))
    link.addEventListener("click", event => { event.preventDefault(); cockpit.jump(link.dataset.jump) });
siteConfig(["--version"]).then(r => { document.getElementById("about-version").textContent = r?.version || "unknown" },
    () => { document.getElementById("about-version").textContent = "unknown" });

/* Export and import the library settings: the same control as every other plugin. Import adds libraries and folders
   that aren't here; libraries with the same name, and the single settings (encoded folder, path mapping, Emby folders),
   change only when replace is chosen or they are empty here. The folders must exist on this server. */
if (typeof Kit !== "undefined" && Kit.settingsTransfer) {
    byId("settings-transfer").append(Kit.settingsTransfer({
        name: "Media Manager", plugin: "media-manager", filename: "media-manager-settings.json", buttonClass: "",
        describe: d => `${d.library?.libraries?.length ?? 0} libraries`,
        exportData: async () => {
            const current = normalise((await siteConfig(["--show"])).config || saved);
            const version = byId("about-version").textContent;
            return { plugin: "media-manager", version: /^\d+\.\d+\.\d+$/.test(version) ? version : "", exported: new Date().toISOString(), library: current };
        },
        importData: async (data, replace) => {
            const incoming = data.library;
            if (!incoming || !Array.isArray(incoming.libraries)) throw new Error("This isn't a Media Manager export.");
            const current = normalise((await siteConfig(["--show"])).config || saved);
            const result = { created: [], updated: [], skipped: [], failed: [] };
            const libraries = [...current.libraries];
            for (const lib of incoming.libraries) {
                const at = libraries.findIndex(l => l.name === lib.name);
                if (at < 0) { libraries.push(library(lib)); result.created.push(lib.name) }
                else if (replace) { libraries[at] = library(lib); result.updated.push(lib.name) }
                else result.skipped.push(lib.name);
            }
            const union = (a, b) => [...new Set([...(a || []), ...(b || [])])];
            const pick = (here, there) => replace || !(Array.isArray(here) ? here.length : here) ? there ?? here : here;
            const config = {
                libraries, downloads: union(current.downloads, incoming.downloads), excluded: union(current.excluded, incoming.excluded),
                encodedFolder: pick(current.encodedFolder, incoming.encodedFolder) || undefined,
                pathMap: pick(current.pathMap, incoming.pathMap) || [], embyInstallDirs: pick(current.embyInstallDirs, incoming.embyInstallDirs) || [],
                embyLibraries: replace && incoming.embyLibraries ? incoming.embyLibraries : current.embyLibraries,
            };
            if (!config.encodedFolder) delete config.encodedFolder;
            showConfig(await siteConfig(["--write"], config, { superuser: true }));
            void recordChange("imported library settings", JSON.stringify(result, null, 2));
            return result;
        },
    }));
}
