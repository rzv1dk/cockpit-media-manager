"""Site-specific locations for Media Manager, read from one root-owned JSON file.

Example /etc/cockpit-media-manager/config.json:

    {
      "mediaRoots": ["/srv/media"],
      "folders": {"movies": "movies", "tvshows": "tvshows", "downloads": "downloads"},
      "pathMap": [{"local": "/srv/media", "library": "/media"}],
      "embyInstallDirs": ["/opt/emby-server"]
    }

mediaRoots lists the mounted media filesystems that Media Manager may change. The
first root also holds re-encoded outputs in .cockpit-encoded. folders names the
movie, TV and download folders inside each root. pathMap pairs each local path
with the path that Emby or another host reports for the same files.
embyInstallDirs lists Emby Server install directories whose bundled ffmpeg and
ffprobe may be used. Without the file, no media roots are configured and the
media features refuse to change anything.

Run as root with --write to validate a configuration read from standard input
and save it; the Media Manager Settings page does this. --show prints the
current configuration with defaults filled in.
"""

import json
import os
from pathlib import Path
import re
import sys
import tempfile

CONFIG = Path("/etc/cockpit-media-manager/config.json")
DEFAULT_EMBY = ("/opt/emby-server",)
DEFAULT_FOLDERS = {"movies": "movies", "tvshows": "tvshows", "downloads": "downloads"}
FOLDER_NAME = re.compile(r"[^/\x00-\x1f]{1,100}")
MAX_ENTRIES = 32


def _absolute(value, field, path=CONFIG):
    if (not isinstance(value, str) or not value.startswith("/") or len(value) > 1000
            or re.search(r"[\x00-\x1f]", value) or "/../" in f"{value}/" or "/./" in f"{value}/"):
        raise ValueError(f"{path}: {field} entries must be absolute paths.")
    return Path(value)


def _list(raw, field, default, path):
    values = raw.get(field, list(default))
    if not isinstance(values, list) or len(values) > MAX_ENTRIES:
        raise ValueError(f"{path}: {field} must be a list of at most {MAX_ENTRIES} entries.")
    return values


def parse(raw, path=CONFIG):
    """Validate a configuration object and return it in normalised form."""
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: expected a JSON object.")
    unknown = set(raw) - {"mediaRoots", "folders", "pathMap", "embyInstallDirs"}
    if unknown:
        raise ValueError(f"{path}: unknown setting {sorted(unknown)[0]}.")
    roots = [_absolute(item, "mediaRoots", path) for item in _list(raw, "mediaRoots", (), path)]
    if len(set(roots)) != len(roots):
        raise ValueError(f"{path}: mediaRoots contains a duplicate.")
    folders = raw.get("folders", {})
    if not isinstance(folders, dict) or set(folders) - set(DEFAULT_FOLDERS):
        raise ValueError(f"{path}: folders may set movies, tvshows and downloads only.")
    folders = {**DEFAULT_FOLDERS, **folders}
    for kind, name in folders.items():
        if not isinstance(name, str) or not FOLDER_NAME.fullmatch(name) or name in {".", ".."}:
            raise ValueError(f"{path}: the {kind} folder must be a single folder name.")
    if len({name.casefold() for name in folders.values()}) != len(folders):
        raise ValueError(f"{path}: the movies, tvshows and downloads folders must differ.")
    pairs = []
    for item in _list(raw, "pathMap", (), path):
        if not isinstance(item, dict) or set(item) != {"local", "library"}:
            raise ValueError(f"{path}: pathMap entries need local and library paths.")
        pairs.append((str(_absolute(item["local"], "pathMap", path)),
                      str(_absolute(item["library"], "pathMap", path))))
    emby = [_absolute(item, "embyInstallDirs", path)
            for item in _list(raw, "embyInstallDirs", DEFAULT_EMBY, path)]
    return {"mediaRoots": [str(p) for p in roots], "folders": folders,
            "pathMap": [{"local": a, "library": b} for a, b in pairs],
            "embyInstallDirs": [str(p) for p in emby]}


def read(path=CONFIG):
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = {}
    return parse(raw, path)


def load(path=CONFIG):
    config = read(path)
    return (tuple(Path(p) for p in config["mediaRoots"]),
            [(item["local"], item["library"]) for item in config["pathMap"]],
            tuple(Path(p) for p in config["embyInstallDirs"]),
            config["folders"])


def write(raw, path=CONFIG):
    config = parse(raw, path)
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as stream:
        staging = Path(stream.name)
        try:
            json.dump(config, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fchmod(stream.fileno(), 0o644)
            stream.close()
            os.replace(staging, path)
        finally:
            staging.unlink(missing_ok=True)
    return config


def describe(config):
    """Report which roots are usable so the Settings page can warn about them."""
    roots = []
    for root in config["mediaRoots"]:
        p = Path(root)
        roots.append({"path": root, "mounted": p.is_mount(),
                      "folders": {kind: (p / name).is_dir() for kind, name in config["folders"].items()}})
    return {"config": config, "roots": roots}


try:
    MEDIA_ROOTS, PATH_MAP, EMBY_BUNDLES, FOLDERS = load()
    LOAD_ERROR = None
except ValueError as error:
    # An invalid file disables media changes but must not stop it being repaired.
    MEDIA_ROOTS, PATH_MAP, FOLDERS = (), [], dict(DEFAULT_FOLDERS)
    EMBY_BUNDLES = tuple(Path(p) for p in DEFAULT_EMBY)
    LOAD_ERROR = str(error)


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--show"]:
            result = describe(parse({}) if LOAD_ERROR else read())
            result["error"] = LOAD_ERROR
        elif sys.argv[1:] == ["--write"]:
            if os.geteuid() != 0:
                raise ValueError("Saving library settings requires administrative access.")
            result = describe(write(json.loads(sys.stdin.readline(1024 * 1024))))
        else:
            raise ValueError("Usage: site_config.py --show | --write")
        print(json.dumps({"result": result}))
    except (OSError, ValueError) as error:
        print(json.dumps({"error": str(error)}))
