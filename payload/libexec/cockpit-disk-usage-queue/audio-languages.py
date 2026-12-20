from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import sys
import tempfile
import time
import uuid

import sqlite3

import encoder
import file_dates
import site_config

STATE = Path.home() / ".local/state/cockpit-disk-usage/audio-languages"
FORMATS = {".mkv", ".mp4", ".m4v", ".mov"}
TOOLS = ["/usr/bin/ionice", "-c", "3", "/usr/bin/nice", "-n", "15"]
MKVMERGE = "/usr/bin/mkvmerge"
# Rollback copies are kept here, beside each updated video, until restored or deleted.
ORIGINALS = ".cockpit-audio-originals"
DELETE_AGES = (7, 30, 90)
PROTECTED = re.compile(r"\b(?:commentary|audio description|descriptive audio|original audio|"
                       r"bilingual|multilingual|dual[ -]audio)\b", re.I)
IGNORED_TAGS = re.compile(r"^(?:encoder$|duration(?:-|$)|_statistics_|bps(?:-|$)|"
                          r"number_of_(?:frames|bytes)(?:-|$)|compatible_brands$|major_brand$|minor_version$)", re.I)


def emit(data):
    print(json.dumps(data, ensure_ascii=True), flush=True)


def write_json(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=STATE, delete_on_close=False) as output:
        json.dump(data, output)
        output.flush()
        os.fsync(output.fileno())
        os.replace(output.name, path)


def read_json(path, default=None):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def own_configuration():
    return read_json(STATE / "libraries.json", {"libraries": [], "shortcuts": [],
                                               "excluded": [], "torrent": []})


def configuration():
    """Libraries, downloads and excluded folders come from Media Manager Settings when
    any are configured there; only shortcuts stay specific to this page."""
    own = own_configuration()
    if not (site_config.LIBRARIES or site_config.DOWNLOADS):
        return own
    libraries = [{"name": name, "path": str(folder)} for folder, _, name in site_config.LIBRARIES]
    for index, folder in enumerate(site_config.DOWNLOADS, 1):
        libraries.append({"name": "Downloads" if len(site_config.DOWNLOADS) == 1 else f"Downloads {index}",
                          "path": str(folder)})
    libraries = [row for row in libraries if site_config.available(row["path"])]
    roots = [Path(row["path"]) for row in libraries]
    return {"libraries": libraries,
            "shortcuts": [row for row in own.get("shortcuts", [])
                          if any(Path(row["path"]).is_relative_to(root) for root in roots)],
            "excluded": [str(p) for p in site_config.EXCLUDED],
            "torrent": [str(p) for p in site_config.DOWNLOADS],
            "managed": True}


def identity(path):
    info = Path(path).lstat()
    return ":".join(map(str, (info.st_dev, info.st_ino, info.st_size,
                             info.st_mtime_ns, info.st_ctime_ns)))


def encode_database():
    # A standalone Audio Languages install has no Encode queue. When Media
    # Manager provides one, use its existing transaction lock for replacement.
    return sqlite3.connect(STATE.parent / "queue.sqlite3", timeout=10)


def media_tools():
    """(ffmpeg, ffprobe, folder to run them in) from the shared FFmpeg lookup: PATH, else
    an Emby install folder from Settings."""
    try:
        return encoder.ffmpeg_tools()
    except ValueError:
        raise ValueError("FFmpeg and FFprobe were not found. Install FFmpeg, "
                         "or add an Emby install folder in Settings.") from None


def run(args, timeout=7200, cwd=None):
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout, cwd=cwd)
    if result.returncode or result.stderr:
        raise ValueError((result.stderr or result.stdout).strip()[-1000:] or "Media command failed.")
    return result.stdout


def language_rows():
    rows = json.loads(Path("/usr/share/iso-codes/json/iso_639-2.json").read_text())["639-2"]
    return [row for row in rows if row["alpha_3"] not in {"und", "mul", "mis", "zxx", "qaa-qtz"}]


def languages():
    return {row[key].casefold(): row["alpha_3"] for row in language_rows()
            for key in ("alpha_2", "alpha_3", "bibliographic", "name") if key in row}


def layout(root, path, config=None):
    config = configuration() if config is None else config
    library = Path(root)
    entry = next((row for row in config["libraries"] if row["path"] == root), None)
    if (not entry or (entry.get("mount") and not Path(entry["mount"]).is_mount())
            or not path.is_relative_to(library) or path.resolve(strict=True) != path):
        raise ValueError("The selected library or path is no longer available.")
    if (any(part.startswith(".") for part in path.parts[1:])
            or any(path.is_relative_to(excluded) for excluded in config["excluded"])):
        raise ValueError("This folder is outside the scan scope.")
    if any((parent / ".ignore").exists() for parent in (path, *path.parents)
           if parent != Path("/")):
        raise ValueError("The folder is excluded from the library.")


