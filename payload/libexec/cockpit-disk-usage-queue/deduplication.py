"""Find duplicate media for the Cockpit Deduplication page. Reads only; never changes files.

Reads one JSON request from standard input and writes JSON lines: progress updates
as {"progress": ...} and a final {"result": ...} or {"error": ...}.

Request: {"mode": "exact" | "title", "roots": [configured library or downloads
folders, or folders inside them] (optional, defaults to every library), "includeDownloads": bool, "minSize": bytes,
"added": 7 | 30 | 90 | 365 | "all" (optional, defaults to everything)}

"added" limits the result to groups with at least one copy added within that many days (see
file_dates.py): a new file that duplicates one you already had shows up with every copy, old ones
included. Each file carries its "added" time (seconds) and "recent": whether it is one of those copies.
Groups are only hashed when they hold a recent file.

exact: files with identical contents (same size, then SHA-256). Hard links to the
same file are reported once, because deleting one frees no space.
title: video files that look like the same movie (Title (Year)) or the same TV
episode (Show SxxEyy) in different files, for example two qualities.

When a qBittorrent connection is saved, files in a downloads folder that are part of a torrent
in its queue are marked "seeding" (looked up once per scan), and "seedingCheck" says whether
the lookup worked: "ok", "none" (no connection saved or no downloads files) or "failed".
"""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

import file_dates
import site_config

VIDEO = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".mpg", ".mpeg", ".ts", ".m2ts", ".webm", ".wmv", ".flv"}
TITLE_YEAR = re.compile(r"^(.+?)[ ._]*[(\[]?((?:19|20)\d{2})[)\]]?(?:\W|$)")
EPISODE = re.compile(r"(?i)(?<![a-z0-9])s(\d{1,2})[ ._-]*e(\d{1,3})(?!\d)")
CHUNK = 1024 * 1024
MAX_GROUPS = 2000
QBITTORRENT = Path(__file__).resolve().parents[1] / "qbittorrent-cockpit"


class Added:
    """When each file was added, looked up once, and whether it is within the chosen range
    (earliest None means everything, and no file is marked recent)."""

    def __init__(self, earliest):
        self.earliest = earliest
        self.times = {}

    def time(self, path, info):
        if path not in self.times:
            self.times[path] = file_dates.added(path, info)
        return self.times[path]

    def recent(self, path, info):
        return self.earliest is None or self.time(path, info) >= self.earliest

    def any_recent(self, files):
        return self.earliest is None or any(self.recent(path, info) for path, info in files)


def emit(data):
    print(json.dumps(data), flush=True)


def fingerprint(info):
    return ":".join(str(v) for v in (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))


def normal(text):
    text = re.sub(r"[._]+", " ", text)
    text = re.sub(r"[^\w ]+", " ", text.casefold())
    return " ".join(text.split())


def scan_roots(request):
    libraries = [str(lib[0]) for lib in site_config.LIBRARIES]
    configured = libraries + [str(p) for p in site_config.DOWNLOADS]
    roots = request.get("roots") or libraries + ([str(p) for p in site_config.DOWNLOADS]
                                                 if request.get("includeDownloads") else [])
    if not isinstance(roots, list) or any(not isinstance(r, str) for r in roots):
        raise ValueError("Choose one or more folders to scan.")
    checked = []
    for value in roots:
        root = Path(value)
        # A configured library or downloads folder, or a folder inside one (from Tree Size).
        parents = [Path(c) for c in configured if root == Path(c) or root.is_relative_to(c)]
        if not root.is_absolute() or not parents:
            raise ValueError(f"{value} is not a configured library or downloads folder, or a folder inside one. Add it in Settings.")
        try:
            real = root.resolve(strict=True)
        except (OSError, RuntimeError):
            raise ValueError(f"{value} is missing.") from None
        if real != root or not real.is_dir() or not any(site_config.available(p) for p in parents):
            raise ValueError(f"{value} is missing, empty or reached through a symbolic link.")
        if site_config.is_excluded(root):
            raise ValueError(f"{value} is an excluded folder.")
        checked.append(root)
    if not checked:
        raise ValueError("No libraries are configured. Add them in Settings.")
    return checked


