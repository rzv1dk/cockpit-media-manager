#!/usr/bin/python3
"""Simulated tests for site configuration: no media, services or network are used."""
import json
import re
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))
import site_config  # noqa: E402

DEFAULT = {"movies": "movies", "tvshows": "tvshows", "downloads": "downloads"}
with tempfile.TemporaryDirectory() as folder:
    config = Path(folder) / "config.json"
    assert site_config.load(config) == ((), [], (Path("/opt/emby-server"),), DEFAULT)
    config.write_text(json.dumps({"mediaRoots": ["/srv/media", "/srv/media2"],
                                  "folders": {"downloads": "Incoming"},
                                  "pathMap": [{"local": "/srv/media", "library": "/media"}],
                                  "embyInstallDirs": []}))
    assert site_config.load(config) == ((Path("/srv/media"), Path("/srv/media2")), [("/srv/media", "/media")], (),
                                        {**DEFAULT, "downloads": "Incoming"})
    for bad in ([], {"mediaRoots": ["relative"]}, {"mediaRoots": ["/ok\n/bad"]}, {"mediaRoots": ["/a/../b"]},
                {"mediaRoots": ["/a", "/a"]}, {"pathMap": [{"local": "/srv"}]}, {"pathMap": ["/srv"]},
                {"folders": {"movies": "a/b"}}, {"folders": {"movies": ".."}}, {"folders": {"other": "x"}},
                {"folders": {"movies": "Media", "tvshows": "media"}}, {"unknown": 1}):
        config.write_text(json.dumps(bad))
        try:
            site_config.load(config)
            raise AssertionError(f"accepted {bad}")
        except ValueError:
            pass
    target = Path(folder) / "etc" / "config.json"
    saved = site_config.write({"mediaRoots": ["/srv/media"], "folders": {"movies": "Films"}}, target)
    assert saved["folders"] == {**DEFAULT, "movies": "Films"} and saved["embyInstallDirs"] == ["/opt/emby-server"]
    assert target.stat().st_mode & 0o777 == 0o644
    assert json.loads(target.read_text()) == saved
    before = target.read_text()
    try:
        site_config.write({"mediaRoots": ["relative"]}, target)
        raise AssertionError("wrote an invalid configuration")
    except ValueError:
        assert target.read_text() == before, "an invalid save changed the file"
    described = site_config.describe(saved)
    assert described["roots"][0]["path"] == "/srv/media" and set(described["roots"][0]["folders"]) == set(DEFAULT)

site = re.compile(r"local-zfs|subvol-\d+|media-hot|Data1|LXC ?\d+|stored on Emby", re.I)
for path in root.rglob("*"):
    if path.is_file() and not {".git", "tests"} & set(path.relative_to(root).parts) and path.suffix != ".pyc":
        assert not site.search(path.read_text(errors="ignore")), f"site-specific path in {path}"
print("Site configuration and payload hygiene tests passed.")
