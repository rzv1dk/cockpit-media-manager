#!/usr/bin/python3
"""TV Shows checks of the whole watch list, with stand-in services: shows checked longest ago go
first, searches are shared out one show at a time, searches that found nothing wait longer each
time (but not when asked for by hand), and a failing service stops the run. Nothing is
contacted and only a temporary state folder is written."""
import io
import os
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))
folder = tempfile.TemporaryDirectory()
os.environ["XDG_STATE_HOME"] = folder.name
import tvshows as tv  # noqa: E402
import tvshows_releases as releases  # noqa: E402

HOUR = 3600


class FakeError(Exception):
    pass


class Fake:
    """Emby where every show has season 1 (4 episodes, 3 missing: a season pack is wanted) and
    season 2 (4 episodes, 1 missing). Prowlarr offers only what `releases` holds."""
    pr = type("pr", (), {"ApiError": FakeError})
    qb = type("qb", (), {"UserError": FakeError})

    def __init__(self, releases=(), fail=None, on_search=None):
        self.releases, self.fail, self.on_search = list(releases), fail, on_search
        self.searches, self.added = [], []

    def need(self, *names):
        pass

    def episodes(self, series_id):
        return [{"ParentIndexNumber": season, "IndexNumber": n, "Name": f"Episode {n}",
                 "PremiereDate": "2022-02-18T00:00:00Z", "LocationType": "Virtual" if n <= missing else "FileSystem"}
                for season, missing in ((1, 3), (2, 1)) for n in range(1, 5)]

    def search(self, query):
        self.searches.append(query)
        if self.on_search:
            self.on_search(query)
        if self.fail:
            raise FakeError(self.fail)
        return [r for r in self.releases if tv.normal(r["title"]).startswith(query.lower())]

    def fetch_torrent(self, release):
        return "magnet", "magnet:?xt=urn:btih:" + "ab" * 20

    def add(self, kind, value, category):
        self.added.append(value)

    def torrents(self):
        return {}


def release(title, size=2 * releases.GB):
    return {"title": title, "seeders": 10, "size": size}


def run(fake, reason="automatic"):
    with redirect_stdout(io.StringIO()):
        return tv.run_all(fake, reason)


def shows(count, checked=None):
    return [{"id": f"show{n:03d}", "name": f"Show {n:03d}", "year": None, "qualities": ["1080"],
             **({"checked": checked[n]} if checked and n in checked else {})} for n in range(count)]


def shows_searched(fake):
    return [query.rsplit(" ", 1)[0] for query in fake.searches]


# Fairness: shows checked longest ago (or never) go first, one search each in turn.
tv.write("watchlist", shows(3, {0: 300, 1: 100}))  # show 2 was never checked
fake = Fake()
summary = run(fake)
assert fake.searches[:6] == ["show 002 S01", "show 001 S01", "show 000 S01",
                             "show 002 S01E01", "show 001 S01E01", "show 000 S01E01"], fake.searches
assert len(fake.searches) == 15 and not summary["limited"] and summary["waiting"] == 0, summary
assert [o["show"] for o in summary["outcomes"]] == ["Show 002", "Show 001", "Show 000"]
assert summary["outcomes"][0]["notFound"] == ["S01 season pack", "S01E01", "S01E02", "S01E03", "S02E01"]
assert all(s["checked"] > 1000 and s["missing"] == 4 for s in tv.watchlist())

# A long watch list: the 30 searches go one to each of the 30 shows checked longest ago, and the
# rest are first in line next time.
tv.write("notfound", {})
tv.write("watchlist", shows(35, {n: 1000 + n for n in range(35)}))
fake = Fake()
summary = run(fake)
assert len(fake.searches) == tv.MAX_SEARCHES == 30
assert shows_searched(fake) == [f"show {n:03d}" for n in range(30)], fake.searches
assert summary["limited"] and summary["waiting"] == 35, summary  # 30 with searches left, 5 not reached
fake = Fake()
run(fake)
assert shows_searched(fake)[:5] == [f"show {n:03d}" for n in range(30, 35)], fake.searches
assert shows_searched(fake)[5:] == [f"show {n:03d}" for n in range(25)], "then the next oldest, in turn"

# Back-off: what wasn't found isn't searched again automatically until its wait is over.
tv.write("notfound", {})
tv.write("watchlist", shows(1))
fake = Fake()
run(fake)
assert len(fake.searches) == 5
misses = tv.not_found()
assert set(misses) == {"show000:S01", "show000:S01E01", "show000:S01E02", "show000:S01E03", "show000:S02E01"}
assert all(entry["tries"] == 1 for entry in misses.values())
fake = Fake()
summary = run(fake)
assert fake.searches == [] and summary["outcomes"][0]["waiting"] == 4, summary
status = tv.show_status(Fake(), tv.watchlist()[0])
episode = next(e for e in status["episodes"] if (e["season"], e["episode"]) == (1, 1))
assert episode["state"] == "missing" and episode["notFound"]["tries"] == 1, episode
assert episode["notFound"]["next"] - episode["notFound"]["at"] == 6 * HOUR
assert status["packs"]["1"]["tries"] == 1 and status["counts"]["wanted"] == 4

