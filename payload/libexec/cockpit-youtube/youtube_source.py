"""Read public uploads: each channel's RSS feed first, channel and watch pages only when needed."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import re
import socket
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET


BASE = "https://www.youtube.com"
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}")
DECODER = json.JSONDecoder()
FEED_SIZE = 15  # YouTube's channel feed lists the latest 15 uploads
PAGE_LIMIT = 16 * 1024 * 1024  # feeds and pages are read whole; real ones are a few megabytes at most
ATOM = "{http://www.w3.org/2005/Atom}"
YT = "{http://www.youtube.com/xml/schemas/2015}"
CONSENT = "YouTube showed a cookie consent page instead of the channel. Try again later."
TRAFFIC = "YouTube is limiting requests from this server (unusual traffic check). Try again later."
BOT = "YouTube asked this server to sign in to confirm it is not a bot. Try again later."


class Blocked(ValueError):
    """YouTube answered with a consent, unusual traffic or bot check page instead of content."""


def fetch(url, payload=None, referer=None):
    # SOCS=CAI declines optional cookies, so regions that need consent skip the consent page.
    headers = {"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US,en;q=0.9", "Cookie": "SOCS=CAI"}
    if payload is not None:
        headers.update({"Content-Type": "application/json", "Origin": BASE, "Referer": referer})
        payload = json.dumps(payload).encode()
    for attempt in range(2):
        try:
            with urlopen(Request(url, data=payload, headers=headers), timeout=12) as response:
                final = urlsplit(response.geturl())
                if final.hostname in ("consent.youtube.com", "consent.google.com"):
                    raise Blocked(CONSENT)
                if final.path.startswith("/sorry"):
                    raise Blocked(TRAFFIC)
                body = response.read(PAGE_LIMIT + 1)
                if len(body) > PAGE_LIMIT:
                    raise ValueError("YouTube sent a larger page than expected")
                return body.decode()
        except OSError:
            if attempt:
                raise
            time.sleep(1)


def blocked(page):
    """The reason a page is a consent or bot check page rather than content, or ""."""
    if "consent.youtube.com" in page or "Before you continue to YouTube" in page:
        return CONSENT
    if re.search(r"unusual traffic|google\.com/sorry", page, re.I):
        return TRAFFIC
    if re.search(r"confirm you.re not a bot", page, re.I):
        return BOT
    return ""


def describe(error):
    """Plain wording for a failed request."""
    if isinstance(error, HTTPError):
        hint = " (not found: check the handle or channel ID)" if error.code == 404 else ""
        return f"YouTube answered HTTP {error.code}{hint}"
    if isinstance(error, (socket.timeout, TimeoutError)):
        return "YouTube did not answer in time"
    if isinstance(error, URLError):
        return f"Could not reach YouTube: {error.reason}"
    if isinstance(error, KeyError):
        return f"YouTube returned a page without the expected field {error}; its layout may have changed"
    return str(error)


def embedded(page, marker):
    _, found, payload = page.partition(marker)
    if not found:
        reason = blocked(page)
        if reason:
            raise Blocked(reason)
        name = marker.strip(' =:"').removeprefix("var ")
        raise ValueError(f"YouTube returned a page without {name}; its layout may have changed")
    return DECODER.raw_decode(payload.lstrip())[0]


def lookup(query):
    query = query.strip()
    if not query or len(query) > 180:
        raise ValueError("Enter a channel name, @handle or channel ID.")
    if CHANNEL_ID.fullmatch(query) or re.fullmatch(r"@[\w.-]{2,50}", query):
        route = f"/channel/{query}" if CHANNEL_ID.fullmatch(query) else f"/{query}"
        try:
            initial = embedded(fetch(f"{BASE}{route}"), "var ytInitialData = ")
        except Blocked:
            raise
        except (OSError, ValueError):
            initial = {}
        metadata = initial.get("metadata", {}).get("channelMetadataRenderer", {})
        channel_id = metadata.get("externalId", "")
        if CHANNEL_ID.fullmatch(channel_id):
            return [dict(title=metadata["title"].strip(), id=channel_id,
                         handle=metadata.get("vanityChannelUrl", "").rsplit("/", 1)[-1])]
    url = f"{BASE}/results?" + urlencode({"search_query": query, "sp": "EgIQAg%253D%253D", "hl": "en"})
    page = fetch(url)
    results = {}
    for match in re.finditer(r'"channelRenderer"\s*:\s*', page):
        card = DECODER.raw_decode(page[match.end():])[0]
        channel_id = card.get("channelId", "")
        title = card.get("title", {}).get("simpleText", "").strip()
        link = card.get("navigationEndpoint", {}).get("commandMetadata", {}).get("webCommandMetadata", {}).get("url", "")
        if CHANNEL_ID.fullmatch(channel_id) and title:
            results[channel_id] = dict(title=title, id=channel_id, handle=link[1:] if link.startswith("/@") else "")
    if not results and blocked(page):
        raise Blocked(blocked(page))
    return list(results.values())[:12]


def resolve(handle):
    """The channel ID behind an @handle, from one channel page request."""
    page = fetch(f"{BASE}/{handle}?hl=en")
    match = re.search(r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[A-Za-z0-9_-]{22})"', page)
    if match:
        return match[1]
    initial = embedded(page, "var ytInitialData = ")
    channel_id = initial.get("metadata", {}).get("channelMetadataRenderer", {}).get("externalId", "")
    if not CHANNEL_ID.fullmatch(channel_id):
        raise ValueError("The channel page did not show a channel ID")
    return channel_id


def parse_feed(text, channel_id):
    """Entries of a channel's RSS (Atom) feed: video, title, published time and whether it is a Short."""
    head = text[:2000].lower()
    if "<!doctype" in head or "<!entity" in text.lower():
        raise Blocked(blocked(text)) if blocked(text) else ValueError("YouTube did not return a readable channel feed")
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        raise ValueError("YouTube did not return a readable channel feed") from None
    if root.tag != f"{ATOM}feed":
        raise ValueError("YouTube did not return a readable channel feed")
    entries = []
    for entry in root.findall(f"{ATOM}entry"):
        video = (entry.findtext(f"{YT}videoId") or "").strip()
        if not VIDEO_ID.fullmatch(video):
            continue
        if (entry.findtext(f"{YT}channelId") or "").strip() != channel_id:
            raise ValueError("The channel feed listed an upload from a different channel ID")
        try:
            published = datetime.fromisoformat((entry.findtext(f"{ATOM}published") or "").strip())
        except ValueError:
            raise ValueError(f"The channel feed has an unreadable publication time for {video}") from None
        if published.tzinfo is None:
            raise ValueError("The channel feed omitted a time zone")
        links = [link.get("href", "") for link in entry.findall(f"{ATOM}link") if link.get("rel", "alternate") == "alternate"]
        short = any(urlsplit(link).path.startswith("/shorts/") for link in links)
        title = re.sub(r"\s+", " ", entry.findtext(f"{ATOM}title") or "").strip()
        entries.append(dict(video=video, title=title, published=published, short=short))
    return entries


