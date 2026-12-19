"""Rename: the new name of a subtitle or other sidecar that follows its video.

Subtitles are named VIDEO.<language>[-Script][-REGION][.sdh][.forced][.default][.N].ext when
everything after the video's name is recognised: a language (code or name, in any language the
iso-codes package lists), optional region or script tags, the SDH, forced and default flags, and
an optional short track number. One unrecognised word, or two different languages, keeps the
name's tail as it is, so release-style tails such as ".1080p.BluRay" and words that happen to
be language codes ("it", "no", "to") are never mistaken on their own.

When the name has no language, it can be read from the file itself where the format records it:
the "Language:" line of an ASS/SSA [Script Info] section or a WebVTT header, a single "lang:"
in a SAMI style block, or the "id:" lines of a VobSub .idx (also used for its .sub). Nothing is
guessed from the text.

DEFAULTS name English subtitles exactly as earlier versions did (VIDEO.en[.sdh][.forced][.default]
.ext); other recognised languages are now coded too. "languages": "english" restores the earlier
rule exactly. Non-subtitle sidecars (.nfo, images, .txt) always keep their tail.

This module sees one sidecar at a time: when two subtitles would get the same name, the caller
(rename-formats.py group(), naming.py) refuses the rename. A number already in the name
(Movie.en.2.srt) is kept by default so such subtitles stay apart."""

from functools import lru_cache
import json
from pathlib import Path
import re
import unicodedata

import library_naming as naming

DEFAULTS = {
    "enabled": True,          # language-coded subtitle names at all
    "languages": "all",       # "all" recognised languages, or "english" only (earlier versions)
    "codeStyle": "2",         # "2": two-letter where one exists, else three; "3": ISO 639-2/B
    "sdhName": "sdh",         # how the hearing impaired flag is written: sdh, cc or hi
    "defaultFlag": True,      # keep the .default flag
    "region": True,           # keep region and script tags (pt-BR, zh-Hant)
    "detect": True,           # read the language from the file when the name has none
    "unknownLanguage": "keep",  # "keep" the tail, or name it "und" (undetermined)
    "keepNumber": True,       # keep a short track number (.en.2) after the flags
}
CHOICES = {"languages": ("all", "english"), "codeStyle": ("2", "3"),
           "sdhName": ("sdh", "cc", "hi"), "unknownLanguage": ("keep", "und")}

