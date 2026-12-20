"""Scan and apply filename templates for the Cockpit Rename tab."""

from collections import Counter
from contextlib import closing, redirect_stderr, redirect_stdout
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import stat
from string import Formatter
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import encoder
import library_naming as naming
import rename_options
import rename_chars
import rename_folders
import rename_subtitles
import rename_tags
import file_dates
import queue
import site_config


STATE = Path.home() / ".local/state/cockpit-media-rename"
SETTINGS = STATE / "formats.json"
PREVIEW = STATE / "preview.json"
DEFAULTS = rename_options.TEMPLATES
TECHNICAL = set(rename_tags.FIELDS)
COMMON = TECHNICAL | {"year"}
FIELDS = {
    "movies": COMMON | {"title"},
    "tvshows": COMMON | {"show", "season", "episode", "episodeCode", "episodeTitle"},
}
TITLE_YEAR = re.compile(r"(.+) \((\d{4})\)")
EPISODE = re.compile(r"(.+) \((\d{4})\) - (S(\d+)E(\d+)(?:-E\d+)?) - (.+)", re.I)


def emit(data):
    print(json.dumps(data), flush=True)


def read(path, default=None):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def write(path, value):
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode="w", dir=STATE, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(value, handle)
            handle.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def fields(template, kind):
    if not isinstance(template, str) or len(template) > 300 or not template.strip():
        raise ValueError("Enter a filename format of 1–300 characters.")
    tokens = set()
    for literal, field, spec, conversion in Formatter().parse(template):
        if re.search(r'[/\\:*?"<>|\x00-\x1f]', literal):
            raise ValueError("Use a filename format without directory separators or reserved characters.")
        if field is not None:
            if field not in FIELDS[kind] or conversion or (spec and field not in TECHNICAL):
                raise ValueError(f"Unsupported format field: {{{field}}}.")
            rename_tags.check(field, spec)
            tokens.add(field)
    required = {"title"} if kind == "movies" else {"show"}
    if not required <= tokens or (kind == "tvshows" and
                                  "episodeCode" not in tokens and not {"season", "episode"} <= tokens):
        raise ValueError("Movies need {title}. TV needs {show} and {episodeCode} (or both {season} and {episode}).")
    return tokens


def formats(request):
    values = request.get("formats")
    if not isinstance(values, dict):
        raise ValueError("Enter both filename formats.")
    result = {kind: values.get(kind) for kind in DEFAULTS}
    for kind, template in result.items():
        fields(template, kind)
    return result


def validate_source(source, root):
    if (not site_config.available(root) or not source.is_relative_to(root) or site_config.in_downloads(source)
            or source.resolve(strict=True) != source or naming.ignored(source.parent)
            or site_config.is_excluded(source)
            or source.suffix.lower() not in naming.VIDEO_EXTENSIONS
            or not os.access(source.parent, os.W_OK | os.X_OK)):
        raise ValueError("File is outside a writable movie or TV library, or is excluded.")
    if naming.EXTRA_WORDS.search(source.stem) or any(p.name.casefold() in naming.EXTRA_FOLDERS for p in source.parents):
        raise ValueError("Samples and extras need separate review.")


def technical_end(template):
    """A regular expression for what template puts after the episode title (its technical fields
    and the text around them), or None when it puts no technical fields there."""
    piece = rename_tags.tail(template or "", {"episodeTitle"})
    return rename_tags.pattern(piece) if piece else None


def strip_tag(text, template=None):
    """text without the technical details at its end: the earlier default tag, or what template
    puts after the episode title (so they aren't read back as part of the episode title)."""
    head, _, last = text.rpartition(" - ")
    if head and naming.DEFAULT_TAG.fullmatch(last):
        return head
    end = technical_end(template)
    if end and (match := re.fullmatch(f"(.+?){end}", text)):
        return match[1]
    return text


def emby_clean(text):
    """Emby titles keep their characters here; the character rules clean the finished name."""
    return " ".join(text.split()).rstrip(".")


