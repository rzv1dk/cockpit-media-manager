"""TV Shows for Media Manager: a watch list of shows, the episodes Emby says are missing,
and fetching them with Prowlarr (search) and qBittorrent (download).

Only shows on the watch list are ever searched for or downloaded, and only in the
qualities chosen for each show. Uses the Emby, Prowlarr and qBittorrent connections
saved in Media Manager's Settings.

Reads one JSON request from standard input and writes JSON lines: {"progress": ...}
while it works and a final {"result": ...} or {"error": ...}.
`tvshows.py scheduled` is run hourly by cockpit-media-tvshows@USER.timer and checks the
watch list when automatic checks are on and the chosen interval has passed.

A check of the whole watch list starts with the shows checked longest ago and shares its
Prowlarr searches between them, one search per show in turn. Episodes and season packs that
were not found wait longer before each new automatic search; Get missing on a show, season or
episode searches at once.
"""

import collections

import base64
import datetime
import fcntl
import hashlib
import importlib
import importlib.machinery
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
from urllib.request import Request

HERE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "cockpit-media-tvshows"
QUALITIES = ("2160", "1080", "720")          # preference order: highest first
QUALITY_LABELS = {"2160": "4K", "1080": "1080p", "720": "720p"}
INTERVALS = (1, 3, 6, 12, 24)
COOLDOWN = 7 * 24 * 3600                     # a request is not repeated automatically for a week
MAX_SEARCHES = 30                            # Prowlarr searches per run
NOT_FOUND_HOURS = (6, 12, 24)                # wait after the 1st, 2nd and 3rd search that found nothing; daily after that
BACKOFF_SLACK = 1800                         # a check up to half an hour early still counts as due
MAX_SHOWS = 200
MAX_TORRENT = 2 * 1024 * 1024
TV_CATEGORY = 5000
DEFAULTS = {"auto": False, "interval": 6, "category": "tv", "qualities": ["1080", "720"]}
MB, GB = 1024 ** 2, 1024 ** 3
# A believable size for one episode at each quality. A season pack may be this times the
# season's aired episodes; a release of several episodes, this times their number.
EPISODE_SIZE = {"720": (100 * MB, 4 * GB), "1080": (200 * MB, 10 * GB), "2160": (1 * GB, 30 * GB)}
# Releases that are never a TV episode: password-protected archives, key generators, programs.
FAKE_RE = re.compile(r"(?i)(?<![a-z0-9])(password(?:ed)?|keygen)(?![a-z0-9])"
                     r"|\.(exe|scr|lnk|bat|cmd|msi|vbs)(?![a-z0-9])")


def emit(data):
    print(json.dumps(data, allow_nan=False), flush=True)


def progress(text):
    emit({"progress": text})


# ---------- state ----------

def read(name, default):
    try:
        return json.loads((STATE / f"{name}.json").read_text())
    except (FileNotFoundError, ValueError):
        return default


def write(name, value):
    write_file(STATE / f"{name}.json", value)


def write_file(path, value):
    """Write JSON in one step, so a reader never sees half a file."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(value, handle)
            handle.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def settings():
    saved = read("settings", {})
    return {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}


def watchlist():
    return read("watchlist", [])


def requests_made():
    return read("requests", {})


def not_found():
    """Searches that found nothing: {"SHOW:S01E02" or "SHOW:S01": {"at": time, "tries": count}}."""
    saved = read("notfound", {})
    if not isinstance(saved, dict):
        return {}
    return {key: {"at": entry["at"], "tries": entry["tries"]} for key, entry in saved.items()
            if re.fullmatch(r"[A-Za-z0-9-]{1,64}:S\d{2,3}(E\d{2,4})?", key) and isinstance(entry, dict)
            and type(entry.get("at")) is int and type(entry.get("tries")) is int and entry["tries"] >= 1}


def next_try(entry):
    """When an automatic check may search again for something that wasn't found."""
    return entry["at"] + NOT_FOUND_HOURS[min(entry["tries"], len(NOT_FOUND_HOURS)) - 1] * 3600


def save_checks(checked):
    """Record when shows were checked and how many episodes they miss, keeping any change made
    to the watch list (a show added or removed, its qualities) while the check ran."""
    by_id = {show["id"]: show for show in checked}
    shows = watchlist()
    for show in shows:
        done = by_id.get(show["id"])
        if done:
            show.update({k: done[k] for k in ("checked", "missing") if k in done})
    write("watchlist", shows)
    return shows


def valid_qualities(value):
    if not isinstance(value, list) or not value or any(q not in QUALITIES for q in value):
        raise ValueError("Choose at least one quality: 720p, 1080p or 4K.")
    return [q for q in QUALITIES if q in value]


def valid_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,64}", value):
        raise ValueError("Invalid show.")
    return value


# ---------- the three services, through the helpers that own their saved connections ----------

def rename_module():
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    return importlib.import_module("rename-formats")


def helper(name):
    return importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(HERE.parent / name)).load_module()


