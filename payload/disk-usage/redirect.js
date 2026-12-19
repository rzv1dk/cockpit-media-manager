"use strict";
/* Media Manager's pages were at /disk-usage before 2.10.0. This package has no menu entry; it only sends old links and
   bookmarks to the same page at /cockpit-media-manager, keeping what follows the # (a folder passed between pages). */
const page = (window.location.pathname.split("/").pop() || "index.html").replace(/\.html$/, "");
const target = `/cockpit-media-manager${page === "index" ? "" : `/${page}`}`;
document.addEventListener("DOMContentLoaded", () => {
    const link = document.getElementById("moved");
    if (link) link.href = target;
    try { cockpit.jump(target + (window.location.hash || "")) } catch (_) { window.location.href = target }
});
