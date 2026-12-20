#!/usr/bin/python3
"""Offline tests for the Encode scan's "Added" filter: only files added within the chosen range are
listed, creation time wins over modification time, duplicate groups are kept when any version is
recent, and the choice is checked. Creation times can't be set, so birth_time is replaced."""
import contextlib
import io
import json
import os
import sys
import tempfile
import time
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))
import file_dates  # noqa: E402
import media  # noqa: E402
import site_config  # noqa: E402
import scan  # noqa: E402

DAY = 86400
now = time.time()
births = {}
file_dates.birth_time = lambda path: births.get(str(path))
media.inspect = lambda path: {"codec": "hevc", "hdr": "HDR10"} if Path(path).suffix == ".mkv" else None


def listed(folder, **filters):
    return sorted(Path(row["path"]).name for row in scan.scan([str(folder)], 100, "size", filters)["files"])


def make(path, age_days, size=10):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    os.utime(path, (now - age_days * DAY, now - age_days * DAY))
    return path


with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    films, downloads = base / "Films", base / "incoming"
    site_config._apply(site_config.parse({
        "libraries": [{"name": "Films", "type": "movies", "path": str(films)}],
        "downloads": [str(downloads)], "excluded": [], "encodedFolder": None}))
    old = make(films / "Old (2001)" / "Old (2001).mkv", 400, 40)
    season = make(films / "Middle (2002)" / "Middle (2002).mkv", 40, 30)
    fresh = make(films / "Fresh (2003)" / "Fresh (2003).mkv", 2, 20)
    notes = make(films / "Fresh (2003)" / "notes.txt", 3)

    # Without a choice, or with "all", everything is listed as before, and no dates are checked.
    calls = []
    original_recent = file_dates.recent
    file_dates.recent = lambda *args: calls.append(args) or original_recent(*args)
    everything = ["Fresh (2003).mkv", "Middle (2002).mkv", "Old (2001).mkv", "notes.txt"]
    assert listed(films) == everything
    assert listed(films, added=None) == everything
    assert listed(films, added="all") == everything
    assert calls == [], "the Added check only runs when a range is chosen"

    # Each range lists only files added within it (modification time where no creation time).
    assert listed(films, added=7) == ["Fresh (2003).mkv", "notes.txt"]
    assert calls and all(len(args) == 3 and isinstance(args[2], os.stat_result) for args in calls), \
        "the scan passes the stat result it already has"
    file_dates.recent = original_recent
    assert listed(films, added=30) == ["Fresh (2003).mkv", "notes.txt"]
    assert listed(films, added=90) == ["Fresh (2003).mkv", "Middle (2002).mkv", "notes.txt"]
    assert listed(films, added=365) == ["Fresh (2003).mkv", "Middle (2002).mkv", "notes.txt"]
    assert listed(films, added=30, extensions="mkv") == ["Fresh (2003).mkv"], "other filters still apply"

    # Results carry when each file was added, for the page's Added column.
    rows = {Path(row["path"]).name: row for row in scan.scan([str(films)], 100, "size", {})["files"]}
    assert abs(rows["Old (2001).mkv"]["added"] - (now - 400 * DAY)) < 1

    # The creation time wins: a file renamed or touched today but created long ago is not new,
    # and one copied in today with an old modification time is.
    births[str(fresh)] = now - 200 * DAY
    births[str(old)] = now - 1 * DAY
    assert listed(films, added=7) == ["Old (2001).mkv", "notes.txt"]
    assert listed(films, added=365) == everything
    rows = {Path(row["path"]).name: row for row in scan.scan([str(films)], 100, "size", {"added": 7})["files"]}
    assert rows["Old (2001).mkv"]["added"] == births[str(old)]
    births.clear()

    # The HDR view probes only files in the range.
    probed = []
    media.inspect = lambda path: probed.append(Path(path).name) or {"codec": "hevc", "hdr": "HDR10"}
    assert listed(films, view="hdr", added=7) == ["Fresh (2003).mkv"]
    assert probed == ["Fresh (2003).mkv"], probed

    # Downloads: only recent downloads.
    make(downloads / "Fresh.2003.1080p.mkv", 1, 5)
    make(downloads / "Stale.1999.1080p.mkv", 100, 5)
    assert listed(base, view="downloads", added=30) == ["Fresh.2003.1080p.mkv"]
    assert listed(base, view="downloads") == ["Fresh.2003.1080p.mkv", "Stale.1999.1080p.mkv"]

    # Possible duplicates: a group is listed when any version is in the range, with its older
    # versions alongside so they can be compared; groups with no recent version are left out.
    make(films / "Old (2001)" / "Old.2001.2160p.mkv", 1, 50)
    make(films / "Middle (2002)" / "Middle.2002.720p.mkv", 60, 5)

    def groups(**filters):
        report = scan.scan([str(films)], 100, "size", {"view": "duplicates", **filters})
        return {group["title"]: sorted(Path(row["path"]).name for row in group["files"])
                for group in report["comparisons"]}, report["matched"]

    assert groups() == ({"Old (2001)": ["Old (2001).mkv", "Old.2001.2160p.mkv"],
                         "Middle (2002)": ["Middle (2002).mkv", "Middle.2002.720p.mkv"]}, 2)
    assert groups(added=7) == ({"Old (2001)": ["Old (2001).mkv", "Old.2001.2160p.mkv"]}, 1)
    assert groups(added=90)[1] == 2

    # Only the listed choices are accepted.
    for value in ("7", 14, True, -30):
        try:
            scan.scan([str(films)], 10, "size", {"added": value})
            raise AssertionError(f"accepted {value!r}")
        except ValueError as error:
            assert "7, 30, 90 or 365" in str(error)

    # The command line takes the choice in --filters, as the page sends it.
    def command(filters):
        sys.argv = ["scan", "100", "size", "--filters", json.dumps(filters), "--", str(films)]
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            try:
                scan.main()
            except SystemExit as exit:
                return exit.code, None
        return 0, json.loads(output.getvalue())

    code, report = command({"view": "all", "added": 7})
    assert code == 0 and sorted(Path(row["path"]).name for row in report["files"]) == \
        ["Fresh (2003).mkv", "Old.2001.2160p.mkv", "notes.txt"], report
    code, report = command({"view": "all", "added": None})
    assert code == 0 and len(report["files"]) == 6
    assert command({"added": 10})[0] == 1, "an unlisted range is refused"
print("Encode Added filter tests passed.")
