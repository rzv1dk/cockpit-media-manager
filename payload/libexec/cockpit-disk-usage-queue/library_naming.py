#!/usr/bin/env python3
"""Preview or apply movie and TV file and folder naming changes."""

import argparse
from collections import Counter
from datetime import date
import getpass
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess  # noqa: F401  (tests reach it through here)
import sys
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

import site_config
from site_config import PATH_MAP

# Everything the other modules and the tests use from the two halves, under this module's name as before.
from naming_core import (  # noqa: F401
    VIDEO_EXTENSIONS, SIDECAR_EXTENSIONS, EPISODE_NUMBER, EPISODE_TITLE, TITLE_FOLDER, EXTRA_WORDS, EXTRA_FOLDERS,
    SUBTITLE_EXTENSIONS, SEASON_FOLDER, RELEASE_ARCHIVE, VIDEO_CODECS, AUDIO_CODECS, Move, ignored, inventory,
    EMBY_PAGE_LIMIT, emby_items, clean_title, title_words, organized_movie_title, naming_title, DEFAULT_TAG,
    identity, emby_names, ffprobe_command, is_picture, media_facts, technical, sidecar_owners, file_fingerprint,
    sidecar_name, release_season, layout_fingerprint, release_leftover, canonical_episode, plan)
from naming_apply import (  # noqa: F401
    folder_fingerprint, fingerprint_for, apply_group, no_replace_renamer, APPLIED_INDEX, APPLIED_LIMIT, JOURNAL_ID,
    journal_folder, applied_renames, remember_applied, open_journal, write_journal, RELOCATE, folder_owner,
    make_folder, missing_folders, emptied_folders, apply_relocation, relocation_entry, check_relocation,
    undo_relocation, undo, rename_folder)


DOWNLOAD_EPISODE = re.compile(r"(?i)(?<![a-z0-9])S(\d{2})[ ._-]*E(\d{2})(?!\d|[ ._-]*E\d)")


