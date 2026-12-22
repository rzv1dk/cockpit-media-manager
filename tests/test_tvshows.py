#!/usr/bin/python3
"""TV Shows tests with stand-in Emby, Prowlarr and qBittorrent: nothing is contacted and only a
temporary state folder is written."""
import hashlib
import io
import os
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))
folder = tempfile.TemporaryDirectory()
os.environ["XDG_STATE_HOME"] = folder.name
import tvshows as tv  # noqa: E402
import tvshows_releases as releases  # noqa: E402

# Qualities and release names.
assert releases.quality("Show.S01E02.2160p.WEB-DL") == "2160" and releases.quality("Show S01E02 4K HDR") == "2160"
assert releases.quality("Show.S01E02.1080p.WEB") == "1080" and releases.quality("Show.S01E02.720p.HDTV") == "720"
assert releases.quality("Show.S01E02.HDTV.x264") is None and releases.quality("Show.S01E02.10800p") is None
assert releases.covers("Severance.S01E02.1080p", 1, 2) and not releases.covers("Severance.S01E12.1080p", 1, 2)
assert releases.covers("Severance S01E01-E03 1080p", 1, 2), "a multi-episode release covers the episodes inside"
assert not releases.covers("Severance.S02E02.1080p", 1, 2)
assert releases.covers("Severance.S01.1080p.WEB", 1, None) and not releases.covers("Severance.S01E01.1080p", 1, None)
assert not releases.covers("Severance.S01-S02.1080p", 1, None) and not releases.covers("Severance.S02.1080p", 1, None)
assert tv.show_names("The Office (US)", 2005) == {"the office us", "the office us 2005"}
assert tv.show_names("Severance (2022)", 2022) == {"severance", "severance 2022"}


def release(title, seeders=10, magnet=None, size=1500 * releases.MB):
    return {"title": title, "seeders": seeders, "size": size,
            "magnetUrl": magnet or f"magnet:?xt=urn:btih:{hashlib.sha1(title.encode()).hexdigest()}"}


names = tv.show_names("Severance", 2022)
results = [release("Severance.S01E02.720p.WEB", 500), release("Severance.S01E02.1080p.WEB", 20),
           release("Severance.S01E02.2160p.WEB", 900), release("Severance.S01E02.1080p.HEVC", 40),
           release("Severance.S01E02.1080p.Dead", 0), release("Not.Severance.S01E02.1080p", 999)]
chosen, q = tv.pick(results, names, 1, 2, ["1080", "720"])
assert q == "1080" and chosen["title"] == "Severance.S01E02.1080p.HEVC", "highest allowed quality, then most seeders"
chosen, q = tv.pick(results, names, 1, 2, ["2160", "1080", "720"])
assert q == "2160"
chosen, q = tv.pick(results[:1], names, 1, 2, ["1080", "720"])
assert q == "720", "falls back to a lower quality that was allowed"
assert tv.pick(results[:1], names, 1, 2, ["1080"]) == (None, None), "never a quality that wasn't chosen"
assert tv.pick([release("Severanced.S01E02.1080p")], names, 1, 2, ["1080"])[0] is None, "another show's name"

# Release sizes: none, zero or unbelievable for one episode at that quality are left out.
skipped = {}
assert tv.pick([release("Severance.S01E02.1080p.A", size=None), release("Severance.S01E02.1080p.B", size=0),
                release("Severance.S01E02.1080p.C", size=150 * releases.MB), release("Severance.S01E02.1080p.D", size=11 * releases.GB),
                {"title": "Severance.S01E02.1080p.E", "seeders": 5}],
               names, 1, 2, ["1080"], skipped=skipped) == (None, None)
