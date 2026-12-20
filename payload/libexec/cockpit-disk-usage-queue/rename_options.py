"""Naming options for Rename: one object with three sections, each checked by its own module.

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

MODULES = {"characters": rename_chars, "subtitles": rename_subtitles, "folders": rename_folders}
# Earlier versions had a "technical" section (the combined technical tag). Technical details are
# now separate template fields (rename_tags), so a saved "technical" section is accepted and only
# used to convert saved templates (see templates()).
RETIRED = {"technical"}
TEMPLATES = {
    "movies": "{title} ({year}) - " + rename_tags.LEGACY,
    "tvshows": "{show} ({year}) - {episodeCode} - {episodeTitle} - " + rename_tags.LEGACY,
}
# Where the Rename page saves its settings (rename-formats.py SETTINGS).
SETTINGS = Path.home() / ".local/state/cockpit-media-rename/formats.json"


def defaults():
    return {name: module.validate({}) for name, module in MODULES.items()}


def validate(raw):
    """Check options from the page or a saved file and return them complete, with defaults filled in."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict) or set(raw) - set(MODULES) - RETIRED:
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


def templates(saved_formats=None, saved_options=None):
    """The movie and TV filename templates, with {technical} from earlier versions replaced by the
    separate fields it stood for (using that version's saved Technical tag options)."""
    if saved_formats is None and saved_options is None:
        try:
            data = json.loads(SETTINGS.read_text())
        except (OSError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        saved_formats, saved_options = data.get("formats"), data.get("options")
    formats = saved_formats if isinstance(saved_formats, dict) else {}
    technical = saved_options.get("technical") if isinstance(saved_options, dict) else None
    result = {}
    for kind, default in TEMPLATES.items():
        template = formats.get(kind)
        result[kind] = rename_tags.migrate(template, technical) if isinstance(template, str) and template.strip() else default
    return result


def known_keys(raw, defaults_, label):
    """Shared check for a section: no settings the module doesn't know."""
    unknown = set(raw) - set(defaults_)
    if unknown:
        raise ValueError(f"Unknown {label} option: {sorted(unknown)[0]}.")
