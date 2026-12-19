"""Rename: how a proposed name is cleaned (reserved characters) and kept within the length allowed.

DEFAULTS clean names as earlier versions did: clock times such as "10:30 PM" become "1030 PM", a
colon becomes " - ", other reserved characters become spaces, spaces are collapsed and trailing
full stops are dropped. Trailing spaces are now dropped as well, so a name never ends in a space
or a full stop. With the default length (255 bytes) and shortening off, a name too long for the
folder is refused as before.

Settings
    colon        what ":" becomes: " - ", "-", " ", "" (removed), "." or the lookalike "꞉"
    reserved     what / \\ * ? " < > | become: " ", "-", "_" or "" (removed)
    quotes       double quotes become single quotes instead of following "reserved"
    clockTimes   "10:30 PM" becomes "1030 PM" before colons are replaced
    ampersand    "&" becomes "and"
    tidyDashes   repeated dash separators (" - - ") become one, and a dash left at either end goes
    maxLength    the longest filename in bytes, extension included (100 to 255)
    shorten      shorten names that are too long instead of refusing them"""

import os
import re

import library_naming as naming

# U+A789 MODIFIER LETTER COLON: looks like a colon but is allowed in filenames.
LOOKALIKE_COLON = "\ua789"
COLONS = (" - ", "-", " ", "", ".", LOOKALIKE_COLON)
RESERVED = (" ", "-", "_", "")
FLAGS = ("quotes", "clockTimes", "ampersand", "tidyDashes", "shorten")
SHORTEST, LONGEST = 100, 255
DEFAULTS = {"colon": " - ", "reserved": " ", "quotes": False, "clockTimes": True, "ampersand": False,
            "tidyDashes": False, "maxLength": LONGEST, "shorten": False}

CLOCK = re.compile(r"\b(\d{1,2})\s*[.:]\s*([0-5]\d)\s*([AP])\.?M\.?(?!\w)", re.I)
RESERVED_CHARACTERS = re.compile(r'[/\\*?"<>|]')
CONTROL = re.compile(r"[\x00-\x1f]")
# Shortened names leave this much room after the stem, so sidecars such as Name.en.sdh.forced.srt
# still fit within the limit.
SIDECAR_ROOM = 24
# A shortened part keeps at least this many bytes.
SHORTEST_PART = 10
# A trailing [technical tag] or (group), with the separator before it.
TAIL = re.compile(r"(?:\s+-\s+|\s+)?(?:\[[^\[\]]*\]|\([^()]*\))$")
YEAR = re.compile(r"^(.*?)(\s*\(\d{4}\))$")
EPISODE_CODE = re.compile(r"S\d+E\d+(?:-?E\d+)*", re.I)


def describe(values):
    return ", ".join("nothing" if value == "" else f'"{value}"' for value in values)


def validate(raw):
    from rename_options import known_keys
    known_keys(raw, DEFAULTS, "character")
    result = {**DEFAULTS, **raw}
    if result["colon"] not in COLONS:
        raise ValueError(f"A colon can be replaced with {describe(COLONS)}.")
    if result["reserved"] not in RESERVED:
        raise ValueError(f"Reserved characters can be replaced with {describe(RESERVED)}.")
    for flag in FLAGS:
        if not isinstance(result[flag], bool):
            raise ValueError(f"The {flag} character option must be true or false.")
    length = result["maxLength"]
    if isinstance(length, bool) or not isinstance(length, int) or not SHORTEST <= length <= LONGEST:
        raise ValueError(f"The longest filename must be a whole number of bytes from {SHORTEST} to {LONGEST}.")
    return result


def clean(text, options):
    """The cleaned name for a template's output or a title typed by hand."""
    if options["clockTimes"]:
        # Compact clock titles before replacing colons or trimming trailing punctuation.
        text = CLOCK.sub(lambda match: f"{match[1]}{match[2]} {match[3].upper()}M", text)
    if options["ampersand"]:
        text = text.replace("&", " and ")
    text = text.replace(":", options["colon"])
    if options["quotes"]:
        text = text.replace('"', "'")
    text = RESERVED_CHARACTERS.sub(options["reserved"], text)
    text = " ".join(CONTROL.sub(" ", text).split())
    if options["tidyDashes"]:
        text = re.sub(r" -(?: -)+(?= |$)", " -", text)
        text = re.sub(r"^(?:-(?: |$))+|(?: -)+$", "", text).strip()
    return text.rstrip(". ")


