/* Rename naming options: the subtitles section (see rename-options.js).
   Values match rename_subtitles.py DEFAULTS and CHOICES. */
(() => {
    const DEFAULTS = {
        enabled: true, languages: "all", codeStyle: "2", sdhName: "sdh", defaultFlag: true,
        region: true, detect: true, unknownLanguage: "keep", keepNumber: true,
    };
    const CHOICES = {
        languages: [["all", "All recognised languages"], ["english", "English only (as earlier versions)"]],
        codeStyle: [["2", "Two letters where possible (en, fr, pt)"], ["3", "Three letters (eng, fre, por)"]],
        sdhName: [["sdh", ".sdh"], ["cc", ".cc"], ["hi", ".hi"]],
        unknownLanguage: [["keep", "Keep the name as it is"], ["und", "Name it .und (undetermined)"]],
    };
    const MOVIE = "Movie (2020)";
    let values = { ...DEFAULTS };
    let controls = {};
    let example = null;

    function valid(key, value) {
        return CHOICES[key] ? CHOICES[key].some(([option]) => option === value) : typeof value === "boolean";
    }

    function code(two, three) {
        return values.codeStyle === "3" ? three : two;
    }

    function flags(language, region, extra) {
        const tag = language + (values.region && region ? `-${region}` : "");
        const parts = [tag];
        if (extra.sdh) parts.push(values.sdhName);
        if (extra.forced) parts.push("forced");
        if (extra.default && values.defaultFlag) parts.push("default");
        if (extra.number) parts.push(extra.number);
        return `${MOVIE}.${parts.join(".")}.srt`;
    }

    function describe() {
        if (!values.enabled) return "Subtitles keep everything after the video's name, for example Movie (2020).English.SDH.srt.";
        const names = [flags(code("en", "eng"), "", { sdh: true })];
        if (values.languages === "english") {
            names.push(flags(code("en", "eng"), "", { forced: true, default: true }));
            return `Example: ${names.join(", ")}. Other languages keep their own endings.`;
        }
        names.push(flags(code("fr", "fre"), "", { forced: true }), flags(code("pt", "por"), "BR", {}));
        if (values.keepNumber) names.push(flags(code("en", "eng"), "", { number: "2" }));
        if (values.unknownLanguage === "und") names.push(`${MOVIE}.und.srt`);
        return `Example: ${names.join(", ")}`;
    }

    function update() {
        const off = !values.enabled;
        const english = values.languages === "english";
        for (const [key, control] of Object.entries(controls)) {
            if (key === "enabled") continue;
            control.disabled = off || (english && ["region", "detect", "unknownLanguage", "keepNumber"].includes(key));
        }
        example.textContent = describe();
    }

    function select(key, text, changed) {
        const label = document.createElement("label");
        const input = document.createElement("select");
        input.id = `subtitles-${key}`;
        for (const [value, name] of CHOICES[key]) {
            const option = document.createElement("option");
            option.value = value;
            option.textContent = name;
            input.append(option);
        }
        input.value = values[key];
        input.addEventListener("change", () => {
            values[key] = input.value;
            update();
            changed();
        });
        controls[key] = input;
        label.append(text, input);
        return label;
    }

    function checkbox(key, text, changed) {
        const label = document.createElement("label");
        label.className = "checkbox";
        const input = document.createElement("input");
        input.type = "checkbox";
        input.id = `subtitles-${key}`;
        input.checked = values[key];
        input.addEventListener("change", () => {
            values[key] = input.checked;
            update();
            changed();
        });
        controls[key] = input;
        label.append(input, ` ${text}`);
        return label;
    }

    RenameOptions.register("subtitles", {
        render(container, saved, changed) {
            values = { ...DEFAULTS };
            for (const [key, value] of Object.entries(saved || {})) {
                if (key in DEFAULTS && valid(key, value)) values[key] = value;
            }
            controls = {};
            changed = changed || (() => {});
            const intro = document.createElement("p");
            intro.className = "note";
            intro.textContent = "Subtitles that follow a video get its new name plus a language code and flags, in this order: "
                + "language, region, hearing impaired, forced, default, track number. A name with any word that is not "
                + "recognised, or with two languages, keeps its own ending.";
            const choices = document.createElement("div");
            choices.className = "encode-options";
            choices.append(
                select("languages", "Languages", changed),
                select("codeStyle", "Language codes", changed),
                select("sdhName", "Hearing impaired flag", changed),
                select("unknownLanguage", "When the language is unknown", changed),
            );
            example = document.createElement("p");
            example.className = "note";
            example.id = "subtitles-example";
            example.setAttribute("aria-live", "polite");
            container.append(
                intro,
                checkbox("enabled", "Add language codes to subtitle names", changed),
                choices,
                checkbox("region", "Keep region and script (pt-BR, zh-Hant)", changed),
                checkbox("defaultFlag", "Keep the .default flag", changed),
                checkbox("keepNumber", "Keep a track number (.en.2) so two subtitles in one language stay apart", changed),
                checkbox("detect", "Read the language from the file when the name has none (.ass, .ssa, .vtt, .smi, .idx and its .sub)", changed),
                example,
            );
            update();
        },
        read() {
            return { ...values };
        },
    });
})();
