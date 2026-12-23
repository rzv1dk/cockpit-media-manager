#!/usr/bin/python3
"""Alerts: what is told and when (space, indexers, new episodes, damaged files), each only once, and the sending half with
a stand-in for cockpit-notify. No real service, notification or network is used."""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"  # the helpers it starts leave nothing in the release folder either
root = Path(__file__).resolve().parents[1]
script = root / "payload/libexec/cockpit-disk-usage-queue/alerts.py"
folder = tempfile.TemporaryDirectory()
base = Path(folder.name)
os.environ["HOME"] = str(base / "home")
os.environ.pop("XDG_STATE_HOME", None)
(base / "home").mkdir()
sys.path.insert(0, str(script.parent))
import alerts  # noqa: E402
import health  # noqa: E402
import site_config  # noqa: E402
import tvshows  # noqa: E402

# Settings.
assert alerts.settings() == alerts.DEFAULTS and alerts.handle({"action": "settings"})["settings"] == alerts.DEFAULTS
for bad in ({"freeGB": 0}, {"freeGB": "50"}, {"failingHours": 200}, {"space": None}):
    try:
        alerts.handle({"action": "save", **alerts.DEFAULTS, **bad})
        raise AssertionError(bad)
    except ValueError:
        pass
assert alerts.handle({"action": "save", **alerts.DEFAULTS, "freeGB": 100})["settings"]["freeGB"] == 100

# Space: once per disk, and again only after it has clearly recovered.
for name in ("movies", "tv", "downloads"):
    (base / name).mkdir()
    (base / name / "x").write_text("x")
site_config._apply(site_config.parse({"libraries": [{"name": "Movies", "type": "movies", "path": str(base / "movies")},
                                                    {"name": "TV", "type": "tvshows", "path": str(base / "tv")}],
                                      "downloads": [str(base / "downloads")]}))
free = [40]
alerts.os.statvfs = lambda path: SimpleNamespace(f_bavail=free[0] * alerts.GB // 4096, f_frsize=4096)
found, told = alerts.low_space(50, [])
assert len(found) == 1 and "Downloads, Movies, TV" in found[0]["title"] and "40.0 GB is free" in found[0]["message"], found
assert alerts.low_space(50, told) == ([], told)
free[0] = 52
assert alerts.low_space(50, told) == ([], told), "hovering around the limit isn't told again and again"
free[0] = 60
assert alerts.low_space(50, told) == ([], [])
free[0] = 5000

# Indexers: held back now, and failing for long enough; not disabled ones, nor when Prowlarr can't be asked.
now = time.time()
stamp = lambda hours: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + hours * 3600))  # noqa: E731
answers = {"indexer": [{"id": n, "name": f"Indexer {n}", "enable": n != 4} for n in (1, 2, 3, 4)],
           "indexerstatus": [{"indexerId": 1, "initialFailure": stamp(-9), "disabledTill": stamp(2)},
                             {"indexerId": 2, "initialFailure": stamp(-1), "disabledTill": stamp(2)},
                             {"indexerId": 3, "initialFailure": stamp(-90), "disabledTill": stamp(-1)},
                             {"indexerId": 4, "initialFailure": stamp(-90), "disabledTill": stamp(2)}, "odd"]}


class ApiError(Exception):
    pass


prowlarr = SimpleNamespace(ApiError=ApiError, load_connection=lambda path: ("https://x", "k"), api_request=lambda server, key, name: answers[name])
alerts.helper = lambda name: prowlarr
found, told = alerts.failing_indexers(6, [], now)
assert [a["title"] for a in found] == ["Indexer failing: Indexer 1"] and "for 9 hours" in found[0]["message"] and told == [1], found
assert alerts.failing_indexers(6, told, now) == ([], [1])


def down(*args):
    raise ApiError("off")


