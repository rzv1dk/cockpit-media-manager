"use strict";

/* Tree Size: a sunburst of folder sizes with a size-ranked list beside it.
   Measuring is done by tree_size.py as the signed-in user; this page never changes files. */

const TREE_SIZE = "/usr/local/libexec/cockpit-disk-usage-queue/tree_size.py";
const DEPTH = 4; // rings drawn around the centre
const R = 200, R0 = 62;
const SVG = "http://www.w3.org/2000/svg";
const $ = id => document.getElementById(id);

let roots = [];
let process = null;
let base = null; // the configured folder being browsed
let current = null; // { node, filesystem, added } shown now
const caches = new Map(); // Added choice -> Map(path -> { tree, filesystem })
const ADDED_KEY = "media-manager.tree-size.added";
const ADDED_TEXT = { 7: "in the last 7 days", 30: "in the last 30 days", 90: "in the last 90 days", 365: "in the last year" };

/* The Added choice: null for everything, else a number of days. */
function addedChoice() {
    const value = Number($("ts-added").value);
    return ADDED_TEXT[value] ? value : null;
}

function cacheFor(added) {
    if (!caches.has(added)) caches.set(added, new Map());
    return caches.get(added);
}

function plural(count, word) {
    return `${count.toLocaleString()} ${word}${count === 1 ? "" : "s"}`;
}

function size(bytes) {
    const units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
    let value = bytes, unit = 0;
    while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit += 1 }
    return `${value.toFixed(unit && value < 10 ? 1 : 0)} ${units[unit]}`;
}

function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
        if (key === "class") node.className = value;
        else if (key === "text") node.textContent = value;
        else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
        else if (key === "style") node.style.cssText = value;  // CSSOM, which Cockpit's security policy allows; a style attribute is blocked
        else node.setAttribute(key, value);
    }
    node.append(...children.filter(child => child !== null && child !== undefined));
    return node;
}

function svg(tag, attrs = {}, text) {
    const node = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    if (text !== undefined) node.textContent = text;
    return node;
}

function setStatus(text, error = false) {
    $("ts-status").textContent = text || "";
    $("ts-status").classList.toggle("error", error);
}

function controls() {
    const busy = Boolean(process);
    $("ts-scan").disabled = busy || !$("ts-root").value;
    $("ts-root").disabled = busy;
    $("ts-added").disabled = busy;
    $("ts-cancel").disabled = !busy;
    $("ts-refresh").disabled = busy || !current;
}

function helper(request, onProgress) {
    process = cockpit.spawn(["/usr/bin/python3", "-I", "/usr/local/libexec/cockpit-media-manager", "tree-size"], { err: "message" });
    controls();
    let pending = "", reply = null;
    process.stream(chunk => {
        pending += chunk;
        const lines = pending.split("\n");
        pending = lines.pop();
        for (const line of lines) {
            if (!line.trim()) continue;
            try {
                const data = JSON.parse(line);
                if (data.progress) onProgress?.(data.progress);
                else reply = data;
            } catch {
                reply = { error: "The Tree Size helper returned an invalid response." };
            }
        }
    });
    process.input(`${JSON.stringify(request)}\n`);
    return process.then(() => {
        if (pending.trim()) {
            try { reply = JSON.parse(pending) } catch { reply = { error: "The Tree Size helper returned an invalid response." } }
        }
        if (!reply || reply.error) throw new Error(reply?.error || "No response from the Tree Size helper.");
        return reply.result;
    }).finally(() => { process = null; controls() });
}

async function loadRoots() {
    const select = $("ts-root");
    try {
        roots = (await helper({ action: "roots" })).roots;
        select.replaceChildren();
        if (!roots.length) {
            select.append(el("option", { value: "", text: "No folders configured" }));
            setStatus("Add library or downloads folders under Settings first.");
            return;
        }
        for (const root of roots) {
            const label = root.kind === "downloads" ? "Downloads" : root.name;
            const option = el("option", { value: root.path, text: `${label} · ${root.path}${root.available ? "" : " (unavailable)"}` });
            if (!root.available) option.disabled = true;
            select.append(option);
        }
        const first = roots.find(root => root.available);
        select.value = first ? first.path : "";
        if (!first) setStatus("None of the configured folders is available.", true);
    } catch (error) {
        select.replaceChildren(el("option", { value: "", text: "Unavailable" }));
        setStatus(`Could not read the configured folders: ${error.message}`, true);
    } finally {
        controls();
    }
}

