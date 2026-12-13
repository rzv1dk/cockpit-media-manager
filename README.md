# Cockpit Media Manager

Media Manager groups Prowlarr, qBittorrent, encoding, library renaming, audio-language operations and YouTube shortcuts in Cockpit.

On an installation configured for managed releases, open **System → Plugins**, select **Check for updates**, then **Install update** next to Media Manager (this needs the [System plugin](https://github.com/rzv1dk/cockpit-system)). Without System, the same update is available at the unlisted Cockpit Plugins page, `/cockpit-plugins`. Installation requires Cockpit administrative access. Reload Cockpit after the update. Active background workers may continue on the previous code until their next restart; restart them after their current jobs finish if a release changes worker behavior.

The updater downloads stable releases from this repository, verifies the archive against the release SHA-256 checksum, validates the archive layout, and switches a root-owned version pointer. The checksum is distributed alongside the archive. Previous releases are retained. Saved settings, credentials, queues, media, systemd units and site-specific connector setup live outside the release payload. The updater itself is a bootstrap component and is not replaced by the update button.

## Pages

Media Manager uses the same layout as Storage Console: a sidebar grouped into **Library** (Encode, Rename, Audio Languages, Dedup), **Downloads** (Prowlarr, qBittorrent, YouTube) and **System** (Settings).

- **Dedup** finds duplicate media in the configured media roots. *Identical files* compares sizes and then SHA-256 hashes, reporting hard links to the same file only once. *Same title* groups video files that look like the same movie (`Title (Year)`) or TV episode (`Show SxxEyy`), for example two qualities. One file per group is suggested to keep: the oldest copy outside downloads for identical files, or the largest file for the same title. You select the copies to delete and confirm. Each group always keeps at least one file, and a file that changed since the scan or has a queued encode is not deleted. Scans only read files.
- **Settings** holds the library folders and the Emby, qBittorrent and Prowlarr connections in one place (see below).

## Settings

**Library folders** are saved to `/etc/cockpit-media-manager/config.json` and need Cockpit administrative access. Connections need no administrative access and are saved for the signed-in Cockpit user:

| Connection | Saved in | Used by |
|---|---|---|
| Emby (URL and API key) | `~/.local/state/cockpit-media-rename/formats.json` | Rename, to match titles and episodes |
| qBittorrent (URL and API key, or the built-in connection) | `~/.config/cockpit-qbittorrent/connection.json` | qBittorrent page |
| Prowlarr (URL and API key) | `~/.config/cockpit-prowlarr/connection.json` | Prowlarr page |

Each connection can be tested before it is saved, and saved keys are never shown again. Use HTTPS where possible; HTTP sends API keys unencrypted, and the page asks before using it.

The library settings file looks like this:

```json
{
  "mediaRoots": ["/srv/media"],
  "folders": {"movies": "movies", "tvshows": "tvshows", "downloads": "downloads"},
  "pathMap": [{"local": "/srv/media", "library": "/media"}],
  "embyInstallDirs": ["/opt/emby-server"]
}
```

| Key | Meaning |
|---|---|
| `mediaRoots` | Mounted media filesystems that Media Manager may change. Each must be a mount point. The first root also holds separate re-encoded outputs in `.cockpit-encoded`. |
| `folders` | Optional. Names of the movie, TV and download folders inside each root. Defaults to `movies`, `tvshows` and `downloads`. Files in the downloads folder are not renamed or replaced, and its `working` subfolder is never changed. |
| `pathMap` | Optional. Pairs a local path with the path Emby (or another host) reports for the same files, so Emby titles can be matched to local files. |
| `embyInstallDirs` | Optional. Emby Server install directories whose bundled `ffmpeg` and `ffprobe` may be used. Defaults to `/opt/emby-server`. |

Without this file, no media roots are configured: rename, replacement, torrent clean-up and Dedup refuse to act, and the Encode scan defaults to `/`. If the file is invalid, media changes are switched off until valid settings are saved from the Settings page.

The Cockpit package directories keep their original names (`disk-usage` and `cockpit-plugins`) so existing installations and bookmarks keep working.

## Tests

`python3 tests/test_site_config.py` and `python3 tests/test_dedup.py` run without touching real media. The release workflow runs both.

## Build

Run `sh package-release dist`. To publish from this repository, update `payload/VERSION` and push the matching `vX.Y.Z` git tag. The release workflow creates the archive and checksum and publishes them as stable release assets.

## Managed installation layout

The update helper is installed at `/usr/local/sbin/cockpit-media-manager-update`. Run it as an administrator with `install X.Y.Z` to download the current stable release. The payload is installed under `/opt/cockpit-media-manager/releases/<version>`, with `current` as the active version pointer. Link the two Cockpit package names (`disk-usage` and `cockpit-plugins`) to their respective directories under `current`, and each top-level helper in `current/libexec` to its usual path under `/usr/local/libexec`. Preserve the old plugin and helper paths during migration so they can be restored.

This archive is the release for an existing Media Manager installation. Its worker services, optional restricted qBittorrent SSH launcher, and host-specific connector configuration are provisioned separately. `qbittorrent-cockpit` reads the optional local Web UI URL from `/etc/cockpit-qbittorrent/local-web-url`.

## License

[Apache License 2.0](LICENSE)
