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

with tempfile.TemporaryDirectory() as folder:
    config = Path(folder) / "config.json"
    assert site_config.load(config) == ((), [], (Path("/opt/emby-server"),))
    config.write_text(json.dumps({"mediaRoots": ["/srv/media", "/srv/media2"],
                                  "pathMap": [{"local": "/srv/media", "library": "/media"}],
                                  "embyInstallDirs": []}))
    assert site_config.load(config) == ((Path("/srv/media"), Path("/srv/media2")), [("/srv/media", "/media")], ())
    for bad in ([], {"mediaRoots": ["relative"]}, {"mediaRoots": ["/ok\n/bad"]},
                {"pathMap": [{"local": "/srv"}]}, {"pathMap": ["/srv"]}):
        config.write_text(json.dumps(bad))
        try:
            site_config.load(config)
            raise AssertionError(f"accepted {bad}")
        except ValueError:
            pass

site = re.compile(r"local-zfs|subvol-\d+|media-hot|Data1", re.I)
for path in root.rglob("*"):
    if path.is_file() and not {".git", "tests"} & set(path.relative_to(root).parts) and path.suffix != ".pyc":
        assert not site.search(path.read_text(errors="ignore")), f"site-specific path in {path}"
print("Site configuration and payload hygiene tests passed.")