def metadata(source, kind, emby_name, template=None):
    if kind == "movies":
        candidate = emby_name
        if not candidate:
            folder = source.parent.name
            words = naming.title_words(folder)
            if TITLE_YEAR.fullmatch(folder) and naming.title_words(source.stem)[:len(words)] == words:
                candidate = folder
        match = TITLE_YEAR.fullmatch(naming.naming_title(source, candidate))
        if not match:
            raise ValueError("Could not verify the movie title and year.")
        return {"title": match[1], "year": match[2]}

    candidate = emby_name or naming.canonical_episode(source)
    if not candidate:
        # A standard show/season layout can verify the numbering independently
        # of the filename's title. Only use an episode title when explicit.
        season_folder = naming.SEASON_FOLDER.fullmatch(source.parent.name)
        show = TITLE_YEAR.fullmatch(source.parent.parent.name)
        number = naming.EPISODE_NUMBER.search(source.stem.replace("_", " "))
        if season_folder and show and number and int(number[1]) == int(season_folder[1]):
            code = f"S{int(number[1]):02d}E{int(number[2]):02d}"
            if number[3]:
                code += f"-E{int(number[3]):02d}"
            tail = re.fullmatch(r"\s+-\s+(.+)", strip_tag(source.stem[number.end():], template))
            return {"show": show[1], "year": show[2],
                    "episodeCode": code, "season": f"{int(number[1]):02d}", "episode": f"{int(number[2]):02d}",
                    "episodeTitle": tail[1] if tail else None}
    match = EPISODE.fullmatch(naming.naming_title(source, candidate))
    if not match:
        raise ValueError("Could not verify the show and episode.")
    return {"show": match[1], "year": match[2], "episodeCode": match[3],
            "season": f"{int(match[4]):02d}", "episode": f"{int(match[5]):02d}", "episodeTitle": match[6]}


def ffprobe():
    """(ffprobe, folder to run it in) from the shared FFmpeg lookup."""
    try:
        _, probe, cwd = encoder.ffmpeg_tools()
    except ValueError:
        raise ValueError("FFprobe was not found. Install FFmpeg, or add an Emby install folder in Settings.") from None
    return probe, cwd


def group(source, root, kind, template, values, ownership=None, probe=None, options=None):
    options = rename_options.defaults() if options is None else options
    validate_source(source, root)
    tokens = fields(template, kind)
    if kind == "tvshows" and "-E" in values["episodeCode"] and "episodeCode" not in tokens:
        raise ValueError("Use {episodeCode} to preserve both episode numbers in a multi-episode file.")
    before = naming.file_fingerprint(source)
    if tokens & TECHNICAL:
        # FFprobe runs only for templates that use technical fields.
        values = {**values, **rename_tags.read(source, before[2], probe or ffprobe())}
    if any(not values.get(field) for field in tokens):
        raise ValueError("A metadata field required by this format could not be verified.")
    if before != naming.file_fingerprint(source):
        raise ValueError("File changed during the scan.")
    def clean(text):
        return rename_chars.clean(text, options["characters"])

    name = clean(rename_tags.render(template, values))
    if not name or name.startswith("."):
        raise ValueError("The format produced an empty or hidden filename.")
    folder = rename_folders.target_folder(source, root, kind, values, options["folders"], clean)
    maximum = os.pathconf(source.parent, "PC_NAME_MAX")
    name = rename_chars.fit(name, source.suffix, maximum, options["characters"])
    target = folder / (name + source.suffix)
    if ownership is None:
        siblings = [p for p in source.parent.iterdir() if not p.is_symlink() and p.is_file()]
        ownership = naming.sidecar_owners(
            [p for p in siblings if p.suffix.lower() in naming.VIDEO_EXTENSIONS],
            [p for p in siblings if p.suffix.lower() in naming.SIDECAR_EXTENSIONS],
        )
    owners, ambiguous = ownership
    if source in ambiguous:
        raise ValueError("A sidecar may belong to more than one video.")
    moves = [naming.Move(source, target, before)] if source != target else []
    for sidecar, prefix, tail in owners[source]:
        destination = folder / rename_subtitles.name(sidecar, target, prefix, tail, options["subtitles"])
        if sidecar != destination:
            moves.append(naming.Move(sidecar, destination, naming.file_fingerprint(sidecar)))
    if len({move.target for move in moves}) != len(moves):
        raise ValueError("Multiple files would receive the same name.")
    for move in moves:
        if len(os.fsencode(move.target.name)) > maximum or os.path.lexists(move.target):
            raise ValueError("A proposed name is too long or already exists in this folder.")
    return moves