def walk(roots, include_downloads, min_size, videos_only):
    seen_inodes = set()
    count, last = 0, time.monotonic()
    for root in roots:
        device = root.stat().st_dev
        for directory, folders, files in os.walk(root, onerror=None):
            folders[:] = sorted(f for f in folders
                                if not f.startswith(".") and not site_config.is_excluded(Path(directory, f))
                                and (include_downloads or not site_config.in_downloads(Path(directory, f))))
            if site_config.is_excluded(directory):
                folders[:] = []
                continue
            for name in files:
                if name.startswith("."):
                    continue
                path = Path(directory, name)
                if videos_only and path.suffix.casefold() not in VIDEO:
                    continue
                try:
                    info = path.lstat()
                except OSError:
                    continue
                if not stat.S_ISREG(info.st_mode) or info.st_dev != device or info.st_size < min_size:
                    continue
                if (info.st_dev, info.st_ino) in seen_inodes:
                    continue
                seen_inodes.add((info.st_dev, info.st_ino))
                count += 1
                if time.monotonic() - last > 0.5:
                    emit({"progress": f"Listed {count:,} files…"})
                    last = time.monotonic()
                yield path, info


def entry(path, info, root_of, added):
    return {"path": str(path), "size": info.st_size, "mtime": info.st_mtime_ns // 1_000_000_000,
            "added": int(added.time(path, info)), "recent": added.earliest is not None and added.recent(path, info),
            "fingerprint": fingerprint(info), "root": str(root_of(path)),
            "inDownloads": site_config.in_downloads(path), "seeding": False}


def digest(path, limit=None):
    h = hashlib.sha256()
    with open(path, "rb", buffering=0) as stream:
        remaining = limit
        while True:
            block = stream.read(CHUNK if remaining is None else min(CHUNK, remaining))
            if not block:
                break
            h.update(block)
            if remaining is not None:
                remaining -= len(block)
                if remaining <= 0:
                    break
    return h.hexdigest()


def edge_digest(path, size):
    """Hash the first and last megabyte: a cheap filter before the full hash."""
    h = hashlib.sha256()
    with open(path, "rb", buffering=0) as stream:
        h.update(stream.read(CHUNK))
        if size > 2 * CHUNK:
            stream.seek(size - CHUNK)
            h.update(stream.read(CHUNK))
    return h.hexdigest()


def exact(files, root_of, added):
    by_size = {}
    for path, info in files:
        by_size.setdefault(info.st_size, []).append((path, info))
    # Only sizes with a recently added file can make a group that is shown, so only those are hashed.
    candidates = [group for group in by_size.values() if len(group) > 1 and added.any_recent(group)]
    total = sum(len(g) for g in candidates)
    done, last, groups = 0, time.monotonic(), []
    for group in candidates:
        by_edge = {}
        for path, info in group:
            try:
                by_edge.setdefault(edge_digest(path, info.st_size), []).append((path, info))
            except OSError:
                pass
        for subgroup in (g for g in by_edge.values() if len(g) > 1 and added.any_recent(g)):
            by_hash = {}
            for path, info in subgroup:
                try:
                    by_hash.setdefault(digest(path), []).append((path, info))
                except OSError:
                    pass
                done += 1
                if time.monotonic() - last > 0.5:
                    emit({"progress": f"Comparing contents: {done:,} of {total:,} candidate files…"})
                    last = time.monotonic()
            for key, same in by_hash.items():
                if len(same) > 1 and added.any_recent(same):
                    groups.append({"key": key[:16], "label": same[0][0].name,
                                   "files": [entry(p, i, root_of, added) for p, i in same]})
    return groups


def identity(path):
    """Return a movie or episode identity for a video path, or None."""
    episode = EPISODE.search(path.stem)
    if episode:
        show = None
        library = site_config.library_of(path)
        if library and library[1] == "tvshows":
            relative = path.relative_to(library[0]).parts
            if len(relative) > 1:
                show = relative[0]
        show = show or path.stem[:episode.start()]
        match = TITLE_YEAR.match(show)
        name = normal(match[1] if match else show)
        if name:
            season, number = int(episode[1]), int(episode[2])
            return f"tv:{name}:{season}:{number}", f"{show.strip(' ._-')} S{season:02d}E{number:02d}"
        return None
    for candidate in (path.parent.name, path.stem):
        match = TITLE_YEAR.match(candidate)
        if match and normal(match[1]):
            return f"movie:{normal(match[1])}:{match[2]}", f"{match[1].strip(' ._-').replace('.', ' ')} ({match[2]})"
    return None


def titles(files, root_of, added):
    groups = {}
    for path, info in files:
        found = identity(path)
        if found:
            key, label = found
            groups.setdefault(key, (label, []))[1].append((path, info))
    return [{"key": key, "label": label, "files": [entry(p, i, root_of, added) for p, i in same]}
            for key, (label, same) in groups.items() if len(same) > 1 and added.any_recent(same)]


