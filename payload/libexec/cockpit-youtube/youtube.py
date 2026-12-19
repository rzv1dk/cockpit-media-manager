"""Cockpit settings, preview, and scheduled .strm creation."""

from contextlib import contextmanager
from datetime import date, datetime, timedelta
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import string
import sys
import tempfile
import unicodedata
from urllib.parse import parse_qs, urlsplit

from youtube_source import BASE, CHANNEL_ID, VIDEO_ID, discover, lookup


STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "cockpit-youtube"
DEFAULTS = {
    "channels": "", "root": "", "mount": "", "folders": "{channel}/{year}-{month}",
    "filename": "{date} - {title}", "enabled": False, "time": "04:30", "days": 14,
    "shorts": False, "link": "page",
}
# What each .strm file holds: a YouTube page link, or a link for Kodi's YouTube add-on.
LINKS = {"page": BASE + "/watch?v={}", "kodi": "plugin://plugin.video.youtube/play/?video_id={}"}
CATCH_UP = timedelta(hours=3)  # the hourly timer may run late, or after a short outage
SAMPLE = {"channel": "Example Channel", "date": "2026-12-12", "year": "2026",
          "month": "12", "day": "12", "title": "Example video", "id": "dQw4w9WgXcQ"}
HANDLE = re.compile(r"@[\w.-]{2,50}")
INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", re.I)
FORMAT = string.Formatter()


def read_state(name, default=None):
    path = STATE / f"{name}.json"
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def settings():
    """Saved settings, with defaults for fields added since they were saved."""
    return {**DEFAULTS, **(read_state("settings") or {})}


def save_state(name, data):
    fd, temp = tempfile.mkstemp(dir=STATE)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, ensure_ascii=False)
        os.replace(temp, STATE / f"{name}.json")
    finally:
        Path(temp).unlink(missing_ok=True)


@contextmanager
def lock():
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (STATE / "lock").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("A YouTube import or settings update is already running.") from None
        yield


def parse_channels(text):
    channels = []
    names, sources = set(), set()
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        parts = [part.strip() for part in line.split("|")]
        if len(parts) not in (2, 3):
            raise ValueError(f"Channel line {number}: use Folder name | @handle or UC channel ID.")
        name, source, pin = (parts + [""])[:3]
        if not name or name in (".", "..") or INVALID.search(name) or len(name.encode()) > 160:
            raise ValueError(f"Channel line {number}: invalid folder name.")
        if not (HANDLE.fullmatch(source) or CHANNEL_ID.fullmatch(source)):
            raise ValueError(f"Channel line {number}: enter a YouTube @handle or UC channel ID.")
        if pin and (not CHANNEL_ID.fullmatch(pin) or (CHANNEL_ID.fullmatch(source) and pin != source)):
            raise ValueError(f"Channel line {number}: invalid pinned channel ID.")
        source_key = pin or (source.casefold() if source.startswith("@") else source)
        if path_key(name) in names or source_key in sources:
            raise ValueError(f"Channel line {number}: duplicate folder name or channel.")
        names.add(path_key(name))
        sources.add(source_key)
        channels.append((name, source, pin))
    if not 1 <= len(channels) <= 300:
        raise ValueError("Enter between 1 and 300 channels.")
    return channels


def data_path(value, label):
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or path.anchor != "/" or path == Path("/"):
        raise ValueError(f"{label} must be an absolute folder path other than /.")
    return path


def clean_component(text, max_bytes):
    text = INVALID.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if not text:
        raise ValueError("A template expanded to an empty folder or filename.")
    if RESERVED.fullmatch(text.split(".", 1)[0]):
        text = "_" + text
    return text.encode()[:max_bytes].decode(errors="ignore").rstrip(" .")


def render_path(config, values):
    templates = config["folders"].split("/") if config["folders"] else []
    folders = [clean_component(part.format_map(values), 255) for part in templates]
    filename = clean_component(config["filename"].format_map(values), 250)
    return str(Path(*folders, filename + ".strm"))


