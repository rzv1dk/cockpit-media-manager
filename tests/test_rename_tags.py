#!/usr/bin/python3
"""Rename technical fields: each detail is its own template field ({resolution}, {hdr},
{videoCodec}, {audioCodec}, {audioChannels}, {bitrate}) with optional styles; the default
template names files exactly as earlier versions' tag did; {technical} and earlier saved Technical
tag options convert to the separate fields; FFprobe runs only when a template uses one of them;
and names made earlier are recognised when read back. Runs offline with tiny test videos made by
FFmpeg, and with canned FFprobe output for HDR and audio formats FFmpeg can't easily make."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
helpers = root / "payload/libexec/cockpit-disk-usage-queue"
sys.dont_write_bytecode = True

with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    os.environ["HOME"] = str(base / "home")
    os.environ["XDG_STATE_HOME"] = str(base / "home/.local/state")
    sys.path.insert(0, str(helpers))
    import encoder  # noqa: E402
    import library_naming as naming  # noqa: E402
    import rename_options  # noqa: E402
    import rename_tags  # noqa: E402
    spec = importlib.util.spec_from_file_location("rename_formats", helpers / "rename-formats.py")
    rf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rf)

    ffmpeg, ffprobe, cwd = encoder.ffmpeg_tools()
    probe = (ffprobe, cwd)

    def video(name, size, vcodec, acodec, extra=(), seconds="1"):
        path = base / name
        subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc=size={size}:rate=10",
                        "-f", "lavfi", "-i", "sine=frequency=440", "-t", seconds, "-c:v", vcodec, "-c:a", acodec,
                        *extra, "-y", str(path)], check=True, cwd=cwd)
        return path

    def read(path):
        return rename_tags.read(path, path.stat().st_size, probe)

    files = {
        "avc": video("avc.mkv", "1920x1080", "libx264", "aac"),
        "xvid": video("xvid.avi", "320x240", "mpeg4", "ac3", ("-vtag", "XVID", "-ac", "6")),
        "eac3": video("eac3.mkv", "1280x720", "libx264", "eac3", ("-ac", "2")),
        "pq": video("pq.mkv", "3840x2160", "libx265", "aac",
                    ("-pix_fmt", "yuv420p10le", "-color_primaries", "bt2020", "-color_trc", "smpte2084",
                     "-colorspace", "bt2020nc",
                     "-x265-params", "log-level=error:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc"), "0.3"),
        "hlg": video("hlg.mkv", "1280x720", "libx265", "aac",
                     ("-pix_fmt", "yuv420p10le", "-color_primaries", "bt2020", "-color_trc", "arib-std-b67",
                      "-colorspace", "bt2020nc",
                      "-x265-params", "log-level=error:colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc"), "0.3"),
    }

    def transfer(path):
        data = json.loads(subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_streams",
                                          "-of", "json", str(path)], cwd=cwd, capture_output=True,
                                         text=True, check=True).stdout)
        return data["streams"][0].get("color_transfer")
    # Some FFmpeg builds don't record the HDR transfer in a generated file; the canned FFprobe
    # output below still covers HDR then.
    real_hdr = transfer(files["pq"]) == "smpte2084" and transfer(files["hlg"]) == "arib-std-b67"
    if not real_hdr:
        print("Note: this FFmpeg didn't mark the generated HDR files, so the real-file HDR checks are skipped.")

    # The default templates' technical part gives exactly the tag earlier versions gave.
    assert rename_options.TEMPLATES["movies"] == "{title} ({year}) - [{resolution}-{videoCodec:hdr}-{audioCodec}-{bitrate}]"
    for key, path in files.items():
        fields = read(path)
        earlier = naming.technical(path, path.stat().st_size, probe)
        assert rename_tags.render(rename_tags.LEGACY, fields) == earlier, (key, fields)
        assert fields["technical"] == earlier
    avc = read(files["avc"])
    assert avc["resolution"] == "1080p" and avc["videoCodec"] == "AVC" and avc["audioCodec"] == "AAC"
    assert avc["hdr"] == "SDR" and avc["audioChannels"] in {"1.0", "2.0"} and avc["bitrate"].endswith("Mbps")
    assert read(files["xvid"])["videoCodec"] == "XviD" and read(files["xvid"])["audioChannels"] == "5.1"
    if real_hdr:
        pq, hlg = read(files["pq"]), read(files["hlg"])
        assert pq["resolution"] == "2160p" and pq["resolution:4K"] == "4K" and pq["hdr"] == "HDR10"
        assert pq["videoCodec"] == "HEVC" and pq["videoCodec:hdr"] == "HEVC HDR"
        assert hlg["hdr"] == "HLG" and hlg["videoCodec:hdr"] == "HEVC HLG"
    assert avc["resolution:4K"] == "1080p", "only 2160p and 4320p change with the 4K style"

    # Bitrate in kbps.
    path = files["eac3"]
    duration = float(json.loads(subprocess.run([ffprobe, "-v", "error", "-show_format", "-of", "json", str(path)],
                                               capture_output=True, text=True, check=True, cwd=cwd).stdout)["format"]["duration"])
    kbps = round(path.stat().st_size * 8 / duration / 1000)
    assert read(path)["bitrate:kbps"] == f"{kbps}kbps"

    # Your own layout: separators and brackets are typed in the template.
    template = "{title} ({year}) {{{resolution:4K} {videoCodec} {hdr} {audioCodec}.{audioChannels}}}"
    rendered = rename_tags.render(template, {**avc, "title": "Example Film", "year": "2001"})
    assert rendered == f"Example Film (2001) {{1080p AVC SDR AAC.{avc['audioChannels']}}}", rendered

    # Canned FFprobe output for Dolby Vision, HDR10+, DTS-HD MA, DTS:X, Atmos and channel layouts.
    real_run = subprocess.run

    def fake(video_stream, audio_streams):
        output = json.dumps({"streams": [{"codec_type": "video", **video_stream}, *audio_streams],
                             "format": {"duration": "100.0"}})
        naming.subprocess.run = lambda command, **kwargs: subprocess.CompletedProcess(command, 0, output, "")
        try:
            return rename_tags.read(Path("/nonexistent.mkv"), 2_000_000_000, ("ffprobe", None))
        finally:
            naming.subprocess.run = real_run

    uhd = {"codec_name": "hevc", "width": 3840, "height": 1600, "color_transfer": "smpte2084"}
    dv = {**uhd, "side_data_list": [{"side_data_type": "DOVI configuration record"}]}
    hdr10plus = {**uhd, "side_data_list": [{"side_data_type": "HDR Dynamic Metadata SMPTE2094-40 (HDR10+)"}]}
    truehd = {"codec_type": "audio", "codec_name": "truehd", "profile": "Dolby TrueHD + Dolby Atmos",
              "channels": 8, "channel_layout": "7.1", "disposition": {"default": 1}}
    commentary = {"codec_type": "audio", "codec_name": "aac", "channels": 2, "channel_layout": "stereo",
                  "disposition": {"default": 0}}
    fields = fake(dv, [commentary, truehd])
    assert fields["technical"] == "[2160p-HEVC HDR-TrueHD-160.0Mbps]", fields["technical"]
    assert fields["hdr"] == "DV" and fields["audioChannels"] == "7.1"
    assert fields["audioCodec"] == "TrueHD" and fields["audioCodec:detail"] == "TrueHD Atmos"
    full = "[{resolution:4K}-{hdr}-{videoCodec}-{audioCodec:detail}-{audioChannels}-{bitrate}]"
    assert rename_tags.render(full, fields) == "[4K-DV-HEVC-TrueHD Atmos-7.1-160.0Mbps]"
    assert rename_tags.render(full, fake(hdr10plus, [truehd])) == "[4K-HDR10+-HEVC-TrueHD Atmos-7.1-160.0Mbps]"
    eac3 = {"codec_type": "audio", "codec_name": "eac3", "profile": "Dolby Digital Plus + Dolby Atmos",
            "channels": 6, "channel_layout": "5.1(side)"}
    assert fake(uhd, [eac3])["audioCodec:detail"] == "EAC3 Atmos" and fake(uhd, [eac3])["audioChannels"] == "5.1"
    for profile, label in (("DTS-HD MA", "DTS-HD MA"), ("DTS-HD MA + DTS:X", "DTS-X"), ("DTS-HD HRA", "DTS-HD HRA"),
                           ("DTS-ES", "DTS-ES"), ("DTS Express", "DTS"), ("DTS", "DTS")):
        dts = {"codec_type": "audio", "codec_name": "dts", "profile": profile, "channels": 6}
        assert fake(uhd, [dts])["audioCodec:detail"] == label, profile
        assert fake(uhd, [dts])["audioCodec"] == "DTS"
    for layout, channels, expected in (("5.1(side)", 6, "5.1"), ("stereo", 2, "2.0"), ("mono", 1, "1.0"),
                                       ("", 8, "7.1"), ("", 3, "3.0"), ("7.1(wide)", 8, "7.1")):
        stream = {"codec_type": "audio", "codec_name": "aac", "channels": channels, "channel_layout": layout}
        assert fake(uhd, [stream])["audioChannels"] == expected, (layout, channels)
    assert fake({**uhd, "height": 4320, "width": 7680}, [eac3])["resolution:4K"] == "8K"

    # Template checks: styles only where a field has them, and plain messages.
    def refused(template, kind, words):
        try:
            rf.fields(template, kind)
        except ValueError as error:
            assert words in str(error), str(error)
            assert "\u2014" not in str(error)
            return
        raise AssertionError(f"accepted {template}")
    assert rf.fields("{title} ({year}) - [{resolution:4K}-{videoCodec:hdr}-{audioCodec:detail}-{bitrate:kbps}]",
                     "movies") >= {"resolution", "videoCodec", "audioCodec", "bitrate"}
    assert rf.fields("{title} ({year})", "movies") & rf.TECHNICAL == set(), "no technical fields, no FFprobe"
    refused("{title} {resolution:8K}", "movies", "{resolution:4K}")
    refused("{title} {hdr:full}", "movies", "no styles")
    refused("{title:upper}", "movies", "Unsupported format field: {title}")
    refused("{title} {technical:x}", "movies", "Unsupported")

    # {technical} and earlier saved Technical tag options convert to the separate fields.
    assert rename_tags.migrate("{title} ({year}) - {technical}") == rename_options.TEMPLATES["movies"]
    assert rename_tags.migrate("{show} - {technical} {{x}}") == "{show} - " + rename_tags.LEGACY + " {{x}}"
    earlier = {"parts": ["resolution", "hdr", "videoCodec", "audioCodec", "audioChannels", "bitrate"],
               "hdrStyle": "part", "audioDetail": True, "resolutionStyle": "4K", "bitrateUnit": "kbps",
               "brackets": "()", "separator": " "}
    assert rename_tags.expand(earlier) == "({resolution:4K} {hdr} {videoCodec} {audioCodec:detail} {audioChannels} {bitrate:kbps})"
    assert rename_tags.expand({"brackets": "{}", "separator": "_"}) == \
        "{{{resolution}_{videoCodec:hdr}_{audioCodec}_{bitrate}}}"
    assert rename_tags.expand({"hdrStyle": "off"}) == "[{resolution}-{videoCodec}-{audioCodec}-{bitrate}]"
    assert rename_tags.expand(None) == rename_tags.LEGACY
    converted = rename_options.templates({"movies": "{title} ({year}) - {technical}"}, {"technical": earlier})
    assert converted["movies"] == "{title} ({year}) - " + rename_tags.expand(earlier)
    assert converted["tvshows"] == rename_options.TEMPLATES["tvshows"], "missing templates take the defaults"
    assert rf.fields(converted["movies"], "movies")
    # Saved settings from earlier versions (with a technical section) still load.
    assert set(rename_options.validate({"technical": earlier})) == {"characters", "subtitles", "folders"}

    # Reading names back: the technical part after the episode title isn't taken for its words.
    tv = rename_options.TEMPLATES["tvshows"]
    assert rf.strip_tag(" - Pilot - [1080p-AVC-AAC-1.4Mbps]", tv) == " - Pilot"
    custom = "{show} ({year}) - {episodeCode} - {episodeTitle} ({resolution:4K} {videoCodec} {audioChannels})"
    assert rf.strip_tag(" - Pilot (4K HEVC 5.1)", custom) == " - Pilot"
    assert rf.strip_tag(" - Pilot (Part 2)", custom) == " - Pilot (Part 2)", "only technical-looking text is taken off"
    assert rf.strip_tag(" - Pilot", "{show} - {episodeCode} - {episodeTitle}") == " - Pilot"
    # The technical part that follows the title, for the per-file Rename.
    assert rename_tags.tail(rename_options.TEMPLATES["movies"], {"title", "year"}) == " - " + rename_tags.LEGACY
    assert rename_tags.tail(tv, {"episodeTitle"}) == " - " + rename_tags.LEGACY
    assert rename_tags.tail("{title} ({year})", {"title", "year"}) == ""

print("Rename technical field tests passed.")
