#!/usr/bin/python3
"""Prowlarr helper against a local stand-in Prowlarr over HTTPS: no real Prowlarr or network is
used. Checks there is no built-in connection, that only a working connection is saved, the
overview's indexer failures, search results with the indexers that failed during the search,
each release's grab state (sent, refused and retried, not confirmed), clear errors, and the
functions TV Shows uses when it loads the helper as a module."""
import http.server
import importlib.machinery
import json
import os
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

root = Path(__file__).resolve().parents[1]
helper = root / "payload/libexec/prowlarr-cockpit-reader"
KEY = "0123456789abcdef" * 2
INDEXERS = [{"id": 1, "name": "Alpha", "enable": True, "protocol": "torrent", "supportsSearch": True},
            {"id": 2, "name": "Beta", "enable": True, "protocol": "usenet", "supportsSearch": True},
            {"id": 3, "name": "Gamma", "enable": True, "protocol": "torrent", "supportsSearch": True}]
status = {3: {"indexerId": 3, "mostRecentFailure": "2026-01-01T00:00:00Z", "initialFailure": "2026-01-01T00:00:00Z"}}
grabs = []
fake = {"grab": 200, "redirect": False, "searches": 0, "backoff": None,
        "version": "1.30.2", "system": {}, "host": "builtIn", "updates": ["1.30.2"], "command": {}, "commands": []}


def release(guid, title, indexer, **extra):
    return {"guid": guid, "title": title, "indexerId": indexer, "indexer": INDEXERS[indexer - 1]["name"],
            "size": 3 * 2**30, "ageMinutes": 90, "protocol": INDEXERS[indexer - 1]["protocol"],
            "categories": [{"id": 5040}], "downloadUrl": "https://indexer.invalid/get?passkey=secret", **extra}


class Prowlarr(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body=None, headers=()):
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(code)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if fake["redirect"]:
            return self.reply(302, headers=[("Location", "https://elsewhere.invalid/")])
        if self.headers.get("X-Api-Key") != KEY:
            return self.reply(401, {"error": "Unauthorized"})
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        path = url.path
        if path == "/api/v1/system/status":
            return self.reply(200, {"appName": "Prowlarr", "version": fake["version"], "instanceName": "Prowlarr", **fake["system"]})
        if path == "/api/v1/config/host":
            if fake["host"] is None:
                return self.reply(500)
            return self.reply(200, {"updateMechanism": fake["host"], "apiKey": KEY, "password": "host-secret"})
        if path == "/api/v1/update":
            return self.reply(200, [{"version": v, "changes": {"new": ["x"]}} for v in fake["updates"]])
        if path == "/api/v1/command/77" and fake["command"]:
            return self.reply(200, fake["command"])
        if path == "/api/v1/health":
            return self.reply(200, [{"type": "warning", "message": "Indexers unavailable due to failures: Gamma"}])
        if path == "/api/v1/indexer":
            return self.reply(200, INDEXERS)
        if path == "/api/v1/indexerstatus":
            return self.reply(200, list(status.values()))
        if path == "/api/v1/applications":
            return self.reply(200, [])
        if path == "/api/v1/history":
            return self.reply(200, {"records": []})
        if path == "/api/v1/search":
            # Gamma fails during the search: Prowlarr records the failure and returns the others'
            # releases. While it is held back (disabledTill in the future) Prowlarr skips it instead.
            fake["searches"] += 1
            if not (status[3].get("disabledTill") or "") > "2026-12-21":
                status[3] = {**status[3], "mostRecentFailure": f"2026-12-20T10:00:{fake['searches']:02d}Z",
                             "disabledTill": fake["backoff"]}
            results = [release("a1", f"Show S01E01 1080p x265 {query['query'][0]}", 1, seeders=40, leechers=3, grabs=12),
                       release("a2", "Show S01E01 720p x264", 1, seeders=2, leechers=0, ageMinutes=60 * 24 * 30),
                       release("b1", "Show S01E01 1080p WEB", 2, grabs=5),
                       release("a3", "Soundtrack FLAC", 1, seeders=9, categories=[{"id": 3040}])]
            return self.reply(200, results)
        self.reply(404, {"message": "NotFound"})

    def do_POST(self):
        if self.headers.get("X-Api-Key") != KEY:
            return self.reply(401)
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/v1/command":
            fake["commands"].append(body)
            return self.reply(201, {"id": 77, "name": body["name"], "status": "queued"})
        grabs.append(body)
        self.reply(fake["grab"], {} if fake["grab"] == 200 else {"message": "Rejected"})