def records(moves):
    return [[str(move.source), str(move.target), list(move.fingerprint)] for move in moves]


def reconcile(reviewed, moves):
    """Check a fresh plan against the one reviewed. The reviewed names are what counts: a file's
    permissions, owner, timestamps or a rewritten sidecar (Emby refreshing an NFO, say) don't stop
    the rename. Each reviewed file still there must be the same file (device and inode) going to
    the same name. A sidecar added since the scan follows its video, and a reviewed file that has
    gone is skipped; the returned note says so. Returns the moves to apply and that note."""
    fresh = {str(move.source): move for move in moves}
    gone = []
    for source, target, fingerprint in reviewed:
        name = Path(source).name
        move = fresh.get(source)
        if move is None:
            if os.path.lexists(source):
                raise ValueError(f"{name} would no longer be renamed with this video. Scan again.")
            gone.append(name)
        elif str(move.target) != target:
            raise ValueError(f"{name} would now be named {move.target.name}, not {Path(target).name} as previewed. Scan again.")
        elif list(move.fingerprint[:2]) != list(fingerprint[:2]):
            raise ValueError(f"{name} was replaced by another file since the scan. Scan again.")
    if not moves:
        raise ValueError("Nothing to rename: the files are gone or already have these names. Scan again.")
    known = {move[0] for move in reviewed}
    added = [move.source.name for move in moves if str(move.source) not in known]
    parts = []
    if added:
        parts.append(f"Also renamed {len(added)} {'file' if len(added) == 1 else 'files'} added since the scan: {', '.join(added)}.")
    if gone:
        parts.append(f"{len(gone)} {'file' if len(gone) == 1 else 'files'} in the preview had gone: {', '.join(gone)}.")
    return moves, " ".join(parts)


