"""Folder sizes for the Cockpit Tree Size page. Reads only; never changes files.

Reads one JSON request from standard input and writes JSON lines: progress updates
as {"progress": {"files": N, "folders": N}} and a final {"result": ...} or {"error": ...}.

{"action": "roots"} lists the configured library and downloads folders with the space
used and free on their filesystems.
{"action": "scan", "path": FOLDER, "depth": 1-6} measures FOLDER, which must be a
configured library or downloads folder or a folder inside one. The reply is a tree of
folders and files to the requested depth, largest first; small entries in a folder
are grouped as one "smaller items" entry. Sizes are file sizes in bytes. Hard links
are counted once, symbolic links are not followed, and other filesystems mounted
inside the folder are not entered.
An optional "added" of 7, 30, 90 or 365 counts only files added within that many days
(creation time, else modification time; see file_dates.py): folders keep their place
but only those files' bytes count, and folders with none are left out. Absent, null or
"all" counts everything.
"""

import json
import os
from pathlib import Path
import stat
import sys
import time

# Run with python3 -I, which leaves this folder off the import path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import file_dates  # noqa: E402
import site_config  # noqa: E402

MAX_CHILDREN = 40  # entries shown per folder; the rest are grouped
MIN_SHARE = 0.002  # entries under 0.2% of their folder are grouped too


class Node:
    __slots__ = ("name", "size", "files", "folders", "dirs", "top", "rest", "rest_count", "error", "mount")

    def __init__(self, name):
        self.name = name
        self.size = self.files = self.folders = self.rest = self.rest_count = 0
        self.dirs, self.top, self.error, self.mount = [], [], None, False


def configured_roots():
    roots = [(name, str(path), "tvshows" if kind == "tvshows" else "movies") for path, kind, name in site_config.LIBRARIES]
    roots += [("Downloads", str(path), "downloads") for path in site_config.DOWNLOADS]
    return roots


def allowed(path):
    try:
        resolved = Path(path).resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise ValueError(f"{path} is not available.") from error
    if not resolved.is_dir():
        raise ValueError(f"{path} is not a folder.")
    for _name, root, _kind in configured_roots():
        root = Path(root).resolve()
        if resolved == root or resolved.is_relative_to(root):
            return resolved
    raise ValueError("Choose a library or downloads folder from Settings, or a folder inside one.")


class Scanner:
    def __init__(self, earliest=None):
        self.earliest = earliest  # count only files added at or after this time; None counts all
        self.seen = set()
        self.files = self.folders = 0
        self.last = 0.0

    def progress(self):
        now = time.monotonic()
        if now - self.last >= 0.5:
            self.last = now
            print(json.dumps({"progress": {"files": self.files, "folders": self.folders}}), flush=True)

    def scan(self, path, name, device):
        node = Node(name)
        self.folders += 1
        try:
            entries = list(os.scandir(path))
        except OSError as error:
            node.error = "no access" if isinstance(error, PermissionError) else (error.strerror or "unreadable")
            return node
        sizes = []
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISDIR(info.st_mode):
                if info.st_dev != device:
                    child = Node(entry.name)
                    child.mount = True
                else:
                    try:
                        child = self.scan(entry.path, entry.name, device)
                    except RecursionError:
                        child = Node(entry.name)
                        child.error = "too deep"
                if self.earliest is not None and not child.files and not child.error and not child.mount:
                    continue  # nothing added in the range
                node.dirs.append(child)
                node.size += child.size
                node.files += child.files
                node.folders += 1 + child.folders
            elif stat.S_ISREG(info.st_mode):
                self.files += 1
                if self.earliest is not None and not file_dates.recent(entry.path, self.earliest, info):
                    continue
                node.files += 1
                if info.st_nlink > 1:
                    key = (info.st_dev, info.st_ino)
                    if key in self.seen:
                        continue
                    self.seen.add(key)
                node.size += info.st_size
                sizes.append((info.st_size, entry.name))
        # Keep only the largest files per folder in memory; the rest are a total.
        sizes.sort(reverse=True)
        node.top = sizes[:MAX_CHILDREN]
        node.rest = sum(size for size, _ in sizes[MAX_CHILDREN:])
        node.rest_count = max(0, len(sizes) - MAX_CHILDREN)
        self.progress()
        return node


def emit(node, path, depth):
    out = {"name": node.name, "path": str(path), "type": "folder", "size": node.size,
           "files": node.files, "folders": node.folders}
    if node.error:
        out["error"] = node.error
    if node.mount:
        out["error"] = "other filesystem"
    if depth <= 0:
        out["more"] = bool(node.dirs or node.top)
        return out
    entries = [("folder", child.size, child) for child in node.dirs]
    entries += [("file", size, name) for size, name in node.top]
    entries.sort(key=lambda item: item[1], reverse=True)
    children, other, other_count = [], node.rest, node.rest_count
    for index, (kind, size, item) in enumerate(entries):
        if index >= MAX_CHILDREN or (node.size and size < node.size * MIN_SHARE and index >= 8):
            other += size
            other_count += 1
        elif kind == "folder":
            children.append(emit(item, path / item.name, depth - 1))
        else:
            children.append({"name": item, "path": str(path / item), "type": "file", "size": size})
    if other_count:
        children.append({"name": f"{other_count:,} smaller items", "type": "other", "size": other, "count": other_count})
    out["children"] = children
    return out


def filesystem(path):
    try:
        info = os.statvfs(path)
    except OSError:
        return None
    return {"size": info.f_blocks * info.f_frsize, "free": info.f_bavail * info.f_frsize}


def main(request):
    if site_config.LOAD_ERROR:
        raise ValueError(f"The Media Manager settings are invalid: {site_config.LOAD_ERROR}")
    action = request.get("action")
    if action == "roots":
        return {"roots": [{"name": name, "path": path, "kind": kind, "available": Path(path).is_dir(),
                           "filesystem": filesystem(path)} for name, path, kind in configured_roots()]}
    if action != "scan":
        raise ValueError("Unknown action.")
    path = request.get("path")
    if not isinstance(path, str) or not path.startswith("/") or len(path) > 4096:
        raise ValueError("Choose a folder to measure.")
    depth = request.get("depth", 4)
    if not isinstance(depth, int) or not 1 <= depth <= 6:
        raise ValueError("The depth must be from 1 to 6.")
    added = file_dates.days(request.get("added"))
    folder = allowed(path)
    scanner = Scanner(file_dates.since(added))
    started = time.monotonic()
    node = scanner.scan(str(folder), folder.name or str(folder), folder.stat().st_dev)
    tree = emit(node, folder, depth)
    tree["name"] = folder.name or str(folder)
    return {"tree": tree, "added": added, "filesystem": filesystem(folder), "seconds": round(time.monotonic() - started, 1)}


if __name__ == "__main__":
    sys.setrecursionlimit(5000)
    try:
        request = json.loads(sys.stdin.readline(64 * 1024) or "{}")
        if not isinstance(request, dict):
            raise ValueError("Expected a JSON object.")
        print(json.dumps({"result": main(request)}), flush=True)
    except (OSError, ValueError) as error:
        print(json.dumps({"error": str(error)}), flush=True)
