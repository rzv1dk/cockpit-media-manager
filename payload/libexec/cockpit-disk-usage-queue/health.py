"""File Health for Media Manager: a slow background check for videos that are damaged, cut off or will show green.

The check only reads files. A listed file changes only when asked from the page: deleted there, or sent to the Encode
queue to be fixed by re-encoding (the `fix` request). `health.py scheduled` is run hourly by cockpit-media-health@USER.timer: while the
check is on, and its own schedule (days, hours of the day, minutes of each hour) and Encode's quiet hours allow it,
it works through the libraries for part of each hour, new and changed files first. A quick check reads each file's details, decodes its first half minute and looks for its end; a full check
decodes all of it. Either also looks for videos that will show a green picture: ones whose picture is green, and ones
in a format many players and TVs can't show. Other requests are one JSON line on standard input, answered with {"result"} or {"error"}."""

import contextlib
import datetime
import fcntl
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time

import encoder
import library_naming as naming
import quiet_hours
import site_config

STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "cockpit-media-health"
DEFAULTS = {"on": False, "depth": "quick", "again": 180, "green": True,
            "when": "always", "start": "01:00", "end": "06:00", "days": [0, 1, 2, 3, 4, 5, 6], "minutes": 45}
LATER = ("green", "when", "start", "end", "days", "minutes")  # settings added since the first version: older pages don't send them
MINUTES = (15, 30, 45, 55)  # of each hour's run; under the hour, so one run ends before the next starts
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
DEPTHS = ("quick", "full")
AGAIN = (0, 90, 180, 365)  # days before a sound file is checked again; 0: only when it changes
START = 30                 # seconds decoded at the start by a quick check
LIST_LIMIT = 500
ENDS = re.compile(r"partial file|ended prematurely|truncated|end of file|moov atom not found", re.I)


class Held(Exception):
    """Quiet hours began, or the library went away, while a file was being checked: nothing is recorded for it."""


class Slow(Exception):
    """A file took too long to read. That says more about the disk than the file, so it isn't called damaged."""


SLOW_TRIES = 3  # slow reads in a row before a file is listed, as having errors


# ---------- settings and records ----------

def settings():
    try:
        saved = json.loads((STATE / "settings.json").read_text())
        return check_settings({**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}})
    except (OSError, ValueError, AttributeError):
        return dict(DEFAULTS)


def check_settings(value):
    value = {**{name: DEFAULTS[name] for name in LATER}, **value}
    if type(value.get("on")) is not bool or value.get("depth") not in DEPTHS or type(value.get("again")) is not int \
            or value["again"] not in AGAIN or type(value["green"]) is not bool:
        raise ValueError("Choose whether to check files, how thoroughly and how often.")
    days, start, end = value["days"], value["start"], value["end"]
    if value["when"] not in ("always", "hours") or type(value["minutes"]) is not int or value["minutes"] not in MINUTES:
        raise ValueError("Choose when the check may run and for how long each hour.")
    if not isinstance(days, list) or not days or any(type(day) is not int or not 0 <= day <= 6 for day in days) or len(set(days)) != len(days):
        raise ValueError("Choose at least one day for the check to run on.")
    if not all(isinstance(time_, str) and TIME.fullmatch(time_) for time_ in (start, end)):
        raise ValueError("Give the start and end times as hours and minutes, such as 01:00.")
    if value["when"] == "hours":
        minutes = lambda text: int(text[:2]) * 60 + int(text[3:])  # noqa: E731
        if (minutes(end) - minutes(start)) % 1440 < 60:  # the run starts once an hour, so a shorter time could be missed
            raise ValueError("The check needs at least an hour: choose start and end times an hour or more apart.")
    return {**{name: value[name] for name in DEFAULTS}, "days": sorted(days)}


def now():
    return datetime.datetime.now()  # the server's own time


def schedule(current):
    """The days and hours the check keeps to, in words. "" when it may run at any time."""
    days = current["days"]
    if len(days) == 7:
        which = ""
    elif days == list(range(days[0], days[-1] + 1)) and len(days) > 2:
        which = f"{DAYS[days[0]]} to {DAYS[days[-1]]}"
    else:
        which = ", ".join(DAYS[day] for day in days)
    hours = f"from {current['start']} to {current['end']}" if current["when"] == "hours" else ""
    if not hours:
        return which and f"on {which}"
    if which and current["start"] > current["end"]:
        return f"{hours}, starting on {which}"  # the hours run past midnight into the next morning
    return f"{hours} on {which}" if which else hours


