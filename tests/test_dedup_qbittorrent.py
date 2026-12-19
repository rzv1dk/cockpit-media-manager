#!/usr/bin/python3
"""Deduplication and qBittorrent: the queue lookup through the real qBittorrent helper against a local
stand-in Web API, the Seeding marks in scan results, and the delete helper using the same lookup.
No real qBittorrent or network is used; nothing outside a temporary folder is read or changed."""
import http.server
import io
import json
import os
import sys
import tempfile
import threading
from contextlib import redirect_stderr, redirect_stdout
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))
import site_config  # noqa: E402
import deduplication as dedup  # noqa: E402

KEY = "qbt_" + "C3" * 14
torrents = {}
broken = {"files": False}


class Qbit(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body=""):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            return self.reply(403, "Forbidden")
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        if url.path == "/api/v2/app/version":
            return self.reply(200, "v5.2.0")
        if url.path == "/api/v2/torrents/info":
            wanted = query.get("hashes", [None])[0]
            rows = [row for key, (row, _) in torrents.items() if not wanted or key in wanted.split("|")]
            return self.reply(200, json.dumps(rows))
        if url.path == "/api/v2/torrents/files":
            if broken["files"]:
                return self.reply(500, "")
            return self.reply(200, json.dumps(torrents[query["hash"][0]][1]))
        if url.path in ("/api/v2/torrents/trackers",):
            return self.reply(200, "[]")
        if url.path in ("/api/v2/transfer/info", "/api/v2/sync/maindata"):
            return self.reply(200, "{}")
        self.reply(404)


def torrent(key, save, names, metadata=True):
    files = [{"index": i, "name": name, "size": 1, "progress": 1, "priority": 1} for i, name in enumerate(names)]
    torrents[key] = ({"hash": key, "name": key[:4], "state": "uploading", "save_path": str(save),
                      "has_metadata": metadata}, files)


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Qbit)
threading.Thread(target=server.serve_forever, daemon=True).start()

with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    os.environ["HOME"] = str(base / "home")
    media = base / "media"
    for sub in ("movies/Arrival (2016)", "downloads/Arrival.2016.1080p", "downloads/Other"):
        (media / sub).mkdir(parents=True)
    data = os.urandom(2 * 1024 * 1024)
    library = media / "movies/Arrival (2016)/Arrival (2016).mkv"
    seeding = media / "downloads/Arrival.2016.1080p/Arrival.2016.1080p.mkv"
    finished = media / "downloads/Other/copy.mkv"
    for path in (library, seeding, finished):
        path.write_bytes(data)
    site_config._apply(site_config.parse({
        "libraries": [{"name": "Movies", "type": "movies", "path": str(media / "movies")}],
        "downloads": [str(media / "downloads")]}))
    downloads = media / "downloads"
    torrent("a" * 40, downloads, ["Arrival.2016.1080p/Arrival.2016.1080p.mkv", "Arrival.2016.1080p/sample.mkv"])
    torrent("b" * 40, downloads, [], metadata=False)  # a magnet link still fetching metadata

    def scan():
        with redirect_stdout(io.StringIO()):
            return dedup.main({"mode": "exact", "minSize": 1, "roots": [str(media / "movies"), str(downloads)]})

    def marks(result):
        return {Path(f["path"]).name: f.get("seeding") for g in result["groups"] for f in g["files"]}

    # No connection saved: nothing is marked and nothing is refused for qBittorrent.
    assert dedup.torrent_files() is None
    result = scan()
    assert result["seedingCheck"] == "none" and not any(marks(result).values()), result

    # A saved connection (written as the qBittorrent page saves it): the seeding copy is marked.
    config = base / "home/.config/cockpit-qbittorrent"
    config.mkdir(parents=True)
    (config / "connection.json").write_text(json.dumps({
        "mode": "http", "server": f"http://127.0.0.1:{server.server_port}", "key": KEY, "revision": "r1"}))
    files = dedup.torrent_files()
    assert seeding in files and Path(f"{seeding}.!qB") in files and finished not in files, files
    result = scan()
    assert result["seedingCheck"] == "ok"
    assert marks(result) == {"Arrival (2016).mkv": False, "Arrival.2016.1080p.mkv": True, "copy.mkv": False}, marks(result)

    # The lookup is done once per scan, and not at all when no downloads file is in a group.
    calls = []
    real = dedup.torrent_files
    dedup.torrent_files = lambda: calls.append(1) or real()
    scan()
    assert len(calls) == 1
    with redirect_stdout(io.StringIO()):
        dedup.main({"mode": "exact", "minSize": 1, "roots": [str(media / "movies")]})
    assert len(calls) == 1
    dedup.torrent_files = real

    # The delete helper refuses the seeding copy and deletes the finished one through the same lookup.
    loader = SourceFileLoader("cockpit_disk_usage_actions", str(root / "payload/libexec/cockpit-disk-usage-actions"))
    actions = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(actions)
    request = json.dumps({"keep": [{"path": str(library), "fingerprint": dedup.fingerprint(library.lstat())}],
                          "delete": [{"path": str(p), "fingerprint": dedup.fingerprint(p.lstat())} for p in (seeding, finished)]})
    out, err = io.StringIO(), io.StringIO()
    sys.stdin = io.TextIOWrapper(io.BytesIO(request.encode() + b"\n"))
    with redirect_stdout(out), redirect_stderr(err):
        assert actions.main(["delete-group"]) == 0, err.getvalue()
    results = {Path(r["path"]).name: r for r in json.loads(out.getvalue())["results"]}
    assert results["Arrival.2016.1080p.mkv"]["message"] == actions.SEEDING and seeding.exists()
    assert results["copy.mkv"]["deleted"] and not finished.exists()

    # A saved connection that cannot be read in full: the scan says so and deletes in downloads are refused.
    broken["files"] = True
    try:
        real()
        raise AssertionError("an incomplete queue was accepted")
    except ValueError:
        pass
    result = scan()
    assert result["seedingCheck"] == "failed" and not any(marks(result).values())
    err = io.StringIO()
    with redirect_stdout(io.StringIO()), redirect_stderr(err):
        assert actions.main(["delete", str(seeding), dedup.fingerprint(seeding.lstat())]) == 1
    assert "Could not check qBittorrent" in err.getvalue() and seeding.exists()
    broken["files"] = False
    (config / "connection.json").write_text(json.dumps({"mode": "http", "server": "http://127.0.0.1:1", "key": KEY, "revision": "r1"}))
    assert scan()["seedingCheck"] == "failed", "an unreachable qBittorrent counts as a failed check"
server.shutdown()
print("Deduplication qBittorrent lookup, Seeding marks, one lookup per scan and seeding delete refusal tests passed.")