class Services:
    """The saved connections. Each is None when it isn't set up."""

    def __init__(self):
        self.rf = rename_module()
        saved = self.rf.read(self.rf.SETTINGS, {}) or {}
        self.emby = (saved["embyUrl"], saved["embyKey"]) if saved.get("embyUrl") and saved.get("embyKey") else None
        self.pr = helper("prowlarr-cockpit-reader")
        try:
            self.prowlarr = self.pr.load_connection(Path.home() / ".config/cockpit-prowlarr/connection.json")
        except self.pr.ApiError:
            self.prowlarr = None
        self.qb = helper("qbittorrent-cockpit")
        try:
            self.qbit = self.qb.connection(Path.home() / ".config/cockpit-qbittorrent/connection.json")
        except self.qb.UserError:
            self.qbit = None

    def configured(self):
        return {"emby": bool(self.emby), "prowlarr": bool(self.prowlarr), "qbittorrent": bool(self.qbit)}

    def need(self, *names):
        missing = [n for n in names if not self.configured()[n]]
        labels = {"emby": "Emby", "prowlarr": "Prowlarr", "qbittorrent": "qBittorrent"}
        if missing:
            raise ValueError(f"Save the {' and '.join(labels[n] for n in missing)} connection in Settings first.")

    # Emby
    def emby_get(self, endpoint, params):
        self.need("emby")
        return self.rf.emby_get(*self.emby, f"{endpoint}?{urlencode(params)}", 16 * 1024 * 1024,
                                "Emby did not answer. Check the Emby connection in Settings.")

    def emby_post(self, endpoint, payload=None):
        """POST to Emby with the API key (no redirects or proxies). Returns nothing."""
        self.need("emby")
        from urllib.request import ProxyHandler, build_opener
        server, key = self.emby
        base = server.rstrip("/")
        if not base.endswith("/emby"):
            base += "/emby"
        body = json.dumps(payload).encode() if payload is not None else b""
        request = Request(f"{base}/{endpoint}", data=body, method="POST",
                          headers={"X-Emby-Token": key, "Content-Type": "application/json"})
        try:
            with build_opener(ProxyHandler({}), self.rf._NoRedirect()).open(request, timeout=30) as response:
                response.read(64 * 1024)
        except HTTPError as error:
            if error.code in (401, 403):
                raise ValueError("Emby refused the change: the API key needs administrator rights.") from None
            raise ValueError(f"Emby didn't accept the change (HTTP {error.code}). Turn the missing episodes "
                             "option on in Emby's settings for the TV library instead.") from None
        except OSError:
            raise ValueError("Emby did not answer. Check the Emby connection in Settings.") from None

    def tv_libraries(self):
        """Emby's TV libraries and whether each fills in missing episodes."""
        data = self.emby_get("Library/VirtualFolders", {})
        if not isinstance(data, list):
            raise ValueError("Emby returned an unexpected library list.")
        libraries = []
        for item in data[:200]:
            if not isinstance(item, dict) or item.get("CollectionType") != "tvshows":
                continue
            library_id = item.get("ItemId") or item.get("Id")
            options = item.get("LibraryOptions")
            if not isinstance(library_id, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,64}", library_id) or not isinstance(options, dict):
                continue
            libraries.append({"id": library_id, "name": str(item.get("Name") or "TV library")[:80],
                              "missing": options.get("ImportMissingEpisodes") is True, "options": options})
        return libraries

    def enable_missing(self, library_id):
        """Turn on ImportMissingEpisodes for one TV library, keeping all its other options,
        then start a library scan so Emby adds the missing episodes."""
        library = next((lib for lib in self.tv_libraries() if lib["id"] == library_id), None)
        if not library:
            raise ValueError("That TV library is no longer in Emby.")
        if not library["missing"]:
            self.emby_post("Library/VirtualFolders/LibraryOptions",
                           {"Id": library_id, "LibraryOptions": {**library["options"], "ImportMissingEpisodes": True}})
            if not next(lib for lib in self.tv_libraries() if lib["id"] == library_id)["missing"]:
                raise ValueError("Emby kept the option off. Turn it on in Emby's settings for the TV library instead.")
        self.emby_post("Library/Refresh")
        return library["name"]

    def find_series(self, query):
        data = self.emby_get("Items", {"IncludeItemTypes": "Series", "Recursive": "true", "SearchTerm": query,
                                       "Fields": "ProductionYear", "Limit": 20})
        items = data.get("Items") if isinstance(data, dict) else None
        return [{"id": item["Id"], "name": str(item.get("Name") or "")[:200],
                 "year": item.get("ProductionYear") if type(item.get("ProductionYear")) is int else None}
                for item in items or [] if isinstance(item, dict) and isinstance(item.get("Id"), str)
                and re.fullmatch(r"[A-Za-z0-9-]{1,64}", item["Id"])]

    def series(self, series_id):
        data = self.emby_get("Items", {"Ids": series_id, "Recursive": "true",
                                       "Fields": "ProviderIds,ProductionYear,Status"})
        items = data.get("Items") if isinstance(data, dict) else None
        return items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else None

    def all_series(self):
        data = self.emby_get("Items", {"IncludeItemTypes": "Series", "Recursive": "true",
                                       "Fields": "ProductionYear,ProviderIds,Status", "SortBy": "SortName", "Limit": 2000})
        items = data.get("Items") if isinstance(data, dict) else None
        return [item for item in items or [] if isinstance(item, dict) and isinstance(item.get("Id"), str)
                and re.fullmatch(r"[A-Za-z0-9-]{1,64}", item["Id"])]

    def episodes(self, series_id):
        data = self.emby_get(f"Shows/{series_id}/Episodes", {"Fields": "PremiereDate,Path", "EnableImages": "false"})
        items = data.get("Items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ValueError("Emby returned an unexpected episode list.")
        return items

    # Prowlarr
    def search(self, query):
        self.need("prowlarr")
        server, key = self.prowlarr
        data = self.pr.api_request(server, key, "search",
                                   {"query": query, "type": "search", "categories": TV_CATEGORY}, timeout=60)
        if not isinstance(data, list):
            raise ValueError("Prowlarr returned an unexpected search response.")
        return [r for r in data if isinstance(r, dict) and r.get("protocol", "torrent") == "torrent"]

    def fetch_torrent(self, release):
        """A magnet link or .torrent contents for a Prowlarr result: ("magnet", str) or ("torrent", bytes)."""
        magnet = release.get("magnetUrl")
        if isinstance(magnet, str) and magnet.startswith("magnet:?"):
            return "magnet", magnet
        url = release.get("downloadUrl")
        server, _ = self.prowlarr
        # Prowlarr's link carries its API key: fetch it only from the saved server, and only over
        # HTTPS (a link Prowlarr wrote as http:// for the same server and port is fetched as https://).
        parts = urlsplit(url) if isinstance(url, str) and len(url) <= 8192 else None
        if (not parts or parts.scheme not in ("http", "https") or parts.netloc != urlsplit(server).netloc
                or re.search(r"[\x00-\x20\x7f]", url)):
            raise ValueError("Prowlarr gave no download link for this release.")
        url = urlunsplit(("https", *parts[1:]))
        try:
            import ssl
            from urllib.request import HTTPSHandler, ProxyHandler, build_opener
            tls = ssl.create_default_context()
            if self.pr.SERVER_CERT.is_file():
                tls.load_verify_locations(cafile=self.pr.SERVER_CERT)
            opener = build_opener(ProxyHandler({}), self.pr.NoRedirect(), HTTPSHandler(context=tls))
            with opener.open(Request(url), timeout=60) as response:
                body = response.read(MAX_TORRENT + 1)
        except HTTPError as error:
            location = error.headers.get("Location", "") if error.code in (301, 302, 303, 307, 308) else ""
            if location.startswith("magnet:?"):
                return "magnet", location
            raise ValueError(f"Prowlarr could not fetch the release (HTTP {error.code}).") from None
        except OSError:
            raise ValueError("Prowlarr could not fetch the release.") from None
        if len(body) > MAX_TORRENT or not body.startswith(b"d"):
            raise ValueError("The release was not a usable .torrent file.")
        return "torrent", body

    # qBittorrent
    def add(self, kind, value, category):
        self.need("qbittorrent")
        self.qb.URL = self.qbit["server"]
        key = self.qbit["key"]
        if category:
            try:
                self.qb.api(key, "torrents/createCategory", form={"category": category, "savePath": ""})
            except self.qb.UserError:
                pass  # it exists already
        request = {"stopped": False, "category": category}
        if kind == "magnet":
            request["magnet"] = value
        else:
            request["torrent"] = base64.b64encode(value).decode()
        self.qb.add(key, request)

    def torrents(self):
        if not self.qbit:
            return {}
        self.qb.URL = self.qbit["server"]
        try:
            return {row["hash"]: row for row in self.qb.info(self.qbit["key"]) if isinstance(row, dict)}
        except (self.qb.UserError, ValueError):
            return {}


# ---------- TVmaze: the episode guide ----------
# TVmaze (https://www.tvmaze.com) is free and needs no key. Its published limit is at least 20
# calls every 10 seconds per address; this stays well below it (2 a second), backs off when told
# to (HTTP 429) and keeps each show's episode list for GUIDE_HOURS. Its data is CC BY-SA 4.0:
# the page credits TVmaze.
TVMAZE = os.environ.get("TVSHOWS_TVMAZE_URL", "https://api.tvmaze.com")
GUIDE_HOURS = 12
MIN_GAP = 0.5
_last_call = [0.0]


def tvmaze_get(path, params=None):
    """JSON from TVmaze, or None when it has no match (HTTP 404)."""
    from urllib.request import urlopen
    url = f"{TVMAZE}{path}" + (f"?{urlencode(params)}" if params else "")
    for attempt in range(4):
        wait = _last_call[0] + MIN_GAP - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_call[0] = time.monotonic()
        try:
            with urlopen(Request(url, headers={"User-Agent": "cockpit-media-manager TV Shows"}), timeout=20) as response:
                body = response.read(8 * 1024 * 1024 + 1)
            if len(body) > 8 * 1024 * 1024:
                raise ValueError("TVmaze sent more than expected.")
            return json.loads(body)
        except HTTPError as error:
            if error.code == 404:
                return None
            if error.code == 429 and attempt < 3:
                retry = error.headers.get("Retry-After", "")
                time.sleep(min(int(retry), 30) if retry.isdigit() else (2, 5, 10)[attempt])
                continue
            raise ValueError(f"TVmaze answered HTTP {error.code}.") from None
        except (OSError, ValueError) as error:
            if isinstance(error, ValueError) and "TVmaze" in str(error):
                raise
            raise ValueError("TVmaze did not answer. Check this server's internet access.") from None
    raise ValueError("TVmaze is busy; try again in a minute.")


def match_tvmaze(series):
    """TVmaze's show for an Emby series: by TheTVDB or IMDb id, else by exact name (and year)."""
    ids = series.get("ProviderIds") if isinstance(series.get("ProviderIds"), dict) else {}
    for key, param in (("Tvdb", "thetvdb"), ("Imdb", "imdb")):
        value = ids.get(key) or ids.get(key.upper()) or ids.get(key.lower())
        if isinstance(value, str) and re.fullmatch(r"(tt)?\d{1,12}", value):
            found = tvmaze_get("/lookup/shows", {param: value})
            if isinstance(found, dict) and type(found.get("id")) is int:
                return found
    name = str(series.get("Name") or "")
    bare = re.sub(r"\s*\((?:19|20)\d{2}\)\s*$", "", name).strip()
    year = series.get("ProductionYear")
    results = tvmaze_get("/search/shows", {"q": bare}) or []
    exact = [r["show"] for r in results if isinstance(r, dict) and isinstance(r.get("show"), dict)
             and normal(str(r["show"].get("name") or "")) == normal(bare)]
    if type(year) is int:
        dated = [s for s in exact if str(s.get("premiered") or "")[:4] == str(year)]
        if dated:
            return dated[0]
    return exact[0] if len(exact) == 1 else None


def guide(services, series_id, refresh=False):
    """The episode guide for an Emby series, cached: {"tvmaze": id or None, "url", "status", "episodes"}."""
    cache = STATE / "guide" / f"{series_id}.json"
    try:
        saved = json.loads(cache.read_text())
        if not refresh and time.time() - saved["at"] < GUIDE_HOURS * 3600:
            return saved
    except (OSError, ValueError, KeyError, TypeError):
        pass
    series = services.series(series_id)
    show = match_tvmaze(series) if series else None
    entry = {"at": int(time.time()), "tvmaze": None, "url": None, "status": None, "episodes": []}
    if show:
        episodes = tvmaze_get(f"/shows/{show['id']}/episodes") or []
        entry.update(tvmaze=show["id"], status=str(show.get("status") or "")[:40] or None,
                     url=show.get("url") if str(show.get("url") or "").startswith("https://www.tvmaze.com/") else None,
                     episodes=[{"season": e["season"], "episode": e["number"], "name": str(e.get("name") or "")[:200],
                                "airdate": e.get("airdate") or None, "airstamp": e.get("airstamp") or None}
                               for e in episodes if isinstance(e, dict) and type(e.get("season")) is int
                               and type(e.get("number")) is int and e["season"] >= 1])
    write_file(cache, entry)
    return entry


# ---------- releases: names, qualities and which one to take ----------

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


# ---------- what is missing ----------

def parse_time(value, date_only=False):
    if not isinstance(value, str) or not value:
        return None
    try:
        if date_only:
            day = datetime.date.fromisoformat(value[:10])
            return datetime.datetime(day.year, day.month, day.day, 23, 59, tzinfo=datetime.timezone.utc)
        moment = datetime.datetime.fromisoformat(value.replace("Z", "+00:00")[:25])
        return moment if moment.tzinfo else moment.replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return None


def episode_list(services, show, now=None, refresh=False):
    """A show's episodes as {season, episode, name, aired, hasAired, have}, specials left out, and
    where the list came from. The list is TVmaze's guide compared with the episodes Emby has on
    disk; when TVmaze doesn't know the show, it is Emby's own list (which includes missing
    episodes only when that option is on for the library)."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    on_disk, emby_episodes, virtual = set(), [], False
    for item in services.episodes(show["id"]):
        season, number = item.get("ParentIndexNumber"), item.get("IndexNumber")
        if type(season) is not int or type(number) is not int or season < 1:
            continue
        missing = item.get("LocationType") == "Virtual" or item.get("IsMissing") is True
        virtual = virtual or missing
        if not missing:
            last = item.get("IndexNumberEnd") if type(item.get("IndexNumberEnd")) is int else number
            on_disk.update((season, n) for n in range(number, max(number, min(last, number + 20)) + 1))
        aired = parse_time(item.get("PremiereDate"))
        emby_episodes.append({"season": season, "episode": number, "name": str(item.get("Name") or "")[:200],
                              "aired": aired.date().isoformat() if aired else None,
                              "hasAired": bool(aired and aired <= now), "have": not missing})
    problem = None
    try:
        entry = guide(services, show["id"], refresh) if hasattr(services, "series") else {"tvmaze": None}
    except ValueError as error:  # TVmaze unreachable or busy: Emby's own list, and say why
        entry, problem = {"tvmaze": None}, str(error)
    if not entry.get("tvmaze"):
        emby_episodes.sort(key=lambda e: (e["season"], e["episode"]))
        return emby_episodes, {"source": "Emby", "virtual": virtual, "problem": problem}
    episodes, listed = [], set()
    for e in entry["episodes"]:
        key = (e["season"], e["episode"])
        if key in listed:
            continue
        listed.add(key)
        aired = parse_time(e.get("airstamp")) or parse_time(e.get("airdate"), date_only=True)
        episodes.append({"season": key[0], "episode": key[1], "name": e["name"],
                         "aired": (e.get("airdate") or (aired.date().isoformat() if aired else None)),
                         "hasAired": bool(aired and aired <= now), "have": key in on_disk})
    # Files Emby has that the guide numbers differently still count as on disk.
    episodes += [e for e in emby_episodes if e["have"] and (e["season"], e["episode"]) not in listed]
    episodes.sort(key=lambda e: (e["season"], e["episode"]))
    return episodes, {"source": "TVmaze", "url": entry.get("url"), "status": entry.get("status")}


def code(season, episode=None):
    return f"S{season:02d}" + (f"E{episode:02d}" if episode is not None else "")


def request_state(show_id, season, episode, made, torrents, now):
    """Requested or downloading: this episode's own request, or its season pack's."""
    for key in (f"{show_id}:{code(season, episode)}", f"{show_id}:{code(season)}"):
        entry = made.get(key)
        if not entry:
            continue
        row = torrents.get(entry.get("hash") or "")
        if row:
            done = float(row.get("progress") or 0)
            return {"state": "downloaded" if done >= 1 else "downloading", "progress": round(done, 3),
                    "release": entry.get("title"), "quality": entry.get("quality")}
        if now - entry.get("at", 0) < COOLDOWN:
            return {"state": "requested", "release": entry.get("title"), "quality": entry.get("quality")}
    return None


def show_status(services, show, made=None, torrents=None, refresh=False, misses=None):
    made = requests_made() if made is None else made
    torrents = services.torrents() if torrents is None else torrents
    misses = not_found() if misses is None else misses
    episodes, source = episode_list(services, show, refresh=refresh)
    now = time.time()
    for e in episodes:
        e["state"] = "have" if e["have"] else ("missing" if e["hasAired"] else "unaired")
        if e["state"] == "missing":
            extra = request_state(show["id"], e["season"], e["episode"], made, torrents, now)
            if extra:
                e.update(extra)
        miss = misses.get(f"{show['id']}:{code(e['season'], e['episode'])}")
        if e["state"] == "missing" and miss:
            e["notFound"] = {"tries": miss["tries"], "at": miss["at"], "next": next_try(miss)}
    wanted_seasons = {e["season"] for e in episodes if e["state"] == "missing"}
    packs = {str(season): {"tries": miss["tries"], "at": miss["at"], "next": next_try(miss)}
             for season in sorted(wanted_seasons) for miss in [misses.get(f"{show['id']}:{code(season)}")] if miss}
    counts = {"have": sum(e["have"] for e in episodes),
              "missing": sum(not e["have"] and e["hasAired"] for e in episodes),
              "unaired": sum(not e["have"] and not e["hasAired"] for e in episodes),
              "wanted": sum(e["state"] == "missing" for e in episodes)}
    return {"episodes": episodes, "counts": counts, "source": source, "packs": packs,
            "emptyHint": source["source"] == "Emby" and not source.get("virtual") and counts["have"] > 0}


# ---------- fetching ----------

def plan(episodes, waiting=frozenset()):
    """What to search for: a season pack when more than half of a season's aired episodes are
    missing, otherwise single episodes. Episodes already requested are left out, and so is
    anything in `waiting` (codes such as "S01E02" or "S01" not found lately): when the season
    pack is waiting, its episodes are searched for one by one."""
    seasons = {}
    for e in episodes:
        if e["hasAired"]:
            seasons.setdefault(e["season"], []).append(e)
    steps = []
    for season, items in sorted(seasons.items()):
        wanted = [e for e in items if e["state"] == "missing"]
        if not wanted:
            continue
        ready = [e["episode"] for e in wanted if code(season, e["episode"]) not in waiting]
        missing = [e for e in items if e["state"] not in ("have", "unaired")]
        if len(missing) * 2 > len(items) and len(items) > 1 and code(season) not in waiting:
            steps.append({"season": season, "episode": None, "fallback": ready})
        else:
            steps.extend({"season": season, "episode": number} for number in ready)
    return steps


class Stop(Exception):
    """Prowlarr or qBittorrent itself is failing: nothing more can be fetched in this run."""


class Run:
    """What the shows in one run share: the requests made, the searches that found nothing,
    qBittorrent's torrents and the number of Prowlarr searches left."""

    def __init__(self, services, backoff, searches=MAX_SEARCHES):
        self.services, self.backoff, self.left = services, backoff, searches
        self.made, self.misses = requests_made(), not_found()
        self.torrents = services.torrents()
        self.category = settings()["category"]
        self.last_error = None


class Fetch:
    """Fetching what one show is missing, one Prowlarr search at a time, so that a run can share
    its searches fairly between shows."""

    def __init__(self, run, show, only_season=None, only_episode=None):
        services = run.services
        services.need("emby", "prowlarr", "qbittorrent")
        self.run, self.show = run, show
        status = show_status(services, show, run.made, run.torrents, misses=run.misses)
        episodes = status["episodes"]
        self.forget_found(episodes)
        self.aired = collections.Counter(e["season"] for e in episodes if e["hasAired"])
        if only_season is not None:
            episodes = [e for e in episodes if e["season"] == only_season
                        and (only_episode is None or e["episode"] == only_episode)]
            if only_episode is not None:  # asked for by hand: retry even if requested before
                for e in episodes:
                    if not e["have"] and e["hasAired"]:
                        e["state"] = "missing"
                        e.pop("release", None)
        waiting = set()
        if run.backoff:  # a check of the whole watch list waits; a show asked for by hand doesn't
            now = time.time()
            prefix = f"{show['id']}:"
            waiting = {key[len(prefix):] for key, entry in run.misses.items()
                       if key.startswith(prefix) and now < next_try(entry) - BACKOFF_SLACK}
        self.queue = collections.deque(plan(episodes, waiting))
        # Wanted episodes left out because they (and their season pack) weren't found lately.
        planned = {(s["season"], s["episode"]) for s in self.queue}
        packs = {s["season"] for s in self.queue if s["episode"] is None}
        self.waiting = sum(e["state"] == "missing" and e["season"] not in packs
                           and (e["season"], e["episode"]) not in planned for e in episodes)
        self.names = show_names(show["name"], show.get("year"))
        self.bare = re.sub(r"\s*\((?:19|20)\d{2}\)\s*$", "", show["name"]).strip()
        self.allowed = valid_qualities(show.get("qualities") or DEFAULTS["qualities"])
        self.sent, self.notfound, self.errors = [], [], []
        show["checked"] = int(time.time())
        show["missing"] = status["counts"]["missing"]

    def forget_found(self, episodes):
        """Drop the not-found record of anything this show no longer wants."""
        prefix = f"{self.show['id']}:"
        wanted = {code(e["season"], e["episode"]) for e in episodes if e["state"] == "missing"}
        wanted |= {code(e["season"]) for e in episodes if e["state"] == "missing"}
        stale = [key for key in self.run.misses if key.startswith(prefix) and key[len(prefix):] not in wanted]
        for key in stale:
            del self.run.misses[key]
        if stale:
            write("notfound", self.run.misses)

    def step(self):
        """One Prowlarr search, and the release it finds sent to qBittorrent."""
        run, services = self.run, self.run.services
        task = self.queue.popleft()
        season, episode = task["season"], task["episode"]
        key = f"{self.show['id']}:{code(season, episode)}"
        progress(f"Searching Prowlarr for {self.bare} {code(season, episode)}…")
        try:
            results = services.search(f"{normal(self.bare)} {code(season, episode)}")
        except (ValueError, OSError, services.pr.ApiError) as error:
            self.errors.append(f"{code(season, episode)}: {error}")
            raise Stop(str(error)) from None
        skipped = {}
        release, q = pick(results, self.names, season, episode, self.allowed, self.aired.get(season, 1), skipped)
        if not release:
            tries = run.misses.get(key, {}).get("tries", 0) + 1
            run.misses[key] = {"at": int(time.time()), "tries": tries}
            write("notfound", run.misses)
            notes = [f"{n} looked fake" if why == "fake" else f"{n} had an unlikely size"
                     for why, n in sorted(skipped.items())]
            self.notfound.append(f"{code(season)} season pack" if episode is None else code(season, episode))
            if notes:
                self.notfound[-1] += f" (left out: {', '.join(notes)})"
            if episode is None:
                self.queue.extendleft({"season": season, "episode": n} for n in reversed(task["fallback"]))
            return
        try:
            kind, value = services.fetch_torrent(release)
            services.add(kind, value, run.category)
        except (ValueError, OSError, services.pr.ApiError, services.qb.UserError) as error:
            self.errors.append(f"{code(season, episode)}: {error}")
            repeated, run.last_error = run.last_error == str(error), str(error)
            if repeated:  # the same problem twice in a row: the service, not this release
                raise Stop(str(error)) from None
            return
        run.last_error = None
        run.made[key] = {"at": int(time.time()), "title": release["title"][:300], "quality": q,
                         "hash": info_hash(kind, value)}
        write("requests", run.made)
        if run.misses.pop(key, None):
            write("notfound", run.misses)
        self.sent.append({"code": code(season, episode), "release": release["title"][:300], "quality": QUALITY_LABELS[q]})

    def outcome(self):
        return {"show": self.show["name"], "sent": self.sent, "notFound": self.notfound, "errors": self.errors,
                "waiting": self.waiting, "limited": bool(self.queue)}


def fetch(services, show, only_season=None, only_episode=None, searches=MAX_SEARCHES):
    """Search for and send what one show is missing, at once: Get missing on a show, season or
    episode. Returns what happened."""
    job = Fetch(Run(services, backoff=False, searches=searches), show, only_season, only_episode)
    while job.queue and job.run.left > 0:
        job.run.left -= 1
        try:
            job.step()
        except Stop:
            break
    return job.outcome()


def library_check(services):
    """Every show in Emby: episodes on disk, missing and not yet aired, from the episode guide.
    Only lists; nothing is fetched."""
    services.need("emby")
    watched = {show["id"] for show in watchlist()}
    series = services.all_series()
    shows = []
    for n, item in enumerate(series, 1):
        name = str(item.get("Name") or "")[:200]
        progress(f"Checking {name} ({n} of {len(series)})…")
        show = {"id": item["Id"], "name": name,
                "year": item.get("ProductionYear") if type(item.get("ProductionYear")) is int else None}
        try:
            episodes, source = episode_list(services, show)
            shows.append({**show, "watched": show["id"] in watched, "source": source["source"],
                          "status": source.get("status") or (item.get("Status") if isinstance(item.get("Status"), str) else None),
                          "have": sum(e["have"] for e in episodes),
                          "missing": sum(not e["have"] and e["hasAired"] for e in episodes),
                          "unaired": sum(not e["have"] and not e["hasAired"] for e in episodes)})
        except ValueError as error:
            shows.append({**show, "watched": show["id"] in watched, "error": str(error)[:200]})
    result = {"at": int(time.time()), "shows": shows}
    write("library-check", result)
    return result


def run_all(services, reason):
    """Get missing for every watched show. Shows checked longest ago (or never) go first, and
    the searches are shared out one per show in turn, so a long watch list can't starve the
    shows at its end. What wasn't found lately waits (see NOT_FOUND_HOURS)."""
    shows = sorted(watchlist(), key=lambda show: show.get("checked") or 0)
    run = Run(services, backoff=True)
    watched = {f"{show['id']}:" for show in shows}
    gone = [key for key in run.misses if key[:key.index(":") + 1] not in watched]
    for key in gone:
        del run.misses[key]
    if gone:
        write("notfound", run.misses)
    jobs, outcomes, turn, stopped, last_problem = {}, {}, list(shows), None, None
    while turn and run.left > 0 and not stopped:
        for show in list(turn):
            if run.left <= 0:
                break
            job = jobs.get(show["id"])
            if job is None:
                progress(f"Checking {show['name']} ({len(jobs) + len(outcomes) + 1} of {len(shows)})…")
                try:
                    job = jobs[show["id"]] = Fetch(run, show)
                except (ValueError, OSError) as error:
                    outcomes[show["id"]] = {"show": show["name"], "sent": [], "notFound": [], "errors": [str(error)],
                                            "waiting": 0, "limited": False}
                    turn.remove(show)
                    if str(error) == last_problem:  # Emby is down: every show would fail the same way
                        stopped = str(error)
                        break
                    last_problem = str(error)
                    continue
                last_problem = None
            if job.queue:
                run.left -= 1
                try:
                    job.step()
                except Stop as error:
                    stopped = str(error)
                    break
            if not job.queue:
                turn.remove(show)
    for show_id, job in jobs.items():
        outcomes[show_id] = job.outcome()
    save_checks([show for show in shows if show["id"] in jobs])
    listed = [outcomes[show["id"]] for show in shows if show["id"] in outcomes]
    waiting = sum(show["id"] not in outcomes or outcomes[show["id"]]["limited"] for show in shows)
    summary = {"at": int(time.time()), "reason": reason, "outcomes": listed,
               "sent": sum(len(o["sent"]) for o in listed), "limited": run.left <= 0 and waiting > 0,
               "waiting": waiting, "stopped": stopped}
    write("last-run", summary)
    return summary


# ---------- requests from the page ----------

def find_show(shows, show_id):
    for show in shows:
        if show["id"] == show_id:
            return show
    raise ValueError("That show is not on the watch list.")


def handle(request):
    action = request.get("action")
    if action == "settings":
        services = Services()
        return {"settings": settings(), "shows": watchlist(), "lastRun": read("last-run", None),
                "connections": services.configured(), "qualities": list(QUALITIES)}
    if action == "save-settings":
        current = settings()
        if type(request.get("auto")) is not bool or request.get("interval") not in INTERVALS:
            raise ValueError("Choose whether to check automatically and how often.")
        category = request.get("category", current["category"])
        if not isinstance(category, str) or not re.fullmatch(r"[A-Za-z0-9 ._-]{0,60}", category):
            raise ValueError("The qBittorrent category may use letters, numbers, spaces, dots, dashes and underscores.")
        current.update(auto=request["auto"], interval=request["interval"], category=category.strip(),
                       qualities=valid_qualities(request.get("qualities", current["qualities"])))
        write("settings", current)
        return {"settings": current}
    if action == "emby-tv-libraries":
        return {"libraries": [{k: lib[k] for k in ("id", "name", "missing")} for lib in Services().tv_libraries()]}
    if action == "emby-enable-missing":
        library_id = valid_id(request.get("id"))
        services = Services()
        name = services.enable_missing(library_id)
        return {"name": name, "libraries": [{k: lib[k] for k in ("id", "name", "missing")} for lib in services.tv_libraries()]}
    if action == "search-series":
        query = request.get("query")
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 100:
            raise ValueError("Enter part of a show's name.")
        return {"matches": Services().find_series(query.strip())}
    if action == "library-results":
        return read("library-check", None)
    shows = watchlist()
    if action == "status" and not any(s["id"] == request.get("id") for s in shows):
        # A show from the library check that isn't watched: its episodes, without fetching.
        checked = read("library-check", {}) or {}
        found = next((s for s in checked.get("shows", []) if s["id"] == valid_id(request.get("id"))), None)
        if not found:
            raise ValueError("That show is not on the watch list.")
        show = {"id": found["id"], "name": found["name"], "year": found.get("year")}
        return {**show_status(Services(), show, refresh=request.get("refresh") is True), "watched": False}
    if action == "add-show":
        show_id = valid_id(request.get("id"))
        name, year = request.get("name"), request.get("year")
        if not isinstance(name, str) or not 1 <= len(name) <= 200 or (year is not None and type(year) is not int):
            raise ValueError("Invalid show.")
        if any(s["id"] == show_id for s in shows):
            raise ValueError(f"{name} is already on the watch list.")
        if len(shows) >= MAX_SHOWS:
            raise ValueError(f"The watch list holds up to {MAX_SHOWS} shows.")
        shows.append({"id": show_id, "name": name, "year": year,
                      "qualities": valid_qualities(request.get("qualities") or settings()["qualities"])})
        shows.sort(key=lambda s: normal(s["name"]))
        write("watchlist", shows)
        return {"shows": shows}
    show = find_show(shows, valid_id(request.get("id")))
    if action == "remove-show":
        shows.remove(show)
        write("watchlist", shows)
        return {"shows": shows}
    if action == "set-qualities":
        show["qualities"] = valid_qualities(request.get("qualities"))
        write("watchlist", shows)
        return {"shows": shows}
    if action == "status":
        services = Services()
        result = show_status(services, show, refresh=request.get("refresh") is True)
        show["missing"] = result["counts"]["missing"]
        save_checks([show])
        return {**result, "watched": True}
    raise ValueError("Invalid TV Shows request.")


def locked(work):
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (STATE / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("TV Shows is already searching. Try again when it finishes.") from None
        return work()


def main(request):
    action = request.get("action")
    if action == "fetch":
        def work():
            shows = watchlist()
            show = find_show(shows, valid_id(request.get("id")))
            season, episode = request.get("season"), request.get("episode")
            if season is not None and (type(season) is not int or not 0 < season < 1000):
                raise ValueError("Invalid season.")
            if episode is not None and (season is None or type(episode) is not int or not 0 < episode < 10000):
                raise ValueError("Invalid episode.")
            outcome = fetch(Services(), show, season, episode)
            save_checks([show])
            return outcome
        return locked(work)
    if action == "library-check":
        return locked(lambda: library_check(Services()))
    if action == "fetch-all":
        return locked(lambda: run_all(Services(), "manual"))
    return handle(request)


def scheduled():
    current = settings()
    if not current["auto"] or not watchlist():
        return
    last = read("last-scheduled", 0)
    if time.time() - last < current["interval"] * 3600 - 300:
        return
    write("last-scheduled", int(time.time()))
    try:
        locked(lambda: run_all(Services(), "automatic"))
    except ValueError as error:
        print(error, file=sys.stderr)


if __name__ == "__main__":
    if sys.argv[1:] == ["scheduled"]:
        scheduled()
        sys.exit(0)
    try:
        emit({"result": main(json.loads(sys.stdin.buffer.readline(65536)))})
    except Exception as error:  # the service helpers raise their own error types
        emit({"error": str(error) or "TV Shows could not finish the request."})
