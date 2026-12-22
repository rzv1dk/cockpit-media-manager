#!/usr/bin/python3
"""qBittorrent helper against a local stand-in Web API: no real qBittorrent or network is used.
Checks there is no built-in connection or key, that only a working connection is saved, and
the bulk start, stop and remove actions (with and without deleting files). Then the username
and password sign-in for older qBittorrent: the session cookie, signing in again once on 403,
the pre-5.0 names (pause, resume and "paused"), and connection files saved before it existed."""
import http.server
import importlib.machinery
import json
import os
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

root = Path(__file__).resolve().parents[1]
helper = root / "payload/libexec/qbittorrent-cockpit"
KEY = "qbt_" + "A1" * 14
HASHES = [c * 40 for c in "abcdef"]
queue = {h: {"hash": h, "name": f"Torrent {h[0]}", "state": "stoppedDL", "save_path": "/srv/downloads"} for h in HASHES}
calls = []
maindata_fails = False
USER, PASSWORD = "webui-user", "test-password-1234"
sessions = set()
logins, logouts = [], []
fake = {"legacy": False, "drop_at": None, "refuse": False, "ban": False, "reject_401": False, "cookie_requests": 0}


class Qbit(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body=""):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def authorised(self):
        if self.headers.get("Authorization") == f"Bearer {KEY}" and not fake["legacy"]:
            return True
        cookies = dict(part.split("=", 1) for part in self.headers.get("Cookie", "").split("; ") if "=" in part)
        if cookies.get("SID") in sessions:
            fake["cookie_requests"] += 1
            if fake["drop_at"] == fake["cookie_requests"]:
                sessions.clear()  # the session timed out, or qBittorrent restarted
            elif not fake["refuse"]:
                return True
        self.reply(403, "Forbidden")
        return False

    def do_GET(self):
        if not self.authorised():
            return
        url = urlsplit(self.path)
        if url.path == "/api/v2/app/version":
            return self.reply(200, "v4.6.7" if fake["legacy"] else "v5.2.0")
        if url.path == "/api/v2/app/webapiVersion":
            return self.reply(200, "2.9.3" if fake["legacy"] else "2.11.4")
        if url.path == "/api/v2/torrents/properties":
            return self.reply(200, json.dumps({"total_downloaded": 5, "total_uploaded": 9, "seeds": 2, "peers": 1,
                                               "comment": "Example comment", "pieces_have": 3, "pieces_num": 4}))
        if url.path == "/api/v2/torrents/info":
            wanted = parse_qs(url.query).get("hashes", [None])[0]
            rows = [row for row in queue.values() if not wanted or row["hash"] in wanted.split("|")]
            return self.reply(200, json.dumps(rows))
        if url.path == "/api/v2/torrents/files":
            name = parse_qs(url.query)["hash"][0][0]
            row = {"index": 0, "name": f"{name}/video.mkv", "size": 1, "progress": 1, "priority": 1}
            if fake["legacy"]:
                del row["index"]  # older Web API versions list files without an index
            return self.reply(200, json.dumps([row]))
        if url.path == "/api/v2/transfer/info":
            return self.reply(200, json.dumps({"connection_status": "firewalled", "dht_nodes": 312}))
        if url.path == "/api/v2/sync/maindata":
            return self.reply(500, "") if maindata_fails else self.reply(200, json.dumps({"server_state": {"free_space_on_disk": 7 * 2**30}}))
        if url.path == "/api/v2/torrents/trackers":
            return self.reply(200, "[]")
        self.reply(404)

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        path = urlsplit(self.path).path
        action = path.rsplit("/", 1)[-1]
        if path == "/api/v2/auth/login":
            form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
            logins.append(form.get("username"))
            if fake["ban"]:
                return self.reply(403, "Your IP address has been banned after too many failed authentication attempts.")
            if form.get("username") != USER or form.get("password") != PASSWORD:
                return self.reply(401 if fake["reject_401"] else 200, "Fails.")
            sid = secrets.token_urlsafe(24)
            sessions.add(sid)
            data = b"Ok."
            self.send_response(200)
            self.send_header("Set-Cookie", f"SID={sid}; HttpOnly; SameSite=Strict; path=/")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if not self.authorised():
            return
        if path == "/api/v2/auth/logout":
            logouts.append(1)
            sessions.discard(dict(p.split("=", 1) for p in self.headers["Cookie"].split("; ")).get("SID"))
            return self.reply(200, "")
        if action == "add":
            calls.append((action, body.decode(errors="replace")))
            return self.reply(200, "Ok.")
        form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
        calls.append((action, form))
        if action == "createCategory":
            return self.reply(200, "")
        if action == "filePrio":
            return self.reply(200, "")
        known = ("pause", "resume") if fake["legacy"] else ("start", "stop")
        if action not in (*known, "delete"):
            return self.reply(404, "Not Found")
        hashes = form["hashes"].split("|")
        if action == "delete":
            for value in hashes:
                queue.pop(value, None)
        else:
            for value in hashes:
                queue[value]["state"] = ("downloading" if action in ("start", "resume")
                                         else "pausedDL" if fake["legacy"] else "stoppedDL")
        self.reply(200, "")