def scan(request):
    templates = formats(request)
    options = rename_options.validate(request.get("options"))
    earliest = file_dates.since(file_dates.days(request.get("added")))
    selection = request.get("libraries")
    roots = {str(folder): (folder, kind) for folder, kind, _ in site_config.LIBRARIES if site_config.available(folder)}
    if (not isinstance(selection, list) or not selection
            or any(not isinstance(item, str) or item not in roots for item in selection)):
        raise ValueError("Select at least one movie or TV library.")
    scope = request.get("scope")
    if scope:
        scope = Path(scope)
        if (not scope.is_absolute() or scope.resolve(strict=True) != scope or not scope.is_dir()
                or not any(scope.is_relative_to(roots[selected][0]) for selected in selection)
                or site_config.is_excluded(scope) or site_config.in_downloads(scope)):
            raise ValueError("Choose a real folder inside one of the selected libraries.")
    inventories = []
    skipped = Counter()
    for selected in dict.fromkeys(selection):
        root, kind = roots[selected]
        if scope and not scope.is_relative_to(root):
            continue
        if not site_config.available(root) or naming.ignored(root):
            skipped[f"Unavailable or excluded library: {root}"] += 1
            continue
        # The maintained inventory reports ignored subtrees to stdout; keep the
        # Cockpit stream JSON-only without buffering those messages.
        try:
            with open(os.devnull, "w") as quiet, redirect_stdout(quiet):
                inventories.extend((root, kind, videos, sidecars) for videos, sidecars in naming.inventory(scope or root))
        except OSError:
            skipped[f"Part of this library could not be read: {root}"] += 1
    older = 0
    if earliest is not None:
        # Only videos added in the chosen range are checked; their sidecars stay in the inventory
        # so subtitles and artwork still move with them.
        recent = []
        for root, kind, videos, sidecars in inventories:
            kept = []
            for source in videos:
                try:
                    wanted = file_dates.recent(source, earliest)
                except OSError:
                    skipped["File could not be read or probed."] += 1
                    continue
                if wanted:
                    kept.append(source)
                else:
                    older += 1
            recent.append((root, kind, kept, sidecars))
        inventories = recent
    total = sum(len(videos) for _, _, videos, _ in inventories)
    names = {}
    config = read(SETTINGS, {})
    token = config.get("embyKey")
    if token and config.get("embyUrl"):
        wanted = {source for _, _, videos, _ in inventories for source in videos}
        emit({"progress": "Loading matching titles and episode details from Emby…"})
        mappings = [(Path(local), Path(remote)) for remote, local in naming.PATH_MAP]
        tv_end = technical_end(templates["tvshows"])
        try:
            names = naming.emby_names(list(naming.emby_items(config["embyUrl"], token)), wanted, mappings,
                                      clean=emby_clean,
                                      is_tag=lambda tail: bool(naming.DEFAULT_TAG.fullmatch(tail)
                                                               or (tv_end and re.fullmatch(tv_end, " - " + tail))))
        except (OSError, RuntimeError, ValueError):
            raise ValueError("Could not read Emby metadata. Check the Emby connection in Settings.") from None
    # Look FFprobe up once, and stop with a clear message rather than skipping every video.
    probe = ffprobe() if any(fields(templates[kind], kind) & TECHNICAL for _, kind, _, _ in inventories) else None
    candidates = []
    checked = 0
    for root, kind, videos, sidecars in inventories:
        ownership = naming.sidecar_owners(videos, sidecars)
        for source in videos:
            checked += 1
            if checked == 1 or checked % 10 == 0:
                emit({"progress": f"Checking {checked:,} of {total:,} videos · {len(candidates):,} proposed changes"})
            try:
                values = metadata(source, kind, names.get(source), templates[kind])
                moves = group(source, root, kind, templates[kind], values, ownership, probe, options)
                if moves:
                    candidates.append({"source": str(source), "root": str(root), "kind": kind,
                                       "values": values, "moves": records(moves),
                                       "folder": rename_folders.describe(source, moves, root)})
            except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as error:
                reason = str(error) if isinstance(error, ValueError) else "File could not be read or probed."
                skipped[reason] += 1
    destinations = Counter(move[1] for item in candidates for move in item["moves"])
    unique = []
    for item in candidates:
        if any(destinations[move[1]] > 1 for move in item["moves"]):
            skipped["Two videos or sidecars would receive the same name."] += 1
        else:
            unique.append(item)
    candidates = unique
    # A folder that every proposed move leaves is removed once it is empty (with tidy on).
    leaving = {Path(move[0]) for item in candidates for move in item["moves"]}
    preview = {}
    visible = []
    for item in candidates:
        folder = item.pop("folder")
        if folder and options["folders"]["tidy"] and folder["from"]:
            old = Path(item["source"]).parent
            if rename_folders.leaves_empty(old, leaving):
                folder["removes"] = folder["from"]
            else:
                folder["notes"].append(f"Other files in {folder['from']} stay there, so it is kept.")
        identity = secrets.token_hex(12)
        preview[identity] = item
        visible.append({"id": identity, "source": item["source"],
                        "moves": [move[:2] for move in item["moves"]], "folder": folder})
    revision = secrets.token_hex(12)
    write(PREVIEW, {"revision": revision, "formats": templates, "options": options, "entries": preview})
    return {"revision": revision, "checked": checked, "older": older, "added": file_dates.days(request.get("added")),
            "entries": visible, "skipped": dict(skipped)}


