#!/usr/bin/python3
"""Delete helper tests on temporary files: single and group deletes, configured folders, the encode
queue and qBittorrent's queue (a stand-in lookup). Nothing outside a temporary folder is read or changed."""
import io
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))
import site_config  # noqa: E402

loader = SourceFileLoader("cockpit_disk_usage_actions", str(root / "payload/libexec/cockpit-disk-usage-actions"))
actions = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(actions)


def fingerprint(path):
    info = os.lstat(path)
    return ":".join(str(v) for v in (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))


lookups = []
queue_state = {"files": None, "fails": False, "then": None}


def fake_queue():
    lookups.append(1)
    if queue_state["then"]:
        queue_state["then"]()
    if queue_state["fails"]:
        raise ValueError("qBittorrent did not return a complete queue.")
    return queue_state["files"]


actions.queued_torrent_files = fake_queue


def run(*args, stdin=b""):
    out, err = io.StringIO(), io.StringIO()
    saved = sys.stdin
    sys.stdin = io.TextIOWrapper(io.BytesIO(stdin))
    try:
        with redirect_stdout(out), redirect_stderr(err):
            code = actions.main(list(args))
    finally:
        sys.stdin = saved
    return code, out.getvalue(), err.getvalue()


def group(keep, delete):
    return json.dumps({"keep": [{"path": str(p), "fingerprint": fingerprint(p)} for p in keep],
                       "delete": [{"path": str(p), "fingerprint": fingerprint(p)} for p in delete]}).encode() + b"\n"