ISO_FOLDER = Path("/usr/share/iso-codes/json")
NOT_LANGUAGES = {"und", "mul", "mis", "zxx", "qaa-qtz"}
# Used when the iso-codes package is missing: (639-1, 639-2/T, 639-2/B if different, English name).
FALLBACK = (
    ("ar", "ara", "", "Arabic"), ("bg", "bul", "", "Bulgarian"), ("ca", "cat", "", "Catalan"),
    ("cs", "ces", "cze", "Czech"), ("da", "dan", "", "Danish"), ("de", "deu", "ger", "German"),
    ("el", "ell", "gre", "Greek"), ("en", "eng", "", "English"), ("es", "spa", "", "Spanish"),
    ("et", "est", "", "Estonian"), ("fa", "fas", "per", "Persian"), ("fi", "fin", "", "Finnish"),
    ("fr", "fra", "fre", "French"), ("he", "heb", "", "Hebrew"), ("hi", "hin", "", "Hindi"),
    ("hr", "hrv", "", "Croatian"), ("hu", "hun", "", "Hungarian"), ("id", "ind", "", "Indonesian"),
    ("is", "isl", "ice", "Icelandic"), ("it", "ita", "", "Italian"), ("ja", "jpn", "", "Japanese"),
    ("ko", "kor", "", "Korean"), ("lt", "lit", "", "Lithuanian"), ("lv", "lav", "", "Latvian"),
    ("ms", "msa", "may", "Malay"), ("nb", "nob", "", "Norwegian Bokmal"),
    ("nl", "nld", "dut", "Dutch"), ("nn", "nno", "", "Norwegian Nynorsk"),
    ("no", "nor", "", "Norwegian"), ("pl", "pol", "", "Polish"), ("pt", "por", "", "Portuguese"),
    ("ro", "ron", "rum", "Romanian"), ("ru", "rus", "", "Russian"), ("sk", "slk", "slo", "Slovak"),
    ("sl", "slv", "", "Slovenian"), ("sr", "srp", "", "Serbian"), ("sv", "swe", "", "Swedish"),
    ("th", "tha", "", "Thai"), ("tr", "tur", "", "Turkish"), ("uk", "ukr", "", "Ukrainian"),
    ("vi", "vie", "", "Vietnamese"), ("zh", "zho", "chi", "Chinese"),
)
# Other names people use, by 639-2/T or 639-3 code. Native names are matched without accents.
EXTRA_NAMES = {
    "ara": ["arabic", "العربية"], "bul": ["български"], "ces": ["cesky", "cestina"],
    "dan": ["dansk"], "deu": ["deutsch"], "ell": ["greek", "ελληνικα"], "spa": ["espanol", "castellano"],
    "fas": ["farsi", "فارسی"], "fin": ["suomi"], "fra": ["francais"], "heb": ["עברית"],
    "hrv": ["hrvatski"], "hun": ["magyar"], "ind": ["bahasa indonesia"], "ita": ["italiano"],
    "jpn": ["日本語"], "kor": ["한국어"], "msa": ["bahasa melayu"], "nld": ["nederlands"],
    "nor": ["norsk"], "pol": ["polski"], "por": ["portugues"], "ron": ["romana"],
    "rus": ["русский"], "slk": ["slovencina"], "slv": ["slovenscina"], "srp": ["srpski", "српски"],
    "swe": ["svenska"], "tur": ["turkce"], "ukr": ["українська"], "vie": ["tieng viet"],
    "zho": ["mandarin", "中文"], "yue": ["cantonese"],
}
# Words for a region or script that may stand anywhere in the name, beside a language.
REGION_NAMES = {"brazil": "BR", "brazilian": "BR", "portugal": "PT", "european": "PT",
                "latin america": "419", "latin american": "419", "latino": "419", "latinoamericano": "419",
                "mexico": "MX", "mexican": "MX", "canada": "CA", "canadian": "CA",
                "taiwan": "TW", "hong kong": "HK", "simplified": "Hans", "traditional": "Hant",
                "简体中文": ("zho", "Hans"), "繁體中文": ("zho", "Hant"), "繁体中文": ("zho", "Hant")}
# Language names that are also everyday words, never read as a language.
COMMON_WORDS = {"afar", "bliss", "creek", "dakota", "delaware", "fang", "gothic", "mandar", "mongo",
                "occidental", "afro asiatic languages", "artificial languages", "sign languages"}
COMMON_REGIONS = {"ar", "at", "au", "be", "br", "ca", "ch", "cn", "de", "es", "fr", "gb", "hk",
                  "ie", "in", "it", "jp", "kr", "mx", "nl", "nz", "pt", "ru", "se", "sg", "tw",
                  "us", "za", "419"}
COMMON_SCRIPTS = {"hans", "hant", "latn", "cyrl"}
# Region codes that are also language codes, accepted after a full stop for these languages only
# (pt.br is Brazilian Portuguese, not Portuguese and Breton). A hyphen or underscore always works.
DOT_REGIONS = {("por", "br"), ("zho", "tw"), ("fra", "ca"), ("zho", "sg")}
SDH = {("sdh",), ("hi",), ("cc",), ("hearing", "impaired"), ("hard", "of", "hearing")}
FORCED = {("forced",), ("foreign",)}
DEFAULT = {("default",)}
# Exactly the words earlier versions knew.
LEGACY = {"en", "eng", "english", "sdh", "hi", "cc", "forced", "foreign", "default"}
TOKEN = re.compile(r"[^\W_]+")
READ_LIMIT = 64 * 1024


