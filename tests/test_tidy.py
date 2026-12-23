#!/usr/bin/python3
"""Folder clean-up tests on temporary folders: which library folders count as having nothing to play (empty ones,
and ones with only artwork, subtitles and notes), what always keeps a folder (video, sound, a large file, a partial
download, kept originals, a link target, an excluded folder), that parents go when they are left with nothing, and
that the library folder itself, Downloads and anything outside the libraries are never touched."""
import io
import json
import os
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))
import site_config  # noqa: E402

loader = SourceFileLoader("cockpit_disk_usage_actions", str(root / "payload/libexec/cockpit-disk-usage-actions"))
actions = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(actions)

with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    movies, shows, downloads, kept, outside = base / "movies", base / "shows", base / "incoming", base / "movies/_keep", base / "outside"

    def put(path, data=b"x"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    put(movies / "Good (2020)/Good (2020).mkv")
    put(movies / "Good (2020)/poster.jpg")
    (movies / "Good (2020)/Extras").mkdir()                       # an empty folder inside a film that stays
    put(movies / "Good (2020)/Subs/Good (2020).en.srt")           # subtitles beside a video are not clutter
    put(shows / "Show A/extrafanart/fanart1.jpg")                 # nor is artwork inside a show that has episodes
    put(movies / "Gone (2019)/poster.jpg", b"p" * 300)            # the film was deleted: artwork and notes are left
    put(movies / "Gone (2019)/Gone (2019).nfo", b"n" * 200)
    put(movies / "Gone (2019)/Subs/Gone (2019).en.srt", b"s" * 100)
    (movies / "Empty (2018)").mkdir()
    put(movies / "Music (2017)/theme.flac")                        # sound counts
    put(movies / "Partial (2016)/film.mkv.part")                   # a download still arriving
    put(movies / "Odd (2015)/film.xyz", b"")
    os.truncate(movies / "Odd (2015)/film.xyz", actions.BIG)       # a large file of a kind it doesn't know
    put(movies / "Fixed (2014)" / site_config.ROLLBACK_NAME / "Fixed (2014) [3].mkv")  # a kept original, with nothing else
    put(movies / "Linked (2013)/note.txt")
    (movies / "Linked (2013)/elsewhere").symlink_to(outside)       # a link is removed as a link; its target is never touched
    put(outside / "precious.mkv")
    put(kept / "anything/readme.txt")                              # an excluded folder
    put(movies / "Marked (2012)/.ignore", b"")
    put(downloads / "torrent/readme.txt")                          # a downloads folder is never a library folder
    put(shows / "Show A/Season 1/Show A S01E01.mkv")
    put(shows / "Show A/Season 2/folder.jpg")                      # a season with nothing left
    put(shows / "Show B/Season 1/folder.jpg")                      # a show with nothing left at all
    put(shows / "Show B/tvshow.nfo")
    site_config._apply(site_config.parse({
        "libraries": [{"name": "Movies", "type": "movies", "path": str(movies)}, {"name": "TV", "type": "tvshows", "path": str(shows)}],
        "downloads": [str(downloads)], "excluded": [str(kept)]}))

    found = actions.tidy_list()
    listed = {Path(item["path"]).relative_to(base).as_posix(): (item["files"], item["bytes"]) for item in found["folders"]}
    assert listed == {"movies/Good (2020)/Extras": (0, 0), "movies/Gone (2019)": (3, 600), "movies/Empty (2018)": (0, 0),
                      "movies/Linked (2013)": (2, 1), "shows/Show B": (2, 2)}, listed
    assert not actions.tidy_reason(shows / "Show A/Season 2"), "asked for directly, as after deleting its last episode, a season may go"
    assert found["more"] is False

    # What may never be removed, even when asked for directly.
    for path, words in ((movies, "not a folder inside a library"), (shows, "not a folder inside a library"), (base, "not a folder inside a library"),
                        (outside, "not a folder inside a library"), (downloads / "torrent", "not a folder inside a library"), (downloads, "not a folder inside a library"),
                        (kept / "anything", "excluded"), (movies / "Marked (2012)", "excluded"), (movies / "Good (2020)", "video, sound or a large file"),
                        (movies / "Music (2017)", "video, sound"), (movies / "Partial (2016)", "video, sound"), (movies / "Odd (2015)", "large file"),
                        (movies / "Fixed (2014)", "video, sound"), (movies / "Fixed (2014)" / site_config.ROLLBACK_NAME, "excluded"),
                        (movies / "Nope", "no longer there"), (movies / "Linked (2013)/elsewhere", "through a link"),
                        (Path("movies/Gone (2019)"), "not a folder in a library"), (movies / "Good (2020)/poster.jpg", "through a link")):
        assert words in actions.tidy_reason(path), (path, actions.tidy_reason(path))
    before = sorted(p.relative_to(base).as_posix() for p in base.rglob("*"))
    refused = actions.tidy_remove([str(movies), str(outside), str(downloads / "torrent"), str(movies / "Good (2020)"), str(kept / "anything")])
    assert not any(result["removed"] for result in refused["results"]) and len(refused["results"]) == 5
    assert before == sorted(p.relative_to(base).as_posix() for p in base.rglob("*")), "a refusal changes nothing"

    # Removing: the folder goes with what is in it; a parent goes only when it too is left with nothing; a link's target stays.
    done = actions.tidy_remove([str(movies / "Gone (2019)"), str(movies / "Linked (2013)"), str(shows / "Show A/Season 2"),
                                str(shows / "Show B/Season 1"), str(shows / "Show B")])
    removed = [Path(result["path"]).relative_to(base).as_posix() for result in done["results"] if result["removed"]]
    assert removed == ["movies/Gone (2019)", "movies/Linked (2013)", "shows/Show A/Season 2", "shows/Show B/Season 1", "shows/Show B"], done
    assert len(done["results"]) == 5, "a folder that already went with its child isn't reported twice"
    assert (outside / "precious.mkv").exists() and (shows / "Show A/Season 1/Show A S01E01.mkv").exists() and shows.is_dir() and movies.is_dir()
    assert not (movies / "Gone (2019)").exists() and not (shows / "Show B").exists() and (shows / "Show A").is_dir()
    # A film deleted from its folder: asking for that folder removes it once nothing to play is left, not before.
    film = movies / "Good (2020)/Good (2020).mkv"
    assert actions.tidy_remove([str(film.parent)])["results"][0]["removed"] is False and film.exists()
    film.unlink()
    assert actions.tidy_remove([str(film.parent)])["results"][0]["removed"] is True and not film.parent.exists() and movies.is_dir()
    # A video appearing between the list and the removal keeps its folder.
    put(movies / "Empty (2018)/Empty (2018).mkv")
    assert actions.tidy_remove([str(movies / "Empty (2018)")])["results"][0]["message"].startswith("There is video")
    assert [Path(i["path"]).name for i in actions.tidy_list()["folders"]] == [], actions.tidy_list()

    # The commands, as the page runs them.
    (movies / "Later (2011)").mkdir()
    out = io.StringIO()
    with redirect_stdout(out):
        assert actions.main(["tidy-list"]) == 0
    assert [Path(i["path"]).name for i in json.loads(out.getvalue())["folders"]] == ["Later (2011)"]
    sys.stdin = io.TextIOWrapper(io.BytesIO(json.dumps({"folders": [str(movies / "Later (2011)")]}).encode() + b"\n"))
    out = io.StringIO()
    with redirect_stdout(out):
        assert actions.main(["tidy-remove"]) == 0
    assert json.loads(out.getvalue())["results"][0]["removed"] is True and not (movies / "Later (2011)").exists()
    for bad in (b"{}\n", b"[]\n", b'{"folders": []}\n', b'{"folders": [5]}\n', b"nonsense\n"):
        sys.stdin = io.TextIOWrapper(io.BytesIO(bad))
        with redirect_stderr(io.StringIO()) as said:
            assert actions.main(["tidy-remove"]) == 1 and said.getvalue().startswith("Error: ")
print("Folder clean-up: listing, what keeps a folder, refusals, removal with parents, link targets and the commands tests passed.")
