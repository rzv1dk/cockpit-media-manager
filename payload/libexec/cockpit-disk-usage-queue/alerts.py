"""Alerts from Media Manager: little free space for a library, an indexer that keeps failing, episodes that have
arrived and damaged files, sent with Updates' notifications (cockpit-notify).

cockpit-media-alerts@USER.timer runs `alerts.py send USER` as root every 15 minutes, because only root may send. The
root half does nothing but that: it runs this file again as USER (`collect`), which reads the user's own settings and
saved connections and prints a short list, and passes each one on. `delivered` then remembers what was sent, so each
thing is told once. Requests from the page are one JSON line on standard input."""

import contextlib
import datetime
import importlib.machinery
import json
import os
from pathlib import Path
import pwd
import re
import sqlite3
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True  # a cache folder beside the helpers would fail the release's layout check
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "cockpit-media-alerts"
NOTIFY = os.environ.get("COCKPIT_NOTIFY", "/usr/local/sbin/cockpit-notify")
DEFAULTS = {"space": True, "freeGB": 50, "indexers": True, "failingHours": 6, "episodes": True, "damaged": True}
LIMITS = {"freeGB": (1, 100000), "failingHours": (1, 168)}
GAP = 86400     # after this long without a check, episodes that arrived meanwhile are old news
MAX_ALERTS = 8
GB = 1024 ** 3


# ---------- settings and memory (the user's) ----------

def read(name, default):
    try:
        value = json.loads((STATE / f"{name}.json").read_text())
        return value if isinstance(value, type(default)) else default
    except (OSError, ValueError):
        return default


def write(name, value):
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=STATE, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(value, handle)
            handle.close()
            os.replace(temporary, STATE / f"{name}.json")
        finally:
            temporary.unlink(missing_ok=True)


def check_settings(value):
    if any(type(value.get(name)) is not bool for name in ("space", "indexers", "episodes", "damaged")):
        raise ValueError("Choose which alerts to send.")
    for name, (low, high) in LIMITS.items():
        if type(value.get(name)) is not int or not low <= value[name] <= high:
            raise ValueError(f"Enter a whole number from {low} to {high:,} for " + ("the free space." if name == "freeGB" else "the hours."))
    return {name: value[name] for name in DEFAULTS}


def settings():
    try:
        return check_settings({**DEFAULTS, **{k: v for k, v in read("settings", {}).items() if k in DEFAULTS}})
    except ValueError:
        return dict(DEFAULTS)


# ---------- what there is to tell (run as the user) ----------

def few(names, most=5):
    names = list(names)
    return ", ".join(names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")


def low_space(limit_gb, told):
    """Filesystems holding a library or downloads folder with little free space. Told again once it has recovered by a tenth."""
    import site_config
    disks = {}
    for folder, name in [(folder, name) for folder, _, name in site_config.LIBRARIES] + [(folder, "Downloads") for folder in site_config.DOWNLOADS]:
        if not site_config.available(folder):
            continue
        try:
            info = os.statvfs(folder)
            disks.setdefault(folder.stat().st_dev, {"free": info.f_bavail * info.f_frsize, "names": []})["names"].append(name)
        except OSError:
            continue
    alerts, still = [], []
    for disk in disks.values():
        names = sorted(set(disk["names"]))
        key, free = "|".join(names), disk["free"] / GB
        if free < limit_gb:
            still.append(key)
            if key not in told:
                alerts.append({"keys": [key], "title": f"Little space left for {few(names, 3)}", "message":
                               f"{free:.1f} GB is free where {few(names)} {'is' if len(names) == 1 else 'are'} kept (alert below {limit_gb} GB)."})
        elif key in told and free < limit_gb * 1.1:
            still.append(key)
    return alerts, still


def moment(value):
    """A Prowlarr time (UTC) as seconds, or None."""
    found = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)", value) if isinstance(value, str) else None
    try:
        return datetime.datetime.fromisoformat(found[1]).replace(tzinfo=datetime.timezone.utc).timestamp() if found else None
    except ValueError:
        return None


def helper(name):
    return importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(HERE.parent / name)).load_module()


