"use strict";

document.getElementById("system-plugins").addEventListener("click", event => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    cockpit.jump("/cockpit-system/plugins");
});

const updateStatus = document.getElementById("update-status");
const checkButton = document.getElementById("check");
const installButton = document.getElementById("install");
let offeredVersion;

async function updateRequest(action, version) {
    const command = ["/usr/local/sbin/cockpit-media-manager-update", action];
    if (version) command.push(version);
    return JSON.parse(await cockpit.spawn(command, {
        err: "message", superuser: action === "install" ? "require" : "none",
    }));
}

async function updateAction(work) {
    checkButton.disabled = installButton.disabled = true;
    try {
        await work();
    } catch (error) {
        updateStatus.textContent = error.message || String(error);
    } finally {
        checkButton.disabled = false;
        installButton.disabled = !offeredVersion;
    }
}

checkButton.addEventListener("click", () => updateAction(async () => {
    offeredVersion = undefined;
    updateStatus.textContent = "Checking GitHub…";
    const result = await updateRequest("check");
    document.getElementById("installed").textContent = result.installed;
    document.getElementById("latest").textContent = result.latest;
    if (result.available) offeredVersion = result.latest;
    updateStatus.textContent = result.available ? `Version ${result.latest} is ready to install.` : "Media Manager is up to date.";
}));

installButton.addEventListener("click", () => updateAction(async () => {
    if (!offeredVersion) return;
    updateStatus.textContent = `Installing ${offeredVersion}…`;
    const result = await updateRequest("install", offeredVersion);
    offeredVersion = undefined;
    document.getElementById("installed").textContent = result.installed;
    updateStatus.textContent = `Installed ${result.installed}. Reload Cockpit to load the updated plugin.`;
}));

updateAction(async () => {
    const result = await updateRequest("status");
    document.getElementById("installed").textContent = result.installed;
});