def probe(path, quick=False):
    entries = ["-read_intervals", "%+#1"] if quick else ["-show_chapters", "-show_format",
                                                       "-show_data_hash", "sha256"]
    _, ffprobe, cwd = media_tools()
    return json.loads(run(TOOLS + [ffprobe, "-v", "error"] + entries + ["-show_streams", "-of", "json", str(path)],
                          60, cwd))


def track_plan(data, keep, codes):
    audio = [stream for stream in data["streams"] if stream["codec_type"] == "audio"]
    if not any(s["codec_type"] == "video" and not s["disposition"].get("attached_pic")
               for s in data["streams"]):
        return [], [], None
    retained = []
    removed = []
    preferred = []
    for stream in audio:
        tags = {key.lower(): value for key, value in stream.get("tags", {}).items()}
        label = tags.get("language", "und")
        language = codes.get(label.lower().split("-")[0])
        title = tags.get("title") or tags.get("handler_name", "")
        protected = (PROTECTED.search(title)
                     or any(stream["disposition"].get(key)
                            for key in ("comment", "visual_impaired", "descriptions", "hearing_impaired"))
                     or any(codes.get(word.casefold()) in keep for word in re.findall(r"\b[^\W\d_]+\b", title)))
        item = {"index": stream["index"], "language": label, "codec": stream.get("codec_name", ""),
                "title": title}
        if language and language not in keep and not protected:
            removed.append(item)
        else:
            retained.append(item)
        if language in keep:
            preferred.append(stream)
    default = None
    if preferred and any(s["disposition"].get("default") and s["index"] in
                         {track["index"] for track in removed} for s in audio):
        default = next((s["index"] for s in preferred if not PROTECTED.search(s.get("tags", {}).get("title", ""))
                        and not any(s["disposition"].get(key) for key in
                                    ("comment", "visual_impaired", "descriptions", "hearing_impaired"))), None)
        if default is None:
            return retained, [], None
    return retained, removed if preferred else [], default


def downloads(item, config=None):
    config = configuration() if config is None else config
    return any(Path(item["path"]).is_relative_to(path) for path in config["torrent"])


def torrent_paths():
    """Files in qBittorrent's queue, read with the connection saved in Settings."""
    helper = Path(__file__).resolve().parents[1] / "qbittorrent-cockpit"
    revision = None

    def request(payload):
        response = subprocess.run([sys.executable, "-I", str(helper), "--cockpit"],
                                  input=json.dumps({**payload, "revision": revision}) + "\n", text=True,
                                  capture_output=True, check=True, timeout=76)
        result = json.loads(response.stdout)
        if "error" in result:
            raise ValueError("qBittorrent did not return a complete queue.")
        return result

    connection = request({"action": "connection"})
    if not connection.get("configured"):
        raise ValueError("No qBittorrent connection is saved.")
    revision = connection["revision"]

    def snapshot():
        return {row["hash"]: row["save_path"] for row in request({"action": "overview"})["torrents"]}

    contents = set()
    before = snapshot()
    for key, save in before.items():
        detail = request({"action": "details", "hash": key})
        if detail["torrent"]["save_path"] != save or not detail["files"]:
            raise ValueError("qBittorrent file paths could not be verified.")
        for file in detail["files"]:
            name = Path(file["name"])
            if not Path(save).is_absolute() or name.is_absolute() or ".." in name.parts:
                raise ValueError("qBittorrent reported an unexpected path.")
            contents.add((Path(save) / name).resolve())
    if before != snapshot():
        raise ValueError("The qBittorrent queue changed during lookup.")
    return contents


def torrent_checks(items):
    try:
        paths = torrent_paths()
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return {item["path"]: "unchecked" for item in items}
    return {item["path"]: "queued" if Path(item["path"]).resolve() in paths else "clear"
            for item in items}


def search_settings(request, codes, allow_empty=False):
    roots = request.get("roots", [])
    folders = request.get("folders", [request.get("folder", "")])
    keep_text = request["keep"]
    if (not isinstance(roots, list) or len(roots) > 100 or any(not isinstance(root, str) for root in roots)
            or not isinstance(folders, list) or len(folders) > 100
            or any(not isinstance(folder, str) for folder in folders)
            or not isinstance(keep_text, str)):
        raise ValueError("Enter up to 100 folder paths or select library shortcuts.")
    folders = list(dict.fromkeys(folder.strip() for folder in folders if folder.strip()))
    if not folders and not roots and not allow_empty:
        raise ValueError("Select a library or enter at least one folder.")
    tokens = [name.strip().casefold() for name in keep_text.split(",")]
    keep = sorted({codes[name] for name in tokens if name in codes})
    if not keep or any(name not in codes for name in tokens):
        raise ValueError("Enter one or more known languages, separated by commas (e.g. English, French).")
    # "Added": None scans everything; 7, 30, 90 or 365 scans only videos added that many days ago or since.
    return {"roots": list(dict.fromkeys(roots)), "folders": folders, "keep": keep_text,
            "added": file_dates.days(request.get("added"))}, keep


