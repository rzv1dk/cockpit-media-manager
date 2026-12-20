#!/usr/bin/python3
"""Deduplication's "Added" filter, on temporary files with chosen creation times: a group is shown when
at least one copy was added within the range, it still lists every copy, and sizes with no recent file
are never hashed. Nothing outside a temporary folder is read or changed."""
import io
import os
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))
import file_dates  # noqa: E402
import site_config  # noqa: E402
import deduplication as dedup  # noqa: E402

DAY = 86400
NOW = time.time()

with tempfile.TemporaryDirectory() as folder:
    media = Path(folder).resolve() / "media"
    for sub in ("movies/Arrival (2016)", "movies/Dune (2021)", "tvshows/Severance/Season 1", "downloads"):
        (media / sub).mkdir(parents=True)
    # name: (contents, days since it was added)
    files = {
        "movies/Arrival (2016)/Arrival (2016) - 1080p.mkv": (b"a" * 5000, 400),  # an old copy...
        "movies/arrival copy.mkv": (b"a" * 5000, 2),                             # ...and a new one of it
        "movies/old one.mkv": (b"o" * 6000, 200),                                 # two old copies only
        "movies/old two.mkv": (b"o" * 6000, 100),
        "movies/fresh.mkv": (b"f" * 7000, 1),                                     # same size, different contents
        "movies/stale.mkv": (b"g" * 7000, 300),
        "movies/month.mkv": (b"m" * 8000, 20),                                    # a copy from 20 days ago
        "movies/month older.mkv": (b"m" * 8000, 500),
        "movies/Dune (2021)/Dune (2021) - 2160p.mkv": (b"d" * 9000, 3),           # same title, new better copy
        "downloads/Dune.2021.1080p.mkv": (b"e" * 4000, 600),
        "tvshows/Severance/Season 1/Severance - S01E01.mkv": (b"s" * 3000, 900),  # same episode, both old
        "tvshows/Severance/Season 1/severance.s01e01.720p.mkv": (b"t" * 2000, 800),
    }
    for name, (data, _) in files.items():
        (media / name).write_bytes(data)
    born = {str(media / name): NOW - days * DAY for name, (_, days) in files.items()}
    file_dates.birth_time = lambda path: born.get(str(path))

    site_config._apply(site_config.parse({
        "libraries": [{"name": "Movies", "type": "movies", "path": str(media / "movies")},
                      {"name": "TV", "type": "tvshows", "path": str(media / "tvshows")}],
        "downloads": [str(media / "downloads")]}))
    dedup.torrent_files = lambda: None  # qBittorrent is never contacted here
    hashed = []
    edge_digest, digest = dedup.edge_digest, dedup.digest
    dedup.edge_digest = lambda path, size: hashed.append(path.name) or edge_digest(path, size)
    dedup.digest = lambda path, limit=None: hashed.append(path.name) or digest(path, limit)

    def run(request):
        hashed.clear()
        with redirect_stdout(io.StringIO()):
            return dedup.main({"minSize": 1, "includeDownloads": True, **request})

    def shown(result):
        return {g["label"]: {Path(f["path"]).relative_to(media).as_posix(): f for f in g["files"]}
                for g in result["groups"]}

    # Identical files, everything: every group, and nothing marked recent.
    result = run({"mode": "exact"})
    groups = shown(result)
    assert sorted(len(g) for g in groups.values()) == [2, 2, 2], groups
    assert result["added"] is None and not any(f["recent"] for g in groups.values() for f in g.values())
    every = {name for g in groups.values() for name in g}
    assert every == {"movies/Arrival (2016)/Arrival (2016) - 1080p.mkv", "movies/arrival copy.mkv", "movies/old one.mkv",
                     "movies/old two.mkv", "movies/month.mkv", "movies/month older.mkv"}, every
    for group in groups.values():
        for name, file in group.items():
            assert file["added"] == int(born[str(media / name)]), "each file carries when it was added"
    assert run({"mode": "exact", "added": "all"})["groups"] == result["groups"]

    # Last 7 days: only the group with a new copy, still listing the old copy it duplicates.
    result = run({"mode": "exact", "added": 7})
    groups = shown(result)
    assert result["added"] == 7 and list(groups.values()) and len(groups) == 1, groups
    copies = next(iter(groups.values()))
    assert set(copies) == {"movies/Arrival (2016)/Arrival (2016) - 1080p.mkv", "movies/arrival copy.mkv"}, copies
    assert copies["movies/arrival copy.mkv"]["recent"] and not copies["movies/Arrival (2016)/Arrival (2016) - 1080p.mkv"]["recent"]
    assert copies["movies/Arrival (2016)/Arrival (2016) - 1080p.mkv"]["keep"], "the old copy is still the one to keep"
    assert result["reclaimable"] == 5000
    # Sizes with no recent file are never hashed; a size with a recent file is, even when nothing matches.
    assert set(hashed) == {"Arrival (2016) - 1080p.mkv", "arrival copy.mkv", "fresh.mkv", "stale.mkv"}, hashed

    # Last 30 days: the copy from 20 days ago brings its group in too.
    groups = shown(run({"mode": "exact", "added": 30}))
    assert {name for g in groups.values() for name in g} == {
        "movies/Arrival (2016)/Arrival (2016) - 1080p.mkv", "movies/arrival copy.mkv",
        "movies/month.mkv", "movies/month older.mkv"}, groups
    assert "old one.mkv" not in hashed and "month older.mkv" in hashed
    # Last year: the 100 and 200 day old copies count.
    groups = shown(run({"mode": "exact", "added": 365}))
    recent = {name for g in groups.values() for name, f in g.items() if f["recent"]}
    assert len(groups) == 3 and recent == {"movies/arrival copy.mkv", "movies/old one.mkv", "movies/old two.mkv",
                                           "movies/month.mkv"}, recent

    # Same title: the group with a new copy is shown with every copy, the old episode pair is not.
    result = run({"mode": "title"})
    assert sorted(g["label"] for g in result["groups"]) == ["Dune (2021)", "Severance S01E01"], result["groups"]
    result = run({"mode": "title", "added": 7})
    groups = shown(result)
    assert sorted(groups) == ["Dune (2021)"], sorted(groups)
    assert set(groups["Dune (2021)"]) == {"movies/Dune (2021)/Dune (2021) - 2160p.mkv", "downloads/Dune.2021.1080p.mkv"}
    assert groups["Dune (2021)"]["movies/Dune (2021)/Dune (2021) - 2160p.mkv"]["recent"]
    assert not groups["Dune (2021)"]["downloads/Dune.2021.1080p.mkv"]["recent"]
    assert not hashed, "same title never hashes"
    assert shown(run({"mode": "title", "added": 90})).keys() == groups.keys()

    # With no creation time the modification time is used.
    file_dates.birth_time = lambda path: None
    for name, (_, days) in files.items():
        os.utime(media / name, (NOW - days * DAY, NOW - days * DAY))
    assert sorted(shown(run({"mode": "title", "added": 7}))) == ["Dune (2021)"]

    for bad in ("7", 14, True, 7.5, -7, "recent"):
        try:
            run({"mode": "exact", "added": bad})
            raise AssertionError(f"accepted added={bad!r}")
        except ValueError:
            pass
print("Deduplication Added filter tests passed: groups by range, all copies listed, unhashed old sizes, both modes.")
