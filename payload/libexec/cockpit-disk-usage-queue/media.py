import hashlib
import json
from pathlib import Path
import re
import subprocess


VIDEO = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".webm", ".ts",
         ".m2ts", ".mpg", ".mpeg", ".wmv", ".flv", ".vob", ".ogv", ".3gp"}


def identity(path):
    info = Path(path).lstat()
    return ":".join(map(str, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)))


def title(path):
    stem = re.sub(r"[._]+", " ", Path(path).stem)
    episode = re.match(r"(.+?)\s+(S\d{1,3}E\d{1,4}(?:E\d{1,4})*)(?![\dE])", stem, re.I)
    if episode:
        return f"{episode[1].strip(' -')} {episode[2].upper()}"
    movie = re.match(r"(.+?)\s+[\[(]?((?:19|20)\d{2})\b", stem)
    if movie:
        return f"{movie[1].strip(' -')} ({movie[2]})"
    return re.split(r"\s+(?:2160p|1080p|720p|480p|4K|WEB-DL|BluRay)\b", stem, maxsplit=1, flags=re.I)[0].strip(" -")


def inspect(path):
    if Path(path).suffix.lower() not in VIDEO:
        return None
    try:
        from encoder import ffmpeg_tools  # FFprobe from PATH or an Emby install folder in Settings
        _, ffprobe, cwd = ffmpeg_tools()
        data = json.loads(subprocess.check_output([
            ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", path,
        ], cwd=cwd, stderr=subprocess.DEVNULL, timeout=15))
    except (OSError, subprocess.SubprocessError, ValueError):
        return {"error": "Could not read media details"}
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if not video:
        return {"error": "No video stream"}
    side_data = " ".join(item.get("side_data_type", "") for item in video.get("side_data_list", [])).lower()
    transfer = video.get("color_transfer")
    if "dovi" in side_data or "dolby" in side_data:
        hdr = "Dolby Vision"
    elif "2094" in side_data or "hdr10+" in side_data:
        hdr = "HDR10+"
    elif transfer == "smpte2084":
        hdr = "PQ HDR"
    elif transfer == "arib-std-b67":
        hdr = "HLG"
    else:
        hdr = "SDR" if transfer in {"bt709", "smpte170m", "iec61966-2-1", "bt2020-10", "bt2020-12"} else "Unspecified"

    def tracks(kind):
        return [
            f"{s.get('tags', {}).get('language', 'und')} ({s.get('codec_name', '?')})"
            for s in streams if s.get("codec_type") == kind
        ]
    rate = str(video.get("bit_rate") or video.get("tags", {}).get("BPS") or "")
    container = str(data.get("format", {}).get("bit_rate", ""))
    return {"codec": video.get("codec_name"), "width": video.get("width"), "height": video.get("height"),
            "bitrate": int(rate) if rate.isdecimal() else None,
            "total_bitrate": int(container) if container.isdecimal() else None,
            "hdr": hdr, "audio": tracks("audio"), "subtitles": tracks("subtitle")}


def hashes(files):
    results = []
    for file in files:
        path = file["path"]
        expected = file["fingerprint"]
        if identity(path) != expected:
            raise ValueError("A file changed; rescan the group before verifying.")
        with open(path, "rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        if identity(path) != expected:
            raise ValueError("A file changed during verification.")
        results.append(digest)
    return results
