#!/usr/bin/python3
"""Following Emby's libraries: Emby's movie and TV folders, translated with the path mappings,
become libraries marked as from Emby; custom folders are kept and win where they overlap; mixed
libraries need a type, a library can be skipped, missing folders and unsupported types are
reported; a sync saves only when something changed, and only while following is on."""
import io
import json
import os
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
helper = root / "payload/libexec/cockpit-disk-usage-queue/site_config.py"
sys.dont_write_bytecode = True
sys.path.insert(0, str(helper.parent))
import site_config  # noqa: E402

with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    for name in ("media/movies", "media/kids", "media/tv", "media/home", "custom/4k", "downloads"):
        (base / name).mkdir(parents=True)
        (base / name / "keep.txt").write_text("x")
    config = {
        "libraries": [{"name": "4K Movies", "type": "movies", "path": str(base / "custom/4k")}],
        "downloads": [str(base / "downloads")],
        "pathMap": [{"local": str(base / "media"), "library": "/data"}],
        "embyLibraries": {"follow": True, "types": {"home1": "tvshows", "skip1": "skip"}},
    }
    emby = [
        {"id": "mov1", "name": "Movies", "type": "movies", "locations": ["/data/movies", "/data/kids"]},
        {"id": "tv1", "name": "TV Shows", "type": "tvshows", "locations": ["/data/tv"]},
        {"id": "home1", "name": "Home", "type": "mixed", "locations": ["/data/home"]},
        {"id": "mix2", "name": "Other", "type": "mixed", "locations": ["/data/other"]},
        {"id": "skip1", "name": "Skipped", "type": "movies", "locations": ["/data/skipped"]},
        {"id": "mus1", "name": "Music", "type": "music", "locations": ["/data/music"]},
        {"id": "gone1", "name": "Archive", "type": "movies", "locations": ["/data/archive"]},
        {"id": "dup1", "name": "4K", "type": "movies", "locations": [str(base / "custom/4k/inner")]},
        {"id": "tv2", "name": "TV Shows", "type": "tvshows", "locations": [str(base / "downloads")]},
    ]
    (base / "custom/4k/inner").mkdir()
    merged, report = site_config.emby_merge(config, emby)
    libraries = {item["name"]: item for item in merged["libraries"]}
    assert libraries["4K Movies"] == {"name": "4K Movies", "type": "movies", "path": str(base / "custom/4k")}, "custom kept"
    assert libraries["Movies 1"] == {"name": "Movies 1", "type": "movies", "path": str(base / "media/movies"),
                                     "source": "emby", "emby": "mov1"}, libraries
    assert libraries["Movies 2"]["path"] == str(base / "media/kids")
    assert libraries["TV Shows"]["type"] == "tvshows" and libraries["TV Shows"]["path"] == str(base / "media/tv")
    assert libraries["Home"]["type"] == "tvshows", "a mixed library takes its chosen type"
    status = {row["emby"]: row["status"] for row in report}
    assert status == {"/data/movies": "used", "/data/kids": "used", "/data/tv": "used", "/data/home": "used",
                      "/data/other": "needs type", "/data/skipped": "skipped", "/data/music": "unsupported",
                      "/data/archive": "not found", str(base / "custom/4k/inner"): "overlaps",
                      str(base / "downloads"): "overlaps"}, status
    assert next(row for row in report if row["emby"] == "/data/movies")["path"] == str(base / "media/movies")
    assert len(merged["libraries"]) == 5

    # Merging again with a changed Emby replaces only Emby's libraries.
    again, _ = site_config.emby_merge(merged, emby[:1])
    assert [item["name"] for item in again["libraries"]] == ["4K Movies", "Movies 1", "Movies 2"]
    assert site_config.emby_merge(again, emby[:1])[0] == again, "merging is stable"

    # A custom library at exactly an Emby folder (imported earlier) becomes Emby's.
    imported = {**config, "libraries": [{"name": "Films", "type": "movies", "path": str(base / "media/movies")}]}
    adopted = site_config.emby_merge(imported, emby[:1])[0]["libraries"]
    assert [(item["name"], item.get("source")) for item in adopted] == [("Movies 1", "emby"), ("Movies 2", "emby")], adopted
    skipped = {**imported, "embyLibraries": {"follow": True, "types": {"mov1": "skip"}}}
    assert site_config.emby_merge(skipped, emby[:1])[0]["libraries"] == imported["libraries"], "left out: the custom one stays"

    # A name taken by a custom library gets a number.
    taken = {**config, "libraries": [{"name": "TV Shows", "type": "tvshows", "path": str(base / "custom/4k")}]}
    named = site_config.emby_merge(taken, emby[1:2])[0]["libraries"]
    assert [item["name"] for item in named] == ["TV Shows", "TV Shows (2)"], named

    # Checks on what is saved and what Emby sends.
    for bad in ({"follow": "yes"}, {"follow": True, "types": {"x": "music"}}, {"follow": True, "extra": 1},
                {"follow": True, "types": {"bad id!": "movies"}}):
        try:
            site_config.parse({"embyLibraries": bad})
        except ValueError as error:
            assert "embyLibraries" in str(error)
        else:
            raise AssertionError(f"accepted {bad}")
    for bad in ({"source": "plex", "emby": "x"}, {"source": "emby"}, {"emby": "x"}):
        try:
            site_config.parse({"libraries": [{"name": "A", "type": "movies", "path": "/a", **bad}]})
        except ValueError as error:
            assert "unknown source" in str(error), error
        else:
            raise AssertionError(f"accepted {bad}")
    for bad in ("not a list", [{"id": "a", "name": "A", "type": "movies", "locations": ["relative"]}],
                [{"name": "A", "type": "movies", "locations": []}]):
        try:
            site_config.emby_merge(config, bad)
        except ValueError as error:
            assert "Emby" in str(error)
        else:
            raise AssertionError(f"accepted {bad}")

    # The command line: merge saves nothing; sync saves when following and something changed.
    saved = base / "config.json"
    def run(arg, payload):
        site_config.CONFIG = saved
        site_config._apply(site_config.read(saved))
        site_config.LOAD_ERROR = None
        try:
            return {"result": site_config.cli([arg], io.StringIO(json.dumps(payload) + "\n"))}
        except ValueError as error:
            return {"error": str(error)}
    saved.write_text(json.dumps({**config, "embyLibraries": {"follow": False, "types": {}}}))
    reply = run("--emby-merge", {"config": config, "libraries": emby})["result"]
    assert len(reply["config"]["libraries"]) == 5 and len(reply["report"]) == 10
    reply = run("--emby-sync", {"libraries": emby})["result"]
    assert reply["changed"] is False and len(json.loads(saved.read_text())["libraries"]) == 1, "not following: nothing saved"
    saved.write_text(json.dumps(config))
    if os.geteuid() == 0:
        reply = run("--emby-sync", {"libraries": emby})["result"]
        assert reply["changed"] is True and len(json.loads(saved.read_text())["libraries"]) == 5
        reply = run("--emby-sync", {"libraries": emby})["result"]
        assert reply["changed"] is False, "an unchanged Emby saves nothing"
    else:
        assert "administrative access" in run("--emby-sync", {"libraries": emby})["error"]
print("Emby library following tests passed.")
