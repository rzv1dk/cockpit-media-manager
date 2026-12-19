"""Rename: the {technical} tag and the technical fields ({resolution}, {videoCodec}, ...).

DEFAULTS names the tag exactly as earlier versions did, for example [1080p-AVC-AAC-1.4Mbps]."""

import library_naming as naming

# Template fields this module provides (besides {year}, which comes from the title).
FIELDS = {"technical", "resolution", "videoCodec", "audioCodec", "bitrate"}
DEFAULTS = {}


def validate(raw):
    from rename_options import known_keys
    known_keys(raw, DEFAULTS, "technical tag")
    return {**DEFAULTS, **raw}


def tag(path, size, probe, options):
    """(tag text, {field: value}) for one video. probe is (ffprobe, cwd)."""
    text = naming.technical(path, size, probe)
    resolution, video, audio, bitrate = text[1:-1].split("-", 3)
    return text, {"technical": text, "resolution": resolution, "videoCodec": video,
                  "audioCodec": audio, "bitrate": bitrate}