def apply(request):
    preview = read(PREVIEW, {})
    selected = request.get("ids")
    if (not isinstance(selected, list) or not 1 <= len(selected) <= 50
            or request.get("revision") != preview.get("revision")
            or any(not isinstance(item, str) or item not in preview["entries"] for item in selected)):
        raise ValueError("Select up to 50 entries from the current preview.")
    outcomes = []
    rename = naming.no_replace_renamer()
    probe = ffprobe() if any(fields(template, kind) & TECHNICAL
                             for kind, template in preview["formats"].items()) else None
    for identity in dict.fromkeys(selected):
        item = preview["entries"][identity]
        try:
            source, root, kind = Path(item["source"]), Path(item["root"]), item["kind"]
            if kind not in DEFAULTS or (root, kind) not in {(folder, k) for folder, k, _ in site_config.LIBRARIES}:
                raise ValueError("Invalid library scope.")
            with closing(queue.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM jobs WHERE path = ? AND status IN (?, ?, ?)",
                              (str(source), *queue.ACTIVE)).fetchone():
                    raise ValueError("This video has an active or queued encode.")
                options = rename_options.validate(preview.get("options"))
                moves = group(source, root, kind, preview["formats"][kind], item["values"], probe=probe,
                              options=options)
                moves, note = reconcile(item["moves"], moves)
                if any(move.source.parent != move.target.parent for move in moves):
                    # Moving into another folder: journal version 4 records the folders made and removed.
                    with naming.open_journal(root, None, version=naming.RELOCATE) as journal:
                        naming.apply_relocation(journal, moves, root, rename, options["folders"]["tidy"])
                else:
                    with naming.open_journal(source.parent, None) as journal:
                        naming.write_journal(journal, records(moves))
                        naming.apply_group(moves, rename)
                outcome = {"id": identity, "journal": Path(journal.name).stem,
                           "moves": [move[:2] for move in records(moves)],
                           "undo": naming.remember_applied(journal.name, records(moves), "batch")}
                if note:
                    outcome["note"] = note
                outcomes.append(outcome)
        except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as error:
            outcomes.append({"id": identity, "error": str(error)})
    return {"outcomes": outcomes}


def recent():
    """Applied renames, newest first, and whether each can still be undone here."""
    rows = []
    for row in reversed(naming.applied_renames()[-50:]):
        moves = [move[:2] for move in row.get("moves", []) if isinstance(move, list) and len(move) >= 2]
        status = row.get("status") if row.get("status") in ("applied", "undone") else "applied"
        if status == "applied" and not (naming.journal_folder() / f"{row['id']}.jsonl").is_file():
            status = "unavailable"
        rows.append({"id": row["id"], "at": row.get("at"), "origin": row.get("origin", "batch"),
                     "status": status, "undoneAt": row.get("undoneAt"), "moves": moves})
    return {"renames": rows}


def undo_problem(lines):
    """A plain reason from library_naming.undo's BLOCKED report."""
    text = " ".join(lines)
    name = lambda: Path(text.rsplit(": ", 1)[-1].strip("'\"")).name  # noqa: E731
    if "original path is occupied" in text:
        reason = f"another file now has the previous name {name()}"
    elif "renamed file changed" in text or "file changed since" in text:
        reason = f"{name()} was changed, moved or replaced after the rename"
    elif "now holds other files" in text:
        reason = (f"a folder this rename created now holds other files, such as {name()}. "
                  "Undo later renames into that folder first")
    elif "created folder was replaced" in text:
        reason = "a folder this rename created was replaced"
    elif "No such file or directory" in text:
        reason = "a renamed file is no longer there"
    elif "excluded" in text:
        reason = "the folder is now excluded from renaming"
    else:
        reason = text.split(": ", 1)[-1] if text else "a file could not be checked"
    return f"Undo was refused because {reason}. Nothing was changed."