/* Folder lookups in what has already been measured, so moving around a measured
   folder needs no new scan while enough levels are loaded. */
function findNode(node, path) {
    if (node.path === path) return node;
    if (!node.children || !path.startsWith(node.path === "/" ? "/" : `${node.path}/`)) return null;
    for (const child of node.children) {
        if (child.type !== "folder") continue;
        const found = findNode(child, path);
        if (found) return found;
    }
    return null;
}

function loadedDepth(node, levels) {
    if (levels === 0 || node.type !== "folder") return true;
    if (node.more) return false;
    return (node.children || []).every(child => loadedDepth(child, levels - 1));
}

function fromCache(path, added) {
    for (const entry of cacheFor(added).values()) {
        const node = findNode(entry.tree, path);
        if (node && loadedDepth(node, DEPTH)) return { node, filesystem: entry.filesystem, added };
    }
    return null;
}

async function open(path, { fresh = false } = {}) {
    const added = addedChoice();
    if (fresh) {
        for (const cache of caches.values()) {
            for (const key of [...cache.keys()]) if (key === path || key.startsWith(`${path}/`)) cache.delete(key);
        }
    } else {
        const hit = fromCache(path, added);
        if (hit) { show(hit); return }
    }
    setStatus("Measuring…");
    const started = Date.now();
    try {
        const request = { action: "scan", path, depth: DEPTH };
        if (added) request.added = added;
        const result = await helper(request, progress =>
            setStatus(`Measuring… ${progress.files.toLocaleString()} files in ${progress.folders.toLocaleString()} folders`));
        cacheFor(added).set(path, { tree: result.tree, filesystem: result.filesystem });
        const seconds = ((Date.now() - started) / 1000).toFixed(1);
        setStatus(added
            ? `Found ${plural(result.tree.files, "file")} added ${ADDED_TEXT[added]} in ${seconds} s.`
            : `Measured ${result.tree.files.toLocaleString()} files in ${seconds} s.`);
        show({ node: result.tree, filesystem: result.filesystem, added });
    } catch (error) {
        setStatus(error.problem === "cancelled" ? "Cancelled." : error.message, error.problem !== "cancelled");
    }
}

function parentOf(path) {
    if (!base || path === base) return null;
    const parent = path.slice(0, path.lastIndexOf("/")) || "/";
    return parent.length >= base.length ? parent : null;
}

/* Colours: each top-level entry gets its own hue; deeper rings get lighter. */
function colour(hue, depth, kind) {
    if (kind === "other") return "hsl(215 10% 68%)";
    const light = Math.min(48 + depth * 8, 80);
    return `hsl(${hue} ${kind === "file" ? 42 : 68}% ${light}%)`;
}

function arcPath(r0, r1, a0, a1) {
    if (a1 - a0 >= Math.PI * 2 - 1e-6) a1 = a0 + Math.PI * 2 - 1e-4;
    const large = a1 - a0 > Math.PI ? 1 : 0;
    const p = (r, a) => `${(r * Math.sin(a)).toFixed(2)} ${(-r * Math.cos(a)).toFixed(2)}`;
    return `M${p(r1, a0)}A${r1} ${r1} 0 ${large} 1 ${p(r1, a1)}L${p(r0, a1)}A${r0} ${r0} 0 ${large} 0 ${p(r0, a0)}Z`;
}

function label(item) {
    if (item.type === "other") return item.name;
    return item.error ? `${item.name} (${item.error})` : item.name;
}

function hover(item) {
    const chart = $("ts-chart");
    chart.classList.toggle("hovering", Boolean(item));
    for (const node of chart.querySelectorAll("path")) node.classList.toggle("hot", Boolean(item) && node.__item === item);
    for (const row of $("ts-rows").children) row.classList.toggle("hot", Boolean(item) && row.__item === item);
    const total = current.node.size;
    $("ts-big").textContent = size(item ? item.size : total);
    $("ts-name").textContent = shorten(item ? label(item) : current.node.name, 24);
    $("ts-hover").textContent = item
        ? `${item.path || label(item)} · ${size(item.size)} · ${total ? (item.size / total * 100).toFixed(1) : 0}%`
        : "";
}

