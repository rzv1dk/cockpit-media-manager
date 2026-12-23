#!/usr/bin/env python3
"""Create and verify staged HEVC MKVs from explicitly selected SDR videos."""

import argparse
from fractions import Fraction
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile


from site_config import EMBY_BUNDLES as BUNDLES, is_excluded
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
        return shutil.which("ffmpeg"), shutil.which("ffprobe"), None
    for directory in ([bin_dir.resolve()] if bin_dir else [bundle / "bin" for bundle in BUNDLES]):
        ffmpeg, ffprobe = (directory / name for name in ("ffmpeg", "ffprobe"))
        if ffmpeg.is_file() and ffprobe.is_file():
            return str(ffmpeg), str(ffprobe), directory.parent if directory.parent in BUNDLES else None
    raise ValueError("FFmpeg and FFprobe not found; provide their directory with --bin-dir")


def ffmpeg_tools():
    """(ffmpeg, ffprobe, folder to run them in): the system's copies on PATH, else the bundled
    copies of an Emby install folder from Settings. Every helper that runs FFmpeg uses this."""
    return tools(None)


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
    if is_excluded(path):
        raise ValueError(f"excluded path: {path}")


def supported_video(info):
    videos = [stream for stream in info["streams"] if stream["codec_type"] == "video"]
    if len(videos) != 1 or videos[0].get("disposition", {}).get("attached_pic"):
        raise ValueError("expected exactly one video stream")
    video = videos[0]
    pixel = video.get("pix_fmt")
    if pixel not in {"yuv420p", "yuv420p10le"} or video.get("field_order") not in {None, "unknown", "progressive"}:
        raise ValueError(f"pixel format or interlacing needs a separate workflow ({pixel})")
    transfer = video.get("color_transfer")
    hdr = transfer == "smpte2084"
    if hdr and (pixel != "yuv420p10le" or video.get("color_primaries") != "bt2020"
                or video.get("color_space") not in {"bt2020nc", "bt2020c"}):
        raise ValueError("PQ requires 10-bit 4:2:0 with signalled BT.2020 color.")
    if transfer == "arib-std-b67":
        raise ValueError("HLG HDR video is not supported by this SDR encoder.")
    if not hdr and video.get("color_primaries") == "bt2020":
        raise ValueError("BT.2020 wide-gamut video is not supported by this SDR encoder.")

    # CPB properties describe the source encoder's buffering and bitrate.
    # They are superseded by the output encoder, unlike display or HDR metadata.
    side_data = sorted({
        item.get("side_data_type") or "Unknown"
        for item in video.get("side_data_list", [])
        if item.get("side_data_type") not in (
            {"CPB properties", "Mastering display metadata", "Content light level metadata"}
            if hdr else {"CPB properties"}
        )
    })
    if side_data:
        raise ValueError(f"Cannot safely preserve this video metadata: {', '.join(side_data)}.")
    rotation = video.get("tags", {}).get("rotate")
    if rotation not in (None, "", "0", "0.0"):
        raise ValueError(f"Cannot safely preserve rotation metadata ({rotation}°).")
    return video


def hdr_metadata(ffprobe, cwd, path, *, full):
    args = [ffprobe, "-v", "error", "-threads", "4", "-select_streams", "v:0"]
    if not full:
        args += ["-read_intervals", "%+#64"]
    args += ["-show_frames", "-show_entries", "frame=side_data_list", "-of", "compact=p=0:nk=0", str(path)]
    found = {}
    dynamic = None
    static = {"Mastering display metadata", "Content light level metadata"}
    with tempfile.TemporaryFile(mode="w+t") as errors:
        with subprocess.Popen(args, cwd=cwd, text=True, stdout=subprocess.PIPE, stderr=errors) as process:
            for line in process.stdout:
                for block in re.split(r"(?:^|\|)(?:[^|=:]+:)?side_data_type=", line.strip())[1:]:
                    kind, _, values = block.partition("|")
                    if any(term in kind.casefold() for term in ("2094", "dynamic", "dolby", "dovi", "hdr10+")):
                        dynamic = kind
                    if kind in static:
                        fields = {key.rsplit(":", 1)[-1]: str(Fraction(value))
                                  for key, value in (item.split("=", 1) for item in values.split("|") if "=" in item)}
                        if kind in found and found[kind] != fields:
                            process.kill()
                            raise ValueError(f"Changing HDR metadata cannot be preserved: {kind}.")
                        found[kind] = fields
                if dynamic:
                    process.kill()
                    raise ValueError(f"Dynamic HDR metadata cannot be preserved: {dynamic}.")
            code = process.wait()
        errors.seek(0)
        message = errors.read().strip()
        if code or message:
            raise ValueError(message[-1200:] or "Could not verify HDR metadata.")
    if full and not found:
        raise ValueError("No static HDR10 metadata was found; the file needs separate review.")
    return found


