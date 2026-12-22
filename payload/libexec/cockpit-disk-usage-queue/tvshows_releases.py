"""Release names for TV Shows: which show, season, episode and quality a release is, whether it looks
genuine, and which one to take; and the info hash of a torrent."""

import base64
import hashlib
import re
from urllib.parse import parse_qs, urlsplit


MB, GB = 1024 ** 2, 1024 ** 3
# A believable size for one episode at each quality. A season pack may be this times the
# season's aired episodes; a release of several episodes, this times their number.
EPISODE_SIZE = {"720": (100 * MB, 4 * GB), "1080": (200 * MB, 10 * GB), "2160": (1 * GB, 30 * GB)}
# Releases that are never a TV episode: password-protected archives, key generators, programs.
FAKE_RE = re.compile(r"(?i)(?<![a-z0-9])(password(?:ed)?|keygen)(?![a-z0-9])"
                     r"|\.(exe|scr|lnk|bat|cmd|msi|vbs)(?![a-z0-9])")


def normal(text):
    text = text.lower().replace("&", " and ")
    text = re.sub(r"['’`]", "", text)
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def show_names(name, year):
    """The ways a release may spell the show: with and without its year."""
    bare = re.sub(r"\s*\((?:19|20)\d{2}\)\s*$", "", name).strip()
    names = {normal(bare)}
    if year:
        names.add(normal(f"{bare} {year}"))
    return {n for n in names if n}


def quality(title):
    t = title.lower()
    if re.search(r"(?<![a-z0-9])(2160p|4k|uhd)(?![a-z0-9])", t):
        return "2160"
    if re.search(r"(?<![a-z0-9])1080[pi](?![a-z0-9])", t):
        return "1080"
    if re.search(r"(?<![a-z0-9])720p(?![a-z0-9])", t):
        return "720"
    return None


EPISODE_RE = re.compile(r"(?<![a-z0-9])s(\d{1,2})[ ._-]?e(\d{1,3})(?:(?:[ ._]?-[ ._]?e?|[ ._]?e)(\d{1,3}))?(?![0-9])", re.I)
SEASON_RE = re.compile(r"(?<![a-z0-9])s(\d{1,2})(?![0-9]|[ ._-]?e\d|[ ._-]?-[ ._-]?s?\d)", re.I)


def span(title, season, episode):
    """How many episodes a release title holds when it is this episode (episode set; more than
    one for a multi-episode release), or 1 when it is this whole season (episode None). 0 when
    it is neither."""
    if episode is None:
        if EPISODE_RE.search(title) or re.search(r"(?i)s\d{1,2}[ ._-]?-[ ._-]?s?\d{1,2}", title):
            return 0
        found = [int(m.group(1)) for m in SEASON_RE.finditer(title)]
        return 1 if found and set(found) == {season} else 0
    for m in EPISODE_RE.finditer(title):
        first = int(m.group(2))
        last = max(first, int(m.group(3)) if m.group(3) else first)
        if int(m.group(1)) == season and first <= episode <= last and last - first < 10:
            return last - first + 1
    return 0


def covers(title, season, episode):
    """Whether a release title is this episode (episode set) or this whole season (episode None)."""
    return span(title, season, episode) > 0


def fake(title, names):
    """Whether a release is plainly not a TV episode. A word that is part of the show's own
    name (a show called Password) doesn't count."""
    words = {word for name in names for word in name.split()}
    return any(m.group(2) or m.group(1).lower() not in words for m in FAKE_RE.finditer(title))


def plausible(size, q, episodes):
    """Whether a release size is believable for this many episodes at this quality."""
    if type(size) not in (int, float) or not size > 0:
        return False
    low, high = EPISODE_SIZE[q]
    return low * episodes <= size <= high * episodes


def pick(results, names, season, episode, allowed, aired=1, skipped=None):
    """The best result for an episode or season: the highest allowed quality, then most seeders.
    Results with no size, an unbelievable size (a season pack is measured against the season's
    `aired` episodes) or a fake look are left out, and counted in `skipped` when given."""
    best = None
    for release in results:
        title = release.get("title")
        seeders = release.get("seeders")
        if not isinstance(title, str) or type(seeders) is not int or seeders < 1:
            continue
        if not any(normal(title).startswith(n + " ") for n in names):
            continue
        count = span(title, season, episode)
        if not count:
            continue
        q = quality(title)
        reason = "fake" if fake(title, names) else None
        if q not in allowed and not reason:
            continue
        if not reason and not plausible(release.get("size"), q, aired if episode is None else count):
            reason = "size"
        if reason:
            if skipped is not None:
                skipped[reason] = skipped.get(reason, 0) + 1
            continue
        rank = (allowed.index(q), -seeders)
        if best is None or rank < best[0]:
            best = (rank, release, q)
    return (best[1], best[2]) if best else (None, None)


def info_hash(kind, value):
    """The torrent's v1 info hash, so the page can follow it in qBittorrent."""
    if kind == "magnet":
        for xt in parse_qs(urlsplit(value).query).get("xt", []):
            m = re.fullmatch(r"urn:btih:([A-Za-z0-9]+)", xt)
            if m and len(m.group(1)) == 40:
                return m.group(1).lower()
            if m and len(m.group(1)) == 32:
                try:
                    return base64.b32decode(m.group(1).upper()).hex()
                except ValueError:
                    return None
        return None
    span = bencode_info_span(value)
    return hashlib.sha1(value[span[0]:span[1]]).hexdigest() if span else None


BENCODE_DEPTH = 64  # lists and dictionaries nested deeper than this are refused
BENCODE_INTEGER = re.compile(rb"-?\d{1,20}")
BENCODE_LENGTH = re.compile(rb"\d{1,10}")


def bencode_info_span(data):
    """Where the top-level "info" value of a .torrent starts and ends, or None. The .torrent comes
    from an indexer through Prowlarr, so it is read without recursion, and every length and
    integer is checked: each step moves forward, so no input can loop or nest without end."""
    def skip(i):
        depth = 0
        while True:
            c = data[i:i + 1]
            if c in (b"l", b"d"):
                depth += 1
                if depth > BENCODE_DEPTH:
                    raise ValueError("nested too deeply")
                i += 1
                continue
            if c == b"e" and depth:
                depth -= 1
                i += 1
            elif c == b"i":
                end = data.index(b"e", i + 1)
                if not BENCODE_INTEGER.fullmatch(data[i + 1:end]):
                    raise ValueError("invalid integer")
                i = end + 1
            elif c.isdigit():
                colon = data.index(b":", i)
                if not BENCODE_LENGTH.fullmatch(data[i:colon]):
                    raise ValueError("invalid length")
                i = colon + 1 + int(data[i:colon])
                if i > len(data):
                    raise ValueError("string runs past the end")
            else:
                raise ValueError("unexpected byte")
            if not depth:
                return i
    try:
        if data[:1] != b"d":
            return None
        i = 1
        while data[i:i + 1] != b"e":
            if not data[i:i + 1].isdigit():
                return None  # dictionary keys are strings
            key_end = skip(i)
            key = data[data.index(b":", i) + 1:key_end]
            value_end = skip(key_end)
            if key == b"info":
                return key_end, value_end
            i = value_end
    except (ValueError, IndexError):
        return None
    return None
