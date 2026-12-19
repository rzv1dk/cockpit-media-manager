"""Rename: the new name of a subtitle or other sidecar that follows its video.

DEFAULTS name sidecars exactly as earlier versions did: English subtitles become
VIDEO.en[.sdh][.forced].ext, everything else keeps its tail after the video's name."""

import library_naming as naming

DEFAULTS = {}


def validate(raw):
    from rename_options import known_keys
    known_keys(raw, DEFAULTS, "subtitle")
    return {**DEFAULTS, **raw}


def name(sidecar, target, prefix, tail, options):
    """The sidecar's new file name (no folder). target is the video's new path."""
    return naming.sidecar_name(sidecar, target, prefix, tail)
