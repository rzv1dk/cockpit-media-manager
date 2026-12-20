/* Rename naming options: the characters section (see rename-options.js and rename_chars.py).
   The example under the controls applies the same rules as rename_chars.clean. */
(() => {
    const LOOKALIKE_COLON = "\ua789";
    const DEFAULTS = {
        colon: " - ", reserved: " ", quotes: false, clockTimes: true, ampersand: false,
        tidyDashes: false, maxLength: 255, shorten: false,
    };
    const COLONS = [
        [" - ", "Space, dash, space ( - )"],
        ["-", "Dash (-)"],
        [" ", "Space"],
        ["", "Remove it"],
        [".", "Full stop (.)"],
        [LOOKALIKE_COLON, `Lookalike colon (${LOOKALIKE_COLON})`],
    ];
    const RESERVED = [[" ", "Space"], ["-", "Dash (-)"], ["_", "Underscore (_)"], ["", "Remove them"]];
    const CHECKS = [
        ["quotes", "Change double quotes to single quotes"],
        ["clockTimes", "Join clock times (10:30 PM becomes 1030 PM)"],
        ["ampersand", "Change & to \"and\""],
        ["tidyDashes", "Tidy dashes (\" - - \" becomes \" - \", and a dash left at the start or end is removed)"],
    ];
    const EXAMPLES = [
        "Mission: Impossible (1996) - [1080p-AVC-AAC-1.4Mbps]",
        "Show (2020) - S01E02 - Part 1: \"Who?\" at 10:30 PM & After",
    ];
    const controls = {};
    let values = { ...DEFAULTS };
    let example;

    function clean(text, options) {
        if (options.clockTimes) {
            text = text.replace(/(?<![\p{L}\p{N}_])(\p{Nd}{1,2})\s*[.:]\s*([0-5]\p{Nd})\s*([AP])\.?M\.?(?![\p{L}\p{N}_])/giu,
                (_, hour, minute, half) => `${hour}${minute} ${half.toUpperCase()}M`);
        }
        if (options.ampersand) text = text.replaceAll("&", " and ");
        text = text.replaceAll(":", options.colon);
        if (options.quotes) text = text.replaceAll("\"", "'");
        text = text.replace(/[/\\*?"<>|]/g, options.reserved);
        text = text.replace(/[\x00-\x1f]/g, " ").split(/\s+/).filter(Boolean).join(" ");
        if (options.tidyDashes) {
            text = text.replace(/ -(?: -)+(?= |$)/g, " -");
            text = text.replace(/^(?:-(?: |$))+|(?: -)+$/g, "").trim();
        }
        return text.replace(/[. ]+$/, "");
    }

    function select(key, label, choices) {
        const wrap = document.createElement("label");
        const input = document.createElement("select");
        input.id = `opt-characters-${key}`;
        for (const [value, text] of choices) input.append(new Option(text, value));
        input.value = values[key];
        controls[key] = input;
        wrap.append(label, input);
        return wrap;
    }

    function checkbox(key, label) {
        const wrap = document.createElement("label");
        wrap.className = "checkbox";
        const input = document.createElement("input");
        input.type = "checkbox";
        input.id = `opt-characters-${key}`;
        input.checked = values[key];
        controls[key] = input;
        wrap.append(input, ` ${label}`);
        return wrap;
    }

    function note(text) {
        const paragraph = document.createElement("p");
        paragraph.className = "note";
        paragraph.textContent = text;
        return paragraph;
    }

    function read() {
        const result = {};
        for (const [key, input] of Object.entries(controls)) {
            if (input.type === "checkbox") result[key] = input.checked;
            else if (input.type === "number") result[key] = input.value.trim() === "" ? null : Number(input.value);
            else result[key] = input.value;
        }
        return result;
    }

    function update() {
        const options = { ...values, ...read() };
        example.replaceChildren("Example: ");
        EXAMPLES.forEach((text, index) => {
            const code = document.createElement("code");
            code.textContent = clean(text, options);
            example.append(index ? " and " : "", code);
        });
        example.append(".");
    }

    RenameOptions.register("characters", {
        title: "Characters and length",
        render(container, saved, changed) {
            values = { ...DEFAULTS, ...saved };
            const row = document.createElement("div");
            row.className = "encode-options";
            row.append(select("colon", "Replace a colon (:) with", COLONS),
                select("reserved", "Replace / \\ * ? \" < > | with", RESERVED));
            const length = document.createElement("label");
            const number = document.createElement("input");
            number.type = "number";
            number.id = "opt-characters-maxLength";
            number.min = "100";
            number.max = "255";
            number.step = "1";
            number.required = true;
            number.value = String(values.maxLength);
            controls.maxLength = number;
            length.append("Longest filename (bytes)", number);
            row.append(length);
            container.append(row,
                note(`The lookalike colon (${LOOKALIKE_COLON}) is a different character that only looks like a colon. ` +
                    "Some players may not match it, and Windows or SMB clients may show it oddly."));
            for (const [key, label] of CHECKS) container.append(checkbox(key, label));
            container.append(checkbox("shorten", "Shorten names that are too long instead of skipping them"),
                note("The length includes the extension; letters outside English can take 2 to 4 bytes each, " +
                    "and the folder's own limit still applies. Shortening cuts the episode title at a word break " +
                    "(for a movie, the title), keeps the year, episode number and technical tag, " +
                    "and leaves room for subtitle files."));
            example = document.createElement("p");
            example.className = "note";
            example.id = "opt-characters-example";
            container.append(example);
            for (const input of Object.values(controls)) {
                const event = input.type === "checkbox" || input.tagName === "SELECT" ? "change" : "input";
                input.addEventListener(event, () => {
                    update();
                    changed();
                });
            }
            update();
        },
        read() {
            return Object.keys(controls).length ? read() : { ...values };
        },
    });
})();
