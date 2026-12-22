#!/usr/bin/python3
"""Quiet hours: the clock rule (also across midnight), someone watching in Emby (a local stand-in), and Encode's worker
waiting, pausing a running job without losing it, carrying on, and cancelling one while it is paused. No real encode."""
import datetime
import http.server
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"  # the helpers it starts leave nothing in the release folder either
root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))
folder = tempfile.TemporaryDirectory()
os.environ["HOME"] = folder.name
import quiet_hours as quiet  # noqa: E402
import queue as encode  # noqa: E402  (Encode's queue.py, first on the path)

at = lambda text: datetime.datetime.strptime(text, "%H:%M")  # noqa: E731
night = {**quiet.DEFAULTS, "hours": True, "start": "23:00", "end": "07:00"}
day = {**night, "start": "09:30", "end": "17:00"}
for settings, inside, outside in ((night, ("23:00", "00:00", "06:59"), ("07:00", "12:00", "22:59")),
                                  (day, ("09:30", "16:59"), ("09:29", "17:00", "00:00"))):
    assert all(quiet.in_hours(settings, at(t)) for t in inside) and not any(quiet.in_hours(settings, at(t)) for t in outside)
for bad in ({"start": "24:00"}, {"start": "7:00"}, {"hours": "yes"}, {"hours": True, "start": "07:00", "end": "07:00"}, {"emby": 1}):
    try:
        quiet.save({**quiet.DEFAULTS, **bad})
        raise AssertionError(bad)
    except ValueError:
        pass
try:
    quiet.save({**quiet.DEFAULTS, "emby": True})
    raise AssertionError("the Emby rule needs a connection")
except ValueError as error:
    assert "Emby connection" in str(error)
assert quiet.read() == quiet.DEFAULTS and quiet.Watch().hold() == "", "nothing waits until it's asked to"


def hours(allowed, **more):
    """Settings whose hours do, or don't, include now."""
    now = datetime.datetime.now()
    start, end = (now - datetime.timedelta(hours=1), now + datetime.timedelta(hours=1)) if allowed else \
        (now + datetime.timedelta(hours=1), now + datetime.timedelta(hours=2))
    return {**quiet.DEFAULTS, "hours": True, "start": start.strftime("%H:%M"), "end": end.strftime("%H:%M"), **more}


quiet.save(hours(True))
assert quiet.Watch().hold() == "" == quiet.Watch().hold(running=True)
quiet.save(hours(False))
assert quiet.Watch().hold().startswith("Waiting for quiet hours, from ") and quiet.Watch().hold(running=True)
quiet.save(hours(False, finish=True))
assert quiet.Watch().hold() and quiet.Watch().hold(running=True) == "", "the running one may finish"

# Emby: only a video that is playing counts; an Emby that is off holds nothing; it's asked at most once a minute.
playing, asked = [], []


class Emby(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        asked.append(self.path)
        body = json.dumps(playing).encode()
        self.send_response(200 if self.headers.get("X-Emby-Token") == "k" * 32 else 401)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


emby = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Emby)
threading.Thread(target=emby.serve_forever, daemon=True).start()
rename = quiet.rename_module()
rename.SETTINGS.parent.mkdir(parents=True, exist_ok=True)
rename.SETTINGS.write_text(json.dumps({"embyUrl": f"http://127.0.0.1:{emby.server_port}", "embyKey": "k" * 32}))
quiet.save({**quiet.DEFAULTS, "emby": True})
for sessions, watching in (([], False), ([{"Client": "x"}], False), ([{"NowPlayingItem": {"MediaType": "Audio"}}], False),
                           ([{"NowPlayingItem": {"MediaType": "Video"}, "PlayState": {"IsPaused": True}}], False),
                           ([{"Client": "x"}, {"NowPlayingItem": {"MediaType": "Video"}, "PlayState": {"IsPaused": False}}], True)):
    playing[:] = sessions
    assert bool(quiet.Watch().hold()) is watching, sessions
