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
import datetime
import fcntl
import json
import re
import sys
import time

from tvshows_guide import guide
from tvshows_releases import normal, show_names, pick, info_hash
from tvshows_services import Services
from tvshows_state import (
    STATE, QUALITIES, QUALITY_LABELS, INTERVALS, COOLDOWN, MAX_SEARCHES, BACKOFF_SLACK, MAX_SHOWS, DEFAULTS, emit,
    progress, read, write, settings, watchlist, requests_made, not_found, next_try, save_checks, valid_qualities,
    valid_id)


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
