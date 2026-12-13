# Cockpit Plugins

Media Manager groups Prowlarr, qBittorrent, encoding, library renaming, audio-language operations and YouTube shortcuts in Cockpit.

On an installation configured for managed releases, open **Plugins → Media Manager → Check for update**, then **Install update**. Installation requires Cockpit administrative access. Reload Cockpit after the update. The same release updates Media Manager, the Plugins page and its updater. Use **Other GitHub plugins** to save repository URLs and check their stable releases; these entries are stored in your browser and link to the publisher's installation instructions. Active background workers may continue on the previous code until their next restart.

The updater downloads stable releases from this repository, verifies the archive against the release SHA-256 checksum, validates the archive layout, and switches a root-owned version pointer. The checksum is distributed alongside the archive. Previous releases are retained. Saved settings, credentials, queues, media, systemd units and site-specific connector setup live outside the release payload.

## Build

Run `sh package-release dist`. To publish from this repository, update `payload/VERSION` and push the matching `vX.Y.Z` git tag. The release workflow creates the archive and checksum and publishes them as stable release assets.

## Managed installation layout

Bootstrap with the standalone `cockpit-media-manager-update` release asset after verifying its checksum. Run it as an administrator with `install X.Y.Z` to download the current stable release. The payload is installed under `/opt/cockpit-media-manager/releases/<version>`, with `current` as the active version pointer. Link `/usr/local/sbin/cockpit-media-manager-update` to the helper under `current` so it participates in future updates. Link the two Cockpit package names (`disk-usage` and `cockpit-plugins`) to their respective directories under `current`, and each top-level helper in `current/libexec` to its usual path under `/usr/local/libexec`. Preserve the old plugin and helper paths during migration so they can be restored.

This archive is the release for an existing Media Manager installation. Its worker services, optional restricted qBittorrent SSH launcher, and host-specific connector configuration are provisioned separately. `qbittorrent-cockpit` reads the optional local Web UI URL from `/etc/cockpit-qbittorrent/local-web-url`.
