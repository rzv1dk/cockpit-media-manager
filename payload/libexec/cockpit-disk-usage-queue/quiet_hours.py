"""When background work on media may run: only between two times of day, and not while someone watches in Emby.

Encode's worker pauses for these rules and continues afterwards; File Health's scan stops and carries on later.
The rules are the signed-in user's own, set on the Encode page."""

import datetime
import importlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

FILE = Path.home() / ".local/state/cockpit-disk-usage/quiet-hours.json"
DEFAULTS = {"hours": False, "start": "23:00", "end": "07:00", "finish": False, "emby": False}
TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
EMBY_EVERY = 60  # seconds between questions to Emby


def read():
    try:
        saved = json.loads(FILE.read_text())
    except (OSError, ValueError):
        return dict(DEFAULTS)
    settings = {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}} if isinstance(saved, dict) else dict(DEFAULTS)
    try:
        return check(settings)
    except ValueError:
        return dict(DEFAULTS)


def check(settings):
    if any(type(settings.get(name)) is not bool for name in ("hours", "finish", "emby")):
        raise ValueError("Choose which quiet hours rules to use.")
    if any(not isinstance(settings.get(name), str) or not TIME.fullmatch(settings[name]) for name in ("start", "end")):
        raise ValueError("Enter both times as hours and minutes, such as 23:00.")
    if settings["hours"] and settings["start"] == settings["end"]:
        raise ValueError("The start and end times must differ.")
    return {name: settings[name] for name in DEFAULTS}


def save(request):
    settings = check(request)
    if settings["emby"] and emby_connection() is None:
        raise ValueError("Save the Emby connection in Settings first.")
    FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=FILE.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(settings, handle)
            handle.close()
            os.replace(temporary, FILE)
        finally:
            temporary.unlink(missing_ok=True)
    return settings


def in_hours(settings, now):
    """Whether this time of day (the server's) is inside the hours, which may cross midnight."""
    clock, start, end = now.strftime("%H:%M"), settings["start"], settings["end"]
    return start <= clock < end if start < end else clock >= start or clock < end


def rename_module():
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    return importlib.import_module("rename-formats")


def emby_connection():
    module = rename_module()
    saved = module.read(module.SETTINGS, {}) or {}
    return (saved["embyUrl"], saved["embyKey"]) if saved.get("embyUrl") and saved.get("embyKey") else None


def emby_playing():
    """Whether a video is playing (not paused) in Emby now."""
    connection = emby_connection()
    if not connection:
        return False
    sessions = rename_module().emby_get(*connection, "Sessions?ActiveWithinSeconds=600", 8 * 1024 * 1024, "Emby did not answer.")
    for session in sessions if isinstance(sessions, list) else []:
        item = session.get("NowPlayingItem") if isinstance(session, dict) else None
        state = session.get("PlayState") if isinstance(session, dict) else None
        if isinstance(item, dict) and item.get("MediaType") == "Video" and not (isinstance(state, dict) and state.get("IsPaused")):
            return True
    return False


class Watch:
    """The rules as they stand now. Emby is asked at most once a minute, and only when that rule is on."""

    def __init__(self):
        self.asked, self.playing = None, False

    def hold(self, running=False):
        """Why work must wait, or "" when it may run. With `finish` chosen, work already running isn't stopped by the clock."""
        settings = read()
        if settings["hours"] and not (running and settings["finish"]) and not in_hours(settings, datetime.datetime.now()):
            return f"Waiting for quiet hours, from {settings['start']} to {settings['end']}."
        if not settings["emby"]:
            self.asked = None
            return ""
        if self.asked is None or time.monotonic() - self.asked >= EMBY_EVERY:
            self.asked = time.monotonic()
            try:
                self.playing = emby_playing()
            except (ValueError, OSError):
                self.playing = False  # Emby is off or unreachable, so nobody is watching through it
        return "Waiting while someone is watching in Emby." if self.playing else ""