function shorten(text, max) {
    return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

function drawChart() {
    const chart = $("ts-chart");
    chart.replaceChildren();
    const root = current.node;
    const levels = (node, depth) => depth > DEPTH || !node.children?.length ? depth - 1
        : Math.max(...node.children.map(child => child.type === "folder" ? levels(child, depth + 1) : depth));
    const ring = (R - R0) / Math.max(2.5, levels(root, 1));
    const minAngle = 0.004;
    const layer = (node, a0, a1, depth, hue) => {
        if (!node.children || depth > DEPTH || !node.size) return;
        let angle = a0;
        node.children.forEach((child, index) => {
            const span = (a1 - a0) * (child.size / node.size);
            const childHue = depth === 1 ? (210 + index * 137.508) % 360 : hue;
            if (span >= minAngle) {
                const path = svg("path", {
                    d: arcPath(R0 + (depth - 1) * ring, R0 + depth * ring, angle, angle + span),
                    fill: colour(childHue, depth, child.type),
                    class: [child.type, child.error ? "error" : ""].join(" ").trim(),
                });
                path.__item = child;
                path.append(svg("title", {}, `${label(child)}\n${size(child.size)}`));
                path.addEventListener("mouseenter", () => hover(child));
                path.addEventListener("mouseleave", () => hover(null));
                if (child.type === "folder" && !child.error) path.addEventListener("click", () => open(child.path));
                chart.append(path);
                if (child.type === "folder") layer(child, angle, angle + span, depth + 1, childHue);
            }
            child.__colour = colour(childHue, depth, child.type);
            angle += span;
        });
    };
    layer(root, 0, Math.PI * 2, 1, 210);
    if (!root.size) chart.append(svg("circle", { r: R, fill: "none", stroke: "var(--storage-line)" }));
    const up = parentOf(root.path);
    const centre = svg("circle", { r: R0 - 4, class: up ? "centre" : "centre top" });
    centre.append(svg("title", {}, up ? "Up one level" : root.path));
    if (up) centre.addEventListener("click", () => open(up));
    chart.append(centre,
        svg("text", { id: "ts-big", class: "big", y: up ? -2 : 4 }, size(root.size)),
        svg("text", { id: "ts-name", class: "small", y: up ? 16 : 22 }, shorten(root.name, 24)));
    if (up) chart.append(svg("text", { class: "small", y: 32 }, "↑ up"));
}

/* Open Deduplication or Encode with a folder filled in (Cockpit passes ?folder= on). */
function openWith(page, path) {
    cockpit.jump(`/cockpit-media-manager/${page}#/?folder=${encodeURIComponent(path)}`);
}

function folderActions(path) {
    const stop = handler => event => { event.stopPropagation(); handler() };
    const iconButton = (icon, label, page) => {
        const button = el("button", { type: "button", class: "ts-mini", title: label, "aria-label": label,
            onclick: stop(() => openWith(page, path)) });
        button.append(mediaIcon(icon));
        return button;
    };
    return el("div", { class: "ts-row-actions" },
        iconButton("copy", `Find duplicates in ${path}`, "deduplication"),
        iconButton("film", `Re-encode videos in ${path}`, "encode"));
}

function drawList() {
    const rows = $("ts-rows");
    rows.replaceChildren();
    const node = current.node;
    const items = node.children || [];
    if (!items.length) {
        const empty = current.added ? `Nothing was added here ${ADDED_TEXT[current.added]}.` : "This folder is empty.";
        rows.append(el("tr", {}, el("td", { colspan: "4", class: "sub", text: node.error ? `This folder can't be read (${node.error}).` : empty })));
        return;
    }
    for (const item of items) {
        const share = node.size ? item.size / node.size * 100 : 0;
        const clickable = item.type === "folder" && !item.error;
        const row = el("tr", { class: clickable ? "folder" : "" },
            el("td", {}, el("div", { class: "ts-nm" },
                el("i", { class: "ts-dot", style: `background:${item.__colour}` }),
                el("span", { text: item.type === "folder" ? `${item.name}/` : item.name }),
                item.error ? el("span", { class: "ts-tag", text: item.error }) : null)),
            el("td", { class: "ts-num", text: size(item.size) }),
            el("td", { class: "ts-share", title: `${share.toFixed(1)}%` },
                el("div", { class: "ts-bar" }, el("i", { style: `width:${Math.max(share, item.size ? 0.5 : 0).toFixed(2)}%;background:${item.__colour}` }))),
            el("td", { class: "ts-act" }, clickable ? folderActions(item.path) : null));
        row.__item = item;
        row.addEventListener("mouseenter", () => hover(item));
        row.addEventListener("mouseleave", () => hover(null));
        if (clickable) {
            row.tabIndex = 0;
            row.addEventListener("click", () => open(item.path));
            row.addEventListener("keydown", event => { if (event.key === "Enter") open(item.path) });
        }
        rows.append(row);
    }
}

function drawCrumbs() {
    const nav = $("ts-crumbs");
    nav.replaceChildren();
    const path = current.node.path;
    const parts = [base];
    if (path !== base) {
        let acc = base;
        for (const part of path.slice(base.length + 1).split("/")) { acc = `${acc === "/" ? "" : acc}/${part}`; parts.push(acc) }
    }
    parts.forEach((part, index) => {
        if (index) nav.append(el("span", { class: "sep", text: "›" }));
        const root = roots.find(item => item.path === base);
        const name = index ? part.slice(part.lastIndexOf("/") + 1) : root ? (root.kind === "downloads" ? "Downloads" : root.name) : part;
        const last = index === parts.length - 1;
        const button = el("button", { type: "button", text: name, title: part });
        if (last) button.setAttribute("aria-current", "location");
        else button.addEventListener("click", () => open(part));
        nav.append(button);
    });
}

function show(view) {
    current = view;
    $("ts-view").hidden = false;
    $("ts-tiles").hidden = false;
    $("ts-size").textContent = size(view.node.size);
    $("ts-files").textContent = (view.node.files || 0).toLocaleString();
    $("ts-folders").textContent = (view.node.folders || 0).toLocaleString();
    const range = view.added ? ADDED_TEXT[view.added] : null;
    $("ts-size-label").textContent = range ? `Added ${range}` : "Size of this folder";
    $("ts-files-label").textContent = range ? "Files added" : "Files";
    $("ts-folders-label").textContent = range ? "Folders with new files" : "Folders";
    $("ts-summary").hidden = !range;
    $("ts-summary").textContent = range ? `Added ${range}: ${size(view.node.size)} in ${plural(view.node.files || 0, "file")}` : "";
    const fs = view.filesystem;
    $("ts-free").textContent = fs ? size(fs.free) : "–";
    $("ts-free-label").textContent = fs ? `Free of ${size(fs.size)} on this filesystem` : "Free space unavailable";
    drawChart();
    drawList();
    drawCrumbs();
    $("ts-hover").textContent = "";
    controls();
}

$("ts-form").addEventListener("submit", event => {
    event.preventDefault();
    if (process || !$("ts-root").value) return;
    base = $("ts-root").value;
    caches.clear();
    open(base, { fresh: true });
});
$("ts-root").addEventListener("change", controls);
try {
    const saved = localStorage.getItem(ADDED_KEY);
    if (saved && [...$("ts-added").options].some(option => option.value === saved)) $("ts-added").value = saved;
} catch { /* storage unavailable */ }
$("ts-added").addEventListener("change", () => {
    try { localStorage.setItem(ADDED_KEY, $("ts-added").value) } catch { /* storage unavailable */ }
    if (current && !process) { setStatus(""); open(current.node.path) }
});
$("ts-dupes-here").addEventListener("click", () => current && openWith("deduplication", current.node.path));
$("ts-encode-here").addEventListener("click", () => current && openWith("encode", current.node.path));
$("ts-cancel").addEventListener("click", () => process?.close("cancelled"));
$("ts-refresh").addEventListener("click", () => current && open(current.node.path, { fresh: true }));

loadRoots();
