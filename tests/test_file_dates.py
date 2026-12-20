#!/usr/bin/python3
"""The "Added" filter's dates: the creation time where the filesystem records one (it survives
renames and modification-time changes), else the modification time; and the allowed choices."""
import ctypes
import os
import sys
import tempfile
import time
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))
import file_dates  # noqa: E402

# statx writes the kernel's whole 256-byte struct: a smaller buffer corrupts memory.
assert ctypes.sizeof(file_dates._Statx) >= 256, ctypes.sizeof(file_dates._Statx)
assert file_dates._Statx.stx_btime.offset == 80

with tempfile.TemporaryDirectory() as folder:
    path = Path(folder) / "video.mkv"
    path.write_bytes(b"x")
    born = file_dates.birth_time(path)
    if born is None:
        print("Note: this filesystem records no creation time, so the modification time is used.")
        os.utime(path, (1000, 1000))
        assert file_dates.added(path) == 1000
    else:
        assert abs(born - time.time()) < 60
        os.utime(path, (1000, 1000))
        moved = path.with_name("Renamed.mkv")
        path.rename(moved)
        assert file_dates.added(moved) == born, "renaming and modification times don't change when a file was added"
        assert file_dates.recent(moved, file_dates.since(7))
        assert not file_dates.recent(moved, born + 1)
    assert file_dates.recent(Path(folder), None), "everything"
    assert file_dates.birth_time(Path(folder) / "missing") is None

for value in (None, "", "all"):
    assert file_dates.days(value) is None
for value in (7, 30, 90, 365):
    assert file_dates.days(value) == value
    assert abs(file_dates.since(value, now=10_000_000) - (10_000_000 - value * 86400)) < 1e-6
for value in (1, "7", True, 7.0, -7):
    try:
        file_dates.days(value)
        raise AssertionError(f"accepted {value!r}")
    except ValueError as error:
        assert "7, 30, 90 or 365" in str(error)
print("File date tests passed.")
