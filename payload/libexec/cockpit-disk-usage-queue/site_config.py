"""Site-specific locations for Media Manager, read from one root-owned JSON file.

Example /etc/cockpit-media-manager/config.json:

    {
      "libraries": [
        {"name": "Movies", "type": "movies", "path": "/srv/media/movies"},
        {"name": "TV Shows", "type": "tvshows", "path": "/srv/media/tvshows"}
      ],
      "downloads": ["/srv/media/downloads"],
      "excluded": ["/srv/media/downloads/incomplete"],
      "encodedFolder": "/srv/media/encoded",
      "pathMap": [{"local": "/srv/media", "library": "/media"}],
      "embyInstallDirs": ["/opt/emby-server"],
      "embyLibraries": {"follow": true, "types": {"f137a2dd": "movies", "9a8b": "skip"}}
    }

No folder is built in: every location comes from this file.

libraries are the movie and TV folders Media Manager may change. downloads are
folders treated as downloads: files there are never renamed or replaced.
excluded folders, and everything inside them, are never scanned or changed (for
example incomplete downloads or scripts). encodedFolder receives separate
re-encoded copies; without it, Encode can only replace files in place.
pathMap pairs a local path with the path Emby reports for the same files, so
Emby libraries can be imported and Emby titles matched. embyInstallDirs lists
Emby Server folders whose bundled ffmpeg and ffprobe may be used.

embyLibraries.follow keeps the libraries in step with Emby's: each Emby movie or TV
library folder (through pathMap) is a library with "source": "emby" and "emby": its
Emby library id. Those entries are replaced on every sync (--emby-sync, run by the
pages when they load); libraries without a source are custom folders and are kept.
embyLibraries.types gives a type to a mixed Emby library, or "skip" to leave one out.

The earlier format, mediaRoots plus one movies/tvshows/downloads folder name for
every root, is still read and converted to the folders it used to imply. Without
the file, nothing is configured and the media features refuse to change anything.

Command line (used by the Settings page; each prints one JSON line):
  --show            current configuration and the state of each folder
  --write           validate a configuration from standard input and save it (root)
  --list PATH       subfolders of PATH, for the folder browser
  --exists          which of the paths in a JSON list from standard input are folders
  --emby-merge      {"config": ..., "libraries": Emby's libraries} from standard input: the
                    configuration with Emby's libraries merged in, and a report (nothing saved)
  --emby-sync       {"libraries": Emby's libraries}: merge them into the saved configuration and
                    save it if anything changed (root; only when embyLibraries.follow is on)
  --version         the installed Media Manager version
"""

import json
import os
from pathlib import Path
import re
import sys
import tempfile

CONFIG = Path("/etc/cockpit-media-manager/config.json")
TYPES = ("movies", "tvshows")
# Emby library types that hold video but say nothing about movies or TV: they need a type.
EMBY_ASSIGNABLE = ("mixed", "homevideos", "musicvideos")
MAX_ENTRIES = 64
# Media Manager's own rollback folder, created beside a file it replaces.
ROLLBACK_NAME = ".cockpit-originals"
# Audio Languages' rollback folder beside each video it updated.
AUDIO_ROLLBACK_NAME = ".cockpit-audio-originals"
# Working folders that Encode and Audio Languages create beside a video while they work. The audio
# prefix also covers AUDIO_ROLLBACK_NAME.
STAGING_PREFIXES = (".cockpit-encode-", ".cockpit-audio-")
# The defaults the earlier format implied; used only to convert it.
LEGACY_FOLDERS = {"movies": "movies", "tvshows": "tvshows", "downloads": "downloads"}
LEGACY_EXCLUDED = ("_scripts",)
LEGACY_EMBY = ("/opt/emby-server",)
LEGACY_ENCODED = ".cockpit-encoded"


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