def validate(raw):
    config = {name: raw.get(name, default) for name, default in DEFAULTS.items()}
    for name in ("root", "mount", "folders", "filename", "time"):
        config[name] = str(config[name]).strip()
    config["channels"] = str(config["channels"]).strip()
    if len(config["channels"]) > 40000:
        raise ValueError("Channel list is too long.")
    parse_channels(config["channels"])
    root = data_path(config["root"], "Destination")
    if config["mount"] and not root.is_relative_to(data_path(config["mount"], "Required mount")):
        raise ValueError("The destination must be inside the required mount.")
    for name in ("folders", "filename"):
        template = config[name]
        parts = template.split("/") if name == "folders" and template else [template]
        if (len(template) > 300 or len(parts) > 12 or (name == "filename" and "/" in template)
                or any(part in (".", "..") or (not part and template) for part in parts)):
            raise ValueError("Use relative templates with no empty or parent folder components.")
        for _, field, spec, conversion in FORMAT.parse(template):
            if field is not None and (field not in SAMPLE or spec or conversion):
                raise ValueError(f"Unsupported template field: {field}")
    if config["filename"].lower().endswith(".strm"):
        config["filename"] = config["filename"][:-5]
    render_path(config, SAMPLE)
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", config["time"]):
        raise ValueError("Choose a daily time in HH:MM format.")
    config["days"] = int(config["days"])
    if not 1 <= config["days"] <= 90 or not isinstance(config["enabled"], bool):
        raise ValueError("Look back must be between 1 and 90 days.")
    if not isinstance(config["shorts"], bool):
        raise ValueError("Include Shorts must be on or off.")
    if config["link"] not in LINKS:
        raise ValueError("Choose a link format.")
    if config["enabled"]:
        destination(config)
    return config


def pin_channels(text, resolved):
    """Add the channel IDs found for @handles as each line's third field, so later runs need only the feed."""
    lines = []
    for line in text.splitlines():
        parts = [part.strip() for part in line.split("|")]
        if len(parts) == 2 and parts[0] in resolved:
            line = f"{line.rstrip()} | {resolved[parts[0]]}"
        lines.append(line)
    return "\n".join(lines)


def destination(config):
    root = data_path(config["root"], "Destination")
    if root.resolve() != root or not root.is_dir() or not os.access(root, os.W_OK | os.X_OK):
        raise ValueError("Destination must be an existing writable directory with no symlink components.")
    if config["mount"]:
        mount = data_path(config["mount"], "Required mount")
        if not root.is_relative_to(mount) or not os.path.ismount(mount):
            # Linux bind mounts can share a device with their parent.
            mounts = [line.split()[4] for line in Path("/proc/self/mountinfo").read_text().splitlines()]
            mount_path = re.sub(r"[ \t\n\\]", lambda m: "\\" + format(ord(m[0]), "03o"), str(mount))
            if not root.is_relative_to(mount) or mount_path not in mounts:
                raise ValueError(f"Required mount is not available: {mount}")
    info = root.stat()
    return root, [info.st_dev, info.st_ino]


def path_key(value):
    return unicodedata.normalize("NFC", str(value)).casefold()


def index_files(root):
    paths = set()
    videos = set()

    def fail(error):
        raise error

    for folder, directories, files in os.walk(root, onerror=fail):
        for name in directories + files:
            path = Path(folder) / name
            paths.add(path_key(path.relative_to(root)))
            if path.suffix.lower() != ".strm" or not stat.S_ISREG(path.lstat().st_mode):
                continue
            with path.open("rb") as stream:
                raw = stream.readline(4096).decode("utf-8-sig", errors="replace").strip()
            url = urlsplit(raw)
            if url.hostname in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"):
                ids = parse_qs(url.query).get("v", []) if url.path == "/watch" else [url.path.split("/")[-1]]
            elif url.hostname == "youtu.be":
                ids = [url.path.strip("/")]
            elif url.scheme == "plugin" and url.hostname == "plugin.video.youtube":
                query = parse_qs(url.query)
                ids = query.get("video_id", []) + query.get("videoid", [])
            else:
                continue
            videos.update(video for video in ids if VIDEO_ID.fullmatch(video))
    return paths, videos