def rename_downloaded_tv(root, report, qb_url, apply, command, journal_path):
    if not site_config.in_downloads(root) or root in site_config.DOWNLOADS:
        raise ValueError("--finished-tv requires a TV folder inside a configured downloads folder")
    token = sys.stdin.readline().strip()
    if not token:
        raise ValueError("provide the qBittorrent API key on stdin")
    server = urlsplit(qb_url)
    if server.scheme not in {"http", "https"} or not server.hostname or server.username or server.query:
        raise ValueError("invalid qBittorrent URL")

    def qb(route, data=None):
        request = Request(qb_url.rstrip("/") + "/api/v2/" + route,
                          data=urlencode(data).encode() if data is not None else None,
                          headers={"Authorization": f"Bearer {token}", "Referer": qb_url.rstrip("/") + "/"})
        with urlopen(request, timeout=12) as response:
            return response.read()

    def match_title(text):
        return "".join(title_words(text.replace("&", " and ").replace("_", " "))).removeprefix("the")

    catalogue = {}
    label = None
    for line in report.read_text().splitlines():
        if match := re.fullmatch(r"(.+): \d+ numbered episodes", line):
            label = match[1]
        elif label and (match := re.search(r"^  Catalogue: .*https://www\.tvmaze\.com/shows/(\d+)", line)):
            catalogue[match_title(label)] = int(match[1])
    if match_title("Fallout (2023)") in catalogue:
        catalogue[match_title("Fallout (2024)")] = catalogue[match_title("Fallout (2023)")]
    episodes = {}
    payloads = {}
    protected = set()
    for torrent in json.loads(qb("torrents/info")):
        save = Path(torrent["save_path"])
        if not save.is_absolute() or not (save.is_relative_to(root) or root.is_relative_to(save)):
            continue
        content = Path(torrent["content_path"])
        if content.is_absolute():
            protected.add(content)
        torrent_id = torrent["hash"]
        complete = (torrent["progress"] == 1 and torrent["amount_left"] == 0 and
                    torrent["completion_on"] > 0 and torrent["state"] in
                    {"stoppedUP", "pausedUP", "uploading", "stalledUP", "queuedUP", "forcedUP"})
        for entry in json.loads(qb("torrents/files?" + urlencode({"hash": torrent_id}))):
            rel = Path(entry["name"])
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError("unsafe path in qBittorrent list")
            path = save / rel
            if path in payloads:
                complete_entry = False
            else:
                complete_entry = complete and entry["progress"] == 1 and entry["priority"] > 0
            payloads[path] = (torrent_id, save, entry["name"], entry["size"], complete_entry)

    def move_tracked(moves):
        completed = []
        try:
            for move in moves:
                torrent_id, save, old, size, _ = payloads[move.source]
                new = str(move.target.relative_to(save))
                files = json.loads(qb("torrents/files?" + urlencode({"hash": torrent_id})))
                if (not any(f["name"] == old and f["size"] == size and f["progress"] == 1 for f in files)
                        or file_fingerprint(move.source) != move.fingerprint
                        or os.path.lexists(move.target)):
                    raise ValueError("file changed or target appeared")
                qb("torrents/renameFile", {"hash": torrent_id, "oldPath": old, "newPath": new})
                completed.append((torrent_id, old, new))
                files = json.loads(qb("torrents/files?" + urlencode({"hash": torrent_id})))
                if not any(f["name"] == new and f["size"] == size and f["progress"] == 1 for f in files):
                    raise RuntimeError("qBittorrent did not confirm the renamed file")
                if not move.target.is_file() or move.target.stat().st_size != size:
                    raise RuntimeError("renamed file not visible at the final path")
        except BaseException:
            for torrent_id, old, new in reversed(completed):
                qb("torrents/renameFile", {"hash": torrent_id, "oldPath": new, "newPath": old})
            raise

    if command[1]:
        ffmpeg = str(command[1] / "bin/ffmpeg")
    else:
        ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ValueError("FFmpeg is required to verify finished videos")
    journal = None
    count = failures = 0
    try:
        for videos, sidecars in inventory(root):
            owners, ambiguous = sidecar_owners(videos, sidecars)
            for source in videos:
                try:
                    parts = source.relative_to(root).parts
                    if len(parts) < 3 or any(EXTRA_WORDS.search(part) or part.casefold() in EXTRA_FOLDERS for part in parts):
                        continue
                    show = parts[0]
                    if not TITLE_FOLDER.fullmatch(show) or canonical_episode(source):
                        continue
                    show_id = catalogue.get(match_title(show))
                    matches = list(DOWNLOAD_EPISODE.finditer(source.stem))
                    if not show_id or len(matches) != 1 or source in ambiguous:
                        continue
                    match = matches[0]
                    season, number = map(int, match.groups())
                    for folder in parts[1:-1]:
                        if (match_folder := SEASON_FOLDER.fullmatch(folder)) and int(match_folder[1]) != season:
                            raise ValueError("filename and season folder disagree")
                    prefix = re.sub(r"\b(?:19|20)\d{2}\b", "", source.stem[:match.start()])
                    show_title = re.sub(r" \(\d{4}\)$", "", show)
                    if match_title(prefix) != match_title(show_title):
                        continue
                    tracked = payloads.get(source)
                    if ((tracked and not tracked[4]) or
                            (not tracked and any(source.is_relative_to(path) for path in protected))):
                        continue
                    if show_id not in episodes:
                        with urlopen(f"https://api.tvmaze.com/shows/{show_id}/episodes", timeout=12) as response:
                            episodes[show_id] = {
                                (item["season"], item["number"]): item
                                for item in json.load(response)
                            }
                    item = episodes[show_id].get((season, number))
                    if not item or not item.get("airdate"):
                        continue
                    if date.fromisoformat(item["airdate"]) > date.today():
                        continue
                    before = file_fingerprint(source)
                    if tracked and before[2] != tracked[3]:
                        continue
                    tag = technical(source, before[2], command)
                    checked = subprocess.run(
                        [ffmpeg, "-nostdin", "-v", "error", "-xerror", "-threads", "1",
                         "-sseof", "-45", "-i", str(source), "-t", "2", "-map", "0:v:0",
                         "-map", "0:a:0", "-f", "null", "-"],
                        cwd=command[1], capture_output=True, timeout=25)
                    if checked.returncode or checked.stderr or before != file_fingerprint(source):
                        raise ValueError("late audio/video sample did not pass")
                    target = source.with_name(f"{show} - S{season:02d}E{number:02d} - {clean_title(item['name'])} - {tag}{source.suffix}")
                    moves = [Move(source, target, before)]
                    for sidecar, prefix, tail in owners[source]:
                        moves.append(Move(sidecar, target.with_name(sidecar_name(sidecar, target, prefix, tail)),
                                          file_fingerprint(sidecar)))
                    if any(ignored(move.source.parent) or os.path.lexists(move.target) or
                           len(os.fsencode(move.target.name)) > 255 for move in moves):
                        raise ValueError("destination exists or name is too long")
                    if len({move.target for move in moves}) != len(moves):
                        raise ValueError("sidecar destinations collide")
                    if tracked and any(
                        (entry := payloads.get(move.source)) is None or entry[0] != tracked[0]
                        or not entry[4] or entry[3] != move.fingerprint[2] for move in moves
                    ):
                        raise ValueError("companion file is not complete and tracked by the same torrent")
                    if apply and tracked:
                        move_tracked(moves)
                    elif apply:
                        if journal is None:
                            journal = open_journal(root, journal_path)
                            print(f"Undo journal: {journal.name}", flush=True)
                        write_journal(journal, [[str(m.source), str(m.target), m.fingerprint] for m in moves])
                        apply_group(moves, no_replace_renamer())
                    for move in moves:
                        print(f"{'RENAMED' if apply else 'WOULD RENAME'} {move.source} -> {move.target}", flush=True)
                    count += 1
                except (OSError, ValueError, RuntimeError, KeyError, subprocess.TimeoutExpired) as error:
                    print(f"SKIP {source}: {error}", flush=True)
                    failures += 1
    finally:
        if journal:
            journal.close()
    print(f"{count} finished TV videos {'renamed' if apply else 'would be renamed'}; {failures} need review.")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, nargs="?", help="local directory to scan recursively")
    parser.add_argument("--emby-url", default=os.getenv("EMBY_URL"), help="Emby server URL (or set EMBY_URL)")
    parser.add_argument("--map-path", nargs=2, action="append", metavar=("EMBY_ROOT", "LOCAL_ROOT"),
                        help="override the configured path mappings; repeat as needed")
    parser.add_argument("--ffprobe", help="override the ffprobe executable")
    parser.add_argument("--apply", action="store_true", help="perform the renames (Linux only)")
    parser.add_argument("--flatten-tv", action="store_true",
                         help="move episodes out of release folders directly into their season folder")
    parser.add_argument("--folder-name", metavar="NAME",
                        help="rename the supplied folder itself to this name without changing its contents")
    parser.add_argument("--finished-tv", type=Path, metavar="CATALOGUE_LOG",
                        help="name completed TV downloads using TVmaze; read qBittorrent API key from stdin")
    parser.add_argument("--qb-url", help="qBittorrent Web UI URL, required with --finished-tv")
    parser.add_argument("--reviewed-preview", type=Path,
                        help="limit renames to source/destination pairs listed in this dry-run log")
    parser.add_argument("--journal", type=Path, help="write the apply journal to a new file at this path")
    parser.add_argument("--undo", type=Path, metavar="JOURNAL",
                        help="preview restoring names from a journal; add --apply to restore")
    args = parser.parse_args()
    if args.undo:
        if args.root or args.journal or args.reviewed_preview or args.flatten_tv or args.folder_name is not None or args.finished_tv:
            parser.error("--undo cannot be combined with a scan root or scan options")
        try:
            return undo(args.undo, args.apply)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
    if not args.root:
        parser.error("provide a media directory or --undo JOURNAL")
    if args.journal and not args.apply:
        parser.error("--journal requires --apply")
    root = Path(os.path.abspath(args.root))
    if not root.is_dir():
        parser.error(f"directory does not exist: {root}")
    journal = None
    try:
        if args.finished_tv:
            if args.folder_name is not None or args.flatten_tv or args.reviewed_preview:
                parser.error("--finished-tv cannot be combined with other naming modes")
            if not args.qb_url:
                parser.error("--finished-tv needs --qb-url, the qBittorrent Web UI URL")
            return rename_downloaded_tv(root, args.finished_tv, args.qb_url, args.apply,
                                        ffprobe_command(args.ffprobe), args.journal)
        if args.folder_name is not None:
            if args.flatten_tv or args.reviewed_preview:
                parser.error("--folder-name cannot be combined with --flatten-tv or --reviewed-preview")
            rename_folder(root, args.folder_name, args.apply, args.journal)
            return 0
        if excluded := ignored(root):
            print(f"IGNORE {excluded}")
            return 0
        inventories = list(inventory(root))
        if not inventories:
            print("No eligible video files found.")
            return 0
        command = ffprobe_command(args.ffprobe)
        defaults = [(remote, remote if Path(remote).is_dir() else local) for remote, local in PATH_MAP]
        mappings = [(Path(remote), Path(local)) for remote, local in args.map_path or defaults]
        if any(not remote.is_absolute() or not local.is_absolute() for remote, local in mappings):
            parser.error("--map-path requires two absolute paths")
        mappings.sort(key=lambda pair: len(pair[0].parts), reverse=True)
        wanted = {path for videos, _ in inventories for path in videos
                  if not organized_movie_title(path) and not
                  (args.flatten_tv and path.parent != root and release_season(path.parent)
                   and canonical_episode(path))}
        names = {}
        if wanted:
            if not args.emby_url:
                parser.error("set --emby-url or EMBY_URL to the Emby server")
            token = os.getenv("EMBY_API_KEY")
            if not token and sys.stdin.isatty():
                token = getpass.getpass("Emby API key: ")
            if not token:
                parser.error("set EMBY_API_KEY or run interactively to enter an Emby API key")
            names = emby_names(list(emby_items(args.emby_url, token)), wanted, mappings)
        groups = list(plan(inventories, names, command, root if args.flatten_tv else None))
        targets = Counter(move.target for group in groups for move in group)
        reviewed = None
        if args.reviewed_preview:
            with args.reviewed_preview.open() as report:
                reviewed = {line.rstrip("\n").removeprefix("WOULD RENAME ")
                            for line in report if line.startswith("WOULD RENAME ")}
        rename = no_replace_renamer() if args.apply and groups else None
        count = 0
        sidecar_count = 0
        release_count = 0
        failed = 0
        for moves in groups:
            pairs = [f"{move.source} -> {move.target}" for move in moves]
            if reviewed is not None and any(pair not in reviewed for pair in pairs):
                print(f"SKIP {moves[0].source}: rename group differs from the reviewed preview")
                continue
            collision = next((move.target for move in moves
                              if targets[move.target] > 1 or os.path.lexists(move.target)), None)
            if collision:
                print(f"SKIP {moves[0].source}: destination collision at {collision}")
                continue
            if rename:
                if journal is None:
                    journal = open_journal(root, args.journal, version=2 if args.flatten_tv else 1)
                    print(f"Undo journal: {journal.name}", flush=True)
                write_journal(journal, [[str(move.source), str(move.target), move.fingerprint]
                                        for move in moves])
                try:
                    if len(moves[-1].fingerprint) == 2:
                        archive = root / RELEASE_ARCHIVE
                        if excluded := ignored(archive):
                            raise ValueError(f"excluded by {excluded}")
                        archive.mkdir(mode=0o700, exist_ok=True)
                    apply_group(moves, rename)
                except (OSError, ValueError) as exc:
                    print(f"FAILED {moves[0].source}: {exc}", file=sys.stderr)
                    failed += 1
                    continue
            for pair in pairs:
                print(f"{'RENAMED' if rename else 'WOULD RENAME'} {pair}", flush=True)
            count += sum(move.source.suffix.lower() in VIDEO_EXTENSIONS for move in moves)
            sidecar_count += sum(len(move.fingerprint) == 5 and move.source.suffix.lower() not in VIDEO_EXTENSIONS
                                 for move in moves)
            release_count += sum(len(move.fingerprint) == 2 for move in moves)
        if args.flatten_tv:
            print(f"{release_count} release folder(s) {'archived' if args.apply else 'would be archived'}.")
        print(f"{sidecar_count} sidecar(s) {'renamed' if args.apply else 'would be renamed'}.")
        print(f"{count} video(s) {'renamed' if args.apply else 'would be renamed'}; {failed} failed.")
        return int(bool(failed))
    except (OSError, ValueError, RuntimeError, KeyError, AttributeError, http.client.HTTPException) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        if journal is not None:
            journal.close()


if __name__ == "__main__":
    sys.exit(main())
