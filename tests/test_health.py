#!/usr/bin/python3
"""File Health against small generated videos (needs FFmpeg): sound files pass, and files that are cut off, unreadable
or damaged are told apart. Then the hourly run: new files first, quiet hours, changed, ignored and missing files, a
library that isn't mounted, and that nothing in the library is ever changed. No real media is used."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"  # the helpers it starts leave nothing in the release folder either
root = Path(__file__).resolve().parents[1]
queue = root / "payload/libexec/cockpit-disk-usage-queue"

with tempfile.TemporaryDirectory() as folder:
    base = Path(folder)
    home, movies = base / "home", base / "movies"
    home.mkdir()
    movies.mkdir()
    os.environ["HOME"] = str(home)
    os.environ.pop("XDG_STATE_HOME", None)
    sys.path.insert(0, str(queue))
    import encoder  # noqa: E402
    import health  # noqa: E402
    import quiet_hours  # noqa: E402
    import site_config  # noqa: E402

    def make(name, seconds=120, *extra):
        path = movies / name
        path.parent.mkdir(exist_ok=True)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size=160x90:rate=10:duration={seconds}",
                        "-f", "lavfi", "-i", f"sine=duration={seconds}", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", "-g", "20", "-c:a", "aac",
                        "-shortest", *extra, str(path)], check=True)
        return path

    def cut(source, name, share):
        path = movies / name
        path.parent.mkdir(exist_ok=True)
        data = source.read_bytes()
        path.write_bytes(data[:int(len(data) * share)])
        return path

    good = make("Good (2020)/Good (2020).mkv")
    good_mp4 = make("Fine (2021)/Fine (2021).mp4", 120, "-movflags", "+faststart")
    late_moov = make("Late (2021)/Late (2021).mp4")
    stream = make("Stream (2019)/Stream (2019).ts")
    short = make("Short (2018)/Short (2018).mkv", 20)
    # A subtitle or audio track that runs past the video is normal, and so is video past the audio.
    longer = movies / "Longer (2017)/Longer (2017).mkv"
    longer.parent.mkdir()
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10:duration=90", "-f", "lavfi",
                    "-i", "sine=duration=130", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", "-c:a", "aac", str(longer)], check=True)
    cut_mkv = cut(good, "Cut (2020)/Cut (2020).mkv", 0.6)
    cut_mp4 = cut(good_mp4, "CutB (2021)/CutB (2021).mp4", 0.6)
    # An MP4 whose index comes last and never arrived, as in an unfinished copy.
    no_moov = movies / "CutC (2021)/CutC (2021).mp4"
    no_moov.parent.mkdir()
    data, at, boxes = late_moov.read_bytes(), 0, b""
    while at < len(data):
        size = int.from_bytes(data[at:at + 4], "big")
        boxes += b"" if data[at + 4:at + 8] == b"moov" else data[at:at + size]
        at += size
    no_moov.write_bytes(boxes)
    text = movies / "Fake (2022)/Fake (2022).mkv"
    text.parent.mkdir()
    text.write_text("this is not a video\n" * 100)
    sound = movies / "Sound (2016)/Sound (2016).mkv"
    sound.parent.mkdir()
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=duration=70", "-c:a", "aac", str(sound)], check=True)
    scratched = movies / "Scratched (2015)/Scratched (2015).mkv"
    scratched.parent.mkdir()
    data = bytearray(good.read_bytes())
    for at in range(len(data) // 2, len(data) // 2 + 60000, 97):  # the middle, past what a quick check decodes
        data[at] ^= 0xFF
    scratched.write_bytes(data)

    tools = encoder.ffmpeg_tools()
    for path in (good, good_mp4, late_moov, stream, short, longer):
        for depth in ("quick", "full"):
            assert health.examine(path, depth, tools) == ("ok", ""), (path.name, depth, health.examine(path, depth, tools))
    for path, words in ((cut_mkv, "end of the file is missing"), (cut_mp4, "missing"), (no_moov, "cut off or incomplete"),
                        (text, "can't be opened"), (sound, "no video")):
        status, detail = health.examine(path, "quick", tools)
        assert status == "damaged" and words in detail and str(movies) not in detail and "0x" not in detail, (path.name, status, detail)
    assert "of 0:02:00" in health.examine(cut_mkv, "quick", tools)[1], "it says how far the file goes"
    status, detail = health.examine(scratched, "full", tools)
    assert status in ("errors", "damaged") and detail, (status, detail)

    def refuse():
        return False
    real = health.subprocess.Popen.communicate
    try:  # quiet hours beginning while a long check runs: it stops at once and records nothing
        health.subprocess.Popen.communicate = lambda self, timeout=None: (_ for _ in ()).throw(subprocess.TimeoutExpired("x", 1)) if timeout else real(self)
        health.examine(good, "full", tools, refuse)
        raise AssertionError("a held check goes on")
    except health.Held:
        pass
    finally:
        health.subprocess.Popen.communicate = real

    before = {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in movies.rglob("*") if p.is_file()}
    config = site_config.parse({"libraries": [{"name": "Movies", "type": "movies", "path": str(movies)}]})
    site_config._apply(config)
    call = health.handle
    first = call({"action": "status"})
    assert first["settings"] == health.DEFAULTS and first["progress"] is None and first["problems"] == [] and not first["running"]
    health.scheduled()
    assert call({"action": "status"})["counts"]["checked"] == 0, "off until it's turned on"
    for bad in ({"on": 1}, {"depth": "deep"}, {"again": 7}):
        try:
            call({"action": "save", **health.DEFAULTS, **bad})
            raise AssertionError(bad)
        except ValueError:
            pass
    call({"action": "save", "on": True, "depth": "quick", "again": 180})
    # Quiet hours come first.
    hold = quiet_hours.Watch.hold
    quiet_hours.Watch.hold = lambda self, running=False: "Waiting for quiet hours."
    health.scheduled()
    state = call({"action": "status"})
    assert state["counts"]["checked"] == 0 and state["progress"]["note"] == "Waiting for quiet hours.", state
    quiet_hours.Watch.hold = hold
    health.scheduled()
    state = call({"action": "status"})
    assert state["counts"] == {"checked": 12, "ok": 7, "ignored": 0, "problems": 5, "green": 0}, state["counts"]
    assert state["progress"]["total"] == 12 and state["progress"]["left"] == 0 and state["progress"]["note"] == "Up to date."
    assert {Path(row["path"]).name for row in state["problems"]} == {p.name for p in (cut_mkv, cut_mp4, no_moov, text, sound)}
    assert {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in movies.rglob("*") if p.is_file()} == before, "files are only read"

    # Nothing is checked twice without a reason; a changed file is, and an ignored one stays away until it changes.
    looked = []
    examine = health.examine
    health.examine = lambda path, *rest: looked.append(path.name) or examine(path, *rest)
    health.scheduled()
    assert looked == []
    assert call({"action": "ignore", "path": str(text)})["counts"] == {"checked": 12, "ok": 7, "ignored": 1, "problems": 4, "green": 0}
    text.write_text("still not a video, but another one")
    health.scheduled()
    assert looked == [text.name] and call({"action": "status"})["counts"]["ignored"] == 0
    cut_mkv.write_bytes(good.read_bytes())  # replaced by a good copy
    cut_mp4.unlink()
    looked.clear()
    health.scheduled()
    state = call({"action": "status"})
    assert looked == [cut_mkv.name] and state["counts"] == {"checked": 11, "ok": 8, "ignored": 0, "problems": 3, "green": 0}, (looked, state["counts"])
    # Check again asks for one file, even with the check turned off.
    call({"action": "save", "on": False, "depth": "quick", "again": 180})
    looked.clear()
    call({"action": "again", "path": str(sound)})
    health.scheduled()
    health.scheduled()
    assert looked == [sound.name]
    try:
        call({"action": "ignore", "path": "/etc/passwd"})
        raise AssertionError("an unlisted path was accepted")
    except ValueError:
        pass
    # A thorough check replaces the quick ones; it finds the damage in the middle.
    call({"action": "save", "on": True, "depth": "full", "again": 180})
    looked.clear()
    health.scheduled()
    state = call({"action": "status"})
    assert len(looked) == 11 and scratched.name in {Path(row["path"]).name for row in state["problems"]}, state["problems"]
    # Sound files are looked at again after the chosen time, oldest first.
    with health.connect() as db:
        db.execute("UPDATE files SET checked = checked - 200 * 86400 WHERE path = ?", (str(good),))
    looked.clear()
    health.scheduled()
    assert looked == [good.name]
    # A read that takes too long (a sleeping disk) isn't damage: the file is tried again, last, and only listed after
    # three slow tries, as having errors. One good read clears it.
    def slow(*args):
        raise health.Slow()
    call({"action": "again", "path": str(good)})
    run, health.run = health.run, slow
    for tries in (1, 2):
        health.scheduled()
        state = call({"action": "status"})
        assert good.name not in {Path(row["path"]).name for row in state["problems"]}, tries
    health.scheduled()
    listed = {Path(row["path"]).name: row for row in call({"action": "status"})["problems"]}
    assert listed[good.name]["status"] == "errors" and "too long to read, 3 times" in listed[good.name]["detail"], listed[good.name]
    health.run = run
    call({"action": "again", "path": str(good)})
    health.scheduled()
    assert good.name not in {Path(row["path"]).name for row in call({"action": "status"})["problems"]}
    with health.connect() as db:
        assert db.execute("SELECT count(*) FROM slow").fetchone()[0] == 0
    # The page looks at the run's lock for an instant; a run starting just then waits for it.
    import fcntl
    import threading
    with (health.STATE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        threading.Timer(0.5, lambda: fcntl.flock(lock, fcntl.LOCK_UN)).start()
        call({"action": "again", "path": str(good)})
        looked.clear()
        health.scheduled()
    assert looked == [good.name], "the run went ahead once the lock was free"
    # A library that isn't mounted (an empty folder) keeps its records.
    kept = call({"action": "status"})["counts"]
    movies.rename(base / "away")
    movies.mkdir()
    health.scheduled()
    assert call({"action": "status"})["counts"] == kept
print("File Health: sound, cut off, unreadable, soundtrack-only and damaged files, quiet hours, changes, ignore, check again, "
      "thorough and repeated checks and an unmounted library tests passed.")
