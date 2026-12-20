#!/usr/bin/python3
"""Rename options reach every place a name is read or built: Emby titles keep their characters until
the character rules clean the finished name, and a custom technical tag at the end of an earlier
name is recognised, so it isn't read back as part of an episode title."""
import importlib.util
import re
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
helpers = root / "payload/libexec/cockpit-disk-usage-queue"
sys.path.insert(0, str(helpers))
import library_naming as naming  # noqa: E402
import rename_options  # noqa: E402

spec = importlib.util.spec_from_file_location("rename_formats", helpers / "rename-formats.py")
rf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rf)

options = rename_options.defaults()
default = rename_options.TEMPLATES["tvshows"]
custom = "{show} ({year}) - {episodeCode} - {episodeTitle} - ({resolution} {videoCodec})"

# Technical details in the default shape, and in the template's own shape, are taken off the end of an episode title.
assert rf.strip_tag("Pilot - [1080p-AVC-AAC-1.4Mbps]", default) == "Pilot"
assert rf.strip_tag("Pilot - (1080p HEVC)", custom) == "Pilot"
assert rf.strip_tag("Pilot - (1080p HEVC)", default) == "Pilot - (1080p HEVC)", "the default template doesn't make that shape"
assert rf.strip_tag("Part One - Part Two", custom) == "Part One - Part Two"

# Emby titles: the default keeps today's cleaning; the Rename page keeps characters for the character rules.
shows = {"s1": {"Name": "Show: The Return", "ProductionYear": 2020}}
episode = {"Type": "Episode", "Name": "Who? What: Why", "SeriesId": "s1", "ParentIndexNumber": 1, "IndexNumber": 2}
movie = {"Type": "Movie", "Name": "Film: Part 2", "ProductionYear": 2001}
assert naming.identity(movie, {}) == "Film - Part 2 (2001)"
assert naming.identity(episode, shows) == "Show - The Return (2020) - S01E02 - Who What - Why"
assert naming.identity(movie, {}, rf.emby_clean) == "Film: Part 2 (2001)"
assert naming.identity(episode, shows, rf.emby_clean) == "Show: The Return (2020) - S01E02 - Who? What: Why"

# Emby sometimes names an episode after its file: the tag is recognised in either shape.
named = {**episode, "Name": "Show - The Return (2020) - S01E02 - Pilot - (1080p HEVC)"}
assert naming.identity(named, shows) is None, "the default tag shape doesn't match a custom tag"
end = rf.technical_end(custom)
matcher = lambda tail: bool(naming.DEFAULT_TAG.fullmatch(tail) or re.fullmatch(end, " - " + tail))  # noqa: E731
assert naming.identity(named, shows, None, matcher) == "Show - The Return (2020) - S01E02 - Pilot"

# The character rules then decide what a colon becomes in the finished name.
chars = rename_options.validate({"characters": {"colon": "-"}})["characters"]
assert rf.rename_chars.clean("Film: Part 2 (2001)", chars) == "Film- Part 2 (2001)"
assert rf.rename_chars.clean("Film: Part 2 (2001)", options["characters"]) == "Film - Part 2 (2001)"
print("Rename options flow tests passed.")