def _legacy(raw, path):
    """Convert mediaRoots plus shared folder names into explicit libraries."""
    folders = {**LEGACY_FOLDERS, **(raw.get("folders") or {})}
    for kind, name in folders.items():
        if kind not in ("movies", "tvshows", "downloads") or not isinstance(name, str) or not name \
                or "/" in name or name in {".", ".."}:
            raise ValueError(f"{path}: the {kind} folder must be a single folder name.")
    roots = [_absolute(item, "mediaRoots", path) for item in _list(raw, "mediaRoots", (), path)]
    labels = {"movies": "Movies", "tvshows": "TV Shows"}
    libraries = [{"name": labels[kind] if len(roots) == 1 else f"{labels[kind]} ({root.name or root})",
                  "type": kind, "path": str(root / folders[kind])} for root in roots for kind in TYPES]
    converted = {"libraries": libraries, "downloads": [str(root / folders["downloads"]) for root in roots],
                 "excluded": [str(root / folders["downloads"] / "working") for root in roots]
                             + [str(root / name) for root in roots for name in LEGACY_EXCLUDED],
                 "embyInstallDirs": raw.get("embyInstallDirs", list(LEGACY_EMBY))}
    if roots:
        converted["encodedFolder"] = str(roots[0] / LEGACY_ENCODED)
    if "pathMap" in raw:
        converted["pathMap"] = raw["pathMap"]
    return converted


def parse(raw, path=CONFIG):
    """Validate a configuration object and return it in normalised form."""
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: expected a JSON object.")
    if "libraries" not in raw and ("mediaRoots" in raw or "folders" in raw):
        unknown = set(raw) - {"mediaRoots", "folders", "pathMap", "embyInstallDirs"}
        if unknown:
            raise ValueError(f"{path}: unknown setting {sorted(unknown)[0]}.")
        raw = _legacy(raw, path)
    unknown = set(raw) - {"libraries", "downloads", "excluded", "encodedFolder", "pathMap", "embyInstallDirs",
                          "embyLibraries"}
    if unknown:
        raise ValueError(f"{path}: unknown setting {sorted(unknown)[0]}.")
    libraries = []
    for item in _list(raw, "libraries", (), path):
        if (not isinstance(item, dict) or not {"name", "type", "path"} <= set(item)
                or not set(item) <= {"name", "type", "path", "source", "emby"}):
            raise ValueError(f"{path}: each library needs a name, type and path.")
        name = item["name"].strip() if isinstance(item["name"], str) else ""
        if not 0 < len(name) <= 60 or re.search(r"[\x00-\x1f]", name):
            raise ValueError(f"{path}: library names must be 1 to 60 characters.")
        if item["type"] not in TYPES:
            raise ValueError(f"{path}: library {name} must be a movies or tvshows library.")
        entry = {"name": name, "type": item["type"], "path": str(_absolute(item["path"], "libraries", path))}
        if item.get("source") is not None:
            if item["source"] != "emby" or not _emby_id(item.get("emby")):
                raise ValueError(f"{path}: library {name} has an unknown source.")
            entry.update(source="emby", emby=item["emby"])
        elif "emby" in item:
            raise ValueError(f"{path}: library {name} has an unknown source.")
        libraries.append(entry)
    downloads = [str(_absolute(item, "downloads", path)) for item in _list(raw, "downloads", (), path)]
    folders = [Path(item["path"]) for item in libraries] + [Path(p) for p in downloads]
    for i, a in enumerate(folders):
        if a == Path("/"):
            raise ValueError(f"{path}: / cannot be a library or downloads folder.")
        for b in folders[i + 1:]:
            if a == b or a.is_relative_to(b) or b.is_relative_to(a):
                raise ValueError(f"{path}: {a} and {b} overlap. Each library and downloads folder must be separate.")
    if len({item["name"].casefold() for item in libraries}) != len(libraries):
        raise ValueError(f"{path}: library names must be unique.")
    excluded = [str(_absolute(item, "excluded", path)) for item in _list(raw, "excluded", (), path)]
    if Path("/") in map(Path, excluded):
        raise ValueError(f"{path}: / cannot be excluded.")
    if len(set(excluded)) != len(excluded):
        raise ValueError(f"{path}: an excluded folder is listed twice.")
    encoded = raw.get("encodedFolder")
    if encoded in (None, ""):
        encoded = None
    else:
        encoded = str(_absolute(encoded, "encodedFolder", path))
        if any(Path(encoded) == f or Path(encoded).is_relative_to(f) for f in map(Path, downloads)):
            raise ValueError(f"{path}: the re-encoded copies folder cannot be inside a downloads folder.")
    pairs = []
    for item in _list(raw, "pathMap", (), path):
        if not isinstance(item, dict) or set(item) != {"local", "library"}:
            raise ValueError(f"{path}: pathMap entries need local and library paths.")
        pairs.append({"local": str(_absolute(item["local"], "pathMap", path)),
                      "library": str(_absolute(item["library"], "pathMap", path))})
    emby = [str(_absolute(item, "embyInstallDirs", path)) for item in _list(raw, "embyInstallDirs", (), path)]
    follow = raw.get("embyLibraries", {"follow": False, "types": {}})
    if (not isinstance(follow, dict) or set(follow) - {"follow", "types"} or not isinstance(follow.get("follow", False), bool)
            or not isinstance(follow.get("types", {}), dict) or len(follow.get("types", {})) > 200
            or any(not _emby_id(key) or value not in (*TYPES, "skip") for key, value in follow.get("types", {}).items())):
        raise ValueError(f"{path}: embyLibraries needs follow (true or false) and types (movies, tvshows or skip).")
    return {"libraries": libraries, "downloads": downloads, "excluded": excluded, "encodedFolder": encoded,
            "pathMap": pairs, "embyInstallDirs": emby,
            "embyLibraries": {"follow": follow.get("follow", False), "types": dict(follow.get("types", {}))}}


