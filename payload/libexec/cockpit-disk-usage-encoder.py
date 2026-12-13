#!/usr/bin/env python3
"""Create and verify staged HEVC MKVs from explicitly selected SDR videos."""

import argparse
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile


def _media_config():
    """Read site locations from /etc/cockpit-media-manager/config.json (see site_config.py)."""
    try:
        raw = json.loads(Path("/etc/cockpit-media-manager/config.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = {}
    if not isinstance(raw, dict):
        raise SystemExit("/etc/cockpit-media-manager/config.json must contain a JSON object.")
    return raw


def _config_paths(raw, field, default=()):
    values = raw.get(field, list(default))
    if not isinstance(values, list) or any(not isinstance(v, str) or not v.startswith("/") for v in values):
        raise SystemExit(f"/etc/cockpit-media-manager/config.json: {field} must list absolute paths.")
    return tuple(Path(v) for v in values)


_CONFIG = _media_config()
BUNDLES = _config_paths(_CONFIG, "embyInstallDirs", ("/opt/emby-server",))
DOWNLOADS = (_CONFIG.get("folders") or {}).get("downloads") or "downloads"
KNOWN = {None, "", "unknown", "unspecified", "reserved", "N/A", "0:1"}
COLOR = {"color_range": "-color_range", "color_space": "-colorspace",
         "color_primaries": "-color_primaries", "color_transfer": "-color_trc"}


def run(tool, directory, *args):
    result = subprocess.run([tool, *args], cwd=directory, capture_output=True, text=True)
    if result.returncode or result.stderr:
        raise RuntimeError(f"{Path(tool).name}: {result.stderr.strip()[-2500:] or result.returncode}")
    return result.stdout


def tools(bin_dir):
    if not bin_dir and all(shutil.which(name) for name in ("ffmpeg", "ffprobe")):
        return "ffmpeg", "ffprobe", None
    for directory in ([bin_dir.resolve()] if bin_dir else [bundle / "bin" for bundle in BUNDLES]):
        ffmpeg, ffprobe = (directory / name for name in ("ffmpeg", "ffprobe"))
        if ffmpeg.is_file() and ffprobe.is_file():
            return str(ffmpeg), str(ffprobe), directory.parent if directory.parent in BUNDLES else None
    raise ValueError("FFmpeg and FFprobe not found; provide their directory with --bin-dir")


def probe(tool, cwd, path):
    return json.loads(run(tool, cwd, "-v", "error", "-show_format", "-show_streams",
                          "-show_chapters", "-of", "json", path))


def video_timestamps(tool, cwd, path):
    data = json.loads(run(tool, cwd, "-v", "error", "-select_streams", "v:0",
                          "-show_packets", "-show_entries", "packet=pts_time", "-of", "json", path))
    return sorted(float(packet["pts_time"]) for packet in data["packets"])


def fingerprint(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or not info.st_size:
        raise ValueError(f"expected a nonempty regular file: {path}")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def check_path(path):
    for parent in (path, *path.parents):
        if parent.is_symlink() or (parent.is_dir() and (parent / ".ignore").exists()):
            raise ValueError(f"excluded path: {parent}")
        if parent.name == "working" and parent.parent.name == DOWNLOADS:
            raise ValueError(f"excluded path: {parent}")


def encode(source, target, args, ffmpeg, ffprobe, cwd):
    before = fingerprint(source)
    original = probe(ffprobe, cwd, source)
    streams = original["streams"]
    videos = [stream for stream in streams if stream["codec_type"] == "video"]
    if len(videos) != 1 or videos[0].get("disposition", {}).get("attached_pic"):
        raise ValueError("expected exactly one video stream")
    video = videos[0]
    pixel = video.get("pix_fmt")
    if pixel not in {"yuv420p", "yuv420p10le"} or video.get("field_order") not in {None, "unknown", "progressive"}:
        raise ValueError(f"pixel format or interlacing needs a separate workflow ({pixel})")
    if (video.get("color_transfer") in {"smpte2084", "arib-std-b67"}
            or video.get("color_primaries") == "bt2020"
            or video.get("side_data_list")):
        raise ValueError("HDR, rotation or other video side data needs separate review")

    options = ["-c:v:0", args.encoder, "-fps_mode:v:0", "passthrough",
               "-enc_time_base:v:0", video["time_base"]]
    if args.encoder == "libx265":
        options += ["-pix_fmt", pixel, "-preset", args.preset, "-crf", str(args.crf),
                    "-x265-params", "log-level=error"]
    else:
        options += ["-pix_fmt", "p010le" if pixel.endswith("10le") else "nv12",
                    "-allow_sw", "0", "-b:v:0", args.bitrate]
    for key, flag in COLOR.items():
        if video.get(key) not in KNOWN:
            options += [flag, video[key]]
    for index, stream in enumerate(streams):
        flags = "+".join(key for key, enabled in stream.get("disposition", {}).items() if enabled)
        options += [f"-disposition:{index}", flags or "0"]

    with tempfile.TemporaryDirectory(prefix=".encoding-", dir=target.parent) as staging:
        candidate = Path(staging) / target.name
        run(ffmpeg, cwd, "-nostdin", "-v", "error", "-xerror", "-n", "-copyts", "-i", source,
            "-map", "0", "-map_metadata", "0", "-map_chapters", "0", "-c", "copy",
            *options, "-avoid_negative_ts", "disabled", candidate)
        output = probe(ffprobe, cwd, candidate)
        converted = next(stream for stream in output["streams"] if stream["codec_type"] == "video")
        if (converted.get("codec_name"), converted.get("pix_fmt")) != ("hevc", pixel):
            raise ValueError("output is not HEVC at the source bit depth")
        for key in ("width", "height", "sample_aspect_ratio", *COLOR):
            if video.get(key) not in KNOWN and video[key] != converted.get(key):
                raise ValueError(f"output video attribute changed: {key}")
        if abs(float(original["format"]["duration"]) - float(output["format"]["duration"])) > 0.1:
            raise ValueError("container duration changed")
        source_times = video_timestamps(ffprobe, cwd, source)
        output_times = video_timestamps(ffprobe, cwd, candidate)
        if not source_times or len(source_times) != len(output_times) or any(
            abs(old - new) > 0.005 for old, new in zip(source_times, output_times)
        ):
            raise ValueError("video packet count or presentation timestamps changed")

        def describe(info):
            return [(stream["codec_type"], stream["codec_name"], stream.get("disposition"),
                     {key: value for key, value in stream.get("tags", {}).items()
                      if key.lower() in {"language", "title", "filename", "mimetype"}})
                    for stream in info["streams"] if stream["codec_type"] != "video"]

        if describe(original) != describe(output):
            raise ValueError("copied tracks or their metadata changed")
        if any(stream["codec_type"] in {"audio", "subtitle"} for stream in streams):
            def track_hashes(path):
                return run(ffmpeg, cwd, "-nostdin", "-v", "error", "-xerror", "-i", path,
                           "-map", "0:a?", "-map", "0:s?", "-c", "copy",
                           "-f", "streamhash", "-hash", "sha256", "-")

            if track_hashes(source) != track_hashes(candidate):
                raise ValueError("audio or subtitle data changed")
        old_chapters, new_chapters = original.get("chapters", []), output.get("chapters", [])
        if len(old_chapters) != len(new_chapters) or any(
            old.get("tags", {}) != new.get("tags", {}) or
            any(abs(float(old[key]) - float(new[key])) > 0.005 for key in ("start_time", "end_time"))
            for old, new in zip(old_chapters, new_chapters)
        ):
            raise ValueError("chapter metadata or timing changed")
        run(ffmpeg, cwd, "-nostdin", "-v", "error", "-xerror", "-i", candidate,
            "-map", "0:v:0", "-f", "null", "-")
        if fingerprint(source) != before:
            raise ValueError("source changed during processing")
        check_path(target.parent)
        os.link(candidate, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="+", type=Path, help="video files to encode or re-encode")
    parser.add_argument("--output-dir", required=True, type=Path, help="existing staging directory")
    parser.add_argument("--encoder", choices=("libx265", "hevc_videotoolbox"), default="libx265")
    parser.add_argument("--crf", type=int, default=20, choices=range(52), metavar="0–51")
    parser.add_argument("--preset", default="slow", help="libx265 speed preset")
    parser.add_argument("--bitrate", help="required for VideoToolbox, e.g. 4M")
    parser.add_argument("--bin-dir", type=Path, help="directory with ffmpeg and ffprobe")
    parser.add_argument("--apply", action="store_true", help="encode and validate; otherwise preview only")
    args = parser.parse_args()
    if (args.encoder == "hevc_videotoolbox") != bool(args.bitrate):
        parser.error("--bitrate is required for and only applies to VideoToolbox")
    destination = Path(os.path.abspath(args.output_dir))
    if not destination.is_dir():
        parser.error("--output-dir must already exist")
    try:
        check_path(destination)
        queue = []
        targets = set()
        for source in args.sources:
            source = Path(os.path.abspath(source))
            check_path(source)
            fingerprint(source)
            target = destination / f"{source.stem} - HEVC.mkv"
            if target in targets or os.path.lexists(target):
                raise ValueError(f"output collision: {target}")
            queue.append((source, target))
            targets.add(target)
        if args.apply:
            ffmpeg, ffprobe, cwd = tools(args.bin_dir)
            for source, target in queue:
                print(f"Encoding {source}", flush=True)
                encode(source, target, args, ffmpeg, ffprobe, cwd)
                print(f"Verified {target}", flush=True)
        else:
            for source, target in queue:
                print(f"WOULD ENCODE {source} -> {target}")
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, StopIteration) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
