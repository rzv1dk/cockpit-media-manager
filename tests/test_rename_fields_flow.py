#!/usr/bin/python3
"""Rename with separate technical fields, end to end on tiny real videos: a scan builds names from
the template's own fields, brackets and separators; a template without technical fields never runs
FFprobe; the single-file Rename button adds the technical part of the saved template; and saved
settings from earlier versions ({technical} plus Technical tag options) load as separate fields."""
import contextlib
import importlib.util
import io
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
    import site_config  # noqa: E402
    import encoder  # noqa: E402

    films, shows = base / "Films", base / "Series"
    (films / "Example Film (2001)").mkdir(parents=True)
    (shows / "Example Show (2020)/Season 01").mkdir(parents=True)
    site_config._apply(site_config.parse({
        "libraries": [{"name": "Films", "type": "movies", "path": str(films)},
                      {"name": "Series", "type": "tvshows", "path": str(shows)}],
        "downloads": [], "excluded": []}))
    ffmpeg, _, cwd = encoder.ffmpeg_tools()

    def video(path, channels="2"):
        subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=10",
                        "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", "-c:v", "libx264", "-c:a", "aac",
                        "-ac", channels, "-y", str(path)], check=True, cwd=cwd)

    movie = films / "Example Film (2001)/Example.Film.2001.mkv"
    episode = shows / "Example Show (2020)/Season 01/Example Show (2020) - S01E02 - Pilot.mkv"
    video(movie, "6")
    video(episode)

    spec = importlib.util.spec_from_file_location("rename_formats", helpers / "rename-formats.py")
    rf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rf)
    spec = importlib.util.spec_from_file_location("naming_cli", helpers / "naming.py")
    single = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(single)
    import rename_options  # noqa: E402
    import rename_tags  # noqa: E402

    def call(request):
        with contextlib.redirect_stdout(io.StringIO()):
            return rf.main(request)

    templates = {"movies": "{title} ({year}) {{{resolution} {videoCodec} {audioCodec} {audioChannels}}}",
                 "tvshows": "{show} ({year}) - {episodeCode} - {episodeTitle} ({resolution}.{audioChannels})"}
    options = rename_options.defaults()

    # A scan names files from the template's own fields and layout.
    values = rf.metadata(movie, "movies", None, templates["movies"])
    moves = rf.group(movie, films, "movies", templates["movies"], values, probe=rf.ffprobe(), options=options)
    assert moves[0].target.name == "Example Film (2001) {720p AVC AAC 5.1}.mkv", moves[0].target.name
    values = rf.metadata(episode, "tvshows", None, templates["tvshows"])
    assert values["episodeTitle"] == "Pilot", values
    moves = rf.group(episode, shows, "tvshows", templates["tvshows"], values, probe=rf.ffprobe(), options=options)
    target = moves[0].target.name
    assert target in {"Example Show (2020) - S01E02 - Pilot (720p.1.0).mkv",
                      "Example Show (2020) - S01E02 - Pilot (720p.2.0).mkv"}, target

    # Read back after renaming, the technical part isn't taken for the episode title.
    renamed = episode.with_name(target)
    episode.rename(renamed)
    assert rf.metadata(renamed, "tvshows", None, templates["tvshows"])["episodeTitle"] == "Pilot"
    renamed.rename(episode)

    # No technical fields: FFprobe never runs.
    real_read = rename_tags.read
    rename_tags.read = lambda *args: (_ for _ in ()).throw(AssertionError("FFprobe ran"))
    try:
        values = rf.metadata(movie, "movies", None, "{title} ({year})")
        moves = rf.group(movie, films, "movies", "{title} ({year})", values, options=options)
        assert moves[0].target.name == "Example Film (2001).mkv"
    finally:
        rename_tags.read = real_read

    # Saved templates drive the single-file Rename button's technical part.
    call({"action": "save", "formats": templates, "options": {}})
    title, planned = single.plan(movie, None)
    assert title == "Example Film (2001)"
    assert planned[0].target.name == "Example Film (2001) {720p AVC AAC 5.1}.mkv", planned[0].target.name
    call({"action": "save", "formats": {"movies": "{title} ({year})", "tvshows": templates["tvshows"]}, "options": {}})
    title, planned = single.plan(movie, "Example Film (2001)")
    assert planned[0].target.name == "Example Film (2001).mkv", "no technical part when the template has none"

    # Settings saved by earlier versions: {technical} plus Technical tag options load as separate fields.
    state = Path(os.environ["HOME"]) / ".local/state/cockpit-media-rename/formats.json"
    state.write_text(json.dumps({"formats": {"movies": "{title} ({year}) - {technical}",
                                             "tvshows": "{show} ({year}) - {episodeCode} - {episodeTitle} - {technical}"},
                                 "options": {"technical": {"parts": ["resolution", "audioChannels"], "brackets": "()",
                                                           "separator": " ", "resolutionStyle": "4K"}}}))
    loaded = call({"action": "settings"})
    assert loaded["formats"]["movies"] == "{title} ({year}) - ({resolution:4K} {audioChannels})", loaded["formats"]
    assert "technical" not in loaded["options"]
    title, planned = single.plan(movie, "Example Film (2001)")
    assert planned[0].target.name == "Example Film (2001) - (720p 5.1).mkv", planned[0].target.name

print("Rename technical fields flow tests passed.")
