#!/usr/bin/python3
"""Simulated tests that rename and encode rules follow the configured libraries."""
import os
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))
import site_config  # noqa: E402
import library_naming as naming  # noqa: E402

with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    films, kids, shows, downloads = base / "Films", base / "Kids Movies", base / "Series", base / "incoming"
    for d in (films / "Arrival (2016)", kids / "Up (2009)", shows / "Severance" / "Season 1",
              downloads / "working", downloads / "tv"):
        d.mkdir(parents=True)
    movie = films / "Arrival (2016)" / "Arrival (2016) 1080p.mkv"
    kid = kids / "Up (2009)" / "Up (2009).mkv"
    episode = shows / "Severance" / "Season 1" / "Severance S01E01.mkv"
    download = downloads / "Arrival.2016.mkv"
    for f in (movie, kid, episode, download, downloads / "working" / "part.mkv"):
        f.write_bytes(b"x")
    site_config._apply(site_config.parse({
        "libraries": [{"name": "Films", "type": "movies", "path": str(films)},
                      {"name": "Kids", "type": "movies", "path": str(kids)},
                      {"name": "Series", "type": "tvshows", "path": str(shows)}],
        "downloads": [str(downloads)], "encodedFolder": str(base / "encoded")}))
    import queue as encode_queue  # the encode queue reads the configuration when imported
    assert hasattr(encode_queue, "replacement_allowed"), "imported the standard library queue module instead"

    # Folder names no longer matter: the library type decides movie or TV.
    assert naming.organized_movie_title(movie) == "Arrival (2016)"
    assert naming.organized_movie_title(kid) == "Up (2009)"
    assert naming.organized_movie_title(episode) is None
    try:
        naming.naming_title(episode, "Something (2020)")
        raise AssertionError("a TV-library file was accepted as a movie")
    except ValueError:
        pass
    try:
        naming.naming_title(base / "Films" / "Loose" / "file.mkv", "Show (2020) - S01E01 - Pilot")
        raise AssertionError("a movie-library file was accepted as an episode")
    except ValueError:
        pass

    # Replacement and the encode output follow libraries and downloads.
    assert encode_queue.OUTPUT == base / "encoded"
    os.chmod(movie.parent, 0o755)
    assert encode_queue.replacement_allowed(movie)
    assert not encode_queue.replacement_allowed(download), "downloads must never be replaced"
    assert not encode_queue.replacement_allowed(base / "elsewhere.mkv")
    assert naming.ignored(downloads / "working") is not None
print("Library type, downloads, working folder and encode output rule tests passed.")
