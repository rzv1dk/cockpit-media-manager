"""Rename: which folder a renamed video (and its sidecars) ends up in.

With folder organisation turned on, movies go to <library>/<movie folder> and episodes to
<library>/<show folder>/<season folder>, for example "Title (Year)" and "Show (Year)/Season 01".
DEFAULTS keep every file in its current folder, as earlier versions did."""

import os
import re
from string import Formatter

import library_naming as naming
import site_config

DEFAULTS = {
    "enabled": False,
    "movieFolder": "{title} ({year})",
    "showFolder": "{show} ({year})",
    "seasonFolder": "Season {season}",
    "specials": "season",
    "tidy": True,
}
# Fields each folder format may use, and the one each must use.
FIELDS = {
    "movieFolder": ({"title", "year"}, {"title"}),
    "showFolder": ({"show", "year"}, {"show"}),
    "seasonFolder": ({"season", "seasonNumber", "show", "year"}, {"season", "seasonNumber"}),
}
SPECIALS = {"season", "specials"}
SPECIALS_FOLDER = "Specials"
RESERVED = re.compile(r'[/\\:*?"<>|\x00-\x1f]')


def template(text, key):
    """Check one folder format: plain text and known fields only, never a path."""
    allowed, required = FIELDS[key]
    if not isinstance(text, str) or not text.strip() or len(text) > 200:
        raise ValueError("Enter each folder format with 1 to 200 characters.")
    tokens = set()
    try:
        parsed = list(Formatter().parse(text))
    except ValueError:
        raise ValueError(f"The folder format {text!r} has an unmatched brace.") from None
    for literal, field, spec, conversion in parsed:
        if RESERVED.search(literal):
            raise ValueError("Use folder formats without directory separators or reserved characters.")
        if field is not None:
            if field not in allowed or spec or conversion:
                raise ValueError(f"Unsupported folder format field: {{{field}}}.")
            tokens.add(field)
    if not tokens & required:
        need = " or ".join(f"{{{name}}}" for name in sorted(required))
        raise ValueError(f"The folder format {text!r} needs {need}.")
    return text


def validate(raw):
    from rename_options import known_keys
    known_keys(raw, DEFAULTS, "folder")
    result = {**DEFAULTS, **raw}
    for key in ("enabled", "tidy"):
        if not isinstance(result[key], bool):
            raise ValueError(f"Invalid folder option: {key}.")
    for key in FIELDS:
        template(result[key], key)
    if result["specials"] not in SPECIALS:
        raise ValueError("Invalid folder option: specials.")
    return result


def folder_names(kind, values, options, clean):
    """The folder names below the library root, cleaned, for one video's values."""
    fields = {**values}
    if kind == "movies":
        formats = [options["movieFolder"]]
    else:
        season = int(values["season"])
        fields.update(season=f"{season:02d}", seasonNumber=str(season))
        formats = [options["showFolder"]]
        formats.append(SPECIALS_FOLDER if season == 0 and options["specials"] == "specials"
                       else options["seasonFolder"])
    names = []
    for text in formats:
        try:
            name = clean(text.format_map(fields))
        except (KeyError, ValueError):
            raise ValueError("A field used in a folder format could not be verified.") from None
        if not name or name in (".", "..") or name.startswith(".") or RESERVED.search(name):
            raise ValueError("A folder format produced an empty, hidden or invalid folder name.")
        if name.casefold() in naming.EXTRA_FOLDERS and name != SPECIALS_FOLDER:
            raise ValueError(f"The folder name {name} is kept for extras, so it is not used for videos.")
        names.append(name)
    return names


def nearest_existing(path):
    for parent in (path, *path.parents):
        if os.path.lexists(parent):
            return parent
    return path


def target_folder(source, root, kind, values, options, clean):
    """The folder the video should be in. clean(text) cleans a folder name like a filename.
    Refuses (ValueError) a folder that is excluded, a link, a file, in downloads, outside the
    library or on another filesystem. Missing folders are created when the rename is applied."""
    if not options.get("enabled"):
        return source.parent
    folder = root.joinpath(*folder_names(kind, values, options, clean))
    if folder == source.parent:
        return folder
    maximum = os.pathconf(source.parent, "PC_NAME_MAX")
    current = root
    for name in folder.relative_to(root).parts:
        if len(os.fsencode(name)) > maximum:
            raise ValueError("A proposed folder name is too long for this filesystem.")
        parent, current = current, current / name
        if current.is_symlink():
            raise ValueError(f"The folder {current.relative_to(root)} is a link, so nothing is moved into it.")
        if os.path.lexists(current):
            if not current.is_dir():
                raise ValueError(f"A file named {current.relative_to(root)} is in the way of the new folder.")
        elif parent.is_dir():
            # On a case-sensitive filesystem a second folder differing only in capitals would
            # split one title in two: ask for the existing folder to be renamed first.
            clash = next((entry.name for entry in os.scandir(parent)
                          if entry.name != name and entry.name.casefold() == name.casefold()), None)
            if clash:
                raise ValueError(f"A folder named {clash} differs only in capitals from {name}. Rename it first.")
    if (not folder.is_relative_to(root) or folder == root or site_config.is_excluded(folder)
            or naming.ignored(folder) is not None or site_config.in_downloads(folder)):
        raise ValueError("The new folder would be excluded or outside the library.")
    if os.lstat(nearest_existing(folder)).st_dev != os.lstat(source).st_dev:
        raise ValueError("The new folder is on a different filesystem from the video.")
    return folder


def describe(source, moves, root):
    """What the preview says about a folder change, or None when files stay in their folder."""
    if not moves or all(move.source.parent == move.target.parent for move in moves):
        return None
    target = moves[0].target.parent
    relative = lambda path: str(path.relative_to(root)) + "/"  # noqa: E731
    created = []
    for parent in (target, *target.parents):
        if parent == root or os.path.lexists(parent):
            break
        created.insert(0, relative(parent))
    notes = []
    old = source.parent
    if old != root:
        old_top = old.relative_to(root).parts[0]
        new_top = target.relative_to(root).parts[0]
        if old_top != new_top:
            notes.append(f"The current folder {old_top}/ has a different name. Files move into {new_top}/ "
                         "and the two folders are not merged.")
    return {"from": relative(old) if old != root else "", "to": relative(target),
            "create": created, "removes": None, "notes": notes}


def leaves_empty(folder, leaving):
    """True when everything in folder is in leaving (paths that move out)."""
    try:
        return set(folder.iterdir()) <= leaving
    except OSError:
        return False
