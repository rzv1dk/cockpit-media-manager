#!/usr/bin/python3
"""File Health's own schedule: which settings are accepted, when its days and hours allow a run (hours past midnight
belong to the day they start on), that a run outside them checks nothing and says why, that Check now runs anyway,
that a run stops when its hours end, and how long each hour it works. Uses small generated videos (needs FFmpeg)."""
import datetime
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
root = Path(__file__).resolve().parents[1]

with tempfile.TemporaryDirectory() as folder:
    base = Path(folder)
    home, movies = base / "home", base / "movies"
    home.mkdir()
    os.environ["HOME"] = str(home)
    os.environ.pop("XDG_STATE_HOME", None)
    sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))
    import health  # noqa: E402
    import site_config  # noqa: E402

    for number in range(3):
        path = movies / f"Film {number} (2020)/Film {number} (2020).mkv"
        path.parent.mkdir(parents=True)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10", "-t", "3", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-preset", "ultrafast", str(path)], check=True)
    site_config._apply(site_config.parse({"libraries": [{"name": "Movies", "type": "movies", "path": str(movies)}]}))
    call = health.handle
    base_settings = {"action": "save", "on": True, "depth": "quick", "again": 180}

    # What is accepted. A page from before the schedule existed sends none of it and gets any time, every day, 45 minutes.
    first = call(base_settings)
    assert first["settings"] == {**health.DEFAULTS, "on": True} and first["schedule"] == "" and len(first["clock"]) == 5, first
    assert (first["settings"]["when"], first["settings"]["days"], first["settings"]["minutes"]) == ("always", [0, 1, 2, 3, 4, 5, 6], 45)
    for wrong, words in (({"when": "sometimes"}, "when the check may run"), ({"minutes": 60}, "how long"), ({"minutes": "45"}, "how long"),
                         ({"days": []}, "at least one day"), ({"days": [7]}, "at least one day"), ({"days": [1, 1]}, "at least one day"),
                         ({"days": "1"}, "at least one day"), ({"days": [True]}, "at least one day"),
                         ({"start": "25:00"}, "hours and minutes"), ({"end": "5"}, "hours and minutes"), ({"start": 100}, "hours and minutes"),
                         ({"when": "hours", "start": "02:00", "end": "02:59"}, "at least an hour"),
                         ({"when": "hours", "start": "02:00", "end": "02:00"}, "at least an hour"),
                         ({"when": "hours", "start": "23:30", "end": "00:15"}, "at least an hour")):
        try:
            call({**base_settings, **wrong})
            raise AssertionError(wrong)
        except ValueError as error:
            assert words in str(error), (wrong, str(error))
    assert call({"action": "status"})["settings"] == first["settings"], "a refused change saves nothing"
    assert call({**base_settings, "when": "always", "start": "02:00", "end": "02:10"})["settings"]["end"] == "02:10", "unused times aren't judged"
    assert call({**base_settings, "when": "hours", "start": "23:30", "end": "00:30", "days": [6, 0]})["settings"]["days"] == [0, 6]

    # When its days and hours allow a run. 2026-12-21 is a Monday.
    at = lambda day, clock: datetime.datetime.fromisoformat(f"2026-12-{day:02d}T{clock}:00")  # noqa: E731
    def waits(settings, day, clock):
        health.now = lambda: at(day, clock)
        return health.off_schedule({**health.DEFAULTS, **settings})
    assert waits({}, 21, "03:00") == "" and health.schedule(health.DEFAULTS) == ""
    night = {"when": "hours", "start": "01:00", "end": "06:00"}
    assert waits(night, 21, "01:00") == "" and waits(night, 21, "05:59") == ""
    assert waits(night, 21, "06:00") == "Waiting for its hours, from 01:00 to 06:00." and waits(night, 21, "00:59")
    weekend = {"days": [5, 6]}
    assert waits(weekend, 26, "12:00") == "" and waits(weekend, 27, "23:59") == ""
    assert waits(weekend, 25, "23:59") == "Waiting for its days: it runs on Saturday, Sunday." and waits(weekend, 28, "00:00")
    # Past midnight: Friday night's hours reach into Saturday morning, and Sunday night's don't count as a weekday's.
    late = {"when": "hours", "start": "23:00", "end": "05:00", "days": [0, 1, 2, 3, 4]}
    assert health.schedule({**health.DEFAULTS, **late}) == "from 23:00 to 05:00, starting on Monday to Friday"
    assert waits(late, 25, "23:30") == "" and waits(late, 26, "04:59") == "", "Friday night into Saturday"
    assert waits(late, 26, "05:00").startswith("Waiting for its hours") and waits(late, 26, "23:30").startswith("Waiting for its days")
    assert waits(late, 27, "23:30").startswith("Waiting for its days") and waits(late, 28, "02:00").startswith("Waiting for its days"), "Sunday night"
    assert waits(late, 28, "23:00") == "" and waits(late, 28, "12:00").startswith("Waiting for its hours")
    assert health.schedule({**health.DEFAULTS, "days": [0, 2]}) == "on Monday, Wednesday"
    assert health.schedule({**health.DEFAULTS, **night, "days": [5, 6]}) == "from 01:00 to 06:00 on Saturday, Sunday"

    # A run outside its hours checks nothing and says why; Check now runs anyway; inside them it works.
    decoded = []
    examine = health.examine
    health.examine = lambda path, *rest: decoded.append(path.name) or examine(path, *rest)
    call({**base_settings, **night, "days": [0, 1, 2, 3, 4]})
    health.now = lambda: at(21, "12:00")
    health.scheduled()
    state = call({"action": "status"})
    assert decoded == [] and state["counts"]["checked"] == 0, (decoded, state["counts"])
    assert state["progress"]["note"] == "Waiting for its hours, from 01:00 to 06:00 on Monday to Friday." and state["clock"] == "12:00", state["progress"]
    assert state["schedule"] == "from 01:00 to 06:00 on Monday to Friday"
    health.now = lambda: at(26, "03:00")  # the right hours on a Saturday
    health.scheduled()
    assert decoded == [] and call({"action": "status"})["progress"]["note"].startswith("Waiting for its days")
    call({"action": "check-now"})
    health.scheduled()
    assert len(decoded) == 3 and call({"action": "status"})["counts"]["checked"] == 3, "Check now runs whatever the schedule says"
    health.scheduled()
    assert len(decoded) == 3, "and only that once"
    # The hours end during a run: it stops after the file in hand.
    with health.connect() as db, db:
        db.execute("UPDATE files SET fingerprint = ''")
    decoded.clear()
    health.now = lambda: at(22, "05:30") if not decoded else at(22, "06:00")
    health.scheduled()
    state = call({"action": "status"})
    assert len(decoded) == 1 and state["progress"]["note"].startswith("Waiting for its hours") and state["progress"]["left"] == 2, (decoded, state["progress"])
    health.now = lambda: at(23, "02:00")
    health.scheduled()
    assert len(decoded) == 3 and call({"action": "status"})["progress"]["note"] == "Up to date."
    # How long each hour: the run's time comes from the setting.
    took = []
    scan = health.scan
    health.scan = lambda db, current, seconds=None, asked=False: took.append((current["minutes"], seconds, asked)) or scan(db, current, seconds, asked)
    call({**base_settings, "minutes": 15})
    health.scheduled()
    assert took == [(15, None, False)], took
    with health.connect() as db, db:
        db.execute("UPDATE files SET fingerprint = ''")
    decoded.clear()
    with health.connect() as db:
        assert scan(db, {**health.DEFAULTS, "on": True, "minutes": 15}, seconds=0) == 0 and decoded == [], "time up: nothing more is started"
print("File Health schedule: settings, days and hours (past midnight too), waiting, Check now, stopping when the hours end, "
      "and minutes of each hour tests passed.")