def off_schedule(current):
    """Why the check must wait for its own days and hours, or "" when they allow it now."""
    moment = now()
    day, clock = moment.weekday(), moment.strftime("%H:%M")
    if current["when"] == "hours":
        start, end = current["start"], current["end"]
        if not (start <= clock < end if start < end else clock >= start or clock < end):
            return f"Waiting for its hours, {schedule(current)}."
        if start > end and clock < end:
            day = (day - 1) % 7  # after midnight still belongs to the evening it started on
    return "" if day in current["days"] else f"Waiting for its days: it runs {schedule(current)}."


def connect():
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(STATE / "health.sqlite3", timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, depth TEXT NOT NULL,
        status TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', checked INTEGER NOT NULL, ignored INTEGER NOT NULL DEFAULT 0)""")
    if "green" not in {row["name"] for row in db.execute("PRAGMA table_info(files)")}:
        with contextlib.suppress(sqlite3.OperationalError):  # another run added it just now
            db.execute("ALTER TABLE files ADD COLUMN green INTEGER NOT NULL DEFAULT 0")  # 1: looked at for a green picture
    db.execute("CREATE TABLE IF NOT EXISTS slow (path TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, tries INTEGER NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS progress (id INTEGER PRIMARY KEY CHECK (id = 1), total INTEGER, left INTEGER, "
               "at INTEGER, note TEXT)")
    return db


def note(db, text, total=None, left=None):
    with db:
        db.execute("INSERT INTO progress VALUES (1, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET total = coalesce(excluded.total, total), "
                   "left = coalesce(excluded.left, left), at = excluded.at, note = excluded.note", (total, left, int(time.time()), text))


def print_of(path):
    """What tells that a file changed. Not its name or folder, so a renamed library file is a new path only."""
    info = path.stat()
    return f"{info.st_size}:{info.st_mtime_ns}"


# ---------- checking one file ----------

def run(argv, cwd, limit, may_go_on):
    """(exit status, output, errors) of an FFmpeg tool, stopped when it takes too long or work must wait."""
    with subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, errors="replace") as child:
        until = time.monotonic() + limit
        while True:
            try:
                out, err = child.communicate(timeout=20)
                return child.returncode, out, err
            except subprocess.TimeoutExpired:
                if not may_go_on():
                    child.kill()
                    child.communicate()
                    raise Held() from None
                if time.monotonic() > until:
                    child.kill()
                    child.communicate()
                    raise Slow() from None


def messages(text, path):
    """FFmpeg's errors without its component names, addresses and the file's own path, each once."""
    found = []
    for line in text.splitlines():
        line = re.sub(r"\[[^\]]* @ 0x[0-9a-f]+\]\s*", "", line).replace(f"{path}: ", "").strip()
        line = re.sub(r"^Last message repeated.*", "", line)
        if line and line not in found:
            found.append(line)
    return found


def clock(seconds):
    seconds = int(seconds)
    return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"


# ---------- videos that will show green ----------

DETAILS = ("format=duration:stream=codec_type,codec_name,profile,pix_fmt:stream_disposition=attached_pic:"
           "stream_side_data=side_data_type,dv_profile,dv_bl_signal_compatibility_id")
GREEN_BELOW = 70  # both colour channels under this (of 255) is a green no camera or film produces: grass is near 100
SAMPLES = (0.1, 0.5, 0.9)


def details(path, tools, may_go_on):
    ffprobe, cwd = tools[1], tools[2]
    return run([ffprobe, "-v", "error", "-show_entries", DETAILS, "-of", "json", str(path)], cwd, 120, may_go_on)


