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
            body = json.dumps([{"Name": "Movies", "CollectionType": "movies", "Locations": ["/media/movies", "relative"]},
                               {"Name": "Home", "Locations": ["/media/home"]},
                               {"Name": "Music", "CollectionType": "music", "Locations": []}]).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)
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
assert libraries == [{"name": "Movies", "type": "movies", "locations": ["/media/movies"]},
                     {"name": "Home", "type": "mixed", "locations": ["/media/home"]},
                     {"name": "Music", "type": "music", "locations": []}], libraries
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
server.shutdown()
print("Emby library import, URL validation and redirect refusal tests passed.")
