#!/usr/bin/python3
"""Rename folder organisation: with the Folders option on, videos and their sidecars move into
Title (Year)/ and Show (Year)/Season 01/ folders inside the same library. Folders are created when
the rename is applied, emptied folders are removed (tidy), and undo puts everything back, removing
only the folders the rename created. Defaults keep files in their folders, and journals written by
earlier versions still undo. Runs offline in a temporary folder with tiny test videos made by FFmpeg."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
helpers = root / "payload/libexec/cockpit-disk-usage-queue"
sys.dont_write_bytecode = True

with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    # Every state folder (journals, the applied index, the encode queue) is under this home.
    os.environ["HOME"] = str(base / "home")
    os.environ["XDG_STATE_HOME"] = str(base / "home/.local/state")
    sys.path.insert(0, str(helpers))
    import site_config  # noqa: E402

    films, shows = base / "Films", base / "Series"
    films.mkdir()
    shows.mkdir()
    (films / "library.txt").write_text("keeps the library available\n")
    (shows / "library.txt").write_text("keeps the library available\n")
    site_config._apply(site_config.parse({
        "libraries": [{"name": "Films", "type": "movies", "path": str(films)},
                      {"name": "Series", "type": "tvshows", "path": str(shows)}],
        "downloads": [], "excluded": []}))

    import encoder  # noqa: E402
    import library_naming as naming  # noqa: E402
    import rename_folders  # noqa: E402
    import rename_options  # noqa: E402
    spec = importlib.util.spec_from_file_location("rename_formats", helpers / "rename-formats.py")
    formats = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(formats)
    ffmpeg = encoder.ffmpeg_tools()[0]

    def video(path, size="320x240"):
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc=size={size}:rate=10",
                        "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", "-c:v", "libx264", "-c:a", "aac",
                        "-y", str(path)], check=True)
        return path

    def subtitle(path):
        path.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n")
        return path

    # Titles and episodes come from a stand-in for Emby, so folders and filenames can disagree.
    EMBY = []
    naming.emby_items = lambda url, token: iter(EMBY)
    formats.write(formats.SETTINGS, {"embyUrl": "http://127.0.0.1:9", "embyKey": "k" * 32})

    def movie(path, title, year):
        EMBY.append({"Type": "Movie", "Id": f"m{len(EMBY)}", "Name": title, "ProductionYear": year, "Path": str(path)})

    def episode(path, show, year, season, number, title):
        ident = f"s-{show}"
        if not any(item["Id"] == ident for item in EMBY):
            EMBY.append({"Type": "Series", "Id": ident, "Name": show, "ProductionYear": year})
        EMBY.append({"Type": "Episode", "Id": f"e{len(EMBY)}", "SeriesId": ident, "Name": title,
                     "ParentIndexNumber": season, "IndexNumber": number, "Path": str(path)})

    def call(request):
        with contextlib.redirect_stdout(io.StringIO()):
            return formats.main(request)

    def refused(request, words):
        try:
            call(request)
        except (ValueError, RuntimeError) as error:
            assert words in str(error), str(error)
            return str(error)
        raise AssertionError(f"not refused: {request}")

    ON = {"folders": {"enabled": True}}

    def scan(scope, options=ON, library=None):
        library = library or (films if scope.is_relative_to(films) else shows)
        return call({"action": "scan", "formats": formats.DEFAULTS, "options": options,
                     "libraries": [str(library)], "scope": str(scope)})

    def apply(preview, entries=None):
        ids = [entry["id"] for entry in (entries or preview["entries"])]
        outcomes = call({"action": "apply", "revision": preview["revision"], "ids": ids})["outcomes"]
        for outcome in outcomes:
            assert outcome.get("journal") and outcome["undo"] is True, outcome
        return [outcome["journal"] for outcome in outcomes]

    def journal(ident):
        lines = (naming.journal_folder() / f"{ident}.jsonl").read_text().splitlines()
        return json.loads(lines[0]), [json.loads(line) for line in lines[1:]]

    def listing(top):
        return sorted(str(path.relative_to(top)) for path in top.rglob("*"))

    # Options: the defaults keep today's behaviour, and folder formats are checked strictly.
    defaults = rename_options.defaults()["folders"]
    assert defaults == {"enabled": False, "movieFolder": "{title} ({year})", "showFolder": "{show} ({year})",
                        "seasonFolder": "Season {season}", "specials": "season", "tidy": True}, defaults
    assert rename_options.validate({"folders": {"enabled": True}})["folders"]["tidy"] is True
    for bad, words in (({"enabled": "yes"}, "enabled"), ({"tidy": 1}, "tidy"), ({"specials": "extras"}, "specials"),
                       ({"movieFolder": "{title}/{year}"}, "separators"), ({"movieFolder": "{year}"}, "needs {title}"),
                       ({"showFolder": "{show:>9}"}, "Unsupported"), ({"seasonFolder": "Season"}, "needs"),
                       ({"seasonFolder": "{episode}"}, "Unsupported"), ({"movieFolder": "{title} {"}, "brace"),
                       ({"movieFolder": ""}, "1 to 200"), ({"movieFolder": "{title}" * 30}, "1 to 200"),
                       ({"movieFolder": 'a:{title}'}, "reserved"), ({"folder": True}, "Unknown folder option")):
        try:
            rename_options.validate({"folders": bad})
        except ValueError as error:
            assert words in str(error), (bad, str(error))
        else:
            raise AssertionError(f"accepted {bad}")
    refused({"action": "save", "formats": formats.DEFAULTS, "options": {"folders": {"movieFolder": "../{title}"}}},
            "separators")
    clean = naming.clean_title
    names = lambda kind, values, **change: rename_folders.folder_names(  # noqa: E731
        kind, values, {**defaults, "enabled": True, **change}, clean)
    assert names("movies", {"title": "A: B", "year": "2001"}) == ["A - B (2001)"]
    assert names("tvshows", {"show": "S", "year": "2001", "season": "03"}) == ["S (2001)", "Season 03"]
    assert names("tvshows", {"show": "S", "year": "2001", "season": "03"}, seasonFolder="Season {seasonNumber}") == \
        ["S (2001)", "Season 3"]
    assert names("tvshows", {"show": "S", "year": "2001", "season": "00"}) == ["S (2001)", "Season 00"]
    assert names("tvshows", {"show": "S", "year": "2001", "season": "00"}, specials="specials") == ["S (2001)", "Specials"]
    for values, words in (({"title": "..", "year": "2001"}, "empty, hidden"), ({"title": "Extras", "year": "1"}, "extras")):
        try:
            names("movies", values, movieFolder="{title}")
        except ValueError as error:
            assert words in str(error), str(error)
        else:
            raise AssertionError(f"accepted {values}")

    # Defaults: renamed in place with a version 1 journal, exactly as before.
    lanterns = films / "Paper Lanterns (2016)"
    original = video(lanterns / "Paper.Lanterns.2016.1080p.mkv")
    sidecar = subtitle(lanterns / "Paper.Lanterns.2016.1080p.en.srt")
    for options in (None, {}, {"folders": {}}, {"folders": {"enabled": False, "movieFolder": "{title}"}}):
        preview = scan(lanterns, options)
        assert len(preview["entries"]) == 1 and preview["entries"][0]["folder"] is None, preview
        assert all(Path(a).parent == Path(b).parent == lanterns for a, b in preview["entries"][0]["moves"])
    [ident] = apply(preview)
    header, lines = journal(ident)
    assert header == {"version": 1, "root": str(lanterns)} and isinstance(lines[0], list), (header, lines)
    assert call({"action": "undo", "id": ident})["restored"] == 2 and original.exists() and sidecar.exists()
    # With folders on, a movie already in the right folder only has its names changed.
    preview = scan(lanterns)
    assert preview["entries"][0]["folder"] is None and journal(apply(preview)[0])[0]["version"] == 1

    # A movie folder named right but with a different year: moves to a new folder, the old one is
    # tidied away, and undo brings the old folder back and removes the new one.
    harbour_old = films / "Quiet Harbour (2015)"
    source = video(harbour_old / "Quiet.Harbour.2016.1080p.mkv")
    sub = subtitle(harbour_old / "Quiet.Harbour.2016.1080p.en.srt")
    movie(source, "Quiet Harbour", 2016)
    mode = 0o750
    harbour_old.chmod(mode)
    before = listing(films)
    preview = scan(harbour_old)
    [entry] = preview["entries"]
    folder_info = entry["folder"]
    assert folder_info["to"] == "Quiet Harbour (2016)/" and folder_info["create"] == ["Quiet Harbour (2016)/"], folder_info
    assert folder_info["from"] == folder_info["removes"] == "Quiet Harbour (2015)/", folder_info
    assert any("not merged" in note for note in folder_info["notes"]), folder_info
    harbour_new = films / "Quiet Harbour (2016)"
    assert [Path(target).parent for _, target in entry["moves"]] == [harbour_new, harbour_new]
    assert not harbour_new.exists(), "folders are made when applying, never while scanning"
    [ident] = apply(preview)
    assert not harbour_old.exists() and not source.exists() and not sub.exists()
    moved = sorted(path.name for path in harbour_new.iterdir())
    assert len(moved) == 2 and all(name.startswith("Quiet Harbour (2016) - [") for name in moved), moved
    assert moved[0].endswith(".en.srt") and moved[1].endswith(".mkv"), moved
    assert harbour_new.stat().st_mode & 0o7777 == mode, "a new folder takes the permissions of the video's folder"
    header, [line] = journal(ident)
    assert header == {"version": 4, "root": str(films)}, header
    assert line["created"] == [str(harbour_new)] and line["removed"][0][0] == str(harbour_old), line
    assert line["removed"][0][1][0] == mode
    assert call({"action": "recent"})["renames"][0]["moves"] == entry["moves"]
    assert call({"action": "undo", "id": ident})["restored"] == 2
    assert listing(films) == before and harbour_old.stat().st_mode & 0o7777 == mode
    refused({"action": "undo", "id": ident}, "already undone")

    # Undo refuses, changing nothing, when a moved file changed since.
    preview = scan(harbour_old)
    [ident] = apply(preview)
    renamed = Path(preview["entries"][0]["moves"][0][1])
    with renamed.open("ab") as handle:
        handle.write(b"changed")
    message = refused({"action": "undo", "id": ident}, "Nothing was changed")
    assert "changed, moved or replaced" in message, message
    assert renamed.exists() and not harbour_old.exists() and harbour_new.exists()
    # Put it back by hand for later checks.
    harbour_old.mkdir()
    for old, new in preview["entries"][0]["moves"]:
        Path(new).rename(old)
    harbour_new.rmdir()
    video(source)

    # TV: a show folder with a different name is not merged; the episode moves into the
    # template-named show and season folders, which are created. Other files keep the old folder.
    old_season = shows / "Harbour Lights/Season 1"
    first = video(old_season / "Harbour.Lights.S01E01.720p.mkv")
    first_sub = subtitle(old_season / "Harbour.Lights.S01E01.720p.eng.srt")
    (old_season / "notes.txt").write_text("not a sidecar\n")
    episode(first, "Harbour Lights", 2020, 1, 1, "Pilot")
    preview = scan(old_season)
    [entry] = preview["entries"]
    info = entry["folder"]
    assert info["to"] == "Harbour Lights (2020)/Season 01/", info
    assert info["create"] == ["Harbour Lights (2020)/", "Harbour Lights (2020)/Season 01/"], info
    assert info["removes"] is None and any("Harbour Lights/ has a different name" in n for n in info["notes"]), info
    assert any("stay there" in note for note in info["notes"]), info
    season = shows / "Harbour Lights (2020)/Season 01"
    [ident] = apply(preview)
    assert sorted(p.name for p in season.iterdir()) == sorted(Path(t).name for _, t in entry["moves"])
    assert sorted(p.name for p in old_season.iterdir()) == ["notes.txt"], "a folder with other files is kept"
    assert journal(ident)[1][0]["removed"] == []
    # Undo refuses while a folder the rename created holds another file.
    stranger = season / "someone else.txt"
    stranger.write_text("x")
    message = refused({"action": "undo", "id": ident}, "Nothing was changed")
    assert "created now holds other files" in message, message
    assert not first.exists() and stranger.exists()
    stranger.unlink()
    assert call({"action": "undo", "id": ident})["restored"] == 2
    assert first.exists() and first_sub.exists() and not (shows / "Harbour Lights (2020)").exists()

    # Files directly in the library root move into folders too; nothing is tidied at the root.
    loose = video(shows / "Harbour.Lights.S01E02.720p.mkv")
    episode(loose, "Harbour Lights", 2020, 1, 2, "Second Tide")
    preview = call({"action": "scan", "formats": formats.DEFAULTS, "options": ON, "libraries": [str(shows)]})
    by_source = {entry["source"]: entry for entry in preview["entries"]}
    assert by_source[str(loose)]["folder"]["from"] == "" and by_source[str(loose)]["folder"]["removes"] is None
    assert by_source[str(first)]["folder"]["to"] == "Harbour Lights (2020)/Season 01/"
    # Two episodes into the same new folders: the first creates them, the second joins them.
    idents = apply(preview, [by_source[str(first)], by_source[str(loose)]])
    assert journal(idents[0])[1][0]["created"] and journal(idents[1])[1][0]["created"] == []
    assert len(list(season.glob("*.mkv"))) == 2 and shows.is_dir() and (shows / "library.txt").exists()
    # Undo the older one first: refused, because the newer episode is in the folder it created.
    refused({"action": "undo", "id": idents[0]}, "created now holds other files")
    assert call({"action": "undo", "id": idents[1]})["restored"] == 1 and loose.exists()
    assert call({"action": "undo", "id": idents[0]})["restored"] == 2 and first.exists()
    assert not (shows / "Harbour Lights (2020)").exists()

    # Specials go to Season 00 by default, or to a Specials folder.
    special = video(shows / "Harbour.Lights.S00E01.720p.mkv")
    episode(special, "Harbour Lights", 2020, 0, 1, "Behind the Lights")
    preview = call({"action": "scan", "formats": formats.DEFAULTS, "options": ON, "libraries": [str(shows)]})
    assert {e["source"]: e for e in preview["entries"]}[str(special)]["folder"]["to"] == "Harbour Lights (2020)/Season 00/"
    preview = call({"action": "scan", "formats": formats.DEFAULTS, "libraries": [str(shows)],
                    "options": {"folders": {"enabled": True, "specials": "specials", "seasonFolder": "Season {seasonNumber}"}}})
    entries = {e["source"]: e for e in preview["entries"]}
    assert entries[str(special)]["folder"]["to"] == "Harbour Lights (2020)/Specials/"
    assert entries[str(first)]["folder"]["to"] == "Harbour Lights (2020)/Season 1/"
    special.unlink()

    # Tidy removes every folder the move empties (season, then show) and undo recreates them.
    lanes = shows / "Bright Lanes"
    third = video(lanes / "Season 2/Bright.Lanes.S02E03.720p.mkv")
    episode(third, "Bright Lanes", 2018, 2, 3, "Third")
    preview = scan(lanes)
    assert preview["entries"][0]["folder"]["removes"] == "Bright Lanes/Season 2/"
    [ident] = apply(preview)
    assert not lanes.exists() and (shows / "Bright Lanes (2018)/Season 02").is_dir()
    assert [Path(p) for p, _ in journal(ident)[1][0]["removed"]] == [lanes / "Season 2", lanes]
    assert call({"action": "undo", "id": ident})["restored"] == 1
    assert third.exists() and not (shows / "Bright Lanes (2018)").exists()
    # With tidy off the emptied folders stay, and the journal lists none to remove.
    preview = scan(lanes, {"folders": {"enabled": True, "tidy": False}})
    assert preview["entries"][0]["folder"]["removes"] is None
    [ident] = apply(preview)
    assert (lanes / "Season 2").is_dir() and not any((lanes / "Season 2").iterdir())
    assert journal(ident)[1][0]["removed"] == []
    assert call({"action": "undo", "id": ident})["restored"] == 1 and third.exists()

    # Multi-version movies: two videos for one title go to the same new folder with different names.
    twin = films / "Twin Rivers (2019)"
    low = video(twin / "Twin.Rivers.2018.480p.mkv", "320x240")
    high = video(twin / "Twin.Rivers.2018.720p.mkv", "1280x720")
    movie(low, "Twin Rivers", 2018)
    movie(high, "Twin Rivers", 2018)
    preview = scan(twin)
    assert len(preview["entries"]) == 2, preview
    assert all(e["folder"]["removes"] == "Twin Rivers (2019)/" for e in preview["entries"]), preview
    idents = apply(preview)
    assert not twin.exists() and len(list((films / "Twin Rivers (2018)").iterdir())) == 2
    assert call({"action": "undo", "id": idents[1]})["restored"] == 1 and twin.is_dir()
    assert call({"action": "undo", "id": idents[0]})["restored"] == 1
    assert low.exists() and high.exists() and not (films / "Twin Rivers (2018)").exists()

    # Extras folders are never moved; their parent keeps them and is not removed.
    pine = films / "Lone Pine (2011)"
    pine_video = video(pine / "Lone.Pine.2011.mkv")
    video(pine / "Extras/Lone.Pine.Featurette.mkv")
    preview = scan(pine, {"folders": {"enabled": True, "movieFolder": "{title} - {year}"}})
    assert sum(count for reason, count in preview["skipped"].items() if "extra" in reason) == 1, preview
    [entry] = preview["entries"]
    assert entry["folder"]["to"] == "Lone Pine - 2011/" and entry["folder"]["removes"] is None
    [ident] = apply(preview)
    assert (pine / "Extras/Lone.Pine.Featurette.mkv").exists() and not pine_video.exists()
    assert call({"action": "undo", "id": ident})["restored"] == 1 and pine_video.exists()

    # Refusals with a plain reason: a file, a link or a folder differing in capitals in the way.
    stone = video(films / "stone/Stone.Bay.2010.mkv")
    movie(stone, "Stone Bay", 2010)
    (films / "Stone Bay (2010)").write_text("a file, not a folder")
    skipped = scan(stone.parent)["skipped"]
    assert any("is in the way of the new folder" in reason for reason in skipped), skipped
    (films / "Stone Bay (2010)").unlink()
    (films / "Stone Bay (2010)").symlink_to(base)
    skipped = scan(stone.parent)["skipped"]
    assert any("is a link" in reason for reason in skipped), skipped
    (films / "Stone Bay (2010)").unlink()
    (films / "stone bay (2010)").mkdir()
    skipped = scan(stone.parent)["skipped"]
    assert any("differs only in capitals" in reason for reason in skipped), skipped
    (films / "stone bay (2010)").rmdir()
    # Two videos that would get the same name in the same new folder are both refused.
    echo = video(films / "echo a/Echo.Point.2013.mkv")
    echo_copy = films / "echo b/Echo.Point.2013.mkv"
    echo_copy.parent.mkdir()
    shutil.copy2(echo, echo_copy)
    movie(echo, "Echo Point", 2013)
    movie(echo_copy, "Echo Point", 2013)
    preview = call({"action": "scan", "formats": formats.DEFAULTS, "options": ON, "libraries": [str(films)]})
    assert preview["skipped"].get("Two videos or sidecars would receive the same name.") == 2, preview
    assert not any("Echo" in entry["source"] for entry in preview["entries"])
    # The plan is checked again when applying: a target folder that became a file is refused.
    preview = scan(stone.parent)
    (films / "Stone Bay (2010)").write_text("appeared after the scan")
    [outcome] = call({"action": "apply", "revision": preview["revision"], "ids": [preview["entries"][0]["id"]]})["outcomes"]
    assert "in the way" in outcome["error"] and stone.exists(), outcome
    (films / "Stone Bay (2010)").unlink()

    # Journals written by earlier versions (1 to 3) still undo, and stay strict.
    journals = base / "journals"
    journals.mkdir()
    rename = naming.no_replace_renamer()

    def undo_file(path):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as errors:
            result = naming.undo(path, True)
        return result, errors.getvalue()

    # Version 3: a folder renamed in place.
    with contextlib.redirect_stdout(io.StringIO()):
        naming.rename_folder(films / "Lone Pine (2011)", "Lone Pine Renamed", True, journals / "v3.jsonl")
    assert (films / "Lone Pine Renamed").is_dir() and not pine.exists()
    assert undo_file(journals / "v3.jsonl")[0] == 0 and pine.is_dir()
    # Version 2: an episode moved out of a release folder, which went to the archive.
    show_season = shows / "Calm Coast (2012)/Season 01"
    release = show_season / "Calm.Coast.S01E01.WEB"
    packed = video(release / "Calm.Coast.S01E01.WEB.mkv")
    key = hashlib.sha256(os.fsencode(release.relative_to(shows))).hexdigest()
    moves = [naming.Move(packed, show_season / "Calm Coast (2012) - S01E01 - One.mkv", naming.file_fingerprint(packed)),
             naming.Move(release, shows / naming.RELEASE_ARCHIVE / key, naming.layout_fingerprint(release))]
    (shows / naming.RELEASE_ARCHIVE).mkdir()
    with naming.open_journal(shows, journals / "v2.jsonl", version=2) as handle:
        naming.write_journal(handle, [[str(m.source), str(m.target), list(m.fingerprint)] for m in moves])
        naming.apply_group(moves, rename)
    assert not release.exists() and moves[0].target.exists()
    assert undo_file(journals / "v2.jsonl")[0] == 0 and packed.exists()
    # Version 1: in place only; a move between folders in a version 1 journal is rejected.
    target = lanterns / "Lantern.mkv"
    moved_name = Path(next(lanterns.glob("Paper Lanterns (2016) - *.mkv")))
    with naming.open_journal(lanterns, journals / "v1.jsonl") as handle:
        naming.write_journal(handle, [[str(moved_name), str(target), list(naming.file_fingerprint(moved_name))]])
        naming.apply_group([naming.Move(moved_name, target, naming.file_fingerprint(moved_name))], rename)
    assert undo_file(journals / "v1.jsonl")[0] == 0 and moved_name.exists() and not target.exists()
    bad = journals / "v1-bad.jsonl"
    bad.write_text(json.dumps({"version": 1, "root": str(films)}) + "\n" +
                   json.dumps([[str(moved_name), str(films / "x.mkv"), list(naming.file_fingerprint(moved_name))]]) + "\n")
    try:
        undo_file(bad)
    except ValueError as error:
        assert "invalid rename entry" in str(error)
    else:
        raise AssertionError("a version 1 journal moved a file between folders")
    # Version 4 entries are checked too: no folders outside the root, no removing a folder files went into.
    fingerprint = list(naming.file_fingerprint(moved_name))
    for line in ({"moves": [[str(moved_name), str(films / "New/x.mkv"), fingerprint]], "created": [str(base)], "removed": []},
                 {"moves": [[str(moved_name), str(films / "New/x.mkv"), fingerprint]], "created": [str(films / "Other")], "removed": []},
                 {"moves": [[str(moved_name), str(lanterns / "In/x.mkv"), fingerprint]], "created": [],
                  "removed": [[str(lanterns), [0o755, 0, 0]]]},
                 {"moves": [[str(moved_name), str(films / "New/x.mkv"), fingerprint]], "created": [], "removed": [], "x": 1},
                 [[str(moved_name), str(films / "New/x.mkv"), fingerprint]]):
        bad.write_text(json.dumps({"version": 4, "root": str(films)}) + "\n" + json.dumps(line) + "\n")
        try:
            undo_file(bad)
        except ValueError as error:
            assert "invalid folder move entry" in str(error), str(error)
        else:
            raise AssertionError(f"accepted {line}")

print("Rename folder tests passed.")
