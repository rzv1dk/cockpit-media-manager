"use strict";
/* cockpit-kit 1.0.0: the parts every plugin in this collection shares, so they look and behave the same:
   a styled confirm dialog, toasts, the administrative-access lock screen and its watcher.
   The master copy is in rzv1dk/cockpit-settings (kit/); each plugin carries an identical copy, checked in CI.
   It uses the host page's colours (--panel, --text, --accent ...) and falls back to its own. */
const Kit = (() => {
    const VERSION = "1.0.0";
    function el(tag, attrs, ...children) {
        const node = document.createElement(tag);
        for (const [k, v] of Object.entries(attrs || {})) {
            if (v === null || v === undefined || v === false) continue;
            if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
            else if (k === "class") node.className = v;
            else node.setAttribute(k, v === true ? "" : v);
        }
        for (const c of children.flat(Infinity)) if (c !== null && c !== undefined && c !== false) node.append(c instanceof Node ? c : String(c));
        return node;
    }
    function styles() {
        if (document.getElementById("cockpit-kit-css")) return;
        (document.head || document.documentElement).append(el("style", { id: "cockpit-kit-css" }, `
.ck-overlay { position: fixed; inset: 0; background: rgba(12,22,36,.45); display: grid; place-items: center; z-index: 1000; padding: 20px; }
.ck-dialog { width: min(480px, 100%); background: var(--panel, #fff); color: var(--text, #1f2937); border-radius: 8px;
    box-shadow: 0 12px 40px rgba(0,0,0,.3); overflow: hidden; font: inherit; }
.ck-head { padding: 13px 18px; font-weight: 600; color: #fff; background: linear-gradient(90deg, var(--top-1, #18355c), var(--top-2, #1f4f86)); }
.ck-dialog.danger .ck-head { background: linear-gradient(90deg, #8f1d1d, #b42727); }
.ck-body { padding: 16px 18px; line-height: 1.45; white-space: pre-line; }
.ck-foot { display: flex; justify-content: flex-end; gap: 8px; padding: 12px 16px; border-top: 1px solid var(--line, #dbe1e9); background: var(--panel-2, #f6f8fb); }
.ck-btn { font: inherit; padding: 6px 14px; border-radius: 6px; border: 1px solid var(--line, #c9d1dc); background: var(--panel, #fff); color: var(--text, #1f2937); cursor: pointer; }
.ck-btn:hover { border-color: var(--accent, #1673d6); }
.ck-btn.ck-ok { background: var(--accent, #1673d6); border-color: var(--accent, #1673d6); color: #fff; }
.ck-dialog.danger .ck-btn.ck-ok { background: var(--bad, #c62828); border-color: var(--bad, #c62828); }
.ck-btn:focus-visible { outline: 2px solid var(--accent, #1673d6); outline-offset: 2px; }
.ck-toasts { position: fixed; right: 18px; bottom: 18px; display: flex; flex-direction: column; gap: 8px; z-index: 1001; }
.ck-toast { min-width: 260px; max-width: 420px; padding: 10px 14px; border-radius: 6px; background: var(--panel, #fff); color: var(--text, #1f2937);
    border-left: 4px solid var(--ok, #1f9d55); box-shadow: 0 6px 20px rgba(0,0,0,.18); }
.ck-toast.bad { border-left-color: var(--bad, #c62828); }
.ck-locked { max-width: 560px; margin: 64px auto; padding: 0 16px; text-align: center; color: var(--text, #1f2937); }
.ck-locked .ck-card { background: var(--panel, #fff); border: 1px solid var(--line, #dbe1e9); border-radius: 8px; padding: 26px 24px; }
.ck-locked h1 { font-size: 20px; margin: 10px 0 8px; }
.ck-locked p { margin: 8px 0; }
.ck-locked .ck-sub { color: var(--muted, #6b7686); font-size: 13px; }
.ck-locked svg { width: 36px; height: 36px; color: var(--muted, #6b7686); }`));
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
    return { VERSION, confirm, toast, lockScreen, watchAdmin };
})();