def validate(raw):
    from rename_options import known_keys
    known_keys(raw, DEFAULTS, "subtitle")
    result = {**DEFAULTS, **raw}
    for key, value in result.items():
        allowed = CHOICES.get(key)
        if (value not in allowed) if allowed else not isinstance(value, bool):
            raise ValueError(f"Invalid subtitle option: {key}.")
    return result


def name(sidecar, target, prefix, tail, options):
    """The sidecar's new file name (no folder). target is the video's new path."""
    options = {**DEFAULTS, **(options or {})}
    keep = getattr(target, prefix) + tail
    suffix = sidecar.suffix
    if not options["enabled"] or suffix.lower() not in naming.SUBTITLE_EXTENSIONS:
        return keep
    words = tail[:len(tail) - len(suffix)] if suffix and tail.endswith(suffix) else tail
    legacy = re.findall(r"[a-z0-9]+", words.lower())
    if {"en", "eng", "english"}.intersection(legacy) and not set(legacy) - LEGACY:
        found = parse([("", token, token) for token in legacy], legacy=True)
    elif options["languages"] == "english":
        return keep
    else:
        found = parse(tokens(words))
        if found and not options["keepNumber"] and found["number"]:
            return keep
        if found and not found["language"] and options["detect"]:
            hint = detect(sidecar)
            found = {**found, **hint} if hint else found
        if found and not found["language"]:
            if options["unknownLanguage"] != "und":
                return keep
            found["language"] = "und"
    if not found:
        return keep
    return target.stem + flags(found, options) + suffix.lower()


def flags(found, options):
    """.code[-Script][-REGION][.sdh][.forced][.default][.N] for a parsed name."""
    language = found["language"]
    if language == "und":
        code = "und"
    else:
        two, bibliographic, terminology = tables()["records"][language]
        code = bibliographic if options["codeStyle"] == "3" else (two or terminology)
    if options["region"]:
        if found["script"]:
            code += "-" + found["script"]
        if found["region"]:
            code += "-" + found["region"]
    parts = [code]
    if found["sdh"]:
        parts.append(options["sdhName"])
    if found["forced"]:
        parts.append("forced")
    if found["default"] and options["defaultFlag"]:
        parts.append("default")
    if found["number"]:
        parts.append(found["number"])
    return "".join("." + part for part in parts)