prowlarr.api_request = down
assert alerts.failing_indexers(6, [1], now) == ([], [1]), "an unreachable Prowlarr forgets nothing"
prowlarr.load_connection = lambda path: None
assert alerts.failing_indexers(6, [], now) == ([], [])

# Episodes: those already there the first time aren't news; later ones are, together, once.
shows, made, torrents = [{"id": "s1", "name": "Severance"}, {"id": "s2", "name": "Andor"}], {}, {}
tvshows.watchlist, tvshows.requests_made = lambda: shows, lambda: made
tvshows.Services = lambda: SimpleNamespace(torrents=lambda: torrents)
made["s1:S01E01"], torrents["a"] = {"hash": "a"}, {"progress": 1}
found, told = alerts.arrived([], True)
assert found == [] and told == ["s1:S01E01:a"]
made["s1:S01E02"], torrents["b"] = {"hash": "b"}, {"progress": 0.5}
assert alerts.arrived(told, False) == ([], told), "still downloading"
torrents["b"]["progress"] = 1
found, more = alerts.arrived(told, False)
assert found == [{"keys": ["s1:S01E02:b"], "title": "New: Severance S01E02", "message": "Downloaded:\nSeverance: S01E02"}], found
made["s2:S01"], torrents["c"] = {"hash": "c"}, {"progress": 1}
found, _ = alerts.arrived(told, False)
assert found[0]["title"] == "2 new downloads for Andor, Severance" and "Andor: S01\nSeverance: S01E02" in found[0]["message"], found
torrents.clear()
assert alerts.arrived(more, False) == ([], sorted(more)), "a torrent removed later is still remembered"

# Damaged files.
assert alerts.damaged([]) == ([], [])
with health.connect() as db:
    for name, status, ignored in (("A", "damaged", 0), ("B", "errors", 0), ("C", "damaged", 1), ("D", "ok", 0)):
        db.execute("INSERT INTO files (path, fingerprint, depth, status, detail, checked, ignored) VALUES (?, '1:1', 'quick', ?, 'The end of the file is missing.', 1, ?)", (f"/m/{name}.mkv", status, ignored))
found, told = alerts.damaged([])
assert found[0]["title"] == "1 damaged file found" and "A.mkv: The end" in found[0]["message"] and alerts.damaged(told) == ([], told)

# Collecting remembers only what was delivered, and one check failing doesn't stop the rest.
made["s1:S01E03"] = {"hash": "d"}
torrents["d"] = {"progress": 1}
tell = [a["title"] for a in alerts.collect()]
assert tell == ["1 damaged file found"], "the first run takes finished episodes as known"
assert [a["title"] for a in alerts.collect()] == tell, "not delivered, so told again"
alerts.delivered()
assert alerts.collect() == []
torrents["e"], made["s2:S02E01"] = {"progress": 1}, {"hash": "e"}
real, alerts.low_space = alerts.low_space, lambda *args: 1 / 0
assert [a["title"] for a in alerts.collect()] == ["New: Andor S02E01"]
alerts.low_space = real
alerts.handle({"action": "save", **alerts.DEFAULTS, "episodes": False})
assert alerts.collect() == []
alerts.delivered()
alerts.handle({"action": "save", **alerts.DEFAULTS})
assert alerts.collect() == [], "turned back on: what arrived meanwhile isn't news"
later = time.time() + 3 * 86400
torrents["f"], made["s2:S02E02"] = {"progress": 1}, {"hash": "f"}
assert alerts.collect(now=later) == [], "nor after days without checks"

