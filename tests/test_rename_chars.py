#!/usr/bin/python3
"""Rename character rules (rename_chars): the defaults clean names as earlier versions did, each
option changes only what it says, long names are shortened only when asked (keeping the title,
year, episode code and technical tag), and bad settings are refused with plain messages."""
import os
import random
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))
import library_naming as naming  # noqa: E402
import rename_chars as chars  # noqa: E402
import rename_options  # noqa: E402

DEFAULTS = chars.validate({})
assert rename_options.defaults()["characters"] == DEFAULTS
assert rename_options.validate({"characters": {"colon": "-"}})["characters"]["colon"] == "-"


def options(**changes):
    return chars.validate(changes)


def size(text):
    return len(os.fsencode(text))


# Defaults: identical to clean_title, except that a trailing space is dropped too (clean_title
# could leave one, as in "Title. ." -> "Title. "), with any full stops before it.
samples = [
    "", " ", ".", "..", "...", "Title", "  Title  ", "Title.", "Title...", "Title. .", "Title .",
    "Mission: Impossible", "Mission:Impossible", "Star Wars: Episode IV - A New Hope",
    "Show (2020) - S01E02 - Part 1: The Start", "Re:Zero", "10:30 PM", "The 10:30 p.m. Show",
    "Meet at 9.15am", "At 7 : 05 A.M.", "1:30", "12:59PM.", "24:00 PM", "Time 9:60 PM",
    'Say "Hello"', "AC/DC", "Back\\slash", "Star*Wars", "Who?", "<Tag>", "Pipe|Name",
    "Tab\tand\nnewline", "Bell\x07char", "Null\x00char", "Unit\x1fsep", "Tom & Jerry",
    "Amélie (2001)", "東京物語 (1953)", "Señor: Café", "Cut - - Twice", "- Leading", "Trailing -",
    ":Lead", "End:", "Many   spaces\u00a0here", "Dots... in . middle.", "[1080p-AVC-AAC-1.4Mbps]",
    "Name (2020) - [2160p-HEVC-EAC3-12.5Mbps]", 'a"b"c', "?", "*", "a:b:c", "A.M.", "3:15 Pm!",
]
for text in samples:
    expected = naming.clean_title(text)
    assert chars.clean(text, DEFAULTS) == expected.rstrip(" ."), (text, chars.clean(text, DEFAULTS), expected)
    if not expected.endswith(" "):
        assert chars.clean(text, DEFAULTS) == expected, text
assert naming.clean_title("Title. .") == "Title. " and chars.clean("Title. .", DEFAULTS) == "Title"

pool = list("aZ09 .:-&/\\*?\"<>|\t\x01\x1f\u00e9\u6771\u00a0()[]") + ["10:30 PM", "9.15am", " - ", "..."]
generator = random.Random(1)
for _ in range(5000):
    text = "".join(generator.choice(pool) for _ in range(generator.randint(0, 14)))
    assert chars.clean(text, DEFAULTS) == naming.clean_title(text).rstrip(" ."), repr(text)

# The clock-time rule runs before colons are replaced, and can be turned off.
assert chars.clean("The 10:30 p.m. Show", DEFAULTS) == "The 1030 PM Show"
assert chars.clean("The 10:30 PM Show", options(clockTimes=False)) == "The 10 - 30 PM Show"
assert chars.clean("The 10:30 PM Show", options(clockTimes=False, colon="")) == "The 1030 PM Show"

# Colon choices.
title = "Mission: Impossible (1996)"
assert chars.clean(title, DEFAULTS) == "Mission - Impossible (1996)"
assert chars.clean(title, options(colon="-")) == "Mission- Impossible (1996)"
assert chars.clean(title, options(colon=" ")) == "Mission Impossible (1996)"
assert chars.clean(title, options(colon="")) == "Mission Impossible (1996)"
assert chars.clean(title, options(colon=".")) == "Mission. Impossible (1996)"
assert chars.clean(title, options(colon="\ua789")) == "Mission\ua789 Impossible (1996)"
assert chars.clean("Re:Zero", options(colon="")) == "ReZero"
assert chars.clean("Title:", options(colon=".")) == "Title"