def plan(config, start, end, now):
    root, identity = destination(config)
    paths, videos = index_files(root)
    found = discover(parse_channels(config["channels"]), start, end, now, config["shorts"], frozenset(videos))
    issues = found["issues"]
    if found["resolved"]:
        config = dict(config, channels=pin_channels(config["channels"], found["resolved"]))
    entries = []
    existing = 0
    for name, video, published, title in sorted(found["uploads"], key=lambda row: (row[0], row[2], row[1])):
        if video in videos:
            existing += 1
            continue
        iso = published.isoformat()
        values = dict(channel=name, date=iso, year=iso[:4], month=iso[5:7], day=iso[8:],
                      title=title, id=video)
        try:
            relative = render_path(config, values)
        except ValueError as error:
            issues.append(f"{name} · {title}: {error}")
            continue
        if path_key(relative) in paths:
            issues.append(f"Path already exists or conflicts with another upload: {relative}")
            continue
        entries.append({"path": relative, "url": LINKS[config["link"]].format(video), "video": video})
        paths.add(path_key(relative))
        videos.add(video)
    return dict(root=str(root), identity=identity, config=config, entries=entries, existing=existing,
                excluded=found["excluded"], shorts=found["shorts"], pinned=sorted(found["resolved"]),
                issues=issues, token=secrets.token_urlsafe(24), prepared=now.isoformat(),
                start=start.isoformat(), end=end.isoformat())


