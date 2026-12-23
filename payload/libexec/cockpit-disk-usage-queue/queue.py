import argparse
from contextlib import closing, suppress
import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

import encoder
import media
import quiet_hours
import site_config


STATE = Path.home() / ".local/state/cockpit-disk-usage"
PRESETS = ("fast", "medium", "slow")
ACTIVE = ("queued", "running", "cancelling")
ROLLBACK = site_config.ROLLBACK_NAME
RESTARTS = 2    # times an interrupted encode is started again by itself
HOLD_FRESH = 60  # seconds a worker's reason for waiting counts for; it repeats it while it waits


def output_folder():
    """The folder for separate re-encoded copies, from Settings (None when not set)."""
    return site_config.ENCODED


def media_tools():
    """(ffmpeg, ffprobe, folder to run them in), from PATH or an Emby install folder in Settings."""
    try:
        return encoder.ffmpeg_tools()
    except ValueError:
        raise ValueError("FFmpeg was not found. Install FFmpeg, or add an Emby install folder in Settings.") from None


def connect():
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(STATE / "queue.sqlite3", timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS jobs (
        id INTEGER PRIMARY KEY, path TEXT NOT NULL, fingerprint TEXT NOT NULL,
        bitrate INTEGER NOT NULL, preset TEXT NOT NULL, replace_source INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'queued', percent INTEGER NOT NULL DEFAULT 0,
        message TEXT NOT NULL DEFAULT ''
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS outputs (
        job_id INTEGER PRIMARY KEY, source_bytes INTEGER NOT NULL, output_bytes INTEGER NOT NULL,
        output_path TEXT NOT NULL, backup_path TEXT, backup_allocated INTEGER NOT NULL,
        hdr INTEGER NOT NULL, reviewed INTEGER NOT NULL DEFAULT 0
    )""")
    # Space freed by deleting rollback copies. A table of its own, not a new column in outputs, so an
    # older release (after a rollback) can still write outputs rows the way it always has.
    db.execute("CREATE TABLE IF NOT EXISTS purged (job_id INTEGER PRIMARY KEY, bytes INTEGER NOT NULL DEFAULT 0)")
    db.execute("CREATE TABLE IF NOT EXISTS restarts (job_id INTEGER PRIMARY KEY, count INTEGER NOT NULL)")
    # Jobs that fix a faulty file for File Health: re-encoded past its faults, and put in its place whatever its size.
    db.execute("CREATE TABLE IF NOT EXISTS repairs (job_id INTEGER PRIMARY KEY)")
    # Why the worker is waiting (quiet hours, or someone watching), for the page.
    db.execute("CREATE TABLE IF NOT EXISTS hold (id INTEGER PRIMARY KEY CHECK (id = 1), reason TEXT NOT NULL, at INTEGER NOT NULL)")
    return db


def set_hold(db, reason):
    with db:
        db.execute("INSERT INTO hold VALUES (1, ?, ?) ON CONFLICT (id) DO UPDATE SET reason = excluded.reason, at = excluded.at",
                   (reason, int(time.time())))


def current_hold(db):
    row = db.execute("SELECT * FROM hold").fetchone()
    return row["reason"] if row and time.time() - row["at"] < HOLD_FRESH else ""


class Pause:
    """Holds a running encode for quiet hours by stopping its processes, FFmpeg included, and lets them carry on later.
    Nothing is lost: the encode continues from where it stopped."""

    def __init__(self, db, watch):
        self.db, self.watch, self.paused, self.looked = db, watch, False, 0

    def look(self, child):
        if time.monotonic() - self.looked < 5:
            return
        self.looked = time.monotonic()
        reason = self.watch.hold(running=True)
        if reason:
            set_hold(self.db, reason)
        if bool(reason) != self.paused:
            self.paused = bool(reason)
            if not reason:
                set_hold(self.db, "")
            signal_group(child, signal.SIGSTOP if reason else signal.SIGCONT)


def signal_group(child, number):
    with suppress(ProcessLookupError):
        os.killpg(child.pid, number)


def checked_source(path, expected):
    source = Path(path)
    if not source.is_absolute() or source.resolve(strict=True) != source:
        raise ValueError("The selected path changed or contains a symbolic link.")
    encoder.check_path(source)
    if ":".join(map(str, encoder.fingerprint(source))) != expected:
        raise ValueError("The selected file changed. Rescan before trying again.")
    return source


def replacement_allowed(source):
    library = site_config.library_of(source)
    return (source.suffix.lower() == ".mkv"
            and library is not None and site_config.available(library[0])
            and not site_config.in_downloads(source)
            and not site_config.is_excluded(source)
            and os.access(source.parent, os.W_OK | os.X_OK))


def repair_allowed(source):
    """Whether a fixed copy may take this file's place: any video in a writable library folder, outside Downloads."""
    library = site_config.library_of(source)
    return (library is not None and site_config.available(library[0])
            and not site_config.in_downloads(source)
            and not site_config.is_excluded(source)
            and os.access(source.parent, os.W_OK | os.X_OK))


def is_repair(db, job_id):
    return db.execute("SELECT 1 FROM repairs WHERE job_id = ?", (job_id,)).fetchone() is not None


def enqueue_repair(db, args):
    """Queue a re-encode that fixes a faulty file in place. The original is kept in the rollback folder."""
    source = checked_source(args.path, args.fingerprint)
    if not repair_allowed(source):
        raise ValueError("A file can be fixed only in a writable library folder outside Downloads.")
    with db:
        db.execute("BEGIN IMMEDIATE")
        checked_source(args.path, args.fingerprint)
        active = db.execute("SELECT id FROM jobs WHERE path = ? AND status IN (?, ?, ?)", (str(source), *ACTIVE)).fetchone()
        if active:
            raise ValueError(f"This file is already in the queue (job {active['id']}).")
        cursor = db.execute("INSERT INTO jobs (path, fingerprint, bitrate, preset, replace_source, message) VALUES (?, ?, 0, 'medium', 1, ?)",
                            (str(source), args.fingerprint, "Waiting to be re-encoded to fix it."))
        db.execute("INSERT INTO repairs VALUES (?)", (cursor.lastrowid,))
    return {"id": cursor.lastrowid}


def estimate(source, info):
    duration = float(info["format"]["duration"])
    if duration <= 0:
        raise ValueError("Could not determine the video duration.")
    try:
        check_video(source, info)
        unsupported = None
    except ValueError as error:
        unsupported = str(error)
    copied_rate = 0
    unknown = False
    for stream in info["streams"]:
        if stream["codec_type"] == "video":
            continue
        tags = {key.upper(): value for key, value in stream.get("tags", {}).items()}
        rate = str(stream.get("bit_rate") or tags.get("BPS") or tags.get("BPS-ENG") or "")
        if stream["codec_type"] == "attachment" and str(stream.get("extradata_size", "")).isdecimal():
            # Attachments contribute a fixed size, not a duration-based bitrate.
            copied_rate += int(stream["extradata_size"]) * 8 / duration
        elif rate.isdecimal():
            copied_rate += int(rate)
        else:
            unknown = True
    return {
        "duration": duration, "copied_bytes": round(copied_rate * duration / 8),
        "unknown_tracks": unknown, "original_bytes": source.stat().st_size,
        "replace_allowed": not unsupported and replacement_allowed(source),
        "unsupported": unsupported,
        "mode": "HDR10 Main 10" if any(s.get("color_transfer") == "smpte2084"
                                      for s in info["streams"] if s["codec_type"] == "video") else "SDR HEVC",
    }


def check_video(source, info):
    video = encoder.supported_video(info)
    if video.get("color_transfer") == "smpte2084":
        _, ffprobe, cwd = media_tools()
        encoder.hdr_metadata(ffprobe, cwd, source, full=False)


def enqueue(db, args):
    source = checked_source(args.path, args.fingerprint)
    _, ffprobe, cwd = media_tools()
    check_video(source, encoder.probe(ffprobe, cwd, source))
    if args.replace and not replacement_allowed(source):
        raise ValueError("Replacement is available only for writable library MKVs outside Downloads.")
    if not args.replace and output_folder() is None:
        raise ValueError("No folder for re-encoded copies is set. Choose one in Media Manager Settings, or replace the original.")

    with db:
        db.execute("BEGIN IMMEDIATE")
        checked_source(args.path, args.fingerprint)
        active = db.execute(
            "SELECT id FROM jobs WHERE path = ? AND status IN (?, ?, ?)", (str(source), *ACTIVE),
        ).fetchone()
        if active:
            raise ValueError(f"This file is already in the queue (job {active['id']}).")
        cursor = db.execute(
            "INSERT INTO jobs (path, fingerprint, bitrate, preset, replace_source) VALUES (?, ?, ?, ?, ?)",
            (str(source), args.fingerprint, args.bitrate, args.preset, args.replace),
        )
    return {"id": cursor.lastrowid}


def publish(source, candidate, job, repair=False):
    """Put the finished file where it goes. A repair takes the source's place whatever its size, as an MKV of the
    same name; any other replacement must be smaller. The source is kept in the rollback folder."""
    checked_source(source, job["fingerprint"])
    if not job["replace_source"]:
        output = output_folder() / f"{source.stem[:150]} - HEVC [{job['id']}].mkv"
        os.link(candidate, output)
        return output, None

    if not (repair_allowed(source) if repair else replacement_allowed(source)):
        raise ValueError("Replacement is no longer available for this file.")
    if not repair and candidate.stat().st_size >= source.stat().st_size:
        raise ValueError("The validated encode was not smaller; the original was kept.")
    target = source if source.suffix.lower() == ".mkv" else source.with_suffix(".mkv")
    if target != source and os.path.lexists(target):
        raise ValueError(f"{target.name} is already in the folder, so the fixed copy has nowhere to go. The original was kept.")

    # Preserve access bits and ACL. Do not replace if access cannot be carried over.
    old = source.stat()
    if candidate.stat().st_gid != old.st_gid:
        try:
            os.chown(candidate, -1, old.st_gid)
        except PermissionError:
            if (old.st_mode >> 3) & 7 != old.st_mode & 7:
                raise ValueError("Cannot preserve the original file's group access.")
    shutil.copystat(source, candidate)
    acl = "system.posix_acl_access"
    if acl in os.listxattr(source) and os.getxattr(source, acl) != os.getxattr(candidate, acl):
        raise ValueError("Cannot preserve the original file's access rules.")

    backups = source.parent / ROLLBACK
    backups.mkdir(mode=0o700, exist_ok=True)
    if backups.resolve(strict=True) != backups or backups.stat().st_uid != os.getuid():
        raise ValueError("The rollback folder is not owned by the encoding user.")
    backups.chmod(0o700)
    (backups / ".ignore").touch(exist_ok=True)
    saved = backups / f"{source.stem[:150]} [{job['id']}]{source.suffix if repair else '.mkv'}"
    checked_source(source, job["fingerprint"])
    with candidate.open("rb") as data:
        os.fsync(data.fileno())
    os.link(source, saved, follow_symlinks=False)
    if not os.path.samestat(source.lstat(), saved.lstat()):
        raise ValueError("The selected file changed during replacement.")
    if target == source:
        os.replace(candidate, source)
    else:  # another kind of file becomes an MKV: the new one goes in beside it, then the old name goes
        os.link(candidate, target)
        os.unlink(source)
    return target, saved


def repair_job(db, job, staging):
    """One File Health fix: re-encode past the faults, check the result, and put it in the file's place."""
    source = checked_source(job["path"], job["fingerprint"])
    ffmpeg, ffprobe, cwd = media_tools()
    candidate = Path(staging) / "validated.mkv"

    def progress(message, percent):
        with db:
            db.execute("UPDATE jobs SET percent = max(percent, ?), message = ? WHERE id = ? AND status = 'running'",
                       (percent, message, job["id"]))

    original_size = source.stat().st_size
    length, claimed = encoder.repair(source, candidate, ffmpeg, ffprobe, cwd, progress)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT status FROM jobs WHERE id = ?", (job["id"],)).fetchone()[0] != "running":
            return
        size = candidate.stat().st_size
        output, backup = publish(source, candidate, job, repair=True)
        db.execute("INSERT INTO outputs (job_id, source_bytes, output_bytes, output_path, backup_path, "
                   "backup_allocated, hdr, reviewed) VALUES (?, ?, ?, ?, ?, ?, 0, 0)",
                   (job["id"], original_size, size, str(output), str(backup), backup.stat().st_blocks * 512))
        clock = lambda seconds: f"{int(seconds) // 3600}:{int(seconds) // 60 % 60:02d}:{int(seconds) % 60:02d}"  # noqa: E731
        short = f" It is {clock(length)} long; the original claimed {clock(claimed)}, so the rest could not be read." \
            if claimed - length > max(15.0, claimed * 0.02) else ""
        db.execute("UPDATE jobs SET status = 'done', percent = 100, message = ? WHERE id = ?",
                   (f"Fixed by re-encoding: {output}{short}\nOriginal retained at {backup}", job["id"]))


def encode_job(db, job, staging):
    source = checked_source(job["path"], job["fingerprint"])
    args = SimpleNamespace(encoder="libx265", preset=job["preset"], bitrate=f"{job['bitrate']}k")
    ffmpeg, ffprobe, cwd = media_tools()
    candidate = Path(staging) / "validated.mkv"

    def progress(message, percent):
        with db:
            db.execute(
                "UPDATE jobs SET percent = max(percent, ?), message = ? WHERE id = ? AND status = 'running'",
                (percent, message, job["id"]),
            )

    progress("Checking source", 0)
    video = encoder.supported_video(encoder.probe(ffprobe, cwd, source))
    original_size = source.stat().st_size
    encoder.encode(source, candidate, args, ffmpeg, ffprobe, cwd, progress)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT status FROM jobs WHERE id = ?", (job["id"],)).fetchone()[0] != "running":
            return
        size = candidate.stat().st_size
        output, backup = publish(source, candidate, job)
        db.execute("INSERT INTO outputs (job_id, source_bytes, output_bytes, output_path, backup_path, "
                   "backup_allocated, hdr, reviewed) VALUES (?, ?, ?, ?, ?, ?, ?, 0)", (
            job["id"], original_size, size, str(output), str(backup) if backup else None,
            backup.stat().st_blocks * 512 if backup else 0, video.get("color_transfer") == "smpte2084",
        ))
        message = f"Replaced {source}\nOriginal retained at {backup}" if backup else f"Saved {output}"
        db.execute("UPDATE jobs SET status = 'done', percent = 100, message = ? WHERE id = ?",
                   (message, job["id"]))


def run_worker(db):
    # An encode cut short by an update, a restart or a power cut starts again from the beginning: its source is
    # checked against its fingerprint first, as always, so a file already replaced is refused, not encoded twice.
    with db:
        db.execute("UPDATE jobs SET status = 'cancelled', message = 'Cancelled.' WHERE status = 'cancelling'")
        for (job_id,) in db.execute("SELECT id FROM jobs WHERE status = 'running'").fetchall():
            count = (db.execute("SELECT count FROM restarts WHERE job_id = ?", (job_id,)).fetchone() or [0])[0]
            if count < RESTARTS:
                db.execute("INSERT INTO restarts VALUES (?, 1) ON CONFLICT (job_id) DO UPDATE SET count = count + 1", (job_id,))
                db.execute("UPDATE jobs SET status = 'queued', percent = 0, message = 'Started again after an interruption.' WHERE id = ?",
                           (job_id,))
            else:
                db.execute("UPDATE jobs SET status = 'failed', message = ? WHERE id = ?",
                           (f"Interrupted {count + 1} times; check the output before retrying.", job_id))
    # Asked to stop (an update restarts the worker): end the encode and leave no half-made file in the library.
    current = []

    def stopping(*_):
        for child in current:
            stop(child)
        sys.exit(0)
    signal.signal(signal.SIGTERM, stopping)
    watch = quiet_hours.Watch()
    set_hold(db, "")
    while True:
        if db.execute("SELECT 1 FROM jobs WHERE status = 'queued' LIMIT 1").fetchone() and (reason := watch.hold()):
            set_hold(db, reason)
            time.sleep(5)
            continue
        if current_hold(db):
            set_hold(db, "")
        with db:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute("SELECT * FROM jobs WHERE status = 'queued' ORDER BY id LIMIT 1").fetchone()
            if job:
                db.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (job["id"],))
        if not job:
            time.sleep(2)
            continue
        try:
            source = checked_source(job["path"], job["fingerprint"])
            output = output_folder()
            location = source.parent if job["replace_source"] else output
            if job["replace_source"] and not (repair_allowed(source) if is_repair(db, job["id"]) else replacement_allowed(source)):
                raise ValueError("Replacement is no longer available for this file.")
            if not job["replace_source"] and (output is None or not site_config.available(output.parent)
                                              or output.resolve(strict=True) != output):
                raise ValueError("The folder for re-encoded copies is not available. Check it in Settings.")
            with tempfile.TemporaryDirectory(prefix=".cockpit-encode-", dir=location) as staging:
                with tempfile.TemporaryFile(mode="w+t") as log:
                    with subprocess.Popen([sys.executable, __file__, "job", str(job["id"]), staging],
                                          start_new_session=True, stderr=log) as child:
                        pause = Pause(db, watch)
                        current[:] = [child]
                        while child.poll() is None:
                            state = db.execute("SELECT status FROM jobs WHERE id = ?", (job["id"],)).fetchone()[0]
                            if state == "cancelling":
                                stop(child)
                                break
                            pause.look(child)
                            time.sleep(0.5)
                    current.clear()
                    log.seek(0)
                    message = log.read()[-2400:].strip() or "Encoding process ended without publishing an output."
        except (OSError, ValueError) as error:
            message = str(error)
        with db:
            db.execute("UPDATE jobs SET status = 'failed', message = ? WHERE id = ? AND status = 'running'",
                       (message, job["id"]))
            db.execute("UPDATE jobs SET status = 'cancelled', message = 'Cancelled.' WHERE id = ? AND status = 'cancelling'",
                       (job["id"],))


def review(db):
    """Encodes awaiting review, the rollback copies still kept, and the space each has saved."""
    rows = [dict(row) for row in db.execute(
        "SELECT outputs.*, jobs.replace_source, jobs.path AS source_path FROM outputs "
        "JOIN jobs ON jobs.id = outputs.job_id ORDER BY job_id DESC")]
    retained = 0
    inodes = set()
    unknown = False
    originals = []
    for row in rows:
        if not row["backup_path"]:
            continue
        try:
            info = Path(row["backup_path"]).lstat()
        except FileNotFoundError:
            continue
        except OSError:
            unknown = True
            continue
        identity = (info.st_dev, info.st_ino)
        allocated = info.st_blocks * 512 if info.st_nlink == 1 else 0
        if identity not in inodes:
            retained += allocated
            inodes.add(identity)
        originals.append({"job_id": row["job_id"], "backup_path": row["backup_path"], "path": row["output_path"],
                          "allocated": allocated, "reviewed": bool(row["reviewed"])})
    replaced = [row for row in rows if row["replace_source"] and not is_repair(db, row["job_id"])]  # a fix isn't made to save space
    return {"items": [row for row in rows if not row["reviewed"]],
            "library_saved": sum(row["source_bytes"] - row["output_bytes"] for row in replaced),
            "retained": retained, "retained_partial": unknown,
            "reclaimed": db.execute("SELECT COALESCE(SUM(bytes), 0) FROM purged").fetchone()[0],
            "originals": originals}


def delete_original(db, job_id):
    """Delete the rollback copy of one reviewed replacement. Returns the bytes freed."""
    row = db.execute("SELECT outputs.*, jobs.replace_source FROM outputs JOIN jobs ON jobs.id = outputs.job_id "
                     "WHERE job_id = ?", (job_id,)).fetchone()
    if not row or not row["backup_path"]:
        raise ValueError("This encode has no rollback copy.")
    if not row["reviewed"]:
        raise ValueError("Mark the encode reviewed before deleting its original.")
    backup, replacement = Path(row["backup_path"]), Path(row["output_path"])
    folder = backup.parent
    if (folder.name != ROLLBACK or not folder.is_absolute() or folder.resolve(strict=True) != folder
            or folder.stat().st_uid != os.getuid() or folder.parent != replacement.parent):
        raise ValueError("The rollback folder is not the one Media Manager created.")
    try:
        info = backup.lstat()
    except FileNotFoundError:
        with db:
            db.execute("UPDATE outputs SET backup_path = NULL WHERE job_id = ?", (job_id,))
        return 0
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("The rollback copy is not a regular file.")
    try:
        current = replacement.lstat()
    except FileNotFoundError:
        raise ValueError("The re-encoded file is no longer in place, so the original is kept.") from None
    if not stat.S_ISREG(current.st_mode) or os.path.samestat(current, info):
        raise ValueError("The re-encoded file is no longer in place, so the original is kept.")
    freed = info.st_blocks * 512 if info.st_nlink == 1 else 0
    with db:
        db.execute("BEGIN IMMEDIATE")
        backup.unlink()
        db.execute("UPDATE outputs SET backup_path = NULL, backup_allocated = 0 WHERE job_id = ?", (job_id,))
        db.execute("INSERT INTO purged (job_id, bytes) VALUES (?, ?) "
                   "ON CONFLICT (job_id) DO UPDATE SET bytes = bytes + excluded.bytes", (job_id, freed))
    # Remove the rollback folder once nothing but its marker is left.
    with suppress(OSError):
        if {item.name for item in folder.iterdir()} <= {".ignore"}:
            (folder / ".ignore").unlink(missing_ok=True)
            folder.rmdir()
    return freed


def stop(child):
    try:
        os.killpg(child.pid, signal.SIGTERM)
        os.killpg(child.pid, signal.SIGCONT)  # a paused encode ends only once it runs again
        child.wait(timeout=5)
    except (subprocess.TimeoutExpired, ProcessLookupError):
        pass
    with suppress(ProcessLookupError):
        os.killpg(child.pid, signal.SIGKILL)


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("estimate", "enqueue", "repair"):
        action = sub.add_parser(command)
        action.add_argument("path")
        action.add_argument("fingerprint")
        if command == "enqueue":
            action.add_argument("--bitrate", type=int, required=True)
            action.add_argument("--preset", choices=PRESETS, default="medium")
            action.add_argument("--replace", action="store_true")
    sub.add_parser("list")
    sub.add_parser("review")
    quiet = sub.add_parser("quiet-hours")
    quiet.add_argument("settings", nargs="?", type=json.loads)
    sub.add_parser("worker")
    sub.add_parser("cancel").add_argument("id", type=int)
    sub.add_parser("retry").add_argument("id", type=int)
    sub.add_parser("reviewed").add_argument("id", type=int)
    sub.add_parser("delete-original").add_argument("id", help="job id, or 'reviewed' for every reviewed encode")
    sub.add_parser("hashes").add_argument("files", type=json.loads)
    job_parser = sub.add_parser("job")
    job_parser.add_argument("id", type=int)
    job_parser.add_argument("staging")
    args = parser.parse_args()
    if args.command == "estimate":
        source = checked_source(args.path, args.fingerprint)
        _, ffprobe, cwd = media_tools()
        return estimate(source, encoder.probe(ffprobe, cwd, source))
    if args.command == "hashes":
        return media.hashes(args.files)
    with closing(connect()) as db:
        if args.command == "enqueue":
            if not 250 <= args.bitrate <= 60000:
                raise ValueError("Enter a video bitrate from 250 to 60,000 kb/s.")
            return enqueue(db, args)
        if args.command == "repair":
            return enqueue_repair(db, args)
        if args.command == "list":
            current = db.execute("SELECT * FROM jobs WHERE status IN (?, ?, ?) ORDER BY id", ACTIVE)
            history = db.execute("SELECT * FROM jobs WHERE status NOT IN (?, ?, ?) ORDER BY id DESC LIMIT 10", ACTIVE)
            return [{**dict(row), "repair": is_repair(db, row["id"])} for row in (*current, *history)]
        if args.command == "quiet-hours":
            settings = quiet_hours.save(args.settings) if isinstance(args.settings, dict) else quiet_hours.read()
            return {"settings": settings, "waiting": current_hold(db), "emby": quiet_hours.emby_connection() is not None,
                    "clock": time.strftime("%H:%M")}
        if args.command == "review":
            return review(db)
        if args.command == "delete-original":
            if args.id == "reviewed":
                ids = [row[0] for row in db.execute(
                    "SELECT job_id FROM outputs WHERE reviewed = 1 AND backup_path IS NOT NULL ORDER BY job_id")]
            elif args.id.isdigit():
                ids = [int(args.id)]
            else:
                raise ValueError("Give a job number, or reviewed.")
            freed, failed = 0, []
            for job_id in ids:
                try:
                    freed += delete_original(db, job_id)
                except (OSError, ValueError) as error:
                    failed.append(f"job {job_id}: {error}")
            if failed and len(ids) == 1:
                raise ValueError(failed[0].split(": ", 1)[1])
            return {"deleted": len(ids) - len(failed), "freed": freed, "failed": failed}
        if args.command == "reviewed":
            with db:
                db.execute("UPDATE outputs SET reviewed = 1 WHERE job_id = ?", (args.id,))
            return {}
        if args.command == "retry":
            job = db.execute("SELECT * FROM jobs WHERE id = ? AND status IN ('failed', 'cancelled')",
                             (args.id,)).fetchone()
            if not job:
                raise ValueError("Only failed or cancelled jobs can be retried.")
            if is_repair(db, job["id"]):
                return enqueue_repair(db, SimpleNamespace(path=job["path"], fingerprint=job["fingerprint"]))
            return enqueue(db, SimpleNamespace(path=job["path"], fingerprint=job["fingerprint"],
                                               bitrate=job["bitrate"], preset=job["preset"],
                                               replace=job["replace_source"]))
        if args.command == "cancel":
            with db:
                result = db.execute("""UPDATE jobs SET
                    status = CASE status WHEN 'queued' THEN 'cancelled' ELSE 'cancelling' END,
                    message = 'Cancellation requested.' WHERE id = ? AND status IN ('queued', 'running')""",
                    (args.id,))
                if not result.rowcount:
                    raise ValueError("This job is no longer queued or running.")
            return {}
        if args.command == "job":
            job = db.execute("SELECT * FROM jobs WHERE id = ? AND status = 'running'", (args.id,)).fetchone()
            if job:
                (repair_job if is_repair(db, job["id"]) else encode_job)(db, job, args.staging)
            return None
        run_worker(db)


if __name__ == "__main__":
    try:
        result = main()
        if result is not None:
            print(json.dumps(result))
    except (OSError, ValueError, RuntimeError, ArithmeticError, KeyError, StopIteration, sqlite3.Error) as error:
        sys.exit(f"Error: {error}")