assert skipped == {"size": 5}, skipped
small = [release("Severance.S01E02.2160p.WEB", 900, size=800 * releases.MB), release("Severance.S01E02.720p.WEB", 5, size=3 * releases.GB)]
assert tv.pick(small, names, 1, 2, ["2160", "720"])[1] == "720", "a 4K episode under 1 GB is not believable"
assert tv.pick([release("Severance.S01E02.720p.WEB", size=90 * releases.MB)], names, 1, 2, ["720"])[0] is None
assert tv.pick([release("Severance.S01E02.2160p.WEB", size=25 * releases.GB)], names, 1, 2, ["2160"])[1] == "2160"
# A multi-episode release may be as large as its episodes together.
assert releases.span("Severance S01E01-E03 1080p", 1, 2) == 3 and releases.span("Severance.S01E02.1080p", 1, 2) == 1
assert tv.pick([release("Severance.S01E01-E03.1080p", size=25 * releases.GB)], names, 1, 2, ["1080"])[1] == "1080"
assert tv.pick([release("Severance.S01E02.1080p", size=25 * releases.GB)], names, 1, 2, ["1080"])[0] is None
# A season pack is measured against the season's aired episodes.
pack = [release("Severance.S01.1080p.WEB", size=1500 * releases.MB)]
assert tv.pick(pack, names, 1, None, ["1080"], aired=10)[0] is None, "1.5 GB is too small for ten 1080p episodes"
assert tv.pick(pack, names, 1, None, ["1080"], aired=7)[1] == "1080", "but enough for seven"
assert tv.pick([release("Severance.S01.1080p.WEB", size=15 * releases.GB)], names, 1, None, ["1080"], aired=10)[1] == "1080"
assert tv.pick([release("Severance.S01.1080p.WEB", size=120 * releases.GB)], names, 1, None, ["1080"], aired=10)[0] is None
# Fakes: password-protected archives, key generators and programs.
skipped = {}
fakes = [release("Severance.S01E02.1080p.WEB.exe", 999), release("Severance S01E02 1080p PASSWORDED", 999),
         release("Severance.S01E02.1080p.KEYGEN", 999), release("Severance.S01E02.1080p.mkv.lnk", 999),
         release("Severance.S01E02.1080p.Password.Protected.rar", 999), release("Severance.S01E02.1080p.WEB", 3)]
chosen, q = tv.pick(fakes, names, 1, 2, ["1080"], skipped=skipped)
assert chosen["title"] == "Severance.S01E02.1080p.WEB" and skipped == {"fake": 5}, (chosen, skipped)
assert tv.pick([release("Password.S01E02.1080p.WEB")], tv.show_names("Password", None), 1, 2, ["1080"])[1] == "1080", \
    "a show called Password is not a fake"
assert tv.pick([release("Password.S01E02.1080p.WEB.exe")], tv.show_names("Password", None), 1, 2, ["1080"])[0] is None

# Info hashes: magnet (hex and base32) and a .torrent's info dictionary.
assert tv.info_hash("magnet", "magnet:?xt=urn:btih:" + "AB" * 20 + "&dn=x") == "ab" * 20
assert tv.info_hash("magnet", "magnet:?xt=urn:btih:" + "A" * 32) == "00" * 20
info = b"d6:lengthi5e4:name3:abc12:piece lengthi16384e6:pieces20:" + b"x" * 20 + b"e"
torrent = b"d8:announce3:url4:info" + info + b"e"
assert tv.info_hash("torrent", torrent) == hashlib.sha1(info).hexdigest()
assert tv.info_hash("torrent", b"d4:junki1ee") is None
# A hostile .torrent from an indexer: refused quickly, never looping, recursing or reading past the end.
started = time.monotonic()
for hostile in (b"d1:a-3:xxxe", b"d1:a+3:xxxe", b"d1:a 3:xxxe", b"d1:a1_0:xxxe", b"d4:infol" + b"l" * 100000,
                b"d4:info" + b"d" * 100000, b"d" + b"l" * 100000, b"d4:info99:short", b"d4:infoi1x2e",
                b"di1e4:infoe", b"d4:info", b"d4:info" + b"9" * 5000 + b":x", b"d4:infoi" + b"9" * 5000 + b"e"):
    assert tv.info_hash("torrent", hostile) is None, hostile[:20]
assert time.monotonic() - started < 5, "hostile .torrent files are refused quickly"
deep = b"d4:info" + b"l" * releases.BENCODE_DEPTH + b"e" * releases.BENCODE_DEPTH + b"e"
assert tv.info_hash("torrent", deep) == hashlib.sha1(b"l" * releases.BENCODE_DEPTH + b"e" * releases.BENCODE_DEPTH).hexdigest()


# The .torrent link Prowlarr gives carries its API key: only the saved Prowlarr server is asked, over HTTPS.
class Opened(Exception):
    pass


def opened_url(link, server="https://prowlarr.test:9696"):
    import urllib.request
    services = object.__new__(tv.Services)
    services.prowlarr = (server, "0" * 32)
    services.pr = type("pr", (), {"SERVER_CERT": Path(folder.name) / "no-cert.pem", "NoRedirect": urllib.request.HTTPRedirectHandler})
    real = urllib.request.build_opener

    class Opener:
        def open(self, request, timeout):
            raise Opened(request.full_url)
    urllib.request.build_opener = lambda *handlers: Opener()
    try:
        services.fetch_torrent({"downloadUrl": link})
    except Opened as sent:
        return str(sent)
    except ValueError:
        return None
    finally:
        urllib.request.build_opener = real
    raise AssertionError("fetch_torrent neither fetched nor refused")


