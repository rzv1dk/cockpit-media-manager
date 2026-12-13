"""Read public upload metadata from YouTube's videos tab and watch pages."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import re
import time
from urllib.request import Request, urlopen
from urllib.parse import urlencode


BASE = "https://www.youtube.com"
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}")
DECODER = json.JSONDecoder()


def fetch(url, payload=None, referer=None):
    headers = {"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US,en;q=0.9"}
    if payload is not None:
        headers.update({"Content-Type": "application/json", "Origin": BASE, "Referer": referer})
        payload = json.dumps(payload).encode()
    for attempt in range(2):
        try:
            with urlopen(Request(url, data=payload, headers=headers), timeout=12) as response:
                return response.read().decode()
        except OSError:
            if attempt:
                raise
            time.sleep(1)


def embedded(page, marker):
    _, found, payload = page.partition(marker)
    if not found:
        raise ValueError(f"YouTube did not return {marker.strip()}")
    return DECODER.raw_decode(payload.lstrip())[0]


def lookup(query):
    query = query.strip()
    if not query or len(query) > 180:
        raise ValueError("Enter a channel name, @handle or channel ID.")
    if CHANNEL_ID.fullmatch(query) or re.fullmatch(r"@[\w.-]{2,50}", query):
        route = f"/channel/{query}" if CHANNEL_ID.fullmatch(query) else f"/{query}"
        try:
            initial = embedded(fetch(f"{BASE}{route}"), "var ytInitialData = ")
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
    return list(results.values())[:12]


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


def uploads(source, pin, start, today):
    route = f"/channel/{source}" if CHANNEL_ID.fullmatch(source) else f"/{source}"
    url = f"{BASE}{route}/videos?hl=en"
    try:
        page = fetch(url)
        initial = embedded(page, "var ytInitialData = ")
    except (OSError, ValueError):
        if not pin or source == pin:
            raise
        url = f"{BASE}/channel/{pin}/videos?hl=en"
        page = fetch(url)
        initial = embedded(page, "var ytInitialData = ")
    channel_id = initial["metadata"]["channelMetadataRenderer"]["externalId"]
    if not CHANNEL_ID.fullmatch(channel_id) or ((pin or CHANNEL_ID.fullmatch(source)) and channel_id != (pin or source)):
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
            return channel_id, candidates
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
    page = fetch(f"{BASE}/watch?v={video_id}")
    player = embedded(page, "var ytInitialPlayerResponse = ")
    video = player.get("videoDetails", {})
    metadata = player.get("microformat", {}).get("playerMicroformatRenderer", {})
    status = player.get("playabilityStatus", {})
    reason = status.get("reason", "")
    if ("members" in reason.lower() or video.get("isLiveContent") or video.get("isUpcoming")
            or metadata.get("liveBroadcastDetails") or metadata.get("isUnlisted")):
        return None
    if status.get("status") != "OK" or video.get("videoId") != video_id or video.get("channelId") != channel_id:
        raise ValueError(reason or "Could not verify video identity and availability")
    published = datetime.fromisoformat(metadata["publishDate"])
    if published.tzinfo is None:
        raise ValueError("YouTube publication date omitted its time zone")
    return (published.date(), video["title"]) if published <= now else None


def discover(channels, start, end, now):
    issues = []
    jobs = []
    with ThreadPoolExecutor(max_workers=5) as pool:
        fetches = [(name, pool.submit(uploads, source, pin, start, now.date()))
                   for name, source, pin in channels]
        for name, future in fetches:
            try:
                channel_id, videos = future.result()
                jobs.extend((name, channel_id, video_id, title) for video_id, title in videos.items())
            except (ValueError, KeyError, OSError) as error:
                issues.append(f"{name}: {error}")
    results = []
    excluded = 0
    with ThreadPoolExecutor(max_workers=6) as pool:
        checks = [(job, pool.submit(verify, job[1], job[2], now)) for job in jobs]
        for (name, _, video_id, title), future in checks:
            try:
                result = future.result()
                if result is None:
                    excluded += 1
                elif start <= result[0] <= end:
                    results.append((name, video_id, *result))
            except (ValueError, KeyError, OSError) as error:
                issues.append(f"{name} · {title} ({video_id}): {error}")
    return results, excluded, issues