def hdr_params(metadata):
    options = ["hdr10=1"]
    mastering = metadata.get("Mastering display metadata")
    if mastering:
        def units(key, multiplier):
            return round(Fraction(mastering[key]) * multiplier)
        options.append("master-display=" + "".join(
            f"{label}({units(color + '_x', 50000)},{units(color + '_y', 50000)})"
            for label, color in (("G", "green"), ("B", "blue"), ("R", "red"), ("WP", "white_point"))
        ) + f"L({units('max_luminance', 10000)},{units('min_luminance', 10000)})")
    light = metadata.get("Content light level metadata")
    if light:
        options.append(f"max-cll={int(light['max_content'])},{int(light['max_average'])}")
    return ":".join(options)


def encode(source, target, args, ffmpeg, ffprobe, cwd, progress=None):
    before = fingerprint(source)
    original = probe(ffprobe, cwd, source)
    streams = original["streams"]
    video = supported_video(original)
    pixel = video["pix_fmt"]
    hdr = video.get("color_transfer") == "smpte2084"
    metadata = {}
    if hdr:
        if not progress:
            raise ValueError("Use the Cockpit Main10 workflow for HDR10.")
        progress("Checking HDR metadata", 1)
        metadata = hdr_metadata(ffprobe, cwd, source, full=True)

    options = ["-c:v:0", args.encoder, "-fps_mode:v:0", "passthrough",
               "-enc_time_base:v:0", video["time_base"]]
    if args.encoder == "libx265":
        quality = ["-b:v:0", args.bitrate] if progress else ["-crf", str(args.crf)]
        settings = "log-level=error" + (":pools=4:frame-threads=2" if progress else "")
        if hdr:
            settings += ":" + hdr_params(metadata)
            options += ["-profile:v:0", "main10"]
        options += ["-pix_fmt", "+" + pixel, "-preset", args.preset, *quality,
                    "-x265-params", settings]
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
        command = ["-nostdin", "-v", "error", "-xerror", "-n", "-copyts", "-i", source,
                   "-map", "0", "-map_metadata", "0", "-map_chapters", "0", "-c", "copy",
                   *options, "-avoid_negative_ts", "disabled", candidate]
        if progress:
            duration = float(original["format"]["duration"])
            start = float(original["format"].get("start_time", 0))
            with tempfile.TemporaryFile(mode="w+t") as errors:
                with subprocess.Popen([ffmpeg, "-progress", "pipe:1", "-nostats", *command],
                                      cwd=cwd, stdout=subprocess.PIPE, stderr=errors, text=True) as process:
                    for line in process.stdout:
                        key, _, value = line.strip().partition("=")
                        if key == "out_time_us" and value not in {"N/A", ""}:
                            progress("Encoding", max(0, min(94, int((int(value) / 1e6 - start) * 94 / duration))))
                    code = process.wait()
                errors.seek(0)
                message = errors.read().strip()
                if code or message:
                    raise RuntimeError(message[-2000:] or f"FFmpeg exited with status {code}")
            progress("Validating output", 95)
        else:
            run(ffmpeg, cwd, *command)
        output = probe(ffprobe, cwd, candidate)
        converted = next(stream for stream in output["streams"] if stream["codec_type"] == "video")
        if (converted.get("codec_name"), converted.get("pix_fmt")) != ("hevc", pixel):
            raise ValueError("output is not HEVC at the source bit depth")
        if hdr and (converted.get("profile") != "Main 10" or
                    hdr_metadata(ffprobe, cwd, candidate, full=True) != metadata):
            raise ValueError("Output HDR10 profile or static metadata did not match the source.")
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
        # The target folder is a private staging folder (the queue) or the output folder the
        # command line checked before starting. Excluded-folder rules are for media, not for
        # staging, so only confirm the folder was not swapped for a link while encoding.
        if os.path.realpath(target.parent) != str(target.parent) or Path(target.parent).is_symlink():
            raise ValueError(f"output folder changed during processing: {target.parent}")
        os.link(candidate, target)


