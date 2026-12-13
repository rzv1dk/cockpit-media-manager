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

const repositoryKey = "cockpit-plugins.github-repositories";
const repositoryPattern = /^[a-z0-9][a-z0-9-]{0,38}\/[a-z0-9_.-]{1,100}$/i;
const validRepository = value => repositoryPattern.test(value) && ![".", ".."].includes(value.split("/")[1]);
const repositoryForm = document.getElementById("add-repository");
const repositoryStatus = document.getElementById("repository-status");
const repositoryList = document.getElementById("repositories");
let repositories = [];
try {
    const saved = JSON.parse(localStorage.getItem(repositoryKey) || "[]");
    if (Array.isArray(saved)) repositories = saved.filter(value => typeof value === "string" && validRepository(value));
} catch (error) {
    repositoryStatus.textContent = "Could not read saved repositories.";
}

function saveRepositories(next) {
    localStorage.setItem(repositoryKey, JSON.stringify(next));
    repositories = next;
    renderRepositories();
}

function renderRepositories() {
    repositoryList.replaceChildren();
    for (const repository of repositories) {
        const row = document.createElement("li");
        const link = document.createElement("a");
        link.href = `https://github.com/${repository}/releases`;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = repository;
        const check = document.createElement("button");
        check.type = "button";
        check.textContent = "Check release";
        const status = document.createElement("span");
        status.setAttribute("role", "status");
        check.addEventListener("click", async () => {
            check.disabled = true;
            status.textContent = "Checking GitHub…";
            try {
                const result = await updateRequest("lookup", repository);
                status.textContent = `Latest stable release: ${result.latest}`;
            } catch (error) {
                status.textContent = error.message || String(error);
            } finally {
                check.disabled = false;
            }
        });
        const remove = document.createElement("button");
        remove.type = "button";
        remove.textContent = "Remove";
        remove.setAttribute("aria-label", `Remove ${repository}`);
        remove.addEventListener("click", () => {
            try {
                saveRepositories(repositories.filter(value => value !== repository));
                repositoryStatus.textContent = `Removed ${repository}.`;
            } catch (error) {
                repositoryStatus.textContent = error.message || String(error);
            }
        });
        row.append(link, " ", check, " ", remove, " ", status);
        repositoryList.append(row);
    }
}

repositoryForm.addEventListener("submit", event => {
    event.preventDefault();
    try {
        const input = document.getElementById("repository-url");
        const url = new URL(input.value.trim());
        const repository = url.pathname.replace(/^\/|\/$/g, "").replace(/\/releases$/i, "").replace(/\.git$/i, "");
        if (url.origin !== "https://github.com" || url.username || url.password || !validRepository(repository)) {
            throw new Error("Enter a URL like https://github.com/owner/repository.");
        }
        const name = repository.toLowerCase();
        if (name === "rzv1dk/cockpit-plugins" || repositories.some(value => value.toLowerCase() === name)) {
            throw new Error("That repository is already listed.");
        }
        saveRepositories([...repositories, repository]);
        repositoryStatus.textContent = `Added ${repository}.`;
        input.value = "";
    } catch (error) {
        repositoryStatus.textContent = error.message || String(error);
    }
});
renderRepositories();