def library_for(path, config):
    matches = [row for row in config["libraries"] if path.is_relative_to(row["path"])]
    if not matches:
        raise ValueError(f"Configure a library containing this folder first: {path}")
    return max(matches, key=lambda row: len(Path(row["path"]).parts))


def search_scopes(settings, config):
    scopes = {}
    for entry in settings["folders"] or settings["roots"]:
        path = Path(entry)
        root = library_for(path, config)["path"]
        layout(root, path, config)
        if not path.is_dir():
            raise ValueError(f"Enter a folder path: {entry}")
        scopes[path] = root
    return [(path, root) for path, root in scopes.items()
            if not any(parent in scopes for parent in path.parents)]


def browse(folder):
    config = configuration()
    if not folder:
        return {"path": "", "parent": "", "selectable": False,
                "folders": config["libraries"]}
    path = Path(folder)
    entry = library_for(path, config)
    mount = Path(entry["path"])
    search_scopes({"folders": [folder]}, config)
    breadcrumbs = [{"label": entry["name"], "path": str(mount)}]
    current = mount
    for part in path.relative_to(mount).parts:
        current /= part
        breadcrumbs.append({"label": part, "path": str(current)})
    folders = []
    for child in path.iterdir():
        if child.name.startswith(".") or child.is_symlink() or not child.is_dir():
            continue
        try:
            search_scopes({"folders": [str(child)]}, config)
        except (OSError, ValueError):
            continue
        folders.append({"name": child.name, "path": str(child)})
    return {"path": str(path), "parent": "" if path == mount else str(path.parent),
            "selectable": True, "breadcrumbs": breadcrumbs,
            "folders": sorted(folders, key=lambda child: child["name"].casefold())}


def parse_configuration(request):
    def folder(value):
        path = Path(value.strip())
        if (not path.is_absolute() or path == Path("/") or ".." in path.parts
                or any(part.startswith(".") for part in path.parts[1:])):
            raise ValueError(f"Enter an absolute, non-hidden folder path: {value}")
        return str(path)

    def named(key, max_parts):
        entries = {}
        for line in request[key].splitlines():
            if not line.strip():
                continue
            parts = [part.strip() for part in line.split("|", max_parts - 1)]
            if len(parts) < 2 or not parts[0]:
                raise ValueError("Use Name | /absolute/path, one entry per line.")
            path = folder(parts[1])
            row = {"name": parts[0], "path": path}
            if len(parts) == 3 and parts[2]:
                row["mount"] = folder(parts[2])
                if not Path(path).is_relative_to(row["mount"]):
                    raise ValueError("The required mount must contain the library.")
            entries[path] = row
        return list(entries.values())

    config = {"libraries": named("libraries", 3), "shortcuts": named("shortcuts", 2)}
    for key in ("excluded", "torrent"):
        config[key] = list(dict.fromkeys(folder(line) for line in request[key].splitlines() if line.strip()))
    if not config["libraries"] or any(len(value) > 100 for value in config.values()):
        raise ValueError("Configure 1–100 libraries and up to 100 entries in each other list.")
    for row in config["libraries"]:
        if Path(row["path"]).exists():
            if not Path(row["path"]).is_dir():
                raise ValueError(f"Library is not a folder: {row['path']}")
            if not row.get("mount") or Path(row["mount"]).is_mount():
                layout(row["path"], Path(row["path"]), config)
    for path in [row["path"] for row in config["shortcuts"]] + config["excluded"] + config["torrent"]:
        library_for(Path(path), config)
    return config


