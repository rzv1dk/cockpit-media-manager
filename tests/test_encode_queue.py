#!/usr/bin/python3
"""End-to-end encode queue test on tiny generated videos in a temporary folder.

Runs the same steps as the background worker (queue a job, encode, validate, publish) for a
separate copy and for an in-place replacement, then deletes the replacement's rollback copy.
Needs ffmpeg with libx264 and libx265; nothing outside the temporary folder is read or changed."""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))
import site_config  # noqa: E402
import encoder  # noqa: E402
import queue as encode_queue  # noqa: E402  (the helper module in cockpit-disk-usage-queue)

assert hasattr(encode_queue, "delete_original"), "imported the standard library queue instead of the helper"

ffmpeg, ffprobe, cwd = encoder.ffmpeg_tools()
assert Path(ffmpeg).is_absolute() and Path(ffprobe).is_absolute(), "FFmpeg tools should resolve to full paths"


def make_video(path, bitrate):
    subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", "2", "-c:v", "libx264", "-b:v", bitrate,
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)], check=True)


def fingerprint(path):
    return ":".join(map(str, encoder.fingerprint(path)))


def run_job(db, job_id, location):
    with db:
        db.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (job_id,))
    job = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    with tempfile.TemporaryDirectory(prefix=".cockpit-encode-", dir=location) as staging:
        encode_queue.encode_job(db, job, staging)
    return db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    movies, encoded = base / "media/movies", base / "media/encoded"
    (movies / "Sample (2020)").mkdir(parents=True)
    encoded.mkdir(parents=True)
    (encoded / ".keep").touch()  # an empty folder counts as unmounted
    copy_source = movies / "Sample (2020)/Sample (2020).mkv"
    replace_source = movies / "Sample (2020)/Sample (2020) - Extended.mkv"
    make_video(copy_source, "600k")
    make_video(replace_source, "4M")

    site_config._apply(site_config.parse({
        "libraries": [{"name": "Movies", "type": "movies", "path": str(movies)}],
        "encodedFolder": str(encoded)}))
    encode_queue.STATE = base / "state"
    db = encode_queue.connect()
    # An older release (after a rollback) writes outputs rows without a column list; that must keep working.
    with db:
        db.execute("INSERT INTO outputs VALUES (?, ?, ?, ?, ?, ?, ?, 0)", (999, 1, 1, "/old", None, 0, 0))
        db.execute("DELETE FROM outputs WHERE job_id = 999")

    # The excluded-folder rules cover staging folders, so they must not stop the final publish step.
    assert site_config.is_excluded(encoded / ".cockpit-encode-x")

    # 1. A separate re-encoded copy.
    queued = encode_queue.enqueue(db, SimpleNamespace(path=str(copy_source), fingerprint=fingerprint(copy_source),
                                                      bitrate=250, preset="fast", replace=False))
    job = run_job(db, queued["id"], encoded)
    assert job["status"] == "done", dict(job)
    outputs = [p for p in encoded.iterdir() if p.suffix == ".mkv"]
    assert len(outputs) == 1 and "HEVC" in outputs[0].name, outputs
    assert not [p for p in encoded.iterdir() if p.name.startswith(".cockpit-encode-")], "staging left behind"
    assert copy_source.exists()

    # 2. An in-place replacement keeps the original as a rollback copy.
    before = replace_source.stat().st_size
    queued = encode_queue.enqueue(db, SimpleNamespace(path=str(replace_source),
                                                      fingerprint=fingerprint(replace_source),
                                                      bitrate=250, preset="fast", replace=True))
    job = run_job(db, queued["id"], replace_source.parent)
    assert job["status"] == "done", dict(job)
    assert replace_source.stat().st_size < before
    backups = replace_source.parent / site_config.ROLLBACK_NAME
    kept = [p for p in backups.iterdir() if p.suffix == ".mkv"]
    assert len(kept) == 1 and kept[0].stat().st_size == before

    report = encode_queue.review(db)
    assert report["library_saved"] > 0 and report["retained"] > 0 and report["reclaimed"] == 0
    assert [item["job_id"] for item in report["originals"]] == [queued["id"]]
    assert report["originals"][0]["reviewed"] is False

    # 3. The original can only be deleted once the encode is reviewed.
    try:
        encode_queue.delete_original(db, queued["id"])
        raise AssertionError("deleted an original before review")
    except ValueError as error:
        assert "reviewed" in str(error)
    with db:
        db.execute("UPDATE outputs SET reviewed = 1 WHERE job_id = ?", (queued["id"],))
    freed = encode_queue.delete_original(db, queued["id"])
    assert freed > 0 and not backups.exists() and replace_source.exists()
    report = encode_queue.review(db)
    assert report["originals"] == [] and report["reclaimed"] == freed and report["library_saved"] > 0

    # 4. A missing replacement keeps the original.
    queued = encode_queue.enqueue(db, SimpleNamespace(path=str(copy_source), fingerprint=fingerprint(copy_source),
                                                      bitrate=250, preset="fast", replace=True))
    job = run_job(db, queued["id"], copy_source.parent)
    assert job["status"] == "done", dict(job)
    with db:
        db.execute("UPDATE outputs SET reviewed = 1 WHERE job_id = ?", (queued["id"],))
    moved = base / "moved.mkv"
    shutil.move(copy_source, moved)
    try:
        encode_queue.delete_original(db, queued["id"])
        raise AssertionError("deleted the original while its replacement was missing")
    except ValueError as error:
        assert "no longer in place" in str(error)
    db.close()

print("encode queue: copy, replacement and rollback-copy deletion passed")