# Seven hours on: due again, and the next wait is 12 hours. Release S01E02 appears meanwhile.
tv.write("notfound", {key: {"at": entry["at"] - 7 * HOUR, "tries": 1} for key, entry in tv.not_found().items()})
fake = Fake([release("Show.000.S01E02.1080p.WEB")])
summary = run(fake)
assert len(fake.searches) == 5 and [s["code"] for s in summary["outcomes"][0]["sent"]] == ["S01E02"], summary
misses = tv.not_found()
assert "show000:S01E02" not in misses, "found: forgotten"
entry = misses["show000:S01E01"]
assert entry["tries"] == 2 and tv.next_try(entry) - entry["at"] == 12 * HOUR
# Only the season pack is due: its episodes still wait, so only the pack is searched.
misses["show000:S01"]["at"] -= 13 * HOUR
tv.write("notfound", misses)
fake = Fake()
run(fake)
assert fake.searches == ["show 000 S01"], fake.searches
# A season pack that waits: its episodes that are due are searched one by one.
misses = tv.not_found()
misses["show000:S01E01"]["at"] -= 13 * HOUR
tv.write("notfound", misses)
fake = Fake()
run(fake)
assert fake.searches == ["show 000 S01E01"], fake.searches

# Get missing on the show, a season or an episode searches straight away, and counts the try.
fake = Fake()
with redirect_stdout(io.StringIO()):
    outcome = tv.fetch(fake, tv.watchlist()[0])
assert fake.searches == ["show 000 S01", "show 000 S01E01", "show 000 S01E03", "show 000 S02E01"], fake.searches
assert outcome["waiting"] == 0
fake = Fake()
with redirect_stdout(io.StringIO()):
    tv.fetch(fake, tv.watchlist()[0], 2, 1)
assert fake.searches == ["show 000 S02E01"] and tv.not_found()["show000:S02E01"]["tries"] == 4
# Not found says why releases that were offered were left out.
fake = Fake([release("Show.000.S02E01.1080p.WEB", 50 * releases.MB), release("Show.000.S02E01.1080p.WEB.exe")])
with redirect_stdout(io.StringIO()):
    outcome = tv.fetch(fake, tv.watchlist()[0], 2, 1)
assert outcome["notFound"] == ["S02E01 (left out: 1 looked fake, 1 had an unlikely size)"], outcome

# Removed shows' records are dropped at the next check.
tv.write("watchlist", shows(0))
run(Fake())
assert tv.not_found() == {}

# Prowlarr failing stops the run at once, instead of failing every search.
tv.write("watchlist", shows(3))
fake = Fake(fail="Prowlarr could not be reached or did not respond in time.")
summary = run(fake)
assert len(fake.searches) == 1 and summary["stopped"] == fake.fail, summary
assert summary["outcomes"][0]["errors"] == [f"S01: {fake.fail}"] and summary["waiting"] == 3, summary
assert tv.not_found() == {}, "a failed search is not a search that found nothing"

# qBittorrent failing the same way twice in a row stops the run too.
tv.write("watchlist", shows(3))
fake = Fake([release(f"Show.{n:03d}.S01.1080p.WEB", 20 * releases.GB) for n in range(3)])


def refuse(*args):
    raise FakeError("qBittorrent did not respond.")


fake.add = refuse
summary = run(fake)
assert len(fake.searches) == 2 and summary["stopped"] == "qBittorrent did not respond.", summary

# Emby failing for every show stops the run after the second show.
tv.write("watchlist", shows(5))
fake = Fake()


def emby_down(series_id):
    raise ValueError("Emby did not answer.")


fake.episodes = emby_down
summary = run(fake)
assert len(summary["outcomes"]) == 2 and summary["stopped"] == "Emby did not answer.", summary

# A show added while a check runs stays on the watch list.
tv.write("notfound", {})
tv.write("watchlist", shows(1))
added = {"id": "late01", "name": "Late Show", "year": None, "qualities": ["720"]}


def add_during_check(query):
    if not any(s["id"] == added["id"] for s in tv.watchlist()):
        tv.write("watchlist", tv.watchlist() + [added])


run(Fake(on_search=add_during_check))
saved = {s["id"]: s for s in tv.watchlist()}
assert "late01" in saved and saved["show000"]["checked"] > 1000 and "checked" not in saved["late01"], saved

# A damaged not-found file is ignored.
tv.write("notfound", {"x": 1, "show000:S01": {"at": "soon", "tries": 1}, "../x:S01": {"at": 1, "tries": 1},
                      "show000:S01E01": {"at": 1, "tries": 2}})
assert tv.not_found() == {"show000:S01E01": {"at": 1, "tries": 2}}
folder.cleanup()
print("TV Shows fair sharing of searches, not-found back-off and run stopping tests passed.")
