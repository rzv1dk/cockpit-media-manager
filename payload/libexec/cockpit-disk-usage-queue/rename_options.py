"""Naming options for Rename: one object with four sections, each checked by its own module.

    technical   rename_tags        which technical details make up {technical}, in what order and style
    characters  rename_chars       how reserved characters are replaced, and the longest name allowed
    subtitles   rename_subtitles   how subtitle sidecars are named (language code, SDH, forced)
    folders     rename_folders     whether videos are moved into Title (Year) and Season folders

Missing sections or settings take their defaults, so settings saved by earlier versions keep
working. The defaults name videos exactly as earlier versions did; subtitles in English are named
as before, and subtitles in other recognised languages now get a language code too."""

import json
from pathlib import Path

import rename_chars
import rename_folders
import rename_subtitles
import rename_tags

MODULES = {"technical": rename_tags, "characters": rename_chars,
           "subtitles": rename_subtitles, "folders": rename_folders}
# Where the Rename page saves its settings (rename-formats.py SETTINGS).
SETTINGS = Path.home() / ".local/state/cockpit-media-rename/formats.json"


def defaults():
    return {name: module.validate({}) for name, module in MODULES.items()}


def validate(raw):
    """Check options from the page or a saved file and return them complete, with defaults filled in."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict) or set(raw) - set(MODULES):
        raise ValueError("Invalid naming options.")
    result = {}
    for name, module in MODULES.items():
        section = raw.get(name) or {}
        if not isinstance(section, dict):
            raise ValueError(f"Invalid {name} options.")
        result[name] = module.validate(section)
    return result


def saved():
    """The options saved on the Rename page (defaults when none are saved or the file can't be read)."""
    try:
        data = json.loads(SETTINGS.read_text())
        return validate(data.get("options") if isinstance(data, dict) else None)
    except (OSError, ValueError):
        return defaults()


def known_keys(raw, defaults_, label):
    """Shared check for a section: no settings the module doesn't know."""
    unknown = set(raw) - set(defaults_)
    if unknown:
        raise ValueError(f"Unknown {label} option: {sorted(unknown)[0]}.")