def failing_indexers(hours, told, now):
    """Enabled indexers Prowlarr has held back for failing, on and off, for this many hours."""
    prowlarr = helper("prowlarr-cockpit-reader")
    try:
        connection = prowlarr.load_connection(Path.home() / ".config/cockpit-prowlarr/connection.json")
        if not connection:
            return [], []
        names = {row["id"]: str(row.get("name") or f"#{row['id']}")[:80] for row in prowlarr.api_request(*connection, "indexer")
                 if isinstance(row, dict) and type(row.get("id")) is int and row.get("enable") is True}
        states = prowlarr.api_request(*connection, "indexerstatus")
    except (prowlarr.ApiError, TypeError):
        return [], told  # Prowlarr is off or restarting: nothing is known, so nothing changes
    alerts, still = [], []
    for row in states if isinstance(states, list) else []:
        number = row.get("indexerId") if isinstance(row, dict) else None
        since, until = (moment(row.get(field)) for field in ("initialFailure", "disabledTill")) if number in names else (None, None)
        if since is None or until is None or until <= now or now - since < hours * 3600:
            continue
        still.append(number)
        if number not in told:
            alerts.append({"keys": [number], "title": f"Indexer failing: {names[number]}", "message":
                           f"Prowlarr has not been able to use {names[number]} for {int((now - since) // 3600)} hours and is skipping it in searches."})
    return alerts, still


def arrived(told, first):
    """Episodes TV Shows asked for whose download has finished. The first time, those already there aren't news."""
    import tvshows
    made = tvshows.requests_made()
    if not made:
        return [], []
    shows = {show["id"]: show["name"] for show in tvshows.watchlist()}
    torrents = tvshows.Services().torrents()
    new, still, fresh = {}, [], []
    for key, entry in made.items():
        mark = f"{key}:{entry.get('hash')}"
        row = torrents.get(entry.get("hash") or "")
        if mark in told or (row and float(row.get("progress") or 0) >= 1):
            still.append(mark)
            if mark not in told and not first:
                show, _, code = key.partition(":")
                new.setdefault(shows.get(show, "A show no longer watched"), []).append(code)
                fresh.append(mark)
    if not new:
        return [], still
    total = sum(map(len, new.values()))
    lines = [f"{name}: {few(sorted(codes), 12)}" for name, codes in sorted(new.items())]
    title = f"New: {next(iter(new))} {next(iter(new.values()))[0]}" if total == 1 else f"{total} new downloads for {few(sorted(new), 3)}"
    return [{"keys": fresh, "title": title, "message": "Downloaded:\n" + "\n".join(lines[:20])}], still


def damaged(told):
    """Problems File Health has found since the last alert."""
    file = STATE.parent / "cockpit-media-health/health.sqlite3"
    if not file.is_file():
        return [], []
    with contextlib.closing(sqlite3.connect(f"file:{file}?mode=ro", uri=True, timeout=10)) as db:
        rows = db.execute("SELECT path, fingerprint, detail FROM files WHERE status = 'damaged' AND ignored = 0 ORDER BY path").fetchall()
    marks = {f"{path}|{mark}": (path, detail) for path, mark, detail in rows if mark}
    fresh = [key for key in marks if key not in told]
    new = [marks[key] for key in fresh]
    if not new:
        return [], sorted(marks)
    message = "\n".join(f"{Path(path).name}: {detail}" for path, detail in new[:8]) + (f"\nand {len(new) - 8} more" if len(new) > 8 else "")
    return [{"keys": fresh, "title": f"{len(new)} damaged {'file' if len(new) == 1 else 'files'} found", "message": message + "\nSee File Health in Media Manager."}], sorted(marks)


def collect(now=None):
    """What to send now, and what will be remembered once it has been sent."""
    now = now or time.time()
    chosen, told = settings(), read("told", {})
    first = now - told.get("at", 0) > GAP
    checks = {"space": lambda known: low_space(chosen["freeGB"], known),
              "indexers": lambda known: failing_indexers(chosen["failingHours"], known, now),
              "episodes": lambda known: arrived(known, first or "episodes" not in told), "damaged": damaged}
    alerts, memory = [], {"at": int(now)}
    for name, work in checks.items():
        if not chosen[name]:
            continue
        known = told.get(name) if isinstance(told.get(name), list) else []
        try:
            found, memory[name] = work(known)
            alerts += [{**alert, "kind": name} for alert in found]
        except Exception as error:  # one check failing (a service's own error type) must not stop the others
            print(f"{name}: {error}", file=sys.stderr)
            memory[name] = known
    write("sending", {"memory": memory, "alerts": [{"kind": alert["kind"], "keys": alert["keys"]} for alert in alerts]})
    return alerts


