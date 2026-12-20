import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
from string import Formatter
import subprocess
import sys

import encoder
import library_naming as naming
import media
import queue
import rename_chars
import rename_options
import rename_subtitles
import rename_tags
import site_config


def ffprobe():
    """(ffprobe, folder to run it in) from the shared FFmpeg lookup."""
    try:
        _, probe, cwd = encoder.ffmpeg_tools()
    except ValueError:
        raise ValueError("FFprobe was not found. Install FFmpeg, or add an Emby install folder in Settings.") from None
    return probe, cwd


def plan(source, title):
    if not (
        (library := site_config.library_of(source)) is not None and site_config.available(library[0])
        and not site_config.in_downloads(source)
        and source.suffix.lower() in naming.VIDEO_EXTENSIONS
        and os.access(source.parent, os.W_OK | os.X_OK)
        and not site_config.is_excluded(source)
    ):
        raise ValueError("Rename is available for writable library videos outside Downloads.")
    if naming.ignored(source.parent):
        raise ValueError("This directory is excluded from library renaming.")
    if naming.EXTRA_WORDS.search(source.stem) or any(p.name.casefold() in naming.EXTRA_FOLDERS for p in source.parents):
        raise ValueError("Samples and extras need separate review.")

    proposed = (naming.organized_movie_title(source) or naming.canonical_episode(source) or media.title(source))
    options = rename_options.saved()
    clean = rename_chars.clean(proposed if title is None else title, options["characters"])
    if not clean or clean in {".", ".."}:
        raise ValueError("Enter the movie or episode title.")
    episode = naming.EPISODE_NUMBER.search(source.stem.replace("_", " "))
    updated = naming.EPISODE_NUMBER.search(clean)
    if episode and (not updated or [int(n) if n else None for n in episode.groups()] !=
                    [int(n) if n else None for n in updated.groups()]):
        raise ValueError("Keep the original season and episode numbers in the title.")
    season = re.fullmatch(r"Season\s+(\d+)", source.parent.name, re.I)
    if season and (not updated or int(updated[1]) != int(season[1])):
        raise ValueError("The title must include an episode number that matches the season folder.")

    directory = source.parent
    siblings = [path for path in directory.iterdir() if path.is_file() and not path.is_symlink()]
    videos = [path for path in siblings if path.suffix.lower() in naming.VIDEO_EXTENSIONS]
    sidecars = [path for path in siblings if path.suffix.lower() in naming.SIDECAR_EXTENSIONS]
    owners, ambiguous = naming.sidecar_owners(videos, sidecars)
    if source in ambiguous:
        raise ValueError("A sidecar may belong to more than one video version.")
    before = naming.file_fingerprint(source)
    # The technical part the Rename page's template puts after the title (for example
    # " - [{resolution}-{videoCodec:hdr}-{audioCodec}-{bitrate}]"); FFprobe runs only if it has one.
    templates = rename_options.templates()
    technical = (rename_tags.tail(templates["tvshows"], {"episodeTitle"}) if episode
                 else rename_tags.tail(templates["movies"], {"title", "year"}))
    stem = clean
    if technical:
        fields = rename_tags.read(source, before[2], ffprobe())
        if any(not fields.get(f"{field}:{style}" if style else field)
               for _, field, style, _ in Formatter().parse(technical) if field):
            raise ValueError("A technical detail in the format could not be read from this file.")
        stem = rename_chars.clean(clean + rename_tags.render(technical, fields), options["characters"])
    if before != naming.file_fingerprint(source):
        raise ValueError("File changed while reading media metadata.")
    stem = rename_chars.fit(stem, source.suffix, os.pathconf(directory, "PC_NAME_MAX"),
                            options["characters"])
    target = directory / f"{stem}{source.suffix}"
    moves = [naming.Move(source, target, before)] if source != target else []
    for sidecar, prefix, tail in owners[source]:
        destination = directory / rename_subtitles.name(sidecar, target, prefix, tail, options["subtitles"])
        if sidecar != destination:
            moves.append(naming.Move(sidecar, destination, naming.file_fingerprint(sidecar)))
    if len({move.target for move in moves}) != len(moves):
        raise ValueError("Two files would receive the same name.")
    maximum = os.pathconf(directory, "PC_NAME_MAX")
    for move in moves:
        if len(os.fsencode(move.target.name)) > maximum:
            raise ValueError("The proposed name is too long.")
        if os.path.lexists(move.target):
            raise ValueError(f"Destination already exists: {move.target.name}")
    return clean, moves


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("preview", "apply"))
    parser.add_argument("path")
    parser.add_argument("fingerprint")
    parser.add_argument("--title")
    parser.add_argument("--approval")
    args = parser.parse_args()
    source = queue.checked_source(args.path, args.fingerprint)
    title, moves = plan(source, args.title)
    records = [[str(move.source), str(move.target), move.fingerprint] for move in moves]
    # The approval covers the names and which files (device and inode) are renamed, not their
    # timestamps: a permission change or a rewritten NFO between preview and apply doesn't matter.
    token = hashlib.sha256(json.dumps([[move[0], move[1], list(move[2][:2])] for move in records]).encode()).hexdigest()
    result = {"title": title, "moves": records, "approval": token}
    if args.operation == "apply":
        if token != args.approval or not moves:
            raise ValueError("The rename plan changed. Generate and review a new preview.")
        with closing(queue.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM jobs WHERE path = ? AND status IN (?, ?, ?)",
                          (str(source), *queue.ACTIVE)).fetchone():
                raise ValueError("Cancel this file’s queued or running encode before renaming it.")
            with naming.open_journal(source.parent, None) as journal:
                naming.write_journal(journal, records)
                naming.apply_group(moves, naming.no_replace_renamer())
                result["journal"] = Path(journal.name).stem
            # Listed under Recent renames on the Rename page, where it can be undone.
            result["undo"] = naming.remember_applied(journal.name, records, "file")
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f"Error: {error}")
