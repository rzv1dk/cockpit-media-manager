#!/usr/bin/python3
"""Emby library import against a local stand-in server: no real Emby or network is used."""
import http.server
import importlib.util
import json
import sys
import threading
from pathlib import Path

root = Path(__file__).resolve().parents[1]
queue_dir = root / "payload/libexec/cockpit-disk-usage-queue"
sys.dont_write_bytecode = True
sys.path.insert(0, str(queue_dir))
seen = {}


class Emby(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        seen.update(path=self.path, token=self.headers.get("X-Emby-Token"))
        if self.path == "/emby/Library/VirtualFolders":
            body = json.dumps([{"Name": "Movies", "ItemId": "f137a2dd", "CollectionType": "movies", "Locations": ["/media/movies", "relative"]},
                               {"Name": "Home", "Locations": ["/media/home"]},
                               {"Name": "Music", "CollectionType": "music", "Locations": []}]).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/emby/System/Info":
            ok = self.headers.get("X-Emby-Token") == "k" * 32
            self.send_response(200 if ok else 401)
            self.end_headers()
            if ok:
                self.wfile.write(json.dumps({"Version": "4.9.1.80", "ServerName": "media-box"}).encode())
        elif self.path.startswith("/emby/Items?"):
            items = [{"Id": str(n), "Type": "Movie", "Name": "x" * 100} for n in range(20)]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"Items": items, "TotalRecordCount": 20}).encode())
        elif self.path == "/notemby/emby/System/Info":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"hello": "world"}')
        else:
            self.send_response(302)
            self.send_header("Location", "http://example.invalid/")
            self.end_headers()


server = http.server.HTTPServer(("127.0.0.1", 0), Emby)
threading.Thread(target=server.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{server.server_port}"
spec = importlib.util.spec_from_file_location("rename_formats", queue_dir / "rename-formats.py")
rename = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rename)

libraries = rename.emby_libraries(url, "k" * 32)
assert seen == {"path": "/emby/Library/VirtualFolders", "token": "k" * 32}, seen
assert [{k: v for k, v in item.items() if k != "id"} for item in libraries] == [
    {"name": "Movies", "type": "movies", "locations": ["/media/movies"]},
    {"name": "Home", "type": "mixed", "locations": ["/media/home"]},
    {"name": "Music", "type": "music", "locations": []}], libraries
assert libraries[0]["id"] == "f137a2dd", "Emby's library id"
assert len({item["id"] for item in libraries}) == 3, "a library without an id gets a stable one from its name"
assert rename.emby_libraries(f"{url}/emby/", "k" * 32) == libraries
try:
    rename.emby_libraries(f"{url}/redirect", "k" * 32)
    raise AssertionError("followed a redirect")
except ValueError:
    pass
for bad in ("ftp://host", "http://user:pass@host", "http://host/?q", "http://host:0"):
    try:
        rename.emby_url(bad)
        raise AssertionError(f"accepted {bad}")
    except ValueError:
        pass

# Test and Save report Emby's version; a wrong key or a non-Emby server is refused.
assert rename.emby_info(url, "k" * 32) == ("4.9.1.80", "media-box")
for args, message in (((url, "x" * 32), "did not answer"), ((f"{url}/notemby", "k" * 32), "not like an Emby server")):
    try:
        rename.emby_info(*args)
        raise AssertionError(f"accepted {args}")
    except ValueError as error:
        assert message in str(error), error
import tempfile  # noqa: E402
with tempfile.TemporaryDirectory() as folder:
    rename.SETTINGS = Path(folder) / "settings.json"
    assert rename.emby_connection("emby-settings", {}) == {"server": "", "key": False}, "no Emby server is built in"
    tested = rename.emby_connection("emby-test", {"server": url, "key": "k" * 32})
    assert tested == {"server": url, "key": True, "version": "4.9.1.80", "name": "media-box"}
    assert not rename.SETTINGS.exists(), "testing saves nothing"
    saved = rename.emby_connection("emby-save", {"server": url, "key": "k" * 32})
    assert saved["version"] == "4.9.1.80" and rename.emby_connection("emby-settings", {}) == {"server": url, "key": True}
    assert rename.emby_connection("emby-test", {"server": url})["version"] == "4.9.1.80", "the saved key is reused"
    try:
        rename.emby_connection("emby-save", {"server": url, "key": "x" * 32})
        raise AssertionError("saved a key Emby rejected")
    except ValueError:
        pass
# Every item for Rename comes in pages, each read whole only up to a limit.
import library_naming as naming  # noqa: E402
import naming_core  # noqa: E402
assert len(list(naming.emby_items(url, "k" * 32))) == 20
naming_core.EMBY_PAGE_LIMIT = 1000
try:
    list(naming.emby_items(url, "k" * 32))
    raise AssertionError("read a page over the limit")
except RuntimeError as error:
    assert "more data than expected" in str(error), error
server.shutdown()
print("Emby version check, library import, URL validation, redirect refusal and page size tests passed.")
