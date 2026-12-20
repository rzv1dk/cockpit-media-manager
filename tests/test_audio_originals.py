#!/usr/bin/python3
"""Audio Languages: kept originals can be deleted (one, or all older than N days) only while the
updated video is still the replacement the plugin wrote; its working and rollback folders are never
listed by Encode or Deduplication scans; FFmpeg comes from the shared lookup. Runs offline in a
temporary folder with tiny test videos made by FFmpeg."""
import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

root = Path(__file__).resolve().parents[1]
helpers = root / "payload/libexec/cockpit-disk-usage-queue"
sys.dont_write_bytecode = True

with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    os.environ["HOME"] = str(base / "home")
    sys.path.insert(0, str(helpers))
    import site_config  # noqa: E402

    films = base / "Films"
    for name in ("One (2001)", "Two (2002)", "Three (2003)"):
        (films / name).mkdir(parents=True)
    site_config._apply(site_config.parse({
        "libraries": [{"name": "Films", "type": "movies", "path": str(films)}], "downloads": [], "excluded": []}))
    spec = importlib.util.spec_from_file_location("audio_languages", helpers / "audio-languages.py")
    audio = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audio)
    audio.STATE = base / "home/state"
    audio.STATE.mkdir(parents=True)

    def video(path):
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10",
                        "-f", "lavfi", "-i", "sine=frequency=440", "-f", "lavfi", "-i", "sine=frequency=660", "-t", "1",
                        "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-c:a", "aac",
                        "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=fre", "-y", str(path)], check=True)

    def call(request):
        with contextlib.redirect_stdout(io.StringIO()):
            return audio.main(request)

    def refused(request, words):
        try:
            call(request)
        except (ValueError, OSError) as error:
            assert words in str(error), str(error)
            return
        raise AssertionError(f"not refused: {request}")

    # The shared FFmpeg lookup is used: no fixed /usr/bin paths.
    source = (helpers / "audio-languages.py").read_text()
    assert "/usr/bin/ffmpeg" not in source and "/usr/bin/ffprobe" not in source
    assert audio.media_tools()[0] and audio.media_tools()[1]

    paths = [films / "One (2001)/One (2001).mkv", films / "Two (2002)/Two (2002).mkv",
             films / "Three (2003)/Three (2003).mkv"]
    for path in paths:
        video(path)
    preview = call({"action": "scan", "folders": [str(films)], "keep": "English"})
    assert len(preview["entries"]) == 3, preview
    codes = audio.languages()
    for item in preview["entries"]:
        result = audio.replace(item, preview["keep"], codes)
        assert result["tracks"] == 1, result
    rows = {row["path"]: row for row in call({"action": "history"})}
    assert all(rows[str(path)]["status"] == "updated" for path in paths)
    one, two, three = (rows[str(path)] for path in paths)
    assert one["originalSize"] > 0 and abs(one["keptSince"] - time.time()) < 120

    # Rollback and working folders are excluded everywhere, like Encode's.
    originals = paths[0].parent / ".cockpit-audio-originals"
    assert originals.is_dir() and Path(one["backup"]).parent == originals
    assert site_config.is_excluded(originals) and site_config.is_excluded(Path(one["backup"]))
    assert site_config.is_excluded(paths[0].parent / ".cockpit-audio-x1y2/validated.mkv")
    assert not site_config.is_excluded(paths[0]) and not site_config.is_excluded(films / "cockpit-audio-notes")
    staging = paths[0].parent / ".cockpit-audio-abc123"
    staging.mkdir()
    (staging / "validated.mkv").write_bytes(b"x" * 10)
    import scan  # noqa: E402
    found = scan.scan([str(films)], 50, "size", {"extensions": "mkv"})
    listed = [row["path"] for row in found["files"]]
    assert sorted(listed) == sorted(map(str, paths)), listed
    import deduplication  # noqa: E402
    with contextlib.redirect_stdout(io.StringIO()):
        walked = sorted(str(path) for path, _ in deduplication.walk([films], True, 0, True))
    assert walked == sorted(map(str, paths)), walked
    staging.joinpath("validated.mkv").unlink()
    staging.rmdir()

    # A video that changed after the update keeps its original.
    with paths[0].open("ab") as handle:
        handle.write(b"changed")
    refused({"action": "delete-originals", "id": one["id"]}, "original was kept")
    assert Path(one["backup"]).exists()

    # Delete one original: the copy and its now empty folder go, and restore is no longer offered.
    result = call({"action": "delete-originals", "id": two["id"]})
    assert result["deleted"] == 1 and result["freed"] > 0, result
    assert not Path(two["backup"]).exists() and not Path(two["backup"]).parent.exists()
    rows = {row["path"]: row for row in call({"action": "history"})}
    assert rows[str(paths[1])]["status"] == "original deleted"
    refused({"action": "restore", "id": two["id"]}, "verified restore record")
    refused({"action": "delete-originals", "id": two["id"]}, "no original")

    # Delete by age: only originals kept at least that long, and only a listed choice of days.
    refused({"action": "delete-originals", "days": 5}, "7, 30 or 90")
    result = call({"action": "delete-originals", "days": 7})
    assert result["deleted"] == 0 and result["keptCount"] == 0, result
    assert Path(three["backup"]).exists()
    audio.journal({**three, "at": int(time.time()) - 8 * 86400})
    audio.journal({**one, "at": int(time.time()) - 8 * 86400})
    result = call({"action": "delete-originals", "days": 7})
    assert result["deleted"] == 1 and result["keptCount"] == 1, result
    assert str(paths[0]) in result["kept"][0]
    assert not Path(three["backup"]).exists() and Path(one["backup"]).exists()

    # Restore brings an original back only from the rollback folder beside the video: an altered record
    # naming another file is refused, and that file stays where it is.
    outside = base / "home/private.mkv"
    outside.write_bytes(b"not part of any library")
    forged = {**one, "id": "forged1", "backup": str(outside), "original": audio.identity(outside),
              "replacement": audio.identity(paths[0])}
    audio.journal(forged)
    refused({"action": "restore", "id": "forged1"}, "expected rollback folder")
    assert outside.read_bytes() == b"not part of any library" and paths[0].read_bytes().endswith(b"changed")
    # A genuine record still restores.
    fresh = films / "Four (2004)/Four (2004).mkv"
    fresh.parent.mkdir()
    video(fresh)
    preview = call({"action": "scan", "folders": [str(fresh.parent)], "keep": "English"})
    audio.replace(preview["entries"][0], preview["keep"], codes)
    four = {row["path"]: row for row in call({"action": "history"})}[str(fresh)]
    assert call({"action": "restore", "id": four["id"]}) == {"path": str(fresh)}
    assert not Path(four["backup"]).exists() and fresh.exists()

    # Records from before "at" was saved use the copy's change time as its age.
    legacy = {key: value for key, value in one.items() if key not in ("at", "keptSince", "originalSize")}
    assert abs(audio.kept_since(legacy) - time.time()) < 120

    # A replacement interrupted after the file was swapped but before "updated" was journalled is
    # recovered: swapping drops the original's link count, which changes only its change time.
    crash = base / "crash"
    crash.mkdir()
    (crash / "video.mkv").write_bytes(b"original")
    (crash / "new.mkv").write_bytes(b"replacement")
    kept = crash / "kept.mkv"
    os.link(crash / "video.mkv", kept)
    time.sleep(0.02)
    record = {"id": "crash1", "status": "prepared", "path": str(crash / "video.mkv"), "root": str(crash),
              "backup": str(kept), "removed": [], "original": audio.identity(kept),
              "replacement": audio.identity(crash / "new.mkv")}
    audio.journal(record)
    os.replace(crash / "new.mkv", crash / "video.mkv")
    assert audio.identity(kept) != record["original"], "the swap should change the original's change time"
    recovered = audio.history()["crash1"]
    assert recovered["status"] == "updated" and recovered["original"] == audio.identity(kept), recovered

print("Audio Languages originals, exclusion and FFmpeg lookup tests passed.")
