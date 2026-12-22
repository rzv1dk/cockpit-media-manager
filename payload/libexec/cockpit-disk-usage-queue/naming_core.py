"""What library renaming works from: files and sidecars, Emby's names, titles, FFprobe's technical
details and the plan of moves. Nothing here changes a file. Other modules use it through library_naming."""

from dataclasses import dataclass
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import shutil
import site_config
from site_config import EMBY_BUNDLES, library_of
import stat
import subprocess
from urllib.parse import urlencode, urlsplit


VIDEO_EXTENSIONS = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".mpg", ".mpeg",
                    ".ts", ".m2ts", ".webm", ".wmv", ".flv"}
SIDECAR_EXTENSIONS = {".nfo", ".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx",
                      ".smi", ".sup", ".sami", ".lrc", ".png", ".jpg", ".jpeg",
                      ".webp", ".bif", ".edl", ".chapters", ".xml"}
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