def _emby_id(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", value) is not None


def to_local(emby_path, pairs):
    """Emby's path for a folder as a path on this server, through the path mappings (the longest match)."""
    matches = [pair for pair in pairs if emby_path == pair["library"]
               or emby_path.startswith(pair["library"].rstrip("/") + "/")]
    if not matches:
        return emby_path
    pair = max(matches, key=lambda item: len(item["library"]))
    return pair["local"].rstrip("/") + emby_path[len(pair["library"].rstrip("/")):] or "/"


def _emby_list(value):
    """Emby's libraries as rename-formats' emby-libraries action gives them, checked."""
    if not isinstance(value, list) or len(value) > 200:
        raise ValueError("Expected Emby's library list.")
    libraries = []
    for item in value:
        if (not isinstance(item, dict) or not _emby_id(item.get("id")) or not isinstance(item.get("name"), str)
                or not isinstance(item.get("type"), str) or not isinstance(item.get("locations"), list)
                or len(item["locations"]) > 50 or any(not isinstance(loc, str) or not loc.startswith("/")
                                                       for loc in item["locations"])):
            raise ValueError("Emby returned an unexpected library list.")
        libraries.append(item)
    return libraries


def emby_merge(config, emby):
    """config with its Emby libraries replaced by emby (Emby's library list, see _emby_list).
    Custom libraries are kept, and win over an Emby folder inside or around them; one at exactly
    an Emby folder becomes Emby's. Returns the
    configuration and a report: one row per Emby folder with its local path and what happened."""
    config = parse(config)
    types = config["embyLibraries"]["types"]
    emby = _emby_list(emby)
    # A custom library at exactly an Emby folder (added by hand or imported earlier) becomes
    # Emby's, so following Emby doesn't leave every library reported as overlapping.
    wanted = {to_local(location, config["pathMap"]) for library in emby
              if types.get(library["id"]) != "skip"
              and (types.get(library["id"]) in TYPES or library["type"] in TYPES)
              for location in library["locations"]}
    custom = [item for item in config["libraries"] if item.get("source") != "emby"
              and not (item["path"] in wanted and Path(item["path"]).is_dir())]
    taken = [Path(item["path"]) for item in custom] + [Path(p) for p in config["downloads"]]
    names = {item["name"].casefold() for item in custom}
    added, report = [], []
    for library in emby:
        chosen = types.get(library["id"])
        kind = chosen or (library["type"] if library["type"] in TYPES else None)
        for index, location in enumerate(library["locations"]):
            local = to_local(location, config["pathMap"])
            row = {"id": library["id"], "library": library["name"][:60], "embyType": library["type"],
                   "type": kind, "emby": location, "path": local}
            folder = Path(local)
            clash = next((other for other in taken if folder == other or folder.is_relative_to(other)
                          or other.is_relative_to(folder)), None)
            if chosen == "skip":
                row["status"] = "skipped"
            elif library["type"] not in TYPES and library["type"] not in EMBY_ASSIGNABLE:
                row["status"] = "unsupported"
            elif kind is None:
                row["status"] = "needs type"
            elif not folder.is_dir() or folder.is_symlink():
                row["status"] = "not found"
            elif clash is not None:
                row["status"] = "overlaps"
                row["overlaps"] = str(clash)
            else:
                base = library["name"].strip()[:60] or "Library"
                name = base if len(library["locations"]) == 1 else f"{base[:54]} {index + 1}"
                number = 2
                while name.casefold() in names:
                    name = f"{base[:54]} ({number})"
                    number += 1
                names.add(name.casefold())
                taken.append(folder)
                added.append({"name": name, "type": kind, "path": local, "source": "emby", "emby": library["id"]})
                row["status"] = "used"
                row["name"] = name
            report.append(row)
    merged = parse({**config, "libraries": custom + added})
    return merged, report


def read(path=CONFIG):
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = {}
    return parse(raw, path)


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
    """Report which folders exist so the Settings page can warn about them."""
    def state(folder):
        p = Path(folder)
        return {"path": folder, "exists": p.is_dir() and not p.is_symlink(), "available": available(p)}
    return {"config": config,
            "libraries": [state(item["path"]) for item in config["libraries"]],
            "downloads": [state(item) for item in config["downloads"]],
            "excluded": [state(item) for item in config["excluded"]],
            "encoded": state(config["encodedFolder"]) if config["encodedFolder"] else None}


def list_folders(value):
    folder = _absolute(value, "folder", "browser")
    if not folder.is_dir():
        raise ValueError(f"{folder} is not a folder.")
    entries = []
    try:
        with os.scandir(folder) as items:
            for item in items:
                if not item.name.startswith(".") and item.is_dir(follow_symlinks=False):
                    entries.append(item.name)
    except PermissionError:
        raise ValueError(f"{folder} cannot be read by this account.") from None
    return {"path": str(folder), "parent": str(folder.parent) if folder != folder.parent else None,
            "folders": sorted(entries, key=str.casefold)[:2000], "truncated": len(entries) > 2000}


# Values used by the other helpers, in the shapes they need.
def _apply(config):
    global CONFIG_DATA, LIBRARIES, DOWNLOADS, EXCLUDED, ENCODED, PATH_MAP, EMBY_BUNDLES
    CONFIG_DATA = config
    LIBRARIES = tuple((Path(item["path"]), item["type"], item["name"]) for item in config["libraries"])
    DOWNLOADS = tuple(Path(p) for p in config["downloads"])
    EXCLUDED = tuple(Path(p) for p in config["excluded"])
    ENCODED = Path(config["encodedFolder"]) if config["encodedFolder"] else None
    PATH_MAP = [(item["local"], item["library"]) for item in config["pathMap"]]
    EMBY_BUNDLES = tuple(Path(p) for p in config["embyInstallDirs"])


def library_of(path):
    """The deepest configured library containing path, as (folder, type, name), or None."""
    path = Path(path)
    matches = [lib for lib in LIBRARIES if path == lib[0] or path.is_relative_to(lib[0])]
    return max(matches, key=lambda lib: len(lib[0].parts)) if matches else None


def in_downloads(path):
    path = Path(path)
    return any(path == d or path.is_relative_to(d) for d in DOWNLOADS)


def is_excluded(path):
    """True for anything that must never be scanned or changed: a configured excluded
    folder, the re-encoded copies folder, or Media Manager's own rollback and working folders
    (Encode's and Audio Languages')."""
    path = Path(path)
    inside = lambda folder: path == folder or path.is_relative_to(folder)  # noqa: E731
    return (any(inside(folder) for folder in EXCLUDED) or (ENCODED is not None and inside(ENCODED))
            or ROLLBACK_NAME in path.parts or any(part.startswith(STAGING_PREFIXES) for part in path.parts))


def available(folder):
    """A configured folder is usable when it is a real, non-empty folder. An empty
    folder usually means its filesystem is not mounted, so nothing is written there."""
    folder = Path(folder)
    try:
        if folder.is_symlink() or not folder.is_dir():
            return False
        with os.scandir(folder) as items:
            return any(True for _ in items)
    except OSError:
        return False


def managed(path):
    """True when path is inside a library or downloads folder that is available."""
    path = Path(path)
    return any((path == f or path.is_relative_to(f)) and available(f)
               for f in (*(lib[0] for lib in LIBRARIES), *DOWNLOADS))


try:
    _apply(read())
    LOAD_ERROR = None
except ValueError as error:
    # An invalid file disables media changes but must not stop it being repaired.
    _apply(parse({}))
    LOAD_ERROR = str(error)


def _require_root(message):
    if os.geteuid() != 0:
        raise ValueError(message)


def cli(args, stdin):
    """One command (see the module note); returns its result or raises ValueError."""
    if args == ["--show"]:
        result = describe(CONFIG_DATA)
        result["error"] = LOAD_ERROR
    elif args == ["--write"]:
        _require_root("Saving library settings requires administrative access.")
        result = describe(write(json.loads(stdin.readline(1024 * 1024)), CONFIG))
    elif len(args) == 2 and args[0] == "--list":
        result = list_folders(args[1])
    elif args == ["--version"]:
        # The release root holds VERSION: libexec/cockpit-disk-usage-queue/site_config.py
        text = (Path(__file__).resolve().parents[2] / "VERSION").read_text(encoding="utf-8").strip()
        if not re.fullmatch(r"\d+\.\d+\.\d+", text):
            raise ValueError("The installed version is not recognised.")
        result = {"version": text}
    elif args in (["--emby-merge"], ["--emby-sync"]):
        request = json.loads(stdin.readline(4 * 1024 * 1024))
        if not isinstance(request, dict):
            raise ValueError("Expected a JSON object.")
        if args == ["--emby-merge"]:
            merged, report = emby_merge(request.get("config"), request.get("libraries"))
            result = {"config": merged, "report": report}
        else:
            if LOAD_ERROR:
                raise ValueError("The saved library settings are invalid. Fix them in Settings first.")
            if not CONFIG_DATA["embyLibraries"]["follow"]:
                result = {**describe(CONFIG_DATA), "changed": False, "report": []}
            else:
                merged, report = emby_merge(CONFIG_DATA, request.get("libraries"))
                changed = merged != CONFIG_DATA
                if changed:
                    _require_root("Updating libraries from Emby requires administrative access.")
                    merged = write(merged, CONFIG)
                result = {**describe(merged), "changed": changed, "report": report}
    elif args == ["--exists"]:
        paths = json.loads(stdin.readline(1024 * 1024))
        if not isinstance(paths, list) or len(paths) > 200:
            raise ValueError("Expected a list of paths.")
        result = {p: isinstance(p, str) and p.startswith("/") and Path(p).is_dir() for p in paths}
    else:
        raise ValueError("Usage: site_config.py --show | --write | --list PATH | --exists | --emby-merge | --emby-sync")
    return result


if __name__ == "__main__":
    try:
        print(json.dumps({"result": cli(sys.argv[1:], sys.stdin)}))
    except (OSError, ValueError) as error:
        print(json.dumps({"error": str(error)}))