def feed(channel_id):
    return parse_feed(fetch(f"{BASE}/feeds/videos.xml?channel_id={channel_id}"), channel_id)


def listed_age(label):
    metadata = label.get("metadata", {}).get("contentMetadataViewModel", {})
    for row in metadata.get("metadataRows", []):
        for part in row.get("metadataParts", []):
            text = part.get("accessibilityLabel", part.get("text", {}).get("content", ""))
            match = re.fullmatch(r"(\d+) (day|week|month|year)s? ago", text)
            if match:
                number, unit = match.groups()
                return int(number) * {"day": 1, "week": 7, "month": 28, "year": 365}[unit]
    return 0


def uploads(channel_id, start, today):
    """Regular uploads listed on the channel's Videos tab, for dates older than the feed reaches."""
    url = f"{BASE}/channel/{channel_id}/videos?hl=en"
    page = fetch(url)
    initial = embedded(page, "var ytInitialData = ")
    if initial["metadata"]["channelMetadataRenderer"]["externalId"] != channel_id:
        raise ValueError("YouTube returned a different channel ID")
    tabs = initial["contents"]["twoColumnBrowseResultsRenderer"]["tabs"]
    tab = next((item["tabRenderer"] for item in tabs if item.get("tabRenderer", {}).get("selected")), {})
    if tab.get("title") != "Videos":
        raise ValueError("YouTube did not return the Videos tab")
    content = tab.get("content", {})
    if "richGridRenderer" not in content:
        raise ValueError("No readable public uploads grid")
    rows = content["richGridRenderer"]["contents"]
    cutoff_age = (today - start).days + 7
    candidates = {}
    for _ in range(20):
        token = None
        ages = []
        for row in rows:
            if "continuationItemRenderer" in row:
                token = row["continuationItemRenderer"]["continuationEndpoint"]["continuationCommand"]["token"]
                continue
            item = row.get("richItemRenderer", {}).get("content", {})
            if not item:
                continue
            card = item.get("lockupViewModel")
            if not card:
                raise ValueError("YouTube changed the Videos tab layout")
            if card.get("contentType") != "LOCKUP_CONTENT_TYPE_VIDEO":
                continue
            video_id = card["contentId"]
            if not VIDEO_ID.fullmatch(video_id):
                continue
            label = card["metadata"]["lockupMetadataViewModel"]
            age = listed_age(label)
            ages.append(age)
            if age <= cutoff_age:
                candidates[video_id] = label["title"]["content"]
        if not token or (len(ages) >= 3 and all(age > cutoff_age for age in ages[-3:])):
            return candidates
        context = embedded(page, '"INNERTUBE_CONTEXT":')
        key = embedded(page, '"INNERTUBE_API_KEY":')
        response = json.loads(fetch(
            f"{BASE}/youtubei/v1/browse?key={key}",
            {"context": context, "continuation": token}, url,
        ))
        rows = [
            row for action in response["onResponseReceivedActions"]
            for row in action.get("appendContinuationItemsAction", {}).get("continuationItems", [])
        ]
        if not rows:
            raise ValueError("YouTube returned an empty continuation page")
    raise ValueError("Too many upload pages; try a shorter or more recent date range")


