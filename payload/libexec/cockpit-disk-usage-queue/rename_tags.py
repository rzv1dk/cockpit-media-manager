"""Rename: the {technical} tag and the technical fields ({resolution}, {videoCodec}, ...).

The tag is built from parts chosen and ordered on the Rename page, for example
[2160p-HEVC-DV-TrueHD Atmos-7.1-18.2Mbps]. Options:

    parts            which details make up the tag, in order: resolution, hdr, videoCodec,
                     audioCodec, audioChannels, bitrate (at least one, each once)
    hdrStyle         "codec": " HDR" or " HLG" added to the video codec, as earlier versions did
                     "part": the HDR type (HDR10, HDR10+, DV, HLG) as its own part, where "hdr"
                     is in parts; left out for SDR files
                     "off": HDR not shown
    audioDetail      false: the audio codec only (DTS, TrueHD); true: also DTS-HD MA, DTS-X,
                     DTS-HD HRA, DTS-ES and Atmos when FFprobe reports them
    resolutionStyle  "1080p": the standard height; "4K": 2160p shown as 4K
    bitrateUnit      "Mbps": megabits per second, one decimal; "kbps": whole kilobits per second
    brackets         "[]", "()", "{}" or "" (no brackets)
    separator        "-", " ", ".", "_" or " - "

DEFAULTS name the tag exactly as earlier versions did, for example [1080p-AVC-AAC-1.4Mbps].
matches() recognises a tag built with given options, for example at the end of an earlier name.

The template fields follow the same options, so {videoCodec} is "HEVC HDR" with the "codec"
HDR style. {hdr} is the HDR type, or "SDR" for files without HDR: a field can't be empty (the
file would be refused as unverified), and "SDR" is accurate and reads naturally in a name."""

import re

import library_naming as naming

PARTS = ("resolution", "hdr", "videoCodec", "audioCodec", "audioChannels", "bitrate")
# Template fields this module provides (besides {year}, which comes from the title).
FIELDS = {"technical", *PARTS}
DEFAULTS = {
    "parts": ["resolution", "videoCodec", "audioCodec", "bitrate"],
    "hdrStyle": "codec",
    "audioDetail": False,
    "resolutionStyle": "1080p",
    "bitrateUnit": "Mbps",
    "brackets": "[]",
    "separator": "-",
}
CHOICES = {
    "hdrStyle": ("codec", "part", "off"),
    "resolutionStyle": ("1080p", "4K"),
    "bitrateUnit": ("Mbps", "kbps"),
    "brackets": ("[]", "()", "{}", ""),
    "separator": ("-", " ", ".", "_", " - "),
}
NAMES = {"hdrStyle": "HDR style", "resolutionStyle": "resolution style", "bitrateUnit": "bitrate unit",
         "brackets": "brackets", "separator": "separator"}
# Added to the video codec with the "codec" HDR style, as earlier versions did.
CODEC_HDR = {"smpte2084": " HDR", "arib-std-b67": " HLG"}
# FFprobe's DTS profiles worth naming; others (DTS Express, DTS 96/24) stay plain DTS.
DTS_PROFILES = (("DTS-HD MA + DTS:X", "DTS-X"), ("DTS-HD MA", "DTS-HD MA"),
                ("DTS-HD HRA", "DTS-HD HRA"), ("DTS-ES", "DTS-ES"))
LAYOUTS = {"mono": "1.0", "stereo": "2.0", "quad": "4.0"}
# What each part can look like in a name, for matches().
PATTERNS = {
    "resolution": r"\d+p",
    "hdr": r"DV|HDR10\+?|HLG",
    "videoCodec": r"[A-Za-z0-9_]+(?: HDR| HLG)?",
    "audioCodec": r"[A-Za-z0-9_]+(?:-HD MA|-HD HRA|-ES|-X)?(?: Atmos)?",
    "audioChannels": r"\d+\.\d",
    "bitrate": r"\d+\.\dMbps",
}
STYLED = {("resolutionStyle", "4K"): ("resolution", r"\d+p|4K"), ("bitrateUnit", "kbps"): ("bitrate", r"\d+kbps")}
OPTIONAL = {"hdr", "audioChannels"}
COUNTS = {1: "1.0", 2: "2.0", 6: "5.1", 8: "7.1"}


