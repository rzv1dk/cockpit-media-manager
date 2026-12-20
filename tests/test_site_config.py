#!/usr/bin/python3
"""Simulated tests for site configuration: no media, services or network are used."""
import hashlib
import json
import re
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))
import site_config  # noqa: E402

EMPTY = {"libraries": [], "downloads": [], "excluded": [], "encodedFolder": None, "pathMap": [], "embyInstallDirs": [],
         "embyLibraries": {"follow": False, "types": {}}}

with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    config = base / "config.json"
    assert site_config.read(config) == EMPTY

    # Explicit libraries; nothing is filled in that was not configured.
    config.write_text(json.dumps({
        "libraries": [{"name": "Movies", "type": "movies", "path": "/srv/a/movies"},
                      {"name": "Kids", "type": "movies", "path": "/srv/b/kids"},
                      {"name": "TV", "type": "tvshows", "path": "/srv/a/tv"}],
        "downloads": ["/srv/a/downloads"],
        "pathMap": [{"local": "/srv/a", "library": "/media"}], "embyInstallDirs": []}))
    loaded = site_config.read(config)
    assert loaded["encodedFolder"] is None and loaded["excluded"] == [] and len(loaded["libraries"]) == 3

    # The earlier format converts to one movies and one TV library per root.
    config.write_text(json.dumps({"mediaRoots": ["/srv/one", "/srv/two"], "folders": {"downloads": "Incoming"},
                                  "embyInstallDirs": ["/opt/x"]}))
    legacy = site_config.read(config)
    assert [lib["path"] for lib in legacy["libraries"]] == ["/srv/one/movies", "/srv/one/tvshows", "/srv/two/movies", "/srv/two/tvshows"]
    assert [lib["type"] for lib in legacy["libraries"]] == ["movies", "tvshows", "movies", "tvshows"]
    assert legacy["downloads"] == ["/srv/one/Incoming", "/srv/two/Incoming"]
    assert legacy["encodedFolder"] == "/srv/one/.cockpit-encoded" and legacy["embyInstallDirs"] == ["/opt/x"]
    assert legacy["excluded"] == ["/srv/one/Incoming/working", "/srv/two/Incoming/working", "/srv/one/_scripts", "/srv/two/_scripts"]
    assert len({lib["name"] for lib in legacy["libraries"]}) == 4
    config.write_text(json.dumps({"mediaRoots": ["/srv/media"]}))
    single = site_config.read(config)
    assert [lib["name"] for lib in single["libraries"]] == ["Movies", "TV Shows"]
    assert single["embyInstallDirs"] == ["/opt/emby-server"], "the earlier format's default is kept when converting"

    lib = lambda path, kind="movies", name=None: {"name": name or path, "type": kind, "path": path}  # noqa: E731
    for bad in ([], {"libraries": [lib("relative")]}, {"libraries": [lib("/ok\n/bad")]}, {"libraries": [lib("/a/../b")]},
                {"libraries": [lib("/a"), lib("/a", name="x")]}, {"libraries": [lib("/a"), lib("/a/b")]},
                {"libraries": [lib("/a")], "downloads": ["/a/dl"]}, {"libraries": [lib("/")]},
                {"libraries": [lib("/a", "music")]}, {"libraries": [lib("/a", name="Same"), lib("/b", name="same")]},
                {"libraries": [{"name": "x", "type": "movies"}]}, {"libraries": [{"name": "  ", "type": "movies", "path": "/a"}]},
                {"downloads": ["/d"], "encodedFolder": "/d/out"}, {"pathMap": [{"local": "/srv"}]},
                {"excluded": ["/"]}, {"excluded": ["relative"]}, {"excluded": ["/a", "/a"]},
                {"mediaRoots": ["/a"], "folders": {"movies": "a/b"}}, {"unknown": 1}):
        config.write_text(json.dumps(bad))
        try:
            site_config.read(config)
            raise AssertionError(f"accepted {bad}")
        except ValueError:
            pass

    # Saving validates, writes normalised JSON with mode 0644, and leaves the file alone on error.
    target = base / "etc" / "config.json"
    saved = site_config.write({"libraries": [lib("/srv/media/movies", name="Movies")]}, target)
    assert saved["downloads"] == [] and saved["embyInstallDirs"] == [] and saved["encodedFolder"] is None
    assert target.stat().st_mode & 0o777 == 0o644 and json.loads(target.read_text()) == saved
    before = target.read_text()
    try:
        site_config.write({"libraries": [lib("relative")]}, target)
        raise AssertionError("wrote an invalid configuration")
    except ValueError:
        assert target.read_text() == before, "an invalid save changed the file"

    # Folder state, library lookup, downloads and the working folder.
    movies, tv, downloads = base / "m", base / "t", base / "dl"
    for d in (movies / "Film (2020)", tv / "Show" / "Season 1", downloads / "working", base / "empty"):
        d.mkdir(parents=True)
    site_config._apply(site_config.parse({"libraries": [lib(str(movies), name="M"), lib(str(tv), "tvshows", "T"),
                                                         lib(str(base / "empty"), name="E")],
                                          "downloads": [str(downloads)]}))
    assert site_config.available(movies) and not site_config.available(base / "empty")
    assert not site_config.available(base / "missing")
    assert site_config.library_of(tv / "Show" / "Season 1" / "x.mkv")[1] == "tvshows"
    assert site_config.library_of(base / "elsewhere.mkv") is None
    assert site_config.in_downloads(downloads / "a.mkv") and not site_config.in_downloads(movies / "a.mkv")
    assert not site_config.is_excluded(downloads / "working" / "part.mkv"), "no folder is excluded unless configured"
    # Media Manager's own rollback and working folders are always excluded (Encode's and Audio Languages').
    for name in (".cockpit-originals", ".cockpit-encode-x1", ".cockpit-audio-originals", ".cockpit-audio-x1"):
        assert site_config.is_excluded(movies / "Film (2020)" / name / "a.mkv"), name
    assert not site_config.is_excluded(movies / "Film (2020)" / ".cockpit-audio" / "a.mkv")
    assert site_config.managed(movies / "Film (2020)") and not site_config.managed(base / "empty" / "x")
    described = site_config.describe(site_config.CONFIG_DATA)
    assert [s["available"] for s in described["libraries"]] == [True, True, False]
    listing = site_config.list_folders(str(base))
    assert {"m", "t", "dl", "empty"} <= set(listing["folders"]) and listing["parent"] == str(base.parent)
    try:
        site_config.list_folders(str(base / "missing"))
        raise AssertionError("listed a missing folder")
    except ValueError:
        pass

# Payload hygiene: no site-specific storage names. Generic shapes are matched directly; specific names
# are matched by hash, so this public test doesn't list them.
site = re.compile(r"subvol-\d+|LXC ?\d+", re.I)
SITE_HASHES = {'6745d915f594fe3c', '7d657a59631dd5c7', '5b41362bc82b7f3d', 'f97a52d5466c5da6'}


def site_words(text):
    words = re.findall(r"[a-z0-9][a-z0-9-]*", text.lower())
    for size in (1, 2, 3):
        for i in range(len(words) - size + 1):
            yield " ".join(words[i:i + size])


for path in root.rglob("*"):
    if path.is_file() and not {".git", "tests"} & set(path.relative_to(root).parts) and path.suffix != ".pyc":
        text = path.read_text(errors="ignore")
        assert not site.search(text), f"site-specific path in {path}"
        assert not any(hashlib.sha256(w.encode()).hexdigest()[:16] in SITE_HASHES for w in site_words(text)), \
            f"site-specific name in {path}"
print("Site configuration, earlier-format conversion, folder checks and payload hygiene tests passed.")
