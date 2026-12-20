#!/usr/bin/python3
"""Tree Size "Added" filter tests on temporary files: creation times are simulated, and
nothing outside a temporary folder is read or changed."""
import os
import sys
import tempfile
import time
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))
import file_dates  # noqa: E402
import site_config  # noqa: E402
import tree_size  # noqa: E402

DAY = 86400
now = time.time()

with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    movies, downloads = base / "Movies", base / "incoming"
    ages = {}  # path -> days since the file was added

    def put(relative, size, age):
        path = movies / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        ages[str(path)] = age
        return path

    put("New (2026)/New (2026).mkv", 50_000, 2)
    put("New (2026)/extras/Trailer.mkv", 4_000, 20)
    put("New (2026)/New (2026).srt", 300, 200)
    put("Month (2025)/Month (2025).mkv", 30_000, 25)
    put("Old (1999)/Old (1999).mkv", 90_000, 800)
    put("Old (1999)/extras/Making of.mkv", 7_000, 400)
    renamed = put("Season (2024)/Episode 1.mkv", 10_000, 60)
    (movies / "Empty").mkdir()
    os.link(movies / "New (2026)/New (2026).mkv", movies / "New (2026)/hardlink.mkv")
    ages[str(movies / "New (2026)/hardlink.mkv")] = 2
    downloads.mkdir()

    birth_calls = []

    def birth_time(path):
        birth_calls.append(path)
        return now - ages[path] * DAY if path in ages else None

    file_dates.birth_time = birth_time
    site_config._apply(site_config.parse({
        "libraries": [{"name": "Movies", "type": "movies", "path": str(movies)}], "downloads": [str(downloads)]}))
    site_config.LOAD_ERROR = None

    def scan(**request):
        return tree_size.main({"action": "scan", "path": str(movies), "depth": 3, **request})

    def child(node, name):
        return next((c for c in node.get("children", []) if c["name"] == name), None)

    # Everything: every file counts and creation times are never looked up.
    everything_total = 50_000 + 4_000 + 300 + 30_000 + 90_000 + 7_000 + 10_000
    for request in ({}, {"added": None}, {"added": "all"}, {"added": ""}):
        result = scan(**request)
        tree = result["tree"]
        assert result["added"] is None, request
        assert tree["size"] == everything_total and tree["files"] == 8, (request, tree["size"], tree["files"])
        assert child(tree, "Empty") is not None, "empty folders are shown for everything"
    assert birth_calls == [], "no creation times are read without a range"

    # Last 7 days: only the new film counts; its old subtitle and 20-day-old trailer don't.
    result = scan(added=7)
    tree = result["tree"]
    assert result["added"] == 7
    assert tree["size"] == 50_000 and tree["files"] == 2, (tree["size"], tree["files"])  # hard link counted once
    assert [c["name"] for c in tree["children"]] == ["New (2026)"], tree["children"]
    new = child(tree, "New (2026)")
    assert new["folders"] == 0 and child(new, "extras") is None, "folders with nothing recent are left out"
    assert [(c["type"], c["size"]) for c in new["children"]] == [("file", 50_000)], new["children"]
    assert tree["folders"] == 1
    assert birth_calls, "creation times are read with a range"

    # Last 30 days: the trailer and the 25-day-old film join in.
    tree = scan(added=30)["tree"]
    assert tree["size"] == 50_000 + 4_000 + 30_000 and tree["files"] == 4
    assert [c["name"] for c in tree["children"]] == ["New (2026)", "Month (2025)"]
    assert child(child(tree, "New (2026)"), "extras")["size"] == 4_000
    assert sum(c["size"] for c in child(tree, "New (2026)")["children"]) == child(tree, "New (2026)")["size"]

    # Last 90 days and last year.
    assert scan(added=90)["tree"]["size"] == 50_000 + 4_000 + 30_000 + 10_000
    tree = scan(added=365)["tree"]
    assert tree["size"] == 50_000 + 4_000 + 300 + 30_000 + 10_000 and tree["files"] == 6
    assert child(tree, "Old (1999)") is None and child(tree, "Empty") is None

    # A renamed file keeps its creation time, so it isn't newly added.
    moved = renamed.with_name("Severance S01E01.mkv")
    renamed.rename(moved)
    ages[str(moved)] = ages.pop(str(renamed))
    assert child(scan(added=30)["tree"], "Season (2024)") is None

    # Where the filesystem has no creation time, the modification time is used.
    file_dates.birth_time = lambda path: None
    old = movies / "Old (1999)/Old (1999).mkv"
    os.utime(old, (now - 3 * DAY, now - 3 * DAY))
    for path in movies.rglob("*"):
        if path.is_file() and path != old:
            os.utime(path, (now - 500 * DAY, now - 500 * DAY))
    tree = scan(added=7)["tree"]
    assert tree["size"] == 90_000 and [c["name"] for c in tree["children"]] == ["Old (1999)"]

    # Nothing in the range: an empty tree, not an error.
    tree = tree_size.main({"action": "scan", "path": str(movies / "Month (2025)"), "added": 7})["tree"]
    assert tree["size"] == 0 and tree["files"] == 0 and tree["children"] == []

    for bad in (1, 14, "30", 30.0, True, [], {}):
        try:
            scan(added=bad)
        except ValueError as error:
            assert "Added" in str(error), (bad, error)
        else:
            raise AssertionError(f"added {bad!r} was accepted")

print("Tree Size Added filter: ranges, folders left out, hard links, renames, modification time fallback and checks passed.")
