"use strict";

const previousPackage = window.location.pathname.split("/").at(-2);
const destination = ["prowlarr", "qbittorrent"].includes(previousPackage)
    ? `/disk-usage/${previousPackage}` : "/disk-usage";
document.getElementById("destination").href = destination;
try {
    window.parent.location.replace(destination);
} catch {
    cockpit.transport.wait(() => cockpit.jump(destination));
}
