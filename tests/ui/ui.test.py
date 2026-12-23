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
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from urllib.parse import parse_qs, urlsplit
import threading
from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import sync_playwright

PREFIX = "media"

def shots(page, name, ready="h1"):
    """With UI_SHOTS set to a folder: screenshots at two widths, light and dark, for reviewing layout."""
    folder = os.environ.get("UI_SHOTS")
    if not folder:
        return
    for scheme in ("light", "dark"):
        page.emulate_media(color_scheme=scheme)
        page.reload()
        page.wait_for_selector(ready, timeout=10000)
        page.wait_for_timeout(600)
        for width in (1280, 1700):
            page.set_viewport_size({"width": width, "height": 900})
            tall = page.evaluate("Math.max(900, ...[...document.querySelectorAll('*')].map(e => e.scrollHeight))")
            page.set_viewport_size({"width": width, "height": min(int(tall) + 40, 6000)})
            page.wait_for_timeout(200)
            page.screenshot(path=f"{folder}/{PREFIX}-{name}-{scheme}-{width}.png", full_page=True)
    page.emulate_media(color_scheme="light")
    page.set_viewport_size({"width": 1280, "height": 900})

repo = Path(__file__).resolve().parents[2]
BROWSER = os.environ.get("UI_BROWSER", "chrome")
PAGES = {"index": "Overview", "encode": "Encode", "rename": "Rename", "audio-languages": "Audio Languages",
         "deduplication": "Deduplication", "tree-size": "Tree Size", "health": "File Health", "prowlarr": "Prowlarr", "qbittorrent": "qBittorrent",
         "tvshows": "TV Shows", "logs": "Logs", "settings": "Settings"}
REAL_CONFIG = 'Path("/etc/cockpit-media-manager/config.json")'