with tempfile.TemporaryDirectory() as folder:
    base = Path(folder)
    cert, key_file = base / "cert.pem", base / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=127.0.0.1",
                    "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", str(key_file), "-out", str(cert)],
                   check=True, capture_output=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key_file)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Prowlarr)
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"https://127.0.0.1:{server.server_port}"
    home = base / "home"
    home.mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "SSL_CERT_FILE": str(cert), "LANG": "C.UTF-8"}

    def call(**request):
        done = subprocess.run([sys.executable, "-I", str(helper)], input=json.dumps(request) + "\n",
                              capture_output=True, text=True, env=env, timeout=60)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)

    # Nothing is built in.
    assert call(action="settings") == {"server": None}
    assert "No Prowlarr server configured" in call(action="overview")["error"]
    assert "Unsupported" in call(action="cleanup")["error"]
    # Only a working HTTPS connection is saved; the key never comes back.
    assert "HTTPS" in call(action="test", server=url.replace("https", "http"), key=KEY)["error"]
    assert "32-character" in call(action="test", server=url, key="short")["error"]
    assert "rejected the server-side API key" in call(action="save", server=url, key="f" * 32)["error"]
    assert not (home / ".config/cockpit-prowlarr/connection.json").exists()
    assert call(action="test", server=url, key=KEY) == {"version": "1.30.2"}
    assert call(action="save", server=url, key=KEY) == {"server": url}
    saved = home / ".config/cockpit-prowlarr/connection.json"
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600 and stat.S_IMODE(saved.parent.stat().st_mode) == 0o700
    assert call(action="settings") == {"server": url}
    assert call(action="test", server=url) == {"version": "1.30.2"}, "the saved key is reused for the same server"

    # The overview reports each indexer's failures and Prowlarr's own health warnings.
    overview = call(action="overview")
    assert overview["system"]["data"]["version"] == "1.30.2"
    assert overview["health"]["data"][0]["message"].startswith("Indexers unavailable")
    assert overview["indexerStatus"]["data"] == [{"indexerId": 3, "mostRecentFailure": "2026-01-01T00:00:00Z",
                                                  "initialFailure": "2026-01-01T00:00:00Z"}]
    assert [row["protocol"] for row in overview["indexers"]["data"]] == ["torrent", "usenet", "torrent"]

    # Search: results carry what sorting and filtering need, and the indexers that failed are named.
    found = call(action="search", query=KEY[:4], category="tv", indexerIds=[])
    assert found["total"] == 3 and len(found["results"]) == 3, "the music release is left out of TV"
    assert found["failed"] == [3] and found["skipped"] == [], found
    assert found["found"] == [{"indexerId": 1, "count": 3}, {"indexerId": 2, "count": 1}]
    first = found["results"][0]
    assert {k: first[k] for k in ("size", "ageMinutes", "protocol", "seeders", "leechers", "grabs")} == \
        {"size": 3 * 2**30, "ageMinutes": 90, "protocol": "torrent", "seeders": 40, "leechers": 3, "grabs": 12}
    assert found["results"][2]["protocol"] == "usenet" and "seeders" not in found["results"][2]
    assert all(row["downloadState"] == "ready" and len(row["downloadToken"]) == 32 for row in found["results"])
    assert "passkey" not in json.dumps(found) and "guid" not in json.dumps(found), "download links stay on the server"
    again = call(action="search", query="again", category="all", indexerIds=[])
    assert again["failed"] == [3] and len(again["results"]) == 4, "each new failure time counts"
    fake["backoff"] = "2099-01-01T00:00:00.1234567Z"
    assert call(action="search", query="backoff", category="all", indexerIds=[])["failed"] == [3]
    held = call(action="search", query="held", category="all", indexerIds=[])
    assert held["failed"] == [] and held["skipped"] == [3], "an indexer held back is skipped, not failed"
    assert call(action="search", query="chosen", category="all", indexerIds=[1, 2])["skipped"] == [], \
        "only the chosen indexers count"
    status[3]["disabledTill"], fake["backoff"] = "2020-01-01T00:00:00Z", None
    status[1] = {"indexerId": 1, "mostRecentFailure": "2026-01-01T00:00:00Z", "disabledTill": "2020-01-01T00:00:00Z"}
    original = Prowlarr.do_GET

    def succeeds(self):  # Alpha answers: Prowlarr clears its expired hold, which is not a failure
        if self.path.startswith("/api/v1/search"):
            status[1] = {**status[1], "disabledTill": None}
        return original(self)
    Prowlarr.do_GET = succeeds
    assert call(action="search", query="recovered", category="all", indexerIds=[])["failed"] == [3]
    Prowlarr.do_GET = original
    del status[1]
    for bad in (dict(query="", indexerIds=[]), dict(query="x", indexerIds=["1"]), dict(query="x", indexerIds=[], category="films")):
        assert "error" in call(action="search", **bad), bad

    # Grab state per release: sent once, a refusal can be retried, an unconfirmed grab is not resent.
    token = found["results"][0]["downloadToken"]
    assert call(action="download", token=token) == {"sent": True}
    assert grabs[-1] == {"indexerId": 1, "guid": "a1"}
    assert call(action="download", token=token) == {"sent": True} and len(grabs) == 1, "a sent release isn't sent twice"
    later = call(action="search", query="later", category="all", indexerIds=[])
    assert next(row for row in later["results"] if row["title"].startswith("Show S01E01 1080p x265"))["downloadState"] == "sent"
    fake["grab"] = 409
    second = found["results"][1]["downloadToken"]
    refused = call(action="download", token=second)
    assert "rejected this release" in refused["error"] and "uncertain" not in refused
    fake["grab"] = 200
    assert call(action="download", token=second) == {"sent": True}, "a refused grab can be tried again"
    fake["grab"] = 500
    third = found["results"][2]["downloadToken"]
    unsure = call(action="download", token=third)
    assert unsure["uncertain"] is True and "did not confirm" in unsure["error"]
    fake["grab"] = 200
    before = len(grabs)
    assert "already submitted" in call(action="download", token=third)["error"] and len(grabs) == before
    assert "Invalid release" in call(action="download", token="../x")["error"]
    assert "expired" in call(action="download", token="A" * 32)["error"]

    # Prowlarr's own version: what installs updates is Prowlarr's answer, and only a self-updating one is asked to.
    state = call(action="update-status")
    assert state == {"version": "1.30.2", "method": "self", "script": False, "container": False, "note": "",
                     "available": None, "major": False}, state
    assert "already the newest" in call(action="update", version="1.30.2")["error"]
    fake["updates"] = ["1.9.9", "1.30.10", "1.30.2"]
    state = call(action="update-status")
    assert state["available"] == "1.30.10" and not state["major"], "versions compare as numbers, whatever their order"
    assert "host-secret" not in json.dumps(state) and KEY not in json.dumps(state)
    for system, host, method in (({"packageUpdateMechanism": "docker", "isDocker": True}, "docker", "docker"),
                                 ({"packageUpdateMechanism": "docker", "isDocker": True}, "builtIn", "docker"),
                                 ({"packageUpdateMechanism": "apt", "packageUpdateMechanismMessage": "Use apt"}, "apt", "package"),
                                 ({"packageUpdateMechanism": "external"}, None, "package"),
                                 ({"packageUpdateMechanism": "docker", "isDocker": True}, "script", "self"),
                                 ({"packageUpdateMechanism": "builtIn", "isContainerized": True}, "builtIn", "self")):
        fake["system"], fake["host"] = system, host
        state = call(action="update-status")
        assert state["method"] == method and state["script"] == (host == "script"), (system, host, state)
        assert state["container"] == bool(system.get("isDocker") or system.get("isContainerized")), state
        if method != "self":
            assert "updated from outside" in call(action="update", version="1.30.10")["error"], system
    assert fake["commands"] == [], "nothing was asked of a Prowlarr that can't update itself"
    fake["system"], fake["host"] = {}, "builtIn"
    assert "newest version is now 1.30.10" in call(action="update", version="1.30.9")["error"] and not fake["commands"]
    assert call(action="update", version="1.30.10") == {"id": 77, "from": "1.30.2", "to": "1.30.10"}
    assert fake["commands"] == [{"name": "ApplicationUpdate", "installMajorUpdate": False}]
    fake["updates"] = ["2.0.0.1"]
    assert call(action="update-status")["major"] is True
    assert call(action="update", version="2.0.0.1")["to"] == "2.0.0.1" and fake["commands"][-1]["installMajorUpdate"] is True
    fake["command"] = {"id": 77, "status": "started"}
    assert call(action="update-progress", id=77) == {"version": "1.30.2", "status": "started", "failed": ""}
    fake["command"] = {"id": 77, "status": "failed", "message": "Failed", "exception":
                       "NzbDrone.Core.Exceptions.CommandFailedException: Startup folder not writable by user 'prowlarr'\n   at X.Y()"}
    assert call(action="update-progress", id=77)["failed"] == "Startup folder not writable by user 'prowlarr'"
    fake["command"], fake["version"] = {}, "2.0.0.1"
    assert call(action="update-progress", id=77) == {"version": "2.0.0.1", "status": "", "failed": ""}, "restarted"
    fake["redirect"] = True  # stands for a proxy answering while Prowlarr is down
    assert call(action="update-progress", id=77)["version"] is None
    fake["redirect"] = False
    assert "Invalid update" in call(action="update-progress", id="../x")["error"]
    fake["version"] = "1.30.2"

    # Clear errors: a redirect, a wrong base path, nothing listening.
    fake["redirect"] = True
    assert "redirected" in call(action="test", server=url, key=KEY)["error"]
    fake["redirect"] = False
    assert "base path" in call(action="test", server=url + "/prowlarr", key=KEY)["error"]
    closed = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Prowlarr)
    port = closed.server_port
    closed.server_close()
    assert "refused the connection" in call(action="test", server=f"https://127.0.0.1:{port}", key=KEY)["error"]

    # TV Shows loads the helper as a module and uses the same connection and request.
    os.environ["HOME"], os.environ["SSL_CERT_FILE"] = str(home), str(cert)
    sys.dont_write_bytecode = True
    pr = importlib.machinery.SourceFileLoader("prowlarr_cockpit_reader", str(helper)).load_module()
    loaded = pr.load_connection(saved)
    assert loaded == (url, KEY)
    data = pr.api_request(*loaded, "search", {"query": "x", "type": "search"}, timeout=60)
    assert isinstance(data, list) and data[0]["guid"] == "a1"
    assert issubclass(pr.GrabUncertain, pr.ApiError) and isinstance(pr.SERVER_CERT, Path) and pr.NoRedirect
    try:
        pr.api_request(url, "f" * 32, "indexer")
        raise AssertionError("a wrong key is refused")
    except pr.ApiError as error:
        assert "rejected" in str(error)
    saved.write_text('{"server": "http://plain", "key": "x"}')
    try:
        pr.load_connection(saved)
        raise AssertionError("an invalid saved connection is refused")
    except pr.ApiError as error:
        assert "invalid" in str(error)
server.shutdown()
print("Prowlarr no built-in connection, saved connection, indexer failures, search, grab state, version and update, error and module tests passed.")
