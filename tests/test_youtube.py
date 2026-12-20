#!/usr/bin/python3
"""YouTube shortcut tests with canned feeds and pages: nothing is downloaded and only a temporary folder is changed."""
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / "payload/libexec/cockpit-youtube"))
temp = tempfile.TemporaryDirectory()
os.environ["XDG_STATE_HOME"] = str(Path(temp.name) / "state")
import youtube_source as source  # noqa: E402
import youtube  # noqa: E402

BASE = "https://www.youtube.com"
CHANNEL = "UC" + "0123456789abcdefghijkl"
OTHER = "UC" + "lkjihgfedcba9876543210"
FEED = f"{BASE}/feeds/videos.xml?channel_id={CHANNEL}"
VIDEOS = f"{BASE}/channel/{CHANNEL}/videos?hl=en"
HANDLE = f"{BASE}/@examplechannel?hl=en"
NOW = datetime.now().astimezone().replace(microsecond=0)
TODAY = NOW.date()


def vid(number):
    return f"vid{number:08d}"


def ago(days):
    return (NOW - timedelta(days=days)).isoformat()


def feed_xml(items, channel=CHANNEL):
    """items: (video, title, days ago, short)"""
    entries = "".join(
        f"<entry><id>yt:video:{video}</id><yt:videoId>{video}</yt:videoId><yt:channelId>{channel}</yt:channelId>"
        f"<title>{title}</title><link rel=\"alternate\" href=\"{BASE}/{'shorts/' if short else 'watch?v='}{video}\"/>"
        f"<author><name>Example Channel</name></author><published>{ago(days)}</published>"
        f"<updated>{ago(days)}</updated></entry>"
        for video, title, days, short in items)
    return ('<?xml version="1.0" encoding="UTF-8"?><feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" '
            'xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom">'
            f"<yt:channelId>{channel[2:]}</yt:channelId><title>Example Channel</title>{entries}</feed>")


def watch(video, title="Watch page title", days=1, live=False, reason="", status="OK", channel=CHANNEL):
    player = {"playabilityStatus": {"status": status, "reason": reason},
              "videoDetails": {"videoId": video, "channelId": channel, "title": title, "isLiveContent": live},
              "microformat": {"playerMicroformatRenderer": {"publishDate": ago(days)}}}
    return f"<html><script>var ytInitialPlayerResponse = {json.dumps(player)};</script></html>"


def videos_tab(items):
    """items: (video, title, listed age such as '6 days ago')"""
    rows = [{"richItemRenderer": {"content": {"lockupViewModel": {
        "contentType": "LOCKUP_CONTENT_TYPE_VIDEO", "contentId": video, "metadata": {"lockupMetadataViewModel": {
            "title": {"content": title}, "metadata": {"contentMetadataViewModel": {
                "metadataRows": [{"metadataParts": [{"text": {"content": age}}]}]}}}}}}}} for video, title, age in items]
    initial = {"metadata": {"channelMetadataRenderer": {"externalId": CHANNEL, "title": "Example Channel"}},
               "contents": {"twoColumnBrowseResultsRenderer": {"tabs": [{"tabRenderer": {
                   "title": "Videos", "selected": True, "content": {"richGridRenderer": {"contents": rows}}}}]}}}
    return f"<html><script>var ytInitialData = {json.dumps(initial)};</script></html>"


CONSENT_PAGE = ('<!DOCTYPE html><html><head><title>Before you continue to YouTube</title></head><body>'
                '<form action="https://consent.youtube.com/save" method="POST"></form></body></html>')
TRAFFIC_PAGE = ("<!DOCTYPE html><html><body>Our systems have detected unusual traffic from your computer "
                "network.</body></html>")
HANDLE_PAGE = f'<html><head><link rel="canonical" href="{BASE}/channel/{CHANNEL}"></head></html>'


