"""When a file or folder was added, for the "Added" filter on the scan pages.

"Added" is the creation (birth) time the filesystem records (ext4, XFS, Btrfs and ZFS do). It stays
the same when a file is renamed or moved within a filesystem, unlike the change time, so a file
renamed today isn't shown as newly added. Where the filesystem doesn't record a creation time, the
modification time is used: for downloads that is when they finished, and renaming leaves it alone.

ADDED_DAYS lists the choices: None means everything."""

import ctypes
import os
import time

ADDED_DAYS = (None, 7, 30, 90, 365)
_AT_FDCWD = -100
_AT_SYMLINK_NOFOLLOW = 0x100
_STATX_BTIME = 0x800


class _Timestamp(ctypes.Structure):
    _fields_ = [("tv_sec", ctypes.c_int64), ("tv_nsec", ctypes.c_uint32), ("_pad", ctypes.c_int32)]


class _Statx(ctypes.Structure):
    _fields_ = [("stx_mask", ctypes.c_uint32), ("stx_blksize", ctypes.c_uint32),
                ("stx_attributes", ctypes.c_uint64), ("stx_nlink", ctypes.c_uint32),
                ("stx_uid", ctypes.c_uint32), ("stx_gid", ctypes.c_uint32), ("stx_mode", ctypes.c_uint16),
                ("_pad0", ctypes.c_uint16), ("stx_ino", ctypes.c_uint64), ("stx_size", ctypes.c_uint64),
                ("stx_blocks", ctypes.c_uint64), ("stx_attributes_mask", ctypes.c_uint64),
                ("stx_atime", _Timestamp), ("stx_btime", _Timestamp), ("stx_ctime", _Timestamp),
                ("stx_mtime", _Timestamp),
                # The kernel's struct statx is 256 bytes and statx writes all of it. The spare
                # space here is larger again, so a future kernel can never write past the end.
                ("_spare", ctypes.c_uint64 * 48)]


def _libc_statx():
    try:
        function = ctypes.CDLL(None, use_errno=True).statx
    except (OSError, AttributeError):
        return None
    function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_uint, ctypes.POINTER(_Statx)]
    function.restype = ctypes.c_int
    return function


_statx = _libc_statx()


def birth_time(path):
    """The creation time in seconds, or None where the filesystem or system doesn't give one."""
    if hasattr(os, "statx"):  # Python 3.15 and later
        try:
            result = os.statx(path, os.STATX_BTIME, follow_symlinks=False)
            return result.stx_btime if result.stx_mask & os.STATX_BTIME else None
        except (OSError, AttributeError, TypeError):
            return None
    if _statx is None:
        return None
    buffer = _Statx()
    if _statx(_AT_FDCWD, os.fsencode(path), _AT_SYMLINK_NOFOLLOW, _STATX_BTIME, ctypes.byref(buffer)) != 0:
        return None
    if not buffer.stx_mask & _STATX_BTIME or buffer.stx_btime.tv_sec <= 0:
        return None
    return buffer.stx_btime.tv_sec + buffer.stx_btime.tv_nsec / 1e9


def added(path, info=None):
    """When path was added: its creation time, else its modification time (see the module note).
    info is an os.lstat result for path, when the caller already has one."""
    born = birth_time(path)
    if born is not None:
        return born
    return (info or os.lstat(path)).st_mtime


def days(value):
    """A checked "Added" choice from a request: None (everything) or a number of days."""
    if value in (None, "", "all"):
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value not in ADDED_DAYS:
        raise ValueError("Choose Added within 7, 30, 90 or 365 days, or everything.")
    return value


def since(choice, now=None):
    """The earliest added time a choice allows, or None for everything."""
    choice = days(choice)
    return None if choice is None else (now or time.time()) - choice * 86400


def recent(path, earliest, info=None):
    """Whether path was added at or after earliest (always true when earliest is None)."""
    return earliest is None or added(path, info) >= earliest
