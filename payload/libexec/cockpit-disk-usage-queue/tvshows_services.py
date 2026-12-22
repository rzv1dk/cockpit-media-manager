"""TV Shows' three services (Emby, Prowlarr and qBittorrent), through the helpers that own their saved
connections."""

import base64
import importlib.machinery
import json
from pathlib import Path
import re
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request

from tvshows_state import MAX_TORRENT, TV_CATEGORY


HERE = Path(__file__).resolve().parent


def rename_module():
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    return importlib.import_module("rename-formats")


def helper(name):
    return importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(HERE.parent / name)).load_module()


class Services:
    """The saved connections. Each is None when it isn't set up."""

    def __init__(self):
        self.rf = rename_module()
        saved = self.rf.read(self.rf.SETTINGS, {}) or {}
        self.emby = (saved["embyUrl"], saved["embyKey"]) if saved.get("embyUrl") and saved.get("embyKey") else None
        self.pr = helper("prowlarr-cockpit-reader")
        try:
            self.prowlarr = self.pr.load_connection(Path.home() / ".config/cockpit-prowlarr/connection.json")
        except self.pr.ApiError:
            self.prowlarr = None
        self.qb = helper("qbittorrent-cockpit")
        try:
            self.qbit = self.qb.connection(Path.home() / ".config/cockpit-qbittorrent/connection.json")
        except self.qb.UserError:
            self.qbit = None

    def configured(self):
        return {"emby": bool(self.emby), "prowlarr": bool(self.prowlarr), "qbittorrent": bool(self.qbit)}

    def need(self, *names):
        missing = [n for n in names if not self.configured()[n]]
        labels = {"emby": "Emby", "prowlarr": "Prowlarr", "qbittorrent": "qBittorrent"}
        if missing:
            raise ValueError(f"Save the {' and '.join(labels[n] for n in missing)} connection in Settings first.")

    # Emby
    def emby_get(self, endpoint, params):
        self.need("emby")
        return self.rf.emby_get(*self.emby, f"{endpoint}?{urlencode(params)}", 16 * 1024 * 1024,
                                "Emby did not answer. Check the Emby connection in Settings.")

    def emby_post(self, endpoint, payload=None):
        """POST to Emby with the API key (no redirects or proxies). Returns nothing."""
        self.need("emby")
        from urllib.request import ProxyHandler, build_opener
        server, key = self.emby
        base = server.rstrip("/")
        if not base.endswith("/emby"):
            base += "/emby"
        body = json.dumps(payload).encode() if payload is not None else b""
        request = Request(f"{base}/{endpoint}", data=body, method="POST",
                          headers={"X-Emby-Token": key, "Content-Type": "application/json"})
        try:
            with build_opener(ProxyHandler({}), self.rf._NoRedirect()).open(request, timeout=30) as response:
                response.read(64 * 1024)
        except HTTPError as error:
            if error.code in (401, 403):
                raise ValueError("Emby refused the change: the API key needs administrator rights.") from None
            raise ValueError(f"Emby didn't accept the change (HTTP {error.code}). Turn the missing episodes "
                             "option on in Emby's settings for the TV library instead.") from None
        except OSError:
            raise ValueError("Emby did not answer. Check the Emby connection in Settings.") from None

    def tv_libraries(self):
        """Emby's TV libraries and whether each fills in missing episodes."""
        data = self.emby_get("Library/VirtualFolders", {})
        if not isinstance(data, list):
            raise ValueError("Emby returned an unexpected library list.")
        libraries = []
        for item in data[:200]:
            if not isinstance(item, dict) or item.get("CollectionType") != "tvshows":
                continue
            library_id = item.get("ItemId") or item.get("Id")
            options = item.get("LibraryOptions")
            if not isinstance(library_id, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,64}", library_id) or not isinstance(options, dict):
                continue
            libraries.append({"id": library_id, "name": str(item.get("Name") or "TV library")[:80],
                              "missing": options.get("ImportMissingEpisodes") is True, "options": options})
        return libraries

    def enable_missing(self, library_id):
        """Turn on ImportMissingEpisodes for one TV library, keeping all its other options,
        then start a library scan so Emby adds the missing episodes."""
        library = next((lib for lib in self.tv_libraries() if lib["id"] == library_id), None)
        if not library:
            raise ValueError("That TV library is no longer in Emby.")
        if not library["missing"]:
            self.emby_post("Library/VirtualFolders/LibraryOptions",
                           {"Id": library_id, "LibraryOptions": {**library["options"], "ImportMissingEpisodes": True}})
            if not next(lib for lib in self.tv_libraries() if lib["id"] == library_id)["missing"]:
                raise ValueError("Emby kept the option off. Turn it on in Emby's settings for the TV library instead.")
        self.emby_post("Library/Refresh")
        return library["name"]

    def find_series(self, query):
        data = self.emby_get("Items", {"IncludeItemTypes": "Series", "Recursive": "true", "SearchTerm": query,
                                       "Fields": "ProductionYear", "Limit": 20})
        items = data.get("Items") if isinstance(data, dict) else None
        return [{"id": item["Id"], "name": str(item.get("Name") or "")[:200],
                 "year": item.get("ProductionYear") if type(item.get("ProductionYear")) is int else None}
                for item in items or [] if isinstance(item, dict) and isinstance(item.get("Id"), str)
                and re.fullmatch(r"[A-Za-z0-9-]{1,64}", item["Id"])]

    def series(self, series_id):
        data = self.emby_get("Items", {"Ids": series_id, "Recursive": "true",
                                       "Fields": "ProviderIds,ProductionYear,Status"})
        items = data.get("Items") if isinstance(data, dict) else None
        return items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else None

    def all_series(self):
        data = self.emby_get("Items", {"IncludeItemTypes": "Series", "Recursive": "true",
                                       "Fields": "ProductionYear,ProviderIds,Status", "SortBy": "SortName", "Limit": 2000})
        items = data.get("Items") if isinstance(data, dict) else None
        return [item for item in items or [] if isinstance(item, dict) and isinstance(item.get("Id"), str)
                and re.fullmatch(r"[A-Za-z0-9-]{1,64}", item["Id"])]

    def episodes(self, series_id):
        data = self.emby_get(f"Shows/{series_id}/Episodes", {"Fields": "PremiereDate,Path", "EnableImages": "false"})
        items = data.get("Items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ValueError("Emby returned an unexpected episode list.")
        return items

    # Prowlarr
    def search(self, query):
        self.need("prowlarr")
        server, key = self.prowlarr
        data = self.pr.api_request(server, key, "search",
                                   {"query": query, "type": "search", "categories": TV_CATEGORY}, timeout=60)
        if not isinstance(data, list):
            raise ValueError("Prowlarr returned an unexpected search response.")
        return [r for r in data if isinstance(r, dict) and r.get("protocol", "torrent") == "torrent"]

    def fetch_torrent(self, release):
        """A magnet link or .torrent contents for a Prowlarr result: ("magnet", str) or ("torrent", bytes)."""
        magnet = release.get("magnetUrl")
        if isinstance(magnet, str) and magnet.startswith("magnet:?"):
            return "magnet", magnet
        url = release.get("downloadUrl")
        server, _ = self.prowlarr
        # Prowlarr's link carries its API key: fetch it only from the saved server, and only over
        # HTTPS (a link Prowlarr wrote as http:// for the same server and port is fetched as https://).
        parts = urlsplit(url) if isinstance(url, str) and len(url) <= 8192 else None
        if (not parts or parts.scheme not in ("http", "https") or parts.netloc != urlsplit(server).netloc
                or re.search(r"[\x00-\x20\x7f]", url)):
            raise ValueError("Prowlarr gave no download link for this release.")
        url = urlunsplit(("https", *parts[1:]))
        try:
            import ssl
            from urllib.request import HTTPSHandler, ProxyHandler, build_opener
            tls = ssl.create_default_context()
            if self.pr.SERVER_CERT.is_file():
                tls.load_verify_locations(cafile=self.pr.SERVER_CERT)
            opener = build_opener(ProxyHandler({}), self.pr.NoRedirect(), HTTPSHandler(context=tls))
            with opener.open(Request(url), timeout=60) as response:
                body = response.read(MAX_TORRENT + 1)
        except HTTPError as error:
            location = error.headers.get("Location", "") if error.code in (301, 302, 303, 307, 308) else ""
            if location.startswith("magnet:?"):
                return "magnet", location
            raise ValueError(f"Prowlarr could not fetch the release (HTTP {error.code}).") from None
        except OSError:
            raise ValueError("Prowlarr could not fetch the release.") from None
        if len(body) > MAX_TORRENT or not body.startswith(b"d"):
            raise ValueError("The release was not a usable .torrent file.")
        return "torrent", body

    # qBittorrent
    def add(self, kind, value, category):
        self.need("qbittorrent")
        self.qb.URL = self.qbit["server"]
        key = self.qbit["key"]
        if category:
            try:
                self.qb.api(key, "torrents/createCategory", form={"category": category, "savePath": ""})
            except self.qb.UserError:
                pass  # it exists already
        request = {"stopped": False, "category": category}
        if kind == "magnet":
            request["magnet"] = value
        else:
            request["torrent"] = base64.b64encode(value).decode()
        self.qb.add(key, request)

    def torrents(self):
        if not self.qbit:
            return {}
        self.qb.URL = self.qbit["server"]
        try:
            return {row["hash"]: row for row in self.qb.info(self.qbit["key"]) if isinstance(row, dict)}
        except (self.qb.UserError, ValueError):
            return {}
