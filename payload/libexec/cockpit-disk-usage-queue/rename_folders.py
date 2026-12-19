"""Rename: which folder a renamed video (and its sidecars) ends up in.

DEFAULTS keep every file in its current folder, as earlier versions did."""

DEFAULTS = {}


def validate(raw):
    from rename_options import known_keys
    known_keys(raw, DEFAULTS, "folder")
    return {**DEFAULTS, **raw}


def target_folder(source, root, kind, values, options, clean):
    """The folder the video should be in. clean(text) cleans a folder name like a filename."""
    return source.parent