def scan(request, codes):
    config = configuration()
    settings, keep = search_settings(request, codes)
    scopes = search_scopes(settings, config)
    earliest = file_dates.since(settings["added"])
    entries = []
    skips = []
    errors = checked = older = 0
    categories = {"ready": 0, "noKeep": 0, "protected": 0, "clean": 0}

    def note(error):
        nonlocal errors
        errors += 1
        if len(skips) < 30:
            skips.append(str(error))

    for path, _ in scopes:
        for directory, dirs, files in os.walk(path, onerror=note):
            if ".ignore" in files:
                dirs.clear()
                continue
            dirs[:] = sorted(d for d in dirs if not d.startswith(".")
                             and not any((Path(directory) / d).is_relative_to(excluded)
                                         for excluded in config["excluded"]))
            for name in sorted(files):
                source = Path(directory) / name
                if name.startswith(".") or source.suffix.lower() not in FORMATS or source.is_symlink():
                    continue
                info = when = None
                if earliest is not None:
                    # Older videos are counted but never probed.
                    try:
                        info = source.lstat()
                        when = file_dates.added(source, info)
                    except OSError as error:
                        note(f"{source}: {error}")
                        continue
                    if when < earliest:
                        older += 1
                        continue
                checked += 1
                if checked == 1 or checked % 20 == 0:
                    emit({"progress": f"Scanned {checked:,} videos · {directory}"})
                try:
                    info = info or source.lstat()
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    root = library_for(source, config)["path"]
                    layout(root, source, config)
                    fingerprint = identity(source)
                    data = probe(source, quick=True)
                    retained, removed, default = track_plan(data, keep, codes)
                    if fingerprint != identity(source):
                        raise ValueError("File changed during the scan")
                    if removed:
                        entries.append({"id": str(len(entries)), "path": str(source), "root": root,
                                        "fingerprint": fingerprint, "retained": retained,
                                        "removed": removed, "default": default,
                                        "added": when if when is not None else file_dates.added(source, info)})
                    else:
                        audio_codes = [codes.get(s.get("tags", {}).get("language", "").lower().split("-")[0])
                                       for s in data["streams"] if s["codec_type"] == "audio"]
                        if not any(code in keep for code in audio_codes):
                            categories["noKeep"] += 1
                        elif any(code not in keep for code in audio_codes):
                            categories["protected"] += 1
                        else:
                            categories["clean"] += 1
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    note(f"{source}: {error}")
    downloads_entries = [entry for entry in entries if downloads(entry, config)]
    if downloads_entries:
        emit({"progress": "Checking Downloads against the local qBittorrent queue…"})
        statuses = torrent_checks(downloads_entries)
        for entry in downloads_entries:
            entry["torrent"] = statuses[entry["path"]]
    categories["ready"] = sum(entry.get("torrent", "clear") == "clear" for entry in entries)
    preview = {"revision": uuid.uuid4().hex, "keep": keep, "entries": entries, "config": config}
    with tempfile.NamedTemporaryFile(mode="w", dir=STATE) as output:
        json.dump(preview, output)
        output.flush()
        os.link(output.name, STATE / preview["revision"])
    return {**{key: preview[key] for key in ("revision", "keep", "entries")},
            "checked": checked, "errors": errors, "skips": skips, "categories": categories,
            "added": settings["added"], "older": older}


def tags(values):
    return {key.lower(): value for key, value in values.get("tags", {}).items()
            if not IGNORED_TAGS.search(key)}


def stream_info(stream):
    fields = ("codec_name", "codec_type", "profile", "width", "height", "pix_fmt", "field_order",
              "color_range", "color_space", "color_transfer", "color_primaries", "chroma_location",
              "sample_aspect_ratio", "channels", "channel_layout", "sample_rate", "extradata_hash",
              "side_data_list", "time_base", "disposition")
    return {**{key: stream.get(key) for key in fields}, "tags": tags(stream)}


def packets(path, streams):
    digests = {stream["index"]: (hashlib.sha256(), hashlib.sha256()) for stream in streams}
    seen = set()
    _, ffprobe, cwd = media_tools()
    with tempfile.TemporaryFile() as errors:
        command = ["/usr/bin/timeout", "7200s", *TOOLS, ffprobe, "-v", "error", "-show_packets", "-show_data_hash", "sha256",
                           "-show_entries", "packet=stream_index,pts,dts,duration,flags,data_hash:packet_side_data",
                           "-of", "compact=p=1:nk=0", str(path)]
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors, cwd=cwd) as child:
            current = None
            pending = b""
            try:
                for line in child.stdout:
                    if line.startswith(b"packet|stream_index="):
                        if pending:
                            raise ValueError("A packet was missing its verification hash.")
                        index, rest = line[len(b"packet|stream_index="):].split(b"|", 1)
                        index = int(index)
                        seen.add(index)
                        current = digests.get(index)
                    elif line.startswith(b"packet|") or not line.strip():
                        raise ValueError("Unexpected packet verification output.")
                    else:
                        rest = line
                    pending += rest
                    if b"data_hash=SHA256:" not in pending:
                        continue
                    if current is not None:
                        fields = pending.strip().split(b"|")
                        timing = tuple(field for field in fields
                                       if field.startswith((b"pts=", b"dts=", b"duration=")))
                        payload = tuple(field for field in fields if field not in timing)
                        current[0].update(repr(payload).encode() + b"\n")
                        current[1].update(repr(timing).encode() + b"\n")
                    pending = b""
                if pending:
                    raise ValueError("A packet was missing its verification hash.")
            except BaseException:
                child.kill()
                raise
            status = child.wait()
        errors.seek(0)
        if status or errors.read(1):
            raise ValueError("Could not verify every retained packet.")
    if any(stream["index"] not in seen and stream["codec_type"] in {"video", "audio"}
           for stream in streams):
        raise ValueError("A retained video or audio stream had no packets.")
    return [tuple(digest.digest() for digest in pair) for pair in digests.values()]


