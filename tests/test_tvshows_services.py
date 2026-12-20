#!/usr/bin/python3
"""TV Shows end to end: the helper is run as the page runs it, against stand-in Emby, Prowlarr
(HTTPS) and qBittorrent servers on this machine, with connections saved in a temporary home.
Checks the requests each service receives. Needs openssl to make a test certificate."""
import hashlib
import http.server
import json
import os
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

repo = Path(__file__).resolve().parents[1]
HELPER = repo / "payload/libexec/cockpit-disk-usage-queue/tvshows.py"
EMBY_KEY, PROWLARR_KEY, QB_KEY = "e" * 32, "a" * 32, "qbt_" + "b" * 28
TORRENT_INFO = b"d6:lengthi5e4:name3:abc12:piece lengthi16384e6:pieces20:" + b"x" * 20 + b"e"
TORRENT = b"d8:announce3:url4:info" + TORRENT_INFO + b"e"
seen = {"emby": [], "prowlarr": [], "qb": [], "tvmaze": []}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body=b"", kind="application/json", headers=()):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


LIBRARIES = [
    {"Name": "TV Shows", "CollectionType": "tvshows", "ItemId": "lib1", "Locations": ["/media/tv"],
     "LibraryOptions": {"EnableRealtimeMonitor": True, "ImportMissingEpisodes": False, "PathInfos": [{"Path": "/media/tv"}]}},
    {"Name": "Kids TV", "CollectionType": "tvshows", "ItemId": "lib2", "LibraryOptions": {"ImportMissingEpisodes": True}},
    {"Name": "Movies", "CollectionType": "movies", "ItemId": "lib3", "LibraryOptions": {"ImportMissingEpisodes": False}}]


SEVERANCE = {"Id": "abc123", "Name": "Severance", "ProductionYear": 2022, "ProviderIds": {"Tvdb": "371980", "Imdb": "tt11280740"}}
OBSCURE = {"Id": "zzz999", "Name": "Obscure Home Videos", "ProductionYear": 2020, "ProviderIds": {}}