def tokens(text):
    """[(separator before, word, word as written)] for the words in text. Words are compared in
    lower case without accents, so Français matches francais."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    result, end = [], 0
    for match in TOKEN.finditer(text):
        result.append((text[end:match.start()], match.group().casefold(), match.group()))
        end = match.end()
    return result


def phrase(text):
    return tuple(item[1] for item in tokens(text))


def tables():
    return load(ISO_FOLDER)


@lru_cache(maxsize=None)
def load(folder):
    """Language lookups from the iso-codes package, or the built-in list when it is missing.

    codes      token -> language key, for ISO 639-1, 639-2/T and 639-2/B codes
    tagged     639-3 codes accepted only inside a tag with a region or script (yue-HK, cmn-Hans)
    names      phrase -> language key, for English and some native names
    records    language key -> (639-1 or "", 639-2/B, 639-2/T)
    regions    ISO 3166 two-letter region codes; scripts: ISO 15924 four-letter codes"""
    records, codes, names, tagged = {}, {}, {}, {}
    regions, scripts = set(COMMON_REGIONS), set(COMMON_SCRIPTS)
    try:
        rows = json.loads((folder / "iso_639-2.json").read_text())["639-2"]
    except (OSError, ValueError, KeyError, TypeError):
        rows = [{"alpha_2": two, "alpha_3": term, "bibliographic": bib, "name": english}
                for two, term, bib, english in FALLBACK]
    for row in rows:
        key = row.get("alpha_3")
        if not isinstance(key, str) or key in NOT_LANGUAGES or not re.fullmatch(r"[a-z]{3}", key):
            continue
        two, bib = row.get("alpha_2") or "", row.get("bibliographic") or key
        records[key] = (two, bib, key)
        for code in (two, key, bib):
            if code:
                codes[code] = key
        for alternative in str(row.get("name", "")).split(";"):
            alternative = re.sub(r"\(.*?\)", "", alternative).strip()
            if "," in alternative:   # "Greek, Modern" is also "Modern Greek"
                head, _, rest = alternative.partition(",")
                alternative = f"{rest.strip()} {head.strip()}"
            words = phrase(alternative)
            if words:
                names.setdefault(words, key)
    try:
        for row in json.loads((folder / "iso_639-3.json").read_text())["639-3"]:
            code = row.get("alpha_3")
            if (isinstance(code, str) and re.fullmatch(r"[a-z]{3}", code) and code not in codes
                    and row.get("type") == "L" and row.get("scope") in {"I", "M"}):
                tagged[code] = code
                records.setdefault(code, ("", code, code))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    records.setdefault("yue", ("", "yue", "yue"))
    try:
        regions |= {row["alpha_2"].lower()
                    for row in json.loads((folder / "iso_3166-1.json").read_text())["3166-1"]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    try:
        scripts |= {row["alpha_4"].lower()
                    for row in json.loads((folder / "iso_15924.json").read_text())["15924"]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    for key, extra in EXTRA_NAMES.items():
        if key in records:
            for words in extra:
                names.setdefault(phrase(words), key)
    for words in list(names):
        if words in SDH | FORCED | DEFAULT or " ".join(words) in COMMON_WORDS or (
                len(words) == 1 and words[0] in codes):
            del names[words]
    phrases = {**{words: ("name", key) for words, key in names.items()},
               **{phrase(words): ("place", value) for words, value in REGION_NAMES.items()},
               **{words: ("sdh", True) for words in SDH}, **{words: ("forced", True) for words in FORCED},
               **{words: ("default", True) for words in DEFAULT}}
    return {"records": records, "codes": codes, "names": names, "tagged": tagged,
            "regions": regions, "scripts": scripts, "phrases": phrases,
            "longest": max(len(words) for words in phrases)}


def parse(items, legacy=False):
    """What a subtitle name says, or None when any word is not recognised or it names two languages.

    items are (separator, word, word as written) triples. A region or script code counts only
    straight after a language (see tag_part); region and script words (Brazilian, Simplified)
    may stand anywhere."""
    table = tables()
    found = {"language": None, "region": None, "script": None, "sdh": False, "forced": False,
             "default": False, "number": None}
    phrases, longest = table["phrases"], table["longest"]
    after_language = False

    def set_once(key, value):
        if found[key] not in (None, value):
            return False
        found[key] = value
        return True

    index = 0
    while index < len(items):
        separator, word, written = items[index]
        kind = value = None
        size = 1
        for size in range(min(longest, len(items) - index), 0, -1):
            words = tuple(item[1] for item in items[index:index + size])
            if words in phrases:
                kind, value = phrases[words]
                break
        else:
            size = 1
        joined = "-" in separator or "_" in separator
        if kind in {"sdh", "forced", "default"}:
            found[kind] = True
            after_language = False
        elif legacy:
            if word not in LEGACY:
                return None
            found["language"] = "eng"
        elif after_language and size == 1 and tag_part(found["language"], word, written, joined, table):
            if len(word) == 4:
                if found["region"] or not set_once("script", word.title()):
                    return None
            else:
                if not set_once("region", word.upper()):
                    return None
                after_language = False
        elif kind == "name" or (size == 1 and word in table["codes"]) or (
                joined_tag(items, index) and word in table["tagged"]):
            key = value if kind == "name" else table["codes"].get(word) or table["tagged"][word]
            if not set_once("language", key):
                return None
            after_language = True
        elif kind == "place":
            language, place = value if isinstance(value, tuple) else (None, value)
            if language and not set_once("language", language):
                return None
            if not set_once("script" if len(place) == 4 else "region", place):
                return None
            after_language = False
        elif re.fullmatch(r"\d{1,2}", word) and not found["number"]:
            found["number"] = word
            after_language = False
        else:
            return None
        index += size
    if (found["region"] or found["script"]) and not found["language"]:
        return None
    return found


def tag_part(language, word, written, joined, table):
    """True when word, straight after a language, is its script or region rather than a new word.

    Joined by a hyphen or underscore (pt-BR, zh_Hant), any ISO 3166 region or ISO 15924 script
    counts, but a region that is also a language code must be written in capitals (en-FR, not
    en-fr, which may mean English and French). After a full stop or space only common regions
    and scripts count, and never one that is also a language code (en.de is two languages).
    The pairs in DOT_REGIONS (pt.br, zh.tw) are always a region."""
    if (language, word) in DOT_REGIONS:
        return True
    if len(word) == 4:
        return word in (table["scripts"] if joined else COMMON_SCRIPTS)
    if word in table["codes"]:
        return joined and written.isupper() and word in table["regions"]
    return word in (table["regions"] if joined else COMMON_REGIONS)


def joined_tag(items, index):
    """True when the word at index is joined to the next by a hyphen or underscore (yue-HK)."""
    return index + 1 < len(items) and ("-" in items[index + 1][0] or "_" in items[index + 1][0])


def language_tag(text):
    """The language (and region) a header value such as "en-US", "eng" or "English" names."""
    found = parse(tokens(text))
    if not found or not found["language"] or found["sdh"] or found["forced"] or found["number"]:
        return None
    return {key: found[key] for key in ("language", "region", "script")}


def head(path):
    """Up to READ_LIMIT characters of a text file, or "" when it can't be read."""
    try:
        if path.is_symlink() or not path.is_file():
            return ""
        with path.open("rb") as handle:
            data = handle.read(READ_LIMIT)
    except OSError:
        return ""
    for bom, encoding in ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
        if data.startswith(bom):
            return data[len(bom):].decode(encoding, "replace")
    return data.decode("utf-8", "replace")


