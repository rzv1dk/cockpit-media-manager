#!/usr/bin/env python3
"""Preview or apply movie and TV file and folder naming changes."""

import argparse
from collections import Counter
import ctypes
from dataclasses import dataclass
from datetime import date
import fcntl
import getpass
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


VIDEO_EXTENSIONS = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".mpg", ".mpeg",
                    ".ts", ".m2ts", ".webm", ".wmv", ".flv"}
SIDECAR_EXTENSIONS = {".nfo", ".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx",
                      ".smi", ".sup", ".sami", ".lrc", ".png", ".jpg", ".jpeg",
                      ".webp", ".bif", ".edl", ".chapters", ".xml"}
import site_config
from site_config import EMBY_BUNDLES, PATH_MAP, library_of
EPISODE_NUMBER = re.compile(r"(?<!\w)S(\d+)E(\d+)(?:-?E(\d+))?(?!\d)", re.I)
EPISODE_TITLE = re.compile(r"^(.+ \(\d{4}\)) - S(\d+)E(\d+)(?:-E(\d+))? - ")
TITLE_FOLDER = re.compile(r"^.+ \(\d{4}\)$")
EXTRA_WORDS = re.compile(r"\b(?:special[ ._-]+features|deleted[ ._-]+scenes)\b|^sample(?:\b|_)", re.I)
EXTRA_FOLDERS = {"extras", "featurettes", "special features", "specials", "samples",
                 "screens", "trailers", "deleted scenes", "shorts", "interviews", "behind the scenes"}
SUBTITLE_EXTENSIONS = {".ass", ".srt", ".ssa", ".sub", ".idx", ".vtt", ".sup", ".smi", ".sami"}
SEASON_FOLDER = re.compile(r"Season\s+(\d+)", re.I)
RELEASE_ARCHIVE = ".rename-release-files"
VIDEO_CODECS = {"h264": "AVC", "hevc": "HEVC", "mpeg4": "MPEG4", "av1": "AV1"}
AUDIO_CODECS = {"eac3": "EAC3", "ac3": "AC3", "dts": "DTS", "truehd": "TrueHD"}


@dataclass(frozen=True)
class Move:
    source: Path
    target: Path
    fingerprint: tuple


def ignored(directory):
    """Check the directory itself and every ancestor, including above the scan root."""
    for parent in (directory, *directory.parents):
        if parent.is_symlink():
            return parent
        if site_config.is_excluded(parent):
            return parent
        try:
            (parent / ".ignore").lstat()
        except FileNotFoundError:
            continue
        return parent
    return None


def inventory(root):
    def raise_walk_error(error):
        raise error

    for folder, dirs, files in os.walk(root, onerror=raise_walk_error, followlinks=False):
        directory = Path(folder)
        excluded = ignored(directory)
        if excluded is not None:
            print(f"IGNORE {excluded}")
            dirs.clear()
            continue
        dirs[:] = sorted(name for name in dirs if not name.startswith(".")
                         and not (directory / name).is_symlink())
        videos = []
        sidecars = []
        for name in sorted(files):
            path = directory / name
            if name.startswith(".") or path.is_symlink() or not path.is_file():
                continue
            extension = path.suffix.lower()
            if extension in VIDEO_EXTENSIONS:
                videos.append(path)
            elif extension in SIDECAR_EXTENSIONS:
                sidecars.append(path)
        if videos:
            yield videos, sidecars


EMBY_PAGE_LIMIT = 64 * 1024 * 1024  # one page of 250 items, read whole; far above any real page


def emby_items(url, token):
    server = urlsplit(url)
    if (server.scheme not in {"http", "https"} or not server.hostname
            or server.username or server.password or server.query or server.fragment):
        raise ValueError("provide an HTTP(S) Emby URL without credentials, query, or fragment")
    connect = http.client.HTTPSConnection if server.scheme == "https" else http.client.HTTPConnection
    endpoint = server.path.rstrip("/")
    if not endpoint.endswith("/emby"):
        endpoint += "/emby"
    start = 0
    while True:
        query = urlencode(dict(
            Recursive="true", IncludeItemTypes="Movie,Episode,Series",
            Fields="Path,MediaSources,ProductionYear,ExtraType", EnableImages="false", EnableUserData="false",
            GroupItemsIntoCollections="false", SortBy="Id", StartIndex=start, Limit=250,
        ))
        connection = connect(server.hostname, server.port, timeout=30)
        try:
            connection.request("GET", f"{endpoint}/Items?{query}", headers={"X-Emby-Token": token})
            with connection.getresponse() as response:
                if response.status != 200:
                    raise RuntimeError(f"Emby /Items returned HTTP {response.status} {response.reason}")
                body = response.read(EMBY_PAGE_LIMIT + 1)
                if len(body) > EMBY_PAGE_LIMIT:
                    raise RuntimeError("Emby /Items returned more data than expected")
                data = json.loads(body)
        finally:
            connection.close()
        items = data["Items"]
        yield from items
        start += len(items)
        if not items or start >= data["TotalRecordCount"]:
            return


def clean_title(text):
    # Compact clock titles before sanitizing colons or trimming trailing punctuation.
    text = re.sub(r"\b(\d{1,2})\s*[.:]\s*([0-5]\d)\s*([AP])\.?M\.?(?!\w)",
                  lambda match: f"{match[1]}{match[2]} {match[3].upper()}M", text, flags=re.I)
    text = text.replace(":", " - ")
    text = re.sub(r'[/\\*?"<>|\x00-\x1f]', " ", text)
    return " ".join(text.split()).rstrip(".")


def title_words(text):
    return re.findall(r"[^\W_]+", text.casefold())


def organized_movie_title(path):
    """Recognize a flat movies/Title (Year) folder corroborated by the filename."""
    folder = path.parent.name
    library = library_of(path)
    if (library is None or library[1] != "movies" or path.parent.parent != library[0] or not TITLE_FOLDER.fullmatch(folder)
            or EPISODE_NUMBER.search(path.stem)):
        return None
    words = title_words(folder)
    if title_words(path.stem)[:len(words)] == words:
        return folder
    return None