def validate(source, output, before, streams, default):
    after = probe(output)
    expected = [stream_info(stream) for stream in streams]
    for item, stream in zip(expected, streams, strict=True):
        if stream["index"] == default:
            item["disposition"] = {**item["disposition"], "default": 1}
    if expected != [stream_info(stream) for stream in after["streams"]]:
        raise ValueError("Retained stream metadata, flags, or codec configuration changed.")
    if before.get("chapters") != after.get("chapters") or tags(before["format"]) != tags(after["format"]):
        raise ValueError("Chapters or container metadata changed.")
    original = packets(source, streams)
    remuxed = packets(output, after["streams"])
    if original != remuxed:
        payload = any(a[0] != b[0] for a, b in zip(original, remuxed))
        timing = any(a[1] != b[1] for a, b in zip(original, remuxed))
        reason = "data and timing" if payload and timing else "data" if payload else "timing"
        raise ValueError(f"Retained packet {reason} changed.")


def remux(source, output, streams, default):
    ffmpeg, _, cwd = media_tools()
    command = TOOLS + [ffmpeg, "-v", "error", "-nostdin", "-xerror", "-n",
                       "-copyts", "-i", str(source)]
    for index, stream in enumerate(streams):
        flags = {name for name, enabled in stream["disposition"].items() if enabled}
        if stream["index"] == default:
            flags.add("default")
        command += ["-map", f"0:{stream['index']}", f"-disposition:{index}",
                    "+".join(sorted(flags)) or "0"]
    run(command + ["-map_metadata", "0", "-map_chapters", "0", "-c", "copy",
                   "-copy_unknown", "-avoid_negative_ts", "disabled", str(output)], cwd=cwd)


def remux_matroska(source, output, before, dropped, default, codes):
    command = TOOLS + [MKVMERGE]
    info = json.loads(run(command + ["-J", str(source)], 60))
    if info.get("errors") or info.get("warnings"):
        raise ValueError("Matroska reported identification problems.")
    tracks = [track for track in info["tracks"] if track["type"] == "audio"]
    audio = [stream for stream in before["streams"] if stream["codec_type"] == "audio"]
    if len(tracks) != len(audio):
        raise ValueError("The remux tools disagree about the audio tracks.")
    retained = []
    flags = []
    for track, stream in zip(tracks, audio, strict=True):
        props = track["properties"]
        language = stream.get("tags", {}).get("language", "und")
        ietf = props.get("language_ietf", language).split("-")[0].lower()
        if (props.get("audio_channels") != stream.get("channels")
                or props.get("language", "und") != language
                or (stream["index"] in dropped and codes.get(ietf) != codes.get(language.lower()))):
            raise ValueError("The remux tools disagree about audio track metadata.")
        if stream["index"] not in dropped:
            retained.append(str(track["id"]))
            if stream["index"] == default:
                flags = ["--default-track-flag", f"{track['id']}:1"]
    run(command + ["--quiet", "--normalize-language-ietf", "off",
                   "--engage", "dont_normalize_parameter_sets",
                   "--engage", "keep_dolby_vision_layers_separate",
                   "--engage", "keep_whitespaces_in_text_subtitles",
                   "-o", str(output), "--audio-tracks", ",".join(retained), *flags, str(source)])


def attributes(source, output):
    old = source.stat()
    new = output.stat()
    uid = old.st_uid if old.st_uid != new.st_uid else -1
    gid = old.st_gid if old.st_gid != new.st_gid else -1
    try:
        if uid != -1 or gid != -1:
            os.chown(output, uid, gid)
    except OSError:
        # Bind-mounted NAS IDs may be unmapped. Changing such an ID is safe
        # only when its permission entry is identical to the fallback entry.
        permissions = {1: (old.st_mode >> 6) & 7, 4: (old.st_mode >> 3) & 7, 32: old.st_mode & 7}
        if "system.posix_acl_access" in os.listxattr(source):
            acl = os.getxattr(source, "system.posix_acl_access")
            permissions.update((tag, mode) for tag, mode, _ in struct.iter_unpack("<HHI", acl[4:]))
        if (old.st_mode & 0o7000 or uid not in {-1, 65534} or gid not in {-1, 65534}
                or (uid != -1 and permissions[1] != permissions[32])
                or (gid != -1 and (permissions[4] & permissions.get(16, 7)) != permissions[32])):
            raise ValueError("Cannot preserve the file's owning user or group access.") from None
    run(["/usr/bin/cp", "--attributes-only", "--preserve=mode,timestamps,xattr", "--",
         str(source), str(output)])
    xattrs = lambda path: {key: os.getxattr(path, key) for key in os.listxattr(path)}
    if (stat.S_IMODE(output.stat().st_mode) != stat.S_IMODE(old.st_mode)
            or output.stat().st_mtime_ns != old.st_mtime_ns or xattrs(source) != xattrs(output)):
        raise ValueError("Cannot preserve permissions, timestamp, or extended attributes.")


