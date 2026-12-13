#!/usr/bin/python3
"""Simulated Tree Size tests on temporary files: nothing outside a temporary folder is read or changed."""
import os
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))
import site_config  # noqa: E402
import tree_size  # noqa: E402

with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    movies, downloads, outside = base / "Movies", base / "incoming", base / "private"
    for d in (movies / "Big (1988)", movies / "Many", downloads, outside):
        d.mkdir(parents=True)
    (movies / "Big (1988)/Big (1988).mkv").write_bytes(b"x" * 100_000)
    os.link(movies / "Big (1988)/Big (1988).mkv", movies / "Big (1988)/hardlink.mkv")
    for i in range(70):
        (movies / "Many" / f"clip{i:02}.mkv").write_bytes(b"y" * (100 + i))
    (movies / "escape").symlink_to(outside)
    (outside / "secret.bin").write_bytes(b"z" * 999_999)
    site_config._apply(site_config.parse({
        "libraries": [{"name": "Movies", "type": "movies", "path": str(movies)}], "downloads": [str(downloads)]}))
    site_config.LOAD_ERROR = None

    listed = tree_size.main({"action": "roots"})["roots"]
    assert [(r["name"], r["kind"], r["available"]) for r in listed] == [("Movies", "movies", True), ("Downloads", "downloads", True)]
    assert listed[0]["filesystem"]["size"] > 0

    tree = tree_size.main({"action": "scan", "path": str(movies), "depth": 2})["tree"]
    many_total = sum(100 + i for i in range(70))
    assert tree["size"] == 100_000 + many_total, "hard links counted once, symbolic links not followed"
    assert tree["files"] == 72 and tree["folders"] == 2
    names = [c["name"] for c in tree["children"]]
    assert names[0] == "Big (1988)" and "escape" not in names, names
    many = next(c for c in tree["children"] if c["name"] == "Many")
    assert len(many["children"]) <= tree_size.MAX_CHILDREN + 1
    other = many["children"][-1]
    assert other["type"] == "other" and other["count"] == 70 - (len(many["children"]) - 1)
    assert sum(c["size"] for c in many["children"]) == many["size"], "grouped entries keep the folder total"
    assert [c["size"] for c in many["children"][:-1]] == sorted((c["size"] for c in many["children"][:-1]), reverse=True)

    shallow = tree_size.main({"action": "scan", "path": str(movies), "depth": 1})["tree"]
    assert all("children" not in c and c["more"] for c in shallow["children"])
    inner = tree_size.main({"action": "scan", "path": str(movies / "Big (1988)")})["tree"]
    assert inner["size"] == 100_000

    for bad, message in ((str(outside), "Choose a library"), (str(movies / "escape"), "Choose a library"),
                         (str(movies / "missing"), "not available"), ("relative", "Choose a folder"),
                         (str(movies / "Big (1988)/Big (1988).mkv"), "not a folder")):
        try:
            tree_size.main({"action": "scan", "path": bad})
        except ValueError as error:
            assert message in str(error), (bad, error)
        else:
            raise AssertionError(f"{bad} was measured")
    try:
        tree_size.main({"action": "scan", "path": str(movies), "depth": 9})
        raise AssertionError("depth 9 accepted")
    except ValueError:
        pass

    if os.geteuid() != 0:  # root can read anything, so this only shows for a normal user
        locked = movies / "locked"
        locked.mkdir()
        locked.chmod(0)
        try:
            tree = tree_size.main({"action": "scan", "path": str(movies), "depth": 2})["tree"]
            assert next(c for c in tree["children"] if c["name"] == "locked")["error"] == "no access"
        finally:
            locked.chmod(0o755)

print("Tree Size sizes, hard links, links, grouping, depth and folder limits tests passed.")
