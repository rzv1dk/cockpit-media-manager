"""TV Shows' settings, watch list, requests and searches that found nothing, kept for the signed-in user."""

import json
import os
from pathlib import Path
import re
import tempfile


STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "cockpit-media-tvshows"
QUALITIES = ("2160", "1080", "720")          # preference order: highest first
QUALITY_LABELS = {"2160": "4K", "1080": "1080p", "720": "720p"}
INTERVALS = (1, 3, 6, 12, 24)
COOLDOWN = 7 * 24 * 3600                     # a request is not repeated automatically for a week
MAX_SEARCHES = 30                            # Prowlarr searches per run
NOT_FOUND_HOURS = (6, 12, 24)                # wait after the 1st, 2nd and 3rd search that found nothing; daily after that
BACKOFF_SLACK = 1800                         # a check up to half an hour early still counts as due
MAX_SHOWS = 200
MAX_TORRENT = 2 * 1024 * 1024
TV_CATEGORY = 5000
DEFAULTS = {"auto": False, "interval": 6, "category": "tv", "qualities": ["1080", "720"]}


def emit(data):
    print(json.dumps(data, allow_nan=False), flush=True)


def progress(text):
    emit({"progress": text})


# ---------- state ----------

def read(name, default):
    try:
        return json.loads((STATE / f"{name}.json").read_text())
    except (FileNotFoundError, ValueError):
        return default


def write(name, value):
    write_file(STATE / f"{name}.json", value)


def write_file(path, value):
    """Write JSON in one step, so a reader never sees half a file."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(value, handle)
            handle.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def settings():
    saved = read("settings", {})
    return {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}


def watchlist():
    return read("watchlist", [])


def requests_made():
    return read("requests", {})


def not_found():
    """Searches that found nothing: {"SHOW:S01E02" or "SHOW:S01": {"at": time, "tries": count}}."""
    saved = read("notfound", {})
    if not isinstance(saved, dict):
        return {}
    return {key: {"at": entry["at"], "tries": entry["tries"]} for key, entry in saved.items()
            if re.fullmatch(r"[A-Za-z0-9-]{1,64}:S\d{2,3}(E\d{2,4})?", key) and isinstance(entry, dict)
            and type(entry.get("at")) is int and type(entry.get("tries")) is int and entry["tries"] >= 1}


def next_try(entry):
    """When an automatic check may search again for something that wasn't found."""
    return entry["at"] + NOT_FOUND_HOURS[min(entry["tries"], len(NOT_FOUND_HOURS)) - 1] * 3600


def save_checks(checked):
    """Record when shows were checked and how many episodes they miss, keeping any change made
    to the watch list (a show added or removed, its qualities) while the check ran."""
    by_id = {show["id"]: show for show in checked}
    shows = watchlist()
    for show in shows:
        done = by_id.get(show["id"])
        if done:
            show.update({k: done[k] for k in ("checked", "missing") if k in done})
    write("watchlist", shows)
    return shows


def valid_qualities(value):
    if not isinstance(value, list) or not value or any(q not in QUALITIES for q in value):
        raise ValueError("Choose at least one quality: 720p, 1080p or 4K.")
    return [q for q in QUALITIES if q in value]


def valid_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,64}", value):
        raise ValueError("Invalid show.")
    return value
