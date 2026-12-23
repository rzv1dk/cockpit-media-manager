#!/usr/bin/python3
"""File Health's check for videos that will show green, against small generated videos (needs FFmpeg with libx264 and
libx265): a picture that is green all through, Dolby Vision profile 5, 10-bit H.264 and 4:4:4 colour are found, and
ordinary video, a green field, a green-screen colour and Dolby Vision with a fallback are not. Then the hourly run:
files checked before the green check existed are looked at for it without being decoded again, an ignored file stays
ignored, and turning the check off hides what it found. No real media is used."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
root = Path(__file__).resolve().parents[1]
queue = root / "payload/libexec/cockpit-disk-usage-queue"


def dolby_vision(data, profile, fallback):
    """An HEVC MP4 with a Dolby Vision configuration added to its video track, as a Dolby Vision file has."""
    record = bytes([1, 0]) + ((profile << 25) | (6 << 19) | (1 << 18) | (1 << 16) | (fallback << 12)).to_bytes(4, "big") + bytes(18)
    box = (len(record) + 8).to_bytes(4, "big") + b"dvcC" + record
    out = bytearray(data)

    def size_at(at):
        return int.from_bytes(out[at:at + 4], "big")

    def find(start, end, name):
        at = start
        while at < end:
            if bytes(out[at + 4:at + 8]) == name:
                return at
            at += size_at(at)
        return None

    at = find(0, len(out), b"moov")
    chain, start, end = [at], at + 8, at + size_at(at)
    after = end < len(out)  # the video data follows, so its recorded places move along by the added bytes
    for name in (b"trak", b"mdia", b"minf", b"stbl", b"stsd"):
        at = find(start, end, name)
        chain.append(at)
        start, end = at + 8, at + size_at(at)
    if after:
        stbl = chain[-2]
        where, width = find(stbl + 8, stbl + size_at(stbl), b"stco"), 4
        if where is None:
            where, width = find(stbl + 8, stbl + size_at(stbl), b"co64"), 8
        for number in range(int.from_bytes(out[where + 12:where + 16], "big")):
            spot = where + 16 + number * width
            out[spot:spot + width] = (int.from_bytes(out[spot:spot + width], "big") + len(box)).to_bytes(width, "big")
    entry = start + 8  # past stsd's version, flags and count
    assert bytes(out[entry + 4:entry + 8]) in (b"hvc1", b"hev1")
    chain.append(entry)
    insert = entry + size_at(entry)
    for at in chain:
        out[at:at + 4] = (size_at(at) + len(box)).to_bytes(4, "big")
    out[insert:insert] = box
    return bytes(out)


with tempfile.TemporaryDirectory() as folder:
    base = Path(folder)
    home, movies = base / "home", base / "movies"
    home.mkdir()
    movies.mkdir()
    os.environ["HOME"] = str(home)
    os.environ.pop("XDG_STATE_HOME", None)
    sys.path.insert(0, str(queue))
    import encoder  # noqa: E402
    import health  # noqa: E402
    import site_config  # noqa: E402

    def make(name, source, *extra, codec="libx264", seconds=12):
        path = movies / name
        path.parent.mkdir(exist_ok=True)
        quiet = ["-x265-params", "log-level=error"] if codec == "libx265" else []
        if "-pix_fmt" not in extra:  # FFmpeg would keep the test pattern's 4:4:4 colour
            extra = ("-pix_fmt", "yuv420p", *extra)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", f"{source}{':' if '=' in source else '='}size=160x90:rate=10", "-t", str(seconds),
                        "-c:v", codec, "-preset", "ultrafast", *quiet, *extra, str(path)], check=True)
        return path

    plain = make("Plain (2020)/Plain (2020).mkv", "testsrc")
    solid = make("Solid (2020)/Solid (2020).mkv", "color=c=0x00FF00")
    # What a decoder that got nothing shows: every value zero, which is a dark green.
    blank = movies / "Blank (2020)/Blank (2020).mkv"
    blank.parent.mkdir()
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "nullsrc=size=160x90:rate=10,format=yuv420p,geq=lum=0:cb=0:cr=0",
                    "-t", "12", "-c:v", "libx264", "-preset", "ultrafast", str(blank)], check=True)
    field = make("Field (2020)/Field (2020).mkv", "color=c=0x3C8C32")    # grass
    screen = make("Screen (2020)/Screen (2020).mkv", "color=c=0x00B140")  # a green-screen backdrop
    deep = make("Deep (2020)/Deep (2020).mkv", "testsrc", "-pix_fmt", "yuv420p10le")
    full = make("Full (2020)/Full (2020).mkv", "testsrc", "-pix_fmt", "yuv444p")
    hevc = make("Hevc (2020)/Hevc (2020).mp4", "testsrc", "-pix_fmt", "yuv420p10le", "-tag:v", "hvc1", codec="libx265")
    five = movies / "Five (2020)/Five (2020).mp4"
    eight = movies / "Eight (2020)/Eight (2020).mp4"
    for path, profile, fallback in ((five, 5, 0), (eight, 8, 1)):
        path.parent.mkdir()
        path.write_bytes(dolby_vision(hevc.read_bytes(), profile, fallback))
    # Green only at the start (a title card), then ordinary video.
    card = movies / "Card (2020)/Card (2020).mkv"
    card.parent.mkdir()
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=c=0x00FF00:size=160x90:rate=10:duration=3", "-f", "lavfi",
                    "-i", "testsrc=size=160x90:rate=10:duration=9", "-filter_complex", "[0:v][1:v]concat=n=2:v=1", "-pix_fmt", "yuv420p", "-c:v", "libx264",
                    "-preset", "ultrafast", str(card)], check=True)

    tools = encoder.ffmpeg_tools()
    for path in (plain, field, screen, hevc, eight, card):
        for depth in ("quick", "full"):
            assert health.examine(path, depth, tools) == ("ok", ""), (path.name, health.examine(path, depth, tools))
    for path, words in ((solid, "picture itself is green: all 3 frames"), (blank, "picture itself is green"), (five, "Dolby Vision profile 5"),
                        (deep, "10-bit H.264"), (full, "4:4:4 colour")):
        status, detail = health.examine(path, "quick", tools)
        assert status == "green" and words in detail and str(movies) not in detail, (path.name, status, detail)
        assert health.examine(path, "quick", tools, green=False) == ("ok", ""), "it is only looked for when asked"
        assert health.green_only(path, tools) == detail
    assert health.green_only(plain, tools) == "" and health.green_only(movies / "none.mkv", tools) is None
    # The format rules alone, on what FFprobe reports.
    video = lambda **more: {"codec_type": "video", "codec_name": "hevc", "pix_fmt": "yuv420p10le", **more}  # noqa: E731
    dv = lambda profile, fallback: video(side_data_list=[{"side_data_type": "DOVI configuration record", "dv_profile": profile,  # noqa: E731
                                                          "dv_bl_signal_compatibility_id": fallback}])
    assert health.green_format(video()) == "" and health.green_format(dv(8, 1)) == "" and health.green_format(dv(7, 6)) == ""
    assert "profile 5" in health.green_format(dv(5, 0)) and "profile 8" in health.green_format(dv(8, 0))
    assert health.green_format(video(codec_name="h264", pix_fmt="yuv420p")) == "" and health.green_format(video(pix_fmt="yuv422p10le"))
    assert health.green_format(video(codec_name="prores", pix_fmt="yuv422p10le")) == "", "editing formats are meant to be 4:2:2"
    assert health.green_format({"codec_type": "video"}) == ""

    before = {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in movies.rglob("*") if p.is_file()}
    site_config._apply(site_config.parse({"libraries": [{"name": "Movies", "type": "movies", "path": str(movies)}]}))
    call = health.handle
    # Checked by the version before this one: every file was sound, and nothing had looked for green.
    call({"action": "save", "on": True, "depth": "quick", "again": 180, "green": False})
    health.scheduled()
    state = call({"action": "status"})
    assert state["counts"] == {"checked": 11, "ok": 11, "ignored": 0, "problems": 0, "green": 0} and state["problems"] == [], state
    for wrong in ({"green": 1}, {"green": "yes"}):
        try:
            call({"action": "save", "on": True, "depth": "quick", "again": 180, **wrong})
            raise AssertionError(wrong)
        except ValueError:
            pass
    assert call({"action": "save", "on": True, "depth": "quick", "again": 180})["settings"]["green"] is True, "an older page turns it on"
    decoded, looked = [], []
    examine, green_only = health.examine, health.green_only
    health.examine = lambda path, *rest: decoded.append(path.name) or examine(path, *rest)
    health.green_only = lambda path, *rest: looked.append(path.name) or green_only(path, *rest)
    health.scheduled()
    state = call({"action": "status"})
    assert decoded == [] and len(looked) == 11, (decoded, looked)
    assert state["counts"] == {"checked": 11, "ok": 6, "ignored": 0, "problems": 5, "green": 5}, state["counts"]
    assert {Path(row["path"]).name: row["status"] for row in state["problems"]} == {p.name: "green" for p in (solid, blank, five, deep, full)}
    looked.clear()
    health.scheduled()
    assert decoded == [] and looked == [], "once is enough"
    # Ignore (your player handles the format) lasts; turning the check off hides the rest and counts them as sound.
    assert call({"action": "ignore", "path": str(five)})["counts"] == {"checked": 11, "ok": 6, "ignored": 1, "problems": 4, "green": 4}
    off = call({"action": "save", "on": True, "depth": "quick", "again": 180, "green": False})
    assert off["counts"] == {"checked": 11, "ok": 11, "ignored": 0, "problems": 0, "green": 0} and off["problems"] == [], off["counts"]
    on = call({"action": "save", "on": True, "depth": "quick", "again": 180, "green": True})
    assert on["counts"]["problems"] == 4 and on["counts"]["ignored"] == 1
    # A new file gets the whole check, green included; a fixed one is sound again.
    late = make("Late (2021)/Late (2021).mkv", "color=c=0x00FF00")
    solid.write_bytes(plain.read_bytes())
    health.scheduled()
    state = call({"action": "status"})
    assert sorted(decoded) == sorted([late.name, solid.name]) and looked == [], (decoded, looked)
    listed = {Path(row["path"]).name for row in state["problems"]}
    assert late.name in listed and solid.name not in listed and state["counts"]["green"] == 4, state["counts"]
    late.unlink()
    solid.write_bytes(b"")
    solid.unlink()
    assert {p: v for p, v in before.items() if p != solid} == {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in movies.rglob("*") if p.is_file()}, "files are only read"
    assert json.loads(json.dumps(state))  # what the page gets is plain data
print("File Health green check: a green picture, Dolby Vision profile 5, 10-bit H.264 and 4:4:4 found; ordinary, grass, green-screen, "
      "title-card and fallback Dolby Vision video passed; earlier records, ignore and the off switch tests passed.")
