#!/usr/bin/python3
"""Work cut short by an update or a restart: Encode's worker, asked to stop, ends the encode and leaves no half-made
file; started again, it runs the encode from the beginning, twice at most. An Audio Languages batch carries on with
the videos it hadn't done. Uses a stand-in for the encode itself and for the audio change: no real media."""
import importlib.util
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
helpers = root / "payload/libexec/cockpit-disk-usage-queue"
sys.path.insert(0, str(helpers))
folder = tempfile.TemporaryDirectory()
os.environ["HOME"] = folder.name
import queue as encode  # noqa: E402  (Encode's queue.py, first on the path)

work = Path(folder.name) / "work"
work.mkdir()
source, count = work / "film.mkv", work / "count"
source.write_bytes(b"x")
script = work / "fake.py"
script.write_text(f"""
import pathlib, sys, time
sys.path.insert(0, {str(helpers)!r})
import queue as q
q.checked_source = lambda path, mark: pathlib.Path(path)
q.replacement_allowed = lambda path: True
if sys.argv[1:2] == ["job"]:
    db = q.connect()
    pathlib.Path(sys.argv[3], "partial.mkv").write_bytes(b"half an encode")
    for n in range(40):
        pathlib.Path({str(count)!r}).write_text(str(n))
        time.sleep(0.1)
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
        return tuple(db.execute("SELECT status, message FROM jobs WHERE id = ?", (number,)).fetchone())


def until(check, what, limit=25):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if check():
            return
        time.sleep(0.1)
    raise AssertionError(f"timed out: {what}")


def start():
    count.unlink(missing_ok=True)
    return subprocess.Popen([sys.executable, "-B", str(script)], start_new_session=True)


def staging():
    return list(work.glob(".cockpit-encode-*"))


def interrupt(worker, number):
    """Ask the worker to stop, as an update does, once its encode is under way."""
    until(lambda: job(number)[0] == "running" and count.exists() and staging(), "the encode is running")
    assert (staging()[0] / "partial.mkv").exists()
    worker.send_signal(signal.SIGTERM)
    assert worker.wait(timeout=20) == 0
    stopped = count.read_text()
    time.sleep(0.5)
    assert count.read_text() == stopped, "the encode itself ended too"
    assert staging() == [], "no half-made file is left in the library folder"
    assert job(number)[0] == "running", "it is picked up by the next worker"


first = add()
worker = start()
try:
    interrupt(worker, first)
    worker = start()
    until(lambda: job(first)[1] == "Started again after an interruption." or job(first)[0] == "running", "it is queued again")
    until(lambda: job(first)[0] == "done", "and runs to the end")
    # Interrupted every time, it is given up after two new starts, so a job that brings the worker down can't loop.
    second = add()
    for attempt in range(3):
        interrupt(worker, second)
        worker = start()
        if attempt < 2:
            until(lambda: job(second)[0] == "running" and count.exists(), f"new start {attempt + 1}")
    until(lambda: job(second)[0] == "failed", "given up")
    assert "Interrupted 3 times" in job(second)[1], job(second)
    third = add()
    until(lambda: job(third)[0] == "done", "the queue goes on with the next encode")
finally:
    worker.kill()
    worker.wait()

# Audio Languages: a batch found running when the worker starts carries on with what isn't done, twice at most.
spec = importlib.util.spec_from_file_location("audio_languages", helpers / "audio-languages.py")
audio = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audio)
audio.STATE = Path(folder.name) / "audio"
audio.STATE.mkdir()
changed = []
audio.replace = lambda item, keep, codes: changed.append(item["id"]) or {"backup": "x", "tracks": 1}
audio.languages = lambda: {}
audio.journal = lambda record: None
items = [{"id": name, "path": f"/films/{name}.mkv"} for name in "abc"]


def batch(**more):
    audio.write_json(audio.STATE / "job.json", {"id": "j1", "revision": "r", "status": "running", "current": "/films/b.mkv", "items": items,
                                                "keep": [], "outcomes": [{"id": "a", "path": "/films/a.mkv", "tracks": 1}], **more})


batch()
threading.Thread(target=audio.worker, daemon=True).start()
until(lambda: audio.read_json(audio.STATE / "job.json")["status"] == "finished", "the batch carries on")
done = audio.read_json(audio.STATE / "job.json")
assert changed == ["b", "c"] and [o["id"] for o in done["outcomes"]] == ["a", "b", "c"] and done["resumed"] == 1, (changed, done)
batch(resumed=2)
until(lambda: audio.read_json(audio.STATE / "job.json")["status"] == "interrupted", "a batch interrupted again and again is left")
assert changed == ["b", "c"]
print("Restarts: the worker stops cleanly, an interrupted encode starts again (twice at most), and an audio batch carries on tests passed.")
