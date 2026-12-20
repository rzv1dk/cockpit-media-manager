#!/usr/bin/python3
"""Rename undo: renames from the Rename page and from a single file's Rename button are listed
under Recent renames and can be undone, only while the files are unchanged and the previous names
are free. Runs offline in a temporary folder with tiny test videos made by FFmpeg."""
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
helpers = root / "payload/libexec/cockpit-disk-usage-queue"
sys.dont_write_bytecode = True

with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    # Every state folder (journals, the applied index, the encode queue) is under this home.
    os.environ["HOME"] = str(base / "home")
    os.environ["XDG_STATE_HOME"] = str(base / "home/.local/state")
    sys.path.insert(0, str(helpers))
    import site_config  # noqa: E402

    films, shows = base / "Films", base / "Series"
    movie_folder = films / "Arrival (2016)"
    movie_folder.mkdir(parents=True)
    (shows / "Severance (2022)/Season 01").mkdir(parents=True)
    site_config._apply(site_config.parse({
        "libraries": [{"name": "Films", "type": "movies", "path": str(films)},
                      {"name": "Series", "type": "tvshows", "path": str(shows)}],
        "downloads": [], "excluded": []}))

    def video(path):
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10",
                        "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", "-c:v", "libx264", "-c:a", "aac", "-y", str(path)],
                       check=True)

    import library_naming as naming  # noqa: E402
    spec = importlib.util.spec_from_file_location("rename_formats", helpers / "rename-formats.py")
    formats = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(formats)
    spec = importlib.util.spec_from_file_location("naming_cli", helpers / "naming.py")
    single = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(single)
    import queue as encode_queue  # noqa: E402
    assert hasattr(encode_queue, "connect"), "imported the standard library queue module instead"

    def call(request):
        with contextlib.redirect_stdout(io.StringIO()):
            return formats.main(request)

    def refused(request, words):
        try:
            call(request)
        except (ValueError, RuntimeError) as error:
            assert words in str(error), str(error)
            return str(error)
        raise AssertionError(f"not refused: {request}")

    def scan_and_apply():
        preview = call({"action": "scan", "formats": formats.DEFAULTS, "libraries": [str(films)]})
        assert len(preview["entries"]) == 1 and preview["entries"][0]["folder"] is None, preview
        result = call({"action": "apply", "revision": preview["revision"], "ids": [preview["entries"][0]["id"]]})
        outcome = result["outcomes"][0]
        assert outcome.get("journal") and outcome["undo"] is True, outcome
        return outcome["journal"], preview["entries"][0]["moves"]

    original = movie_folder / "Arrival.2016.1080p.mkv"
    sidecar = movie_folder / "Arrival.2016.1080p.en.srt"
    video(original)
    sidecar.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n")

    # The shared FFmpeg lookup is used: no fixed /usr/bin path.
    assert formats.ffprobe()[0] and single.ffprobe()[0]
    assert "/usr/bin/ffprobe" not in (helpers / "rename-formats.py").read_text()
    assert "/usr/bin/ffprobe" not in (helpers / "naming.py").read_text()

    # Apply from the Rename page, then undo it.
    ident, moves = scan_and_apply()
    renamed = Path(moves[0][1])
    assert not original.exists() and renamed.exists() and renamed.name.startswith("Arrival (2016) - [")
    assert not sidecar.exists() and Path(moves[1][1]).exists()
    recent = call({"action": "recent"})["renames"]
    assert recent[0]["id"] == ident and recent[0]["status"] == "applied" and recent[0]["origin"] == "batch"
    assert recent[0]["moves"] == moves
    result = call({"action": "undo", "id": ident})
    assert result["restored"] == 2, result
    assert original.exists() and sidecar.exists() and not renamed.exists()
    assert call({"action": "recent"})["renames"][0]["status"] == "undone"
    refused({"action": "undo", "id": ident}, "already undone")

    # Only listed renames can be undone; an id is never a path.
    refused({"action": "undo", "id": "../../etc/passwd"}, "Choose a rename")
    refused({"action": "undo", "id": "rename-doesnotexist"}, "not in Recent renames")

    # A renamed file that changed after the rename is never moved back.
    ident, moves = scan_and_apply()
    renamed = Path(moves[0][1])
    with renamed.open("ab") as handle:
        handle.write(b"changed")
    message = refused({"action": "undo", "id": ident}, "Nothing was changed")
    assert "changed, moved or replaced" in message, message
    assert renamed.exists() and not original.exists()
    assert call({"action": "recent"})["renames"][0]["status"] == "applied"
    # Put it back by hand for the next checks.
    renamed.rename(original)
    Path(moves[1][1]).rename(sidecar)
    video(original)

    # A previous name that is in use again is never overwritten.
    ident, moves = scan_and_apply()
    original.write_bytes(b"someone else's file")
    message = refused({"action": "undo", "id": ident}, "Nothing was changed")
    assert "previous name" in message, message
    assert original.read_bytes() == b"someone else's file" and Path(moves[0][1]).exists()
    original.unlink()

    # An active encode of the renamed video blocks undo.
    with contextlib.closing(encode_queue.connect()) as db, db:
        db.execute("INSERT INTO jobs (path, fingerprint, bitrate, preset, replace_source, status) VALUES (?, '', 1, 'fast', 0, 'queued')",
                   (moves[0][1],))
    refused({"action": "undo", "id": ident}, "encode")
    with contextlib.closing(encode_queue.connect()) as db, db:
        db.execute("DELETE FROM jobs")
    assert call({"action": "undo", "id": ident})["restored"] == 2
    assert original.exists()

    # A missing undo record shows as unavailable and cannot be undone.
    ident, moves = scan_and_apply()
    (naming.journal_folder() / f"{ident}.jsonl").unlink()
    assert call({"action": "recent"})["renames"][0]["status"] == "unavailable"
    refused({"action": "undo", "id": ident}, "no longer exists")
    Path(moves[0][1]).rename(original)
    Path(moves[1][1]).rename(sidecar)

    # An altered undo record can't move files outside the libraries: its root must be in one. Here a file
    # outside every library would be "restored" into the movie folder.
    ident, moves = scan_and_apply()
    journal = naming.journal_folder() / f"{ident}.jsonl"
    genuine = journal.read_text()
    outside = base / "private.txt"
    outside.write_text("not media")
    info = outside.lstat()
    forged = movie_folder / "copied-out.txt"
    journal.write_text(json.dumps({"version": naming.RELOCATE, "root": str(base)}) + "\n" + json.dumps(
        {"moves": [[str(forged), str(outside), [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]]],
         "created": [], "removed": []}) + "\n")
    refused({"action": "undo", "id": ident}, "no longer in an available library")
    assert outside.exists() and not forged.exists(), "nothing outside a library is moved"
    journal.write_text(json.dumps({"version": 1, "root": "/"}) + "\n" + genuine.split("\n", 1)[1])
    refused({"action": "undo", "id": ident}, "no longer in an available library")
    journal.write_text("not json\n")
    refused({"action": "undo", "id": ident}, "could not be read")
    journal.write_text(genuine)
    assert call({"action": "undo", "id": ident})["restored"] == 2 and original.exists() and sidecar.exists()
    outside.unlink()

    # A single file's Rename button adds its rename to the same list, and it undoes the same way.
    fingerprint = ":".join(map(str, encode_queue.encoder.fingerprint(original)))
    # The helper's own process would read the system configuration, so run its main() here.
    title, planned = single.plan(original, None)
    assert title == "Arrival (2016)" and len(planned) == 2
    approval = __import__("hashlib").sha256(json.dumps(
        [[str(m.source), str(m.target), list(m.fingerprint[:2])] for m in planned]).encode()).hexdigest()
    sys.argv = ["naming.py", "apply", str(original), fingerprint, "--approval", approval]
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        single.main()
    reply = json.loads(output.getvalue())
    assert naming.JOURNAL_ID.fullmatch(reply["journal"]) and reply["undo"] is True, reply
    recent = call({"action": "recent"})["renames"]
    assert recent[0]["id"] == reply["journal"] and recent[0]["origin"] == "file"
    assert not original.exists()
    assert call({"action": "undo", "id": reply["journal"]})["restored"] == 2
    assert original.exists() and sidecar.exists()

    # The index keeps only the newest records and survives a damaged file.
    naming.APPLIED_INDEX.write_text("not json")
    assert call({"action": "recent"})["renames"] == []
    for number in range(naming.APPLIED_LIMIT + 5):
        naming.remember_applied(f"/x/rename-test{number}.jsonl", [["/a", "/b"]], "batch")
    records = naming.applied_renames()
    assert len(records) == naming.APPLIED_LIMIT and records[-1]["id"] == f"rename-test{naming.APPLIED_LIMIT + 4}"
    assert len(call({"action": "recent"})["renames"]) == 50

print("Rename undo tests passed.")
