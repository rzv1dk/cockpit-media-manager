"""Rename: technical fields for filename templates, read from the video with FFprobe only when a
template uses one of them.

    {resolution}      1080p, 2160p, 576p ...   {resolution:4K}     2160p as 4K, 4320p as 8K
    {hdr}             HDR10, HDR10+, DV, HLG, or SDR for files without HDR
    {videoCodec}      AVC, HEVC, AV1 ...       {videoCodec:hdr}    adds " HDR" or " HLG" for HDR
                                                                   files (the earlier tag style)
    {audioCodec}      AAC, EAC3, DTS ...       {audioCodec:detail} DTS-HD MA, DTS-X, DTS-HD HRA,
                                                                   DTS-ES, EAC3 Atmos, TrueHD Atmos
    {audioChannels}   2.0, 5.1, 7.1
    {bitrate}         1.4Mbps                  {bitrate:kbps}      1400kbps

Brackets and separators are typed into the template itself, for example
"{title} ({year}) - [{resolution}-{videoCodec:hdr}-{audioCodec}-{bitrate}]".

{technical} is the combined tag of earlier versions. It still works, as LEGACY, and saved
templates using it are shown with the separate fields instead (expand() also carries over the
Technical tag options earlier versions saved). {hdr} is "SDR" rather than empty for files without
HDR: an empty field makes the file count as unverified."""

import re
from string import Formatter

import library_naming as naming

FIELDS = {"resolution", "hdr", "videoCodec", "audioCodec", "audioChannels", "bitrate", "technical"}
STYLES = {"resolution": ("4K",), "videoCodec": ("hdr",), "audioCodec": ("detail",), "bitrate": ("kbps",)}
LEGACY = "[{resolution}-{videoCodec:hdr}-{audioCodec}-{bitrate}]"
# Added to the video codec by {videoCodec:hdr}, as the earlier tag did.
CODEC_HDR = {"smpte2084": " HDR", "arib-std-b67": " HLG"}
# FFprobe's DTS profiles worth naming; others (DTS Express, DTS 96/24) stay plain DTS.
DTS_PROFILES = (("DTS-HD MA + DTS:X", "DTS-X"), ("DTS-HD MA", "DTS-HD MA"),
                ("DTS-HD HRA", "DTS-HD HRA"), ("DTS-ES", "DTS-ES"))
LAYOUTS = {"mono": "1.0", "stereo": "2.0", "quad": "4.0"}
COUNTS = {1: "1.0", 2: "2.0", 6: "5.1", 8: "7.1"}
# What each field can look like in a name, for recognising an earlier name's technical part.
PATTERNS = {
    "resolution": r"\d+p", "resolution:4K": r"\d+p|[48]K",
    "hdr": r"DV|HDR10\+?|HLG|SDR",
    "videoCodec": r"[A-Za-z0-9_]+", "videoCodec:hdr": r"[A-Za-z0-9_]+(?: HDR| HLG)?",
    "audioCodec": r"[A-Za-z0-9_]+", "audioCodec:detail": r"[A-Za-z0-9_]+(?:-HD MA|-HD HRA|-ES|-X)?(?: Atmos)?",
    "audioChannels": r"\d+\.\d",
    "bitrate": r"\d+\.\dMbps", "bitrate:kbps": r"\d+kbps",
}


def check(field, style):
    """Refuse a style the field doesn't have."""
    if style and style not in STYLES.get(field, ()):
        allowed = ", ".join(f"{{{field}:{s}}}" for s in STYLES.get(field, ())) or "no styles"
        raise ValueError(f"Unsupported format field: {{{field}:{style}}}. {{{field}}} has {allowed}.")


def hdr_type(facts):
    """HDR10, HDR10+, DV (Dolby Vision), HLG, or "" for SDR (judged as media.py inspect does)."""
    side_data, transfer = facts["sideData"], facts["transfer"]
    if "dovi" in side_data or "dolby" in side_data:
        return "DV"
    if "2094" in side_data or "hdr10+" in side_data:
        return "HDR10+"
    return {"smpte2084": "HDR10", "arib-std-b67": "HLG"}.get(transfer, "")


def audio_detail(facts):
    codec, profile = facts["audioCodec"], facts["audioProfile"]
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