def picture(data):
    """The video track among FFprobe's streams, or None."""
    return next((s for s in data.get("streams", []) if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")), None)


def length_of(data):
    try:
        return float(data["format"]["duration"])
    except (KeyError, TypeError, ValueError):
        return 0.0  # some transport streams don't record one


def green_format(video):
    """Why this video's format shows green on players that can't handle it, or ""."""
    codec, pixels = str(video.get("codec_name") or ""), str(video.get("pix_fmt") or "")
    for side in video.get("side_data_list") or []:
        profile, fallback = side.get("dv_profile"), side.get("dv_bl_signal_compatibility_id")
        if profile == 5 or (profile is not None and fallback == 0):
            return (f"Dolby Vision profile {profile}, which has no HDR10 or SDR picture to fall back on: it shows green and purple "
                    "on any TV or player without Dolby Vision.")
    if codec == "h264" and re.search(r"p1[0246](le|be)$", pixels):
        return ("10-bit H.264 (High 10): most TVs, phones and hardware decoders can't decode it, and show a green or scrambled "
                "picture. It plays in software players.")
    if codec in ("h264", "hevc", "vp9", "av1") and re.match(r"yuvj?4(22|44)p", pixels):
        kind = "4:4:4" if "444" in pixels else "4:2:2"
        return (f"{kind} colour: most TVs and hardware decoders only handle 4:2:0, and can show a green or pink picture, or none. "
                "It plays in software players.")
    return ""


def green_frame(path, at, tools, may_go_on):
    """True or False for whether the frame at that second is green all over; None when there is no frame there."""
    code, out, err = run([tools[0], "-nostdin", "-v", "error", "-ss", f"{at:.2f}", "-i", str(path), "-map", "0:V:0", "-frames:v", "1",
                          "-vf", "scale=64:64,format=yuv444p,signalstats,metadata=mode=print:file=-", "-f", "null", "-"],
                         tools[2], 300, may_go_on)
    found = {name: float(value) for name, value in re.findall(r"lavfi\.signalstats\.([UV]HIGH)=(\d+(?:\.\d+)?)", out)}
    if code or len(found) != 2:
        return None
    return found["UHIGH"] < GREEN_BELOW and found["VHIGH"] < GREEN_BELOW  # nine tenths of the frame or more


def shows_green(path, data, tools, may_go_on=lambda: True):
    """Why a video that opens will show green, or "". Its own picture is looked at first, then its format."""
    video = picture(data)
    if video is None:
        return ""
    length = length_of(data)
    seen = [green_frame(path, at, tools, may_go_on) for at in ([length * share for share in SAMPLES] if length > 0 else (0, 30, 120))]
    seen = [frame for frame in seen if frame is not None]
    if len(seen) >= 2 and all(seen):  # one green frame can be a title card; every sample across the video can't
        return (f"The picture itself is green: all {len(seen)} frames looked at, from start to end, are solid green. "
                "It was probably encoded wrongly.")
    return green_format(video)


def green_only(path, tools, may_go_on=lambda: True):
    """shows_green for a file already checked, without decoding it again. None when it can't be opened now."""
    code, out, _ = details(path, tools, may_go_on)
    return None if code else shows_green(path, json.loads(out or "{}"), tools, may_go_on)


def examine(path, depth, tools, may_go_on=lambda: True, green=True):
    """("ok" | "damaged" | "green" | "errors", a plain reason). Damaged: unreadable or cut off. Green: it will show a
    green picture, everywhere or on many players. Errors: it plays, with faults."""
    ffmpeg, ffprobe, cwd = tools
    code, out, err = details(path, tools, may_go_on)
    said = messages(err, path)
    if code:
        cut = any(ENDS.search(line) for line in said)
        return "damaged", "The file is cut off or incomplete, so it can't be opened." if cut else \
            f"The file can't be opened: {said[0][:200] if said else 'FFprobe failed'}"
    data = json.loads(out or "{}")
    if picture(data) is None:
        return "damaged", "There is no video in the file."
    length = length_of(data)  # 0 when none is recorded, so a missing end can't be told
    if length > 60:
        # The last packets there are, whichever track they belong to, against the length the file claims.
        slack = max(15.0, length * 0.02)
        code, out, err = run([ffprobe, "-v", "error", "-read_intervals", f"{length - slack * 2:.0f}%", "-show_entries", "packet=pts_time",
                              "-of", "csv=p=0", str(path)], cwd, 600, may_go_on)
        times = [float(value) for value in re.findall(r"^\d+(?:\.\d+)?", out, re.M)]
        if not times or max(times) < length - slack or any(ENDS.search(line) for line in messages(err, path)):
            reached = f" It stops at about {clock(max(times))} of {clock(length)}." if times and max(times) < length - slack else ""
            return "damaged", f"The end of the file is missing.{reached}"
    part = ["-t", str(START)] if depth == "quick" else []
    code, out, err = run([ffmpeg, "-nostdin", "-v", "error", "-threads", "2", "-i", str(path), *part, "-map", "0:V:0", "-map", "0:a?",
                          "-f", "null", "-progress", "pipe:1", "-"], cwd, 300 if depth == "quick" else 6 * 3600, may_go_on)
    said = messages(err, path)
    frames = [int(value) for value in re.findall(r"^frame=\s*(\d+)", out, re.M)]
    if code or not frames or not frames[-1]:
        return "damaged", f"The video can't be decoded{f': {said[0][:200]}' if said else '.'}"
    if green and (reason := shows_green(path, data, tools, may_go_on)):
        return "green", reason + (" It also has decoding errors." if said else "")
    if said:
        where = "in its first half minute" if depth == "quick" else "while decoding it"
        return "errors", f"{len(said)} {'kind' if len(said) == 1 else 'kinds'} of error {where}: {said[0][:200]}"
    return "ok", ""


# ---------- the hourly run ----------

def wanted(db, current, now):
    """Every library video that needs a check, never checked or changed files first; how many videos there are; and
    those in the list that only need looking at for green, having been checked before that was looked for."""
    known = {row["path"]: row for row in db.execute("SELECT * FROM files")}
    first, later, seen, read, light = [], [], set(), [], []
    for folder, _, _ in site_config.LIBRARIES:
        if not site_config.available(folder):
            continue
        try:
            with contextlib.redirect_stdout(io.StringIO()):  # inventory names the folders it leaves out
                videos = [video for group, _ in naming.inventory(folder) for video in group]
        except OSError:
            continue
        read.append(folder)
        for video in videos:
            path = str(video)
            seen.add(path)
            try:
                mark = print_of(video)
            except OSError:
                continue
            row = known.get(path)
            if row is None or row["fingerprint"] != mark:
                first.append(video)
            elif row["depth"] == "quick" and current["depth"] == "full":
                later.append((row["checked"], video))
            elif current["again"] and row["status"] == "ok" and now - row["checked"] > current["again"] * 86400:
                later.append((row["checked"], video))
            elif current["green"] and not row["green"] and row["status"] in ("ok", "errors"):
                light.append(video)
    # Files gone from a library that could be read are forgotten; one that isn't mounted keeps its records.
    gone = [(path,) for path in known if path not in seen and (any(Path(path).is_relative_to(folder) for folder in read)
                                                               or site_config.library_of(path) is None)]
    with db:
        db.executemany("DELETE FROM files WHERE path = ?", gone)
    with db:
        db.executemany("DELETE FROM slow WHERE path = ?", [(path,) for (path,) in db.execute("SELECT path FROM slow") if path not in seen])
    slow = {path for (path,) in db.execute("SELECT path FROM slow")}  # these wait until the others are done
    first.sort(key=lambda video: str(video) in slow)
    return first + light + [video for _, video in sorted(later, key=lambda item: item[0])], len(seen), set(light)


def scan(db, current, seconds=None, asked=False):
    """One run. `asked`: someone pressed Check now, so the check's own days and hours don't hold it; quiet hours still do."""
    seconds = current["minutes"] * 60 if seconds is None else seconds
    watch = quiet_hours.Watch()
    hold = watch.hold
    watch.hold = lambda running=False: hold(running) or ("" if asked else off_schedule(current))
    try:
        tools = encoder.ffmpeg_tools()
    except ValueError:
        note(db, "FFmpeg was not found. Install FFmpeg, or add an Emby install folder in Settings.")
        return 0
    if reason := watch.hold():
        note(db, reason)
        return 0
    note(db, "Listing the libraries…")
    todo, total, light = wanted(db, current, time.time())
    until, done = time.monotonic() + seconds, 0
    for number, video in enumerate(todo):
        if reason := watch.hold():
            note(db, reason, total, len(todo) - number)
            return done
        if time.monotonic() > until:
            break
        note(db, f"Checking {video.name}", total, len(todo) - number)
        library = site_config.library_of(video)
        if video in light:  # checked before green was looked for: only that is added, without decoding it again
            try:
                mark = print_of(video)
                reason = green_only(video, tools, lambda: not watch.hold(running=False))
                if reason is None or print_of(video) != mark or not (library and site_config.available(library[0])):
                    continue
            except (Held, Slow, OSError, ValueError):
                continue
            with db:
                if reason:
                    db.execute("UPDATE files SET status = 'green', detail = ?, ignored = 0 WHERE path = ? AND fingerprint = ? "
                               "AND status IN ('ok', 'errors')", (reason, str(video), mark))
                db.execute("UPDATE files SET green = 1 WHERE path = ? AND fingerprint = ?", (str(video), mark))
            done += 1
            continue
        try:
            mark = print_of(video)
            status, detail = examine(video, current["depth"], tools, lambda: not watch.hold(running=False), current["green"])
            if print_of(video) != mark:
                continue  # changed meanwhile, so it's checked next time
        except Slow:
            # Tried again on later runs. Only a file that is slow every time is listed, and never as damaged.
            row = db.execute("SELECT fingerprint, tries FROM slow WHERE path = ?", (str(video),)).fetchone()
            tries = row["tries"] + 1 if row and row["fingerprint"] == mark else 1
            with db:
                db.execute("INSERT INTO slow VALUES (?, ?, ?) ON CONFLICT (path) DO UPDATE SET fingerprint = excluded.fingerprint, "
                           "tries = excluded.tries", (str(video), mark, tries))
            if tries < SLOW_TRIES:
                continue
            status, detail = "errors", (f"It took too long to read, {SLOW_TRIES} times in a row. The disk may be slow or asleep, "
                                        "or the file may be damaged.")
        except (Held, OSError, ValueError):
            continue
        if status != "ok" and not (library and site_config.available(library[0])):
            continue  # the disk went away: that says nothing about the file
        with db:
            db.execute("INSERT INTO files (path, fingerprint, depth, status, detail, checked, green) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (path) "
                       "DO UPDATE SET ignored = CASE WHEN fingerprint = excluded.fingerprint THEN ignored ELSE 0 END, "
                       "fingerprint = excluded.fingerprint, depth = excluded.depth, status = excluded.status, detail = excluded.detail, "
                       "checked = excluded.checked, green = excluded.green",
                       (str(video), mark, current["depth"], status, detail, int(time.time()), int(current["green"])))
            db.execute("DELETE FROM slow WHERE path = ?", (str(video),))
        done += 1
    left = len(todo) - done
    note(db, "Up to date." if not left else "Continues within the hour.", total, left)
    return done


def scheduled():
    current, asked = settings(), STATE / "check-now"
    if not current["on"] and not asked.exists():
        return
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (STATE / "lock").open("a") as lock:
        for attempt in range(10):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(0.3)  # the page looks at this lock for an instant; a run holds it for minutes
        else:
            return  # the last run is still going
        now_asked = asked.exists()
        asked.unlink(missing_ok=True)
        with contextlib.closing(connect()) as db:
            scan(db, current, asked=now_asked)


# ---------- requests from the page ----------

def bad():
    """The SQL for a file with a problem to list. With the green check turned off, what it found is left out."""
    return "status != 'ok'" if settings()["green"] else "status NOT IN ('ok', 'green')"


# What re-encoding can't put right: nothing can be read, there is no picture, the picture itself is wrong, or the
# format would lose what makes it special. Everything else listed can be tried.
NO_FIX = ("The file can't be opened", "The file is cut off or incomplete", "There is no video", "The video can't be decoded",
          "The picture itself is green", "Dolby Vision", "It took too long to read")


def fixable(status, detail):
    return status != "ok" and not detail.startswith(NO_FIX)


def identity(path):
    """The file as the delete and encode helpers know it, or "" when it is gone."""
    try:
        info = os.lstat(path)
    except OSError:
        return ""
    return ":".join(str(value) for value in (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))


def fixes():
    """{path: its latest fix on the Encode queue, as {"status", "percent", "message"}}."""
    queue = Path.home() / ".local/state/cockpit-disk-usage/queue.sqlite3"
    if not queue.exists():
        return {}
    try:
        with contextlib.closing(sqlite3.connect(f"{queue.as_uri()}?mode=ro", uri=True, timeout=5)) as db:
            return {path: {"status": status, "percent": percent, "message": message.splitlines()[0][:300] if message else ""}
                    for path, status, percent, message in db.execute(
                        "SELECT path, status, percent, message FROM jobs JOIN repairs ON repairs.job_id = jobs.id ORDER BY jobs.id")}
    except sqlite3.Error:
        return {}  # an older queue with no fixes in it


def fix(path, row):
    """Send a listed file to the Encode queue to be re-encoded past its faults. The original is kept beside it."""
    if not fixable(row["status"], row["detail"]):
        raise ValueError("Re-encoding can't fix this kind of problem. Get the file again, or delete it.")
    mark = identity(path)
    if not mark:
        raise ValueError("That file is no longer there. Use Check again.")
    send_to_queue(path, mark)


def send_to_queue(path, mark):
    done = subprocess.run([sys.executable, str(Path(__file__).with_name("queue.py")), "repair", path, mark],
                          capture_output=True, text=True, timeout=120)
    if done.returncode:
        raise ValueError(done.stderr.strip().removeprefix("Error: ")[-600:] or "The file could not be added to the Encode queue.")


def problems(db):
    known = fixes()
    return [{**dict(row), "fingerprint": identity(row["path"]), "fixable": fixable(row["status"], row["detail"]),
             "fix": known.get(row["path"]), "fixing": known.get(row["path"], {}).get("status") in ("queued", "running", "cancelling")}
            for row in db.execute(f"SELECT path, status, detail, checked, depth FROM files WHERE {bad()} AND ignored = 0 "
                                  "ORDER BY status, path LIMIT ?", (LIST_LIMIT,))]


def running():
    try:
        with (STATE / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
    except BlockingIOError:
        return True


def overview(db):
    row = db.execute("SELECT * FROM progress").fetchone()
    count = lambda where: db.execute(f"SELECT count(*) FROM files WHERE {where}").fetchone()[0]  # noqa: E731
    return {"settings": settings(), "schedule": schedule(settings()), "clock": now().strftime("%H:%M"), "running": running(), "libraries": len(site_config.LIBRARIES),
            "progress": dict(row) if row else None, "problems": problems(db),
            "counts": {"checked": count("1"), "ok": count(f"NOT ({bad()})"), "ignored": count(f"ignored = 1 AND {bad()}"),
                       "problems": count(f"{bad()} AND ignored = 0"), "green": count("status = 'green' AND ignored = 0") if settings()["green"] else 0}}


def handle(request):
    action = request.get("action")
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.closing(connect()) as db:
        if action == "save":
            value = check_settings(request)
            temporary = STATE / "settings.json.new"
            temporary.write_text(json.dumps(value))
            os.replace(temporary, STATE / "settings.json")
        elif action == "check-now":
            (STATE / "check-now").touch()
        elif action in ("ignore", "again", "fix", "deleted"):
            path = request.get("path")
            paths = request.get("paths")
            if action == "deleted" and isinstance(paths, list) and len(paths) <= LIST_LIMIT and all(isinstance(p, str) for p in paths):
                with db:  # several at once: each record goes once its file really is gone
                    for gone in paths:
                        if not os.path.lexists(gone):
                            db.execute("DELETE FROM files WHERE path = ?", (gone,))
                            db.execute("DELETE FROM slow WHERE path = ?", (gone,))
                return overview(db)
            row = db.execute("SELECT status, detail FROM files WHERE path = ?", (path,)).fetchone() if isinstance(path, str) else None
            if not row:
                raise ValueError("That file is no longer listed. Reload the page.")
            if action == "fix":
                fix(path, row)
            with db:
                if action == "ignore":  # until the file changes
                    db.execute("UPDATE files SET ignored = 1 WHERE path = ?", (path,))
                elif action == "deleted":  # the page deleted it: its record goes, once the file really is gone
                    if not os.path.lexists(path):
                        db.execute("DELETE FROM files WHERE path = ?", (path,))
                        db.execute("DELETE FROM slow WHERE path = ?", (path,))
                elif action == "fix":
                    pass
                else:
                    db.execute("UPDATE files SET fingerprint = '' WHERE path = ?", (path,))
                    (STATE / "check-now").touch()
        elif action == "show-ignored":
            with db:
                db.execute("UPDATE files SET ignored = 0")
        elif action != "status":
            raise ValueError("Invalid File Health request.")
        return overview(db)


if __name__ == "__main__":
    if sys.argv[1:] == ["scheduled"]:
        scheduled()
        sys.exit(0)
    try:
        print(json.dumps({"result": handle(json.loads(sys.stdin.buffer.readline(65536)))}))
    except (OSError, ValueError, sqlite3.Error) as error:
        print(json.dumps({"error": str(error) or "File Health could not finish the request."}))
