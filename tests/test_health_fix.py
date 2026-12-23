#!/usr/bin/python3
"""File Health's Fix and Delete, end to end on small generated videos (needs FFmpeg with libx264 and libx265): which
problems offer a fix; a file with decoding errors, a 10-bit H.264 file and an MP4 cut off before its end are
re-encoded on the Encode queue, checked, put in place as MKVs with the original kept in the rollback folder, and
then pass File Health; a file that can't be fixed keeps its original; and a deleted file's record goes only once
the file is gone. Nothing outside the temporary folder is changed."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
root = Path(__file__).resolve().parents[1]

with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    home, movies = base / "home", base / "movies"
    home.mkdir()
    os.environ["HOME"] = str(home)
    os.environ.pop("XDG_STATE_HOME", None)
    sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))
    import encoder  # noqa: E402
    import health  # noqa: E402
    import site_config  # noqa: E402
    import queue as encode_queue  # noqa: E402  (the helper module in cockpit-disk-usage-queue)
    assert hasattr(encode_queue, "enqueue_repair"), "imported the standard library queue instead of the helper"

    def make(name, *extra, seconds=20, pixels="yuv420p"):
        path = movies / name
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24", "-f", "lavfi", "-i",
                        "sine=frequency=440", "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", pixels, "-g", "24", "-b:v", "1500k",
                        "-c:a", "aac", "-shortest", *extra, str(path)], check=True)
        return path

    # Which problems offer a fix.
    for status, detail, offered in (
            ("errors", "2 kinds of error in its first half minute: corrupt", True),
            ("errors", "It took too long to read, 3 times in a row.", False),
            ("damaged", "The end of the file is missing. It stops at about 0:10:00 of 1:30:00.", True),
            ("damaged", "The file can't be opened: EBML header parsing failed", False),
            ("damaged", "The file is cut off or incomplete, so it can't be opened.", False),
            ("damaged", "There is no video in the file.", False), ("damaged", "The video can't be decoded.", False),
            ("green", "10-bit H.264 (High 10): most TVs", True), ("green", "4:4:4 colour: most TVs", True),
            ("green", "Dolby Vision profile 5, which has no", False), ("green", "The picture itself is green: all 3", False),
            ("ok", "", False)):
        assert health.fixable(status, detail) is offered, (status, detail)

    glitchy = make("Glitchy (2020)/Glitchy (2020).mkv")
    data = bytearray(glitchy.read_bytes())
    for spot in (len(data) // 2, len(data) * 2 // 3):  # two damaged stretches in the middle of the video
        data[spot:spot + 6000] = os.urandom(6000)
    glitchy.write_bytes(data)
    deep = make("Deep (2020)/Deep (2020).mkv", pixels="yuv420p10le")
    whole = make("Short (2020)/whole.mkv", "-f", "matroska", seconds=200)
    short = movies / "Short (2020)/Short (2020).mkv"   # its end is missing: the length it claims is not all there
    short.write_bytes(whole.read_bytes()[:int(whole.stat().st_size * 0.4)])
    whole.unlink()
    phone = make("Phone (2020)/Phone (2020).mp4", "-movflags", "+faststart", pixels="yuv420p10le")
    blank = movies / "Blank (2020)/Blank (2020).mkv"
    blank.parent.mkdir()
    blank.write_bytes(b"not a video " * 500)

    site_config._apply(site_config.parse({"libraries": [{"name": "Movies", "type": "movies", "path": str(movies)}]}))
    call = health.handle
    call({"action": "save", "on": True, "depth": "full", "again": 180})
    health.scheduled()
    state = call({"action": "status"})
    found = {Path(row["path"]).name: row for row in state["problems"]}
    assert {name: (row["status"], row["fixable"]) for name, row in found.items()} == {
        glitchy.name: ("errors", True), deep.name: ("green", True), short.name: ("damaged", True), phone.name: ("green", True),
        blank.name: ("damaged", False)}, {name: (row["status"], row["detail"]) for name, row in found.items()}
    assert all(row["fingerprint"] == ":".join(map(str, encoder.fingerprint(Path(row["path"])))) and not row["fixing"] for row in found.values())

    # Fix: sent to the Encode queue (here in this process, as the settings of a test aren't on disk for another one).
    db = encode_queue.connect()
    health.send_to_queue = lambda path, mark: encode_queue.enqueue_repair(db, SimpleNamespace(path=path, fingerprint=mark))
    try:
        call({"action": "fix", "path": str(blank)})
        raise AssertionError("offered a fix for a file that can't be opened")
    except ValueError as error:
        assert "can't fix this kind of problem" in str(error)
    for wrong in (str(movies / "none.mkv"), None, 5):
        try:
            call({"action": "fix", "path": wrong})
            raise AssertionError(wrong)
        except ValueError as error:
            assert "no longer listed" in str(error)
    state = call({"action": "fix", "path": str(glitchy)})
    assert {Path(r["path"]).name: r["fixing"] for r in state["problems"]}[glitchy.name] is True
    progress = {Path(r["path"]).name: r["fix"] for r in state["problems"]}
    assert progress[glitchy.name] == {"status": "queued", "percent": 0, "message": "Waiting to be re-encoded to fix it."} and progress[deep.name] is None
    with db:
        db.execute("UPDATE jobs SET status = 'running', percent = 37, message = 'Re-encoding'")
    assert {Path(r["path"]).name: r["fix"] for r in call({"action": "status"})["problems"]}[glitchy.name] == {
        "status": "running", "percent": 37, "message": "Re-encoding"}, "the page shows how far the fix is"
    with db:
        db.execute("UPDATE jobs SET status = 'queued', percent = 0")
    try:
        call({"action": "fix", "path": str(glitchy)})
        raise AssertionError("queued the same fix twice")
    except ValueError as error:
        assert "already in the queue" in str(error)
    listed = [dict(row) for row in db.execute("SELECT * FROM jobs")]
    assert len(listed) == 1 and listed[0]["replace_source"] == 1 and encode_queue.is_repair(db, listed[0]["id"])

    def run(job_id, location):
        """What the worker does for one job."""
        with db:
            db.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (job_id,))
        job = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        try:
            with tempfile.TemporaryDirectory(prefix=".cockpit-encode-", dir=location) as staging:
                encode_queue.repair_job(db, job, staging)
        except (OSError, ValueError, RuntimeError) as error:
            with db:
                db.execute("UPDATE jobs SET status = 'failed', message = ? WHERE id = ?", (str(error), job_id))
        return db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()

    def fixed(path, target=None):
        target = target or path
        was = path.read_bytes()
        call({"action": "fix", "path": str(path)}) if not db.execute("SELECT 1 FROM jobs WHERE path = ? AND status = 'queued'", (str(path),)).fetchone() else None
        job_id = db.execute("SELECT id FROM jobs WHERE path = ? AND status = 'queued'", (str(path),)).fetchone()[0]
        job = run(job_id, path.parent)
        assert job["status"] == "done" and job["message"].startswith(f"Fixed by re-encoding: {target}"), dict(job)
        kept = path.parent / site_config.ROLLBACK_NAME / f"{path.stem} [{job_id}]{path.suffix}"
        assert kept.read_bytes() == was and target.exists() and (target == path or not path.exists()), "the original is kept, whole"
        assert not [p for p in path.parent.iterdir() if p.name.startswith(".cockpit-encode-")], "staging left behind"
        video = next(s for s in encoder.probe(tools[1], tools[2], target)["streams"] if s["codec_type"] == "video")
        return job, video

    tools = encoder.ffmpeg_tools()
    job, video = fixed(glitchy)
    assert (video["codec_name"], video["pix_fmt"]) == ("hevc", "yuv420p") and health.examine(glitchy, "full", tools) == ("ok", "")
    job, video = fixed(deep)
    assert (video["codec_name"], video["pix_fmt"]) == ("hevc", "yuv420p10le"), "10-bit stays 10-bit, in a format players handle"
    assert health.examine(deep, "full", tools) == ("ok", "")
    # A file missing its end: what is there is kept, and the job says how much that is.
    job, video = fixed(short)
    assert "the original claimed 0:03:20, so the rest could not be read" in job["message"], job["message"]
    assert health.examine(short, "full", tools) == ("ok", "")
    # Another kind of file becomes an MKV of the same name; the MP4 goes to the rollback folder.
    job, video = fixed(phone, phone.with_suffix(".mkv"))
    assert health.examine(phone.with_suffix(".mkv"), "full", tools) == ("ok", "")
    outputs = {row["output_path"]: row for row in db.execute("SELECT * FROM outputs")}
    assert set(outputs) == {str(glitchy), str(deep), str(short), str(phone.with_suffix(".mkv"))} and all(row["backup_path"] for row in outputs.values())
    report = encode_queue.review(db)
    assert report["library_saved"] == 0 and len(report["originals"]) == 4 and report["retained"] > 0, "a fix isn't counted as space saved"
    # The kept originals are deleted from the Encode page like any other, once reviewed.
    number = next(row["job_id"] for row in outputs.values() if row["output_path"] == str(phone.with_suffix(".mkv")))
    with db:
        db.execute("UPDATE outputs SET reviewed = 1 WHERE job_id = ?", (number,))
    assert encode_queue.delete_original(db, number) > 0 and not (phone.parent / site_config.ROLLBACK_NAME).exists()
    # An MKV of that name already there: nothing is replaced.
    again = make("Phone (2020)/Phone (2020).mp4", pixels="yuv420p10le")
    queued = encode_queue.enqueue_repair(db, SimpleNamespace(path=str(again), fingerprint=":".join(map(str, encoder.fingerprint(again)))))
    job = run(queued["id"], again.parent)
    assert job["status"] == "failed" and "already in the folder" in job["message"] and again.exists(), dict(job)
    assert not (again.parent / site_config.ROLLBACK_NAME).exists() or not list((again.parent / site_config.ROLLBACK_NAME).glob("*.mp4"))
    # A file that can't be opened fails cleanly, outside a library is refused, and an ordinary encode is untouched by all this.
    queued = encode_queue.enqueue_repair(db, SimpleNamespace(path=str(blank), fingerprint=":".join(map(str, encoder.fingerprint(blank)))))
    job = run(queued["id"], blank.parent)
    assert job["status"] == "failed" and "can't be opened" in job["message"] and blank.read_bytes().startswith(b"not a video"), dict(job)
    assert [row["repair"] for row in [{**dict(r), "repair": encode_queue.is_repair(db, r["id"])} for r in db.execute("SELECT * FROM jobs")]] == [True] * 6
    outside = base / "elsewhere.mkv"
    outside.write_bytes(deep.read_bytes())
    try:
        encode_queue.enqueue_repair(db, SimpleNamespace(path=str(outside), fingerprint=":".join(map(str, encoder.fingerprint(outside)))))
        raise AssertionError("queued a fix outside the libraries")
    except ValueError:
        pass

    # After the fixes the next run finds the files sound; a deleted file's record goes only when the file is gone.
    health.scheduled()
    state = call({"action": "status"})
    assert {Path(row["path"]).name for row in state["problems"]} == {blank.name, again.name}, [row["path"] for row in state["problems"]]
    assert len(call({"action": "deleted", "path": str(blank)})["problems"]) == 2, "still there, so still listed"
    assert len(call({"action": "deleted", "paths": [str(blank), str(again)]})["problems"]) == 2, "the same for several at once"
    failed = {Path(r["path"]).name: r for r in call({"action": "status"})["problems"]}
    assert failed[blank.name]["fix"]["status"] == "failed" and "can't be opened" in failed[blank.name]["fix"]["message"] and not failed[blank.name]["fixing"]
    blank.unlink()
    state = call({"action": "deleted", "path": str(blank)})
    assert [Path(row["path"]).name for row in state["problems"]] == [again.name] and state["counts"]["checked"] == 5, state["counts"]
print("File Health fix and delete: what can be fixed, fixes for errors, 10-bit H.264, a missing end and an MP4, kept originals, "
      "refusals and deleted records tests passed.")