class Web:
    """A stand-in for youtube_source.fetch that serves canned pages and records every request."""

    def __init__(self, pages):
        self.pages = dict(pages)
        self.calls = []

    def __call__(self, url, payload=None, referer=None):
        self.calls.append(url)
        page = self.pages.get(url)
        if page is None:
            raise HTTPError(url, 404, "Not Found", {}, None)
        if isinstance(page, Exception):
            raise page
        return page

    def watched(self):
        return sorted(url.rsplit("=", 1)[-1] for url in self.calls if "/watch?v=" in url)


def use(pages):
    web = Web(pages)
    source.fetch = web
    return web


def discover(lines, start_days=13, **options):
    channels = youtube.parse_channels(lines)
    return source.discover(channels, TODAY - timedelta(days=start_days), TODAY, NOW, **options)


PINNED = f"Example Channel | @examplechannel | {CHANNEL}"

# RSS parsing: ids, titles, publication times and Shorts from the entry link.
entries = source.parse_feed(feed_xml([(vid(1), "First  upload", 1, False), (vid(2), "A short", 2, True),
                                      ("bad", "Skipped", 1, False)]), CHANNEL)
assert [(e["video"], e["title"], e["short"]) for e in entries] == [(vid(1), "First upload", False), (vid(2), "A short", True)], entries
assert entries[0]["published"] == NOW - timedelta(days=1)
try:
    source.parse_feed(feed_xml([(vid(1), "x", 1, False)], channel=OTHER), CHANNEL)
    raise AssertionError("a feed listing another channel's upload should fail")
except ValueError as error:
    assert "different channel" in str(error)
for page, expected in ((CONSENT_PAGE, source.CONSENT), (TRAFFIC_PAGE, source.TRAFFIC)):
    try:
        source.parse_feed(page, CHANNEL)
        raise AssertionError("a check page is not a feed")
    except source.Blocked as error:
        assert str(error) == expected

# Feed only: no channel page, watch pages only for new uploads, feed title and date win.
web = use({FEED: feed_xml([(vid(1), "Feed title one", 1, False), (vid(2), "Feed title two", 2, False),
                           (vid(3), "Live stream", 3, False), (vid(4), "Too old", 30, False)]),
           f"{BASE}/watch?v={vid(1)}": watch(vid(1), "Different title", days=5),
           f"{BASE}/watch?v={vid(3)}": watch(vid(3), live=True)})
found = discover(PINNED, known=frozenset([vid(2)]))
assert found["issues"] == [] and found["resolved"] == {}, found
assert sorted(found["uploads"]) == [("Example Channel", vid(1), TODAY - timedelta(days=1), "Feed title one"),
                                    ("Example Channel", vid(2), TODAY - timedelta(days=2), "Feed title two")], found
assert found["excluded"] == 1
assert web.watched() == [vid(1), vid(3)], web.calls
assert VIDEOS not in web.calls and HANDLE not in web.calls, web.calls

# Shorts: skipped and counted by default, included and verified when asked for.
pages = {FEED: feed_xml([(vid(1), "Regular", 1, False), (vid(2), "Short one", 2, True)]),
         f"{BASE}/watch?v={vid(1)}": watch(vid(1)), f"{BASE}/watch?v={vid(2)}": watch(vid(2), days=2)}
use(pages)
found = discover(PINNED)
assert [row[1] for row in found["uploads"]] == [vid(1)] and found["shorts"] == 1, found
use(pages)
found = discover(PINNED, include_shorts=True)
assert sorted(row[1] for row in found["uploads"]) == [vid(1), vid(2)] and found["shorts"] == 0, found

# Fallback: a full feed that starts after the range start sends older dates to the Videos tab.
full = [(vid(n), f"Upload {n}", 1 + n % 3, False) for n in range(1, 16)]
pages = {FEED: feed_xml(full), VIDEOS: videos_tab([(vid(1), "Upload 1", "2 days ago"),
                                                    (vid(99), "Older upload", "8 days ago")]),
         **{f"{BASE}/watch?v={vid(n)}": watch(vid(n), days=1 + n % 3) for n in range(1, 16)},
         f"{BASE}/watch?v={vid(99)}": watch(vid(99), "Older upload", days=8)}