# Other reserved characters, and quotes.
assert chars.clean('AC/DC: "Live" <1991>?', DEFAULTS) == "AC DC - Live 1991"
assert chars.clean('AC/DC: "Live" <1991>?', options(reserved="-")) == "AC-DC - -Live- -1991--"
assert chars.clean("AC/DC Back\\Track *|?", options(reserved="_")) == "AC_DC Back_Track ___"
assert chars.clean('AC/DC "Live" Who?', options(reserved="")) == "ACDC Live Who"
assert chars.clean('Say "Hello"', options(quotes=True)) == "Say 'Hello'"
assert chars.clean('Say "Hello" / Bye', options(quotes=True, reserved="")) == "Say 'Hello' Bye"
assert chars.clean("Bell\x07and\x00tab\tend", options(reserved="")) == "Bell and tab end"

# Ampersand and dash tidying.
assert chars.clean("Tom & Jerry", options(ampersand=True)) == "Tom and Jerry"
assert chars.clean("R&B", options(ampersand=True)) == "R and B"
assert chars.clean("Tom & Jerry", DEFAULTS) == "Tom & Jerry"
assert chars.clean("Title: - Part", DEFAULTS) == "Title - - Part"
assert chars.clean("Title: - Part", options(tidyDashes=True)) == "Title - Part"
assert chars.clean(": Title :", options(tidyDashes=True)) == "Title"
assert chars.clean("- - Title - - -", options(tidyDashes=True)) == "Title"
assert chars.clean("Spider-Man - Far-From-Home", options(tidyDashes=True)) == "Spider-Man - Far-From-Home"

# Names never end in a space or full stop, whatever the options.
for colon in chars.COLONS:
    for reserved in chars.RESERVED:
        result = chars.clean("Name: . ? .", options(colon=colon, reserved=reserved))
        assert not result.endswith((" ", ".")), (colon, reserved, result)

# fit(): defaults leave every name unchanged, so the caller refuses names too long for the folder.
tag = "[1080p-AVC-AAC-1.4Mbps]"
long_episode = "Show (2020) - S01E02 - " + " ".join(["Remarkably"] * 30) + f" - {tag}"
assert size(long_episode + ".mkv") > 255
assert chars.fit(long_episode, ".mkv", 255, DEFAULTS) == long_episode
assert chars.fit("Short (2020) - " + tag, ".mkv", 255, DEFAULTS) == "Short (2020) - " + tag
# A lower limit without shortening refuses names between it and the folder's limit.
middle = "Show (2020) - S01E02 - " + "x" * 120 + f" - {tag}"
try:
    chars.fit(middle, ".mkv", 255, options(maxLength=120))
    raise AssertionError("a name over the option's limit was accepted")
except ValueError as error:
    assert str(error) == "The proposed name is longer than the 120-byte limit in Naming options.", error
assert chars.fit(middle, ".mkv", 100, options(maxLength=200)) == middle  # the folder limit: caller refuses


def check(stem, suffix, maximum, shortening, keeps=()):
    result = chars.fit(stem, suffix, maximum, shortening)
    limit = min(shortening["maxLength"], maximum)
    assert size(result) + max(size(suffix), chars.SIDECAR_ROOM) <= limit, (result, size(result))
    assert result and not result.endswith((" ", ".", "-")), result
    for kept in keeps:
        assert kept in result, (kept, result)
    result.encode("utf-8")  # whole characters only
    return result


shortening = options(shorten=True)
result = check(long_episode, ".mkv", 255, shortening, ["Show (2020) - S01E02 - Remarkably", f" - {tag}"])
assert result.endswith(f"Remarkably - {tag}") and result.startswith("Show (2020) - S01E02 - ")
# Shortened at a word break, and no shorter than needed by more than one word.
assert size(result) > 255 - chars.SIDECAR_ROOM - len(" Remarkably") - 1
# Names that already fit are unchanged, also with shortening on.
assert chars.fit("Short (2020) - " + tag, ".mkv", 255, shortening) == "Short (2020) - " + tag
# A tighter option limit.
result = check(long_episode, ".mkv", 255, options(shorten=True, maxLength=120), ["Show (2020) - S01E02 - ", tag])