def naming_title(path, emby_title):
    if EXTRA_WORDS.search(path.stem) or any(p.name.casefold() in EXTRA_FOLDERS for p in path.parents):
        raise ValueError("sample or extra needs manual review")
    if title := organized_movie_title(path):
        return title
    if not emby_title:
        raise ValueError("no unambiguous movie/episode metadata at this exact Emby path")
    episode = EPISODE_TITLE.match(emby_title)
    existing = EPISODE_NUMBER.search(path.stem)
    if not episode:
        if existing or (library_of(path) or (None, None))[1] == "tvshows":
            raise ValueError("Emby matched a TV file as a movie")
        return emby_title
    if (library_of(path) or (None, None))[1] == "movies":
        raise ValueError("Emby matched a movie file as an episode")
    if not existing or tuple(int(n) if n else None for n in existing.groups()) != tuple(
            int(n) if n else None for n in episode.groups()[1:]):
        raise ValueError("existing season/episode number is missing or disagrees with Emby")
    season = re.fullmatch(r"Season\s+(\d+)", path.parent.name, re.I)
    if season and int(season[1]) != int(episode[2]):
        raise ValueError("season folder disagrees with Emby")
    if season:
        show = re.sub(r"(?:\s+\[[^]]+\])+$", "", path.parent.parent.name)
        if TITLE_FOLDER.fullmatch(show) and title_words(show) != title_words(episode[1]):
            raise ValueError("show folder disagrees with Emby")
    return emby_title


DEFAULT_TAG = re.compile(r"\[\d+p-[^]]+-\d+(?:\.\d+)?\s*Mbps\]", re.I)


def identity(item, shows, clean=None, is_tag=None):
    """The Title (Year) or Show (Year) - S01E02 - Episode name Emby gives an item. clean tidies its
    titles (clean_title unless the caller cleans the finished name itself); is_tag recognises a
    technical tag at the end of a name (the default tag shape unless the caller's options differ)."""
    clean = clean or clean_title
    is_tag = is_tag or DEFAULT_TAG.fullmatch
    if item.get("ExtraType") not in (None, "", "None", 0) or item.get("IsVirtualItem"):
        return None
    kind = item.get("Type")
    title = clean(item.get("Name") or "")
    if kind == "Movie":
        year = item.get("ProductionYear")
        if title and isinstance(year, int) and 1000 <= year <= 9999:
            return f"{title} ({year})"
    elif kind == "Episode":
        show = shows.get(item.get("SeriesId"), {})
        show_title = clean(show.get("Name") or item.get("SeriesName") or "")
        year = show.get("ProductionYear")
        season = item.get("ParentIndexNumber")
        episode = item.get("IndexNumber")
        if (show_title and title and isinstance(year, int) and 1000 <= year <= 9999
                and isinstance(season, int) and season >= 0
                and isinstance(episode, int) and episode >= 0):
            number = f"S{season:02d}E{episode:02d}"
            end = item.get("IndexNumberEnd")
            if isinstance(end, int) and end > episode:
                number += f"-E{end:02d}"
            # Emby sometimes uses the entire filename when it has no episode title.
            if EPISODE_NUMBER.search(title):
                prefix = f"{show_title} ({year}) - {number} - "
                rest = title.removeprefix(prefix)
                head, _, tail = rest.rpartition(" - ")
                if not title.startswith(prefix) or not head or not is_tag(tail):
                    return None
                title = head
            return f"{show_title} ({year}) - {number} - {title}"
    return None


def emby_names(items, wanted, mappings, clean=None, is_tag=None):
    shows = {item["Id"]: item for item in items if item.get("Type") == "Series"}
    names = {}
    for item in items:
        if item.get("Type") not in {"Movie", "Episode"}:
            continue
        paths = [item.get("Path"), *(source.get("Path") for source in item.get("MediaSources") or [])]
        for raw in paths:
            if not raw or not Path(raw).is_absolute():
                continue
            path = Path(raw)
            for emby_root, local_root in mappings:
                if path.is_relative_to(emby_root):
                    mapped = local_root / path.relative_to(emby_root)
                    if mapped in wanted:
                        path = mapped
                    break
            if path in wanted:
                names.setdefault(path, set()).add(identity(item, shows, clean, is_tag))
    return {path: next(iter(values)) for path, values in names.items() if len(values) == 1}


def ffprobe_command(executable):
    if executable:
        if "/" in executable:
            path = Path(executable).absolute()
            cwd = next((bundle for bundle in EMBY_BUNDLES
                        if path == bundle / "bin/ffprobe"), None)
            return str(path), cwd
        return executable, None
    system = shutil.which("ffprobe")
    if system:
        return system, None
    for bundle in EMBY_BUNDLES:
        probe = bundle / "bin/ffprobe"
        if probe.is_file():
            return str(probe), bundle
    raise RuntimeError("ffprobe not found; install it or specify --ffprobe")


def is_picture(stream):
    disposition = stream.get("disposition", {})
    if any(disposition.get(flag) for flag in ("attached_pic", "timed_thumbnails", "still_image")):
        return True
    # Some Matroska covers are reported as video streams without attached_pic.
    tags = {key.lower(): value for key, value in stream.get("tags", {}).items()}
    return (tags.get("mimetype", "").startswith("image/") and bool(tags.get("filename"))
            and tags.get("duration") == "00:00:00.000000000")