assert opened_url("https://prowlarr.test:9696/1/download?apikey=k&link=x") == "https://prowlarr.test:9696/1/download?apikey=k&link=x"
assert opened_url("http://prowlarr.test:9696/1/download?apikey=k") == "https://prowlarr.test:9696/1/download?apikey=k", \
    "an http:// link to the saved server is fetched over HTTPS, so the key never travels in the clear"
for refused in ("https://elsewhere.test:9696/1/download?apikey=k", "https://prowlarr.test/1/download",
                "file://prowlarr.test:9696/etc/passwd", "ftp://prowlarr.test:9696/x", "https://prowlarr.test:9696/a b",
                "https://user@prowlarr.test:9696/x", None, 42):
    assert opened_url(refused) is None, refused
assert opened_url("file://localhost/etc/passwd", "https://localhost") is None, "a local file is never read"


# What to search for: a season pack when more than half the aired season is missing.
def ep(season, number, state, aired=True):
    return {"season": season, "episode": number, "state": state, "hasAired": aired}


episodes = ([ep(1, n, "missing" if n <= 6 else "have") for n in range(1, 11)]
            + [ep(2, n, "missing" if n <= 2 else "have") for n in range(1, 9)]
            + [ep(2, 9, "unaired", False)])
steps = tv.plan(episodes)
assert steps[0] == {"season": 1, "episode": None, "fallback": [1, 2, 3, 4, 5, 6]}, steps
assert steps[1:] == [{"season": 2, "episode": 1}, {"season": 2, "episode": 2}], steps
half = [ep(3, n, "missing" if n <= 5 else "have") for n in range(1, 11)]
assert all(s["episode"] is not None for s in tv.plan(half)), "exactly half is not more than half"
# Not found lately: left out. A season pack that waits means its episodes are searched one by one.
steps = tv.plan(episodes, {"S01E02", "S02E01"})
assert steps == [{"season": 1, "episode": None, "fallback": [1, 3, 4, 5, 6]}, {"season": 2, "episode": 2}], steps
steps = tv.plan(episodes, {"S01", "S01E02"})
assert [s["episode"] for s in steps] == [1, 3, 4, 5, 6, 1, 2], steps
# How long a search that found nothing waits: 6, 12 and 24 hours, then daily.
assert [tv.next_try({"at": 0, "tries": n}) // 3600 for n in (1, 2, 3, 4, 9)] == [6, 12, 24, 24, 24]


class FakeError(Exception):
    pass


class Fake:
    """Emby with season 1 (10 episodes, 6 missing) and season 2 (8 aired, 2 missing, 1 to come)."""
    pr = type("pr", (), {"ApiError": FakeError})
    qb = type("qb", (), {"UserError": FakeError})

    def __init__(self, releases):
        self.releases, self.searches, self.added = releases, [], []

    def configured(self):
        return {"emby": True, "prowlarr": True, "qbittorrent": True}

    def need(self, *names):
        pass

    def episodes(self, series_id):
        items = []
        for season, count, missing in ((1, 10, 6), (2, 9, 2)):
            for n in range(1, count + 1):
                future = season == 2 and n == 9
                items.append({"ParentIndexNumber": season, "IndexNumber": n, "Name": f"Episode {n}",
                              "PremiereDate": "2099-01-01T00:00:00Z" if future else "2022-02-18T00:00:00.0000000Z",
                              "LocationType": "Virtual" if n <= missing or future else "FileSystem"})
        items.append({"ParentIndexNumber": 0, "IndexNumber": 1, "LocationType": "Virtual",
                      "PremiereDate": "2022-01-01T00:00:00Z"})  # specials are left out
        return items

    def search(self, query):
        self.searches.append(query)
        return [r for r in self.releases if query.split()[-1].lower() in r["title"].lower()]

    def fetch_torrent(self, release):
        return "magnet", release["magnetUrl"]

    def add(self, kind, value, category):
        self.added.append((value, category))

    def torrents(self):
        return {}


show = {"id": "abc123", "name": "Severance", "year": 2022, "qualities": ["1080", "720"]}
tv.write("watchlist", [show])
status = tv.show_status(Fake([]), show)
assert status["counts"] == {"have": 10, "missing": 8, "unaired": 1, "wanted": 8}, status["counts"]
assert all(e["season"] > 0 for e in status["episodes"]), "specials are left out"

# No season pack for season 1: it falls back to the six episodes; season 2's two episodes.
offers = [release(f"Severance.S01E0{n}.1080p.WEB") for n in range(1, 7)]
offers += [release("Severance.S02E01.720p.WEB"), release("Severance.S02E02.2160p.WEB")]
fake = Fake(offers)
with redirect_stdout(io.StringIO()):
    outcome = tv.fetch(fake, show)
assert [s["code"] for s in outcome["sent"]] == ["S01E01", "S01E02", "S01E03", "S01E04", "S01E05", "S01E06", "S02E01"], outcome
assert outcome["notFound"] == ["S01 season pack", "S02E02"], outcome["notFound"]
assert fake.searches[0] == "severance S01" and len(fake.added) == 7 and fake.added[0][1] == "tv"
assert outcome["sent"][-1]["quality"] == "720p"
made = tv.requests_made()
assert made["abc123:S01E03"]["hash"] == hashlib.sha1(b"Severance.S01E03.1080p.WEB").hexdigest()

# Requested episodes are not searched again; only S02E02 is still wanted.
fake = Fake(offers)
with redirect_stdout(io.StringIO()):
    again = tv.fetch(fake, show)
assert fake.searches == ["severance S02E02"] and not again["sent"], fake.searches
assert tv.show_status(Fake([]), show)["counts"]["wanted"] == 1
# Asked for by hand, an episode is searched again even though it was requested.
fake = Fake(offers)
with redirect_stdout(io.StringIO()):
    tv.fetch(fake, show, 1, 3)
assert fake.searches == ["severance S01E03"], fake.searches

# A season pack is taken when one exists, and covers the season's episodes.
os.unlink(Path(folder.name) / "cockpit-media-tvshows/requests.json")
fake = Fake([release("Severance.S01.1080p.WEB.Complete", size=20 * releases.GB), release("Severance.S01E01.1080p")])
with redirect_stdout(io.StringIO()):
    outcome = tv.fetch(fake, show, 1)
assert [s["code"] for s in outcome["sent"]] == ["S01"] and fake.searches == ["severance S01"], outcome
season1 = [e for e in tv.show_status(Fake([]), show)["episodes"] if e["season"] == 1 and not e["have"]]
assert len(season1) == 6 and all(e["release"] == "Severance.S01.1080p.WEB.Complete" for e in season1), season1

# The search limit per run.
os.unlink(Path(folder.name) / "cockpit-media-tvshows/requests.json")
fake = Fake([])
with redirect_stdout(io.StringIO()):
    limited = tv.fetch(fake, show, searches=3)
assert len(fake.searches) == 3 and limited["limited"]

# Watch list and settings requests.
tv.write("watchlist", [])
tv.handle({"action": "add-show", "id": "abc123", "name": "Severance", "year": 2022, "qualities": ["720", "2160"]})
shows = tv.watchlist()
assert shows == [{"id": "abc123", "name": "Severance", "year": 2022, "qualities": ["2160", "720"]}], shows
for bad in ({"action": "add-show", "id": "abc123", "name": "Severance"},
            {"action": "set-qualities", "id": "abc123", "qualities": []},
            {"action": "set-qualities", "id": "abc123", "qualities": ["480"]},
            {"action": "add-show", "id": "../x", "name": "X"},
            {"action": "save-settings", "auto": True, "interval": 5}):
    try:
        tv.handle(bad)
        raise AssertionError(f"accepted {bad}")
    except ValueError:
        pass
tv.handle({"action": "set-qualities", "id": "abc123", "qualities": ["1080"]})
assert tv.watchlist()[0]["qualities"] == ["1080"]
assert tv.handle({"action": "save-settings", "auto": True, "interval": 6, "qualities": ["1080"]})["settings"]["auto"]

# Automatic checks run once per interval.
runs = []
tv.run_all = lambda services, reason: runs.append(reason)
tv.Services = lambda: None
tv.scheduled()
tv.scheduled()
assert runs == ["automatic"], runs
tv.write("last-scheduled", int(time.time()) - 6 * 3600)
tv.scheduled()
assert runs == ["automatic", "automatic"]
tv.handle({"action": "save-settings", "auto": False, "interval": 6})
tv.write("last-scheduled", 0)
tv.scheduled()
assert len(runs) == 2, "nothing runs when automatic checks are off"
tv.handle({"action": "remove-show", "id": "abc123"})
assert tv.watchlist() == []
folder.cleanup()
print("TV Shows quality choice, release sizes and fakes, release matching, season packs, requests, search limit, "
      "watch list and schedule tests passed.")
