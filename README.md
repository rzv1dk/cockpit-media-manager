# Cockpit Media Manager

Media Manager groups Prowlarr, qBittorrent, encoding, library renaming, audio-language operations and YouTube shortcuts in Cockpit.

On an installation configured for managed releases, open **System → Plugins**, select **Check for updates**, then **Install update** next to Media Manager. This needs the [System plugin](https://github.com/rzv1dk/cockpit-system), where plugin updates and other GitHub plugins are managed. Without System, an administrator can run `sudo cockpit-media-manager-update check` and `sudo cockpit-media-manager-update install VERSION`. Installation requires Cockpit administrative access. Reload Cockpit after the update. Active background workers may continue on the previous code until their next restart; restart them after their current jobs finish if a release changes worker behavior.

The updater downloads stable releases from this repository, verifies the archive against the release SHA-256 checksum, validates the archive layout, and switches a root-owned version pointer. The checksum is distributed alongside the archive, so it is not an independent signature. Previous releases are retained. Saved settings, credentials, queues, media, systemd units and site-specific connector setup live outside the release payload. The updater itself is a bootstrap component and is not replaced by an update.

## Pages

Media Manager uses the same layout as Storage Console. It opens on an **Overview** at the top of the sidebar, followed by **Library** (Encode, Rename, Audio Languages, Deduplication), **Downloads** (Prowlarr, qBittorrent, YouTube) and **System** (Settings).

- **Overview** shows a tile for each page with its current state (encode queue, available libraries, saved connections) and the status of every library and downloads folder. It reads only local settings and does not contact any service. Encode is now at `/disk-usage/encode`.

- **Deduplication** finds duplicate media in the libraries you choose, and in downloads folders when you select them. *Identical files* compares sizes and then SHA-256 hashes, reporting hard links to the same file only once. *Same title* groups video files that look like the same movie (`Title (Year)`) or TV episode (`Show SxxEyy`), for example two qualities. One file per group is suggested to keep: the oldest copy outside downloads for identical files, or the largest file for the same title. You select the copies to delete and confirm. Each group always keeps at least one file, and a file that changed since the scan or has a queued encode is not deleted. Scans only read files.
- **Settings** holds the Emby, qBittorrent and Prowlarr connections and the library folders (see below).

## Settings

### Connections

Emby, qBittorrent and Prowlarr each have a **Server URL** and **API key**, with **Test** and **Save**. Connections need no administrative access and are saved for the signed-in Cockpit user. Saved keys are never shown again. Use HTTPS where possible: HTTP sends API keys unencrypted, and the page asks before using it.

| Connection | Saved in | Used by |
|---|---|---|
| Emby | `~/.local/state/cockpit-media-rename/formats.json` | Importing libraries; Rename, to match titles and episodes |
| qBittorrent (or the built-in connection) | `~/.config/cockpit-qbittorrent/connection.json` | qBittorrent page |
| Prowlarr | `~/.config/cockpit-prowlarr/connection.json` | Prowlarr page |

### Library folders

Saving library folders needs Cockpit administrative access. They are stored in `/etc/cockpit-media-manager/config.json`.

- **Libraries** are the movie and TV folders Media Manager may scan, rename, re-encode and deduplicate. Each has a name, a type (Movies or TV shows) and its own folder, so libraries can live anywhere: for example Movies, Kids Movies and 4K Movies on different disks. Add them with **Add folder…**, which opens a folder browser, or **Import from Emby…**, which reads Emby's libraries, translates Emby's folders to local paths using the Emby path mappings, and offers the movie and TV folders found on this server. Mixed-content libraries need a type before they are added; other library types such as music are not offered.
- **Downloads folders** are never renamed or replaced.
- **Excluded folders**, and everything inside them, are never scanned or changed: for example incomplete downloads, or scripts kept beside your media.
- **Advanced:** the folder where Encode saves separate re-encoded copies (without one, Encode can only replace originals in place), Emby path mappings (`local path | path in Emby`, for when Emby sees the same files under another path, such as in a container), and Emby install folders whose bundled `ffmpeg` and `ffprobe` may be used.

No media folder is built into Media Manager: every location comes from these settings. The one folder it names itself is `.cockpit-originals`, the rollback folder it creates beside a file it replaces. Audio Languages uses the same libraries, downloads and excluded folders; only its shortcuts are set on that page.

Folders must not overlap. A library or downloads folder that is missing or empty is shown as such and left alone, because an empty folder usually means its disk is not mounted.

```json
{
  "libraries": [
    {"name": "Movies", "type": "movies", "path": "/srv/media/movies"},
    {"name": "TV Shows", "type": "tvshows", "path": "/srv/media/tvshows"}
  ],
  "downloads": ["/srv/media/downloads"],
  "excluded": ["/srv/media/downloads/incomplete"],
  "encodedFolder": "/srv/media/encoded",
  "pathMap": [{"local": "/srv/media", "library": "/media"}],
  "embyInstallDirs": ["/opt/emby-server"]
}
```

The earlier format (`mediaRoots` with one shared `folders` name for movies, TV shows and downloads) is still read and converted to the folders it used to imply: each root becomes a Movies and a TV Shows library and a downloads folder; its `working` and `_scripts` folders become excluded folders; and re-encoded copies and the Emby install folder stay where they were. Saving from Settings writes the new format. Without the file nothing is configured, so rename, replacement, torrent clean-up and deduplication refuse to act. If the file is invalid, media changes are switched off until valid settings are saved from Settings.

The Cockpit package directories keep their original names (`disk-usage` and `cockpit-plugins`) so existing installations and bookmarks keep working. `cockpit-plugins` no longer has a menu entry: it only points to System's Plugins page, and stays in each release because installed update helpers check for it.

## Tests

The tests in `tests/` run without touching real media, services or the network: `test_site_config.py`, `test_library_rules.py`, `test_deduplication.py` and `test_emby_import.py`. The release workflow runs them all.

## Build

Run `sh package-release dist`. To publish from this repository, update `payload/VERSION` and push the matching `vX.Y.Z` git tag. The release workflow runs the tests, creates the archive with a one-line `SHA256SUMS`, the standalone updater with its own checksum file, and publishes them as stable release assets.

## Managed installation layout

Bootstrap once with the standalone `cockpit-media-manager-update` release asset: download it with `cockpit-media-manager-update.sha256`, check it with `sha256sum -c cockpit-media-manager-update.sha256`, and install it at `/usr/local/sbin/cockpit-media-manager-update` (root-owned, mode 0755). Run it as an administrator with `install X.Y.Z` to download the current stable release. The payload is installed under `/opt/cockpit-media-manager/releases/<version>`, with `current` as the active version pointer. Link the two Cockpit package names (`disk-usage` and `cockpit-plugins`) to their respective directories under `current`, and each top-level helper in `current/libexec` to its usual path under `/usr/local/libexec`. Preserve the old plugin and helper paths during migration so they can be restored.

This archive is the release for an existing Media Manager installation. Its worker services, optional restricted qBittorrent SSH launcher, and host-specific connector configuration are provisioned separately. `qbittorrent-cockpit` reads the optional local Web UI URL from `/etc/cockpit-qbittorrent/local-web-url`.

## License

[Apache License 2.0](LICENSE)
