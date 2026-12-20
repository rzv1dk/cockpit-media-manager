#!/usr/bin/python3
"""Rename technical tag builder: the default options name the tag exactly as earlier versions
did (library_naming.technical), every option changes the tag as described, and bad options are
refused with a plain message. Runs offline with tiny test videos made by FFmpeg, and with canned
FFprobe output for HDR and audio formats FFmpeg can't easily make."""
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


def refused(raw, words):
    try:
        rename_tags.validate(raw)
    except ValueError as error:
        assert words in str(error), str(error)
        assert "\u2014" not in str(error)
        return
    raise AssertionError(f"accepted {raw}")


with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    os.environ["HOME"] = str(base / "home")
    os.environ["XDG_STATE_HOME"] = str(base / "home/.local/state")
    sys.path.insert(0, str(helpers))
    import encoder  # noqa: E402
    import library_naming as naming  # noqa: E402
    import rename_options  # noqa: E402
    import rename_tags  # noqa: E402

    ffmpeg, ffprobe, cwd = encoder.ffmpeg_tools()
    probe = (ffprobe, cwd)
    defaults = rename_tags.validate({})

    def video(name, size, vcodec, acodec, extra=(), seconds="1"):
        path = base / name
        subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc=size={size}:rate=10",
                        "-f", "lavfi", "-i", "sine=frequency=440", "-t", seconds, "-c:v", vcodec, "-c:a", acodec,
                        *extra, "-y", str(path)], check=True, cwd=cwd)
        return path

    def recognised(result, options):
        """Every tag made is recognised by matches() with the same options (so a later scan can
        tell it from an episode title)."""
        text = result[0]
        assert not text or rename_tags.matches(text, options), (text, options)
        return result

    def tag(path, options=None):
        options = rename_tags.validate(options or {})
        return recognised(rename_tags.tag(path, path.stat().st_size, probe, options), options)

    # Real files: SDR H.264, XviD with 5.1 AC3, 10-bit HEVC marked HDR10 (PQ) and HLG.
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

    # Some FFmpeg builds don't record the HDR transfer in a generated file. Then the real-file HDR
    # checks can't run here (the canned ffprobe output below still covers HDR detection).
    def transfer(path):
        import json, subprocess
        data = json.loads(subprocess.run([probe[0], "-v", "error", "-select_streams", "v:0", "-show_streams",
                                          "-of", "json", str(path)], cwd=probe[1], capture_output=True,
                                         text=True, check=True).stdout)
        return data["streams"][0].get("color_transfer")
    real_hdr = transfer(files["pq"]) == "smpte2084" and transfer(files["hlg"]) == "arib-std-b67"
    if not real_hdr:
        print("Note: this FFmpeg didn't mark the generated HDR files, so the real-file HDR checks are skipped.")

    # The defaults give exactly the tag earlier versions gave, SDR and HDR alike.
    for key, path in files.items():
        size = path.stat().st_size
        text, fields = rename_tags.tag(path, size, probe, defaults)
        assert text == naming.technical(path, size, probe), (key, text)
        assert fields["technical"] == text
        assert rename_tags.tag(path, size, probe, {})[0] == text, "options missing settings take the defaults"
        assert rename_options.validate({})["technical"] == defaults
    assert tag(files["avc"])[0].startswith("[1080p-AVC-AAC-") and tag(files["avc"])[0].endswith("Mbps]")
    assert tag(files["xvid"])[0].startswith("[240p-XviD-AC3-")
    if real_hdr:
        assert tag(files["pq"])[0].startswith("[2160p-HEVC HDR-AAC-"), tag(files["pq"])[0]
        assert tag(files["hlg"])[0].startswith("[720p-HEVC HLG-AAC-"), tag(files["hlg"])[0]

    # Fields: the old four as before, plus {hdr} ("SDR" without HDR) and {audioChannels}.
    assert rename_tags.FIELDS == {"technical", "resolution", "videoCodec", "audioCodec", "bitrate", "hdr", "audioChannels"}
    _, fields = tag(files["avc"])
    assert fields["resolution"] == "1080p" and fields["videoCodec"] == "AVC" and fields["audioCodec"] == "AAC"
    assert fields["hdr"] == "SDR" and fields["audioChannels"] == "1.0" and fields["bitrate"].endswith("Mbps")
    assert all(fields.values()), "no field is empty, so a template using any of them is not refused"
    _, fields = tag(files["xvid"])
    assert fields["audioChannels"] == "5.1" and fields["videoCodec"] == "XviD"
    if real_hdr:
        _, fields = tag(files["pq"])
        assert fields["hdr"] == "HDR10" and fields["videoCodec"] == "HEVC HDR"
        _, fields = tag(files["hlg"])
        assert fields["hdr"] == "HLG" and fields["videoCodec"] == "HEVC HLG"
    assert tag(files["eac3"])[1]["audioChannels"] == "2.0" and tag(files["eac3"])[1]["audioCodec"] == "EAC3"

    # Parts: choose and order.
    every = ["resolution", "hdr", "videoCodec", "audioCodec", "audioChannels", "bitrate"]
    if real_hdr:
        text, fields = tag(files["pq"], {"parts": every, "hdrStyle": "part"})
        assert text == f"[2160p-HDR10-HEVC-AAC-1.0-{fields['bitrate']}]", text
        assert fields["videoCodec"] == "HEVC", "the HDR type is not added to the codec when it is its own part"
    text, fields = tag(files["xvid"], {"parts": ["audioChannels", "audioCodec", "resolution"]})
    assert text == "[5.1-AC3-240p]", text
    # An SDR file has no HDR part in the tag, but {hdr} is still "SDR".
    text, fields = tag(files["avc"], {"parts": every, "hdrStyle": "part"})
    assert text == f"[1080p-AVC-AAC-1.0-{fields['bitrate']}]" and fields["hdr"] == "SDR", text
    # Nothing to show: an empty tag, so a template using {technical} is refused as unverified.
    assert tag(files["avc"], {"parts": ["hdr"], "hdrStyle": "part"})[0] == ""
    # HDR off: no HDR anywhere in the tag.
    if real_hdr:
        text, fields = tag(files["pq"], {"hdrStyle": "off"})
        assert text.startswith("[2160p-HEVC-AAC-") and fields["videoCodec"] == "HEVC" and fields["hdr"] == "HDR10"

    # Brackets and separators.
    parts = {"parts": ["resolution", "videoCodec", "audioCodec"]}
    expected = {("[]", "-"): "[1080p-AVC-AAC]", ("()", " "): "(1080p AVC AAC)", ("{}", "."): "{1080p.AVC.AAC}",
                ("", "_"): "1080p_AVC_AAC", ("[]", " - "): "[1080p - AVC - AAC]"}
    for (brackets, separator), want in expected.items():
        got = tag(files["avc"], {**parts, "brackets": brackets, "separator": separator})[0]
        assert got == want, (brackets, separator, got)

    # Resolution style: 4K only changes 2160p.
    text, fields = tag(files["pq"], {"resolutionStyle": "4K"})
    assert text.startswith("[4K-HEVC HDR-" if real_hdr else "[4K-HEVC-") and fields["resolution"] == "4K"
    assert tag(files["avc"], {"resolutionStyle": "4K"})[1]["resolution"] == "1080p"

    # Bitrate unit: whole kilobits per second.
    path = files["avc"]
    duration = float(json.loads(subprocess.run([ffprobe, "-v", "error", "-show_format", "-of", "json", str(path)],
                                               capture_output=True, text=True, check=True, cwd=cwd).stdout)["format"]["duration"])
    kbps = round(path.stat().st_size * 8 / duration / 1000)
    text, fields = tag(path, {"bitrateUnit": "kbps", "parts": ["bitrate"]})
    assert text == f"[{kbps}kbps]" and fields["bitrate"] == f"{kbps}kbps", (text, kbps)

    # Canned FFprobe output for Dolby Vision, HDR10+, DTS-HD MA, DTS:X, Atmos and channel layouts.
    real_run = subprocess.run

    def canned(video_stream, audio_streams):
        output = json.dumps({"streams": [{"codec_type": "video", **video_stream}, *audio_streams],
                             "format": {"duration": "100.0"}})

        def run(command, **kwargs):
            return subprocess.CompletedProcess(command, 0, output, "")
        return run

    def fake(video_stream, audio_streams, options=None):
        naming.subprocess.run = canned(video_stream, audio_streams)
        try:
            options = rename_tags.validate(options or {})
            return recognised(rename_tags.tag(Path("/nonexistent.mkv"), 2_000_000_000, ("ffprobe", None), options),
                              options)
        finally:
            naming.subprocess.run = real_run

    uhd = {"codec_name": "hevc", "width": 3840, "height": 1600, "color_transfer": "smpte2084"}
    dv = {**uhd, "side_data_list": [{"side_data_type": "DOVI configuration record"}]}
    hdr10plus = {**uhd, "side_data_list": [{"side_data_type": "HDR Dynamic Metadata SMPTE2094-40 (HDR10+)"}]}
    truehd = {"codec_type": "audio", "codec_name": "truehd", "profile": "Dolby TrueHD + Dolby Atmos",
              "channels": 8, "channel_layout": "7.1", "disposition": {"default": 1}}
    commentary = {"codec_type": "audio", "codec_name": "aac", "channels": 2, "channel_layout": "stereo",
                  "disposition": {"default": 0}}
    detailed = {"parts": every, "hdrStyle": "part", "audioDetail": True}
    # Defaults: plain codec, HDR from the transfer only, as earlier versions did.
    text, fields = fake(dv, [commentary, truehd])
    assert text == "[2160p-HEVC HDR-TrueHD-160.0Mbps]", text
    assert fields["hdr"] == "DV" and fields["audioChannels"] == "7.1", fields
    naming.subprocess.run = canned(dv, [commentary, truehd])
    try:
        assert naming.technical(Path("/x.mkv"), 2_000_000_000, ("ffprobe", None)) == text
    finally:
        naming.subprocess.run = real_run
    assert fake(dv, [commentary, truehd], detailed)[0] == "[2160p-DV-HEVC-TrueHD Atmos-7.1-160.0Mbps]"
    assert fake(hdr10plus, [truehd], detailed)[0] == "[2160p-HDR10+-HEVC-TrueHD Atmos-7.1-160.0Mbps]"
    eac3 = {"codec_type": "audio", "codec_name": "eac3", "profile": "Dolby Digital Plus + Dolby Atmos",
            "channels": 6, "channel_layout": "5.1(side)"}
    assert fake(uhd, [eac3], detailed)[0] == "[2160p-HDR10-HEVC-EAC3 Atmos-5.1-160.0Mbps]"
    assert fake(uhd, [eac3])[1]["audioCodec"] == "EAC3", "audio detail is off by default"
    for profile, label in (("DTS-HD MA", "DTS-HD MA"), ("DTS-HD MA + DTS:X", "DTS-X"), ("DTS-HD HRA", "DTS-HD HRA"),
                           ("DTS-ES", "DTS-ES"), ("DTS Express", "DTS"), ("DTS", "DTS")):
        dts = {"codec_type": "audio", "codec_name": "dts", "profile": profile, "channels": 6, "channel_layout": "5.1"}
        assert fake(uhd, [dts], detailed)[1]["audioCodec"] == label, profile
        assert fake(uhd, [dts])[1]["audioCodec"] == "DTS", profile
    hlg = {**uhd, "color_transfer": "arib-std-b67"}
    assert fake(hlg, [eac3], detailed)[1]["hdr"] == "HLG"
    sdr = {"codec_name": "h264", "width": 1920, "height": 800, "color_transfer": "bt709"}
    assert fake(sdr, [eac3], detailed)[0] == "[1080p-AVC-EAC3 Atmos-5.1-160.0Mbps]"
    # Channels: from the layout, else the count, else left out.
    for layout, channels, want in (("mono", 1, "1.0"), ("stereo", 2, "2.0"), ("quad", 4, "4.0"), ("6.1", 7, "6.1"),
                                   ("7.1(wide)", 8, "7.1"), ("", 6, "5.1"), ("", 8, "7.1"), ("", 3, "3.0"),
                                   ("unknown", 2, "2.0"), ("", None, "")):
        stream = {"codec_type": "audio", "codec_name": "aac", "channels": channels, "channel_layout": layout}
        text, fields = fake(sdr, [stream], {"parts": ["audioChannels", "audioCodec"]})
        assert fields["audioChannels"] == want, (layout, channels, fields["audioChannels"])
        assert text == (f"[{want}-AAC]" if want else "[AAC]"), text
    # The same probing errors as before.
    for video_stream, audio_streams in ((sdr, []), (sdr, [{**sdr, "codec_type": "video"}, commentary])):
        try:
            fake(video_stream, audio_streams)
        except ValueError as error:
            assert "one video stream" in str(error), error
        else:
            raise AssertionError("a file without audio, or with two videos, was accepted")

    # matches(): tags in the shape of the options, and nothing else.
    assert rename_tags.matches("[1080p-AVC-AAC-1.4Mbps]", {}) and rename_tags.matches("[2160p-HEVC HDR-TrueHD-60.2Mbps]", {})
    assert rename_tags.matches("[480p-XviD-MP3-0.9Mbps]", defaults | {"parts": defaults["parts"][:4]})
    for text in ("Episode Title", "[1080p-AVC-AAC]", "(1080p-AVC-AAC-1.4Mbps)", "[1080p AVC AAC 1.4Mbps]",
                 "[1080p-AVC-AAC-1400kbps]", "1080p-AVC-AAC-1.4Mbps", "[1080p-AVC-AAC-1.4Mbps] extra", ""):
        assert not rename_tags.matches(text, {}), text
    spaced = {"parts": every, "hdrStyle": "part", "brackets": "", "separator": " "}
    assert rename_tags.matches("1080p AVC AAC 1400kbps", spaced | {"bitrateUnit": "kbps"})
    assert rename_tags.matches("4K DV HEVC DTS-HD MA 7.1 60.2Mbps", spaced | {"resolutionStyle": "4K"})
    assert not rename_tags.matches("4K DV HEVC DTS-HD MA 7.1 60.2Mbps", spaced)
    assert rename_tags.matches("2160p HEVC DTS-X 60.2Mbps", spaced), "HDR and channels may be left out"
    assert not rename_tags.matches("The Long Night", spaced)
    assert rename_tags.matches("{HDR10+}", {"parts": ["hdr"], "hdrStyle": "part", "brackets": "{}"})
    assert not rename_tags.matches("{}", {"parts": ["hdr"], "hdrStyle": "part", "brackets": "{}"})

    # Validation: types, allowed values, no duplicates, at least one part, HDR style agrees with the parts.
    assert defaults == {"parts": ["resolution", "videoCodec", "audioCodec", "bitrate"], "hdrStyle": "codec",
                        "audioDetail": False, "resolutionStyle": "1080p", "bitrateUnit": "Mbps",
                        "brackets": "[]", "separator": "-"}
    assert rename_tags.validate(defaults) == defaults
    defaults["parts"].append("hdr")
    assert rename_tags.DEFAULTS["parts"] == ["resolution", "videoCodec", "audioCodec", "bitrate"], "defaults are copied"
    refused({"colour": "x"}, "Unknown technical tag option: colour.")
    refused({"parts": "resolution"}, "must be a list")
    refused({"parts": [1]}, "must be a list")
    refused({"parts": []}, "at least one part")
    refused({"parts": ["resolution", "fps"]}, "Unknown technical tag part: fps.")
    refused({"parts": ["resolution", "resolution"]}, "only be used once")
    refused({"hdrStyle": "suffix"}, "HDR style")
    refused({"hdrStyle": 1}, "HDR style")
    refused({"resolutionStyle": "2160p"}, "resolution style")
    refused({"bitrateUnit": "MB/s"}, "bitrate unit")
    refused({"brackets": "<>"}, "brackets")
    refused({"brackets": None}, "brackets")
    refused({"separator": "/"}, "separator")
    refused({"separator": "--"}, "separator")
    refused({"audioDetail": "yes"}, "audio detail")
    refused({"audioDetail": 1}, "audio detail")
    refused({"hdrStyle": "part"}, "Add HDR to the technical tag parts")
    refused({"parts": ["resolution", "hdr"]}, "set the HDR style to its own part")
    refused({"parts": ["hdr"], "hdrStyle": "off"}, "set the HDR style to its own part")
    for key, allowed in rename_tags.CHOICES.items():
        for value in allowed:
            options = {key: value, **({"parts": ["hdr"]} if (key, value) == ("hdrStyle", "part") else {})}
            assert rename_tags.validate(options)[key] == value
    try:
        rename_options.validate({"technical": {"parts": []}})
    except ValueError as error:
        assert "at least one part" in str(error)
    else:
        raise AssertionError("rename_options accepted an empty parts list")

    # rename-formats: the new fields are allowed in templates, and {hdr} works for SDR files.
    spec = importlib.util.spec_from_file_location("rename_formats", helpers / "rename-formats.py")
    formats = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(formats)
    assert {"hdr", "audioChannels"} <= formats.FIELDS["movies"] and {"hdr", "audioChannels"} <= formats.FIELDS["tvshows"]
    assert formats.fields("{title} {hdr} {audioChannels}", "movies") == {"title", "hdr", "audioChannels"}
    import site_config  # noqa: E402
    films = base / "Films"
    (films / "Example Film (2001)").mkdir(parents=True)
    site_config._apply(site_config.parse({"libraries": [{"name": "Films", "type": "movies", "path": str(films)}],
                                          "downloads": [], "excluded": []}))
    source = films / "Example Film (2001)/example.mkv"
    os.link(files["avc"], source)
    options = rename_options.validate({"technical": {"parts": ["resolution", "hdr", "audioChannels"], "hdrStyle": "part",
                                                     "brackets": "()", "separator": " "}})
    values = {"title": "Example Film", "year": "2001"}
    moves = formats.group(source, films, "movies", "{title} ({year}) {technical} {hdr}", values, probe=probe, options=options)
    assert moves[0].target.name == "Example Film (2001) (1080p 1.0) SDR.mkv", moves[0].target.name
    moves = formats.group(source, films, "movies", "{title} ({year}) - {technical}", values, probe=probe)
    assert moves[0].target.name == f"Example Film (2001) - {naming.technical(source, source.stat().st_size, probe)}.mkv"

print("rename tags: ok")