# More than fit in one run, or a delivery that stops part way: only what was sent is remembered.
alerts.handle({"action": "save", **alerts.DEFAULTS, "space": False, "episodes": False, "damaged": False})
answers["indexer"] = [{"id": n, "name": f"Indexer {n}", "enable": True} for n in range(1, 11)]
answers["indexerstatus"] = [{"indexerId": n, "initialFailure": stamp(-9), "disabledTill": stamp(2)} for n in range(1, 11)]
prowlarr.load_connection, prowlarr.api_request = lambda path: ("https://x", "k"), lambda server, key, name: answers[name]
assert len(alerts.collect()) == 10
alerts.delivered(8)
assert [a["title"] for a in alerts.collect()] == ["Indexer failing: Indexer 9", "Indexer failing: Indexer 10"]
alerts.delivered(0)
assert len(alerts.collect()) == 2, "none sent, so both are still to tell"
alerts.delivered(2)
assert alerts.collect() == []
alerts.delivered()
alerts.handle({"action": "save", **alerts.DEFAULTS})

# Sending, as root does it: only when notifications are on, cleaned up, and remembered only when delivered.
sent = base / "sent"
notify = base / "cockpit-notify"
notify.write_text(f"""#!{sys.executable}
import json, pathlib, sys
state = json.loads(pathlib.Path({str(base / 'notify.json')!r}).read_text())
if sys.argv[1] == "status":
    print(json.dumps(state))
elif state.get("broken"):
    sys.exit("Couldn't reach the notification service")
else:
    with open({str(sent)!r}, "a") as log:
        log.write(json.dumps(sys.argv[1:]) + "\\n")
    print('{{"sent": true}}')
""")
notify.chmod(0o755)
alerts.NOTIFY = str(notify)
steps = []


def as_user(user, *action):
    steps.append(" ".join(action))
    out = [{"title": "--token\x1b[31m odd\nname", "message": "line 1\n\x00line 2"}] + [{"title": f"n{n}", "message": "m"} for n in range(20)]
    return SimpleNamespace(returncode=0, stdout=json.dumps(out), stderr="")


real_as_user, alerts.as_user = alerts.as_user, as_user
state = base / "notify.json"
state.write_text(json.dumps({"enabled": False, "events": {"media": True}}))
assert "off" in alerts.send("pat") and steps == []
state.write_text(json.dumps({"enabled": True, "events": {"media": False}}))
assert "off" in alerts.send("pat") and steps == []
state.write_text(json.dumps({"enabled": True, "events": {"media": True}, "broken": True}))
try:
    alerts.send("pat")
    raise AssertionError("a failed delivery passed")
except ValueError:
    assert steps == ["collect", "delivered 0"], "nothing was sent, so nothing is remembered as told"
state.write_text(json.dumps({"enabled": True, "events": {"media": True}}))
steps.clear()
assert alerts.send("pat") == f"{alerts.MAX_ALERTS} sent. 13 more next time." and steps == ["collect", f"delivered {alerts.MAX_ALERTS}"]
lines = [json.loads(line) for line in sent.read_text().splitlines()]
assert len(lines) == alerts.MAX_ALERTS and lines[0][:2] == ["send", "media"] and lines[0][2].startswith("token [31m odd name on "), lines[0]
assert lines[0][3] == "line 1\n line 2"
alerts.NOTIFY = str(base / "missing")
assert "isn't installed" in alerts.send("pat")
# The user's half runs as that user: never root, with nothing of the caller's environment.
import pwd  # noqa: E402
account = pwd.getpwuid(os.getuid())
if account.pw_uid:
    os.environ["SECRET_OF_ROOT"] = "x"
    done = real_as_user(account.pw_name, "collect")
    assert done.returncode == 0 and isinstance(json.loads(done.stdout), list), done.stderr
try:
    real_as_user("root", "collect")
    raise AssertionError("ran the user's half as root")
except ValueError:
    pass
done = subprocess.run([sys.executable, "-I", str(script), "send", "../x"], capture_output=True, text=True)
assert done.returncode and "Usage" in done.stderr
reply = subprocess.run([sys.executable, str(script)], input='{"action": "nope"}\n', capture_output=True, text=True)
assert "error" in json.loads(reply.stdout)
folder.cleanup()
print("Alerts: settings, space, indexers, new episodes, damaged files, told once, and sending through cockpit-notify tests passed.")