def media_facts(path, size, command):
    """The probed facts the technical tag is built from (see technical() and rename_tags).

    Raises the same errors as technical(): one video stream and at least one audio stream are
    needed, and the default audio track (else the first) is the primary one."""
    executable, cwd = command
    result = subprocess.run(
        [executable, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        cwd=cwd, capture_output=True, text=True, timeout=45,
    )
    diagnostics = result.stderr.strip().splitlines()
    # A missing QuickTime chapter reference does not invalidate the video or audio stream metadata.
    unexpected = [line for line in diagnostics
                  if not re.fullmatch(r"\[mov,[^\]]+\] Referenced QT chapter track not found", line)]
    if result.returncode or unexpected:
        raise RuntimeError(result.stderr.strip() or f"ffprobe exited {result.returncode}")
    data = json.loads(result.stdout)
    video = [s for s in data["streams"] if s["codec_type"] == "video" and not is_picture(s)]
    audio = [s for s in data["streams"] if s["codec_type"] == "audio"]
    if len(video) != 1 or not audio:
        raise ValueError("expected one video stream and at least one audio stream")
    primary = next((s for s in audio if s.get("disposition", {}).get("default")), audio[0])
    stream = video[0]
    width, height = stream["width"], stream["height"]
    duration = float(data["format"]["duration"])
    if not math.isfinite(duration) or duration <= 0 or min(width, height, size) <= 0:
        raise ValueError("missing or invalid duration, dimensions, or file size")
    resolution = height
    for standard_height, minimum_width, lower_height in ((2160, 3800, 1080),
                                                          (1080, 1900, 720),
                                                          (720, 1260, 480)):
        if width >= minimum_width and lower_height < height <= standard_height:
            resolution = standard_height
            break
    video_name = stream["codec_name"]
    audio_name = primary["codec_name"]
    if any(not re.fullmatch(r"[a-z0-9_]+", name) or name == "unknown"
           for name in (video_name, audio_name)):
        raise ValueError("unknown stream codec")
    video_codec = VIDEO_CODECS.get(video_name, video_name.upper())
    if video_name == "mpeg4" and stream.get("codec_tag_string", "").lower() == "xvid":
        video_codec = "XviD"
    channels = primary.get("channels")
    return {
        "resolution": resolution,
        "videoCodec": video_codec,
        "transfer": stream.get("color_transfer"),
        "sideData": " ".join(str(item.get("side_data_type", ""))
                             for item in stream.get("side_data_list", [])).lower(),
        "audioCodec": AUDIO_CODECS.get(audio_name, audio_name.upper()),
        "audioName": audio_name,
        "audioProfile": str(primary.get("profile") or ""),
        "channels": channels if isinstance(channels, int) and channels > 0 else None,
        "channelLayout": str(primary.get("channel_layout") or ""),
        "bitrate": size * 8 / duration,
    }


def technical(path, size, command):
    facts = media_facts(path, size, command)
    video_codec = facts["videoCodec"] + {"smpte2084": " HDR", "arib-std-b67": " HLG"}.get(facts["transfer"], "")
    return f"[{facts['resolution']}p-{video_codec}-{facts['audioCodec']}-{facts['bitrate'] / 1e6:.1f}Mbps]"


def sidecar_owners(videos, sidecars):
    matches = {video: [] for video in videos}
    ambiguous = set()
    for sidecar in sidecars:
        candidates = []
        for video in videos:
            for prefix, new_prefix in ((video.name, "name"), (video.stem, "stem")):
                head, tail = sidecar.name[:len(prefix)], sidecar.name[len(prefix):]
                if head.casefold() == prefix.casefold() and tail.startswith((".", "-", "_")):
                    candidates.append((len(prefix), video, new_prefix, tail))
        if not candidates:
            continue
        length = max(candidate[0] for candidate in candidates)
        best = [candidate for candidate in candidates if candidate[0] == length]
        if len(best) != 1:
            ambiguous.update(candidate[1] for candidate in best)
            continue
        _, video, new_prefix, tail = best[0]
        matches[video].append((sidecar, new_prefix, tail))
    return matches, ambiguous


def file_fingerprint(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"not a regular file: {path}")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def sidecar_name(sidecar, target, prefix, tail):
    if sidecar.suffix.lower() in SUBTITLE_EXTENSIONS:
        tokens = re.findall(r"[a-z0-9]+", tail.removesuffix(sidecar.suffix).lower())
        if {"en", "eng", "english"}.intersection(tokens):
            flags = [".en"]
            if {"sdh", "hi", "cc"}.intersection(tokens):
                flags.append(".sdh")
            if {"forced", "foreign"}.intersection(tokens):
                flags.append(".forced")
            if "default" in tokens:
                flags.append(".default")
            known = {"en", "eng", "english", "sdh", "hi", "cc", "forced", "foreign", "default"}
            if not set(tokens) - known:
                return target.stem + "".join(flags) + sidecar.suffix.lower()
    return getattr(target, prefix) + tail


def release_season(directory):
    season = directory.parent
    if (SEASON_FOLDER.fullmatch(season.name) and TITLE_FOLDER.fullmatch(season.parent.name)
            and directory.name.casefold() not in EXTRA_FOLDERS):
        return season
    return None


def layout_fingerprint(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"not a directory: {path}")
    return info.st_dev, info.st_ino


def release_leftover(path):
    if not path.is_file() or path.is_symlink():
        return False
    name = path.name.casefold()
    if name == "info.nfo":
        with path.open("rb") as handle:
            start = handle.read(4096).strip().lower()
        return not start.startswith(b"<") and (b"kontrast" in start or b"releases visit" in start)
    return name == ".ds_store" or bool(re.fullmatch(
        r"(?:torrent[ _]+)?downloaded[ _]+from[ ._].+\.(?:html?|txt)", name))


def canonical_episode(path):
    title = re.fullmatch(r"(.+) - \[\d+p-[^]]+-\d+(?:\.\d+)?\s*Mbps\]", path.stem, re.I)
    return title[1] if title and EPISODE_TITLE.match(title[1]) else None


def plan(inventories, names, command, flatten_root=None):
    for videos, sidecars in inventories:
        if excluded := ignored(videos[0].parent):
            print(f"IGNORE {excluded}")
            continue
        try:
            name_max = os.pathconf(videos[0].parent, "PC_NAME_MAX")
        except FileNotFoundError:
            for source in videos:
                print(f"SKIP {source}: containing directory disappeared during the scan")
            continue
        owners, ambiguous = sidecar_owners(videos, sidecars)
        directory = videos[0].parent
        season = release_season(directory) if flatten_root and directory != flatten_root else None
        release_moves = []
        for source in videos:
            try:
                candidate = names.get(source)
                if season:
                    candidate = candidate or canonical_episode(source)
                    episode = EPISODE_TITLE.match(candidate or "")
                    if (not episode or episode[1] != season.parent.name
                            or int(episode[2]) != int(SEASON_FOLDER.fullmatch(season.name)[1])):
                        raise ValueError("episode does not match the show and season folders")
                title = naming_title(source, candidate)
                before = file_fingerprint(source)
                tag = technical(source, before[2], command)
                if before != file_fingerprint(source):
                    raise ValueError("file changed during probing")
                target = (season or directory) / f"{title} - {tag}{source.suffix}"
                if source in ambiguous:
                    raise ValueError("a sidecar could belong to multiple video versions")
                moves = [Move(source, target, before)] if source != target else []
                for sidecar, prefix, tail in owners[source]:
                    sidecar_target = target.parent / sidecar_name(sidecar, target, prefix, tail)
                    if sidecar != sidecar_target:
                        moves.append(Move(sidecar, sidecar_target, file_fingerprint(sidecar)))
                if name_max > 0 and any(len(os.fsencode(move.target.name)) > name_max for move in moves):
                    raise ValueError("proposed filename exceeds the filesystem name limit")
                if moves:
                    if season:
                        release_moves.extend(moves)
                    else:
                        yield tuple(moves)
            except (OSError, ValueError, RuntimeError, KeyError, subprocess.TimeoutExpired) as exc:
                print(f"SKIP {source}: {exc}")
        if season and release_moves:
            try:
                moved = {move.source for move in release_moves}
                leftovers = set(directory.iterdir()) - moved
                if not all(release_leftover(path) for path in leftovers):
                    raise ValueError("contains unclassified files or nested folders")
                key = hashlib.sha256(os.fsencode(directory.relative_to(flatten_root))).hexdigest()
                archive = flatten_root / RELEASE_ARCHIVE / key
                release_moves.append(Move(directory, archive, layout_fingerprint(directory)))
                yield tuple(release_moves)
            except (OSError, ValueError) as exc:
                print(f"SKIP {directory}: {exc}")


def folder_fingerprint(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"expected a directory: {path}")
    return info.st_dev, info.st_ino, info.st_mtime_ns


def fingerprint_for(recorded):
    return {2: layout_fingerprint, 3: folder_fingerprint, 5: file_fingerprint}[len(recorded)]


def apply_group(moves, rename):
    for move in moves:
        for directory in (move.source.parent, move.target.parent):
            if excluded := ignored(directory):
                raise ValueError(f"excluded by {excluded}")
        fingerprint = fingerprint_for(move.fingerprint)
        if fingerprint(move.source) != move.fingerprint:
            raise ValueError(f"file changed since it was probed: {move.source}")
    completed = []
    try:
        for move in moves:
            for directory in (move.source.parent, move.target.parent):
                if excluded := ignored(directory):
                    raise ValueError(f"excluded by {excluded}")
            if len(move.fingerprint) == 2:
                if ignored(move.source) or not all(release_leftover(path) for path in move.source.iterdir()):
                    raise ValueError(f"release folder contents changed: {move.source}")
            rename(move.source, move.target)
            completed.append(move)
    except BaseException:
        rollback_failed = False
        for move in reversed(completed):
            try:
                rename(move.target, move.source)
            except OSError as exc:
                print(f"ROLLBACK FAILED {move.target} -> {move.source}: {exc}", file=sys.stderr)
                rollback_failed = True
        if rollback_failed:
            raise RuntimeError("manual recovery required")
        raise


def no_replace_renamer():
    renameat2 = ctypes.CDLL(None, use_errno=True).renameat2
    renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    renameat2.restype = ctypes.c_int

    def rename(source, target):
        # Linux AT_FDCWD and RENAME_NOREPLACE: fail atomically if the target appeared.
        if renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1):
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), str(source), None, str(target))

    return rename


