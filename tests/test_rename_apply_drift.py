#!/usr/bin/python3
"""Applying a reviewed rename when files changed in small ways after the scan. The names reviewed
are what counts: a permission or owner change, a sidecar rewritten (Emby refreshing an NFO) or a
thumbnail added (it follows its video) don't stop the rename, and undo still works. A video
replaced by another file, or a name that would now be different, is refused with the reason.
Runs offline with tiny test videos made by FFmpeg."""
import contextlib
import importlib.util
import io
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
    os.environ["HOME"] = str(base / "home")
    os.environ["XDG_STATE_HOME"] = str(base / "home/.local/state")
    sys.path.insert(0, str(helpers))
    import site_config  # noqa: E402

    films = base / "Films"
    films.mkdir()
    (films / "library.txt").write_text("keeps the library available\n")
    site_config._apply(site_config.parse({
        "libraries": [{"name": "Films", "type": "movies", "path": str(films)}], "downloads": [], "excluded": []}))
    import encoder  # noqa: E402
    import library_naming as naming  # noqa: E402
    spec = importlib.util.spec_from_file_location("rename_formats", helpers / "rename-formats.py")
    formats = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(formats)
    ffmpeg = encoder.ffmpeg_tools()[0]

    def encode(path, size="320x240"):
        subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc=size={size}:rate=10",
                        "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", "-c:v", "libx264", "-c:a", "aac",
                        "-y", str(path)], check=True)

    EMBY = []
    naming.emby_items = lambda url, token: iter(EMBY)
    formats.write(formats.SETTINGS, {"embyUrl": "http://127.0.0.1:9", "embyKey": "k" * 32})

    def movie(stem, title):
        folder = films / stem
        folder.mkdir()
        video = folder / f"{stem}.mkv"
        encode(video)
        (folder / f"{stem}.en.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n")
        (folder / f"{stem}.nfo").write_text("<movie/>\n")
        EMBY.append({"Type": "Movie", "Id": stem, "Name": title, "ProductionYear": 2001, "Path": str(video)})
        return video

    def call(request):
        with contextlib.redirect_stdout(io.StringIO()):
            return formats.main(request)

    def outcomes(change):
        preview = call({"action": "scan", "formats": formats.DEFAULTS, "libraries": [str(films)]})
        change()
        result = call({"action": "apply", "revision": preview["revision"], "ids": [e["id"] for e in preview["entries"]]})
        return {Path(next(e for e in preview["entries"] if e["id"] == o["id"])["source"]).stem: o
                for o in result["outcomes"]}

    chmod = movie("chmod.film", "Permissions Film")
    rewrite = movie("rewrite.film", "Rewritten Film")
    thumb = movie("thumb.film", "Thumb Film")
    gone = movie("gone.film", "Gone Film")
    replaced = movie("replaced.film", "Replaced Film")
    reshaped = movie("reshaped.film", "Reshaped Film")

    def change():
        for path in chmod.parent.iterdir():
            os.chmod(path, 0o640)  # only the change time moves
        (rewrite.parent / "rewrite.film.nfo").write_text("<movie><title>Refreshed</title></movie>\n")
        (thumb.parent / "thumb.film-thumb.jpg").write_bytes(b"\xff\xd8thumbnail")
        (gone.parent / "gone.film.en.srt").unlink()
        spare = replaced.with_name("spare.mkv")
        encode(spare)
        os.replace(spare, replaced)  # a different file under the same name
        encode(reshaped, "640x480")  # same file, rewritten: its technical details and name change

    results = outcomes(change)
    for stem in ("chmod.film", "rewrite.film", "thumb.film", "gone.film"):
        assert results[stem].get("journal"), (stem, results[stem])
    assert "note" not in results["chmod.film"] and "note" not in results["rewrite.film"]
    assert results["thumb.film"]["note"] == "Also renamed 1 file added since the scan: thumb.film-thumb.jpg.", results["thumb.film"]
    assert results["gone.film"]["note"] == "1 file in the preview had gone: gone.film.en.srt.", results["gone.film"]
    renamed = sorted(path.name for path in thumb.parent.iterdir())
    assert any(name.startswith("Thumb Film (2001)") and name.endswith("-thumb.jpg") for name in renamed), renamed
    assert not any(name.startswith("thumb.film") for name in renamed), "the new thumbnail followed its video"
    assert "replaced by another file" in results["replaced.film"]["error"], results["replaced.film"]
    assert "would now be named" in results["reshaped.film"]["error"], results["reshaped.film"]
    assert replaced.exists() and reshaped.exists(), "refused renames change nothing"

    # Undo works after a rename applied over drifted files, and puts the new thumbnail back too.
    assert call({"action": "undo", "id": results["chmod.film"]["journal"]})["restored"] == 3
    assert chmod.exists()
    assert call({"action": "undo", "id": results["thumb.film"]["journal"]})["restored"] == 4
    assert (thumb.parent / "thumb.film-thumb.jpg").exists() and thumb.exists()
print("Rename apply drift tests passed.")