def size(text):
    return len(os.fsencode(text))


def cut(text, budget):
    """The start of text in at most budget bytes: whole characters only, ending at the last word
    break when there is one, without an unclosed bracket, and never ending in a space, full stop
    or dash."""
    used = kept = 0
    for character in text:
        width = size(character)
        if used + width > budget:
            break
        used += width
        kept += 1
    piece = text[:kept]
    if kept < len(text) and not text[kept].isspace():
        space = piece.rfind(" ")
        if space > 0:
            piece = piece[:space]
    for opening, closing in ("()", "[]"):
        if piece.count(opening) > piece.count(closing):
            piece = piece[:piece.rfind(opening)]
    return piece.rstrip(" .-_,;")


def parts(stem):
    """stem as a list of [text, priority]: priority 0 is kept as it is, 1 is shortened first (text
    after the title, normally the episode title) and 2 only after that (the title, without its year)."""
    pieces = []
    tail = TAIL.search(stem)
    if tail and tail.start() > 0:
        stem, tail = stem[:tail.start()], tail[0]
    else:
        tail = ""
    sections = stem.split(" - ")
    # The title runs up to the first section ending in (year), or is the first section.
    lead = next((n + 1 for n, section in enumerate(sections) if YEAR.match(section)), 1)
    title = " - ".join(sections[:lead])
    if year := YEAR.match(title):
        pieces += [[year[1], 2], [year[2], 0]]
    else:
        pieces.append([title, 2])
    for section in sections[lead:]:
        pieces.append([" - ", 0])
        code = EPISODE_CODE.match(section)
        if code and code.end() == len(section):
            pieces.append([section, 0])
        elif code and section[code.end()] == " ":
            pieces += [[section[:code.end() + 1], 0], [section[code.end() + 1:], 1]]
        elif pieces[-2][1] == 1:
            # Text after text: shorten " - "-separated pieces of one episode title as a whole.
            pieces.pop()
            pieces[-1][0] += " - " + section
        else:
            pieces.append([section, 1])
    pieces.append([tail, 0])
    return pieces


def shorten(stem, budget):
    """stem cut to budget bytes, or None when that would cut the year, episode code or tag."""
    pieces = parts(stem)
    for priority in (1, 2):
        while (excess := size("".join(text for text, _ in pieces)) - budget) > 0:
            open_ = [piece for piece in pieces if piece[1] == priority and size(piece[0]) > SHORTEST_PART]
            if not open_:
                break
            piece = max(open_, key=lambda item: size(item[0]))
            shorter = cut(piece[0], max(SHORTEST_PART, size(piece[0]) - excess))
            if not shorter or size(shorter) >= size(piece[0]):
                piece[1] = 0
            else:
                piece[0] = shorter
    result = "".join(text for text, _ in pieces).rstrip(". ")
    return result if result and size(result) <= budget else None


def fit(stem, suffix, maximum, options):
    """stem shortened, if the options allow, so stem + suffix fits in maximum bytes and the
    longest filename option. Returning it unchanged when too long for the folder makes the
    caller refuse the name; a name within the folder's limit but over the option is refused here."""
    limit = min(options["maxLength"], maximum)
    if options["shorten"]:
        # Leave room for sidecar endings, which are often longer than the video's extension.
        budget = limit - max(size(suffix), SIDECAR_ROOM)
        if size(stem) <= budget:
            return stem
        shorter = shorten(stem, budget)
        if shorter is not None:
            return shorter
        if size(stem + suffix) <= limit:
            return stem
    elif size(stem + suffix) <= limit:
        return stem
    if size(stem + suffix) > maximum:
        return stem
    raise ValueError(f"The proposed name is longer than the {limit}-byte limit in Naming options.")