def repair(source, target, ffmpeg, ffprobe, cwd, progress):
    """Re-encode a video that has faults into a clean HEVC MKV at `target`, keeping its sound, subtitles, chapters
    and attachments. Unlike encode(), faults in the source are skipped over, not refused, so what can't be read is
    left out; the result must then decode without a single error. Returns (seconds kept, seconds the source claims)."""
    before = fingerprint(source)
    # FFprobe's complaints about the faults are expected here, so only its answer counts.
    asked = subprocess.run([ffprobe, "-v", "error", "-show_format", "-show_streams", "-show_chapters", "-of", "json", source],
                           cwd=cwd, capture_output=True, text=True)
    try:
        original = json.loads(asked.stdout)
        streams = original["streams"]
        original["format"]
    except (ValueError, KeyError):
        raise ValueError("The file can't be opened, so it can't be re-encoded.") from None
    video = next((s for s in streams if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")), None)
    if video is None:
        raise ValueError("There is no video in the file to re-encode.")
    if any("dovi" in str(item.get("side_data_type", "")).casefold() or "dolby" in str(item.get("side_data_type", "")).casefold()
           for item in video.get("side_data_list", [])):
        raise ValueError("Dolby Vision video can't be re-encoded here without losing its Dolby Vision picture.")
    deep = bool(re.search(r"p1[0246](le|be)?$", str(video.get("pix_fmt") or "")))
    pixel = "yuv420p10le" if deep else "yuv420p"
    settings = "log-level=error:pools=4:frame-threads=2"
    options = ["-c:v:0", "libx265", "-preset", "medium", "-crf", "20", "-pix_fmt", pixel]
    if video.get("color_transfer") == "smpte2084":
        try:
            settings += ":" + hdr_params(hdr_metadata(ffprobe, cwd, source, full=False))
        except ValueError as error:
            raise ValueError(f"Its HDR details can't be read, so it isn't re-encoded: {str(error)[:300]}") from None
        options += ["-profile:v:0", "main10"]
    for key, flag in COLOR.items():
        if video.get(key) not in KNOWN:
            options += [flag, video[key]]
    kept = [s for s in streams if s["codec_type"] in ("audio", "subtitle", "attachment")]
    for number, stream in enumerate(s for s in kept if s["codec_type"] == "subtitle"):
        if stream.get("codec_name") == "mov_text":  # MP4's own subtitles, which an MKV can't hold as they are
            options += [f"-c:s:{number}", "srt"]
    try:
        claimed = float(original["format"]["duration"])
    except (KeyError, TypeError, ValueError):
        claimed = 0.0
    start = float(original["format"].get("start_time") or 0)
    with tempfile.TemporaryDirectory(prefix=".encoding-", dir=target.parent) as staging:
        candidate = Path(staging) / target.name
        command = [ffmpeg, "-progress", "pipe:1", "-nostats", "-nostdin", "-v", "error", "-n", "-err_detect", "ignore_err",
                   "-fflags", "+genpts+discardcorrupt", "-i", source, "-map", "0:V:0", "-map", "0:a?", "-map", "0:s?", "-map", "0:t?",
                   "-map_metadata", "0", "-map_chapters", "0", "-c", "copy", *options, "-x265-params", settings,
                   "-max_muxing_queue_size", "9999", candidate]
        progress("Re-encoding", 0)
        with tempfile.TemporaryFile(mode="w+t") as errors:
            with subprocess.Popen(command, cwd=cwd, stdout=subprocess.PIPE, stderr=errors, text=True) as process:
                for line in process.stdout:
                    key, _, value = line.strip().partition("=")
                    if key == "out_time_us" and value not in {"N/A", ""} and claimed > 0:
                        progress("Re-encoding", max(0, min(94, int((int(value) / 1e6 - start) * 94 / claimed))))
                code = process.wait()
            errors.seek(0)
            said = errors.read().strip()  # the source's faults are reported here too, so only the exit status decides
        if code or not candidate.exists():
            raise RuntimeError(f"The file could not be re-encoded: {said[-1500:] or f'FFmpeg exited with status {code}'}")
        progress("Checking the new copy", 95)
        output = probe(ffprobe, cwd, candidate)
        converted = next((s for s in output["streams"] if s["codec_type"] == "video"), {})
        if (converted.get("codec_name"), converted.get("pix_fmt")) != ("hevc", pixel):
            raise ValueError("The new copy is not HEVC video as expected; the original was kept.")
        for key in ("width", "height"):
            if video.get(key) != converted.get(key):
                raise ValueError("The new copy's picture size changed; the original was kept.")
        count = lambda info, kind: sum(1 for s in info["streams"] if s["codec_type"] == kind)  # noqa: E731
        if any(count(original, kind) != count(output, kind) for kind in ("audio", "subtitle")):
            raise ValueError("The new copy lost a sound or subtitle track; the original was kept.")
        length = float(output["format"].get("duration") or 0)
        if length <= 0:
            raise ValueError("The new copy has no length; the original was kept.")
        try:
            run(ffmpeg, cwd, "-nostdin", "-v", "error", "-xerror", "-i", candidate, "-map", "0:v:0", "-map", "0:a?", "-f", "null", "-")
        except (RuntimeError, ValueError, subprocess.CalledProcessError):
            raise ValueError("The new copy still has errors, so the fault can't be fixed by re-encoding; the original was kept.") from None
        if fingerprint(source) != before:
            raise ValueError("source changed during processing")
        if os.path.realpath(target.parent) != str(target.parent) or Path(target.parent).is_symlink():
            raise ValueError(f"output folder changed during processing: {target.parent}")
        os.link(candidate, target)
    return length, claimed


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
    destination = Path(os.path.realpath(args.output_dir))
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