# The Rename page's list of applied renames (oldest first), each named by its undo journal.
APPLIED_INDEX = Path.home() / ".local/state/cockpit-media-rename/applied.json"
APPLIED_LIMIT = 200
JOURNAL_ID = re.compile(r"rename-[a-z0-9_]{1,64}")


def journal_folder():
    """Where undo journals are kept when no journal path is given."""
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "media-rename"


def applied_renames(change=None):
    """The index of applied renames. With change, call change(records) under the index lock,
    keep the newest APPLIED_LIMIT records and save them; return what change returned."""
    APPLIED_INDEX.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (APPLIED_INDEX.parent / "applied.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            records = json.loads(APPLIED_INDEX.read_text())
        except (FileNotFoundError, ValueError):
            records = []
        if not isinstance(records, list):
            records = []
        records = [row for row in records if isinstance(row, dict) and JOURNAL_ID.fullmatch(str(row.get("id")))]
        if change is None:
            return records
        result = change(records)
        with tempfile.NamedTemporaryFile(mode="w", dir=APPLIED_INDEX.parent, prefix=".applied-",
                                         delete=False) as output:
            try:
                json.dump(records[-APPLIED_LIMIT:], output)
                output.flush()
                os.fsync(output.fileno())
                output.close()
                os.replace(output.name, APPLIED_INDEX)
            finally:
                Path(output.name).unlink(missing_ok=True)
        return result


def remember_applied(journal, moves, origin):
    """List an applied rename on the Rename page so it can be undone there. Returns False if the
    list could not be saved; the rename stands and its journal still allows undo with --undo."""
    entry = {"id": Path(journal).stem, "at": int(time.time()), "origin": origin, "status": "applied",
             "moves": [[str(move[0]), str(move[1])] for move in moves]}
    try:
        applied_renames(lambda records: records.append(entry))
        return True
    except OSError:
        return False


def open_journal(root, requested, version=1):
    if requested:
        path = requested.absolute()
        if path.resolve().is_relative_to(root.resolve()):
            raise ValueError("store the undo journal outside the media scan root")
        handle = open(path, "x", opener=lambda name, flags: os.open(name, flags, 0o600))
    else:
        state = journal_folder()
        if state.resolve().is_relative_to(root.resolve()):
            raise ValueError("store the undo journal outside the media scan root using --journal")
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(mode="w", prefix="rename-", suffix=".jsonl",
                                             dir=state, delete=False)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        write_journal(handle, {"version": version, "root": str(root)})
        fd = os.open(Path(handle.name).parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return handle
    except BaseException:
        handle.close()
        raise


def write_journal(handle, record):
    handle.write(json.dumps(record) + "\n")
    handle.flush()
    os.fsync(handle.fileno())


# Journal version 4: a video and its sidecars moved between folders inside the library root
# (the journal's root). Each line is {"moves": [[old, new, fingerprint], ...], "created": [folder, ...],
# "removed": [[folder, [mode, uid, gid]], ...]}: the folders made for the moves (outermost first) and
# the folders the moves left empty and that were removed (deepest first). Versions 1 to 3 are unchanged.
RELOCATE = 4


def folder_owner(path):
    info = path.lstat()
    return [stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid]


def make_folder(path, owner):
    """Create one folder with the given [mode, uid, gid]; the owner is kept only where allowed."""
    mode, uid, gid = owner
    os.mkdir(path, 0o700)
    try:
        os.chmod(path, mode)
        try:
            os.chown(path, uid, gid)
        except PermissionError:
            pass
    except BaseException:
        os.rmdir(path)
        raise


def missing_folders(folders, root):
    """Folders strictly below root that do not exist yet, outermost first."""
    result = []
    for folder in folders:
        if folder == root or not folder.is_relative_to(root):
            raise ValueError(f"folder outside the media root: {folder}")
        chain = []
        for parent in (folder, *folder.parents):
            if parent == root or os.path.lexists(parent):
                break
            chain.insert(0, parent)
        result.extend(item for item in chain if item not in result)
    return result


def emptied_folders(moves, root):
    """Folders that hold nothing once moves are done, deepest first: the source folders and then
    their parents, never the root, a link, a mount point or a folder that a file moves into."""
    keep = {parent for move in moves for parent in (move.target.parent, *move.target.parent.parents)}
    gone = {move.source for move in moves}
    removed = []
    for folder in sorted({move.source.parent for move in moves}, key=lambda path: len(path.parts), reverse=True):
        while (folder != root and folder.is_relative_to(root) and folder not in keep and folder not in removed
               and not folder.is_symlink() and folder.is_dir() and not folder.is_mount() and ignored(folder) is None):
            try:
                if not set(folder.iterdir()) <= gone:
                    break
            except OSError:
                break
            removed.append(folder)
            gone.add(folder)
            folder = folder.parent
    return removed


def apply_relocation(handle, moves, root, rename, tidy):
    """Apply one video's moves between folders inside root as a version 4 journal line: create
    the missing target folders, move the files without replacing anything, then (with tidy) remove
    the folders the moves left empty. Everything is journalled first, so undo can reverse it."""
    created = missing_folders(dict.fromkeys(move.target.parent for move in moves), root)
    removed = emptied_folders(moves, root) if tidy else []
    write_journal(handle, {"moves": [[str(move.source), str(move.target), list(move.fingerprint)] for move in moves],
                           "created": [str(folder) for folder in created],
                           "removed": [[str(folder), folder_owner(folder)] for folder in removed]})
    owner = folder_owner(moves[0].source.parent)
    made = []
    try:
        for folder in created:
            make_folder(folder, owner)
            made.append(folder)
        apply_group(moves, rename)
    except BaseException:
        for folder in reversed(made):
            try:
                os.rmdir(folder)
            except OSError:
                pass
        raise
    for folder in removed:
        try:
            os.rmdir(folder)
        except OSError:
            pass  # Something arrived since the check: the folder stays.
    return created, removed


def relocation_entry(record, root):
    """Split and type-check one version 4 journal line."""
    def inside(path):
        return (isinstance(path, str) and Path(path).is_absolute() and Path(path).is_relative_to(root)
                and Path(path) != root and ".." not in Path(path).parts)
    if (not isinstance(record, dict) or set(record) != {"moves", "created", "removed"}
            or not isinstance(record["moves"], list) or not isinstance(record["created"], list)
            or not isinstance(record["removed"], list)
            or not all(inside(folder) for folder in record["created"])
            or not all(isinstance(item, list) and len(item) == 2 and inside(item[0]) and isinstance(item[1], list)
                       and len(item[1]) == 3 and all(type(value) is int and value >= 0 for value in item[1])
                       for item in record["removed"])):
        raise ValueError("invalid folder move entry in journal")
    return (record["moves"], [Path(folder) for folder in record["created"]],
            [(Path(folder), tuple(owner)) for folder, owner in record["removed"]])


def check_relocation(group, created, removed):
    """Version 4 groups move regular files only; every folder made holds a moved file, every
    folder removed held one, and no file moved into a folder that was removed."""
    if (any(len(fp) != 5 for _, _, fp in group)
            or any(not any(new.parent.is_relative_to(folder) for _, new, _ in group) for folder in created)
            or any(not any(old.parent.is_relative_to(folder) for old, _, _ in group)
                   or any(new.is_relative_to(folder) for _, new, _ in group) for folder, _ in removed)):
        raise ValueError("invalid folder move entry in journal")


def undo_relocation(moves, created, removed, rename):
    """Reverse a version 4 group: recreate the removed folders, move the files back, then remove
    the folders the rename made. Refuses (ValueError) before changing anything if a removed
    folder's name is taken by something else, or a folder the rename made now holds other files."""
    remake = []
    for folder, owner in reversed(removed):
        if os.path.lexists(folder):
            if folder.is_symlink() or not folder.is_dir():
                raise ValueError(f"original path is occupied: {folder}")
        else:
            remake.append((folder, owner))
    leaving = {move.source for move in moves}
    clear = []
    for folder in sorted(created, key=lambda path: len(path.parts), reverse=True):
        if not os.path.lexists(folder):
            continue
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError(f"created folder was replaced: {folder}")
        others = sorted(set(folder.iterdir()) - leaving)
        if others:
            raise ValueError(f"a folder this rename created now holds other files: {others[0]}")
        leaving.add(folder)
        clear.append(folder)
    if rename is None:
        return
    made = []
    try:
        for folder, owner in remake:
            make_folder(folder, owner)
            made.append(folder)
        apply_group(moves, rename)
    except BaseException:
        for folder in reversed(made):
            try:
                os.rmdir(folder)
            except OSError:
                pass
        raise
    for folder in clear:
        try:
            os.rmdir(folder)
        except OSError:
            pass


def undo(journal, apply):
    with journal.open() as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        header = json.loads(handle.readline())
        root = Path(header["root"])
        if header["version"] not in (1, 2, 3, RELOCATE) or not root.is_absolute() or not root.is_dir():
            raise ValueError("unsupported journal or media root unavailable")
        groups = []
        for line in handle:
            # A crash may leave an incomplete final write; no rename starts until it is synced.
            if not line.endswith("\n"):
                break
            group = []
            entries, created, removed = json.loads(line), [], []
            if header["version"] == RELOCATE:
                entries, created, removed = relocation_entry(entries, root)
            elif not isinstance(entries, list):
                raise ValueError("invalid rename entry in journal")
            for old, new, fingerprint in entries:
                original, renamed = Path(old), Path(new)
                if (not original.is_relative_to(root) or not renamed.is_relative_to(root)
                        or ".." in (*original.parts, *renamed.parts) or original == renamed
                         or len(fingerprint) not in (2, 3, 5)
                        or (header["version"] == 1 and
                            (original.parent != renamed.parent or len(fingerprint) != 5))):
                    raise ValueError("invalid rename entry in journal")
                group.append((original, renamed, tuple(fingerprint)))
            if not group:
                raise ValueError("empty rename group in journal")
            if header["version"] == RELOCATE:
                check_relocation(group, created, removed)
            elif header["version"] == 3:
                if len(group) != 1 or any(
                    old.parent != root or new.parent != root or len(fp) != 3
                    for old, new, fp in group
                ):
                    raise ValueError("invalid folder rename entry in journal")
            elif len(group[-1][2]) == 2:
                directory, archived, _ = group[-1]
                if (release_season(directory) is None or archived.parent != root / RELEASE_ARCHIVE
                        or any(old.parent != directory or new.parent != directory.parent or len(fp) != 5
                               for old, new, fp in group[:-1])):
                    raise ValueError("invalid release folder entry in journal")
            elif any(old.parent != new.parent or len(fp) != 5 for old, new, fp in group):
                raise ValueError("invalid in-place rename entry in journal")
            groups.append((group, created, removed))

        rename = no_replace_renamer() if apply else None
        restored = 0
        blocked = 0
        already = 0
        for group, created, removed in reversed(groups):
            moves = []
            try:
                if excluded := ignored(group[0][0].parent):
                    raise ValueError(f"excluded by {excluded}")
                for original, renamed, recorded in reversed(group):
                    fingerprint = fingerprint_for(recorded)
                    if os.path.lexists(original):
                        if not os.path.lexists(renamed) and fingerprint(original)[:4] == recorded[:4]:
                            continue
                        raise ValueError(f"original path is occupied: {original}")
                    if ignored(renamed.parent):
                        raise ValueError(f"excluded path: {renamed}")
                    current = fingerprint(renamed)
                    if len(recorded) == 2 and (ignored(renamed) or
                            not all(release_leftover(path) for path in renamed.iterdir())):
                        raise ValueError(f"archived release folder contents changed: {renamed}")
                    # Renaming changes ctime, but preserves device, inode, size, and mtime.
                    if current[:4] != recorded[:4]:
                        raise ValueError(f"renamed file changed: {renamed}")
                    moves.append(Move(renamed, original, current))
                if not moves:
                    already += 1
                    continue
                if created or removed:
                    undo_relocation(moves, created, removed, rename)
                elif rename:
                    apply_group(moves, rename)
            except (OSError, ValueError) as exc:
                print(f"BLOCKED {group[0][0]}: {exc}", file=sys.stderr)
                blocked += 1
                continue
            for move in moves:
                print(f"{'RESTORED' if apply else 'WOULD RESTORE'} {move.source} -> {move.target}", flush=True)
            restored += len(moves)
        print(f"{restored} item(s) {'restored' if apply else 'would be restored'}; "
              f"{already} group(s) already at original names; {blocked} blocked.")
        return int(bool(blocked))


def rename_folder(root, name, apply, journal_path):
    if not name.strip() or name in {".", ".."} or "/" in name or "\0" in name:
        raise ValueError("provide a single new folder name")
    if root.is_mount() or ignored(root):
        raise ValueError(f"excluded folder: {root}")
    target = root.with_name(name)
    if os.path.lexists(target):
        raise ValueError(f"destination already exists: {target}")
    fingerprint = folder_fingerprint(root)
    if apply:
        rename = no_replace_renamer()
        with open_journal(root.parent, journal_path, version=3) as journal:
            print(f"Undo journal: {journal.name}", flush=True)
            write_journal(journal, [[str(root), str(target), fingerprint]])
            apply_group([Move(root, target, fingerprint)], rename)
    print(f"{'RENAMED' if apply else 'WOULD RENAME'} {root} -> {target}")


DOWNLOAD_EPISODE = re.compile(r"(?i)(?<![a-z0-9])S(\d{2})[ ._-]*E(\d{2})(?!\d|[ ._-]*E\d)")


def rename_downloaded_tv(root, report, qb_url, apply, command, journal_path):
    if not site_config.in_downloads(root) or root in site_config.DOWNLOADS:
        raise ValueError("--finished-tv requires a TV folder inside a configured downloads folder")
    token = sys.stdin.readline().strip()
    if not token:
        raise ValueError("provide the qBittorrent API key on stdin")
    server = urlsplit(qb_url)
    if server.scheme not in {"http", "https"} or not server.hostname or server.username or server.query:
        raise ValueError("invalid qBittorrent URL")

    def qb(route, data=None):
        request = Request(qb_url.rstrip("/") + "/api/v2/" + route,
                          data=urlencode(data).encode() if data is not None else None,
                          headers={"Authorization": f"Bearer {token}", "Referer": qb_url.rstrip("/") + "/"})
        with urlopen(request, timeout=12) as response:
            return response.read()

    def match_title(text):
        return "".join(title_words(text.replace("&", " and ").replace("_", " "))).removeprefix("the")

    catalogue = {}
    label = None
    for line in report.read_text().splitlines():
        if match := re.fullmatch(r"(.+): \d+ numbered episodes", line):
            label = match[1]
        elif label and (match := re.search(r"^  Catalogue: .*https://www\.tvmaze\.com/shows/(\d+)", line)):
            catalogue[match_title(label)] = int(match[1])
    if match_title("Fallout (2023)") in catalogue:
        catalogue[match_title("Fallout (2024)")] = catalogue[match_title("Fallout (2023)")]
    episodes = {}
    payloads = {}
    protected = set()
    for torrent in json.loads(qb("torrents/info")):
        save = Path(torrent["save_path"])
        if not save.is_absolute() or not (save.is_relative_to(root) or root.is_relative_to(save)):
            continue
        content = Path(torrent["content_path"])
        if content.is_absolute():
            protected.add(content)
        torrent_id = torrent["hash"]
        complete = (torrent["progress"] == 1 and torrent["amount_left"] == 0 and
                    torrent["completion_on"] > 0 and torrent["state"] in
                    {"stoppedUP", "pausedUP", "uploading", "stalledUP", "queuedUP", "forcedUP"})
        for entry in json.loads(qb("torrents/files?" + urlencode({"hash": torrent_id}))):
            rel = Path(entry["name"])
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError("unsafe path in qBittorrent list")
            path = save / rel
            if path in payloads:
                complete_entry = False
            else:
                complete_entry = complete and entry["progress"] == 1 and entry["priority"] > 0
            payloads[path] = (torrent_id, save, entry["name"], entry["size"], complete_entry)

    def move_tracked(moves):
        completed = []
        try:
            for move in moves:
                torrent_id, save, old, size, _ = payloads[move.source]
                new = str(move.target.relative_to(save))
                files = json.loads(qb("torrents/files?" + urlencode({"hash": torrent_id})))
                if (not any(f["name"] == old and f["size"] == size and f["progress"] == 1 for f in files)
                        or file_fingerprint(move.source) != move.fingerprint
                        or os.path.lexists(move.target)):
                    raise ValueError("file changed or target appeared")
                qb("torrents/renameFile", {"hash": torrent_id, "oldPath": old, "newPath": new})
                completed.append((torrent_id, old, new))
                files = json.loads(qb("torrents/files?" + urlencode({"hash": torrent_id})))
                if not any(f["name"] == new and f["size"] == size and f["progress"] == 1 for f in files):
                    raise RuntimeError("qBittorrent did not confirm the renamed file")
                if not move.target.is_file() or move.target.stat().st_size != size:
                    raise RuntimeError("renamed file not visible at the final path")
        except BaseException:
            for torrent_id, old, new in reversed(completed):
                qb("torrents/renameFile", {"hash": torrent_id, "oldPath": new, "newPath": old})
            raise

    if command[1]:
        ffmpeg = str(command[1] / "bin/ffmpeg")
    else:
        ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ValueError("FFmpeg is required to verify finished videos")
    journal = None
    count = failures = 0
    try:
        for videos, sidecars in inventory(root):
            owners, ambiguous = sidecar_owners(videos, sidecars)
            for source in videos:
                try:
                    parts = source.relative_to(root).parts
                    if len(parts) < 3 or any(EXTRA_WORDS.search(part) or part.casefold() in EXTRA_FOLDERS for part in parts):
                        continue
                    show = parts[0]
                    if not TITLE_FOLDER.fullmatch(show) or canonical_episode(source):
                        continue
                    show_id = catalogue.get(match_title(show))
                    matches = list(DOWNLOAD_EPISODE.finditer(source.stem))
                    if not show_id or len(matches) != 1 or source in ambiguous:
                        continue
                    match = matches[0]
                    season, number = map(int, match.groups())
                    for folder in parts[1:-1]:
                        if (match_folder := SEASON_FOLDER.fullmatch(folder)) and int(match_folder[1]) != season:
                            raise ValueError("filename and season folder disagree")
                    prefix = re.sub(r"\b(?:19|20)\d{2}\b", "", source.stem[:match.start()])
                    show_title = re.sub(r" \(\d{4}\)$", "", show)
                    if match_title(prefix) != match_title(show_title):
                        continue
                    tracked = payloads.get(source)
                    if ((tracked and not tracked[4]) or
                            (not tracked and any(source.is_relative_to(path) for path in protected))):
                        continue
                    if show_id not in episodes:
                        with urlopen(f"https://api.tvmaze.com/shows/{show_id}/episodes", timeout=12) as response:
                            episodes[show_id] = {
                                (item["season"], item["number"]): item
                                for item in json.load(response)
                            }
                    item = episodes[show_id].get((season, number))
                    if not item or not item.get("airdate"):
                        continue
                    if date.fromisoformat(item["airdate"]) > date.today():
                        continue
                    before = file_fingerprint(source)
                    if tracked and before[2] != tracked[3]:
                        continue
                    tag = technical(source, before[2], command)
                    checked = subprocess.run(
                        [ffmpeg, "-nostdin", "-v", "error", "-xerror", "-threads", "1",
                         "-sseof", "-45", "-i", str(source), "-t", "2", "-map", "0:v:0",
                         "-map", "0:a:0", "-f", "null", "-"],
                        cwd=command[1], capture_output=True, timeout=25)
                    if checked.returncode or checked.stderr or before != file_fingerprint(source):
                        raise ValueError("late audio/video sample did not pass")
                    target = source.with_name(f"{show} - S{season:02d}E{number:02d} - {clean_title(item['name'])} - {tag}{source.suffix}")
                    moves = [Move(source, target, before)]
                    for sidecar, prefix, tail in owners[source]:
                        moves.append(Move(sidecar, target.with_name(sidecar_name(sidecar, target, prefix, tail)),
                                          file_fingerprint(sidecar)))
                    if any(ignored(move.source.parent) or os.path.lexists(move.target) or
                           len(os.fsencode(move.target.name)) > 255 for move in moves):
                        raise ValueError("destination exists or name is too long")
                    if len({move.target for move in moves}) != len(moves):
                        raise ValueError("sidecar destinations collide")
                    if tracked and any(
                        (entry := payloads.get(move.source)) is None or entry[0] != tracked[0]
                        or not entry[4] or entry[3] != move.fingerprint[2] for move in moves
                    ):
                        raise ValueError("companion file is not complete and tracked by the same torrent")
                    if apply and tracked:
                        move_tracked(moves)
                    elif apply:
                        if journal is None:
                            journal = open_journal(root, journal_path)
                            print(f"Undo journal: {journal.name}", flush=True)
                        write_journal(journal, [[str(m.source), str(m.target), m.fingerprint] for m in moves])
                        apply_group(moves, no_replace_renamer())
                    for move in moves:
                        print(f"{'RENAMED' if apply else 'WOULD RENAME'} {move.source} -> {move.target}", flush=True)
                    count += 1
                except (OSError, ValueError, RuntimeError, KeyError, subprocess.TimeoutExpired) as error:
                    print(f"SKIP {source}: {error}", flush=True)
                    failures += 1
    finally:
        if journal:
            journal.close()
    print(f"{count} finished TV videos {'renamed' if apply else 'would be renamed'}; {failures} need review.")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, nargs="?", help="local directory to scan recursively")
    parser.add_argument("--emby-url", default=os.getenv("EMBY_URL"), help="Emby server URL (or set EMBY_URL)")
    parser.add_argument("--map-path", nargs=2, action="append", metavar=("EMBY_ROOT", "LOCAL_ROOT"),
                        help="override the configured path mappings; repeat as needed")
    parser.add_argument("--ffprobe", help="override the ffprobe executable")
    parser.add_argument("--apply", action="store_true", help="perform the renames (Linux only)")
    parser.add_argument("--flatten-tv", action="store_true",
                         help="move episodes out of release folders directly into their season folder")
    parser.add_argument("--folder-name", metavar="NAME",
                        help="rename the supplied folder itself to this name without changing its contents")
    parser.add_argument("--finished-tv", type=Path, metavar="CATALOGUE_LOG",
                        help="name completed TV downloads using TVmaze; read qBittorrent API key from stdin")
    parser.add_argument("--qb-url", help="qBittorrent Web UI URL, required with --finished-tv")
    parser.add_argument("--reviewed-preview", type=Path,
                        help="limit renames to source/destination pairs listed in this dry-run log")
    parser.add_argument("--journal", type=Path, help="write the apply journal to a new file at this path")
    parser.add_argument("--undo", type=Path, metavar="JOURNAL",
                        help="preview restoring names from a journal; add --apply to restore")
    args = parser.parse_args()
    if args.undo:
        if args.root or args.journal or args.reviewed_preview or args.flatten_tv or args.folder_name is not None or args.finished_tv:
            parser.error("--undo cannot be combined with a scan root or scan options")
        try:
            return undo(args.undo, args.apply)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
    if not args.root:
        parser.error("provide a media directory or --undo JOURNAL")
    if args.journal and not args.apply:
        parser.error("--journal requires --apply")
    root = Path(os.path.abspath(args.root))
    if not root.is_dir():
        parser.error(f"directory does not exist: {root}")
    journal = None
    try:
        if args.finished_tv:
            if args.folder_name is not None or args.flatten_tv or args.reviewed_preview:
                parser.error("--finished-tv cannot be combined with other naming modes")
            if not args.qb_url:
                parser.error("--finished-tv needs --qb-url, the qBittorrent Web UI URL")
            return rename_downloaded_tv(root, args.finished_tv, args.qb_url, args.apply,
                                        ffprobe_command(args.ffprobe), args.journal)
        if args.folder_name is not None:
            if args.flatten_tv or args.reviewed_preview:
                parser.error("--folder-name cannot be combined with --flatten-tv or --reviewed-preview")
            rename_folder(root, args.folder_name, args.apply, args.journal)
            return 0
        if excluded := ignored(root):
            print(f"IGNORE {excluded}")
            return 0
        inventories = list(inventory(root))
        if not inventories:
            print("No eligible video files found.")
            return 0
        command = ffprobe_command(args.ffprobe)
        defaults = [(remote, remote if Path(remote).is_dir() else local) for remote, local in PATH_MAP]
        mappings = [(Path(remote), Path(local)) for remote, local in args.map_path or defaults]
        if any(not remote.is_absolute() or not local.is_absolute() for remote, local in mappings):
            parser.error("--map-path requires two absolute paths")
        mappings.sort(key=lambda pair: len(pair[0].parts), reverse=True)
        wanted = {path for videos, _ in inventories for path in videos
                  if not organized_movie_title(path) and not
                  (args.flatten_tv and path.parent != root and release_season(path.parent)
                   and canonical_episode(path))}
        names = {}
        if wanted:
            if not args.emby_url:
                parser.error("set --emby-url or EMBY_URL to the Emby server")
            token = os.getenv("EMBY_API_KEY")
            if not token and sys.stdin.isatty():
                token = getpass.getpass("Emby API key: ")
            if not token:
                parser.error("set EMBY_API_KEY or run interactively to enter an Emby API key")
            names = emby_names(list(emby_items(args.emby_url, token)), wanted, mappings)
        groups = list(plan(inventories, names, command, root if args.flatten_tv else None))
        targets = Counter(move.target for group in groups for move in group)
        reviewed = None
        if args.reviewed_preview:
            with args.reviewed_preview.open() as report:
                reviewed = {line.rstrip("\n").removeprefix("WOULD RENAME ")
                            for line in report if line.startswith("WOULD RENAME ")}
        rename = no_replace_renamer() if args.apply and groups else None
        count = 0
        sidecar_count = 0
        release_count = 0
        failed = 0
        for moves in groups:
            pairs = [f"{move.source} -> {move.target}" for move in moves]
            if reviewed is not None and any(pair not in reviewed for pair in pairs):
                print(f"SKIP {moves[0].source}: rename group differs from the reviewed preview")
                continue
            collision = next((move.target for move in moves
                              if targets[move.target] > 1 or os.path.lexists(move.target)), None)
            if collision:
                print(f"SKIP {moves[0].source}: destination collision at {collision}")
                continue
            if rename:
                if journal is None:
                    journal = open_journal(root, args.journal, version=2 if args.flatten_tv else 1)
                    print(f"Undo journal: {journal.name}", flush=True)
                write_journal(journal, [[str(move.source), str(move.target), move.fingerprint]
                                        for move in moves])
                try:
                    if len(moves[-1].fingerprint) == 2:
                        archive = root / RELEASE_ARCHIVE
                        if excluded := ignored(archive):
                            raise ValueError(f"excluded by {excluded}")
                        archive.mkdir(mode=0o700, exist_ok=True)
                    apply_group(moves, rename)
                except (OSError, ValueError) as exc:
                    print(f"FAILED {moves[0].source}: {exc}", file=sys.stderr)
                    failed += 1
                    continue
            for pair in pairs:
                print(f"{'RENAMED' if rename else 'WOULD RENAME'} {pair}", flush=True)
            count += sum(move.source.suffix.lower() in VIDEO_EXTENSIONS for move in moves)
            sidecar_count += sum(len(move.fingerprint) == 5 and move.source.suffix.lower() not in VIDEO_EXTENSIONS
                                 for move in moves)
            release_count += sum(len(move.fingerprint) == 2 for move in moves)
        if args.flatten_tv:
            print(f"{release_count} release folder(s) {'archived' if args.apply else 'would be archived'}.")
        print(f"{sidecar_count} sidecar(s) {'renamed' if args.apply else 'would be renamed'}.")
        print(f"{count} video(s) {'renamed' if args.apply else 'would be renamed'}; {failed} failed.")
        return int(bool(failed))
    except (OSError, ValueError, RuntimeError, KeyError, AttributeError, http.client.HTTPException) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        if journal is not None:
            journal.close()


if __name__ == "__main__":
    sys.exit(main())
