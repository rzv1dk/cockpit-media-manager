import argparse
import heapq
import json
import os
import re
import stat
import time
from collections import defaultdict
from pathlib import Path

import file_dates
import media
import site_config


def mount_points():
    with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as source:
        return {
            re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), line.split()[4])
            for line in source
        }


def fingerprint(info):
    return ":".join(str(value) for value in (
        info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
    ))


def scan(paths, limit, ranking, filters, progress=None):
    contains = filters.get("contains", "").casefold()
    extensions = {
        item.strip().lower().lstrip(".")
        for item in filters.get("extensions", "").split(",") if item.strip()
    }
    minimum = filters.get("min", 0)
    maximum = filters.get("max")
    view = filters.get("view", "all")
    # Only files added within the chosen number of days; absent or "all" means everything.
    earliest = file_dates.since(filters.get("added"))
    if minimum < 0 or (maximum is not None and maximum < minimum):
        raise ValueError("Invalid file size range.")
    excluded = mount_points()
    locations = {}
    skipped = []
    for path in paths:
        try:
            if not os.path.isabs(path):
                raise ValueError("Expected an absolute path.")
            root = os.path.realpath(path, strict=True)
            info = os.stat(root)
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("Expected a directory.")
            if root in locations:
                continue
            disk = os.statvfs(root)
            locations[root] = (info.st_dev, {
                "path": root,
                "disk_total": disk.f_blocks * disk.f_frsize,
                "disk_used": (disk.f_blocks - disk.f_bfree) * disk.f_frsize,
                "disk_available": disk.f_bavail * disk.f_frsize,
            })
        except (OSError, ValueError) as error:
            skipped.append({"path": path, "error": error.strerror if isinstance(error, OSError) else str(error)})

    # An explicitly selected nested folder is scanned separately from its parent.
    excluded.update(locations)
    errors = 0
    scanned = 0
    matched = 0
    top = []
    groups = defaultdict(list)
    candidates = []
    hard_links = set()

    def unreadable(_error):
        nonlocal errors
        errors += 1

    for folder, (root, (device, _)) in enumerate(locations.items(), 1):
        if progress:
            progress("walk", scanned, folder=folder, folders=len(locations), path=root)
        next_report = time.monotonic() + 0.5
        for directory, dirs, names, directory_fd in os.fwalk(root, onerror=unreadable):
            if progress and time.monotonic() >= next_report:
                progress("walk", scanned, folder=folder, folders=len(locations), path=root)
                next_report = time.monotonic() + 0.5
            if os.fstat(directory_fd).st_dev != device:
                dirs.clear()
                continue
            dirs[:] = [
                name for name in dirs
                if name != site_config.ROLLBACK_NAME and not name.startswith(site_config.STAGING_PREFIXES)
                and os.path.join(directory, name) not in excluded
                and not site_config.is_excluded(os.path.join(directory, name))
            ]
            for index, name in enumerate(names):
                if progress and index % 256 == 0 and time.monotonic() >= next_report:
                    progress("walk", scanned, folder=folder, folders=len(locations), path=root)
                    next_report = time.monotonic() + 0.5
                path = os.path.join(directory, name)
                if path in excluded:
                    continue
                try:
                    info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                except OSError as error:
                    unreadable(error)
                    continue
                if info.st_dev != device or not stat.S_ISREG(info.st_mode):
                    continue
                scanned += 1
                if view == "downloads" and (not site_config.in_downloads(path) or site_config.is_excluded(path)):
                    continue
                if contains and contains not in path.casefold():
                    continue
                if extensions and os.path.splitext(name)[1].lstrip(".").lower() not in extensions:
                    continue
                if info.st_size < minimum or (maximum is not None and info.st_size > maximum):
                    continue
                if info.st_nlink > 1:
                    identity = (device, info.st_ino)
                    if identity in hard_links:
                        continue
                    hard_links.add(identity)
                allocated = info.st_blocks * 512
                rank = info.st_size if ranking == "size" else allocated
                entry = (rank, path, info.st_size, allocated, fingerprint(info))
                if view == "duplicates":
                    # A group is listed when any version in it was added in the range, with its
                    # older versions alongside so they can be compared.
                    if Path(path).suffix.lower() in media.VIDEO:
                        groups[media.title(path).casefold()].append(
                            (entry, earliest is None or file_dates.recent(path, earliest, info)))
                    continue
                if view in {"h264", "hdr"} and Path(path).suffix.lower() not in media.VIDEO:
                    continue
                if earliest is not None and not file_dates.recent(path, earliest, info):
                    continue
                if view in {"h264", "hdr"}:
                    if view != "h264" or info.st_size >= 1024 ** 3:
                        candidates.append(entry)
                    continue
                matched += 1
                if len(top) < limit:
                    heapq.heappush(top, entry)
                elif entry > top[0]:
                    heapq.heapreplace(top, entry)

    probed = 0
    total = 0
    last_report = 0

    def inspect(path):
        nonlocal probed, last_report
        if progress and (not probed or time.monotonic() - last_report >= 0.5):
            progress("probe", probed, total=total, scanned=scanned)
            last_report = time.monotonic()
        details = media.inspect(path)
        probed += 1
        return details

    def when_added(path):
        try:
            return file_dates.added(path)
        except OSError:
            return None

    def describe(entry, details=None):
        _, path, size, allocated, identity = entry
        return {"path": path, "size": size, "allocated": allocated, "fingerprint": identity,
                "added": when_added(path),
                "title": media.title(path) if Path(path).suffix.lower() in media.VIDEO else Path(path).name,
                "media": details if details is not None else inspect(path)}

    results = []
    comparisons = []
    bounded = False
    if view == "duplicates":
        matches = sorted((sorted((entry for entry, _ in group), reverse=True) for group in groups.values()
                          if len(group) > 1 and any(recent for _, recent in group)),
                         key=lambda group: group[0], reverse=True)
        matched = len(matches)
        group_limit = min(10, max(2, limit))
        selected = matches[:limit]
        total = sum(min(len(group), group_limit) for group in selected)
        comparisons = [{"title": media.title(group[0][1]), "count": len(group),
                        "files": [describe(entry) for entry in group[:group_limit]]}
                       for group in selected]
    elif view in {"h264", "hdr"}:
        ordered = sorted(candidates, reverse=True)
        probe_limit = 1000
        total = min(len(ordered), probe_limit)
        bounded = len(ordered) > probe_limit
        for index, entry in enumerate(ordered[:probe_limit]):
            details = inspect(entry[1])
            if not details or "error" in details:
                errors += 1
                continue
            if view == "h264" and details["codec"] != "h264":
                continue
            if view == "hdr" and details["hdr"] in {"SDR", "Unspecified"}:
                continue
            results.append(describe(entry, details))
            if len(results) == limit:
                bounded = index + 1 < len(ordered)
                break
        matched = len(results)
    else:
        total = len(top)
        results = [describe(entry) for entry in sorted(top, reverse=True)]

    return {
        "locations": [summary for _, summary in locations.values()],
        "skipped": skipped,
        "scanned": scanned,
        "matched": matched,
        "errors": errors,
        "files": results,
        "comparisons": comparisons,
        "bounded": bounded,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("limit", type=int, choices=range(1, 101), metavar="1–100")
    parser.add_argument("ranking", choices=("size", "allocated"))
    parser.add_argument("--filters", type=json.loads, default={})
    parser.add_argument("--progress", action="store_true", help="stream progress and results as JSON lines")
    parser.add_argument("paths", nargs="+")
    args = parser.parse_args()

    def progress(stage, count, **fields):
        print(json.dumps({"stage": stage, "count": count, **fields}), flush=True)

    try:
        report = scan(args.paths, args.limit, args.ranking, args.filters, progress if args.progress else None)
        print(json.dumps({"report": report} if args.progress else report), flush=True)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