asked.clear()
watch = quiet.Watch()
assert all("watching in Emby" in watch.hold(running=True) for _ in range(3)) and len(asked) == 1, asked
emby.shutdown()
emby.server_close()
assert quiet.Watch().hold() == "", "Emby being off holds nothing"

# The worker, with a stand-in for the encode itself: it counts, so a pause shows as a count that stands still.
work = Path(folder.name) / "work"
work.mkdir()
source, count = work / "film.mkv", work / "count"
source.write_bytes(b"x")
script = work / "fake.py"
script.write_text(f"""
import pathlib, sys, time
sys.path.insert(0, {str(root / 'payload/libexec/cockpit-disk-usage-queue')!r})
import queue as q
q.checked_source = lambda path, mark: pathlib.Path(path)
q.replacement_allowed = lambda path: True
q.Pause.look.__globals__['time'] = time
if sys.argv[1:2] == ["job"]:
    db = q.connect()
    import subprocess
    subprocess.run([sys.executable, "-c", '''
import pathlib, time
for n in range(120):
    pathlib.Path({str(count)!r}).write_text(str(n))
    time.sleep(0.1)
'''])
    with db:
        db.execute("UPDATE jobs SET status = 'done', message = 'finished' WHERE id = ? AND status = 'running'", (int(sys.argv[2]),))
else:
    q.__file__ = __file__
    q.run_worker(q.connect())
""")


def add():
    with encode.connect() as db:
        return db.execute("INSERT INTO jobs (path, fingerprint, bitrate, preset, replace_source) VALUES (?, 'x', 1000, 'fast', 1)",
                          (str(source),)).lastrowid


def job(number):
    with encode.connect() as db:
        return db.execute("SELECT status FROM jobs WHERE id = ?", (number,)).fetchone()[0], encode.current_hold(db)


def until(check, what, limit=25):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if check():
            return
        time.sleep(0.1)
    raise AssertionError(f"timed out: {what}")


quiet.save(hours(False))
first = add()
worker = subprocess.Popen([sys.executable, "-B", str(script)], start_new_session=True)
try:
    until(lambda: "quiet hours" in job(first)[1], "the queue waits for the hours")
    assert job(first)[0] == "queued" and not count.exists()
    quiet.save(hours(True))
    until(lambda: count.exists() and count.read_text(), "it starts once the hours begin")
    until(lambda: job(first)[1] == "", "the reason goes")
    quiet.save(hours(False))
    until(lambda: job(first)[1], "it is paused when they end")
    time.sleep(0.5)
    still = count.read_text()
    time.sleep(1)
    assert count.read_text() == still and job(first)[0] == "running", "a paused encode, FFmpeg included, stands still"
    quiet.save(hours(True))
    until(lambda: count.read_text() not in ("", still), "it carries on")
    assert int(count.read_text() or 0) >= int(still), "from where it stopped"
    until(lambda: job(first)[0] == "done", "and finishes")
    # Cancelling one that is paused ends it promptly.
    second = add()
    until(lambda: job(second)[0] == "running" and count.read_text() == "3", "the next one starts")
    quiet.save(hours(False))
    until(lambda: job(second)[1], "it is paused")
    with encode.connect() as db:
        db.execute("UPDATE jobs SET status = 'cancelling' WHERE id = ?", (second,))
    until(lambda: job(second)[0] == "cancelled", "cancelled while paused", 8)
finally:
    os.killpg(worker.pid, signal.SIGKILL)
    worker.wait()

run = lambda *args: json.loads(subprocess.run([sys.executable, "-B", str(root / "payload/libexec/cockpit-disk-usage-queue/queue.py"),  # noqa: E731
                                               "quiet-hours", *args], capture_output=True, text=True, check=True).stdout)
reply = run(json.dumps(night))
assert reply["settings"] == night and reply["emby"] is True and run()["settings"] == night and len(reply["clock"]) == 5
folder.cleanup()
print("Quiet hours: the clock, crossing midnight, someone watching, waiting, pausing and carrying on, and cancelling while paused tests passed.")