web = use(pages)
found = discover(PINNED)
assert VIDEOS in web.calls and found["issues"] == [], found
assert ("Example Channel", vid(99), TODAY - timedelta(days=8), "Older upload") in found["uploads"], found
assert len(found["uploads"]) == 16
web = use(pages)
found = discover(PINNED, start_days=2)
assert VIDEOS not in web.calls, "the feed reaches back far enough, so no channel page is needed"
web = use({FEED: feed_xml(full[:5])})
found = discover(PINNED, known=frozenset(vid(n) for n in range(1, 6)))
assert VIDEOS not in web.calls and web.watched() == [], "a feed with fewer than 15 entries lists every upload"

# A failing feed falls back to the channel page; when both fail the issue names both.
web = use({FEED: HTTPError(FEED, 500, "Server Error", {}, None), VIDEOS: videos_tab([(vid(7), "Paged", "1 day ago")]),
           f"{BASE}/watch?v={vid(7)}": watch(vid(7), "Paged", days=1)})
found = discover(PINNED)
assert [row[1] for row in found["uploads"]] == [vid(7)] and found["issues"] == [], found
use({FEED: TRAFFIC_PAGE, VIDEOS: TRAFFIC_PAGE})
found = discover(PINNED)
assert found["issues"] == [f"Example Channel: The channel feed failed ({source.TRAFFIC}) and so did the channel page "
                           f"({source.TRAFFIC})"], found

# Consent and bot check pages give a clear per-channel error.
use({HANDLE: CONSENT_PAGE})
found = discover("Example Channel | @examplechannel")
assert found["issues"] == [f"Example Channel: {source.CONSENT}"], found
use({FEED: feed_xml([(vid(1), "One", 1, False), (vid(2), "Two", 2, False)]),
     f"{BASE}/watch?v={vid(1)}": watch(vid(1), status="LOGIN_REQUIRED", reason="Sign in to confirm you\u2019re not a bot"),
     f"{BASE}/watch?v={vid(2)}": watch(vid(2), status="LOGIN_REQUIRED", reason="Sign in to confirm you're not a bot")})
found = discover(PINNED)
assert found["uploads"] == [] and found["issues"] == [
    f"Example Channel: 2 new uploads could not be checked. {source.BOT}"], found
use({FEED: HTTPError(FEED, 404, "Not Found", {}, None), VIDEOS: HTTPError(VIDEOS, 404, "Not Found", {}, None)})
assert "HTTP 404 (not found: check the handle or channel ID)" in discover(PINNED)["issues"][0]
try:
    source.embedded(CONSENT_PAGE, "var ytInitialData = ")
    raise AssertionError("a consent page has no data")
except source.Blocked as error:
    assert str(error) == source.CONSENT
try:
    source.embedded("<html></html>", "var ytInitialData = ")
except source.Blocked:
    raise AssertionError("an ordinary unreadable page is not a check page") from None
except ValueError as error:
    assert "layout may have changed" in str(error)

# Settings, preview and creation through the same entry point as the page.
destination = Path(temp.name).resolve() / "media"
destination.mkdir()
youtube.STATE.mkdir(parents=True)
old = {"channels": "Example Channel | @examplechannel", "root": str(destination), "mount": "", "folders": "{channel}",
       "filename": "{date} - {title}", "enabled": False, "time": "04:30", "days": 14}
(youtube.STATE / "settings.json").write_text(json.dumps(old))
state = youtube.dispatch({"action": "status"})
assert state["settings"]["shorts"] is False and state["settings"]["link"] == "page" and state["next"] is None, state
assert youtube.validate(old) == {**old, "shorts": False, "link": "page"}
for bad in ({"link": "other"}, {"shorts": "yes"}):
    try:
        youtube.validate({**old, **bad})
        raise AssertionError(f"invalid setting accepted: {bad}")
    except ValueError:
        pass

pages = {HANDLE: HANDLE_PAGE, FEED: feed_xml([(vid(1), "First upload", 1, False), (vid(2), "Clip", 1, True)]),
         f"{BASE}/watch?v={vid(1)}": watch(vid(1))}
