#!/usr/bin/python3
"""qBittorrent helper against a local stand-in Web API: no real qBittorrent or network is used.
Checks there is no built-in connection or key, that only a working connection is saved, and
the bulk start, stop and remove actions (with and without deleting files)."""
import http.server
import json
import os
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
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            self.reply(403, "Forbidden")
            return False
        return True

    def do_GET(self):
        if not self.authorised():
            return
        url = urlsplit(self.path)
        if url.path == "/api/v2/app/version":
            return self.reply(200, "v5.2.0")
        if url.path == "/api/v2/torrents/info":
            wanted = parse_qs(url.query).get("hashes", [None])[0]
            rows = [row for row in queue.values() if not wanted or row["hash"] in wanted.split("|")]
            return self.reply(200, json.dumps(rows))
        if url.path == "/api/v2/torrents/files":
            name = parse_qs(url.query)["hash"][0][0]
            return self.reply(200, json.dumps([{"index": 0, "name": f"{name}/video.mkv", "size": 1, "progress": 1, "priority": 1}]))
        if url.path == "/api/v2/transfer/info":
            return self.reply(200, json.dumps({"connection_status": "firewalled", "dht_nodes": 312}))
        if url.path == "/api/v2/sync/maindata":
            return self.reply(500, "") if maindata_fails else self.reply(200, json.dumps({"server_state": {"free_space_on_disk": 7 * 2**30}}))
        if url.path == "/api/v2/torrents/trackers":
            return self.reply(200, "[]")
        self.reply(404)

    def do_POST(self):
        if not self.authorised():
            return
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
        action = urlsplit(self.path).path.rsplit("/", 1)[-1]
        calls.append((action, form))
        hashes = form["hashes"].split("|")
        if action == "delete":
            for value in hashes:
                queue.pop(value, None)
        else:
            for value in hashes:
                queue[value]["state"] = "downloading" if action == "start" else "stoppedDL"
        self.reply(200, "")


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Qbit)
threading.Thread(target=server.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{server.server_port}"

with tempfile.TemporaryDirectory() as home:
    env = {"PATH": os.environ["PATH"], "HOME": home}

    def call(**request):
        done = subprocess.run([sys.executable, "-I", str(helper), "--cockpit"], input=json.dumps(request) + "\n",
                              capture_output=True, text=True, env=env, timeout=30)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)

    # Nothing is built in: no server, no key, no other way to reach qBittorrent.
    assert call(action="connection") == {"server": "", "configured": False, "revision": "none"}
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
    assert "rejected the API key" in call(action="save-connection", server=url, key="qbt_" + "B2" * 14)["error"]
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
server.shutdown()
print("qBittorrent no built-in connection, saved connection, health facts, bulk start/stop/remove and refusal tests passed.")