class GitHub(http.server.BaseHTTPRequestHandler):
    """qBittorrent's release tags, as GitHub lists them: those starting with the address's last part."""
    tags, code, asked = ["5.0.0", "5.10.1", "5.2.0", "5.3.0beta1", "5.9.4", "6.0.0rc1"], 200, 0

    def log_message(self, *args):
        pass

    def do_GET(self):
        GitHub.asked += 1
        if "Authorization" in self.headers or "Cookie" in self.headers:
            GitHub.code = 500  # nothing private may go to GitHub
        wanted = self.path.rsplit("/", 1)[-1]
        data = json.dumps([{"ref": f"refs/tags/release-{tag}"} for tag in self.tags if f"release-{tag}".startswith(wanted)]).encode()
        self.send_response(self.code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


github = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GitHub)
threading.Thread(target=github.serve_forever, daemon=True).start()
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Qbit)
threading.Thread(target=server.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{server.server_port}"

with tempfile.TemporaryDirectory() as home:
    env = {"PATH": f"{home}/bin:{os.environ['PATH']}", "HOME": home, "QBITTORRENT_PROC": f"{home}/proc",
           "QBITTORRENT_TAGS_URL": f"http://127.0.0.1:{github.server_port}/tags/"}

    def call(**request):
        done = subprocess.run([sys.executable, "-I", str(helper), "--cockpit"], input=json.dumps(request) + "\n",
                              capture_output=True, text=True, env=env, timeout=30)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)

    # Nothing is built in: no server, no key, no other way to reach qBittorrent.
    assert call(action="connection") == {"server": "", "configured": False, "revision": "none", "auth": "key", "username": ""}
    assert "No qBittorrent connection is saved" in call(action="overview", revision="none")["error"]
    assert "Usage" in json.loads(subprocess.run([sys.executable, "-I", str(helper)], input='{"action":"overview"}\n',
                                                capture_output=True, text=True, env=env).stdout)["error"]
    assert "restore" not in helper.read_text() and "/etc/cockpit-qbittorrent" not in helper.read_text()
    # A former built-in connection file counts as no connection.
    config = Path(home) / ".config/cockpit-qbittorrent"
    config.mkdir(parents=True)
    (config / "connection.json").write_text('{"mode": "local", "revision": "x"}')
    assert call(action="connection")["configured"] is False

    # Only a working connection is saved; the key never comes back.
    refused = call(action="save-connection", server=url, key="qbt_" + "B2" * 14)["error"]
    assert "rejected the API key" in refused and "Username and password" in refused, refused
    assert call(action="test-connection", server=url, key=KEY) == {"version": "v5.2.0"}
    saved = call(action="save-connection", server=url, key=KEY)
    assert saved["configured"] and saved["server"] == url and KEY not in json.dumps(saved)
    assert call(action="test-connection", server=url) == {"version": "v5.2.0"}, "the saved key is reused for the same server"
    revision = saved["revision"]
    overview = call(action="overview", revision=revision)
    assert len(overview["torrents"]) == 6 and KEY not in json.dumps(overview)
    # Health facts come with the queue; any qBittorrent doesn't report are left empty.
    assert overview["server"] == {"connection_status": "firewalled", "dht_nodes": 312, "free_space": 7 * 2**30}
    maindata_fails = True
    assert call(action="overview", revision=revision)["server"]["free_space"] is None
    maindata_fails = False

    # Bulk start and stop send every selected torrent in one request.
    assert call(action="start", hashes=HASHES[:4], revision=revision) == {"count": 4}
    assert calls[-1] == ("start", {"hashes": "|".join(HASHES[:4])}) and queue[HASHES[0]]["state"] == "downloading"
    assert call(action="stop", hashes=HASHES[:2] + HASHES[:1], revision=revision) == {"count": 2}, "duplicates count once"
    assert call(action="stop", hash=HASHES[5], revision=revision) == {"count": 1}, "a single torrent still works"
    # Remove keeps files unless deleting them is asked for, and is confirmed against the queue.
    assert call(action="remove", hashes=HASHES[:2], revision=revision) == {"count": 2, "deletedFiles": False}
    assert calls[-1] == ("delete", {"hashes": "|".join(HASHES[:2]), "deleteFiles": "false"})
    assert call(action="remove", hashes=[HASHES[2]], deleteFiles=True, revision=revision) == {"count": 1, "deletedFiles": True}
    assert calls[-1][1]["deleteFiles"] == "true" and set(queue) == set(HASHES[3:])
    # Refusals: gone torrents, bad identifiers, empty or oversized selections, a stale page.
    before = len(calls)
    assert "no longer in the queue" in call(action="stop", hashes=[HASHES[0], HASHES[3]], revision=revision)["error"]
    assert "Invalid torrent identifier" in call(action="start", hashes=["../x"], revision=revision)["error"]
    assert "Select from 1 to" in call(action="start", hashes=[], revision=revision)["error"]
    assert "Select from 1 to" in call(action="start", hashes=[HASHES[3]] * 1001, revision=revision)["error"]
    assert "changed" in call(action="start", hashes=[HASHES[3]], revision="old")["error"]
    assert "Unsupported" in call(action="cleanup", revision=revision)["error"], "verified cleanup was removed"
    assert len(calls) == before, "nothing was sent to qBittorrent for a refused request"

    # Audio Languages checks files against the queue through the same saved connection.
    import importlib.util  # noqa: E402
    queue_dir = root / "payload/libexec/cockpit-disk-usage-queue"
    sys.path.insert(0, str(queue_dir))
    sys.dont_write_bytecode = True
    os.environ["HOME"] = home
    spec = importlib.util.spec_from_file_location("audio_languages", queue_dir / "audio-languages.py")
    audio = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(audio)
    assert audio.torrent_paths() == {Path(f"/srv/downloads/{h[0]}/video.mkv") for h in HASHES[3:]}
    checks = audio.torrent_checks([{"path": f"/srv/downloads/{HASHES[3][0]}/video.mkv"}, {"path": "/srv/other.mkv"}])
    assert list(checks.values()) == ["queued", "clear"], checks
    (config / "connection.json").unlink()
    assert list(audio.torrent_checks([{"path": "/srv/other.mkv"}]).values()) == ["unchecked"], "no connection: unchecked"

    # A connection file saved before sign-in choices existed (an API key only) still works.
    (config / "connection.json").write_text(json.dumps({"mode": "http", "server": url, "key": KEY, "revision": "old-file"}))
    assert call(action="connection") == {"server": url, "configured": True, "revision": "old-file", "auth": "key", "username": ""}
    assert len(call(action="overview", revision="old-file")["torrents"]) == 3

    # Username and password (qBittorrent 4.1 to 5.1, or newer without an API key).
    password = dict(server=url, auth="password", username=USER)
    assert "rejected the username or password" in call(action="test-connection", **password, password="wrong-one")["error"]
    fake["reject_401"] = True  # newer qBittorrent answers a wrong password with 401
    assert "rejected the username or password" in call(action="test-connection", **password, password="wrong-one")["error"]
    fake["reject_401"] = False
    assert "Enter the qBittorrent Web UI username" in call(action="test-connection", server=url, auth="password", password=PASSWORD)["error"]
    assert "Enter the qBittorrent Web UI password" in call(action="test-connection", **password)["error"], "no saved password yet"
    assert "Choose how" in call(action="test-connection", server=url, auth="token", key=KEY)["error"]
    assert call(action="test-connection", **password, password=PASSWORD) == {"version": "v5.2.0"}
    saved = call(action="save-connection", **password, password=PASSWORD)
    assert saved["auth"] == "password" and saved["username"] == USER and PASSWORD not in json.dumps(saved)
    stored = json.loads((config / "connection.json").read_text())
    assert stored["auth"] == "password" and stored["password"] == PASSWORD and "key" not in stored
    assert stat.S_IMODE((config / "connection.json").stat().st_mode) == 0o600, "the saved password is private"
    assert call(action="test-connection", **password) == {"version": "v5.2.0"}, "the saved password is reused"
    assert "Enter the qBittorrent Web UI password" in call(action="test-connection", **{**password, "username": "other"})["error"], \
        "a saved password is only reused for the same username"
    revision = saved["revision"]
    before = len(logins)
    overview = call(action="overview", revision=revision)
    assert len(overview["torrents"]) == 3 and len(logins) == before + 1, "one sign-in per run, its cookie reused"
    assert not sessions, "the run signs out when it is done"
    # A session that expires mid-run is signed in again once, and the request repeated.
    fake.update(cookie_requests=0, drop_at=2)
    before = len(logins)
    assert len(call(action="overview", revision=revision)["torrents"]) == 3
    assert len(logins) == before + 2, logins
    fake.update(drop_at=None, refuse=True)
    before = len(logins)
    assert "refused the request after signing in" in call(action="overview", revision=revision)["error"]
    assert len(logins) == before + 1, "a refusal straight after signing in is not retried"
    fake["refuse"] = False
    # qBittorrent 5.x names with a password sign-in.
    assert call(action="stop", hashes=HASHES[3:5], revision=revision) == {"count": 2}
    assert calls[-1] == ("stop", {"hashes": "|".join(HASHES[3:5])})
    # Saved secrets never come back, even when qBittorrent echoes one.
    queue[HASHES[5]]["name"] = f"Named {PASSWORD} by mistake"
    assert PASSWORD not in json.dumps(call(action="overview", revision=revision))
    queue[HASHES[5]]["name"] = "Torrent f"

    # qBittorrent before 5.0: pause and resume, "paused" when adding, files without an index.
    fake["legacy"] = True
    assert "rejected the API key" in call(action="test-connection", server=url, key=KEY)["error"], "no API keys before 5.2"
    assert call(action="test-connection", **password) == {"version": "v4.6.7"}
    assert call(action="start", hashes=HASHES[3:5], revision=revision) == {"count": 2}
    assert calls[-1] == ("resume", {"hashes": "|".join(HASHES[3:5])}) and queue[HASHES[3]]["state"] == "downloading"
    assert call(action="stop", hash=HASHES[3], revision=revision) == {"count": 1}
    assert calls[-1] == ("pause", {"hashes": HASHES[3]}) and queue[HASHES[3]]["state"] == "pausedDL"
    assert call(action="add", magnet="magnet:?xt=urn:btih:" + "1" * 40, stopped=True, revision=revision) == {}
    assert "paused=true" in calls[-1][1] and "stopped" not in calls[-1][1], calls[-1]
    torrent = "ZDQ6bmFtZTE6eGU="  # base64 of a tiny bencoded dictionary
    assert call(action="add", torrent=torrent, stopped=False, revision=revision) == {}
    assert 'name="paused"\r\n\r\nfalse' in calls[-1][1] and 'name="stopped"' not in calls[-1][1]
    details = call(action="details", hash=HASHES[4], revision=revision)
    assert details["files"][0]["index"] == 0 and details["properties"]["total_uploaded"] == 9
    assert details["properties"]["comment"] == "Example comment"
    assert call(action="file-priority", hash=HASHES[4], indexes=[0], priority=0, revision=revision) == {}
    assert calls[-1] == ("filePrio", {"hash": HASHES[4], "id": "0", "priority": "0"})

    # The version against the newest release, and how this server's qBittorrent is installed.
    fake["legacy"] = False
    revision = call(action="save-connection", server=url, key=KEY)["revision"]
    proc, tools = Path(home) / "proc", Path(home) / "bin"
    tools.mkdir()

    def processes(*groups):
        shutil.rmtree(proc, ignore_errors=True)
        proc.mkdir()
        for number, (name, group) in enumerate(groups, 100):
            (proc / str(number)).mkdir()
            (proc / str(number) / "comm").write_text(name + "\n")
            (proc / str(number) / "cgroup").write_text(f"0::{group}\n")

    def apt(installed, candidate):
        (tools / "apt-cache").write_text(f"#!/bin/sh\n[ \"$2\" = qbittorrent-nox ] || exit 0\necho 'qbittorrent-nox:'\n"
                                         f"echo '  Installed: {installed}'\necho '  Candidate: {candidate}'\n")
        (tools / "apt-cache").chmod(0o755)

    apt("(none)", "4.6.3-1")
    processes(("sshd", "/system.slice/ssh.service"))
    state = call(action="version-status", revision=revision)
    assert state == {"version": "5.2.0", "newest": "5.10.1", "outdated": True, "method": "unknown", "package": "", "candidate": None}, state
    asked = GitHub.asked
    assert call(action="version-status", revision=revision)["newest"] == "5.10.1" and GitHub.asked == asked, "kept, not asked again"
    processes(("qbittorrent-nox", "/system.slice/docker-0123.scope"))
    assert call(action="version-status", revision=revision)["method"] == "docker"
    processes(("qbittorrent-nox", "/machine.slice/libpod-0123.scope"))
    assert call(action="version-status", revision=revision)["method"] == "podman"
    processes(("qbittorrent-nox", "/system.slice/docker-0123.scope"), ("qbittorrent-nox", "/system.slice/qbittorrent.service"))
    assert call(action="version-status", revision=revision)["method"] == "unknown", "two of them: which one answers isn't known"
    processes(("qbittorrent-nox", "/system.slice/qbittorrent.service"))
    assert call(action="version-status", revision=revision)["method"] == "other", "no package is installed"
    apt("1:5.2.0-1ubuntu2", "1:5.9.4-1")
    state = call(action="version-status", revision=revision)
    assert (state["method"], state["package"], state["candidate"]) == ("package", "qbittorrent-nox", "5.9.4"), state
    apt("5.2.0-1", "5.2.0-1")
    assert call(action="version-status", revision=revision)["candidate"] is None, "apt has nothing newer"
    apt("4.6.3-1", "4.6.3-1")
    assert call(action="version-status", revision=revision)["method"] == "other", "the package isn't the version that answers"
    GitHub.tags = ["5.2.0", "6.0.0", "6.1.0beta1"]
    assert call(action="version-status", force=True, revision=revision)["newest"] == "6.0.0", "a new major version is found"
    GitHub.tags = ["5.2.0", "5.3.0rc1"]
    assert call(action="version-status", force=True, revision=revision)["outdated"] is False
    GitHub.code = 403
    assert "limiting requests" in call(action="version-status", force=True, revision=revision)["error"]
    assert KEY not in (config / "newest-version.json").read_text()
    fake["legacy"] = True
    revision = call(action="save-connection", server=url, auth="password", username=USER, password=PASSWORD)["revision"]
    assert call(action="version-status", revision=revision)["version"] == "4.6.7", "a username and password sign-in works too"

    # TV Shows uses the helper as a module with the saved connection, whichever sign-in it is.
    sys.modules.pop("qbittorrent_cockpit", None)
    qb = importlib.machinery.SourceFileLoader("qbittorrent_cockpit", str(helper)).load_module()
    saved = qb.connection(config / "connection.json")
    qb.URL = saved["server"]
    assert PASSWORD not in repr(saved["key"])
    qb.api(saved["key"], "torrents/createCategory", form={"category": "TV", "savePath": ""})
    qb.add(saved["key"], {"stopped": False, "category": "TV", "magnet": "magnet:?xt=urn:btih:" + "2" * 40})
    assert "paused=false" in calls[-1][1] and "category=TV" in calls[-1][1]
    assert {row["hash"] for row in qb.info(saved["key"])} == set(HASHES[3:])
    sessions.clear()  # an expired session: the module signs in again by itself
    assert len(qb.info(saved["key"])) == 3
    fake["legacy"] = False

    # Too many failed sign-ins: qBittorrent blocks the address, and the page says so.
    fake["ban"] = True
    assert "blocked sign-ins" in call(action="overview", revision=revision)["error"]
    fake["ban"] = False
server.shutdown()
print("qBittorrent no built-in connection, saved connection, health facts, bulk start/stop/remove, refusal, "
      "username and password sign-in, re-sign-in, pre-5.0 names, old saved file and version tests passed.")