def torrent_files(helper=QBITTORRENT):
    """Every file in qBittorrent's queue, read with the connection saved on the qBittorrent page, or
    None when no connection is saved. Raises ValueError when the queue cannot be read in full.
    The delete helper uses this too, so a copy that is still seeding is never deleted."""
    revision = None

    def request(payload):
        response = subprocess.run([sys.executable, "-I", str(helper), "--cockpit"],
                                  input=json.dumps({**payload, "revision": revision}) + "\n", text=True,
                                  capture_output=True, check=True, timeout=76)
        result = json.loads(response.stdout)
        if not isinstance(result, dict) or "error" in result:
            raise ValueError("qBittorrent did not return a complete queue.")
        return result

    connection = request({"action": "connection"})
    if not connection.get("configured"):
        return None
    revision = connection["revision"]

    def snapshot():
        return {row["hash"]: row["save_path"] for row in request({"action": "overview"})["torrents"]}

    def files_of(item):
        key, save = item
        detail = request({"action": "details", "hash": key})
        if detail["torrent"]["save_path"] != save:
            raise ValueError("qBittorrent file paths could not be verified.")
        if not detail["files"] and detail["torrent"].get("has_metadata") is not False:
            raise ValueError("qBittorrent file paths could not be verified.")
        found = set()
        for file in detail["files"]:  # none yet for a magnet link still fetching its metadata
            name = Path(file["name"])
            if not Path(save).is_absolute() or name.is_absolute() or ".." in name.parts:
                raise ValueError("qBittorrent reported an unexpected path.")
            path = (Path(save) / name).resolve()
            # An unfinished file may carry qBittorrent's .!qB suffix.
            found.update((path, path.with_name(path.name + ".!qB")))
        return found

    before = snapshot()
    contents = set()
    for item in before.items():
        contents.update(files_of(item))
    if before != snapshot():
        raise ValueError("The qBittorrent queue changed during lookup.")
    return contents


def mark_seeding(groups):
    """Mark downloads files that are in qBittorrent's queue, with one lookup; return how the check went."""
    downloads = [f for g in groups for f in g["files"] if f["inDownloads"]]
    if not downloads:
        return "none"
    emit({"progress": "Checking which downloads are still in qBittorrent…"})
    try:
        queued = torrent_files()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        return "failed"
    if queued is None:
        return "none"
    for f in downloads:
        f["seeding"] = Path(f["path"]) in queued
    return "ok"


def suggest(group, mode):
    """Mark one file to keep: largest for titles; outside downloads, then added first, for exact copies."""
    files = group["files"]
    if mode == "title":
        keep = max(files, key=lambda f: (not f["inDownloads"], f["size"], -f["added"]))
    else:
        keep = min(files, key=lambda f: (f["inDownloads"], f["added"], len(f["path"])))
    for f in files:
        f["keep"] = f is keep
    group["reclaimable"] = sum(f["size"] for f in files if not f["keep"])
    files.sort(key=lambda f: (not f["keep"], f["path"]))
    return group


def main(request):
    mode = request.get("mode")
    if mode not in ("exact", "title"):
        raise ValueError("Choose identical files or same title.")
    roots = scan_roots(request)
    min_size = request.get("minSize", 1024 * 1024)
    if not isinstance(min_size, int) or min_size < 1:
        raise ValueError("Minimum size must be a positive number of bytes.")
    choice = file_dates.days(request.get("added"))
    added = Added(file_dates.since(choice))
    def root_of(path):
        return max((r for r in roots if path.is_relative_to(r)), key=lambda r: len(r.parts))
    include = bool(request.get("includeDownloads")) or any(site_config.in_downloads(root) for root in roots)
    files = list(walk(roots, include, min_size, mode == "title"))
    emit({"progress": f"Listed {len(files):,} files. Looking for duplicates…"})
    groups = exact(files, root_of, added) if mode == "exact" else titles(files, root_of, added)
    groups = sorted((suggest(g, mode) for g in groups), key=lambda g: -g["reclaimable"])
    seeding = mark_seeding(groups[:MAX_GROUPS])
    return {"mode": mode, "added": choice, "scanned": len(files), "roots": [str(r) for r in roots],
            "groups": groups[:MAX_GROUPS], "truncated": len(groups) > MAX_GROUPS, "seedingCheck": seeding,
            "reclaimable": sum(g["reclaimable"] for g in groups)}


if __name__ == "__main__":
    try:
        line = sys.stdin.buffer.readline(65537)
        if len(line) > 65536:
            raise ValueError("Request too large.")
        request = json.loads(line)
        if not isinstance(request, dict):
            raise ValueError("Invalid request.")
        emit({"result": main(request)})
    except (OSError, ValueError, KeyError, TypeError) as error:
        emit({"error": str(error)})