def write_shortcut(root, entry):
    relative = Path(entry["path"])
    if relative.is_absolute() or ".." in relative.parts or relative.suffix != ".strm":
        raise ValueError("Unsafe shortcut path.")
    folder = root
    for name in relative.parts[:-1]:
        folder = folder / name
        folder.mkdir(exist_ok=True)
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError(f"Unsafe folder: {folder}")
    fd, temp = tempfile.mkstemp(prefix=".youtube-", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(entry["url"] + "\n")
            os.fchmod(stream.fileno(), 0o644)
        os.link(temp, root / relative)
    finally:
        Path(temp).unlink(missing_ok=True)


def apply(config, preview, mode):
    root, identity = destination(config)
    if identity != preview["identity"] or str(root) != preview["root"]:
        raise ValueError("The destination changed; generate a fresh preview.")
    paths, videos = index_files(root)
    created = 0
    existing = preview["existing"]
    issues = list(preview["issues"])
    for entry in preview["entries"]:
        if entry["video"] in videos:
            existing += 1
            continue
        if path_key(entry["path"]) in paths:
            issues.append(f"Path is now in use: {entry['path']}")
            continue
        try:
            if destination(config)[1] != identity:
                raise ValueError("The destination mount changed during the run.")
            write_shortcut(root, entry)
        except (OSError, ValueError) as error:
            issues.append(f"{entry['path']}: {error}")
            continue
        created += 1
        videos.add(entry["video"])
        paths.add(path_key(entry["path"]))
    last = dict(finished=datetime.now().astimezone().isoformat(timespec="seconds"), mode=mode,
                start=preview.get("start"), end=preview.get("end"), created=created, existing=existing,
                excluded=preview["excluded"], shorts=preview.get("shorts", 0), issues=issues)
    save_state("last", last)
    return last


def due(config, now):
    """The latest daily start time at or before now (naive local time)."""
    hour, minute = map(int, config["time"].split(":"))
    moment = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return moment if moment <= now else moment - timedelta(days=1)


def pending(config, now):
    """The start time a scheduled run is owed for, or None."""
    if not config["enabled"]:
        return None
    moment = due(config, now)
    if now - moment > CATCH_UP or read_state("scheduled-day") == moment.date().isoformat():
        return None
    return moment


def next_run(config, now):
    """When the hourly timer is expected to start the next scheduled run, or None when they are off."""
    if not config["enabled"]:
        return None
    moment = pending(config, now) or due(config, now) + timedelta(days=1)
    # The timer checks on the hour, so a run starts at the first full hour at or after its start time.
    check = moment.replace(minute=0) + (timedelta(hours=1) if moment.minute else timedelta())
    if check <= now:
        check = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return check.isoformat(timespec="minutes")


def status(config):
    now = datetime.now()
    today = now.date()
    return dict(settings=config, last=read_state("last"), example=render_path(config, SAMPLE),
                next=next_run(config, now), start=(today - timedelta(days=6)).isoformat(),
                today=today.isoformat())


def dispatch(payload):
    action = payload["action"]
    if action == "lookup":
        return lookup(payload["query"])
    config = settings()
    if action == "status":
        return status(config)
    with lock():
        config = settings()
        now = datetime.now().astimezone()
        if action == "save":
            config = validate(payload["settings"])
            save_state("settings", config)
            (STATE / "preview.json").unlink(missing_ok=True)
            return status(config)
        if action == "preview":
            start, end = (date.fromisoformat(payload[key]) for key in ("start", "end"))
            if end > now.date() or not 0 <= (end - start).days < 90:
                raise ValueError("Choose a date range of up to 90 days ending today or earlier.")
            preview = plan(config, start, end, now)
            if preview["config"] != config:
                save_state("settings", preview["config"])
            save_state("preview", preview)
            reply = {key: preview[key] for key in ("entries", "existing", "issues", "excluded", "shorts",
                                                   "pinned", "token", "root")}
            return dict(reply, channels=preview["config"]["channels"])
        if action == "apply":
            preview = read_state("preview")
            if (not preview or preview["token"] != payload["token"] or preview["config"] != config
                    or now - datetime.fromisoformat(preview["prepared"]) > timedelta(hours=2)):
                raise ValueError("This preview expired or settings changed; generate a fresh preview.")
            apply(config, preview, "Manual")
            (STATE / "preview.json").unlink(missing_ok=True)
            return status(config)
        raise ValueError("Unknown action.")


def scheduled(now=None):
    """Run once a day, at the first hourly timer check at or after the configured time."""
    now = now or datetime.now()
    if not pending(settings(), now):
        return None
    with lock():
        config = settings()
        moment = pending(config, now)
        if not moment:
            return None
        save_state("scheduled-day", moment.date().isoformat())
        today = now.date()
        try:
            preview = plan(config, today - timedelta(days=config["days"] - 1), today, now.astimezone())
            if preview["config"] != config:
                save_state("settings", preview["config"])
            return apply(preview["config"], preview, "Scheduled")
        except (ValueError, OSError, KeyError) as error:
            save_state("last", dict(finished=now.astimezone().isoformat(timespec="seconds"), mode="Scheduled",
                                    failed=True, issues=[str(error)]))
            raise


if __name__ == "__main__":
    os.umask(0o022)
    try:
        if sys.argv[1:] == ["scheduled"]:
            last = scheduled()
            if last:
                # A summary for the journal, which the Logs page reads.
                print(f"YouTube shortcuts: {last['created']} created, {last['existing']} already present, "
                      f"{len(last['issues'])} issues")
                for issue in last["issues"][:20]:
                    print(issue)
        else:
            print(json.dumps({"result": dispatch(json.loads(sys.stdin.readline(262144)))}, ensure_ascii=False))
    except (ValueError, OSError, KeyError, TypeError) as error:
        if sys.argv[1:]:
            print(str(error), file=sys.stderr)
            sys.exit(1)
        print(json.dumps({"error": str(error)}, ensure_ascii=False))
