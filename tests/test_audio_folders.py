#!/usr/bin/python3
"""Audio Languages folders: the page uses the shared folder picker, so every folder comes from
Settings (libraries and downloads; excluded folders are skipped). A scan covers the ticked folders,
or one folder inside them when "Limit to a folder" is set, and refuses anything outside Settings.
The page's earlier own library file and saved search folders still load: the file is only read to
point at Settings, and saved folders are handed to the page to tick once. Runs offline in a temporary
folder; the videos are not real, so each one the scan reaches is reported as a scan issue."""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
helpers = root / "payload/libexec/cockpit-disk-usage-queue"
sys.dont_write_bytecode = True

with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    os.environ["HOME"] = str(base / "home")
    sys.path.insert(0, str(helpers))
    import site_config  # noqa: E402

    films, shows, downloads, other = base / "Films", base / "Shows", base / "downloads", base / "Elsewhere"
    videos = [films / "One (2001)/One (2001).mkv", films / "Two (2002)/Two (2002).mkv",
              shows / "Show/Season 1/Show S01E01.mkv", downloads / "Three.mkv",
              downloads / "incomplete/Four.mkv", other / "Five.mkv"]
    for video in videos:
        video.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b"not a real video")
    (base / "Empty").mkdir()
    site_config._apply(site_config.parse({
        "libraries": [{"name": "Films", "type": "movies", "path": str(films)},
                      {"name": "Shows", "type": "tvshows", "path": str(shows)},
                      {"name": "Unmounted", "type": "movies", "path": str(base / "Empty")}],
        "downloads": [str(downloads)], "excluded": [str(downloads / "incomplete")]}))
    spec = importlib.util.spec_from_file_location("audio_languages", helpers / "audio-languages.py")
    audio = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audio)
    audio.STATE = base / "home/state"
    audio.STATE.mkdir(parents=True)

    def call(request):
        with contextlib.redirect_stdout(io.StringIO()):
            return audio.main(request)

    def refused(request, words):
        try:
            call(request)
        except (ValueError, OSError) as error:
            assert words in str(error), str(error)
            return
        raise AssertionError(f"not refused: {request}")

    def reached(**request):
        result = call({"action": "scan", "keep": "English", **request})
        return sorted(skip.split(": ")[0] for skip in result["skips"])

    # Settings is the only source: available libraries and downloads, with downloads checked against
    # qBittorrent and excluded folders skipped. An empty (unmounted) library is left out.
    config = audio.configuration()
    assert config == {"libraries": [{"name": "Films", "path": str(films)}, {"name": "Shows", "path": str(shows)},
                                    {"name": "Downloads", "path": str(downloads)}],
                      "excluded": [str(downloads / "incomplete")], "torrent": [str(downloads)]}, config

    # The ticked folders are scanned; excluded folders inside them are not.
    assert reached(folders=[str(films), str(downloads)]) == sorted(map(str, [*videos[:2], videos[3]]))
    assert reached(folders=[str(shows)]) == [str(videos[2])]
    # "Limit to a folder" scans only that folder, which must be inside a ticked folder.
    assert reached(folders=[str(films), str(shows)], scope=str(films / "Two (2002)")) == [str(videos[1])]
    refused({"action": "scan", "keep": "English", "folders": [str(films)], "scope": str(shows / "Show")},
            "inside one of the ticked folders")
    refused({"action": "scan", "keep": "English", "folders": [str(downloads)], "scope": str(downloads / "incomplete")},
            "outside the scan scope")
    # Nothing outside Settings, and nothing in an unavailable library, is scanned.
    refused({"action": "scan", "keep": "English", "folders": [str(other)]}, "not inside an available library")
    refused({"action": "scan", "keep": "English", "folders": [str(base / "Empty")]}, "not inside an available library")
    refused({"action": "scan", "keep": "English", "folders": []}, "Tick at least one folder")
    refused({"action": "scan", "keep": "English", "folders": [str(films)], "scope": 5}, "Choose up to 100 folders")

    # The page's own library and shortcut settings are gone: their actions are refused.
    for action in ("configure", "browse"):
        refused({"action": action, "folder": "", "libraries": f"Elsewhere | {other}", "shortcuts": "",
                 "excluded": "", "torrent": ""}, "Invalid audio-language request")

    # An earlier version's own library file is only read, to list libraries Settings lacks; it never
    # makes a folder scannable. Damaged files are ignored.
    assert call({"action": "settings"})["earlierLibraries"] == []
    (audio.STATE / "libraries.json").write_text(json.dumps({
        "libraries": [{"name": "Films", "path": str(films / "One (2001)")}, {"name": "Other", "path": str(other)},
                      {"name": "Bad", "path": "relative"}],
        "shortcuts": [{"name": "Two", "path": str(films / "Two (2002)")}], "excluded": [], "torrent": []}))
    assert call({"action": "settings"})["earlierLibraries"] == [str(other)]
    assert audio.configuration() == config
    refused({"action": "scan", "keep": "English", "folders": [str(other)]}, "not inside an available library")
    (audio.STATE / "libraries.json").write_text("{not json")
    assert call({"action": "settings"})["earlierLibraries"] == []

    # Search settings saved by an earlier version (with roots and folders) still load, for the page to tick.
    (audio.STATE / "settings.json").write_text(json.dumps({"roots": [str(shows)], "folders": [str(films)],
                                                            "keep": "French", "added": 30}))
    settings = call({"action": "settings"})
    assert settings["folders"] == [str(films)] and settings["roots"] == [str(shows)], settings["folders"]
    assert settings["keepCode"] == audio.languages()["french"] and settings["added"] == 30, settings["keepCode"]
    # The page saves the language and Added range without folders, which clears the old list.
    assert call({"action": "save", "keep": "fre", "added": 90, "folders": []})["folders"] == []
    settings = call({"action": "settings"})
    assert settings["folders"] == [] and "roots" not in settings and settings["added"] == 90, settings["folders"]
    # Saving needs no scan lock, so it works while a scan or removal holds it.
    import fcntl  # noqa: E402
    with (audio.STATE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert call({"action": "save", "keep": "eng", "added": "all"})["added"] is None
    (audio.STATE / "settings.json").unlink()
    assert call({"action": "settings"})["folders"] == [] and call({"action": "settings"})["keep"] == "English"

    # The page uses the shared picker and no longer has its own folder browser or library form.
    page = (root / "payload/cockpit-media-manager/audio-languages.html").read_text()
    script = (root / "payload/cockpit-media-manager/audio-languages.js").read_text()
    assert page.index('src="media-folders.js"') < page.index('src="audio-languages.js"')
    assert '<div id="audio-folders"></div>' in page
    for gone in ("audio-config", "audio-browse", "audio-picker", "Enter paths manually", "shortcuts"):
        assert gone not in page, gone
    assert 'key: "audio-languages", downloads: true, scope: true' in script
    assert '"browse"' not in script and '"configure"' not in script

print("Audio Languages folder tests passed.")
