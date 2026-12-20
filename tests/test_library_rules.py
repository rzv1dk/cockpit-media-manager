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
        "downloads": [str(downloads)], "excluded": [str(downloads / "working"), str(films / "_scripts")],
        "encodedFolder": str(base / "encoded")}))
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
    assert encode_queue.output_folder() == base / "encoded"
    os.chmod(movie.parent, 0o755)
    assert encode_queue.replacement_allowed(movie)
    assert not encode_queue.replacement_allowed(download), "downloads must never be replaced"
    assert not encode_queue.replacement_allowed(base / "elsewhere.mkv")
    assert naming.ignored(downloads / "working") is not None

    # Excluded folders, the copies folder and rollback folders are never changed.
    assert site_config.is_excluded(downloads / "working" / "part.mkv")
    assert site_config.is_excluded(films / "_scripts" / "x.sh")
    assert site_config.is_excluded(base / "encoded" / "a.mkv")
    assert site_config.is_excluded(films / "Arrival (2016)" / ".cockpit-originals" / "a.mkv")
    assert not site_config.is_excluded(movie)
    assert not site_config.is_excluded(downloads / "working-copy.mkv"), "matching must be by folder, not by name prefix"
    (films / "_scripts").mkdir()
    (films / "_scripts" / "clip.mkv").write_bytes(b"x")
    assert not encode_queue.replacement_allowed(films / "_scripts" / "clip.mkv")

    # Audio Languages takes its libraries, downloads and excluded folders from Settings.
    import importlib.util
    os.environ["HOME"] = str(base / "home")
    spec = importlib.util.spec_from_file_location("audio_languages", root / "payload/libexec/cockpit-disk-usage-queue/audio-languages.py")
    audio = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audio)
    audio.STATE = base / "home" / "state"
    config = audio.configuration()
    assert config["managed"] is True
    assert [row["name"] for row in config["libraries"]] == ["Films", "Kids", "Series", "Downloads"]
    assert config["torrent"] == [str(downloads)] and str(downloads / "working") in config["excluded"]
print("Library type, downloads, excluded folders, encode output and Audio Languages rule tests passed.")
