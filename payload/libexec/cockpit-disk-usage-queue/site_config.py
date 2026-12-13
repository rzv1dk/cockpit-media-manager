"""Site-specific locations for Media Manager, read from one root-owned JSON file.

Example /etc/cockpit-media-manager/config.json:

    {
      "mediaRoots": ["/srv/media"],
      "pathMap": [{"local": "/srv/media", "library": "/media"}],
      "embyInstallDirs": ["/opt/emby-server"]
    }

mediaRoots lists the mounted media filesystems that Media Manager may change. The
first root also holds re-encoded outputs in .cockpit-encoded. pathMap pairs each
local path with the path that Emby or another host reports for the same files.
embyInstallDirs lists Emby Server install directories whose bundled ffmpeg and
ffprobe may be used. Without the file, no media roots are configured and the
media features refuse to change anything.
"""

import json
from pathlib import Path

CONFIG = Path("/etc/cockpit-media-manager/config.json")
DEFAULT_EMBY = ("/opt/emby-server",)


def _absolute(value, field, path=CONFIG):
    if not isinstance(value, str) or not value.startswith("/") or "\0" in value or "\n" in value:
        raise ValueError(f"{path}: {field} entries must be absolute paths.")
    return Path(value)


def load(path=CONFIG):
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: expected a JSON object.")
    roots = tuple(_absolute(item, "mediaRoots", path) for item in raw.get("mediaRoots", []))
    pairs = []
    for item in raw.get("pathMap", []):
        if not isinstance(item, dict):
            raise ValueError(f"{path}: pathMap entries need local and library paths.")
        pairs.append((str(_absolute(item.get("local"), "pathMap", path)),
                      str(_absolute(item.get("library"), "pathMap", path))))
    emby = tuple(_absolute(item, "embyInstallDirs", path)
                 for item in raw.get("embyInstallDirs", DEFAULT_EMBY))
    return roots, pairs, emby


MEDIA_ROOTS, PATH_MAP, EMBY_BUNDLES = load()
