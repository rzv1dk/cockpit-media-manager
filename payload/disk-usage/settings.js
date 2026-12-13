"use strict";

const SITE_CONFIG = "/usr/local/libexec/cockpit-disk-usage-queue/site_config.py";
const RENAME = "/usr/local/libexec/cockpit-disk-usage-queue/rename-formats.py";
const byId = id => document.getElementById(id);
let admin = null;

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

function setStatus(node, text, error = false) {
    node.textContent = text || "";
    node.classList.toggle("error", Boolean(error));
}

function lines(value) {
    return value.split("\n").map(line => line.trim()).filter(Boolean);
}

/* ---------- library folders ---------- */

function badge(ok, yes = "Yes", no = "Missing") {
    const span = document.createElement("span");
    span.className = `mm-badge ${ok ? "ok" : "warn"}`;
    span.textContent = ok ? yes : no;
    return span;
}

function showLibrary(described) {
    const config = described.config;
    byId("media-roots").value = config.mediaRoots.join("\n");
    byId("folder-movies").value = config.folders.movies;
    byId("folder-tvshows").value = config.folders.tvshows;
    byId("folder-downloads").value = config.folders.downloads;
    byId("path-map").value = config.pathMap.map(pair => `${pair.local} | ${pair.library}`).join("\n");
    byId("emby-dirs").value = config.embyInstallDirs.join("\n");
    const error = byId("library-error");
    error.hidden = !described.error;
    error.textContent = described.error
        ? `The saved configuration could not be read, so media changes are switched off: ${described.error} Save valid settings to fix it.`
        : "";
    const table = byId("root-status");
    const body = table.querySelector("tbody");
    body.replaceChildren();
    for (const root of described.roots) {
        const row = document.createElement("tr");
        const name = document.createElement("td");
        name.className = "mono";
        name.textContent = root.path;
        const cells = [name, badge(root.mounted, "Mounted", "Not a mount point"),
            badge(root.folders.movies, "Found"), badge(root.folders.tvshows, "Found"), badge(root.folders.downloads, "Found")];
        for (const cell of cells) {
            const td = cell.tagName === "TD" ? cell : document.createElement("td");
            if (td !== cell) td.append(cell);
            row.append(td);
        }
        body.append(row);
    }
    table.hidden = described.roots.length === 0;
}

function libraryDraft() {
    const pathMap = [];
    for (const [number, line] of lines(byId("path-map").value).entries()) {
        const parts = line.split("|").map(part => part.trim());
        if (parts.length !== 2 || !parts[0] || !parts[1])
            throw new Error(`Emby path mapping line ${number + 1}: use "local path | path in Emby".`);
        pathMap.push({ local: parts[0], library: parts[1] });
    }
    return {
        mediaRoots: lines(byId("media-roots").value),
        folders: {
            movies: byId("folder-movies").value.trim(),
            tvshows: byId("folder-tvshows").value.trim(),
            downloads: byId("folder-downloads").value.trim(),
        },
        pathMap,
        embyInstallDirs: lines(byId("emby-dirs").value),
    };
}

async function loadLibrary() {
    try {
        showLibrary(await helper(["/usr/bin/python3", "-I", SITE_CONFIG, "--show"]));
    } catch (error) {
        setStatus(byId("library-status"), `Could not read library settings: ${error.message}`, true);
    }
}

byId("library-form").addEventListener("submit", async event => {
    event.preventDefault();
    const status = byId("library-status");
    const button = byId("save-library");
    button.disabled = true;
    setStatus(status, "Saving…");
    try {
        const draft = libraryDraft();
        showLibrary(await helper(["/usr/bin/python3", "-I", SITE_CONFIG, "--write"], draft, { superuser: true }));
        setStatus(status, "Saved. Reload other Media Manager pages to use the new folders.");
    } catch (error) {
        setStatus(status, error.message, true);
    } finally {
        button.disabled = admin === false;
    }
});

/* ---------- connections ---------- */

