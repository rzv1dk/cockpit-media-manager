"""Applying renames and undoing them: no-replace moves, rollback, undo journals, moves into folders and the
Rename page's list of applied renames. Other modules use it through library_naming."""

import ctypes
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time

from naming_core import (
    RELEASE_ARCHIVE, Move, ignored, file_fingerprint, release_season, layout_fingerprint, release_leftover)


def folder_fingerprint(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"expected a directory: {path}")
    return info.st_dev, info.st_ino, info.st_mtime_ns


def fingerprint_for(recorded):
    return {2: layout_fingerprint, 3: folder_fingerprint, 5: file_fingerprint}[len(recorded)]


def apply_group(moves, rename):
    for move in moves:
        for directory in (move.source.parent, move.target.parent):
            if excluded := ignored(directory):
                raise ValueError(f"excluded by {excluded}")
        fingerprint = fingerprint_for(move.fingerprint)
        if fingerprint(move.source) != move.fingerprint:
            raise ValueError(f"file changed since it was probed: {move.source}")
    completed = []
    try:
        for move in moves:
            for directory in (move.source.parent, move.target.parent):
                if excluded := ignored(directory):
                    raise ValueError(f"excluded by {excluded}")
            if len(move.fingerprint) == 2:
                if ignored(move.source) or not all(release_leftover(path) for path in move.source.iterdir()):
                    raise ValueError(f"release folder contents changed: {move.source}")
            rename(move.source, move.target)
            completed.append(move)
    except BaseException:
        rollback_failed = False
        for move in reversed(completed):
            try:
                rename(move.target, move.source)
            except OSError as exc:
                print(f"ROLLBACK FAILED {move.target} -> {move.source}: {exc}", file=sys.stderr)
                rollback_failed = True
        if rollback_failed:
            raise RuntimeError("manual recovery required")
        raise


def no_replace_renamer():
    renameat2 = ctypes.CDLL(None, use_errno=True).renameat2
    renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    renameat2.restype = ctypes.c_int

    def rename(source, target):
        # Linux AT_FDCWD and RENAME_NOREPLACE: fail atomically if the target appeared.
        if renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1):
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), str(source), None, str(target))

    return rename


# The Rename page's list of applied renames (oldest first), each named by its undo journal.
APPLIED_INDEX = Path.home() / ".local/state/cockpit-media-rename/applied.json"
APPLIED_LIMIT = 200
JOURNAL_ID = re.compile(r"rename-[a-z0-9_]{1,64}")


def journal_folder():
    """Where undo journals are kept when no journal path is given."""
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "media-rename"