class TVmaze(Handler):
    """The episode guide: Severance by its TheTVDB id; nothing else is known."""
    def do_GET(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        seen["tvmaze"].append((url.path, query, time.monotonic()))
        if url.path == "/lookup/shows" and query == {"thetvdb": ["371980"]}:
            return self.reply(200, json.dumps({"id": 44933, "name": "Severance", "status": "Running", "premiered": "2022-02-18",
                                               "url": "https://www.tvmaze.com/shows/44933/severance"}).encode())
        if url.path == "/lookup/shows":
            return self.reply(404)
        if url.path == "/search/shows":
            return self.reply(200, b"[]")
        if url.path == "/shows/44933/episodes":
            if len([c for c in seen["tvmaze"] if c[0] == url.path]) == 1:
                return self.reply(429, headers=[("Retry-After", "1")])  # busy once: back off and retry
            episodes = [{"season": 1, "number": n, "name": f"Guide {n}", "airdate": "2022-02-18",
                         "airstamp": "2022-02-18T03:00:00+00:00"} for n in range(1, 10)]
            episodes += [{"season": 2, "number": n, "name": f"Guide two {n}", "airdate": "2025-01-17",
                          "airstamp": "2025-01-17T03:00:00+00:00"} for n in range(1, 11)]
            episodes.append({"season": 2, "number": 11, "name": "Still to come", "airdate": "2099-01-01",
                             "airstamp": "2099-01-01T03:00:00+00:00"})
            episodes.append({"season": 2, "number": None, "name": "A special", "airdate": "2025-03-01"})
            return self.reply(200, json.dumps(episodes).encode())
        self.reply(404)


class Emby(Handler):
    def do_POST(self):
        seen["emby"].append(("POST", self.path))
        if self.headers.get("X-Emby-Token") != EMBY_KEY:
            return self.reply(401)
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path == "/emby/Library/VirtualFolders/LibraryOptions":
            update = json.loads(body)
            seen["emby"].append(("options", update))
            for library in LIBRARIES:
                if library["ItemId"] == update["Id"]:
                    library["LibraryOptions"] = update["LibraryOptions"]
            return self.reply(204)
        if self.path == "/emby/Library/Refresh":
            return self.reply(204)
        self.reply(404)

    def do_GET(self):
        url = urlsplit(self.path)
        seen["emby"].append(url.path)
        if self.headers.get("X-Emby-Token") != EMBY_KEY:
            return self.reply(401)
        if url.path == "/emby/Library/VirtualFolders":
            return self.reply(200, json.dumps(LIBRARIES).encode())
        query = parse_qs(url.query)
        if url.path == "/emby/Items" and query.get("Ids") == ["abc123"]:
            return self.reply(200, json.dumps({"Items": [SEVERANCE]}).encode())
        if url.path == "/emby/Items" and query.get("Ids") == ["zzz999"]:
            return self.reply(200, json.dumps({"Items": [OBSCURE]}).encode())
        if url.path == "/emby/Items":
            assert query["IncludeItemTypes"] == ["Series"]
            if "SearchTerm" not in query:  # the whole library
                return self.reply(200, json.dumps({"Items": [SEVERANCE, OBSCURE]}).encode())
            return self.reply(200, json.dumps({"Items": [{"Id": "abc123", "Name": "Severance", "ProductionYear": 2022}]}).encode())
        if url.path == "/emby/Shows/abc123/Episodes":
            # Only the files on disk: Emby isn't listing missing episodes. TVmaze fills them in.
            items = [{"ParentIndexNumber": 1, "IndexNumber": n, "Name": f"Episode {n}", "LocationType": "FileSystem",
                      "PremiereDate": "2022-02-18T00:00:00.0000000Z"} for n in (8, 9)]
            items += [{"ParentIndexNumber": 2, "IndexNumber": n, "Name": f"Two {n}", "LocationType": "FileSystem",
                       "PremiereDate": "2025-01-17T00:00:00Z"} for n in range(1, 11) if n != 3]
            items[-2]["IndexNumberEnd"] = 10  # one file holds S02E09-E10
            del items[-1]
            items.append({"ParentIndexNumber": 0, "IndexNumber": 1, "LocationType": "FileSystem"})
            return self.reply(200, json.dumps({"Items": items}).encode())
        if url.path == "/emby/Shows/zzz999/Episodes":
            return self.reply(200, json.dumps({"Items": [
                {"ParentIndexNumber": 1, "IndexNumber": 1, "LocationType": "FileSystem", "PremiereDate": "2020-01-01T00:00:00Z"},
                {"ParentIndexNumber": 1, "IndexNumber": 2, "LocationType": "Virtual", "PremiereDate": "2020-01-08T00:00:00Z"}]}).encode())
        self.reply(404)


class Prowlarr(Handler):
    def do_GET(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        seen["prowlarr"].append((url.path, query))
        base = f"https://127.0.0.1:{self.server.server_port}"
        if url.path == "/api/v1/search":
            if self.headers.get("X-Api-Key") != PROWLARR_KEY:
                return self.reply(401)
            assert query["categories"] == ["5000"] and query["type"] == ["search"], query
            q = query["query"][0]
            results = {
                "severance S01": [  # a season pack, offered by download link that redirects to a magnet
                    {"title": "Severance.S01.1080p.ATVP.WEB-DL", "seeders": 50, "protocol": "torrent", "size": 30 * 1024 ** 3,
                     "downloadUrl": f"{base}/1/download?apikey={PROWLARR_KEY}&link=pack"},
                    {"title": "Severance.S01.1080p.ATVP.WEB-DL.Tiny", "seeders": 500, "protocol": "torrent", "size": 700 * 1024 ** 2,
                     "downloadUrl": f"{base}/1/download?apikey={PROWLARR_KEY}&link=tiny"},
                    {"title": "Severance.S01.2160p.ATVP.WEB-DL", "seeders": 90, "protocol": "torrent", "size": 90 * 1024 ** 3,
                     "downloadUrl": f"{base}/1/download?apikey={PROWLARR_KEY}&link=uhd"}],
                "severance S02E03": [  # a .torrent file
                    {"title": "Severance.S02E03.720p.WEB", "seeders": 30, "protocol": "torrent", "size": 1200 * 1024 ** 2,
                     "downloadUrl": f"{base}/2/download?apikey={PROWLARR_KEY}&link=ep"},
                    {"title": "Severance.S02E03.1080p.WEB", "seeders": 0, "protocol": "torrent", "size": 3 * 1024 ** 3,
                     "downloadUrl": f"{base}/2/download?apikey={PROWLARR_KEY}&link=dead"},
                    {"title": "Severance.S02E03.1080p.WEB.exe", "seeders": 80, "protocol": "torrent", "size": 3 * 1024 ** 3,
                     "downloadUrl": f"{base}/2/download?apikey={PROWLARR_KEY}&link=fake"},
                    {"title": "Severance.S02E03.1080p.usenet", "seeders": 99, "protocol": "usenet"}],
            }.get(q, [])
            return self.reply(200, json.dumps(results).encode())
        if url.path.endswith("/download") and query.get("apikey") == [PROWLARR_KEY]:
            if query["link"] == ["pack"]:
                return self.reply(301, headers=[("Location", "magnet:?xt=urn:btih:" + "c" * 40 + "&dn=pack")])
            if query["link"] == ["ep"]:
                return self.reply(200, TORRENT, "application/x-bittorrent")
        self.reply(404)


class QBittorrent(Handler):
    torrents = []

    def do_GET(self):
        if self.headers.get("Authorization") != f"Bearer {QB_KEY}":
            return self.reply(403)
        if self.path.startswith("/api/v2/torrents/info"):
            return self.reply(200, json.dumps(self.torrents).encode())
        self.reply(404)

    def do_POST(self):
        if self.headers.get("Authorization") != f"Bearer {QB_KEY}":
            return self.reply(403)
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        seen["qb"].append((self.path, self.headers.get("Content-Type", ""), body))
        if self.path == "/api/v2/torrents/createCategory":
            return self.reply(409 if any(p == self.path for p, _, _ in seen["qb"][:-1]) else 200, b"", "text/plain")
        if self.path == "/api/v2/torrents/add":
            if b"urls=magnet%3A" in body:
                self.torrents.append({"hash": "c" * 40, "progress": 0.25})
            else:
                self.torrents.append({"hash": hashlib.sha1(TORRENT_INFO).hexdigest(), "progress": 1.0})
            return self.reply(200, b"Ok.", "text/plain")
        self.reply(404)


def serve(handler, tls=None):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    if tls:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


with tempfile.TemporaryDirectory() as folder:
    base = Path(folder)
    cert, key = base / "cert.pem", base / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=127.0.0.1",
                    "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", str(key), "-out", str(cert)],
                   check=True, capture_output=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    emby, prowlarr, qb, tvmaze = serve(Emby), serve(Prowlarr, tls), serve(QBittorrent), serve(TVmaze)
    home = base / "home"
    (home / ".local/state/cockpit-media-rename").mkdir(parents=True)
    (home / ".local/state/cockpit-media-rename/formats.json").write_text(json.dumps(
        {"embyUrl": f"http://127.0.0.1:{emby.server_port}", "embyKey": EMBY_KEY}))
    (home / ".config/cockpit-prowlarr").mkdir(parents=True)
    (home / ".config/cockpit-prowlarr/connection.json").write_text(json.dumps(
        {"server": f"https://127.0.0.1:{prowlarr.server_port}", "key": PROWLARR_KEY}))
    (home / ".config/cockpit-qbittorrent").mkdir(parents=True)
    (home / ".config/cockpit-qbittorrent/connection.json").write_text(json.dumps(
        {"mode": "http", "server": f"http://127.0.0.1:{qb.server_port}", "key": QB_KEY, "revision": "r"}))
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "SSL_CERT_FILE": str(cert), "LANG": "C.UTF-8",
           "TVSHOWS_TVMAZE_URL": f"http://127.0.0.1:{tvmaze.server_port}"}

    def call(request):
        done = subprocess.run([sys.executable, "-B", str(HELPER)], input=json.dumps(request) + "\n",
                              capture_output=True, text=True, env=env, timeout=60)
        lines = [json.loads(line) for line in done.stdout.splitlines()]
        assert lines and done.returncode == 0, done.stdout + done.stderr
        final = lines[-1]
        assert "result" in final, final
        return final["result"], [line["progress"] for line in lines[:-1]]

    result, _ = call({"action": "settings"})
    assert result["connections"] == {"emby": True, "prowlarr": True, "qbittorrent": True}, result
    # Emby's TV libraries: turning on missing episodes changes only that option, then scans.
    libraries, _ = call({"action": "emby-tv-libraries"})
    assert libraries["libraries"] == [{"id": "lib1", "name": "TV Shows", "missing": False},
                                      {"id": "lib2", "name": "Kids TV", "missing": True}], libraries
    done, _ = call({"action": "emby-enable-missing", "id": "lib1"})
    assert done["name"] == "TV Shows" and all(lib["missing"] for lib in done["libraries"])
    sent = [entry[1] for entry in seen["emby"] if isinstance(entry, tuple) and entry[0] == "options"]
    assert sent == [{"Id": "lib1", "LibraryOptions": {"EnableRealtimeMonitor": True, "ImportMissingEpisodes": True,
                                                      "PathInfos": [{"Path": "/media/tv"}]}}], sent
    assert ("POST", "/emby/Library/Refresh") in seen["emby"]
    posts = sum(isinstance(e, tuple) and e[0] == "POST" for e in seen["emby"])
    call({"action": "emby-enable-missing", "id": "lib2"})  # already on: only a scan
    assert sum(isinstance(e, tuple) and e[0] == "POST" for e in seen["emby"]) == posts + 1
    assert LIBRARIES[2]["LibraryOptions"]["ImportMissingEpisodes"] is False, "movie libraries are left alone"
    matches, _ = call({"action": "search-series", "query": "sever"})
    assert matches["matches"] == [{"id": "abc123", "name": "Severance", "year": 2022}]
    call({"action": "add-show", **matches["matches"][0], "qualities": ["1080", "720"]})
    status, _ = call({"action": "status", "id": "abc123"})
    # TVmaze lists 20 regular episodes (the special is left out); Emby has 10 files, one of them
    # holding two episodes. Missing: S01E01-E07 and S02E03; S02E11 hasn't aired.
    assert status["counts"] == {"have": 11, "missing": 8, "unaired": 1, "wanted": 8}, status["counts"]
    assert status["source"]["source"] == "TVmaze" and status["source"]["url"] == "https://www.tvmaze.com/shows/44933/severance"
    names = {(e["season"], e["episode"]): e["name"] for e in status["episodes"]}
    assert names[(1, 1)] == "Guide 1" and (0, 1) not in names
    calls = [c for c in seen["tvmaze"]]
    assert [c[0] for c in calls] == ["/lookup/shows", "/shows/44933/episodes", "/shows/44933/episodes"], calls
    assert calls[1][2] - calls[0][2] >= 0.45 and calls[2][2] - calls[1][2] >= 0.95, "spaced out, and backed off after 429"
    call({"action": "status", "id": "abc123"})
    assert len(seen["tvmaze"]) == 3, "the guide is kept for a while: no new TVmaze calls"

    outcome, steps = call({"action": "fetch", "id": "abc123"})
    # Season 1 is mostly missing: its 1080p pack (4K wasn't chosen, and the 700 MB "pack" is too
    # small for nine episodes). Season 2: one 720p episode, since one 1080p release has no
    # seeders, the other is a program, and the usenet one isn't a torrent.
    assert [(s["code"], s["quality"]) for s in outcome["sent"]] == [("S01", "1080p"), ("S02E03", "720p")], outcome
    assert not outcome["errors"] and steps == ["Searching Prowlarr for Severance S01…", "Searching Prowlarr for Severance S02E03…"], steps
    adds = [(ctype, body) for path, ctype, body in seen["qb"] if path == "/api/v2/torrents/add"]
    assert len(adds) == 2
    assert parse_qs(adds[0][1].decode()) == {"stopped": ["false"], "category": ["tv"], "urls": ["magnet:?xt=urn:btih:" + "c" * 40 + "&dn=pack"]}
    assert adds[1][0].startswith("multipart/form-data") and b'name="category"\r\n\r\ntv' in adds[1][1] and TORRENT in adds[1][1]
    assert sum(path == "/api/v2/torrents/createCategory" for path, _, _ in seen["qb"]) == 2, "an existing category is fine"
    assert PROWLARR_KEY not in json.dumps(outcome) and PROWLARR_KEY not in (home / ".local/state/cockpit-media-tvshows/requests.json").read_text()

    # The page now shows what was sent and how far qBittorrent has got.
    status, _ = call({"action": "status", "id": "abc123"})
    states = {(e["season"], e["episode"]): e for e in status["episodes"]}
    assert states[(1, 1)]["state"] == "downloading" and states[(1, 1)]["progress"] == 0.25
    assert states[(2, 3)]["state"] == "downloaded" and status["counts"]["wanted"] == 0
    # Nothing more to fetch, so a second run searches nothing.
    searches = len(seen["prowlarr"])
    run, _ = call({"action": "fetch-all"})
    assert run["sent"] == 0 and len(seen["prowlarr"]) == searches, run
    last, _ = call({"action": "settings"})
    assert last["lastRun"]["reason"] == "manual" and last["shows"][0]["missing"] == 8
    # Library check: every Emby show, from the guide where TVmaze knows it, else Emby's own list.
    check, steps = call({"action": "library-check"})
    by_id = {s["id"]: s for s in check["shows"]}
    assert by_id["abc123"]["source"] == "TVmaze" and by_id["abc123"]["missing"] == 8 and by_id["abc123"]["watched"]
    assert by_id["abc123"]["status"] == "Running"
    assert by_id["zzz999"] == {"id": "zzz999", "name": "Obscure Home Videos", "year": 2020, "watched": False,
                               "source": "Emby", "status": None, "have": 1, "missing": 1, "unaired": 0}, by_id["zzz999"]
    assert steps[0].startswith("Checking Obscure Home Videos (1 of 2)") or steps[0].startswith("Checking Severance (1 of 2)")
    saved, _ = call({"action": "library-results"})
    assert saved["shows"] == check["shows"]
    # An unwatched show's episodes can be listed, but never fetched.
    other, _ = call({"action": "status", "id": "zzz999"})
    assert other["watched"] is False and other["counts"]["missing"] == 1
    refused = subprocess.run([sys.executable, "-B", str(HELPER)], input=json.dumps({"action": "fetch", "id": "zzz999"}) + "\n",
                             capture_output=True, text=True, env=env, timeout=60)
    assert "not on the watch list" in refused.stdout, refused.stdout
    for server in (emby, prowlarr, qb, tvmaze):
        server.shutdown()
print("TV Shows end to end against stand-in Emby, Prowlarr (HTTPS) and qBittorrent passed.")
