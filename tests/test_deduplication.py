#!/usr/bin/python3
"""Simulated deduplication tests on temporary files: nothing outside a temporary folder is read or changed."""
import io
import os
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))
import site_config  # noqa: E402
import deduplication as dedup  # noqa: E402

with tempfile.TemporaryDirectory() as folder:
    media = Path(folder).resolve() / "media"
    for sub in ("movies/Arrival (2016)", "movies/Arrival.2016.2160p", "tvshows/Severance/Season 1",
                "downloads/working", "downloads/tvshows", ".cockpit-originals"):
        (media / sub).mkdir(parents=True)
    big = os.urandom(3 * 1024 * 1024)
    (media / "movies/Arrival (2016)/Arrival (2016) - 1080p.mkv").write_bytes(big)
    (media / "movies/Arrival.2016.2160p/Arrival.2016.2160p.mkv").write_bytes(big + b"x")
    (media / "movies/copy.mkv").write_bytes(big)
    os.link(media / "movies/copy.mkv", media / "movies/hardlink.mkv")
    (media / "downloads/Arrival (2016).mkv").write_bytes(big)
    (media / "downloads/working/partial.mkv").write_bytes(big)
    (media / ".cockpit-originals/old.mkv").write_bytes(big)
    edge = bytearray(big); edge[len(edge) // 2] ^= 1
    (media / "movies/same-edges.mkv").write_bytes(bytes(edge))
    (media / "tvshows/Severance/Season 1/Severance - S01E01 - Good News.mkv").write_bytes(b"a" * 2048)
    (media / "tvshows/Severance/Season 1/severance.s01e01.720p.mkv").write_bytes(b"b" * 4096)
    (media / "tvshows/Severance/Season 1/Severance - S01E02.mkv").write_bytes(b"c" * 2048)

    site_config._apply(site_config.parse({
        "libraries": [{"name": "Movies", "type": "movies", "path": str(media / "movies")},
                      {"name": "TV", "type": "tvshows", "path": str(media / "tvshows")}],
        "downloads": [str(media / "downloads")], "excluded": [str(media / "downloads" / "working")]}))
    # qBittorrent is never contacted here (tests/test_dedup_qbittorrent.py covers the lookup).
    lookups = []
    dedup.torrent_files = lambda: lookups.append(1)

    def run(request):
        with redirect_stdout(io.StringIO()):
            return dedup.main(request)

    result = run({"mode": "exact", "minSize": 1})
    paths = [{Path(f["path"]).relative_to(media).as_posix() for f in g["files"]} for g in result["groups"]]
    assert paths == [{"movies/Arrival (2016)/Arrival (2016) - 1080p.mkv", "movies/copy.mkv"}] or \
        paths == [{"movies/Arrival (2016)/Arrival (2016) - 1080p.mkv", "movies/hardlink.mkv"}], paths
    assert result["reclaimable"] == len(big)
    assert sum(f["keep"] for f in result["groups"][0]["files"]) == 1

    result = run({"mode": "exact", "minSize": 1, "roots": [str(media / "movies"), str(media / "downloads")]})
    files = {Path(f["path"]).relative_to(media).as_posix(): f for f in result["groups"][0]["files"]}
    assert "downloads/Arrival (2016).mkv" in files and "downloads/working/partial.mkv" not in files
    assert not files["downloads/Arrival (2016).mkv"]["keep"], "a library copy should be kept over a download"
    assert result["seedingCheck"] == "none" and len(lookups) == 1, "no saved connection: one lookup, nothing marked"
    assert not any(f["seeding"] for f in files.values())
    dedup.torrent_files = lambda: {media / "downloads/Arrival (2016).mkv"}
    result = run({"mode": "exact", "minSize": 1, "roots": [str(media / "movies"), str(media / "downloads")]})
    files = {Path(f["path"]).relative_to(media).as_posix(): f for f in result["groups"][0]["files"]}
    assert result["seedingCheck"] == "ok" and files["downloads/Arrival (2016).mkv"]["seeding"]
    assert not files["downloads/Arrival (2016).mkv"]["keep"], "a seeding copy is still not the one suggested to keep"
    dedup.torrent_files = lambda: lookups.append(1)

    result = run({"mode": "title", "minSize": 1})
    labels = sorted(g["label"] for g in result["groups"])
    assert labels == ["Arrival (2016)", "Severance S01E01"], labels
    tv = next(g for g in result["groups"] if g["label"].startswith("Severance"))
    assert next(f for f in tv["files"] if f["keep"])["size"] == 4096, "the largest copy should be kept"

    result = run({"mode": "exact", "minSize": 10 * 1024 * 1024})
    assert result["groups"] == []

    result = run({"mode": "exact", "minSize": 1, "includeDownloads": True})
    assert any(f["inDownloads"] for g in result["groups"] for f in g["files"])

    # A folder inside a library (Tree Size's Find duplicates) is scanned on its own.
    (media / "movies/Arrival (2016)/copy again.mkv").write_bytes(big)
    result = run({"mode": "exact", "minSize": 1, "roots": [str(media / "movies/Arrival (2016)")]})
    assert [sorted(Path(f["path"]).name for f in g["files"]) for g in result["groups"]] == [
        ["Arrival (2016) - 1080p.mkv", "copy again.mkv"]], result["groups"]
    # A folder inside the downloads folder includes downloads without asking.
    result = run({"mode": "exact", "minSize": 1, "roots": [str(media / "downloads/tvshows")]})
    assert result["groups"] == [] and result["roots"] == [str(media / "downloads/tvshows")]
    (media / "movies/link").symlink_to(media / "tvshows")
    for bad in ({"mode": "nope"}, {"mode": "exact", "roots": ["/etc"]}, {"mode": "exact", "roots": ["relative"]},
                {"mode": "exact", "roots": [str(media)]}, {"mode": "exact", "minSize": 0},
                {"mode": "exact", "roots": [str(media / "movies/link")]},
                {"mode": "exact", "roots": [str(media / "movies/../tvshows/../..")]},
                {"mode": "exact", "roots": [str(media / "downloads/working")]},
                {"mode": "exact", "roots": [str(media / "movies/missing")]}):
        try:
            run(bad)
            raise AssertionError(f"accepted {bad}")
        except (ValueError, OSError):
            pass
    site_config._apply(site_config.parse({}))
    try:
        run({"mode": "exact"})
        raise AssertionError("scanned with no roots")
    except ValueError:
        pass
print("Deduplication identical-file, hard link, downloads, seeding, same-title, size and folder validation tests passed.")