def applied_renames(change=None):
    """The index of applied renames. With change, call change(records) under the index lock,
    keep the newest APPLIED_LIMIT records and save them; return what change returned."""
    APPLIED_INDEX.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (APPLIED_INDEX.parent / "applied.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            records = json.loads(APPLIED_INDEX.read_text())
        except (FileNotFoundError, ValueError):
            records = []
        if not isinstance(records, list):
            records = []
        records = [row for row in records if isinstance(row, dict) and JOURNAL_ID.fullmatch(str(row.get("id")))]
        if change is None:
            return records
        result = change(records)
        with tempfile.NamedTemporaryFile(mode="w", dir=APPLIED_INDEX.parent, prefix=".applied-",
                                         delete=False) as output:
            try:
                json.dump(records[-APPLIED_LIMIT:], output)
                output.flush()
                os.fsync(output.fileno())
                output.close()
                os.replace(output.name, APPLIED_INDEX)
            finally:
                Path(output.name).unlink(missing_ok=True)
        return result


def remember_applied(journal, moves, origin):
    """List an applied rename on the Rename page so it can be undone there. Returns False if the
    list could not be saved; the rename stands and its journal still allows undo with --undo."""
    entry = {"id": Path(journal).stem, "at": int(time.time()), "origin": origin, "status": "applied",
             "moves": [[str(move[0]), str(move[1])] for move in moves]}
    try:
        applied_renames(lambda records: records.append(entry))
        return True
    except OSError:
        return False


def open_journal(root, requested, version=1):
    if requested:
        path = requested.absolute()
        if path.resolve().is_relative_to(root.resolve()):
            raise ValueError("store the undo journal outside the media scan root")
        handle = open(path, "x", opener=lambda name, flags: os.open(name, flags, 0o600))
    else:
        state = journal_folder()
        if state.resolve().is_relative_to(root.resolve()):
            raise ValueError("store the undo journal outside the media scan root using --journal")
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(mode="w", prefix="rename-", suffix=".jsonl",
                                             dir=state, delete=False)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        write_journal(handle, {"version": version, "root": str(root)})
        fd = os.open(Path(handle.name).parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return handle
    except BaseException:
        handle.close()
        raise


def write_journal(handle, record):
    handle.write(json.dumps(record) + "\n")
    handle.flush()
    os.fsync(handle.fileno())


# Journal version 4: a video and its sidecars moved between folders inside the library root
# (the journal's root). Each line is {"moves": [[old, new, fingerprint], ...], "created": [folder, ...],
# "removed": [[folder, [mode, uid, gid]], ...]}: the folders made for the moves (outermost first) and
# the folders the moves left empty and that were removed (deepest first). Versions 1 to 3 are unchanged.
RELOCATE = 4


def folder_owner(path):
    info = path.lstat()
    return [stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid]


def make_folder(path, owner):
    """Create one folder with the given [mode, uid, gid]; the owner is kept only where allowed."""
    mode, uid, gid = owner
    os.mkdir(path, 0o700)
    try:
        os.chmod(path, mode)
        try:
            os.chown(path, uid, gid)
        except PermissionError:
            pass
    except BaseException:
        os.rmdir(path)
        raise


def missing_folders(folders, root):
    """Folders strictly below root that do not exist yet, outermost first."""
    result = []
    for folder in folders:
        if folder == root or not folder.is_relative_to(root):
            raise ValueError(f"folder outside the media root: {folder}")
        chain = []
        for parent in (folder, *folder.parents):
            if parent == root or os.path.lexists(parent):
                break
            chain.insert(0, parent)
        result.extend(item for item in chain if item not in result)
    return result


def emptied_folders(moves, root):
    """Folders that hold nothing once moves are done, deepest first: the source folders and then
    their parents, never the root, a link, a mount point or a folder that a file moves into."""
    keep = {parent for move in moves for parent in (move.target.parent, *move.target.parent.parents)}
    gone = {move.source for move in moves}
    removed = []
    for folder in sorted({move.source.parent for move in moves}, key=lambda path: len(path.parts), reverse=True):
        while (folder != root and folder.is_relative_to(root) and folder not in keep and folder not in removed
               and not folder.is_symlink() and folder.is_dir() and not folder.is_mount() and ignored(folder) is None):
            try:
                if not set(folder.iterdir()) <= gone:
                    break
            except OSError:
                break
            removed.append(folder)
            gone.add(folder)
            folder = folder.parent
    return removed


def apply_relocation(handle, moves, root, rename, tidy):
    """Apply one video's moves between folders inside root as a version 4 journal line: create
    the missing target folders, move the files without replacing anything, then (with tidy) remove
    the folders the moves left empty. Everything is journalled first, so undo can reverse it."""
    created = missing_folders(dict.fromkeys(move.target.parent for move in moves), root)
    removed = emptied_folders(moves, root) if tidy else []
    write_journal(handle, {"moves": [[str(move.source), str(move.target), list(move.fingerprint)] for move in moves],
                           "created": [str(folder) for folder in created],
                           "removed": [[str(folder), folder_owner(folder)] for folder in removed]})
    owner = folder_owner(moves[0].source.parent)
    made = []
    try:
        for folder in created:
            make_folder(folder, owner)
            made.append(folder)
        apply_group(moves, rename)
    except BaseException:
        for folder in reversed(made):
            try:
                os.rmdir(folder)
            except OSError:
                pass
        raise
    for folder in removed:
        try:
            os.rmdir(folder)
        except OSError:
            pass  # Something arrived since the check: the folder stays.
    return created, removed


def relocation_entry(record, root):
    """Split and type-check one version 4 journal line."""
    def inside(path):
        return (isinstance(path, str) and Path(path).is_absolute() and Path(path).is_relative_to(root)
                and Path(path) != root and ".." not in Path(path).parts)
    if (not isinstance(record, dict) or set(record) != {"moves", "created", "removed"}
            or not isinstance(record["moves"], list) or not isinstance(record["created"], list)
            or not isinstance(record["removed"], list)
            or not all(inside(folder) for folder in record["created"])
            or not all(isinstance(item, list) and len(item) == 2 and inside(item[0]) and isinstance(item[1], list)
                       and len(item[1]) == 3 and all(type(value) is int and value >= 0 for value in item[1])
                       for item in record["removed"])):
        raise ValueError("invalid folder move entry in journal")
    return (record["moves"], [Path(folder) for folder in record["created"]],
            [(Path(folder), tuple(owner)) for folder, owner in record["removed"]])


def check_relocation(group, created, removed):
    """Version 4 groups move regular files only; every folder made holds a moved file, every
    folder removed held one, and no file moved into a folder that was removed."""
    if (any(len(fp) != 5 for _, _, fp in group)
            or any(not any(new.parent.is_relative_to(folder) for _, new, _ in group) for folder in created)
            or any(not any(old.parent.is_relative_to(folder) for old, _, _ in group)
                   or any(new.is_relative_to(folder) for _, new, _ in group) for folder, _ in removed)):
        raise ValueError("invalid folder move entry in journal")


def undo_relocation(moves, created, removed, rename):
    """Reverse a version 4 group: recreate the removed folders, move the files back, then remove
    the folders the rename made. Refuses (ValueError) before changing anything if a removed
    folder's name is taken by something else, or a folder the rename made now holds other files."""
    remake = []
    for folder, owner in reversed(removed):
        if os.path.lexists(folder):
            if folder.is_symlink() or not folder.is_dir():
                raise ValueError(f"original path is occupied: {folder}")
        else:
            remake.append((folder, owner))
    leaving = {move.source for move in moves}
    clear = []
    for folder in sorted(created, key=lambda path: len(path.parts), reverse=True):
        if not os.path.lexists(folder):
            continue
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError(f"created folder was replaced: {folder}")
        others = sorted(set(folder.iterdir()) - leaving)
        if others:
            raise ValueError(f"a folder this rename created now holds other files: {others[0]}")
        leaving.add(folder)
        clear.append(folder)
    if rename is None:
        return
    made = []
    try:
        for folder, owner in remake:
            make_folder(folder, owner)
            made.append(folder)
        apply_group(moves, rename)
    except BaseException:
        for folder in reversed(made):
            try:
                os.rmdir(folder)
            except OSError:
                pass
        raise
    for folder in clear:
        try:
            os.rmdir(folder)
        except OSError:
            pass


def undo(journal, apply):
    with journal.open() as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        header = json.loads(handle.readline())
        root = Path(header["root"])
        if header["version"] not in (1, 2, 3, RELOCATE) or not root.is_absolute() or not root.is_dir():
            raise ValueError("unsupported journal or media root unavailable")
        groups = []
        for line in handle:
            # A crash may leave an incomplete final write; no rename starts until it is synced.
            if not line.endswith("\n"):
                break
            group = []
            entries, created, removed = json.loads(line), [], []
            if header["version"] == RELOCATE:
                entries, created, removed = relocation_entry(entries, root)
            elif not isinstance(entries, list):
                raise ValueError("invalid rename entry in journal")
            for old, new, fingerprint in entries:
                original, renamed = Path(old), Path(new)
                if (not original.is_relative_to(root) or not renamed.is_relative_to(root)
                        or ".." in (*original.parts, *renamed.parts) or original == renamed
                         or len(fingerprint) not in (2, 3, 5)
                        or (header["version"] == 1 and
                            (original.parent != renamed.parent or len(fingerprint) != 5))):
                    raise ValueError("invalid rename entry in journal")
                group.append((original, renamed, tuple(fingerprint)))
            if not group:
                raise ValueError("empty rename group in journal")
            if header["version"] == RELOCATE:
                check_relocation(group, created, removed)
            elif header["version"] == 3:
                if len(group) != 1 or any(
                    old.parent != root or new.parent != root or len(fp) != 3
                    for old, new, fp in group
                ):
                    raise ValueError("invalid folder rename entry in journal")
            elif len(group[-1][2]) == 2:
                directory, archived, _ = group[-1]
                if (release_season(directory) is None or archived.parent != root / RELEASE_ARCHIVE
                        or any(old.parent != directory or new.parent != directory.parent or len(fp) != 5
                               for old, new, fp in group[:-1])):
                    raise ValueError("invalid release folder entry in journal")
            elif any(old.parent != new.parent or len(fp) != 5 for old, new, fp in group):
                raise ValueError("invalid in-place rename entry in journal")
            groups.append((group, created, removed))

        rename = no_replace_renamer() if apply else None
        restored = 0
        blocked = 0
        already = 0
        for group, created, removed in reversed(groups):
            moves = []
            try:
                if excluded := ignored(group[0][0].parent):
                    raise ValueError(f"excluded by {excluded}")
                for original, renamed, recorded in reversed(group):
                    fingerprint = fingerprint_for(recorded)
                    if os.path.lexists(original):
                        if not os.path.lexists(renamed) and fingerprint(original)[:4] == recorded[:4]:
                            continue
                        raise ValueError(f"original path is occupied: {original}")
                    if ignored(renamed.parent):
                        raise ValueError(f"excluded path: {renamed}")
                    current = fingerprint(renamed)
                    if len(recorded) == 2 and (ignored(renamed) or
                            not all(release_leftover(path) for path in renamed.iterdir())):
                        raise ValueError(f"archived release folder contents changed: {renamed}")
                    # Renaming changes ctime, but preserves device, inode, size, and mtime.
                    if current[:4] != recorded[:4]:
                        raise ValueError(f"renamed file changed: {renamed}")
                    moves.append(Move(renamed, original, current))
                if not moves:
                    already += 1
                    continue
                if created or removed:
                    undo_relocation(moves, created, removed, rename)
                elif rename:
                    apply_group(moves, rename)
            except (OSError, ValueError) as exc:
                print(f"BLOCKED {group[0][0]}: {exc}", file=sys.stderr)
                blocked += 1
                continue
            for move in moves:
                print(f"{'RESTORED' if apply else 'WOULD RESTORE'} {move.source} -> {move.target}", flush=True)
            restored += len(moves)
        print(f"{restored} item(s) {'restored' if apply else 'would be restored'}; "
              f"{already} group(s) already at original names; {blocked} blocked.")
        return int(bool(blocked))


def rename_folder(root, name, apply, journal_path):
    if not name.strip() or name in {".", ".."} or "/" in name or "\0" in name:
        raise ValueError("provide a single new folder name")
    if root.is_mount() or ignored(root):
        raise ValueError(f"excluded folder: {root}")
    target = root.with_name(name)
    if os.path.lexists(target):
        raise ValueError(f"destination already exists: {target}")
    fingerprint = folder_fingerprint(root)
    if apply:
        rename = no_replace_renamer()
        with open_journal(root.parent, journal_path, version=3) as journal:
            print(f"Undo journal: {journal.name}", flush=True)
            write_journal(journal, [[str(root), str(target), fingerprint]])
            apply_group([Move(root, target, fingerprint)], rename)
    print(f"{'RENAMED' if apply else 'WOULD RENAME'} {root} -> {target}")