def detect(sidecar):
    """The language recorded inside a subtitle file, only where its format has a place for it."""
    extension = sidecar.suffix.lower()
    values = []
    if extension in {".ass", ".ssa"}:
        section = None
        for line in head(sidecar).splitlines():
            line = line.strip()
            if line.startswith("[") and line.endswith("]"):
                section = line.lower()
            elif section == "[script info]":
                match = re.fullmatch(r"language\s*:\s*(.+)", line, re.I)
                if match:
                    values.append(match.group(1))
    elif extension == ".vtt":
        lines = head(sidecar).splitlines()
        if lines and lines[0].startswith("WEBVTT"):
            for line in lines[1:]:
                if not line.strip() or "-->" in line:
                    break
                match = re.fullmatch(r"language\s*:\s*(.+)", line.strip(), re.I)
                if match:
                    values.append(match.group(1))
    elif extension in {".smi", ".sami"}:
        style = re.search(r"<style[^>]*>(.*?)</style>", head(sidecar), re.I | re.S)
        if style:
            values = re.findall(r"\blang\s*:\s*([A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,4})*)", style.group(1), re.I)
    elif extension in {".idx", ".sub"}:
        index = sidecar if extension == ".idx" else next(
            (path for path in (sidecar.with_suffix(".idx"), sidecar.with_suffix(".IDX")) if path.is_file()), None)
        if index is not None:
            values = re.findall(r"^\s*id\s*:\s*([A-Za-z]{2,3})\s*,\s*index\s*:", head(index), re.I | re.M)
    tags = [language_tag(value.strip()) for value in values]
    if not tags or None in tags or any(tag != tags[0] for tag in tags):
        return None
    return tags[0]
