# Cockpit Media Manager

Media Manager groups Prowlarr, qBittorrent, encoding, library renaming, audio-language operations and YouTube shortcuts in Cockpit.

## Shared with the other plugins

- **Version and one-click update in the title bar.** Next to the version number, the title bar shows whether it is the newest on GitHub (the latest release, or the main branch when that is newer). When it isn't, **Update to vX.Y.Z** installs it, with the progress in a dialog, then **Reload to finish update**. The check is kept for an hour. One-click updates need [Updates](https://github.com/rzv1dk/cockpit-updates), which installs the collection's installer.
- **Keep logs.** Every change is recorded, with who made it, in `/var/log/cockpit-media-manager`. Who made it is worked out on the server: the account the session signed in as (the kernel's login uid, which the page can't change), or, where there is none (common in containers), the sudo user or pkexec caller; if the sudo user differs from the signed-in account both are shown ("NAME (sudo user OTHER)"). Only when none is available is the name sent by the page used, marked "(reported by page)". The records folder is root-only, so turn on administrative access to see them. On the Logs page, choose how long records are kept (7 days to a year, or forever; 90 days unless changed): older ones are deleted automatically. **Clear logs** deletes them all now and keeps one record saying who cleared them.
- **Export and import:** the library settings, on the Settings page.

## Install

