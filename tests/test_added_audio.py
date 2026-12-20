#!/usr/bin/python3
"""Audio Languages "Added" filter: a scan can be limited to videos added in the last 7, 30, 90 or
365 days. Older videos are counted but never probed, each listed video carries its added time, the
choice is saved with the other search settings, and a scan without a choice covers everything.
Runs offline in a temporary folder with tiny test videos made by FFmpeg; creation times are chosen
by replacing file_dates.birth_time."""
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
    import file_dates  # noqa: E402
    import site_config  # noqa: E402

    films = base / "Films"
    site_config._apply(site_config.parse({
        "libraries": [{"name": "Films", "type": "movies", "path": str(films)}], "downloads": [], "excluded": []}))
    spec = importlib.util.spec_from_file_location("audio_languages", helpers / "audio-languages.py")
    audio = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audio)
    audio.STATE = base / "home/state"
    audio.STATE.mkdir(parents=True)

    def video(path):
        path.parent.mkdir(parents=True)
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

    now = time.time()
    ages = {"New (2024)": 2, "Recent (2023)": 40, "Old (2001)": 400}
    born = {}
    for name, age in ages.items():
        path = films / name / f"{name}.mkv"
        video(path)
        born[str(path)] = now - age * 86400
    new, recent, old = (str(films / name / f"{name}.mkv") for name in ages)

    # Chosen creation times; the real function is used for anything else.
    real_birth = file_dates.birth_time
    file_dates.birth_time = lambda path: born.get(str(path)) or real_birth(path)
    probed = []
    real_probe = audio.probe

    def probe(path, quick=False):
        probed.append(str(path))
        return real_probe(path, quick)
    audio.probe = probe

    def scan(**extra):
        probed.clear()
        result = call({"action": "scan", "folders": [str(films)], "keep": "English", **extra})
        return result, sorted(entry["path"] for entry in result["entries"])

    # Without a choice (as before this filter), and with "all", everything is scanned.
    for extra in ({}, {"added": "all"}, {"added": None}):
        result, paths = scan(**extra)
        assert paths == sorted([new, recent, old]), result
        assert result["checked"] == 3 and result["older"] == 0 and result["added"] is None, result
    # Each listed video carries when it was added (its creation time), for the page to show.
    assert {entry["path"]: entry["added"] for entry in result["entries"]} == born, result["entries"]

    # A range lists only videos added within it; older ones are counted and never probed.
    for days, expected in ((7, [new]), (30, [new]), (90, [new, recent]), (365, [new, recent])):
        result, paths = scan(added=days)
        assert paths == sorted(expected), (days, paths)
        assert result["added"] == days and result["checked"] == len(expected), result
        assert result["older"] == 3 - len(expected), result
        assert sorted(probed) == sorted(expected), (days, probed)
        assert all(entry["added"] == born[entry["path"]] for entry in result["entries"])
        assert result["errors"] == 0, result

    # Only the listed choices are accepted.
    for value in (5, "7", True, 7.5):
        refused({"action": "scan", "folders": [str(films)], "keep": "English", "added": value}, "7, 30, 90 or 365")

    # Where the disk records no creation time, the modification time is used.
    file_dates.birth_time = lambda path: None
    for path, when in born.items():
        os.utime(path, (when, when))
    result, paths = scan(added=30)
    assert paths == [new] and result["older"] == 2, result
    assert abs(result["entries"][0]["added"] - born[new]) < 1, result
    file_dates.birth_time = lambda path: born.get(str(path)) or real_birth(path)

    # Renaming keeps the creation time, so a renamed old video stays old.
    moved = films / "Old (2001)/Old (2001) renamed.mkv"
    os.rename(old, moved)
    born[str(moved)] = born.pop(old)
    result, paths = scan(added=7)
    assert paths == [new] and result["older"] == 2, result

    # The choice is saved with the other search settings and comes back with them.
    saved = call({"action": "save", "folders": [str(films)], "keep": "English", "added": 90})
    assert saved["added"] == 90, saved
    assert call({"action": "settings"})["added"] == 90
    saved = call({"action": "save", "folders": [str(films)], "keep": "English", "added": "all"})
    assert call({"action": "settings"})["added"] is None, saved
    refused({"action": "save", "folders": [str(films)], "keep": "English", "added": 14}, "7, 30, 90 or 365")

    # The page offers the same choices the helper accepts, Everything first and chosen by default.
    page = (root / "payload/cockpit-media-manager/audio-languages.html").read_text()
    for value, label in (("all", "Everything"), ("7", "Last 7 days"), ("30", "Last 30 days"),
                         ("90", "Last 90 days"), ("365", "Last year")):
        assert f'<option value="{value}"' in page and f">{label}</option>" in page, label
    assert '<option value="all" selected>Everything</option>' in page
    assert sorted(int(days) for days in file_dates.ADDED_DAYS if days) == [7, 30, 90, 365]

print("Audio Languages Added filter tests passed.")