def delivered(count=None):
    """Remember what the first `count` alerts told (all of them by default). The rest are found again next time."""
    sending = read("sending", {})
    memory = sending.get("memory")
    if not isinstance(memory, dict):
        return
    for alert in sending.get("alerts", [])[count:] if count is not None else []:
        memory[alert["kind"]] = [key for key in memory.get(alert["kind"], []) if key not in alert["keys"]]
    write("told", memory)
    (STATE / "sending.json").unlink(missing_ok=True)


# ---------- sending (run as root) ----------

def as_user(user, *action):
    """Run this file as the user, with that user's groups and home and none of root's environment."""
    account = pwd.getpwnam(user)
    if account.pw_uid == 0:
        raise ValueError("Choose the Cockpit account, not root.")
    switch = {"user": account.pw_uid, "group": account.pw_gid, "extra_groups": os.getgrouplist(user, account.pw_gid)} if os.geteuid() == 0 else {}
    env = {"HOME": account.pw_dir if switch else os.environ["HOME"], "USER": user, "LOGNAME": user, "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8"}
    return subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), *action], cwd="/", env=env, capture_output=True, text=True,
                          timeout=300, **switch)


def plain(text, limit):
    """One alert's text as it may be passed on: no control characters except new lines, and a bounded length."""
    return re.sub(r"[^\S\n]+", " ", re.sub(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]", " ", str(text))).strip()[:limit]


def send(user):
    def notify(*args):
        done = subprocess.run([NOTIFY, *args], capture_output=True, text=True, timeout=60)
        if done.returncode:
            raise ValueError(done.stderr.strip()[-300:] or "cockpit-notify failed")
        return json.loads(done.stdout)
    if not os.access(NOTIFY, os.X_OK):
        return "Updates isn't installed, so there is nothing to send alerts with."
    status = notify("status")
    if not status.get("enabled") or not status.get("events", {}).get("media"):
        return "Notifications are off for Media Manager."
    done = as_user(user, "collect")
    if done.returncode:
        raise ValueError(done.stderr.strip()[-300:] or "The checks did not finish.")
    alerts = json.loads(done.stdout)
    host = os.uname().nodename
    sent = 0
    try:
        for alert in alerts[:MAX_ALERTS]:  # any more wait for the next run, in 15 minutes
            title = plain(alert["title"], 150).replace("\n", " ")
            # A title never starts with a dash, which cockpit-notify could take for an option.
            notify("send", "media", f"{title.lstrip('- ') or 'Media Manager'} on {host}", plain(alert["message"], 3000))
            sent += 1
    finally:
        as_user(user, "delivered", str(sent))  # only what was sent is remembered, so nothing is lost or told twice
    return f"{sent} sent." + (f" {len(alerts) - sent} more next time." if len(alerts) > sent else "")


def handle(request):
    if request.get("action") == "save":
        write("settings", check_settings(request))
    elif request.get("action") != "settings":
        raise ValueError("Invalid alerts request.")
    return {"settings": settings(), "limits": LIMITS}


def main(args):
    if args == ["collect"]:
        print(json.dumps(collect()))
    elif len(args) == 2 and args[0] == "delivered" and args[1].isdigit():
        delivered(int(args[1]))
    elif len(args) == 2 and args[0] == "send" and re.fullmatch(r"[a-z0-9_-]{1,32}", args[1]):
        try:
            print(send(args[1]))
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
            # Not sent, so not remembered: the next run, in 15 minutes, tries again.
            print(f"Alerts could not be sent: {error}", file=sys.stderr)
    elif not args:
        try:
            print(json.dumps({"result": handle(json.loads(sys.stdin.buffer.readline(65536)))}))
        except (OSError, ValueError) as error:
            print(json.dumps({"error": str(error)}))
    else:
        sys.exit("Usage: alerts.py send USER | collect | delivered COUNT, or one JSON request on standard input")


if __name__ == "__main__":
    main(sys.argv[1:])