# Multi-byte names: whole characters, tag and episode code kept.
wide = "東京物語 (1953) - S02E10-E11 - " + "とても長いエピソードの題名" * 12 + f" - {tag}"
result = check(wide, ".mkv", 255, shortening, ["東京物語 (1953) - S02E10-E11 - と", tag])
assert size(result) <= 255 - chars.SIDECAR_ROOM
accents = "Amélie (2001) - " + "Éclair àçcentué " * 20 + f"- {tag}"
check(accents, ".mp4", 255, options(shorten=True, maxLength=150), ["Amélie (2001) - Éclair", tag])

# Movies: no episode title, so the title is shortened and its year kept.
movie = " ".join(["Extraordinary"] * 25) + f" (1999) - {tag}"
result = check(movie, ".mkv", 255, shortening, [" (1999) - " + tag])
assert result.startswith("Extraordinary Extraordinary")
# The title is shortened only after the episode title is as short as it can go.
show = " ".join(["Neverending"] * 12) + " (2010) - S01E01 - " + " ".join(["Pilot"] * 30) + f" - {tag}"
result = check(show, ".mkv", 200, shortening, ["S01E01", tag, " (2010)"])
assert size(result.split(" - S01E01 - ")[1].split(" - [")[0]) <= chars.SHORTEST_PART
# A name with no tag keeps a trailing (group), and an unclosed bracket is never left behind.
plain = "Show (2020) - S01E03 - " + "Words (a long aside here) more words " * 10 + "(Part 2)"
result = check(plain, ".mkv", 160, shortening, [" (Part 2)", "S01E03"])
assert result.count("(") == result.count(")"), result
# An episode title made of dash-separated pieces is shortened as one.
dashed = "Show (2020) - S01E04 - " + " - ".join(["Chapter Name"] * 20) + f" - {tag}"
result = check(dashed, ".mkv", 160, shortening, ["S01E04 - Chapter Name", tag])
# One long word is cut between characters.
word = "Show (2020) - S01E05 - " + "Ü" * 200 + f" - {tag}"
check(word, ".mkv", 200, shortening, ["S01E05 - ÜÜ", tag])

# Impossible: everything left is protected. Within the folder's limit it is kept (only the
# sidecar room was missing); otherwise refused.
fixed = "Show (2020) - S01E02 - " + tag
assert chars.fit(fixed, ".mkv", 40, options(shorten=True)) == fixed  # caller refuses (folder limit)
protected = "X" * 9 + " (2020) - S01E02 - " + "[" + "y" * 120 + "]"
assert chars.fit(protected, ".mkv", 255, options(shorten=True, maxLength=170)) == protected  # fits 170
try:
    chars.fit(protected, ".mkv", 255, options(shorten=True, maxLength=140))
    raise AssertionError("an impossible name was accepted")
except ValueError as error:
    assert "140-byte limit" in str(error)

# Validation.
for bad, message in [
    ({"colon": ";"}, 'A colon can be replaced with " - ", "-", " ", nothing, ".", "\ua789".'),
    ({"reserved": "+"}, 'Reserved characters can be replaced with " ", "-", "_", nothing.'),
    ({"quotes": 1}, "The quotes character option must be true or false."),
    ({"shorten": "yes"}, "The shorten character option must be true or false."),
    ({"clockTimes": None}, "The clockTimes character option must be true or false."),
    ({"maxLength": 99}, "The longest filename must be a whole number of bytes from 100 to 255."),
    ({"maxLength": 256}, "The longest filename must be a whole number of bytes from 100 to 255."),
    ({"maxLength": 200.0}, "The longest filename must be a whole number of bytes from 100 to 255."),
    ({"maxLength": True}, "The longest filename must be a whole number of bytes from 100 to 255."),
    ({"maxLength": "200"}, "The longest filename must be a whole number of bytes from 100 to 255."),
    ({"spaces": "_"}, "Unknown character option: spaces."),
]:
    try:
        chars.validate(bad)
        raise AssertionError(f"accepted {bad}")
    except ValueError as error:
        assert str(error) == message, (bad, str(error))
assert chars.validate({"maxLength": 100, "colon": "", "reserved": "_", "quotes": True})["maxLength"] == 100
assert set(DEFAULTS) == {"colon", "reserved", "quotes", "clockTimes", "ampersand", "tidyDashes", "maxLength", "shorten"}

print("rename character rules: ok")