with tempfile.TemporaryDirectory() as folder:
    base = Path(folder)
    root, home, media = base / "release", base / "home", base / "media"
    shutil.copytree(repo / "payload", root, ignore=shutil.ignore_patterns("__pycache__"))
    config = base / "config.json"
    site = root / "libexec/cockpit-disk-usage-queue/site_config.py"
    text = site.read_text()
    assert text.count(REAL_CONFIG) == 1
    # The test's own settings file, which it may write without root (GitHub's runners don't run tests as root).
    assert text.count("if os.geteuid() != 0:") == 1
    site.write_text(text.replace(REAL_CONFIG, f"Path({str(config)!r})").replace("if os.geteuid() != 0:", "if False:"))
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
    class FakeTVmaze(http.server.BaseHTTPRequestHandler):
        """The episode guide: Severance has seasons of 4, 3 and 2 episodes, all aired."""
        def log_message(self, *args):
            pass

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/search/shows" and "Severance" not in self.path:
                body = []
            elif path == "/search/shows":
                body = [{"show": {"id": 7, "name": "Severance", "premiered": "2022-02-18", "status": "Running",
                                  "url": "https://www.tvmaze.com/shows/7/severance"}}]
            elif path.startswith("/tags/release-"):  # qBittorrent's release tags on GitHub
                body = [{"ref": f"refs/tags/release-{tag}"} for tag in ("5.2.3", "5.3.0beta1", "5.3.1")] if path.endswith("-5.") else []
            elif path == "/shows/7/episodes":
                body = [{"season": season, "number": n, "name": f"Guide {season}x{n}", "airdate": "2022-02-18",
                         "airstamp": "2022-02-18T03:00:00+00:00"} for season, count in ((1, 4), (2, 3), (3, 2)) for n in range(1, count + 1)]
            else:
                self.send_response(404)
                self.end_headers()
                return
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    class FakeQBittorrent(http.server.BaseHTTPRequestHandler):
        """A queue with long release names, like real ones."""
        def log_message(self, *args):
            pass

        def do_GET(self):
            path = self.path.split("?")[0]
            names = ["Ghost Adventures S26E07 Gold Town Terror 1080p AMZN WEB-DL DDP2.0 H 264-Kitsune",
                     "The Lincoln Lawyer (2022) S02E08 Covenants and Stipulations 1080p NF WEB-DL 10bit SDR DDP5 1 Atmos x265-ExampleGroup",
                     "The Vampire Diaries (2009) S01-S08 (1080p BluRay x265 10bit EAC3 5 1 Example)", "X-Men 97 S01 WEBRip"]
            states = ["stoppedUP", "stoppedDL", "downloading", "forcedDL"]
            if path == "/api/v2/app/version":
                body = b"v5.2.3"
            elif path == "/api/v2/torrents/info":
                body = json.dumps([{"hash": f"{n:040x}", "name": name, "state": states[n], "progress": [1, 0, 0.278, 0.5][n],
                                    "size": 2_900_000_000, "total_size": 2_900_000_000, "dlspeed": 0, "upspeed": 0, "eta": 8640000,
                                    "ratio": 0.01, "added_on": 1765600000, "category": "", "tags": "", "save_path": "/downloads",
                                    "amount_left": 0, "completion_on": 0, "num_seeds": 3, "num_leechs": 1, "has_metadata": True}
                                   for n, name in enumerate(names)]).encode()
            elif path == "/api/v2/transfer/info":
                body = b'{"connection_status": "connected", "dht_nodes": 300}'
            elif path == "/api/v2/sync/maindata":
                body = b'{"server_state": {"free_space_on_disk": 900000000000}}'
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    qbit = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeQBittorrent)
    threading.Thread(target=qbit.serve_forever, daemon=True).start()
    (home / ".config/cockpit-qbittorrent").mkdir(parents=True)
    (home / ".config/cockpit-qbittorrent/connection.json").write_text(json.dumps(
        {"mode": "http", "server": f"http://127.0.0.1:{qbit.server_port}", "key": "qbt_" + "c" * 28, "revision": "r"}))
    tvmaze = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeTVmaze)
    threading.Thread(target=tvmaze.serve_forever, daemon=True).start()
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "LANG": "C.UTF-8",
           "TVSHOWS_TVMAZE_URL": f"http://127.0.0.1:{tvmaze.server_port}",
           "QBITTORRENT_TAGS_URL": f"http://127.0.0.1:{tvmaze.server_port}/tags/", "QBITTORRENT_PROC": str(base / "proc"), "COCKPIT_MEDIA_MANAGER_LOGS": str(base / "logs")}
    failures, ran, updates = [], [], []
    prowlarr = {}  # canned Prowlarr answers by action, for the version panel (test_prowlarr.py covers the helper itself)
    asked, started = [], []

    def run(argv, data):
        argv = [sys.executable if a == "/usr/bin/python3" else
                a.replace("/usr/local/libexec/", f"{root}/libexec/", 1) for a in argv]
        # The Overview's version check and one-click update: canned GitHub answers and installer output.
        if argv[0] == "curl":
            return {"status": 0, "err": "", "out": json.dumps({"tag_name": "v1.0.0"}) if "api.github.com" in argv[-1] else "9.9.9\n"}
        if argv == ["test", "-x", "/usr/local/sbin/cockpit-plugins-update"]:
            return {"status": 0, "out": "", "err": ""}
        if argv[0] == "/usr/local/sbin/cockpit-plugins-update":
            updates.append(argv)
            return {"status": 0, "out": "== media-manager\n  installing 9.9.9\n", "err": ""}
        if prowlarr and argv[-1] == "prowlarr":
            asked.append(json.loads(data))
            reply = prowlarr[asked[-1]["action"]]
            return {"status": 0, "out": json.dumps(reply() if callable(reply) else reply), "err": ""}
        if argv == ["/usr/local/sbin/cockpit-notify", "status"]:
            return {"status": 0, "err": "", "out": json.dumps({"enabled": False, "events": {"media": True}})}
        if argv[:3] == ["systemctl", "start", "--no-block"]:  # File Health's Check now: what the service would run
            started.append(argv[3])
            subprocess.run([sys.executable, str(root / "libexec/cockpit-disk-usage-queue/health.py"), "scheduled"], env=env, timeout=120)
            return {"status": 0, "out": "", "err": ""}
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
    (web / "cockpit-media-manager").symlink_to(root / "cockpit-media-manager")
    (web / "disk-usage").symlink_to(root / "disk-usage")
    (web / "favicon.ico").write_bytes(b"")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def end_headers(self):
            # Cockpit's policy: styles and scripts only from files, never added inline (eval is allowed only for the test's own checks).
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-eval'; connect-src 'self' ws: wss:; form-action 'self'; base-uri 'self'; object-src 'none'; font-src 'self' data:; img-src 'self' data:")
            super().end_headers()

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
    url = f"http://127.0.0.1:{server.server_port}/cockpit-media-manager"
    errors = []
    with sync_playwright() as p:
        # UI_BROWSER=webkit checks with Safari's engine (needs: python3 -m playwright install webkit).
        browser = (p.webkit.launch() if os.environ.get("UI_BROWSER") == "webkit"
                   else p.chromium.launch(channel="chrome", args=["--no-sandbox"]))
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.on("pageerror", lambda e: errors.append(f"{page.url}: {e}"))
        # Playwright's WebKit adds a <style>body {}</style> of its own while taking a screenshot; the security policy
        # refuses it, which is the policy working, not the page. Chrome adds none, so its run still catches every refusal.
        playwright_style = "Refused to apply a stylesheet because its hash, its nonce, or 'unsafe-inline'"
        page.on("console", lambda m: errors.append(f"{page.url}: {m.text}") if m.type == "error"
                and not (BROWSER == "webkit" and m.text.startswith(playwright_style)) else None)
        fonts = {}
        for name, heading in PAGES.items():
            page.goto(f"{url}/{name}.html")
            page.wait_for_selector(f"h1:has-text('{heading}')", timeout=10000)
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(300)
            shots(page, name)
            fonts[name] = page.evaluate("""() => {
                const size = sel => { const e = document.querySelector(sel); return e ? getComputedStyle(e).font.replace(/"/g, "") : null; };
                return { main: size("main"), h1: size("main h1"), h2: size("main h2"), label: size("main label"),
                         input: size("main input:not([type=checkbox]), main select"), button: size("main button"), td: size("main td") };
            }""")
            nav = page.locator(".mm-sidebar a, nav a").all_inner_texts()
            assert "Overview" in [n.strip() for n in nav], f"{name}: Overview missing from the sidebar {nav}"
            page.wait_for_selector(".mm-topbar .mm-chip:has-text('Administrator')", timeout=5000)
            if name in ("index", "settings"):  # the configured folders come back from the helpers
                page.wait_for_function(
                    """want => document.body.innerText.includes(want) ||
                        [...document.querySelectorAll("input")].some(i => i.value === want)""",
                    arg=str(media / "Movies"), timeout=10000)
        # Rename formats: field chips insert at the cursor, chips for the other kind are greyed out,
        # and each format shows an example name; the Technical tag box is gone.
        page.goto(f"{url}/rename.html")
        page.wait_for_function("document.querySelector('#movie-example').textContent.startsWith('Example: ')", timeout=10000)
        assert page.locator("#opt-technical").count() == 0
        page.focus("#movie-format")
        page.evaluate("() => { const i = document.querySelector('#movie-format'); i.setSelectionRange(i.value.length, i.value.length); }")
        assert page.locator(".field-chip:text-is('{show}')").is_disabled()
        assert page.locator(".field-chip:text-is('{title}')").is_enabled()
        assert page.evaluate("getComputedStyle(document.querySelector('.field-chip:disabled')).opacity") == "0.4"
        page.click(".field-chip:text-is('{audioChannels}')")
        assert page.input_value("#movie-format").endswith("{audioChannels}")
        assert page.locator("#movie-example").inner_text().endswith("5.1.mkv"), page.locator("#movie-example").inner_text()
        page.fill("#tv-format", "{show} {nope}")
        assert "Not a TV field: {nope}" in page.locator("#tv-example").inner_text()
        # Added: the same five choices on every scan page, Everything first; Rename keeps the choice.
        added_options = ["Everything", "Last 7 days", "Last 30 days", "Last 90 days", "Last year"]
        assert page.locator("#rename-added option").all_inner_texts() == added_options
        page.select_option("#rename-added", "30")
        page.reload()
        page.wait_for_function("document.querySelector('#movie-example').textContent.startsWith('Example: ')", timeout=10000)
        assert page.input_value("#rename-added") == "30"
        page.select_option("#rename-added", "")
        for name, select in (("encode", "#added"), ("tree-size", "#ts-added"),
                             ("audio-languages", "select[name=added]"), ("deduplication", "#added")):
            page.goto(f"{url}/{name}.html")
            page.wait_for_selector(select, state="attached", timeout=10000)
            assert page.locator(f"{select} option").all_inner_texts() == added_options, name
        # Audio Languages: folders come from the shared picker. Search folders saved by an earlier version
        # are ticked once when they are folders in Settings; once the picker remembers a choice, they are cleared.
        audio_state = home / ".local/state/cockpit-disk-usage/audio-languages"
        audio_state.mkdir(parents=True, exist_ok=True)
        (audio_state / "settings.json").write_text(json.dumps({"folders": [str(media / "Movies")], "keep": "English"}))
        page.goto(f"{url}/audio-languages.html")
        page.wait_for_selector("#audio-folders .mf-item", timeout=10000)
        page.wait_for_function("document.querySelectorAll('#audio-folders .mf-item input:checked').length === 1", timeout=10000)
        assert page.locator("#audio-folders .mf-item:has-text('Movies') input").is_checked()
        assert page.locator("#audio-folders .mf-item").count() == 3 and page.locator("#audio-browse, #audio-config").count() == 0
        page.check("#audio-folders .mf-item:has-text('Downloads') input")
        page.reload()
        page.wait_for_function("document.querySelectorAll('#audio-folders .mf-item input:checked').length === 2", timeout=10000)
        page.wait_for_function("document.querySelector('#audio-scan button[type=submit]').disabled === false", timeout=10000)
        for _ in range(50):
            if json.loads((audio_state / "settings.json").read_text())["folders"] == []:
                break
            page.wait_for_timeout(200)
        assert json.loads((audio_state / "settings.json").read_text())["folders"] == [], "saved folders not cleared"
        page.click("#audio-scan button[type=submit]")
        page.wait_for_selector("#audio-status >> text=Scanned", timeout=20000)
        # Keep logs and Clear logs: the shared control, answered by the real entry point.
        page.goto(f"{url}/logs.html")
        page.wait_for_selector(".ck-logs >> text=records kept", timeout=10000)
        assert page.locator(".ck-logs select option").count() == 6 and page.input_value(".ck-logs select") == "90"
        # Export and import: the shared control on Settings.
        page.goto(f"{url}/settings.html")
        page.wait_for_selector("#settings-transfer button:text-is('Export settings')", timeout=10000)
        assert page.locator("#settings-transfer button:text-is('Import settings')").count() == 1
        # The old address sends links on to the same page, keeping what follows the #.
        old = url.replace("/cockpit-media-manager", "/disk-usage")
        page.goto(f"{old}/encode.html#/?folder=%2Fsrv")
        page.wait_for_function("(window.__jumps || []).length > 0", timeout=10000)
        assert page.evaluate("window.__jumps") == ["/cockpit-media-manager/encode#/?folder=%2Fsrv"], page.evaluate("window.__jumps")
        # The title bar shows the version check too, with a one-click update.
        page.goto(f"{url}/index.html")
        page.wait_for_selector(".mm-brand .pu-chip >> text=Update to v9.9.9", timeout=10000)
        # The Overview's version check reads payload/VERSION on GitHub; Update now runs Updates' installer for Media Manager.
        page.goto(f"{url}/index.html")
        page.wait_for_selector(".pu >> text=Update available: v9.9.9 (main branch)", timeout=10000)
        assert page.locator("#version-panel >> text=v" + (repo / "payload/VERSION").read_text().strip()).count() == 1
        page.click(".pu button:text-is('Update now')")
        page.click(".ck-dialog button.ck-ok")  # the kit's styled confirm
        page.wait_for_selector(".pu >> text=Finished: reload Cockpit to load the new version", timeout=10000)
        assert updates == [["/usr/local/sbin/cockpit-plugins-update", "--user", "tester", "--only", "media-manager"]], updates
        page.evaluate("sessionStorage.clear()")
        # Every page uses the same type: body text, panel headings and plain (not bold) fields.
        for key in ("main", "h1", "h2", "input"):
            used = {name: re.sub(r" / [0-9.]+px| normal", "", f[key]) for name, f in fonts.items() if f[key]}
            assert len(set(used.values())) == 1, f"{key} differs between pages: {used}"
        # qBittorrent: long names wrap inside their column instead of running into State.
        page.goto(f"{url}/qbittorrent.html")
        page.wait_for_selector("#queue tbody tr", timeout=10000)
        overlaps = page.evaluate("""() => [...document.querySelectorAll("#queue tbody tr")].map(row => {
            const [name, state] = [row.cells[1], row.cells[2]].map(c => c.getBoundingClientRect());
            const text = document.createRange(); text.selectNodeContents(row.cells[1]);
            return text.getBoundingClientRect().right - state.left;
        })""")
        assert all(o <= 1 for o in overlaps), f"torrent names run into State: {overlaps}"
        if os.environ.get("UI_SHOTS"):
            page.locator("#queue").screenshot(path=f"{os.environ['UI_SHOTS']}/media-qb-queue.png")
        # Its version, against the newest release, with how to update it (it can't update itself).
        page.wait_for_selector("#version-status:text-is('Update available: 5.3.1')", timeout=10000)
        assert page.inner_text("#version-installed") == "5.2.3" and page.inner_text("#version-newest") == "5.3.1"
        assert "queue and settings are kept" in page.inner_text("#version-help")
        shots(page, "qbittorrent-version")
        page.goto(f"{url}/tree-size.html")
        page.wait_for_function("document.querySelector('#ts-scan') && !document.querySelector('#ts-scan').disabled", timeout=10000)
        # The shared picker, choosing one folder: libraries and downloads, the first library by default.
        assert page.input_value("#ts-folders select") == str(media / "Movies")
        assert page.locator("#ts-folders optgroup").evaluate_all("gs => gs.map(g => g.label)") == ["Movies", "TV shows", "Downloads"]
        page.click("#ts-scan")
        page.wait_for_selector("#ts-chart path", timeout=15000)
        assert page.locator("#ts-rows tr.folder").count() == 1, "Movies holds one film folder"
        page.locator("#ts-rows tr.folder", has_text="Arrival (2016)").click()
        page.wait_for_selector("#ts-crumbs button[aria-current]:has-text('Arrival (2016)')", timeout=10000)
        assert page.locator("#ts-rows tr", has_text="Arrival (2016) copy.mkv").count() == 1
        page.locator("#ts-dupes-here").click()
        arrival = str(media / "Movies/Arrival (2016)")
        jumps = page.evaluate("window.__jumps || []")
        assert jumps == [f"/cockpit-media-manager/deduplication#/?folder={quote(arrival, safe="()!*'")}"], jumps
        page.locator("#ts-chart circle.centre").click()  # back up
        page.wait_for_selector("#ts-crumbs button[aria-current][title$='/Movies']", timeout=10000)
        page.locator("#ts-rows tr.folder button[aria-label^='Re-encode']").first.click()
        assert page.evaluate("window.__jumps").pop() == f"/cockpit-media-manager/encode#/?folder={quote(arrival, safe="()!*'")}"
        assert page.locator("#ts-crumbs button[aria-current][title$='/Movies']").count() == 1, "the button doesn't open the folder"
        # The pages open with that folder: Deduplication scans it, Encode scans it once without saving.
        page.goto(f"{url}/deduplication.html#/?folder={quote(arrival, safe="()!*'")}")
        page.wait_for_selector("text=Arrival (2016) copy.mkv", timeout=15000)
        # Limited to that folder for this visit: its library is ticked and the folder is the limit.
        assert page.locator("#dedup-folders .mf-item:has(input:checked) .mf-path").all_inner_texts() == [str(media / "Movies")]
        assert page.input_value("#dedup-folders .mf-scope-input") == arrival
        page.goto(f"{url}/encode.html#/?folder={quote(arrival, safe="()!*'")}")
        page.wait_for_selector("#scan-note:not([hidden])", timeout=10000)
        # Encode: the folder holding it is ticked and the scan is limited to it, for this visit only.
        movies_box = f".mf-item:has(.mf-path:text-is('{media / 'Movies'}')) input"
        downloads_box = f".mf-item:has(.mf-path:text-is('{media / 'downloads'}')) input"
        assert page.input_value(".mf-scope-input") == arrival
        assert page.is_checked(movies_box)
        page.wait_for_selector(f"#space li strong:text-is('{arrival}')", timeout=15000)
        assert page.locator("#files tr").count() == 2, page.locator("#files tr").count()
        assert page.evaluate("localStorage.getItem('media-manager.folders.encode')") is None, "the visit is not saved"
        # Encode without a link: libraries are ticked, downloads offered unticked; the Downloads view ticks and scans them.
        page.goto(f"{url}/encode.html")
        page.wait_for_function("!document.querySelector('#scan').disabled", timeout=10000)
        assert page.input_value(".mf-scope-input") == "" and page.is_checked(movies_box)
        assert not page.is_checked(downloads_box)
        page.click("[data-view=downloads]")
        page.wait_for_selector(f"#space li strong:text-is('{media / 'downloads'}')", timeout=15000)
        assert page.locator("#space li").count() == 1 and page.is_checked(downloads_box)
        page.click("[data-view=all]")
        page.wait_for_function("!document.querySelector('#scan').disabled", timeout=15000)
        page.click(".mf-none")
        page.click("#scan")
        page.wait_for_selector("#status:text-is('Tick at least one folder to scan.')", timeout=5000)
        # A folder list saved by an earlier version: its configured folders are ticked, others ignored.
        older = browser.new_page(viewport={"width": 1280, "height": 900})
        older.on("pageerror", lambda e: errors.append(f"{older.url}: {e}"))
        saved = {"paths": [str(media / "TV Shows") + "/", "/nowhere"], "limit": 5, "ranking": "size",
                 "filters": {}, "view": "all", "presets": []}
        older.add_init_script(f"""(saved => Object.defineProperty(window, "cockpit", {{ configurable: true, set(value) {{
            const file = value.file;  // the test stub's cockpit.file, reading that saved file instead of nothing
            value.file = (path, ...rest) => path.endsWith("cockpit-disk-usage-settings.json")
                ? Object.assign(file(path, ...rest), {{ read: () => Promise.resolve(saved) }}) : file(path, ...rest);
            Object.defineProperty(window, "cockpit", {{ value, writable: true, configurable: true }});
        }} }}))({json.dumps(saved)});""")
        older.goto(f"{url}/encode.html")
        older.evaluate("localStorage.removeItem('media-manager.folders.encode')")  # no choice of its own yet
        older.reload()
        older.wait_for_function("!document.querySelector('#scan').disabled", timeout=10000)
        assert older.input_value("#limit") == "5"
        assert older.is_checked(f".mf-item:has(.mf-path:text-is('{media / 'TV Shows'}')) input")
        assert not older.is_checked(movies_box) and not older.is_checked(downloads_box)
        older.close()
        # Prowlarr's own update: asked first, followed over the restart, recorded; no button for a Docker image.
        empty = {"data": []}
        installed = {"version": "2.0.5.5160", "method": "self", "script": False, "container": False, "note": "", "available": "2.1.0.5200", "major": False}
        prowlarr.update({"settings": {"server": "https://prowlarr.example.test"}, "update-status": lambda: dict(installed),
                         "overview": lambda: {"system": {"data": {"version": installed["version"]}}, "health": empty,
                                              "indexers": {"data": [{"id": 1, "name": "ExampleTorrents", "enable": True, "protocol": "torrent"}]},
                                              "indexerStatus": empty,
                                              "apps": {"data": [{"name": "Example TV shows", "implementationName": "Sonarr", "enable": True, "syncLevel": "fullSync"}]},
                                              "activity": {"data": [
                                                  {"date": "2026-12-22T10:25:33Z", "indexerId": 1, "eventType": "indexerQuery", "detail": "an example show S2", "successful": True},
                                                  {"date": "2026-12-22T08:04:57Z", "indexerId": 1, "eventType": "releaseGrabbed", "successful": False,
                                                   "detail": "An.Example.Show.S01.COMPLETE.720p.WEBRip.x264.With.A.Very.Long.Release.Name-GROUP"}]}},
                         "update": {"id": 77, "from": "2.0.5.5160", "to": "2.1.0.5200"}})
        steps = [{"version": "2.0.5.5160", "status": "started", "failed": ""}, {"version": None, "waiting": "refused"}]

        def progress():
            if steps:
                return steps.pop(0)
            installed.update(version="2.1.0.5200", available=None)
            return {"version": "2.1.0.5200", "status": "", "failed": ""}
        prowlarr["update-progress"] = progress
        page.goto(f"{url}/prowlarr.html")
        # Recent activity: short columns keep to one line at any width, and the release name takes what is left.
        page.wait_for_selector("#activity td:has-text('ExampleTorrents')", timeout=10000)
        one_line = """() => [...document.querySelectorAll('#activity th, #activity td:not(:nth-child(4)), #indexers th, #apps td')].every(cell => {
            const range = document.createRange(); range.selectNodeContents(cell);
            return new Set([...range.getClientRects()].map(box => Math.round(box.top))).size <= 1; })"""
        for width in (1700, 1280, 900, 600):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate(one_line), f"a short column wrapped at {width} pixels wide"
        page.set_viewport_size({"width": 1280, "height": 900})
        page.wait_for_selector("#version-status:text-is('Update available: 2.1.0.5200')", timeout=10000)
        page.evaluate("window.prowlarrTestPoll = 50")
        assert page.is_visible("#update-shortcut:text-is('Update to 2.1.0.5200')")
        page.wait_for_selector("#version-update:enabled")
        shots(page, "prowlarr-update")
        page.evaluate("window.prowlarrTestPoll = 50")
        page.wait_for_selector("#version-update:enabled")
        page.click("#version-update")
        page.wait_for_selector(".ck-dialog >> text=then restart")
        page.click(".ck-dialog .ck-cancel")
        assert not any(a["action"] == "update" for a in asked), "nothing is asked of Prowlarr until it's confirmed"
        page.click("#version-update")
        page.click(".ck-dialog .ck-ok")
        page.wait_for_selector("#version-status:text-is('Up to date')", timeout=10000)
        assert [a for a in asked if a["action"] == "update"] == [{"action": "update", "version": "2.1.0.5200"}]
        assert page.inner_text("#version-installed") == "2.1.0.5200" and not page.is_visible("#version-update") and not page.is_visible("#update-shortcut")
        assert any("updated Prowlarr" in f.read_text() for f in (base / "logs").glob("*.json")), "the update is in the change records"
        installed.update(version="2.0.5.5160", available="2.1.0.5200")
        prowlarr["update-progress"] = {"version": "2.0.5.5160", "status": "failed", "failed": "Startup folder not writable by user 'prowlarr'"}
        page.click("#version-check")
        page.click("#version-update")
        page.click(".ck-dialog .ck-ok")
        page.wait_for_selector("#version-status.bad:has-text('Startup folder not writable')", timeout=10000)
        assert page.is_visible("#version-update"), "it can be tried again"
        installed.update(method="docker", container=True)
        page.click("#version-check")
        page.wait_for_selector("#version-help:has-text('docker compose pull prowlarr')", timeout=10000)
        assert not page.is_visible("#version-update") and not page.is_visible("#update-shortcut")
        assert page.inner_text("#version-method") == "Docker image"
        shots(page, "prowlarr-docker")
        prowlarr.clear()
        # File Health: check now, the problems found (the sample library's files aren't real videos), ignore, and saving.
        # A real video whose picture is green all through, here only while File Health is looked at.
        emerald = media / "Movies/Emerald (2019)/Emerald (2019).mkv"
        emerald.parent.mkdir()
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=c=0x00FF00:size=160x90:rate=10", "-t", "6", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-preset", "ultrafast", str(emerald)], check=True)
        # And one in a format many players show as green, which re-encoding can fix.
        tenbit = media / "Movies/Tenbit (2018)/Tenbit (2018).mkv"
        tenbit.parent.mkdir()
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10", "-t", "6", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p10le", "-preset", "ultrafast", str(tenbit)], check=True)
        # Two more damaged files in a folder of their own, to delete together, and a film folder with only artwork left.
        broken = media / "Movies/Broken (2010)"
        broken.mkdir()
        for name in ("Broken (2010) part 1.mkv", "Broken (2010) part 2.mkv"):
            (broken / name).write_bytes(b"not a video " * 400)
        (broken / "poster.jpg").write_bytes(b"p" * 2048)
        leftover = media / "Movies/Leftover (2001)"
        leftover.mkdir()
        (leftover / "poster.jpg").write_bytes(b"p" * 2048)
        page.goto(f"{url}/health.html")
        page.wait_for_selector("#health-note:has-text('background check is off')", timeout=10000)
        assert not page.is_checked("#health-on") and page.input_value("#health-depth") == "quick"
        page.click("#health-now")
        page.wait_for_selector("#health-rows tr:has-text('Arrival (2016).mkv') .mm-badge.bad", timeout=60000)
        assert started and started[0].startswith("cockpit-media-health@") and started[0].endswith(".service"), started
        assert page.locator("#health-rows tr").count() == 7, page.inner_text("#health-rows")
        green = page.locator("#health-rows tr:has-text('Emerald (2019).mkv')")
        assert green.locator(".mm-badge.green").inner_text() == "Shows green" and "picture itself is green" in green.inner_text()
        assert "2 will show green" in page.inner_text("#health-tiles") and page.is_checked("#health-green")
        shots(page, "health-problems")
        # Fix is offered only where re-encoding can help, asks first, and puts the file on the Encode queue.
        assert green.locator("button:text-is('Fix…')").count() == 0 and page.locator("#health-rows button:text-is('Fix…')").count() == 1
        fixable = page.locator("#health-rows tr:has-text('Tenbit (2018).mkv')")
        fixable.locator("button:text-is('Fix…')").click()
        page.wait_for_selector("#health-confirm[open] >> text=Fix by re-encoding?", timeout=5000)
        assert str(tenbit) in page.inner_text("#health-confirm-path") and "original is kept" in page.inner_text("#health-confirm-note")
        page.click("#health-confirm-go")
        page.wait_for_selector("#health-status.ok:has-text('Added to the Encode queue')", timeout=15000)
        # The fix's progress shows on its row: waiting, then how far the re-encode is, then how it ended.
        assert fixable.locator("progress").count() == 1 and fixable.locator("button:text-is('Fix…')").count() == 0
        assert "Waiting on the Encode queue to be fixed" in fixable.inner_text() and fixable.locator("progress").get_attribute("value") is None
        queue_db = home / ".local/state/cockpit-disk-usage/queue.sqlite3"
        with sqlite3.connect(queue_db) as jobs:
            assert jobs.execute("SELECT path, replace_source FROM jobs JOIN repairs ON job_id = id").fetchall() == [(str(tenbit), 1)]
            jobs.execute("UPDATE jobs SET status = 'running', percent = 40, message = 'Re-encoding'")
        page.reload()
        page.wait_for_selector("#health-rows tr:has-text('Tenbit (2018).mkv') >> text=Being fixed: Re-encoding, 40%", timeout=10000)
        assert fixable.locator("progress").get_attribute("value") == "40"
        shots(page, "health-fixing")
        with sqlite3.connect(queue_db) as jobs:
            jobs.execute("UPDATE jobs SET status = 'failed', message = 'The new copy still has errors; the original was kept.'")
        page.reload()
        page.wait_for_selector("#health-rows tr:has-text('Tenbit (2018).mkv') >> text=The fix did not work: The new copy still has errors", timeout=10000)
        assert fixable.locator("progress").count() == 0 and fixable.locator("button:text-is('Fix…')").count() == 1, "it can be tried again"
        with sqlite3.connect(queue_db) as jobs:
            jobs.execute("UPDATE jobs SET status = 'cancelled'")  # no worker runs here, and the Encode page's tests want an empty queue
        # Delete asks first; Cancel leaves the file, and Delete removes it and its row.
        green.locator("button:text-is('Delete…')").click()
        page.wait_for_selector("#health-confirm[open] >> text=Permanently delete file?", timeout=5000)
        page.click("#health-confirm button[value='cancel']")
        page.wait_for_timeout(300)
        assert emerald.exists() and page.locator("#health-rows tr").count() == 7
        green.locator("button:text-is('Delete…')").click()
        assert page.is_checked("#health-confirm-tidy") and page.is_visible("#health-confirm-tidy")
        page.click("#health-confirm-go")
        page.wait_for_selector(f"#health-status.ok:has-text('Deleted {emerald}. Removed 1 folder.')", timeout=15000)
        assert not emerald.parent.exists() and page.locator("#health-rows tr").count() == 6, "its folder had nothing else to play, so it went too"
        # Delete damaged files: every file listed as Damaged, and only those. Ignored ones are left out.
        for name in ("Arrival (2016) copy.mkv", "Arrival (2016).mkv", "Severance"):
            before = page.locator("#health-rows tr").count()
            page.locator(f"#health-rows tr:has-text('{name}') button:text-is('Ignore')").first.click()
            page.wait_for_function(f"document.querySelectorAll('#health-rows tr').length === {before - 1}")
        page.click("#health-delete-damaged")
        page.wait_for_selector("#health-confirm[open] >> text=Permanently delete 2 damaged files?", timeout=5000)
        listed = page.locator("#health-confirm-list li").all_inner_texts()
        assert listed == [str(broken / "Broken (2010) part 1.mkv"), str(broken / "Broken (2010) part 2.mkv")], listed
        page.click("#health-confirm-go")
        page.wait_for_selector("#health-status.ok:has-text('Deleted 2 files. Removed 1 folder.')", timeout=20000)
        assert not broken.exists() and tenbit.exists() and page.locator("#health-rows tr").count() == 1 and page.is_hidden("#health-delete-damaged")
        assert (media / "Movies/Arrival (2016)/Arrival (2016).mkv").exists(), "ignored files are not deleted"
        # Clean up empty folders: the film folder with only artwork left is found, shown and removed.
        page.click("#health-tidy")
        page.wait_for_selector("#health-confirm[open] >> text=Remove 1 folder?", timeout=10000)
        assert page.locator("#health-confirm-list li").all_inner_texts() == [f"{leftover} (1 file)"] and page.is_hidden("#health-confirm-tidy")
        page.click("#health-confirm-go")
        page.wait_for_selector("#health-status.ok:has-text('Removed 1 folder.')", timeout=15000)
        assert not leftover.exists() and tenbit.parent.exists()
        page.click("#health-tidy")
        page.wait_for_selector("#health-status.ok:has-text('No folders to clean up')", timeout=10000)
        page.click("#health-ignored")
        page.wait_for_function("document.querySelectorAll('#health-rows tr').length === 4")
        page.check("#health-on")
        page.select_option("#health-depth", "full")
        # Its schedule: the times only count once chosen, too short a time is refused, and what is saved comes back.
        assert page.is_disabled("#health-start") and page.locator("#health-days input:checked").count() == 7
        assert "server's time is" in page.inner_text("#health-clock")
        page.select_option("#health-when", "hours")
        assert page.is_enabled("#health-start")
        page.fill("#health-start", "02:00")
        page.fill("#health-end", "02:30")
        page.click("#health-save")
        page.wait_for_selector("#health-saved.error:has-text('at least an hour')", timeout=5000)
        page.fill("#health-start", "23:30")
        page.fill("#health-end", "05:00")
        for day in ("5", "6"):
            page.uncheck(f"#health-days input[value='{day}']")
        page.select_option("#health-minutes", "30")
        page.click("#health-save")
        page.wait_for_selector("#health-saved.ok:has-text('from 23:30 to 05:00, starting on Monday to Friday')", timeout=5000)
        page.reload()
        page.wait_for_function("document.querySelector('#health-on').checked && document.querySelector('#health-depth').value === 'full'", timeout=5000)
        assert page.input_value("#health-when") == "hours" and page.input_value("#health-start") == "23:30" and page.input_value("#health-end") == "05:00"
        assert page.input_value("#health-minutes") == "30" and page.locator("#health-days input:checked").count() == 5
        assert not page.is_checked("#health-days input[value='5']") and page.is_enabled("#health-end")
        shots(page, "health-schedule", "#health-form")
        tenbit.unlink()
        tenbit.parent.rmdir()
        # Quiet hours on Encode: saved, read back, and refused when the times make no sense.
        page.goto(f"{url}/encode.html")
        page.wait_for_function("document.querySelector('#quiet-start').value === '23:00'", timeout=10000)
        assert page.is_disabled("#quiet-start") and page.is_disabled("#quiet-emby") and page.is_visible("#quiet-no-emby")
        page.check("#quiet-hours")
        page.fill("#quiet-start", "22:15")
        page.fill("#quiet-end", "22:15")
        page.click("#quiet-save")
        page.wait_for_selector("#quiet-status.error:has-text('must differ')", timeout=5000)
        page.fill("#quiet-end", "06:45")
        page.click("#quiet-save")
        page.wait_for_selector("#quiet-status.ok", timeout=5000)
        shots(page, "encode-quiet", "#quiet-heading")
        page.reload()
        page.wait_for_function("document.querySelector('#quiet-start').value === '22:15' && document.querySelector('#quiet-hours').checked", timeout=5000)
        page.uncheck("#quiet-hours")
        page.click("#quiet-save")
        page.wait_for_selector("#quiet-status.ok", timeout=5000)
        # Alerts in Settings: the choices, the limits, and a plain word when notifications are off.
        page.goto(f"{url}/settings.html")
        page.wait_for_selector("#alerts-off:has-text('Notifications are off')", timeout=10000)
        page.wait_for_function("document.querySelector('[data-alert=freeGB]').value === '50'", timeout=5000)
        page.fill("[data-alert=freeGB]", "120")
        page.uncheck("[data-alert=episodes]")
        page.click("#alerts-save")
        page.wait_for_selector("#alerts-status.ok", timeout=5000)
        shots(page, "settings-alerts")
        page.reload()
        page.wait_for_function("document.querySelector('[data-alert=freeGB]').value === '120' && !document.querySelector('[data-alert=episodes]').checked", timeout=5000)
        # Settings: the three connection cards line up, whatever their help text's length.
        page.goto(f"{url}/settings.html")
        page.wait_for_selector("#prowlarr-form button[data-action=test]", timeout=10000)
        page.wait_for_load_state("networkidle")  # each card fills in its saved connection when it loads
        for width in (1280, 1700):
            page.set_viewport_size({"width": width, "height": 900})
            for _ in range(50):  # until the cards have settled (slower machines draw them one at a time)
                tops = page.locator(".mm-connections button[data-action=test]").evaluate_all(
                    "buttons => buttons.map(b => Math.round(b.getBoundingClientRect().top))")
                if len(set(tops)) == 1:
                    break
                page.wait_for_timeout(100)
            assert len(tops) == 3 and len(set(tops)) == 1, f"Test buttons at {tops} for width {width}"
        page.set_viewport_size({"width": 1280, "height": 900})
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
        page.select_option("#ts-added", "7")
        page.wait_for_function("!document.querySelector('#ts-added').disabled", timeout=15000)
        page.reload()
        page.wait_for_function("!document.querySelector('#ts-scan').disabled", timeout=10000)
        assert page.input_value("#ts-added") == "7"
        page.select_option("#ts-added", label="Everything")
        # TV Shows: a watched show is listed; without saved connections the page says so and
        # Episodes reports it instead of failing.
        tv_state = home / ".local/state/cockpit-media-tvshows"
        tv_state.mkdir(parents=True, exist_ok=True)
        (tv_state / "watchlist.json").write_text(json.dumps(
            [{"id": "abc123", "name": "Severance", "year": 2022, "qualities": ["1080", "720"], "missing": 3, "checked": 1765600000}]))
        page.goto(f"{url}/tvshows.html")
        page.wait_for_selector("#tv-shows tr:has-text('Severance')", timeout=10000)
        assert "Emby and Prowlarr connections" in page.text_content("#tv-banner")
        assert page.locator("#tv-shows input[type=checkbox]:checked").count() == 2
        assert page.locator("#tv-fetch-all").is_disabled(), "nothing can be fetched without the connections"
        page.locator("#tv-shows button", has_text="Episodes").click()
        page.wait_for_selector("#tv-episodes-status:has-text('Save the Emby connection')", timeout=10000)
        # With an Emby connection (a stand-in): every season in one table whose columns line up,
        # showing only the missing episodes until All episodes is chosen.
        class FakeEmby(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            libraries = [{"Name": "TV Shows", "CollectionType": "tvshows", "ItemId": "lib1",
                          "LibraryOptions": {"ImportMissingEpisodes": False, "EnableRealtimeMonitor": True}}]

            def reply(self, body, status=200):
                self.send_response(status if self.headers.get("X-Emby-Token") == "k" * 32 else 401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.path.endswith("/LibraryOptions"):
                    self.libraries[0]["LibraryOptions"] = json.loads(body)["LibraryOptions"]
                self.reply(b"", 204)

            def do_GET(self):
                if self.path.startswith("/emby/Library/VirtualFolders"):
                    return self.reply(json.dumps(self.libraries).encode())
                if self.path.startswith("/emby/Items?"):
                    series = [{"Id": "abc123", "Name": "Severance", "ProductionYear": 2022, "ProviderIds": {}},
                              {"Id": "def456", "Name": "Unknown Show", "ProductionYear": 2019, "ProviderIds": {}}]
                    ids = parse_qs(urlsplit(self.path).query).get("Ids")
                    return self.reply(json.dumps({"Items": [s for s in series if not ids or s["Id"] in ids]}).encode())
                if self.path.startswith("/emby/Shows/def456/"):
                    return self.reply(json.dumps({"Items": [{"ParentIndexNumber": 1, "IndexNumber": 1, "LocationType": "FileSystem"}]}).encode())
                items = [{"ParentIndexNumber": season, "IndexNumber": n, "Name": f"Episode {n} of season {season}" * (2 if n == 2 else 1),
                          "PremiereDate": "2022-02-18T00:00:00Z", "LocationType": "Virtual" if (season, n) in {(1, 2), (2, 1), (2, 3)} else "FileSystem"}
                         for season, count in ((1, 4), (2, 3), (3, 2)) for n in range(1, count + 1)]
                # Only the files: TVmaze's guide shows what's missing.
                self.reply(json.dumps({"Items": [i for i in items if i["LocationType"] != "Virtual"]}).encode())
        emby = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeEmby)
        threading.Thread(target=emby.serve_forever, daemon=True).start()
        rename_state = home / ".local/state/cockpit-media-rename"
        rename_state.mkdir(parents=True, exist_ok=True)
        (rename_state / "formats.json").write_text(json.dumps({"embyUrl": f"http://127.0.0.1:{emby.server_port}", "embyKey": "k" * 32}))
        page.evaluate("localStorage.removeItem('media-manager.tvshows.filter')")
        page.goto(f"{url}/tvshows.html")
        page.wait_for_selector("#tv-shows tr:has-text('Severance')", timeout=10000)
        # Emby's TV library doesn't show missing episodes yet: one click turns it on.
        page.wait_for_selector("#tv-libraries tr:has-text('Missing episodes not shown')", timeout=10000)
        page.locator("#tv-libraries button", has_text="Turn on in Emby").click()
        page.wait_for_selector("#tv-libraries tr:has-text('Missing episodes shown')", timeout=10000)
        assert "Turned on for TV Shows" in page.text_content("#tv-emby-status")
        assert FakeEmby.libraries[0]["LibraryOptions"] == {"ImportMissingEpisodes": True, "EnableRealtimeMonitor": True}
        page.locator("#tv-shows button", has_text="Episodes").click()
        page.wait_for_selector(".tv-episodes-table", timeout=10000)
        assert page.locator(".tv-episodes-table").count() == 1, "one table for every season"
        codes = page.locator(".tv-episodes-table tbody tr:not(.tv-season-head) td:first-child").all_inner_texts()
        assert codes == ["S01E02", "S02E01", "S02E03"], codes
        assert page.locator(".tv-season-head").count() == 2, "a season with nothing missing is left out"
        status_x = {round(box["x"]) for box in page.locator(".tv-episodes-table tbody tr:not(.tv-season-head) td:nth-child(4)").evaluate_all(
            "cells => cells.map(c => c.getBoundingClientRect().toJSON())")}
        assert len(status_x) == 1, f"the status column lines up across seasons: {status_x}"
        page.select_option("#tv-filter", "all")
        rows = page.locator(".tv-episodes-table tbody tr:not(.tv-season-head)")
        assert rows.count() == 9 and page.locator(".tv-season-head").count() == 3
        assert page.locator(".tv-episodes-table .mm-badge:has-text('Have')").count() == 6
        page.screenshot(path="/tmp/tvshows-all.png", full_page=True)
        page.select_option("#tv-filter", "missing")
        assert rows.count() == 3
        assert "Episode list from TVmaze (Running)" in page.text_content("#tv-source")
        # Library check: every Emby show against the guide; only shows with missing episodes by default.
        page.click("#tv-library-check")
        try:
            page.wait_for_selector("#tv-library-status:has-text('Checked 2 shows; 1 is missing episodes.')", timeout=20000)
        except Exception:
            raise AssertionError(page.text_content("#tv-library-status"))
        assert page.locator("#tv-library tr").count() == 1
        library_row = page.locator("#tv-library tr", has_text="Severance")
        assert "3 missing" in library_row.inner_text() and "Watched" in library_row.inner_text()
        page.check("#tv-library-all")
        unknown = page.locator("#tv-library tr", has_text="Unknown Show")
        assert "None" in unknown.inner_text() and "Emby" in unknown.inner_text()
        unknown.locator("button", has_text="Episodes").click()
        page.wait_for_selector("#tv-not-watched:visible", timeout=10000)
        page.set_viewport_size({"width": 1500, "height": 2400})
        page.locator("main").screenshot(path="/tmp/tvshows-library.png")
        page.set_viewport_size({"width": 1280, "height": 900})
        assert page.locator("#tv-show-fetch").is_hidden(), "an unwatched show can't be fetched"
        unknown.locator("button", has_text="Watch").click()
        page.wait_for_selector("#tv-shows tr:has-text('Unknown Show')", timeout=10000)
        assert "Watched" in unknown.inner_text()
        page.locator("#tv-shows tr", has_text="Unknown Show").locator("button", has_text="Remove").click()
        page.click(".ck-dialog button.ck-ok")
        page.wait_for_selector("#tv-shows tr:has-text('Unknown Show')", state="detached", timeout=10000)
        page.uncheck("#tv-library-all")
        page.reload()
        page.wait_for_selector("#tv-shows tr:has-text('Severance')", timeout=10000)
        assert page.input_value("#tv-filter") == "missing", "the choice is remembered"
        page.locator("#tv-shows button", has_text="Episodes").click()
        page.wait_for_selector(".tv-episodes-table", timeout=10000)
        page.locator("#tv-episodes").screenshot(path="/tmp/tvshows.png")
        # Settings: following Emby's libraries. The TV library becomes Emby's (it is at the same
        # folder), a mixed library needs a type, music isn't offered; custom folders stay.
        (media / "Home Videos").mkdir()
        (media / "Home Videos/clip.mkv").write_bytes(b"h")
        FakeEmby.libraries[0]["Locations"] = [str(media / "TV Shows")]
        FakeEmby.libraries += [{"Name": "Home", "ItemId": "home1", "Locations": [str(media / "Home Videos")]},
                               {"Name": "Music", "CollectionType": "music", "ItemId": "mus1", "Locations": ["/music"]}]
        page.goto(f"{url}/settings.html")
        page.wait_for_selector("#library-rows tr:has-text('Movies')", timeout=10000)
        page.check("#emby-follow")
        page.wait_for_selector("#library-rows tr:has-text('TV Shows') .mm-badge:text-is('Emby')", timeout=10000)
        assert page.locator("#library-rows tr", has_text="Movies").locator("input").count() == 1, "custom folders stay editable"
        page.wait_for_selector("#emby-unused-rows tr:has-text('Home')", timeout=10000)
        assert "Not a movie or TV library" in page.inner_text("#emby-unused-rows tr:has-text('Music')")
        page.select_option("#emby-unused-rows tr:has-text('Home') select", "movies")
        page.wait_for_selector("#library-rows tr:has-text('Home') .mm-badge:text-is('Emby')", timeout=10000)
        page.click("#save-library")
        page.wait_for_selector("#library-status:has-text('Saved')", timeout=10000)
        saved = json.loads(config.read_text())
        assert saved["embyLibraries"] == {"follow": True, "types": {"home1": "movies"}}, saved["embyLibraries"]
        assert {(item["name"], item.get("source")) for item in saved["libraries"]} == {
            ("Movies", None), ("TV Shows", "emby"), ("Home", "emby")}, saved["libraries"]
        if os.environ.get("UI_SHOTS"):
            page.locator("#libraries-panel").screenshot(path=f"{os.environ['UI_SHOTS']}/media-settings-emby.png")
        # A page's picker shows the same folders, Emby's marked, and keeps them in step with Emby.
        FakeEmby.libraries[1:2] = []  # Home is gone from Emby; Kids now uses its folder
        FakeEmby.libraries.append({"Name": "Kids", "CollectionType": "movies", "ItemId": "kids1",
                                   "Locations": [str(media / "Home Videos")]})
        page.evaluate("sessionStorage.removeItem('media-manager.emby-sync')")
        page.goto(f"{url}/deduplication.html")
        page.wait_for_selector(".mf-picker .mf-name:text-is('Kids')", timeout=15000)
        assert page.locator(".mf-picker .mf-item", has_text="Kids").locator(".mm-badge:text-is('Emby')").count() == 1
        assert "updated from Emby" in page.inner_text(".mf-foot")
        assert {item["name"] for item in json.loads(config.read_text())["libraries"]} == {"Movies", "TV Shows", "Kids"}
        # Back to custom folders only, for the rest of the test.
        config.write_text(json.dumps({**json.loads(config.read_text()), "embyLibraries": {"follow": False, "types": {}},
                                      "libraries": [{"name": "Movies", "type": "movies", "path": str(media / "Movies")},
                                                    {"name": "TV Shows", "type": "tvshows", "path": str(media / "TV Shows")}]}))
        emby.shutdown()
        (rename_state / "formats.json").unlink()
        page.goto(f"{url}/deduplication.html")
        page.wait_for_load_state("networkidle")
        # The shared picker: libraries ticked, downloads offered unticked, and no folder limit without Tree Size.
        page.wait_for_selector("#dedup-folders .mf-item", timeout=10000)
        assert page.locator("#dedup-folders .mf-item:has(input:checked) .mf-path").all_inner_texts() == [
            str(media / "Movies"), str(media / "TV Shows")]
        assert page.locator("#dedup-folders .mf-item:has-text('Downloads') input").is_checked() is False
        assert page.locator("#dedup-folders .mf-scope-input").count() == 0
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
        # Saving library settings writes a change record through the entry point; Logs shows it with its details.
        page.goto(f"{url}/settings.html")
        page.wait_for_load_state("networkidle")
        page.wait_for_function("document.querySelector('#library-status') && document.querySelector('#save-library') && !document.querySelector('#save-library').disabled", timeout=10000)
        page.wait_for_timeout(500)
        page.click("#save-library")
        for _ in range(100):
            if list((base / "logs").glob("*.json")):
                break
            page.wait_for_timeout(100)
        assert list((base / "logs").glob("*.json")), "saving library settings writes a change record"
        page.goto(f"{url}/logs.html")
        page.wait_for_selector("#log-rows >> text=saved library settings", timeout=10000)
        page.click("#log-rows button:has-text('Details')")
        page.wait_for_selector("#log-detail:has-text('By: ')", timeout=10000)  # the harness doesn't pass the user name through
        # Rename: Select all covers every page of the preview, and the whole selection is renamed
        # in batches of 50, top to bottom, with each row's outcome shown.
        for number in range(1, 121):
            film = media / f"Movies/Film {number} ({2000 + number % 20})"
            film.mkdir()
            (film / f"Film.{number}.{2000 + number % 20}.mkv").write_bytes(b"v")
        page.goto(f"{url}/rename.html")
        page.wait_for_function("document.querySelector('#movie-example').textContent.startsWith('Example: ')", timeout=10000)
        page.fill("#movie-format", "{title} ({year})")
        # The shared folder picker: libraries only (Rename never touches downloads), with Limit to a folder.
        page.wait_for_selector("#rename-folders .mf-item", timeout=10000)
        assert page.locator("#rename-folders .mf-group[aria-label='Downloads']").count() == 0
        assert page.locator("#rename-folders .mf-scope-input").count() == 1
        page.uncheck("#rename-folders .mf-group[aria-label='TV shows'] input")
        page.click("#format-scan button[type=submit]")
        page.wait_for_selector("#format-page:has-text('of 120')", timeout=30000)
        page.click("#format-select")
        assert page.text_content("#format-apply") == "Rename selected (50)"
        page.click("#format-next")
        assert page.text_content("#format-apply") == "Rename selected (50)", "the selection is kept across pages"
        assert page.text_content("#format-select-all") == "Select all (120)"
        page.click("#format-select-all")
        assert page.text_content("#format-apply") == "Rename selected (120)"
        page.click("#format-apply")
        page.click(".ck-dialog button.ck-ok")
        page.wait_for_selector("#format-scan-status:has-text('120 renamed')", timeout=60000)
        assert page.is_hidden("#format-stop") and page.is_disabled("#format-select-all")
        assert sorted(path.name for path in (media / "Movies/Film 7 (2007)").iterdir()) == ["Film 7 (2007).mkv"]
        assert not list((media / "Movies").glob("Film */Film.*.mkv")), "every film was renamed"
        assert page.locator("#format-rows .undo-rename").count() == 50, "the open page shows each outcome"
        page.screenshot(path=f"{os.environ['UI_SHOTS']}/media-rename-applied.png", full_page=False) if os.environ.get("UI_SHOTS") else None
        # Limited access: only the lock screen.
        locked = browser.new_page(viewport={"width": 1280, "height": 900})
        locked.add_init_script("window.limitedAccess = true;")
        locked.goto(f"{url}/index.html")
        locked.wait_for_selector("h1:text-is('Administrative access needed')", timeout=10000)
        assert locked.locator(".mm-sidebar").is_hidden()
        locked.close()
        browser.close()
    server.shutdown()
    problems = errors + failures
    assert not problems, "\n".join(problems)
    print(f"All {len(PAGES)} pages rendered against the real helpers ({', '.join(sorted(set(ran)))}) without errors.")