web = use(pages)
window = {"start": (TODAY - timedelta(days=6)).isoformat(), "end": TODAY.isoformat()}
plan = youtube.dispatch({"action": "preview", **window})
assert HANDLE in web.calls and plan["pinned"] == ["Example Channel"], plan
assert plan["channels"] == PINNED and youtube.settings()["channels"] == PINNED
assert plan["shorts"] == 1 and plan["issues"] == [], plan
day = (TODAY - timedelta(days=1)).isoformat()
assert plan["entries"] == [{"path": f"Example Channel/{day} - First upload.strm", "url": f"{BASE}/watch?v={vid(1)}",
                            "video": vid(1)}], plan
state = youtube.dispatch({"action": "apply", "token": plan["token"]})
assert state["last"]["created"] == 1 and state["last"]["mode"] == "Manual", state
assert (destination / plan["entries"][0]["path"]).read_text() == f"{BASE}/watch?v={vid(1)}\n"

# The pinned ID means later runs read the feed only; the Kodi add-on link format and Shorts setting apply.
youtube.dispatch({"action": "save", "settings": {**youtube.settings(), "link": "kodi", "shorts": True}})
web = use({**pages, HANDLE: CONSENT_PAGE, f"{BASE}/watch?v={vid(2)}": watch(vid(2))})
plan = youtube.dispatch({"action": "preview", **window})
assert HANDLE not in web.calls and web.watched() == [vid(2)], web.calls
assert plan["existing"] == 1 and plan["pinned"] == [], plan
assert plan["entries"] == [{"path": f"Example Channel/{day} - Clip.strm",
                            "url": f"plugin://plugin.video.youtube/play/?video_id={vid(2)}", "video": vid(2)}], plan
youtube.dispatch({"action": "apply", "token": plan["token"]})
assert youtube.index_files(destination)[1] == {vid(1), vid(2)}, "add-on links count as existing shortcuts"
use(pages)
assert youtube.dispatch({"action": "preview", **window})["entries"] == []

# Scheduling: the hourly timer starts a run at the first check on or after the set time, once per day.
config = {**youtube.settings(), "enabled": True, "time": "23:30"}
midnight = datetime(2026, 12, 21, 0, 0, 5)
assert youtube.pending(config, midnight) == datetime(2026, 12, 20, 23, 30)
assert youtube.pending(config, datetime(2026, 12, 21, 4, 0)) is None, "too late to catch up"
assert youtube.next_run(config, datetime(2026, 12, 20, 12, 0)) == "2026-12-21T00:00"
assert youtube.next_run({**config, "time": "04:00"}, datetime(2026, 12, 20, 3, 10)) == "2026-12-20T04:00"
assert youtube.next_run({**config, "enabled": False}, midnight) is None
(destination / f"Example Channel/{day} - Clip.strm").unlink()
youtube.save_state("settings", {**youtube.settings(), "enabled": True, "time": "04:30", "days": 3})
use({**pages, f"{BASE}/watch?v={vid(2)}": watch(vid(2))})
run_at = datetime.combine(TODAY, datetime.min.time()).replace(hour=5)
last = youtube.scheduled(run_at)
assert last["mode"] == "Scheduled" and last["created"] == 1 and last["existing"] == 1, last
assert youtube.read_state("scheduled-day") == TODAY.isoformat()
assert youtube.scheduled(run_at + timedelta(hours=1)) is None, "one scheduled run a day"
assert youtube.next_run(youtube.settings(), run_at) == (run_at + timedelta(days=1)).isoformat(timespec="minutes")

# Pages and feeds are read whole, so only up to a limit.
import importlib  # noqa: E402
import io  # noqa: E402


class Page(io.BytesIO):
    def geturl(self):
        return FEED


importlib.reload(source)  # the real fetch again, in place of the stand-in
source.urlopen = lambda request, timeout: Page(b"<feed/>")
assert source.fetch(FEED) == "<feed/>"
source.urlopen = lambda request, timeout: Page(b"x" * (source.PAGE_LIMIT + 1))
try:
    source.fetch(FEED)
    raise AssertionError("read a page over the limit")
except ValueError as error:
    assert "larger page" in str(error), error

temp.cleanup()
print("YouTube tests passed")
