/* Rename naming options: the technical section (see rename-options.js). Choose which details
   make up {technical}, in what order, and how they are written. The values match
   rename_tags.py validate(); the defaults name the tag as earlier versions did. */
(() => {
    const DEFAULTS = {
        parts: ["resolution", "videoCodec", "audioCodec", "bitrate"],
        hdrStyle: "codec",
        audioDetail: false,
        resolutionStyle: "1080p",
        bitrateUnit: "Mbps",
        brackets: "[]",
        separator: "-",
    };
    const PARTS = {
        resolution: "Resolution",
        hdr: "HDR type",
        videoCodec: "Video codec",
        audioCodec: "Audio codec",
        audioChannels: "Audio channels",
        bitrate: "Bitrate",
    };
    const CHOICES = {
        hdrStyle: ["HDR", [["codec", "Added to the video codec (HEVC HDR)"],
                           ["part", "Its own part (HDR10, HDR10+, DV, HLG)"],
                           ["off", "Not shown"]]],
        brackets: ["Brackets", [["[]", "Square [ ]"], ["()", "Round ( )"], ["{}", "Curly { }"], ["", "None"]]],
        separator: ["Separator", [["-", "Hyphen (-)"], [" ", "Space"], [".", "Full stop (.)"],
                                  ["_", "Underscore (_)"], [" - ", "Spaced hyphen ( - )"]]],
        resolutionStyle: ["Resolution", [["1080p", "Height (1080p, 2160p)"], ["4K", "4K for 2160p"]]],
        bitrateUnit: ["Bitrate unit", [["Mbps", "Mbps, one decimal"], ["kbps", "kbps, whole number"]]],
    };
    // The example line: a 2160p HEVC HDR10 file with 5.1 EAC3 Atmos audio at 18.2 Mbps.
    const SAMPLE = { resolution: 2160, videoCodec: "HEVC", hdr: "HDR10", codecHdr: " HDR", audioCodec: "EAC3",
                     audioDetail: "EAC3 Atmos", audioChannels: "5.1", bitrate: 18.2e6 };

    let values = { ...DEFAULTS };
    let order = [];
    let included = new Set();
    let changed = () => {};
    let list;
    let example;

    function element(tag, props = {}, ...children) {
        const node = document.createElement(tag);
        Object.assign(node, props);
        node.append(...children);
        return node;
    }

    function sample(options) {
        const video = SAMPLE.videoCodec + (options.hdrStyle === "codec" ? SAMPLE.codecHdr : "");
        const bitrate = options.bitrateUnit === "Mbps"
            ? `${(SAMPLE.bitrate / 1e6).toFixed(1)}Mbps` : `${Math.round(SAMPLE.bitrate / 1e3)}kbps`;
        const text = {
            resolution: options.resolutionStyle === "4K" ? "4K" : `${SAMPLE.resolution}p`,
            hdr: SAMPLE.hdr,
            videoCodec: video,
            audioCodec: options.audioDetail ? SAMPLE.audioDetail : SAMPLE.audioCodec,
            audioChannels: SAMPLE.audioChannels,
            bitrate,
        };
        const shown = options.parts.map(part => text[part]);
        return options.brackets.slice(0, 1) + shown.join(options.separator) + options.brackets.slice(1);
    }

    function read() {
        return { ...values, parts: order.filter(part => included.has(part)) };
    }

    function refresh() {
        const options = read();
        if (options.parts.length) {
            example.replaceChildren("Example: ", element("code", { textContent: sample(options) }));
        } else {
            example.replaceChildren("Choose at least one part for the technical tag.");
        }
    }

    function edited() {
        refresh();
        changed();
    }

    function drawList() {
        list.replaceChildren(element("legend", { textContent: "Parts, in order" }));
        order.forEach((part, index) => {
            const box = element("input", { type: "checkbox", checked: included.has(part) });
            box.dataset.part = part;
            // The HDR type is a part only with the "Its own part" HDR style.
            box.disabled = part === "hdr" && values.hdrStyle !== "part";
            box.addEventListener("change", () => {
                if (box.checked) included.add(part); else included.delete(part);
                edited();
            });
            const label = element("label", { className: "checkbox" }, box, ` ${PARTS[part]}`);
            if (box.disabled) {
                label.append(element("span", { className: "note", textContent: "\u00a0(choose HDR: Its own part to use it)" }));
            }
            const up = element("button", { type: "button", textContent: "Up", disabled: index === 0 });
            const down = element("button", { type: "button", textContent: "Down", disabled: index === order.length - 1 });
            up.setAttribute("aria-label", `Move ${PARTS[part]} up`);
            down.setAttribute("aria-label", `Move ${PARTS[part]} down`);
            up.addEventListener("click", () => move(index, -1));
            down.addEventListener("click", () => move(index, 1));
            const row = element("div", { className: "form-actions actions" }, up, down, label);
            row.dataset.part = part;
            list.append(row);
        });
    }

    function move(index, step) {
        const target = index + step;
        [order[index], order[target]] = [order[target], order[index]];
        drawList();
        // Keep the keyboard on the moved part: the same button, or the other one at either end.
        const [up, down] = list.querySelectorAll(`div[data-part="${order[target]}"] button`);
        const same = step < 0 ? up : down;
        (same.disabled ? (step < 0 ? down : up) : same).focus();
        edited();
    }

    function select(key) {
        const [title, options] = CHOICES[key];
        const input = element("select", { id: `opt-technical-${key}` },
            ...options.map(([value, text]) => element("option", { value, textContent: text })));
        input.value = values[key];
        input.addEventListener("change", () => {
            values[key] = input.value;
            if (key === "hdrStyle") {
                if (input.value === "part") included.add("hdr"); else included.delete("hdr");
                drawList();
            }
            edited();
        });
        return element("label", {}, title, input);
    }

    RenameOptions.register("technical", {
        render(container, saved, onChange) {
            changed = onChange || (() => {});
            values = { ...DEFAULTS };
            for (const key of Object.keys(DEFAULTS)) {
                if (saved && key in saved) values[key] = saved[key];
            }
            const parts = Array.isArray(values.parts) ? values.parts.filter(part => part in PARTS) : DEFAULTS.parts;
            included = new Set(parts);
            // The chosen parts in their order, with each other part placed after the one it
            // follows in the usual order, so ticking it shows it where it is usually wanted.
            order = [...included];
            let previous = -1;
            for (const part of Object.keys(PARTS)) {
                if (included.has(part)) {
                    previous = order.indexOf(part);
                } else {
                    order.splice(previous + 1, 0, part);
                    previous += 1;
                }
            }
            delete values.parts;

            list = element("fieldset", { id: "opt-technical-parts" });
            const detail = element("input", { type: "checkbox", id: "opt-technical-audioDetail", checked: values.audioDetail === true });
            detail.addEventListener("change", () => {
                values.audioDetail = detail.checked;
                edited();
            });
            example = element("p", { id: "opt-technical-example" });
            container.append(
                element("p", { className: "note" },
                    "Tick the details to include in {technical}, and use Up and Down to set their order. "
                    + "Each is also a field of its own: {resolution}, {hdr} (SDR for files without HDR), "
                    + "{videoCodec}, {audioCodec}, {audioChannels} and {bitrate}."),
                list,
                element("div", { className: "actions" },
                    select("hdrStyle"), select("brackets"), select("separator"),
                    select("resolutionStyle"), select("bitrateUnit")),
                element("p", {}, element("label", { className: "checkbox" }, detail,
                    " Show DTS-HD MA, DTS-X and Atmos in the audio codec when the file reports them")),
                example,
            );
            drawList();
            refresh();
        },
        read,
    });
})();
