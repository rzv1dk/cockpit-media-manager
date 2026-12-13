# Cockpit Media Manager

Media Manager groups Prowlarr, qBittorrent, encoding, library renaming, audio-language operations and YouTube shortcuts in Cockpit.

On an installation configured for managed releases, open **Cockpit Plugins → Media Manager → Check for update**, then **Install update**. Installation requires Cockpit administrative access. Reload Cockpit after the update. Active background workers may continue on the previous code until their next restart; restart them after their current jobs finish if a release changes worker behavior.

The updater downloads stable releases from this repository, verifies the archive against the release SHA-256 checksum, validates the archive layout, and switches a root-owned version pointer. The checksum is distributed alongside the archive. Previous releases are retained. Saved settings, credentials, queues, media, systemd units and site-specific connector setup live outside the release payload. The updater itself is a bootstrap component and is not replaced by the update button.

## Build

Run `sh package-release dist`. To publish from this repository, update `payload/VERSION` and push the matching `vX.Y.Z` git tag. The release workflow creates the archive and checksum and publishes them as stable release assets.

## Managed installation layout

The update helper is installed at `/usr/local/sbin/cockpit-media-manager-update`. Run it as an administrator with `install X.Y.Z` to download the current stable release. The payload is installed under `/opt/cockpit-media-manager/releases/<version>`, with `current` as the active version pointer. Link the two Cockpit package names (`disk-usage` and `cockpit-plugins`) to their respective directories under `current`, and each top-level helper in `current/libexec` to its usual path under `/usr/local/libexec`. Preserve the old plugin and helper paths during migration so they can be restored.

This archive is the release for an existing Media Manager installation. Its worker services, optional restricted qBittorrent SSH launcher, and host-specific connector configuration are provisioned separately. `qbittorrent-cockpit` reads the optional local Web UI URL from `/etc/cockpit-qbittorrent/local-web-url`.