To install or update all seven plugins at once (Updates, Network, Scheduled Tasks, Webhooks, Storage Console, Cloud Sync and Media Manager), see [Install or update everything](https://github.com/rzv1dk/cockpit-updates#install-or-update-everything). To install only this one:

On Debian or Ubuntu, download `install.sh` and `install.sh.sha256` from the [latest release](https://github.com/rzv1dk/cockpit-media-manager/releases/latest), check and run it, naming the Cockpit account that will use Media Manager:

```sh
sha256sum -c install.sh.sha256
sudo sh install.sh --user yourname
```

The script:

1. installs Cockpit, Python 3, ffmpeg and iso-codes with apt (skip with `--no-deps`);
2. downloads the latest release and its update helper, and checks both against their published SHA-256 checksums (or installs from files you downloaded, with `--from FOLDER`);
3. installs the release under `/opt/cockpit-media-manager` and links the Cockpit pages into `/usr/local/share/cockpit` and the helpers into `/usr/local/libexec`, keeping any file already there as `NAME.before-media-manager`;
4. installs and starts four background units for that account: the encode queue (`cockpit-media-encode@yourname`), audio-language jobs (`cockpit-media-audio@yourname`), a timer for YouTube shortcuts (`cockpit-media-youtube@yourname.timer`) and a timer for TV Shows' automatic checks (`cockpit-media-tvshows@yourname.timer`).

Then open Cockpit, turn on administrative access, and go to **Media Manager → Settings** to add your libraries and the Emby, qBittorrent and Prowlarr connections. Running the script again is safe. `sudo sh install.sh --uninstall --user yourname` stops the services and removes the links; releases, settings and media are kept.

Emby, qBittorrent and Prowlarr are reached only with the server URL and API key you save in Settings; no server address or key is built in.

## Updates

On an installation configured for managed releases, open **Updates → Plugins**, select **Check for updates**, then **Install update** next to Media Manager. This needs [Updates](https://github.com/rzv1dk/cockpit-updates), where plugin updates and other GitHub plugins are managed. Without Updates, an administrator can download the release files and run `sudo cockpit-media-manager-update install-local FOLDER`, or run `install.sh` again. Installation requires Cockpit administrative access. Reload Cockpit after the update. Active background workers may continue on the previous code until their next restart; restart them after their current jobs finish if a release changes worker behavior.

The updater downloads stable releases from this repository, verifies the archive against the release SHA-256 checksum, validates the archive layout, and switches a root-owned version pointer. The checksum is distributed alongside the archive, so it is not an independent signature. Previous releases are retained. Saved settings, credentials, queues, media, systemd units and site-specific connector setup live outside the release payload. The updater itself is a bootstrap component and is not replaced by an update: run `install.sh` again to get a newer updater, such as one with `rollback`.

### Rolling back an update

```sh
cockpit-media-manager-update list                    # kept releases, and which is current
sudo cockpit-media-manager-update rollback           # switch to the newest kept release older than the current one
sudo cockpit-media-manager-update rollback 2.9.0     # switch to a named kept release (older or newer)
```

`rollback` takes the same lock as an install. Before switching it checks that the release has the expected files, helper layout and VERSION, is owned by root, and that its helpers compile, then swaps the `current` pointer in one step, so pages and helpers never see a half-switched install. Reload Cockpit afterwards, and restart the background workers so they run the release you switched to: `sudo systemctl restart 'cockpit-media-encode@*' 'cockpit-media-audio@*'` (after their current jobs finish). To return to a newer release you kept, run `rollback` with its version.

### Checking the background units

```sh
sh install.sh --status --user NAME
```

This shows the installed release and, for that Cockpit account, whether each of the four background units is enabled and active, with the last run's result for the two timers. It changes nothing and needs no sudo, and exits 0 when all four are enabled and active, 3 otherwise. `--uninstall` stops and disables these units for every account an install enabled them for.

## Pages

Media Manager uses the same layout as Storage Console. It opens on an **Overview** at the top of the sidebar, followed by **Library** (TV Shows, Encode, Rename, Audio Languages, Deduplication, Tree Size), **Downloads** (Prowlarr, qBittorrent, YouTube) and **System** (Settings).

- **Added** limits a scan to files added in the last 7, 30 or 90 days or the last year (or everything), on Encode, Rename, Audio Languages, Deduplication and Tree Size. A file's added date is when it was created on the disk, so renaming or moving it, or a tool touching its modification time, doesn't make it new; where the filesystem doesn't record a creation time, the modification time is used.
- **Logs** (under System) lists Media Manager's background jobs (encode, audio, YouTube, TV Shows) finishing or failing, from the journal, and every change to its library settings and connections with who made it (`/var/log/cockpit-media-manager`, also shown in Updates > Logs). Without administrative access, Media Manager shows a lock screen.
- Every page runs its helpers through one entry point, `/usr/local/libexec/cockpit-media-manager TOOL ...`, which only runs Media Manager's own tools.
- **Overview** shows status tiles (libraries available, the encode queue, TV Shows, qBittorrent and Prowlarr), the library folders and recent activity, in the same layout as every plugin in the collection. At the bottom, **Media Manager version** shows the installed version and the newest on GitHub (the latest release, or the main branch if newer); when there is a newer one, **Update now** installs it with the Updates plugin's installer and offers **Reload Cockpit**. Updating needs [Updates](https://github.com/rzv1dk/cockpit-updates) installed.

- **TV Shows** keeps a watch list of shows from Emby and fetches the episodes they are missing. Only shows on the list are ever searched for or downloaded. Each show has its qualities (720p, 1080p, 4K, any combination): the highest ticked is preferred and a lower one is used when it isn't found, judged from the release name. Missing episodes come from the [TVmaze](https://www.tvmaze.com) episode guide (free, no key, CC BY-SA 4.0): each show's episodes on disk in Emby are compared with TVmaze's list, matched by the show's TheTVDB or IMDb id, else its exact name and year. TVmaze is asked at most twice a second, backing off when it says it's busy, and each show's list is kept for 12 hours (**Refresh** on a show fetches it again). **Library check** does this for every show in Emby and lists those missing episodes, with **Watch** to add one to the watch list; it never downloads. For a show TVmaze doesn't know, or when TVmaze can't be reached, Emby's own list is used, which includes missing episodes only when Emby is set to: the page shows each Emby TV library and whether it is, and **Turn on in Emby** switches on that library's missing episode option (`ImportMissingEpisodes`, keeping every other library option as it was; this needs an Emby API key with administrator rights) and starts an Emby library scan. Specials and episodes not aired yet are left out. The episode list shows one table for all seasons, with only the missing episodes until **All episodes** is chosen. When more than half of a season's aired episodes are missing, Prowlarr is searched for a season pack first, then for single episodes; otherwise for single episodes. The chosen release goes to qBittorrent in the `tv` category (changeable), and the page then shows each episode as Requested, Downloading or Downloaded. **Get missing** works per show, season or episode, or for the whole list, and **automatic checks** can run every 1 to 24 hours (an hourly `cockpit-media-tvshows@USER.timer` checks whether one is due). An episode already sent isn't searched for again automatically for a week, and each check makes at most 30 Prowlarr searches. A check of the whole watch list starts with the shows checked longest ago and shares those searches one show at a time, so long lists aren't starved; shows it doesn't reach go first next time. Episodes and season packs that weren't found wait 6, then 12, then 24 hours before they are searched again by a whole-list check (the page shows "Not found, next try in 9 h"), while **Get missing** on one show, season or episode searches at once. Releases with no size, a size that doesn't suit the quality, or signs of a fake (passwords, key generators, program files) are left out, and the summary says why a release wasn't used. A check stops early when Prowlarr fails, or when qBittorrent or Emby fail twice in a row. It uses the Emby, Prowlarr and qBittorrent connections from Settings.
- **Encode** lists the largest files, large H.264 files, HDR and Dolby Vision files, downloads, or possible duplicates in the folders you tick in the folder picker (optionally limited to one folder inside them; opened from Tree Size, that folder is the limit for the visit), and queues re-encodes to HEVC (H.265) at a bitrate and speed you pick, one at a time, with an estimate of the new size first. Each output is checked before it is used: HEVC at the source bit depth, the same resolution, colour and HDR10 metadata, the same video timing and packet count, the same audio, subtitle and chapter data, and a full decode. An encode is saved as a separate copy in the re-encoded copies folder, or replaces a library MKV in place only when the result is smaller; the original is then kept in `.cockpit-originals` beside it. Once you have checked an encode and marked it reviewed, **Delete original** (or **Delete originals of reviewed encodes**) removes the rollback copy to free its space; it is refused while the re-encoded file isn't in place. With **Added** set, only files added in that time are listed, and possible duplicates are listed when any version was added in that time. FFmpeg comes from the system, or from an Emby install folder set in Settings.
- **Rename** proposes names from templates for movie and TV libraries (for example `{title} ({year}) - [{resolution}-{videoCodec}]`), using Emby's titles and episode details when an Emby connection is saved, and renames the selected videos and their sidecars after a preview. **Select all** selects every entry in the preview, across all its pages (the selection is kept as you page through), and **Rename selected** renames them 50 at a time, top to bottom, showing progress; **Stop after this batch** stops between batches. Every rename, from a scan on the Rename page or a single file's **Rename…** button, is listed under **Recent renames** with **Undo**, and the per-file dialog offers **Undo rename** straight after applying. Undo puts the previous names back only if the files are unchanged since the rename, the previous names are still free and no encode is queued for the video; otherwise it changes nothing and says why. Applying renames what you reviewed even if the files' permissions, owner or timestamps changed since the scan, or Emby rewrote an NFO; a sidecar added since (a new thumbnail, say) moves with its video and one that has gone is skipped, and the row says so. A video replaced by another file, or a name that would now come out different, is not renamed and the row says why. With **Added** set, only videos added in that time are checked (their sidecars still move with them) and the scan says how many older videos it left out. Technical tags are read with FFprobe from the system, or from an Emby install folder set in Settings.
  **Technical details** are separate template fields, read from each video with FFprobe only when a format uses them: `{resolution}` (1080p, 2160p), `{hdr}` (HDR10, HDR10+, DV, HLG or SDR), `{videoCodec}`, `{audioCodec}`, `{audioChannels}` (2.0, 5.1, 7.1) and `{bitrate}` (1.4Mbps). Some have a style after a colon: `{resolution:4K}` (2160p as 4K), `{videoCodec:hdr}` (adds HDR or HLG for HDR files), `{audioCodec:detail}` (DTS-HD MA, DTS-X, TrueHD Atmos) and `{bitrate:kbps}`. Brackets and separators are typed around the fields, so the default `{title} ({year}) - [{resolution}-{videoCodec:hdr}-{audioCodec}-{bitrate}]` gives `Title (Year) - [1080p-AVC-AAC-1.4Mbps]`. Click a field to insert it at the cursor; each format shows an example name. The per-file **Rename…** button adds the same technical part after the title. Formats saved by earlier versions with `{technical}` (and any saved Technical tag options) load as the equivalent separate fields.
  **Naming options** (saved with the formats, and also used by the per-file **Rename…** button except for Folders):
  - *Characters and length:* choose what a colon and the other reserved characters (`/ \ * ? " < > |`) become, optionally turn double quotes into single quotes, `&` into `and` and tidy repeated dashes, and set the longest filename (100 to 255 bytes), optionally shortening long episode titles at a word break while keeping the year, episode number and technical tag. Titles from Emby follow these rules too.
  - *Subtitles:* subtitles get language codes in any language, for example `Movie (2020).en.sdh.srt`, `Movie (2020).fr.forced.srt` or `Movie (2020).pt-BR.srt`, read from the file name or, for ASS, WebVTT, SAMI and VobSub files, from the language recorded in the file. Choose two- or three-letter codes, `sdh`, `cc` or `hi` for hearing-impaired subtitles, regions, `.default`, and what happens when the language is unknown. Names that can't be read with certainty keep their ending.
  - *Folders* (off unless turned on): videos and their sidecars move into folders named by your formats, such as `Title (Year)/` and `Show (Year)/Season 01/` (or `Specials/`), inside the same library. The preview shows where each file moves and which folders are created or removed; folders left empty can be tidied away. Undo moves everything back, recreates removed folders and removes only folders the rename created; undo renames into a shared new folder newest first. Folder artwork and NFO files that don't belong to one video stay where they are, and the folder holding them is kept.
- **Audio Languages** scans the folders you tick in the folder picker (libraries and downloads from Settings, optionally limited to one folder inside them) and removes audio tracks in languages you don't keep, without re-encoding, after a scan and a preview, and checks the result before it replaces the file; with **Added** set, only videos added in that time are checked and each listed video shows when it was added; commentary and audio description tracks are always kept, and downloads are changed only once qBittorrent no longer has them. Its own library, shortcut and typed-path settings from earlier versions are gone: libraries it kept itself and Settings doesn't cover are named on the page so they can be added in Settings. Each updated video's original is kept in a hidden `.cockpit-audio-originals` folder beside it, and **History** shows its size, its age and the total space kept. **Restore original** puts it back; **Delete original**, or **Delete old originals** (kept 7, 30 or 90 days or more), frees that space after confirmation, only while the video is still the version Audio Languages wrote. These folders, and the temporary `.cockpit-audio-*` and `.cockpit-encode-*` working folders, are never listed by Encode or Deduplication scans.
- **Deduplication** finds duplicate media in the libraries you choose, and in downloads folders when you select them, or in one folder inside them when opened from Tree Size. *Identical files* compares sizes and then SHA-256 hashes, reporting hard links to the same file only once. *Same title* groups video files that look like the same movie (`Title (Year)`) or TV episode (`Show SxxEyy`), for example two qualities. One file per group is suggested to keep: the copy outside downloads added first for identical files, or the largest file for the same title. You select the copies to delete and confirm, one by one or with **Select by filter**: choose full path, file name, folder or extension, and contains, doesn't contain, starts with, ends with or a wildcard pattern (`*`, `?`), then select or unselect every match. If every copy in a group matches, the suggested one stays unselected. Each group always keeps at least one file: the server deletes nothing unless a file you kept is still there unchanged, and it only deletes files inside the library and downloads folders set in Settings. A file that changed since the scan or has a queued encode is not deleted. Copies in a downloads folder that qBittorrent is still seeding are marked **Seeding**, are left out of **Select suggested copies**, and are not deleted until the torrent is removed on the qBittorrent page; if a qBittorrent connection is saved but can't be checked, downloads copies are not deleted. Scans only read files. With **Added** set, a group is shown when at least one copy was added in that time; every copy is still listed, the new ones are marked **New**, and only files the same size as a recently added one are hashed.
- **Tree Size** shows what uses the space in a library or downloads folder: a sunburst chart, with a ring per folder level, beside a list of the open folder's contents, largest first. Click a ring or a row to open a folder, the centre to go back up, or the path above the chart to jump back. Small entries are grouped. Each folder row has buttons to **find duplicates** in it or **re-encode** it, and the same buttons above the list act on the open folder: they open Deduplication, which scans just that folder, or Encode, which scans it once without changing your saved folder list. It runs as the signed-in user, counts hard links once, does not follow links or enter other filesystems, marks folders it can't read, and never changes files. With **Added** set, only files added in that time are counted, so the chart shows where recently added space went.
- **qBittorrent** shows the download queue with filters. Tick torrents, or use the box in the header to select every torrent shown and untick the ones to keep, then **Start**, **Stop**, **Remove (keep files)** or **Delete with files** them together. Removing and deleting ask for confirmation first, and deleting files can't be undone; Start and Stop also ask when some ticked torrents are hidden by the filters. **Details** show transfer totals, ratio, peers, pieces, dates and tracker messages (with tracker links hidden, as they can carry a passkey). Works with qBittorrent 4.1 and newer.
- **Prowlarr** searches your indexers and sends a chosen release to your download client through Prowlarr. Each indexer's health is shown, and every search names any indexer that failed or was skipped, so you know when results are incomplete. Results can be sorted by any column and filtered by category, minimum seeders, maximum age and protocol (torrent or Usenet), and each release shows whether it was sent, not confirmed, or refused with **Try again**.
- **YouTube** creates `.strm` shortcuts for new uploads from a list of channels, on demand from a previewed date range or once a day at a set time (the hourly `cockpit-media-youtube@USER.timer` starts it at the first check on or after that time). It reads each channel's public RSS feed and opens the channel page only for dates older than the feed's latest 15 uploads, or once to find the channel ID behind an @handle, which is then pinned in the channel list. Consent and bot-check pages are reported plainly per channel. Live streams, upcoming premieres and members-only videos are skipped, as are Shorts unless **Include Shorts** is on. Each shortcut holds either a YouTube page link (Emby needs a YouTube plugin to play it) or a link for Kodi's YouTube add-on (**Link format**).
- **Settings** holds the Emby, qBittorrent and Prowlarr connections and the library folders (see below).

## Settings

### Connections

Emby, qBittorrent and Prowlarr each have a **Server URL** and **API key**, with **Test** and **Save**. qBittorrent can instead sign in with the Web UI **Username and password** (qBittorrent 4.1 to 5.1, or a newer one without an API key); API keys need qBittorrent 5.2 or newer. Connections need no administrative access and are saved for the signed-in Cockpit user with private file permissions. Saved keys and passwords are never shown again. Use HTTPS where possible: HTTP sends API keys unencrypted, and the page asks before using it. A working connection shows in green with the service's version (for example *Connected to Emby 4.9.1*), and a failure shows in red with the reason. Save tests the connection first and only saves one that works, and the page checks each saved connection when it opens.

| Connection | Saved in | Used by |
|---|---|---|
| Emby | `~/.local/state/cockpit-media-rename/formats.json` | Importing libraries; Rename, to match titles and episodes |
| qBittorrent | `~/.config/cockpit-qbittorrent/connection.json` | qBittorrent page; TV Shows; checks before Audio Languages and Deduplication change downloads |
| Prowlarr | `~/.config/cockpit-prowlarr/connection.json` | Prowlarr page; TV Shows |

### Library folders

Saving library folders needs Cockpit administrative access. They are stored in `/etc/cockpit-media-manager/config.json`.

- **Libraries** are the movie and TV folders Media Manager may scan, rename, re-encode and deduplicate. Each has a name, a type (Movies or TV shows) and its own folder, so libraries can live anywhere: for example Movies, Kids Movies and 4K Movies on different disks.
  - **Use Emby's libraries** (with an Emby connection saved) lists Emby's movie and TV library folders as libraries, marked **Emby**, and keeps them in step with Emby: Settings reads Emby when it opens or on **Refresh from Emby**, and every page that scans folders checks Emby in the background when it loads (at most every five minutes) and saves any change. Emby's paths are translated to local paths with the Emby path mappings in Advanced. A mixed-content library needs a type once (Movies or TV shows); **Leave out** stops using an Emby library here, and **Use again** brings it back. Emby folders that can't be used are listed under **Emby folders not used** with the reason: not found on this server (add a path mapping), overlapping a custom folder, or not a movie or TV library (music, for example). If Emby can't be reached, the libraries stay as last saved. Turning it off keeps Emby's libraries as custom folders.
  - **Add custom folder…** adds any other folder, with a folder browser, as Movies or TV shows. A custom folder at exactly an Emby folder becomes Emby's when following Emby; one inside or around an Emby folder wins over it.
- **Downloads folders** are never renamed or replaced.
- **Excluded folders**, and everything inside them, are never scanned or changed: for example incomplete downloads, or scripts kept beside your media.
- **Advanced:** the folder where Encode saves separate re-encoded copies (without one, Encode can only replace originals in place), Emby path mappings (`local path | path in Emby`, for when Emby sees the same files under another path, such as in a container), and Emby install folders whose bundled `ffmpeg` and `ffprobe` are used when FFmpeg isn't installed on the system.

No media folder is built into Media Manager: every location comes from these settings. The one folder it names itself is `.cockpit-originals`, the rollback folder it creates beside a file it replaces.

Every page that scans folders (Encode, Rename, Audio Languages, Deduplication and Tree Size) uses the same folder picker built from these settings: your libraries grouped as Movies and TV shows (Emby's marked), and downloads folders where the page can use them, with **Tick all** and **Untick all**, an optional **Limit to a folder** with a folder browser, and a link to Settings. Each page remembers what you ticked, in your browser. Tree Size uses the same list to choose one folder.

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
  "embyInstallDirs": ["/opt/emby-server"],
  "embyLibraries": {"follow": true, "types": {"a1b2c3": "movies"}}
}
```

Libraries followed from Emby are saved with `"source": "emby"` and `"emby"` (the Emby library id), and are replaced on each sync; `embyLibraries.types` holds the type chosen for a mixed Emby library, or `skip` for one left out.

The earlier format (`mediaRoots` with one shared `folders` name for movies, TV shows and downloads) is still read and converted to the folders it used to imply: each root becomes a Movies and a TV Shows library and a downloads folder; its `working` and `_scripts` folders become excluded folders; and re-encoded copies and the Emby install folder stay where they were. Saving from Settings writes the new format. Without the file nothing is configured, so rename, replacement, torrent clean-up and deduplication refuse to act. If the file is invalid, media changes are switched off until valid settings are saved from Settings.

From 2.10.0 the pages are at Cockpit's `/cockpit-media-manager` address, matching the repository and the other plugins. The earlier package directories stay in each release only to send old links on: `disk-usage` opens the same page at the new address (bookmarks keep working), and `cockpit-plugins` points to Updates' Plugins page and stays because installed update helpers check for it. The helper folders under `/usr/local/libexec` keep their names (`cockpit-disk-usage-queue` and the others), as the background workers' units point at them.

## Tests

The tests in `tests/` run without touching real media, services or the network: `test_site_config.py`, `test_library_rules.py`, `test_deduplication.py`, `test_emby_import.py`, `test_qbittorrent.py`, `test_tree_size.py`, `test_install.py` (which runs the update helper and `install.sh` inside a temporary folder), `test_encode_queue.py` (encodes tiny generated videos; needs FFmpeg), `test_rename_undo.py`, `test_audio_originals.py`, `test_dedup_actions.py`, `test_dedup_qbittorrent.py`, `test_tvshows.py`, `test_tvshows_services.py`, `test_tvshows_runs.py`, `test_prowlarr.py`, `test_youtube.py`, `logs.test.py`, and `ui/ui.test.py`, which opens every page in headless Chrome against the real helpers using a sample configuration, runs a deduplication scan, and opens and leaves a folder in Tree Size (needs `pip install playwright` and Google Chrome). The release workflow runs them all.

## Build

Run `sh package-release dist`. To publish from this repository, update `VERSION` and `payload/VERSION` (CI checks they match) and push the matching `vX.Y.Z` git tag. The release workflow runs the tests, creates the archive with a one-line `SHA256SUMS`, the standalone updater and `install.sh` each with their own checksum file, and publishes them as stable release assets.

## Installation layout

Updates come only through the collection's installer (Updates > Plugins, or `sudo cockpit-plugins-update --only media-manager`). Since 2.8.0, `cockpit-media-manager-update` only installs release files that were already downloaded and checked (`install-local`); its own `check` and `install` commands are retired.

`install.sh` sets this up. To do it by hand, install the standalone `cockpit-media-manager-update` release asset at `/usr/local/sbin/cockpit-media-manager-update` (root-owned, mode 0755) after checking it with `sha256sum -c cockpit-media-manager-update.sha256`, then run it as an administrator with `install-local FOLDER` for release files you have already downloaded and checked. Releases are installed under `/opt/cockpit-media-manager/releases/<version>`, with `current` as the active version pointer. Link `/usr/local/share/cockpit/cockpit-media-manager`, `/usr/local/share/cockpit/disk-usage` and `/usr/local/share/cockpit/cockpit-plugins` to the folders of the same name under `current`, and each entry of `current/libexec` to the same name under `/usr/local/libexec`. The background services run `queue.py worker` and `audio-languages.py --worker` from `cockpit-disk-usage-queue`, `youtube.py scheduled` from `cockpit-youtube` and `tvshows.py scheduled` from `cockpit-disk-usage-queue` hourly, as the Cockpit user. The `cockpit-disk-usage` and `cockpit-disk-usage-encoder.py` helpers are retired stubs, kept only because installed updaters expect that file layout.

## Verifying a release

Every release file published from now on is signed by GitHub Actions with a build provenance attestation, which records the repository, workflow and commit that built it. Unlike `SHA256SUMS`, the signature is not stored in this repository, so it also shows the file came from this repository's own release workflow. With the [GitHub CLI](https://cli.github.com/):

```sh
gh attestation verify cockpit-media-manager.tar.gz --repo rzv1dk/cockpit-media-manager
```

Releases published before this change carry only their checksums.

## License

[Apache License 2.0](LICENSE)