def verify(channel_id, video_id, now):
    """Exclude live, upcoming, members-only and unlisted videos; return (local date, title) otherwise."""
    page = fetch(f"{BASE}/watch?v={video_id}")
    player = embedded(page, "var ytInitialPlayerResponse = ")
    video = player.get("videoDetails", {})
    metadata = player.get("microformat", {}).get("playerMicroformatRenderer", {})
    status = player.get("playabilityStatus", {})
    reason = status.get("reason", "")
    if re.search(r"not a bot", reason, re.I):
        raise Blocked(BOT)
    if ("members" in reason.lower() or video.get("isLiveContent") or video.get("isUpcoming")
            or metadata.get("liveBroadcastDetails") or metadata.get("isUnlisted")):
        return None
    if status.get("status") != "OK" or video.get("videoId") != video_id or video.get("channelId") != channel_id:
        raise ValueError(reason or "Could not verify video identity and availability")
    published = datetime.fromisoformat(metadata["publishDate"])
    if published.tzinfo is None:
        raise ValueError("YouTube publication date omitted its time zone")
    return (published.astimezone(now.tzinfo).date(), video["title"]) if published <= now else None


def channel(source, pin, start, end, now, include_shorts):
    """One channel's candidate uploads in the date range, from the feed and, when needed, the channel page."""
    channel_id = pin or (source if CHANNEL_ID.fullmatch(source) else resolve(source))
    rows, shorts, notes = {}, 0, []
    try:
        entries, feed_error = feed(channel_id), None
    except (ValueError, OSError) as error:
        entries, feed_error = [], error
    for entry in entries:
        day = entry["published"].astimezone(now.tzinfo).date()
        if not start <= day <= end or entry["published"] > now:
            continue
        if entry["short"] and not include_shorts:
            shorts += 1
            continue
        rows[entry["video"]] = dict(video=entry["video"], title=entry["title"], date=day)
    oldest = min((entry["published"] for entry in entries), default=None)
    # A full feed whose oldest entry is on or after the start date may not reach back far enough.
    if feed_error or (len(entries) >= FEED_SIZE and oldest.astimezone(now.tzinfo).date() >= start):
        try:
            candidates = uploads(channel_id, start, now.date())
        except (ValueError, KeyError, OSError) as error:
            if feed_error:
                raise ValueError(f"The channel feed failed ({describe(feed_error)}) and so did the channel page "
                                 f"({describe(error)})") from None
            notes.append(f"Uploads older than the channel feed could not be read: {describe(error)}")
        else:
            listed = {entry["video"] for entry in entries}
            for video, title in candidates.items():
                if video not in listed:
                    rows[video] = dict(video=video, title=title, date=None)
    return channel_id, list(rows.values()), shorts, notes


def discover(channels, start, end, now, include_shorts=False, known=frozenset()):
    """Uploads in the date range for every channel. Watch pages are read only for videos not in known."""
    issues, jobs, resolved = [], [], {}
    shorts = 0
    with ThreadPoolExecutor(max_workers=5) as pool:
        fetches = [(name, source, pin, pool.submit(channel, source, pin, start, end, now, include_shorts))
                   for name, source, pin in channels]
        for name, source, pin, future in fetches:
            try:
                channel_id, rows, skipped, notes = future.result()
            except (ValueError, KeyError, OSError) as error:
                issues.append(f"{name}: {describe(error)}")
                continue
            if not pin and channel_id != source:
                resolved[name] = channel_id
            shorts += skipped
            issues.extend(f"{name}: {note}" for note in notes)
            jobs.extend((name, channel_id, row) for row in rows)
    results = []
    excluded = 0
    stopped = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        checks = []
        for name, channel_id, row in jobs:
            if row["video"] in known:
                if row["date"]:
                    results.append((name, row["video"], row["date"], row["title"]))
                continue
            checks.append((name, row, pool.submit(verify, channel_id, row["video"], now)))
        for name, row, future in checks:
            try:
                result = future.result()
            except Blocked as error:
                count, _ = stopped.get(name, (0, ""))
                stopped[name] = (count + 1, str(error))
                continue
            except (ValueError, KeyError, OSError) as error:
                issues.append(f"{name}: {row['title'] or row['video']} ({row['video']}): {describe(error)}")
                continue
            if result is None:
                excluded += 1
                continue
            # The feed is authoritative for date and title; the watch page fills them in for older uploads.
            day, title = row["date"] or result[0], row["title"] or result[1]
            if start <= day <= end:
                results.append((name, row["video"], day, title))
    for name, (count, message) in stopped.items():
        issues.append(f"{name}: {count} new upload{'s' if count > 1 else ''} could not be checked. {message}")
    return dict(uploads=results, excluded=excluded, shorts=shorts, issues=issues, resolved=resolved)
