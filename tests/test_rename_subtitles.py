#!/usr/bin/python3
"""Rename subtitle naming: language codes for every language the iso-codes package lists, region
and script tags, SDH, forced and default flags, languages read from inside subtitle files, and
the options on the Rename page. The defaults must name every English subtitle exactly as the
earlier rule (library_naming.sidecar_name) did. Runs offline in a temporary folder."""
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / "payload/libexec/cockpit-disk-usage-queue"))

with tempfile.TemporaryDirectory() as folder:
    base = Path(folder).resolve()
    os.environ["HOME"] = str(base / "home")
    os.environ["XDG_STATE_HOME"] = str(base / "home/.local/state")
    import library_naming as naming  # noqa: E402
    import rename_options  # noqa: E402
    import rename_subtitles as subs  # noqa: E402

    DEFAULTS = subs.validate({})
    target = base / "Movie (2020) - [1080p-AVC-AAC-1.4Mbps].mkv"

    def rename(tail, options=None, prefix="stem", old="Old.Name", folder=base / "missing"):
        sidecar = folder / (old + tail)
        return subs.name(sidecar, target, prefix, tail, subs.validate(options or {}))

    def check(tail, expected, options=None, **extra):
        got = rename(tail, options, **extra)
        want = target.stem + expected if expected.startswith((".", "-", "_")) else expected
        assert got == want, f"{tail!r} with {options}: got {got!r}, expected {want!r}"

    # Options: defaults, partial settings, and refusals.
    assert DEFAULTS == {"enabled": True, "languages": "all", "codeStyle": "2", "sdhName": "sdh",
                        "defaultFlag": True, "region": True, "detect": True,
                        "unknownLanguage": "keep", "keepNumber": True}
    assert rename_options.defaults()["subtitles"] == DEFAULTS
    assert subs.validate({"codeStyle": "3"})["codeStyle"] == "3"
    assert rename_options.validate({"subtitles": {"sdhName": "cc"}})["subtitles"]["sdhName"] == "cc"
    for bad, message in (({"colour": 1}, "Unknown subtitle option: colour."),
                         ({"codeStyle": 2}, "Invalid subtitle option: codeStyle."),
                         ({"codeStyle": "4"}, "Invalid subtitle option: codeStyle."),
                         ({"sdhName": "SDH"}, "Invalid subtitle option: sdhName."),
                         ({"languages": "none"}, "Invalid subtitle option: languages."),
                         ({"unknownLanguage": "drop"}, "Invalid subtitle option: unknownLanguage."),
                         ({"enabled": "yes"}, "Invalid subtitle option: enabled."),
                         ({"region": 1}, "Invalid subtitle option: region."),
                         ({"detect": None}, "Invalid subtitle option: detect."),
                         ({"defaultFlag": 0}, "Invalid subtitle option: defaultFlag."),
                         ({"keepNumber": []}, "Invalid subtitle option: keepNumber.")):
        try:
            subs.validate(bad)
        except ValueError as error:
            assert str(error) == message, (bad, error)
        else:
            raise AssertionError(f"accepted {bad}")
    try:
        rename_options.validate({"subtitles": "on"})
    except ValueError as error:
        assert str(error) == "Invalid subtitles options."
    else:
        raise AssertionError("accepted a non-object subtitles section")

    # Defaults match the earlier rule for every English subtitle it coded, and "english" matches
    # it for every name at all. Generated from the words it knew, mixed case, every separator,
    # with and without other words, for every subtitle and sidecar extension and both prefixes.
    words = ["en", "EN", "eng", "English", "sdh", "SDH", "hi", "cc", "CC", "forced", "Forced",
             "foreign", "default", "fr", "1080p", "x", "2", "Director", "it", "pt", "br"]
    extensions = sorted(naming.SUBTITLE_EXTENSIONS) + [".SRT", ".nfo", ".jpg", ".txt"]
    coded = compared = 0

    def earlier_coded(tail, extension):
        """The earlier rule's own test for an English subtitle it renamed."""
        found = re.findall(r"[a-z0-9]+", tail.removesuffix(extension).lower())
        return (extension.lower() in naming.SUBTITLE_EXTENSIONS and {"en", "eng", "english"} & set(found)
                and not set(found) - {"en", "eng", "english", "sdh", "hi", "cc", "forced", "foreign", "default"})

    for count in range(4):
        for combination in itertools.product(words, repeat=count):
            if count == 3 and len({w.lower() for w in combination}) < 3:
                continue
            separators = (itertools.product([".", "-", "_", " "], repeat=count) if count < 3
                          else [(".", ".", "."), ("_", ".", " ")])
            for separators in separators:
                text = "".join(s + w for s, w in zip(separators, combination))
                for extension in extensions:
                    tail = text + extension
                    if not tail.startswith((".", "-", "_")):
                        continue
                    for prefix in ("stem", "name"):
                        sidecar = base / "missing" / ("Old.Name" + tail)
                        earlier = naming.sidecar_name(sidecar, target, prefix, tail)
                        english = subs.name(sidecar, target, prefix, tail, subs.validate({"languages": "english"}))
                        assert english == earlier, (tail, prefix, english, earlier)
                        compared += 1
                        if earlier_coded(tail, extension):
                            coded += 1
                            got = subs.name(sidecar, target, prefix, tail, DEFAULTS)
                            assert got == earlier, (tail, prefix, got, earlier)
    assert coded > 1000 and compared > 50000, (coded, compared)
    # Odd characters the earlier rule treated as separators still give the same English names.
    for tail in (".en★.srt", ".enß.srt", ".en.日本語.srt", ".English (SDH).srt", ".en..forced.srt", ".en-fr.srt"):
        sidecar = base / "missing" / ("Old.Name" + tail)
        assert rename(tail) == naming.sidecar_name(sidecar, target, "stem", tail), tail

    # Languages, names and codes, across many languages.
    for tail, expected in (
            (".en.srt", ".en.srt"), (".eng.srt", ".en.srt"), (".English.srt", ".en.srt"),
            (".fr.srt", ".fr.srt"), (".fre.srt", ".fr.srt"), (".fra.srt", ".fr.srt"),
            (".French.srt", ".fr.srt"), (".Français.srt", ".fr.srt"), (".FRENCH.SRT", ".fr.srt"),
            (".de.srt", ".de.srt"), (".ger.srt", ".de.srt"), (".deu.ass", ".de.ass"),
            (".German.srt", ".de.srt"), (".Deutsch.srt", ".de.srt"), (".ger.deu.German.srt", ".de.srt"),
            (".es.srt", ".es.srt"), (".spa.srt", ".es.srt"), (".Spanish.srt", ".es.srt"),
            (".Español.srt", ".es.srt"), (".Castilian.srt", ".es.srt"),
            (".it.srt", ".it.srt"), (".ita.srt", ".it.srt"), (".Italian.srt", ".it.srt"),
            (".nl.srt", ".nl.srt"), (".dut.srt", ".nl.srt"), (".Dutch.srt", ".nl.srt"), (".Flemish.srt", ".nl.srt"),
            (".sv.srt", ".sv.srt"), (".swe.srt", ".sv.srt"), (".Swedish.srt", ".sv.srt"),
            (".no.srt", ".no.srt"), (".nor.srt", ".no.srt"), (".nob.srt", ".nb.srt"),
            (".Norwegian Bokmål.srt", ".nb.srt"), (".da.srt", ".da.srt"), (".fi.srt", ".fi.srt"),
            (".ice.srt", ".is.srt"), (".pl.srt", ".pl.srt"), (".Polish.srt", ".pl.srt"),
            (".cze.srt", ".cs.srt"), (".Čeština.srt", ".cs.srt"), (".hu.srt", ".hu.srt"),
            (".rum.srt", ".ro.srt"), (".gre.srt", ".el.srt"), (".Greek.srt", ".el.srt"),
            (".Modern Greek.srt", ".el.srt"), (".tr.srt", ".tr.srt"), (".Türkçe.srt", ".tr.srt"),
            (".ru.srt", ".ru.srt"), (".rus.srt", ".ru.srt"), (".Русский.srt", ".ru.srt"),
            (".uk.srt", ".uk.srt"), (".ar.srt", ".ar.srt"), (".Arabic.srt", ".ar.srt"),
            (".he.srt", ".he.srt"), (".heb.srt", ".he.srt"), (".per.srt", ".fa.srt"), (".Farsi.srt", ".fa.srt"),
            (".hin.srt", ".hi.srt"), (".Hindi.srt", ".hi.srt"), (".th.srt", ".th.srt"),
            (".vie.srt", ".vi.srt"), (".ind.srt", ".id.srt"), (".may.srt", ".ms.srt"),
            (".ja.srt", ".ja.srt"), (".jpn.srt", ".ja.srt"), (".Japanese.srt", ".ja.srt"), (".日本語.srt", ".ja.srt"),
            (".ko.srt", ".ko.srt"), (".kor.srt", ".ko.srt"), (".한국어.srt", ".ko.srt"),
            (".zh.srt", ".zh.srt"), (".chi.srt", ".zh.srt"), (".zho.srt", ".zh.srt"), (".Chinese.srt", ".zh.srt"),
            (".Mandarin.srt", ".zh.srt"), (".Cantonese.srt", ".yue.srt"),
            (".haw.srt", ".haw.srt"), (".Hawaiian.srt", ".haw.srt"), (".Klingon.srt", ".tlh.srt"),
            (".fil.srt", ".fil.srt"), (".Filipino.srt", ".fil.srt"),
            (".cy.srt", ".cy.srt"), (".Welsh.srt", ".cy.srt"), (".Scottish Gaelic.srt", ".gd.srt"),
            ("-fr.srt", ".fr.srt"), ("_fr.srt", ".fr.srt"), (".fr.vtt", ".fr.vtt"), (".fr.SUP", ".fr.sup")):
        check(tail, expected)
    # The video's full name as the prefix (Old.Name.mkv.fr.srt) is replaced by the new stem.
    check(".fr.srt", ".fr.srt", prefix="name", old="Old.Name.mkv")

    # Regions and scripts.
    for tail, expected in (
            (".pt-BR.srt", ".pt-BR.srt"), (".pt_br.srt", ".pt-BR.srt"), (".pt.br.srt", ".pt-BR.srt"),
            (".por-BR.srt", ".pt-BR.srt"), (".Portuguese (Brazil).srt", ".pt-BR.srt"),
            (".Brazilian Portuguese.srt", ".pt-BR.srt"), (".Portuguese.Brazilian.srt", ".pt-BR.srt"),
            (".pt-PT.srt", ".pt-PT.srt"), (".European Portuguese.srt", ".pt-PT.srt"),
            (".zh-Hans.srt", ".zh-Hans.srt"), (".zh_hant.srt", ".zh-Hant.srt"), (".zh.hans.srt", ".zh-Hans.srt"),
            (".zh-TW.srt", ".zh-TW.srt"), (".zh.tw.srt", ".zh-TW.srt"), (".zh-Hant-TW.srt", ".zh-Hant-TW.srt"),
            (".Chinese (Simplified).srt", ".zh-Hans.srt"), (".Traditional Chinese.srt", ".zh-Hant.srt"),
            (".简体中文.srt", ".zh-Hans.srt"), (".繁體中文.srt", ".zh-Hant.srt"),
            (".zh-HK.srt", ".zh-HK.srt"), (".yue-HK.srt", ".yue-HK.srt"), (".cmn-Hans.srt", ".cmn-Hans.srt"),
            (".es-419.srt", ".es-419.srt"), (".es.419.srt", ".es-419.srt"),
            (".Spanish (Latin America).srt", ".es-419.srt"), (".Spanish.Latin.American.srt", ".es-419.srt"),
            (".es-ES.srt", ".es-ES.srt"), (".es-MX.srt", ".es-MX.srt"), (".fr-CA.srt", ".fr-CA.srt"),
            (".fr.ca.srt", ".fr-CA.srt"), (".French Canadian.srt", ".fr-CA.srt"),
            (".en-US.srt", ".en-US.srt"), (".en.us.srt", ".en-US.srt"), (".en-GB.srt", ".en-GB.srt"),
            (".en_gb.sdh.srt", ".en-GB.sdh.srt"), (".sr-Latn.srt", ".sr-Latn.srt"), (".sr.cyrl.srt", ".sr-Cyrl.srt"),
            (".de-AT.forced.srt", ".de-AT.forced.srt"), (".nl-BE.srt", ".nl-BE.srt")):
        check(tail, expected)
    check(".pt-BR.srt", ".pt.srt", {"region": False})
    check(".zh-Hant-TW.forced.srt", ".zh.forced.srt", {"region": False})
    check(".Brazilian Portuguese.srt", ".por-BR.srt", {"codeStyle": "3"})

    # Flags, their order and their spellings.
    for tail, expected in (
            (".en.sdh.srt", ".en.sdh.srt"), (".en.hi.srt", ".en.sdh.srt"), (".en.cc.srt", ".en.sdh.srt"),
            (".English.Hearing Impaired.srt", ".en.sdh.srt"), (".en.hearing-impaired.srt", ".en.sdh.srt"),
            (".fr.SDH.srt", ".fr.sdh.srt"), (".SDH.French.srt", ".fr.sdh.srt"),
            (".de.forced.srt", ".de.forced.srt"), (".foreign.German.srt", ".de.forced.srt"),
            (".default.forced.sdh.es.srt", ".es.sdh.forced.default.srt"),
            (".pt-BR.default.srt", ".pt-BR.default.srt"), (".Hard of Hearing.ita.srt", ".it.sdh.srt"),
            (".hi.hin.srt", ".hi.sdh.srt")):
        check(tail, expected)
    check(".en.sdh.forced.default.srt", ".en.cc.forced.default.srt", {"sdhName": "cc"})
    check(".fr.hi.srt", ".fr.hi.srt", {"sdhName": "hi"})
    check(".en.default.srt", ".en.srt", {"defaultFlag": False})
    check(".en.sdh.srt", ".eng.sdh.srt", {"codeStyle": "3"})
    for tail, expected in ((".fr.srt", ".fre.srt"), (".deu.srt", ".ger.srt"), (".zh.srt", ".chi.srt"),
                           (".nl.srt", ".dut.srt"), (".el.srt", ".gre.srt"), (".cs.srt", ".cze.srt"),
                           (".ja.srt", ".jpn.srt"), (".haw.srt", ".haw.srt")):
        check(tail, expected, {"codeStyle": "3"})

    # Track numbers keep two subtitles in one language apart.
    check(".en.2.srt", ".en.2.srt")
    check(".2.eng.srt", ".en.2.srt")
    check(".fre.forced.3.srt", ".fr.forced.3.srt")
    check(".eng.2.srt", "Movie (2020) - [1080p-AVC-AAC-1.4Mbps].eng.2.srt", {"keepNumber": False})
    check(".en.2020.srt", ".en.2020.srt")      # a year is not a track number
    check(".en.1.2.srt", ".en.1.2.srt")        # nor are two numbers

    # Ambiguous words and release-style names keep their tail.
    for tail in (".to.be.srt", ".is.on.srt", ".it.is.srt", ".no.it.srt", ".en.de.srt", ".eng.ger.srt",
                 ".English.French.srt", ".1080p.BluRay.srt", ".1080p.BluRay.x264.srt", ".WEB-DL.srt",
                 ".en.1080p.srt", ".Director Commentary.en.srt", ".en.Commentary.srt", ".Gothic.srt",
                 ".Bliss.srt", ".Creek.srt", ".en.cd.srt", ".en.tv.srt", ".en.uk.srt", ".es.ar.srt",
                 ".und.srt", ".mul.srt", ".zxx.srt", ".yue.srt", ".Brazilian.srt", ".Simplified.srt",
                 ".pt.br.fr.srt", ".hi.srt", ".cc.srt", ".forced.srt", ".sdh.forced.srt", ".srt", ".2.srt",
                 ".Latin.Spanish.srt", ".en.hans.tw.srt"):
        check(tail, tail)
    check(".Latin.srt", ".la.srt")
    # Other sidecars keep their tail whatever the options say.
    for tail in (".nfo", ".en.nfo", "-poster.jpg", ".fr.txt", ".en.xml"):
        for options in (None, {"unknownLanguage": "und"}, {"codeStyle": "3"}):
            check(tail, tail, options)
    check(".en.nfo", "Movie (2020) - [1080p-AVC-AAC-1.4Mbps].mkv.en.nfo", prefix="name", old="Old.mkv")
    # Off, and English only, keep every other language's tail.
    for tail in (".en.sdh.srt", ".English.srt", ".fr.srt", ".pt-BR.srt"):
        check(tail, tail, {"enabled": False})
    check(".English.SDH.srt", ".en.sdh.srt", {"languages": "english"})
    for tail in (".fr.srt", ".fre.srt", ".pt-BR.srt", ".en-US.srt", ".en.2.srt"):
        check(tail, tail, {"languages": "english"})
    # Unknown language: keep the tail (default) or name it und, only when every word is understood.
    check(".srt", ".und.srt", {"unknownLanguage": "und"})
    check(".forced.SRT", ".und.forced.srt", {"unknownLanguage": "und"})
    check(".sdh.2.srt", ".und.sdh.2.srt", {"unknownLanguage": "und"})
    check(".1080p.srt", ".1080p.srt", {"unknownLanguage": "und"})
    check(".fr.srt", ".fr.srt", {"unknownLanguage": "und"})

    # Languages recorded inside subtitle files.
    files = base / "files"
    files.mkdir()

    def write(name, content, encoding="utf-8"):
        path = files / name
        path.write_bytes(content if isinstance(content, bytes) else content.encode(encoding))
        return path

    def inside(name, content, expected, options=None, encoding="utf-8"):
        path = write(name, content, encoding)
        tail = path.name[len("Old"):]
        got = subs.name(path, target, "stem", tail, subs.validate(options or {}))
        want = target.stem + expected if expected.startswith((".", "-", "_")) else expected
        assert got == want, f"{name}: got {got!r}, expected {want!r}"

    ass = "[Script Info]\nTitle: Example\nScriptType: v4.00+\nLanguage: {}\n\n[V4+ Styles]\nFormat: Name\n"
    inside("Old.ass", ass.format("fr"), ".fr.ass")
    inside("Old.forced.ass", ass.format("en_US"), ".en-US.forced.ass")
    inside("Old.ssa", ass.format("German"), ".de.ssa")
    inside("Old.2.ass", ass.format("pt-BR"), ".pt-BR.2.ass")
    inside("Old.ass", "\ufeff" + ass.format("ja"), ".ja.ass")
    inside("Old.ass", ass.format("jpn"), ".jpn.ass", {"codeStyle": "3"})
    inside("Old.ass", ass.format("fr"), "Movie (2020) - [1080p-AVC-AAC-1.4Mbps].ass", {"detect": False})
    inside("Old.ass", ass.format("klingon please"), ".ass")                        # not a language
    inside("Old.ass", ass.format("und"), ".und.ass", {"unknownLanguage": "und"})
    inside("Old.ass", "[Script Info]\nTitle: x\n\n[Events]\nLanguage: fr\n", ".ass")  # wrong section
    inside("Old.ass", "[Script Info]\nLanguage: fr\nLanguage: de\n", ".ass")         # two languages
    inside("Old.it.ass", ass.format("fr"), ".it.ass")                                 # the name wins
    inside("Old.Commentary.ass", ass.format("fr"), ".Commentary.ass")                 # tail kept whole
    vtt = "WEBVTT\nKind: captions\nLanguage: {}\n\n00:00:01.000 --> 00:00:02.000\nHello\n"
    inside("Old.vtt", vtt.format("en"), ".en.vtt")
    inside("Old.vtt", vtt.format("es-419"), ".es-419.vtt")
    inside("Old.vtt", "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nLanguage: fr\n", ".vtt")  # cue text
    inside("Old.vtt", "Language: fr\n\n", ".vtt")                                   # not WebVTT
    inside("Old.vtt", vtt.format("de"), ".de.vtt", encoding="utf-16")              # BOM written by Python
    inside("Old.srt", "1\n00:00:01,000 --> 00:00:02,000\nLanguage: fr\nBonjour\n", ".srt")  # no guessing
    inside("Old.srt", "1\n00:00:01,000 --> 00:00:02,000\nBonjour tout le monde\n", ".und.srt",
           {"unknownLanguage": "und"})
    sami = "<SAMI><HEAD><STYLE TYPE=\"text/css\"><!--\n.{} {{ Name: Sub; lang: {}; }}\n--></STYLE></HEAD></SAMI>"
    inside("Old.smi", sami.format("KRCC", "ko-KR"), ".ko-KR.smi")
    inside("Old.smi", sami.format("ENCC", "en-US").replace("--></STYLE>", ".KRCC { lang: ko-KR; }\n--></STYLE>"), ".smi")
    idx = "# VobSub index file, v7\nsize: 720x480\n\nid: {}, index: 0\ntimestamp: 00:00:01:000, filepos: 000000000\n"
    inside("Old.idx", idx.format("fr"), ".fr.idx")
    write("Movie.idx", idx.format("de"))
    sub = write("Movie.sub", b"\x00\x00\x01\xba binary")
    assert subs.name(sub, target, "stem", ".sub", DEFAULTS) == target.stem + ".de.sub"
    assert subs.name(files / "Movie.idx", target, "stem", ".idx", DEFAULTS) == target.stem + ".de.idx"
    inside("Old.idx", idx.format("en") + idx.format("fr").split("\n\n")[1], ".idx")    # two tracks
    inside("Old.idx", idx.format("en") + "id: en, index: 1\n", ".en.idx")              # one language twice
    lone = write("Lone.sub", b"{1}{25}MicroDVD text\n")                                # no .idx beside it
    assert subs.name(lone, target, "stem", ".sub", DEFAULTS) == target.stem + ".sub"
    inside("Old.sup", b"PG\x00\x00binary", ".und.sup", {"unknownLanguage": "und"})
    # A hint past the first 64 KB is not read; a symlink or missing file is not read either.
    inside("Old.vtt", "WEBVTT\n" + "X-Note: padding\n" * 5000 + "Language: fr\n\n", ".vtt")
    (files / "Link.ass").symlink_to(files / "Old.ass")
    assert subs.name(files / "Link.ass", target, "stem", ".ass", DEFAULTS) == target.stem + ".ass"
    assert subs.detect(files / "Gone.ass") is None

    # Without the iso-codes files, a built-in list still covers the common languages.
    subs.ISO_FOLDER = base / "no-iso-codes"
    subs.load.cache_clear()
    for tail, expected in ((".fre.srt", ".fr.srt"), (".German.srt", ".de.srt"), (".pt-BR.srt", ".pt-BR.srt"),
                           (".zh.tw.srt", ".zh-TW.srt"), (".Русский.srt", ".ru.srt"), (".Cantonese.srt", ".yue.srt"),
                           (".English.SDH.srt", ".en.sdh.srt"), (".haw.srt", ".haw.srt")):
        check(tail, expected)
    check(".gre.srt", ".gre.srt", {"codeStyle": "3"})
    subs.ISO_FOLDER = Path("/usr/share/iso-codes/json")
    subs.load.cache_clear()
    assert len(subs.tables()["codes"]) > (400 if subs.ISO_FOLDER.exists() else 50)

    # The page's section: read() gives what validate() accepts, and every edit calls changed().
    node = shutil.which("node")
    if node:
        script = r"""
const fs = require("fs");
class Node {
  constructor(tag) { this.tagName = tag; this.children = []; this.listeners = {}; this.attributes = {};
                     this.textContent = ""; this.disabled = false; this.checked = false; this.value = ""; }
  append(...items) { for (const item of items) this.children.push(item); if (this.tagName === "select" && !this.value) this.value = items[0].value; }
  replaceChildren() { this.children = []; }
  setAttribute(name, value) { this.attributes[name] = value; }
  addEventListener(type, handler) { this.listeners[type] = handler; }
  all() { return [this, ...this.children.flatMap(child => child instanceof Node ? child.all() : [])]; }
}
const container = new Node("div");
global.document = { createElement: tag => new Node(tag), getElementById: id => id === "opt-subtitles" ? container : null };
eval(fs.readFileSync(process.argv[1], "utf8") + "\nglobal.RenameOptions = RenameOptions;");
eval(fs.readFileSync(process.argv[2], "utf8"));
let changes = 0;
RenameOptions.render({ subtitles: { codeStyle: "3", bogus: 1, region: "no" } }, () => { changes += 1; });
const out = { initial: RenameOptions.read().subtitles };
const byId = id => container.all().find(node => node.id === id);
out.example = byId("subtitles-example").textContent;
byId("subtitles-sdhName").value = "cc"; byId("subtitles-sdhName").listeners.change();
byId("subtitles-defaultFlag").checked = false; byId("subtitles-defaultFlag").listeners.change();
byId("subtitles-unknownLanguage").value = "und"; byId("subtitles-unknownLanguage").listeners.change();
byId("subtitles-languages").value = "english"; byId("subtitles-languages").listeners.change();
out.englishDisabled = ["region", "detect", "unknownLanguage", "keepNumber"].map(k => byId(`subtitles-${k}`).disabled);
out.englishExample = byId("subtitles-example").textContent;
byId("subtitles-enabled").checked = false; byId("subtitles-enabled").listeners.change();
out.offDisabled = byId("subtitles-codeStyle").disabled;
out.changes = changes;
out.edited = RenameOptions.read().subtitles;
RenameOptions.render({}, () => {});
out.fresh = RenameOptions.read().subtitles;
out.freshExample = byId("subtitles-example").textContent;
console.log(JSON.stringify(out));
"""
        page = root / "payload/cockpit-media-manager"
        result = json.loads(subprocess.run([node, "-e", script, str(page / "rename-options.js"),
                                            str(page / "rename-opt-subtitles.js")],
                                           check=True, capture_output=True, text=True).stdout)
        assert result["initial"] == {**DEFAULTS, "codeStyle": "3"}, result["initial"]
        assert subs.validate(result["initial"]) == result["initial"]
        assert "Movie (2020).eng.sdh.srt" in result["example"] and "Movie (2020).fre.forced.srt" in result["example"]
        assert result["changes"] == 5 and result["englishDisabled"] == [True] * 4 and result["offDisabled"]
        assert "Other languages keep their own endings" in result["englishExample"]
        assert result["edited"] == {**DEFAULTS, "codeStyle": "3", "sdhName": "cc", "defaultFlag": False,
                                    "unknownLanguage": "und", "languages": "english", "enabled": False}
        assert subs.validate(result["edited"]) == result["edited"]
        assert result["fresh"] == DEFAULTS
        assert result["freshExample"] == ("Example: Movie (2020).en.sdh.srt, Movie (2020).fr.forced.srt, "
                                          "Movie (2020).pt-BR.srt, Movie (2020).en.2.srt")
    for path in (root / "payload/libexec/cockpit-disk-usage-queue/rename_subtitles.py",
                 root / "payload/cockpit-media-manager/rename-opt-subtitles.js", Path(__file__)):
        assert "\u2014" not in path.read_text(), path
print(f"Subtitle naming tests passed ({compared:,} names compared with the earlier rule, {coded:,} English).")
