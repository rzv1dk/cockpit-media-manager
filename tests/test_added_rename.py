#!/usr/bin/python3
"""Rename's Added filter: only videos added in the chosen range are checked, their sidecars still
move with them, older videos are counted, and a bad choice is refused. Creation times are stood in
for, since a test can't set them. Runs offline with tiny test videos made by FFmpeg."""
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
    os.environ["XDG_STATE_HOME"] = str(base / "home/.local/state")
    sys.path.insert(0, str(helpers))
    import site_config  # noqa: E402

    films = base / "Films"
    films.mkdir()
    (films / "library.txt").write_text("keeps the library available\n")
    site_config._apply(site_config.parse({
        "libraries": [{"name": "Films", "type": "movies", "path": str(films)}], "downloads": [], "excluded": []}))

    import encoder  # noqa: E402
    import file_dates  # noqa: E402
    import library_naming as naming  # noqa: E402
    spec = importlib.util.spec_from_file_location("rename_formats", helpers / "rename-formats.py")
    formats = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(formats)
    ffmpeg = encoder.ffmpeg_tools()[0]

    def video(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10",
                        "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", "-c:v", "libx264", "-c:a", "aac",
                        "-y", str(path)], check=True)
        return path

    EMBY = []
    naming.emby_items = lambda url, token: iter(EMBY)
    formats.write(formats.SETTINGS, {"embyUrl": "http://127.0.0.1:9", "embyKey": "k" * 32})
    now = time.time()
    BORN = {}
    file_dates.birth_time = lambda path: BORN.get(str(path))

    def movie(name, title, year, age_days):
        path = video(films / name / f"{name}.mkv")
        (path.parent / f"{name}.en.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n")
        EMBY.append({"Type": "Movie", "Id": f"m{len(EMBY)}", "Name": title, "ProductionYear": year, "Path": str(path)})
        BORN[str(path)] = now - age_days * 86400
        os.utime(path, (now, now))  # touched today, but added long ago: the creation time decides
        return path

    fresh = movie("fresh.film", "Fresh Film", 2024, 3)
    month = movie("month.film", "Month Film", 2023, 20)
    old = movie("old.film", "Old Film", 2001, 400)

    def scan(added=None):
        request = {"action": "scan", "formats": formats.DEFAULTS, "libraries": [str(films)]}
        if added is not None:
            request["added"] = added
        with contextlib.redirect_stdout(io.StringIO()):
            return formats.main(request)

    def sources(preview):
        return sorted(Path(entry["source"]).name for entry in preview["entries"])

    everything = scan()
    assert everything["checked"] == 3 and everything["older"] == 0 and everything["added"] is None, everything
    assert sources(everything) == ["fresh.film.mkv", "month.film.mkv", "old.film.mkv"]
    assert sources(scan("all")) == sources(everything)

    week = scan(7)
    assert week["checked"] == 1 and week["older"] == 2 and week["added"] == 7, week
    assert sources(week) == ["fresh.film.mkv"]
    moves = [Path(move[0]).name for move in week["entries"][0]["moves"]]
    assert "fresh.film.en.srt" in moves, "sidecars still move with a recent video"

    assert sources(scan(30)) == ["fresh.film.mkv", "month.film.mkv"]
    assert sources(scan(365)) == ["fresh.film.mkv", "month.film.mkv"]

    # Without a creation time, the modification time is used.
    BORN.pop(str(old))
    os.utime(old, (now - 2 * 86400, now - 2 * 86400))
    assert "old.film.mkv" in sources(scan(7))

    for bad in (14, "7", True, -1):
        try:
            scan(bad)
        except ValueError as error:
            assert "7, 30, 90 or 365" in str(error), str(error)
        else:
            raise AssertionError(f"accepted {bad!r}")
print("Rename Added filter tests passed.")
