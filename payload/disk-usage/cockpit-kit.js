"use strict";
/* cockpit-kit 1.2.0: the parts every plugin in this collection shares, so they look and behave the same:
   a styled confirm dialog, toasts, the administrative-access lock screen and its watcher, and the Overview's
   status tiles.
   The master copy is in rzv1dk/cockpit-updates (kit/); each plugin carries an identical copy, checked in CI.
   It uses the host page's colours (--panel, --text, --accent ...) and falls back to its own. */
const Kit = (() => {
    const VERSION = "1.2.0";
    function el(tag, attrs, ...children) {
        const node = document.createElement(tag);
        for (const [k, v] of Object.entries(attrs || {})) {
            if (v === null || v === undefined || v === false) continue;
            if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
            else if (k === "class") node.className = v;
            else if (k === "style") node.style.cssText = v;  // CSSOM, which Cockpit's security policy allows; a style attribute is blocked
            else node.setAttribute(k, v === true ? "" : v);
        }
        for (const c of children.flat(Infinity)) if (c !== null && c !== undefined && c !== false) node.append(c instanceof Node ? c : String(c));
        return node;
    }
    function styles() {
        if (document.getElementById("cockpit-kit-css") || document.querySelector("link[href$='cockpit-kit.css']")) return;
        (document.head || document.documentElement).append(el("link", { id: "cockpit-kit-css", rel: "stylesheet", href: "cockpit-kit.css" }));
    }

    /* A styled replacement for window.confirm. Resolves true when confirmed, false otherwise.
       Tests may set window.kitTestConfirm = ({title, message}) => true/false to answer without the dialog. */
    function confirm({ title = "Are you sure?", message = "", confirmLabel = "OK", cancelLabel = "Cancel", danger = false } = {}) {
        if (typeof window.kitTestConfirm === "function") return Promise.resolve(Boolean(window.kitTestConfirm({ title, message, confirmLabel })));
        styles();
        return new Promise(resolve => {
            const previous = document.activeElement;
            let done = false;
            const finish = answer => {
                if (done) return;
                done = true; overlay.remove(); document.removeEventListener("keydown", key, true);
                if (previous && previous.focus) previous.focus();
                resolve(answer);
            };
            const ok = el("button", { type: "button", class: "ck-btn ck-ok", onclick: () => finish(true) }, confirmLabel);
            const cancel = el("button", { type: "button", class: "ck-btn ck-cancel", onclick: () => finish(false) }, cancelLabel);
            const overlay = el("div", { class: "ck-overlay", onclick: e => { if (e.target === overlay) finish(false) } },
                el("div", { class: `ck-dialog${danger ? " danger" : ""}`, role: "alertdialog", "aria-modal": "true", "aria-label": title },
                    el("div", { class: "ck-head" }, title),
                    message ? el("div", { class: "ck-body" }, message) : null,
                    el("div", { class: "ck-foot" }, cancel, ok)));
            const key = e => {
                if (e.key === "Escape") { e.preventDefault(); finish(false) }
                else if (e.key === "Tab") { e.preventDefault(); (document.activeElement === ok ? cancel : ok).focus() }
            };
            document.addEventListener("keydown", key, true);
            document.body.append(overlay);
            (danger ? cancel : ok).focus();
        });
    }

    function toast(message, bad = false) {
        styles();
        let box = document.querySelector(".ck-toasts");
        if (!box) { box = el("div", { class: "ck-toasts", role: "status", "aria-live": "polite" }); document.body.append(box) }
        const t = el("div", { class: `ck-toast${bad ? " bad" : ""}` }, message);
        box.append(t);
        setTimeout(() => t.remove(), bad ? 8000 : 4000);
    }

    const LOCK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>';
    /* The screen shown without administrative access. */
    function lockScreen(name, why) {
        styles();
        const icon = el("div", {});
        icon.innerHTML = LOCK; // constant markup
        return el("div", { class: "ck-locked" }, el("div", { class: "ck-card" }, icon,
            el("h1", {}, "Administrative access needed"),
            el("p", {}, `${name} ${why || "reads and changes this server's settings"}, so it only opens with administrative access.`),
            el("p", { class: "ck-sub" }, "Use Turn on administrative access (Limited access) in Cockpit's top bar. This page opens as soon as it's on.")));
    }

    /* Calls back with true (administrator), false (limited access) or null (still finding out), now and on every change. */
    function watchAdmin(callback) {
        try {
            const proxy = cockpit.dbus(null, { bus: "internal" }).proxy("cockpit.Superuser", "/superuser");
            let last;
            const update = () => {
                const now = proxy.Current === "init" || proxy.Current === undefined ? null : proxy.Current !== "none";
                if (now !== last) { last = now; callback(now) }
            };
            proxy.wait(update);
            proxy.addEventListener("changed", update);
        } catch (_) { callback(false) }
    }
    /* The Overview's status tiles, the same in every plugin: [{ icon, color, label, value, sub, onclick }].
       icon is an element (the plugin's own icon); color is blue, teal, amber, red, green, slate, violet or pink. */
    function tiles(items, title = "") {
        styles();
        const grid = el("div", { class: "ck-tiles" }, items.filter(Boolean).map(t =>
            el(t.onclick ? "button" : "div", { type: t.onclick ? "button" : null, class: "ck-tile", onclick: t.onclick || null, title: t.title || null },
                el("span", { class: `ck-tic ck-${t.color || "slate"}` }, t.icon || null),
                el("span", {}, el("div", { class: "ck-tl" }, t.label),
                    el("div", { class: /^[\d.,…%\s]+$/.test(String(t.value ?? "…")) ? "ck-tv" : "ck-tv word" }, t.value ?? "…"),
                    t.sub ? el("div", { class: "ck-ts" }, t.sub) : null))));
        return title ? el("div", {}, el("div", { class: "ck-sec" }, title), grid) : grid;
    }
    return { VERSION, confirm, toast, lockScreen, watchAdmin, tiles };
})();