def validate(raw):
    from rename_options import known_keys
    known_keys(raw, DEFAULTS, "technical tag")
    result = {**DEFAULTS, **raw}
    parts = result["parts"]
    if not isinstance(parts, list) or not all(isinstance(part, str) for part in parts):
        raise ValueError("Technical tag parts must be a list of names.")
    if not parts:
        raise ValueError("Choose at least one part for the technical tag.")
    for part in parts:
        if part not in PARTS:
            raise ValueError(f"Unknown technical tag part: {part}.")
    if len(set(parts)) != len(parts):
        raise ValueError("Each technical tag part can only be used once.")
    for key, allowed in CHOICES.items():
        if not isinstance(result[key], str) or result[key] not in allowed:
            shown = ", ".join(f'"{value}"' for value in allowed)
            raise ValueError(f"Choose a technical tag {NAMES[key]} from {shown}.")
    if not isinstance(result["audioDetail"], bool):
        raise ValueError("Technical tag audio detail must be on or off.")
    if result["hdrStyle"] == "part" and "hdr" not in parts:
        raise ValueError("Add HDR to the technical tag parts, or choose another HDR style.")
    if result["hdrStyle"] != "part" and "hdr" in parts:
        raise ValueError("HDR is a technical tag part, so set the HDR style to its own part.")
    return {**result, "parts": list(parts)}


def hdr_type(facts):
    """HDR10, HDR10+, DV (Dolby Vision), HLG, or "" for SDR (judged as media.py inspect does)."""
    side_data, transfer = facts["sideData"], facts["transfer"]
    if "dovi" in side_data or "dolby" in side_data:
        return "DV"
    if "2094" in side_data or "hdr10+" in side_data:
        return "HDR10+"
    return {"smpte2084": "HDR10", "arib-std-b67": "HLG"}.get(transfer, "")


def audio_codec(facts, detail):
    codec = facts["audioCodec"]
    if not detail:
        return codec
    profile = facts["audioProfile"]
    if facts["audioName"] == "dts":
        return next((label for name, label in DTS_PROFILES if profile.startswith(name)), codec)
    if facts["audioName"] in {"eac3", "truehd"} and "atmos" in profile.lower():
        return f"{codec} Atmos"
    return codec


def audio_channels(facts):
    """2.0, 5.1, 7.1 and so on, from the channel layout or else the channel count ("" if unknown)."""
    layout = facts["channelLayout"].lower()
    if match := re.match(r"(\d+\.\d)(?!\d)", layout):
        return match[1]
    if layout in LAYOUTS:
        return LAYOUTS[layout]
    channels = facts["channels"]
    if channels is None:
        return ""
    return COUNTS.get(channels, f"{channels}.0")


def values(facts, options):
    """{part: text} for one file's facts; a part with nothing to show (SDR with the "part"
    HDR style, unknown channels) is "" and is left out of the tag."""
    hdr = hdr_type(facts)
    video = facts["videoCodec"]
    if options["hdrStyle"] == "codec":
        video += CODEC_HDR.get(facts["transfer"], "")
    resolution = f"{facts['resolution']}p"
    if options["resolutionStyle"] == "4K" and facts["resolution"] == 2160:
        resolution = "4K"
    bitrate = facts["bitrate"]
    bitrate = f"{bitrate / 1e6:.1f}Mbps" if options["bitrateUnit"] == "Mbps" else f"{bitrate / 1e3:.0f}kbps"
    return {"resolution": resolution, "hdr": hdr, "videoCodec": video,
            "audioCodec": audio_codec(facts, options["audioDetail"]),
            "audioChannels": audio_channels(facts), "bitrate": bitrate}


def text(parts, options):
    """The tag from {part: text}, or "" when no chosen part has anything to show."""
    shown = [parts[name] for name in options["parts"] if parts[name]]
    if not shown:
        return ""
    opening, closing = options["brackets"][:1], options["brackets"][1:]
    return opening + options["separator"].join(shown) + closing


def matches(candidate, options):
    """Whether candidate looks like a tag these options build, for recognising the tag at the
    end of a name made earlier (so it isn't taken for part of an episode title)."""
    options = {**DEFAULTS, **options}
    patterns = dict(PATTERNS)
    for (key, value), (part, pattern) in STYLED.items():
        if options[key] == value:
            patterns[part] = pattern
    separator = re.escape(options["separator"])
    # Parts that may be left out (HDR on SDR files, unknown channels): one choice per combination.
    optional = [part for part in options["parts"] if part in OPTIONAL]
    choices = []
    for mask in range(2 ** len(optional)):
        absent = {part for bit, part in enumerate(optional) if mask >> bit & 1}
        shown = [f"(?:{patterns[part]})" for part in options["parts"] if part not in absent]
        if shown:
            choices.append(separator.join(shown))
    opening, closing = (re.escape(mark) for mark in (options["brackets"][:1], options["brackets"][1:]))
    return bool(re.fullmatch(f"{opening}(?:{'|'.join(choices)}){closing}", candidate))


def tag(path, size, probe, options):
    """(tag text, {field: value}) for one video. probe is (ffprobe, cwd)."""
    options = {**DEFAULTS, **options}
    facts = naming.media_facts(path, size, probe)
    parts = values(facts, options)
    tag_text = text(parts, options)
    return tag_text, {"technical": tag_text, **parts, "hdr": parts["hdr"] or "SDR"}