def undo(request):
    ident = request.get("id")
    if not isinstance(ident, str) or not naming.JOURNAL_ID.fullmatch(ident):
        raise ValueError("Choose a rename from Recent renames.")
    entry = next((row for row in naming.applied_renames() if row["id"] == ident), None)
    if entry is None:
        raise ValueError("This rename is not in Recent renames.")
    if entry.get("status") == "undone":
        raise ValueError("This rename was already undone.")
    journal = naming.journal_folder() / f"{ident}.jsonl"
    try:
        info = journal.lstat()
    except FileNotFoundError:
        raise ValueError("The undo record for this rename no longer exists.") from None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("The undo record for this rename is not a regular file.")
    paths = [Path(path) for move in entry.get("moves", []) for path in move[:2]]
    if not paths:
        raise ValueError("These files are no longer in an available library.")
    # The journal names its own root, and undo moves files anywhere below it: that root must be in a
    # library too, so an altered journal can't move files outside the libraries set in Settings.
    try:
        with journal.open() as handle:
            journal_root = json.loads(handle.readline(65536))["root"]
        paths.append(Path(journal_root))
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError("The undo record for this rename could not be read.") from None
    if any(not path.is_absolute() or ".." in path.parts
                        or site_config.library_of(path) is None or not site_config.available(site_config.library_of(path)[0])
                        or site_config.in_downloads(path) for path in paths):
        raise ValueError("These files are no longer in an available library.")
    output, problems = io.StringIO(), io.StringIO()
    with closing(queue.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute(f"SELECT 1 FROM jobs WHERE path IN ({','.join('?' * len(paths))}) AND status IN (?, ?, ?)",
                      (*map(str, paths), *queue.ACTIVE)).fetchone():
            raise ValueError("Cancel the queued or running encode for this video before undoing its rename.")
        try:
            with redirect_stdout(output), redirect_stderr(problems):
                naming.undo(journal, True)
        except BlockingIOError:
            raise ValueError("This rename is still being applied. Try again in a moment.") from None
        except ValueError as error:
            if "root unavailable" in str(error):
                raise ValueError("The folder that held these files is no longer available.") from None
            raise ValueError(f"The undo record could not be used: {error}.") from None
        except RuntimeError:
            raise RuntimeError("Undo stopped part way and could not put every file back. "
                               "Check the folder before renaming anything else: " + str(paths[0].parent)) from None
    blocked = [line for line in problems.getvalue().splitlines() if line.startswith("BLOCKED ")]
    if blocked:
        raise ValueError(undo_problem(blocked))
    restored = sum(line.startswith("RESTORED ") for line in output.getvalue().splitlines())

    def mark(records):
        for row in records:
            if row["id"] == ident:
                row.update(status="undone", undoneAt=int(time.time()))
    naming.applied_renames(mark)
    return {"id": ident, "restored": restored}


def emby_url(value):
    error = "Enter an HTTP or HTTPS Emby URL without credentials, a query or a fragment."
    if not isinstance(value, str) or len(value) > 1000 or re.search(r"[^\x21-\x7e]|[\\?#@]", value):
        raise ValueError(error)
    parsed = urlsplit(value)
    try:
        port = parsed.port
    except ValueError:
        raise ValueError(error) from None
    if parsed.scheme not in ("http", "https") or not parsed.hostname or port == 0:
        raise ValueError(error)
    return value.rstrip("/")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def emby_get(server, key, endpoint, limit, error):
    """GET a JSON document from Emby with the API key, without redirects or proxies."""
    base = server.rstrip("/")
    if not base.endswith("/emby"):
        base += "/emby"
    request = Request(f"{base}/{endpoint}", headers={"X-Emby-Token": key, "Accept": "application/json"})
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(request, timeout=20) as response:
            body = response.read(limit + 1)
        if len(body) > limit:
            raise ValueError("Emby returned too much data.")
        return json.loads(body)
    except (OSError, ValueError):
        raise ValueError(error) from None


def emby_info(server, key):
    """Emby's version and server name; proves the URL and API key work. Read-only."""
    data = emby_get(server, key, "System/Info", 256 * 1024, "Emby did not answer at this URL with this API key.")
    version = data.get("Version") if isinstance(data, dict) else None
    if not isinstance(version, str) or not re.fullmatch(r"\d+(?:\.\d+){1,3}", version):
        raise ValueError("The URL answered, but not like an Emby server.")
    name = data.get("ServerName")
    return version, name[:80] if isinstance(name, str) else ""


def emby_libraries(server, key):
    """Read Emby's libraries (name, type and folders as Emby sees them). Read-only."""
    data = emby_get(server, key, "Library/VirtualFolders", 4 * 1024 * 1024,
                    "Emby did not return its libraries. Check the Emby connection.")
    if not isinstance(data, list):
        raise ValueError("Emby returned an unexpected library list.")
    libraries = []
    for item in data[:200]:
        if not isinstance(item, dict):
            continue
        locations = [loc for loc in item.get("Locations") or [] if isinstance(loc, str) and loc.startswith("/")][:50]
        kind = item.get("CollectionType")
        ident = str(item.get("ItemId") or item.get("Guid") or "")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", ident):
            ident = hashlib.sha256(str(item.get("Name") or "").encode()).hexdigest()[:16]
        libraries.append({"id": ident, "name": str(item.get("Name") or "Library")[:60],
                          "type": kind if kind in ("movies", "tvshows") else (kind or "mixed"),
                          "locations": locations})
    return libraries


def emby_connection(action, request):
    saved = read(SETTINGS, {})
    if action == "emby-settings":
        return {"server": saved.get("embyUrl") or "", "key": bool(saved.get("embyKey") and saved.get("embyUrl"))}
    if action == "emby-libraries":
        if not saved.get("embyKey") or not saved.get("embyUrl"):
            raise ValueError("Save an Emby connection first.")
        return {"libraries": emby_libraries(saved["embyUrl"], saved["embyKey"])}
    server = emby_url(request.get("server"))
    key = request.get("key") or (saved.get("embyKey") if server == saved.get("embyUrl") else None)
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", key):
        raise ValueError("Enter the Emby API key (Emby Dashboard, Advanced, API Keys).")
    version, name = emby_info(server, key)
    if action == "emby-save":
        saved.update(embyUrl=server, embyKey=key)
        write(SETTINGS, saved)
    return {"server": server, "key": True, "version": version, "name": name}


def main(request):
    action = request.get("action")
    if action == "settings":
        saved = read(SETTINGS, {})
        try:
            options = rename_options.validate(saved.get("options"))
        except ValueError:
            options = rename_options.defaults()
        return {"formats": rename_options.templates(saved.get("formats"), saved.get("options")), "options": options,
                "emby": bool(saved.get("embyKey")),
                "libraries": [{"path": str(folder), "kind": kind, "name": name, "available": site_config.available(folder)}
                              for folder, kind, name in site_config.LIBRARIES]}
    if action in {"emby-settings", "emby-test", "emby-save", "emby-libraries"}:
        return emby_connection(action, request)
    if action == "save":
        saved = read(SETTINGS, {})
        saved["formats"] = formats(request)
        saved["options"] = rename_options.validate(request.get("options"))
        write(SETTINGS, saved)
        return {"emby": bool(saved.get("embyKey"))}
    if action == "recent":
        return recent()
    if action in {"scan", "apply", "undo"}:
        STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (STATE / "rename.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("Another rename scan, apply or undo is running. Try again when it finishes.") from None
            return {"scan": scan, "apply": apply, "undo": undo}[action](request)
    raise ValueError("Invalid rename request.")


if __name__ == "__main__":
    try:
        emit({"result": main(json.loads(sys.stdin.buffer.readline(32768)))})
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
        emit({"error": str(error)})