const services = {
    emby: {
        run: payload => helper(["/usr/bin/python3", RENAME], payload),
        load: async () => {
            const saved = await services.emby.run({ action: "emby-settings" });
            return { server: saved.server, hasKey: saved.key };
        },
        test: (server, key) => services.emby.run({ action: "emby-test", server, key }).then(() => "Emby answered with this API key. No settings changed."),
        save: (server, key) => services.emby.run({ action: "emby-save", server, key }).then(saved => ({ server: saved.server, hasKey: true })),
    },
    qbittorrent: {
        run: payload => helper(["/usr/bin/timeout", "82s", "/usr/local/libexec/qbittorrent-cockpit", "--cockpit"], payload),
        load: async () => {
            const saved = await services.qbittorrent.run({ action: "connection" });
            return { server: saved.server, hasKey: saved.custom, custom: saved.custom };
        },
        test: (server, key) => services.qbittorrent.run({ action: "test-connection", server, key })
            .then(data => `Connected to qBittorrent ${data.version}. No settings changed.`),
        save: (server, key) => services.qbittorrent.run({ action: "save-connection", server, key })
            .then(saved => ({ server: saved.server, hasKey: saved.custom, custom: saved.custom })),
        restore: () => services.qbittorrent.run({ action: "restore-connection" })
            .then(saved => ({ server: saved.server, hasKey: false, custom: false })),
    },
    prowlarr: {
        run: payload => helper(["/usr/bin/timeout", "87s", "/usr/local/libexec/prowlarr-cockpit-reader"], payload),
        load: async () => {
            const saved = await services.prowlarr.run({ action: "settings" });
            return { server: saved.server || "", hasKey: Boolean(saved.server) };
        },
        test: (server, key) => services.prowlarr.run({ action: "test", server, key })
            .then(data => `Connected to Prowlarr ${data.version}. No settings changed.`),
        save: (server, key) => services.prowlarr.run({ action: "save", server, key })
            .then(saved => ({ server: saved.server, hasKey: true })),
    },
};

function showConnection(form, name, saved) {
    form.querySelector("input[type=url]").value = saved.server || "";
    const key = form.querySelector("input[type=password]");
    key.value = "";
    key.placeholder = saved.hasKey ? "Saved key · enter a new key to replace it" : "";
    const mode = form.querySelector("[data-role=mode]");
    if (mode) mode.textContent = saved.custom
        ? "Using a saved Web API connection from this server."
        : "Using the built-in connection over restricted SSH. Its API key stays on the qBittorrent host.";
    const restore = form.querySelector("[data-action=restore]");
    if (restore) restore.hidden = !saved.custom;
}

for (const form of document.querySelectorAll("form[data-service]")) {
    const name = form.dataset.service;
    const service = services[name];
    const status = form.querySelector(".mm-status");
    const controls = () => form.querySelectorAll("button, input");
    async function act(kind) {
        const server = form.querySelector("input[type=url]").value.trim();
        const key = form.querySelector("input[type=password]").value.trim();
        if (kind !== "restore" && /^http:\/\//i.test(server) && key
                && !window.confirm(`HTTP sends your ${form.closest("section").querySelector("h2").textContent} API key unencrypted. Continue?`)) return;
        for (const control of controls()) control.disabled = true;
        setStatus(status, kind === "test" ? "Testing connection…" : "Saving connection…");
        try {
            if (kind === "test") setStatus(status, await service.test(server, key));
            else {
                showConnection(form, name, kind === "restore" ? await service.restore() : await service.save(server, key));
                setStatus(status, "Connection saved.");
            }
        } catch (error) {
            setStatus(status, error.message, true);
        } finally {
            for (const control of controls()) control.disabled = false;
        }
    }
    form.addEventListener("submit", event => { event.preventDefault(); void act("save") });
    form.querySelector("[data-action=test]").addEventListener("click", () => void act("test"));
    form.querySelector("[data-action=restore]")?.addEventListener("click", () => void act("restore"));
    service.load().then(saved => showConnection(form, name, saved),
        error => setStatus(status, `Could not read the saved connection: ${error.message}`, true));
}

/* ---------- administrative access ---------- */

function applyAdmin() {
    byId("admin-banner").hidden = admin !== false;
    for (const control of byId("library-form").querySelectorAll("input, textarea, button"))
        control.disabled = admin === false;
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