with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    os.environ["HOME"] = str(base / "home")
    media = base / "media"
    for sub in ("movies/A", "tvshows", "downloads/working", "other", "movies/.cockpit-originals"):
        (media / sub).mkdir(parents=True)
    site_config._apply(site_config.parse({
        "libraries": [{"name": "Movies", "type": "movies", "path": str(media / "movies")},
                      {"name": "TV", "type": "tvshows", "path": str(media / "tvshows")}],
        "downloads": [str(media / "downloads")], "excluded": [str(media / "downloads/working")]}))
    (media / "tvshows/keep-not-empty").write_text("x")

    def make(relative, data=b"same"):
        path = media / relative
        path.write_bytes(data)
        return path

    # Single delete (the Encode page uses this too): same arguments and output as before.
    one = make("movies/A/one.mkv")
    code, out, err = run("delete", str(one), fingerprint(one))
    assert code == 0 and out.strip() == f"Deleted {one}." and not one.exists(), (out, err)

    # Outside every library and downloads folder, or in an unavailable one: refused.
    outside = make("other/file.mkv")
    code, _, err = run("delete", str(outside), fingerprint(outside))
    assert code == 1 and "not in a library or downloads folder" in err and outside.exists(), err
    empty = base / "empty-library"
    empty.mkdir()
    site_config._apply(site_config.parse({
        "libraries": [{"name": "Movies", "type": "movies", "path": str(media / "movies")},
                      {"name": "Empty", "type": "movies", "path": str(empty)}],
        "downloads": [str(media / "downloads")], "excluded": [str(media / "downloads/working")]}))
    assert not actions.unchanged(empty / "x.mkv", "1:2:3:4:5"), "an unmounted (empty) library is not managed"
    site_config._apply(site_config.parse({
        "libraries": [{"name": "Movies", "type": "movies", "path": str(media / "movies")},
                      {"name": "TV", "type": "tvshows", "path": str(media / "tvshows")}],
        "downloads": [str(media / "downloads")], "excluded": [str(media / "downloads/working")]}))

    # Excluded folders, rollback folders, symbolic links, changed files and bad arguments are refused.
    working = make("downloads/working/partial.mkv")
    rollback = make("movies/.cockpit-originals/old.mkv")
    (media / "movies/link").symlink_to(media / "movies/A")
    target = make("movies/A/target.mkv")
    for path, expected in ((working, "excluded folder"), (rollback, "excluded folder"),
                           (media / "movies/link/target.mkv", "symbolic link")):
        code, _, err = run("delete", str(path), fingerprint(path))
        assert code == 1 and expected in err, (path, err)
    assert working.exists() and rollback.exists() and target.exists()
    code, _, err = run("delete", str(target), "1:2:3:4:5")
    assert code == 1 and "changed" in err and target.exists()
    code, _, err = run("delete", str(media / "movies/A/../A/target.mkv"), fingerprint(target))
    assert code == 1 and target.exists()
    code, _, err = run("delete", "relative.mkv", "1:2:3:4:5")
    assert code == 1 and "symbolic link" in err
    code, _, err = run("delete", str(media / "movies/gone/x.mkv"), "1:2:3:4:5")
    assert code == 1 and "no longer there" in err
    code, _, err = run("delete", str(target))
    assert code == 1 and "Usage" in err
    assert lookups == [], "files outside downloads never ask qBittorrent"

    # Downloads: seeding copies are refused, an unchecked queue refuses, no saved connection allows.
    seeding = make("downloads/seeding.mkv")
    queue_state["files"] = {seeding}
    code, _, err = run("delete", str(seeding), fingerprint(seeding))
    assert code == 1 and "Still in qBittorrent: remove the torrent on the qBittorrent page first" in err and seeding.exists()
    queue_state["fails"] = True
    code, _, err = run("delete", str(seeding), fingerprint(seeding))
    assert code == 1 and "Could not check qBittorrent" in err and seeding.exists()
    queue_state.update(files=None, fails=False)
    code, out, _ = run("delete", str(seeding), fingerprint(seeding))
    assert code == 0 and not seeding.exists(), "no qBittorrent connection saved: allowed"
    finished = make("downloads/finished.mkv")
    queue_state["files"] = {media / "downloads/other.mkv"}
    code, _, _ = run("delete", str(finished), fingerprint(finished))
    assert code == 0 and not finished.exists(), "a download that is not in the queue is deleted"

    # A queued encode blocks deletion.
    encoding = make("movies/A/encoding.mkv")
    queue = base / "home/.local/state/cockpit-disk-usage/queue.sqlite3"
    queue.parent.mkdir(parents=True)
    with sqlite3.connect(queue) as db:
        db.execute("CREATE TABLE jobs (path TEXT, status TEXT)")
        db.execute("INSERT INTO jobs VALUES (?, 'queued')", (str(encoding),))
    code, _, err = run("delete", str(encoding), fingerprint(encoding))
    assert code == 1 and "queued or running encode" in err and encoding.exists()

    # Group delete: at least one kept file must still be there with its exact fingerprint.
    keep = make("movies/A/keep.mkv")
    copy1, copy2 = make("movies/A/copy1.mkv"), make("tvshows/copy2.mkv")
    stale = group([keep], [copy1])
    os.utime(keep, ns=(1, 1))
    code, out, err = run("delete-group", stdin=stale)
    assert code == 1 and "nothing was deleted" in err and copy1.exists(), err
    code, out, err = run("delete-group", stdin=group([outside], [copy1]))
    assert code == 1 and copy1.exists(), "a file to keep outside the configured folders does not count"
    missing = json.dumps({"keep": [{"path": str(media / "movies/A/gone.mkv"), "fingerprint": "1:2:3:4:5"}],
                          "delete": [{"path": str(copy1), "fingerprint": fingerprint(copy1)}]}).encode()
    code, _, err = run("delete-group", stdin=missing)
    assert code == 1 and copy1.exists()
    # Invalid requests: nothing kept, nothing to delete, a file listed twice, bad fields.
    for bad in ({"keep": [], "delete": [{"path": str(copy1), "fingerprint": fingerprint(copy1)}]},
                {"keep": [{"path": str(keep), "fingerprint": fingerprint(keep)}], "delete": []},
                {"keep": [{"path": str(copy1), "fingerprint": fingerprint(copy1)}],
                 "delete": [{"path": str(copy1), "fingerprint": fingerprint(copy1)}]},
                {"keep": [{"path": str(keep), "fingerprint": "nope"}], "delete": [{"path": str(copy1), "fingerprint": fingerprint(copy1)}]},
                {"keep": [{"path": str(keep), "fingerprint": fingerprint(keep)}], "delete": [str(copy1)]},
                {"delete": [{"path": str(copy1), "fingerprint": fingerprint(copy1)}]}, [], "x"):
        code, _, err = run("delete-group", stdin=json.dumps(bad).encode())
        assert code == 1 and err.startswith("Error:") and copy1.exists(), (bad, err)
    code, _, err = run("delete-group", stdin=b"{" + b" " * actions.MAX_REQUEST + b"}")
    assert code == 1 and "too large" in err

    # A valid group: each copy is deleted or refused on its own, with its reason; qBittorrent is asked once.
    dl1, dl2, changed = make("downloads/dl1.mkv"), make("downloads/dl2.mkv"), make("movies/A/changed.mkv")
    request = group([keep], [copy1, copy2, dl1, dl2, changed, encoding])
    changed.write_bytes(b"different")
    lookups.clear()
    queue_state["files"] = {dl1}
    code, out, err = run("delete-group", stdin=request)
    assert code == 0, err
    results = {Path(r["path"]).name: r for r in json.loads(out)["results"]}
    assert [results[n]["deleted"] for n in ("copy1.mkv", "copy2.mkv", "dl1.mkv", "dl2.mkv", "changed.mkv", "encoding.mkv")] == \
        [True, True, False, True, False, False], results
    assert results["dl1.mkv"]["message"] == actions.SEEDING
    assert "changed" in results["changed.mkv"]["message"] and "encode" in results["encoding.mkv"]["message"]
    assert len(lookups) == 1, "one qBittorrent lookup per group"
    assert keep.exists() and dl1.exists() and not copy1.exists() and not copy2.exists() and not dl2.exists()

    # A group with only library copies never asks qBittorrent, even when it cannot be reached.
    lookups.clear()
    queue_state["fails"] = True
    copy3 = make("movies/A/copy3.mkv")
    code, out, _ = run("delete-group", stdin=group([keep], [copy3]))
    assert code == 0 and json.loads(out)["results"][0]["deleted"] and lookups == []
    dl3 = make("downloads/dl3.mkv")
    code, out, _ = run("delete-group", stdin=group([keep], [dl3]))
    assert code == 0 and json.loads(out)["results"][0]["message"] == actions.UNCHECKED and dl3.exists()
    queue_state["fails"] = False

    # The kept file is checked again before every deletion: if it goes, nothing more is deleted.
    keep2, dl4, copy4 = make("movies/A/keep2.mkv"), make("downloads/dl4.mkv"), make("movies/A/copy4.mkv")
    request = group([keep2], [dl4, copy4])
    queue_state.update(files=set(), then=lambda: keep2.unlink())
    code, out, _ = run("delete-group", stdin=request)
    queue_state["then"] = None
    assert code == 0 and all(not r["deleted"] and r["message"] == actions.NOTHING_KEPT for r in json.loads(out)["results"])
    assert dl4.exists() and copy4.exists()

    # Any one of several kept files is enough.
    keep3, copy5 = make("movies/A/keep3.mkv"), make("movies/A/copy5.mkv")
    request = json.dumps({"keep": [{"path": str(keep2), "fingerprint": "1:2:3:4:5"},
                                   {"path": str(keep3), "fingerprint": fingerprint(keep3)}],
                          "delete": [{"path": str(copy5), "fingerprint": fingerprint(copy5)}]}).encode()
    code, out, _ = run("delete-group", stdin=request)
    assert code == 0 and json.loads(out)["results"][0]["deleted"] and keep3.exists()
print("Delete helper configured-folder, excluded, symlink, fingerprint, encode queue, qBittorrent and keep-one group tests passed.")