def match(source, item):
    layout(item["root"], source)
    if (source.suffix.lower() not in FORMATS or identity(source) != item["fingerprint"]
            or source.lstat().st_nlink != 1 or not stat.S_ISREG(source.lstat().st_mode)):
        raise ValueError("This video changed or is hard-linked. Scan again before applying.")


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def journal(record):
    with (STATE / "replacements.jsonl").open("a") as output:
        print(json.dumps(record), file=output)
        output.flush()
        os.fsync(output.fileno())


def history():
    records = {}
    try:
        with (STATE / "replacements.jsonl").open() as source:
            for line in source:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                key = row.get("id") or row["backup"]
                records.pop(key, None)
                records[key] = row
    except FileNotFoundError:
        pass
    for row in records.values():
        if row.get("status") != "prepared" or "replacement" not in row:
            continue
        try:
            actual = identity(Path(row["path"]))
            # Replacing the video drops the original's link count, which changes its change time, so
            # the original is matched without it (as the replacement is) and its identity refreshed.
            original = identity(Path(row["backup"]))
            if (actual.rsplit(":", 1)[0] == row["replacement"].rsplit(":", 1)[0]
                    and original.rsplit(":", 1)[0] == row["original"].rsplit(":", 1)[0]):
                row.update(status="updated", replacement=actual, original=original)
        except OSError:
            pass
    return records


