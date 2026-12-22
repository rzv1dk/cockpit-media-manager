"""The episode guide for TV Shows, from TVmaze, kept for GUIDE_HOURS."""

import json
import os
import re
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request

from tvshows_state import STATE, write_file
from tvshows_releases import normal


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
