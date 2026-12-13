#!/usr/bin/python3
"""Browser test: every Media Manager page is opened in headless Chrome. The pages'
commands are answered by Media Manager's own helpers, run from a temporary copy that
reads a test configuration and a temporary home folder, so nothing on this machine is
changed. Script errors and helper failures fail the test. Needs: pip install playwright,
and Google Chrome (preinstalled on GitHub's Ubuntu runners)."""
import functools
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import sync_playwright

repo = Path(__file__).resolve().parents[2]
PAGES = {"index": "Overview", "encode": "Encode", "rename": "Rename", "audio-languages": "Audio Languages",
         "deduplication": "Deduplication", "tree-size": "Tree Size", "prowlarr": "Prowlarr", "qbittorrent": "qBittorrent",
         "youtube": "YouTube", "tvshows": "TV Shows", "settings": "Settings"}
REAL_CONFIG = 'Path("/etc/cockpit-media-manager/config.json")'

with tempfile.TemporaryDirectory() as folder:
    base = Path(folder)
    root, home, media = base / "release", base / "home", base / "media"
    shutil.copytree(repo / "payload", root, ignore=shutil.ignore_patterns("__pycache__"))
    config = base / "config.json"
    site = root / "libexec/cockpit-disk-usage-queue/site_config.py"
    text = site.read_text()
    assert text.count(REAL_CONFIG) == 1
    site.write_text(text.replace(REAL_CONFIG, f"Path({str(config)!r})"))
    for d in ("Movies/Arrival (2016)", "TV Shows/Severance/Season 1", "downloads/working"):
        (media / d).mkdir(parents=True)
    (media / "Movies/Arrival (2016)/Arrival (2016).mkv").write_bytes(b"x" * 2 * 2**20)
    (media / "TV Shows/Severance/Season 1/Severance S01E01.mkv").write_bytes(b"y" * 4096)
    (media / "Movies/Arrival (2016)/Arrival (2016) copy.mkv").write_bytes(b"x" * 2 * 2**20)  # an exact duplicate
    config.write_text(json.dumps({
        "libraries": [{"name": "Movies", "type": "movies", "path": str(media / "Movies")},
                      {"name": "TV Shows", "type": "tvshows", "path": str(media / "TV Shows")}],
        "downloads": [str(media / "downloads")], "excluded": [str(media / "downloads/working")],
        "encodedFolder": str(media / ".cockpit-encoded")}))
    home.mkdir()
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "LANG": "C.UTF-8"}
    failures, ran = [], []

    def run(argv, data):
        argv = [sys.executable if a == "/usr/bin/python3" else
                a.replace("/usr/local/libexec/", f"{root}/libexec/", 1) for a in argv]
        script = next((a for a in argv if a.startswith(str(root))), None)
        if not script:  # only Media Manager's own helpers are run
            failures.append(f"unexpected command {argv}")
            return {"status": 1, "out": "", "err": "not available in the test"}
        ran.append(Path(script).name)
        try:
            done = subprocess.run(argv, input=data, capture_output=True, text=True, env=env, cwd=base, timeout=30)
        except subprocess.TimeoutExpired:
            failures.append(f"timed out: {argv}")
            return {"status": 124, "out": "", "err": "timed out"}
        if "Traceback" in done.stderr:
            failures.append(f"{Path(script).name} crashed:\n{done.stderr[-1500:]}")
        return {"status": done.returncode, "out": done.stdout, "err": done.stderr.strip()[-500:]}

    web = base / "web"
    (web / "base1").mkdir(parents=True)
    (web / "base1/cockpit.js").write_text((repo / "tests/ui/cockpit-stub.js").read_text())
    (web / "disk-usage").symlink_to(root / "disk-usage")
    (web / "favicon.ico").write_bytes(b"")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            body = json.dumps(run(request["argv"], request["input"])).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the page moved on before the helper finished
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(web)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/disk-usage"
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.on("pageerror", lambda e: errors.append(f"{page.url}: {e}"))
        page.on("console", lambda m: errors.append(f"{page.url}: {m.text}") if m.type == "error" else None)
        for name, heading in PAGES.items():
            page.goto(f"{url}/{name}.html")
            page.wait_for_selector(f"h1:has-text('{heading}')", timeout=10000)
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(300)
            nav = page.locator(".mm-sidebar a, nav a").all_inner_texts()
            assert "Overview" in [n.strip() for n in nav], f"{name}: Overview missing from the sidebar {nav}"
            page.wait_for_selector(".mm-topbar .mm-chip:has-text('Administrator')", timeout=5000)
            if name in ("index", "settings"):  # the configured folders come back from the helpers
                page.wait_for_function(
                    """want => document.body.innerText.includes(want) ||
                        [...document.querySelectorAll("input")].some(i => i.value === want)""",
                    arg=str(media / "Movies"), timeout=10000)
        page.goto(f"{url}/tree-size.html")
        page.wait_for_function("document.querySelector('#ts-scan') && !document.querySelector('#ts-scan').disabled", timeout=10000)
        page.click("#ts-scan")
        page.wait_for_selector("#ts-chart path", timeout=15000)
        assert page.locator("#ts-rows tr.folder").count() == 1, "Movies holds one film folder"
        page.locator("#ts-rows tr.folder", has_text="Arrival (2016)").click()
        page.wait_for_selector("#ts-crumbs button[aria-current]:has-text('Arrival (2016)')", timeout=10000)
        assert page.locator("#ts-rows tr", has_text="Arrival (2016) copy.mkv").count() == 1
        page.locator("#ts-dupes-here").click()
        arrival = str(media / "Movies/Arrival (2016)")
        jumps = page.evaluate("window.__jumps || []")
        assert jumps == [f"/disk-usage/deduplication#/?folder={quote(arrival, safe="()!*'")}"], jumps
        page.locator("#ts-chart circle.centre").click()  # back up
        page.wait_for_selector("#ts-crumbs button[aria-current][title$='/Movies']", timeout=10000)
        page.locator("#ts-rows tr.folder button[aria-label^='Re-encode']").first.click()
        assert page.evaluate("window.__jumps").pop() == f"/disk-usage/encode#/?folder={quote(arrival, safe="()!*'")}"
        assert page.locator("#ts-crumbs button[aria-current][title$='/Movies']").count() == 1, "the button doesn't open the folder"
        # The pages open with that folder: Deduplication scans it, Encode scans it once without saving.
        page.goto(f"{url}/deduplication.html#/?folder={quote(arrival, safe="()!*'")}")
        page.wait_for_selector("text=Arrival (2016) copy.mkv", timeout=15000)
        assert page.locator("input[name=root]:checked").evaluate_all("els => els.map(e => e.value)") == [arrival]
        page.goto(f"{url}/encode.html#/?folder={quote(arrival, safe="()!*'")}")
        page.wait_for_selector("#scan-note:not([hidden])", timeout=10000)
        assert page.input_value("#paths") == arrival
        page.goto(f"{url}/tree-size.html")
        page.wait_for_function("!document.querySelector('#ts-scan').disabled", timeout=10000)
        page.click("#ts-scan")
        page.wait_for_selector("#ts-chart path", timeout=15000)
        page.locator("#ts-rows tr.folder", has_text="Arrival (2016)").click()
        page.wait_for_selector("#ts-crumbs button[aria-current]:has-text('Arrival (2016)')", timeout=10000)
        page.locator("#ts-chart circle.centre").click()  # back up
        page.wait_for_selector("#ts-crumbs button[aria-current][title$='/Movies']", timeout=10000)
        page.locator("#ts-chart circle.centre").click()  # the top folder has no parent: stays put
        assert page.locator("#ts-crumbs button").count() == 1
        # TV Shows: a watched show is listed; without saved connections the page says so and
        # Episodes reports it instead of failing.
        tv_state = home / ".local/state/cockpit-media-tvshows"
        tv_state.mkdir(parents=True, exist_ok=True)
        (tv_state / "watchlist.json").write_text(json.dumps(
            [{"id": "abc123", "name": "Severance", "year": 2022, "qualities": ["1080", "720"], "missing": 3, "checked": 1765600000}]))
        page.goto(f"{url}/tvshows.html")
        page.wait_for_selector("#tv-shows tr:has-text('Severance')", timeout=10000)
        assert "Emby, Prowlarr and qBittorrent connections" in page.text_content("#tv-banner")
        assert page.locator("#tv-shows input[type=checkbox]:checked").count() == 2
        assert page.locator("#tv-fetch-all").is_disabled(), "nothing can be fetched without the connections"
        page.locator("#tv-shows button", has_text="Episodes").click()
        page.wait_for_selector("#tv-episodes-status:has-text('Save the Emby connection')", timeout=10000)
        page.screenshot(path="/tmp/tvshows.png", full_page=True)
        page.goto(f"{url}/deduplication.html")
        page.wait_for_load_state("networkidle")
        page.select_option("#min-size", "1")  # the sample files are tiny
        page.click("#start")
        page.wait_for_selector("text=Arrival (2016) copy.mkv", timeout=15000)
        # Select by filter: matching copies are selected, but never every copy in a group.
        page.fill("#filter-value", "copy")
        page.wait_for_selector("#filter-count:has-text('1 file matches')", timeout=5000)
        page.click("#filter-select")
        assert page.text_content("#delete") == "Delete 1 selected…", page.text_content("#delete")
        row = page.locator("#groups tr", has_text="Arrival (2016) copy.mkv")
        assert row.locator("input[type=checkbox]").is_checked()
        page.click("#filter-unselect")
        assert page.text_content("#delete") == "Delete selected…"
        page.select_option("#filter-field", "path")
        page.select_option("#filter-test", "glob")
        page.fill("#filter-value", "*arrival*.mkv")
        page.click("#filter-select")
        group = page.locator("#groups tbody", has_text="Arrival (2016) copy.mkv")
        boxes = group.locator("input[type=checkbox]")
        assert boxes.count() >= 2 and sum(boxes.nth(i).is_checked() for i in range(boxes.count())) == boxes.count() - 1
        assert "so one was left unselected" in page.text_content("#action-status")
        page.screenshot(path="/tmp/dedup-filter.png", full_page=True)
        version = page.locator(f"text={(root / 'VERSION').read_text().strip()}").count()
        assert version, "the version from the release is not shown"
        browser.close()
    server.shutdown()
    problems = errors + failures
    assert not problems, "\n".join(problems)
    print(f"All {len(PAGES)} pages rendered against the real helpers ({', '.join(sorted(set(ran)))}) without errors.")