def restore(key):
    row = history().get(key)
    if not row or row.get("status") != "updated":
        raise ValueError("This replacement does not have a verified restore record.")
    source, saved = Path(row["path"]), Path(row["backup"])
    config = configuration()
    layout(library_for(source, config)["path"], source, config)
    # The original comes back only from the rollback folder beside the video (as delete_original
    # checks), so an altered record can't move another file into the library.
    if saved.parent != source.parent / ORIGINALS or saved.name.startswith("."):
        raise ValueError("The original is not in the expected rollback folder.")
    if downloads(row) and torrent_checks([row])[row["path"]] != "clear":
        raise ValueError("Downloads must be verified clear of the torrent queue before restoring.")
    with closing(encode_database()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if active_encode(db, source):
            raise ValueError("This video has an active or queued encode.")
        if (saved.resolve(strict=True) != saved or identity(saved) != row["original"]
                or identity(source) != row["replacement"]
                or source.lstat().st_nlink != 1):
            raise ValueError("The replacement or original changed; restore was blocked.")
        os.replace(saved, source)
        sync_directory(saved.parent)
        sync_directory(source.parent)
        journal({**row, "status": "restored"})
    return {"path": str(source)}


def kept_since(row):
    """When the rollback copy was made: the record's time, else the copy's change time (the moment it
    was linked), which every record holds in its identity."""
    if isinstance(row.get("at"), int):
        return row["at"]
    try:
        return int(row["original"].rsplit(":", 1)[1]) // 10**9
    except (KeyError, ValueError, IndexError, AttributeError):
        return None


def delete_original(row):
    """Delete one rollback copy. Only for an updated video that is still exactly the replacement
    this plugin wrote, with the copy unchanged in its own folder beside it. Returns bytes freed."""
    if row.get("status") != "updated" or "backup" not in row or "replacement" not in row:
        raise ValueError("Only the original of an updated video can be deleted.")
    source, saved = Path(row["path"]), Path(row["backup"])
    config = configuration()
    layout(library_for(source, config)["path"], source, config)
    if saved.parent != source.parent / ORIGINALS or saved.name.startswith("."):
        raise ValueError("The original is not in the expected rollback folder.")
    # The video must be the same file, size and modification time as the replacement this plugin
    # wrote (its change time may move, for example when tags are read into extended attributes).
    if (identity(source).rsplit(":", 1)[0] != row["replacement"].rsplit(":", 1)[0]
            or saved.resolve(strict=True) != saved or identity(saved) != row["original"]):
        raise ValueError("The video or its original changed since the update, so the original was kept.")
    size = saved.lstat().st_size
    saved.unlink()
    sync_directory(saved.parent)
    journal({**row, "status": "original deleted", "deletedAt": int(time.time())})
    folder = saved.parent
    try:
        if {child.name for child in folder.iterdir()} <= {".ignore"}:
            (folder / ".ignore").unlink(missing_ok=True)
            folder.rmdir()
            sync_directory(source.parent)
    except OSError:
        pass  # Another copy appeared, or the folder is in use; it stays.
    return size


def delete_originals(request):
    """Delete one rollback copy by record id, or every one kept for at least N days."""
    records = history()
    if "days" in request:
        days = request["days"]
        if days not in DELETE_AGES:
            raise ValueError("Choose 7, 30 or 90 days.")
        cutoff = time.time() - days * 86400
        rows = [row for row in records.values() if row.get("status") == "updated"
                and kept_since(row) is not None and kept_since(row) <= cutoff]
    else:
        row = records.get(request.get("id"))
        if not row or row.get("status") != "updated":
            raise ValueError("This record has no original that can be deleted.")
        rows = [row]
    deleted = freed = 0
    problems = []
    for row in rows:
        try:
            freed += delete_original(row)
            deleted += 1
        except (OSError, ValueError) as error:
            problems.append((row["path"], "The video or its original is no longer there, so nothing was deleted."
                             if isinstance(error, FileNotFoundError) else str(error)))
    if "id" in request and problems:
        raise ValueError(problems[0][1])
    return {"deleted": deleted, "freed": freed, "keptCount": len(problems),
            "kept": [f"{path}: {reason}" for path, reason in problems[:30]]}


def history_rows():
    """Recent outcomes for the page, with when and how big each kept original is."""
    rows = []
    for row in list(reversed(list(history().values())))[:100]:
        row = dict(row)
        if row.get("status") == "updated":
            row["keptSince"] = kept_since(row)
            try:
                row["originalSize"] = int(row["original"].split(":")[2])
            except (KeyError, ValueError, IndexError, AttributeError):
                pass
        rows.append(row)
    return rows


def replace(item, keep, codes):
    source = Path(item["path"])
    match(source, item)
    with closing(encode_database()) as db:
        if active_encode(db, source):
            raise ValueError("This video has an active or queued encode.")
        before = probe(source)
        retained, removed, default = track_plan(before, keep, codes)
        if not removed or (retained, removed, default) != (item["retained"], item["removed"], item["default"]):
            raise ValueError("The track plan changed. Scan again before applying.")
        dropped = {track["index"] for track in removed}
        streams = [stream for stream in before["streams"] if stream["index"] not in dropped]
        with tempfile.TemporaryDirectory(prefix=".cockpit-audio-", dir=source.parent) as staging:
            output = Path(staging) / ("validated" + source.suffix.lower())
            try:
                remux(source, output, streams, default)
                validate(source, output, before, streams, default)
            except ValueError as first:
                if source.suffix.lower() != ".mkv":
                    raise
                if not Path(MKVMERGE).is_file():
                    raise ValueError(f"{first} (MKVToolNix is not installed, so no second method was tried.)") from first
                output.unlink(missing_ok=True)
                try:
                    remux_matroska(source, output, before, dropped, default, codes)
                    validate(source, output, before, streams, default)
                except ValueError as second:
                    raise ValueError(f"FFmpeg: {first} Matroska: {second}") from second
            attributes(source, output)
            with output.open("rb") as file:
                os.fsync(file.fileno())
            if downloads(item):
                status = torrent_checks([item])[item["path"]]
                if status != "clear":
                    raise ValueError("Torrent queue: " + ("file is still queued." if status == "queued"
                                                          else "could not verify this file."))
            with db:
                db.execute("BEGIN IMMEDIATE")
                if active_encode(db, source):
                    raise ValueError("This video has an active or queued encode.")
                match(source, item)
                backups = source.parent / ORIGINALS
                backups.mkdir(mode=0o700, exist_ok=True)
                if (backups.resolve(strict=True) != backups or backups.stat().st_uid != os.getuid()
                        or stat.S_IMODE(backups.stat().st_mode) & 0o077):
                    raise ValueError("The rollback directory is not private.")
                (backups / ".ignore").touch(exist_ok=True)
                saved = backups / f"{source.stem[:150]} [{uuid.uuid4().hex}]{source.suffix}"
                os.link(source, saved, follow_symlinks=False)
                original = saved.stat()
                if (not os.path.samestat(source.lstat(), original) or
                        identity(source).rsplit(":", 1)[0] != item["fingerprint"].rsplit(":", 1)[0]):
                    raise ValueError("The source changed while saving the original.")
                sync_directory(backups)
                record = {"id": uuid.uuid4().hex, "at": int(time.time()), "status": "prepared", "path": str(source),
                          "root": item["root"], "backup": str(saved), "removed": removed,
                          "original": identity(saved), "replacement": identity(output)}
                journal(record)
                os.replace(output, source)
                sync_directory(source.parent)
                journal({**record, "status": "updated", "original": identity(saved),
                         "replacement": identity(source)})
    return {"backup": str(saved), "tracks": len(removed)}


def active_encode(db, source):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'jobs'").fetchone():
        return False
    return db.execute("SELECT 1 FROM jobs WHERE path = ? AND status IN (?, ?, ?)",
                      (str(source), "queued", "running", "cancelling")).fetchone()


def enqueue(request):
    revision = request.get("revision", "")
    if not re.fullmatch(r"[a-f0-9]{32}", revision):
        raise ValueError("Scan before applying changes.")
    preview_file = STATE / revision
    preview = json.loads(preview_file.read_text())
    if preview.get("config") != configuration():
        raise ValueError("Library configuration changed. Scan again before applying.")
    entries = {item["id"]: item for item in preview["entries"]}
    ids = request.get("ids")
    if not isinstance(ids, list) or not 1 <= len(ids) <= 50 or any(i not in entries for i in ids):
        raise ValueError("Select up to 50 videos from the preview.")
    if any(entries[item_id].get("torrent", "unchecked" if downloads(entries[item_id]) else "clear")
           != "clear" for item_id in ids):
        raise ValueError("Select only videos verified clear of the torrent queue.")
    path = STATE / "job.json"
    previous = read_json(path, {})
    if previous.get("status") in ("queued", "running"):
        raise ValueError("An audio removal batch is already queued or running.")
    job = {"id": uuid.uuid4().hex, "revision": revision, "status": "queued", "current": "",
           "items": [entries[item_id] for item_id in dict.fromkeys(ids)],
           "keep": preview["keep"], "outcomes": []}
    write_json(path, job)
    return job


def run_job(job, codes):
    path = STATE / "job.json"
    cancel = STATE / f"cancel-{job['id']}"
    for item in job["items"]:
        if cancel.exists():
            job["status"] = "cancelled"
            break
        job.update(status="running", current=item["path"])
        write_json(path, job)
        try:
            outcome = replace(item, job["keep"], codes)
        except (OSError, ValueError, subprocess.SubprocessError, KeyError) as error:
            outcome = {"error": str(error)}
            journal({"id": uuid.uuid4().hex, "at": int(time.time()), "status": "skipped", "path": item["path"], **outcome})
        job["outcomes"].append({"id": item["id"], "path": item["path"], **outcome})
        write_json(path, job)
    else:
        job["status"] = "finished"
    job["current"] = ""
    write_json(path, job)
    cancel.unlink(missing_ok=True)


def worker():
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (STATE / "worker.lock").open("a") as singleton:
        fcntl.flock(singleton, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            job = read_json(STATE / "job.json")
            if job and job["status"] in ("queued", "running"):
                with (STATE / "lock").open("a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    if job["status"] == "running":
                        job.update(status="interrupted", current="")
                        write_json(STATE / "job.json", job)
                    else:
                        run_job(job, languages())
            time.sleep(2)


def main(request):
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    action = request["action"]
    if action == "browse":
        return browse(request.get("folder", ""))
    if action == "job":
        return read_json(STATE / "job.json")
    if action == "history":
        return history_rows()
    if action == "cancel":
        job = read_json(STATE / "job.json", {})
        if job.get("status") in ("queued", "running") and job["id"] == request.get("id"):
            (STATE / f"cancel-{job['id']}").touch()
        return {}
    codes = languages()
    settings_file = STATE / "settings.json"
    if action == "settings":
        config = configuration()
        settings = read_json(settings_file, {"roots": [], "folders": [], "keep": "English"})
        options = [{"value": row["alpha_3"], "label": row["name"].split(";")[0].strip()}
                   for row in language_rows()]
        return {**settings, "config": config, "languages": sorted(options, key=lambda option: option["label"].casefold()),
                "keepCode": codes.get(settings["keep"].strip().casefold())}
    with (STATE / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("An audio language scan or removal is already running.") from None
        if action == "scan":
            for old in STATE.glob("[0-9a-f]" * 32):
                old.unlink()
            return scan(request, codes)
        if action == "save":
            settings, _ = search_settings(request, codes, allow_empty=True)
            search_scopes(settings, configuration())
            write_json(settings_file, settings)
            return settings
        if action == "configure":
            if read_json(STATE / "job.json", {}).get("status") in ("queued", "running"):
                raise ValueError("Wait for the current job before changing libraries.")
            current = configuration()
            if current.get("managed"):
                # Only shortcuts are edited here; the folders are checked against Settings.
                checked = parse_configuration({
                    "libraries": "\n".join(f"{row['name'].replace('|', '/')} | {row['path']}" for row in current["libraries"]),
                    "shortcuts": request.get("shortcuts", ""),
                    "excluded": "\n".join(current["excluded"]), "torrent": "\n".join(current["torrent"])})
                own = own_configuration()
                own["shortcuts"] = checked["shortcuts"]
                config = own
            else:
                config = parse_configuration(request)
            for old in STATE.glob("[0-9a-f]" * 32):
                old.unlink()
            write_json(STATE / "libraries.json", config)
            return configuration()
        if action == "apply":
            return enqueue(request)
        if action == "restore":
            return restore(request["id"])
        if action == "delete-originals":
            return delete_originals(request)
    raise ValueError("Invalid audio-language request.")


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] == ["--worker"]:
        worker()
        sys.exit()
    try:
        emit({"result": main(json.loads(sys.stdin.buffer.readline(131072)))})
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
        emit({"error": str(error)})