def values(facts):
    """Every field and styled field for one file's facts, keyed "field" and "field:style"."""
    height = facts["resolution"]
    result = {
        "resolution": f"{height}p",
        "resolution:4K": {2160: "4K", 4320: "8K"}.get(height, f"{height}p"),
        "hdr": hdr_type(facts) or "SDR",
        "videoCodec": facts["videoCodec"],
        "videoCodec:hdr": facts["videoCodec"] + CODEC_HDR.get(facts["transfer"], ""),
        "audioCodec": facts["audioCodec"],
        "audioCodec:detail": audio_detail(facts),
        "audioChannels": audio_channels(facts),
        "bitrate": f"{facts['bitrate'] / 1e6:.1f}Mbps",
        "bitrate:kbps": f"{facts['bitrate'] / 1e3:.0f}kbps",
    }
    result["technical"] = render(LEGACY, result)
    return result


def render(template, fields):
    """template with each {field} or {field:style} replaced from fields (as values() keys them)."""
    out = []
    for literal, field, style, _ in Formatter().parse(template):
        out.append(literal)
        if field is not None:
            out.append(fields[f"{field}:{style}" if style else field])
    return "".join(out)


def read(path, size, probe):
    """Every technical field for one video. probe is (ffprobe, cwd)."""
    return values(naming.media_facts(path, size, probe))


def expand(options=None):
    """The fields that replace {technical}: the earlier default tag, or the tag that earlier
    versions' saved Technical tag options built."""
    if not isinstance(options, dict) or not options:
        return LEGACY
    parts = options.get("parts") or ["resolution", "videoCodec", "audioCodec", "bitrate"]
    hdr_style = options.get("hdrStyle", "codec")
    names = []
    for part in parts:
        if part == "hdr" and hdr_style != "part":
            continue
        style = {"resolution": "4K" if options.get("resolutionStyle") == "4K" else "",
                 "videoCodec": "hdr" if hdr_style == "codec" else "",
                 "audioCodec": "detail" if options.get("audioDetail") is True else "",
                 "bitrate": "kbps" if options.get("bitrateUnit") == "kbps" else ""}.get(part, "")
        if part in FIELDS:
            names.append(f"{{{part}:{style}}}" if style else f"{{{part}}}")
    brackets = options.get("brackets", "[]")
    brackets = brackets if brackets in ("[]", "()", "{}", "") else "[]"
    separator = options.get("separator", "-")
    separator = separator if separator in ("-", " ", ".", "_", " - ") else "-"
    opening, closing = brackets[:1], brackets[1:]
    # Literal braces in a template are written doubled.
    opening, closing = opening.replace("{", "{{"), closing.replace("}", "}}")
    return opening + separator.join(names or ["{resolution}"]) + closing


def migrate(template, options=None):
    """template with {technical} replaced by the separate fields (see expand)."""
    if not isinstance(template, str):
        return template
    out = []
    for literal, field, style, conversion in Formatter().parse(template):
        out.append(literal.replace("{", "{{").replace("}", "}}"))
        if field is not None:
            if field == "technical" and not style and not conversion:
                out.append(expand(options))
            else:
                out.append("{" + field + (f"!{conversion}" if conversion else "") + (f":{style}" if style else "") + "}")
    return "".join(out)


def pattern(template):
    """A regular expression for the text a piece of template produces, with each technical field
    matching any value it could have (other fields match any text)."""
    out = []
    for literal, field, style, _ in Formatter().parse(template):
        out.append(re.escape(literal))
        if field is not None:
            out.append(f"(?:{PATTERNS.get(f'{field}:{style}' if style else field, '.+?')})")
    return "".join(out)


def tail(template, after):
    """The part of template after the last of the fields in after (for example {episodeTitle}),
    when it holds technical fields: what follows the title in names it makes. "" otherwise."""
    pieces = list(Formatter().parse(template))
    last = max((i for i, (_, field, _, _) in enumerate(pieces) if field in after), default=None)
    if last is None:
        return ""
    rest = pieces[last + 1:]
    if not any(field in FIELDS for _, field, _, _ in rest):
        return ""
    # "({year})": the closing bracket belongs with the year, not with what follows.
    closing = {"(": ")", "[": "]"}.get(pieces[last][0][-1:])
    if closing and rest[0][0].startswith(closing):
        rest[0] = (rest[0][0][1:], *rest[0][1:])
    text = []
    for literal, field, style, _ in rest:
        text.append(literal.replace("{", "{{").replace("}", "}}"))
        if field is not None:
            text.append("{" + field + (f":{style}" if style else "") + "}")
    return "".join(text)
