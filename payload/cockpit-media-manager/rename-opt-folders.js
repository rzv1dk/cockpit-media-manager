/* Rename naming options: the folders section (see rename-options.js). Turned on, videos and
   their sidecars move into folders named by these formats, for example Title (Year)/ for a
   movie and Show (Year)/Season 01/ for an episode. rename_folders.py checks the same shape. */
(() => {
    const DEFAULTS = {
        enabled: false,
        movieFolder: "{title} ({year})",
        showFolder: "{show} ({year})",
        seasonFolder: "Season {season}",
        specials: "season",
        tidy: true,
    };
    const EXAMPLE_MOVIE = { title: "Example Movie", year: "2016" };
    const EXAMPLE_SHOW = { show: "Example Show", year: "2020" };
    let values = { ...DEFAULTS };

    const fill = (template, fields) => template.replace(/\{(\w+)\}/g, (text, name) => fields[name] ?? text);

    function seasonFolder(number) {
        if (number === 0 && values.specials === "specials") return "Specials";
        return fill(values.seasonFolder, {
            ...EXAMPLE_SHOW, season: String(number).padStart(2, "0"), seasonNumber: String(number),
        });
    }

    function example() {
        if (!values.enabled) return "Off: files are renamed inside their current folders.";
        const show = fill(values.showFolder, EXAMPLE_SHOW);
        return `Movie: ${fill(values.movieFolder, EXAMPLE_MOVIE)}/Example Movie (2016).mkv · ` +
            `Episode: ${show}/${seasonFolder(1)}/Example Show (2020) - S01E01.mkv · ` +
            `Special: ${show}/${seasonFolder(0)}/Example Show (2020) - S00E01.mkv`;
    }

    function checkbox(key, text, update) {
        const label = document.createElement("label");
        label.className = "checkbox";
        const input = document.createElement("input");
        input.type = "checkbox";
        input.id = `opt-folders-${key}`;
        input.checked = values[key];
        // The form's text inputs are made wide by "#format-settings input"; a checkbox keeps its own size.
        input.style.width = "auto";
        input.addEventListener("change", () => update(key, input.checked));
        label.append(input, ` ${text}`);
        return label;
    }

    function textField(key, text, update) {
        const label = document.createElement("label");
        const input = document.createElement("input");
        input.type = "text";
        input.id = `opt-folders-${key}`;
        input.maxLength = 200;
        input.spellcheck = false;
        input.value = values[key];
        input.addEventListener("input", () => update(key, input.value));
        label.append(text, input);
        return label;
    }

    function note(text) {
        const line = document.createElement("p");
        line.className = "note";
        line.textContent = text;
        return line;
    }

    RenameOptions.register("folders", {
        title: "Folders",
        render(container, saved, changed) {
            values = { ...DEFAULTS, ...saved };
            const preview = note("");
            preview.id = "opt-folders-example";
            preview.setAttribute("aria-live", "polite");
            const update = (key, value) => {
                values[key] = value;
                preview.textContent = `Example: ${example()}`;
                changed();
            };
            const specials = document.createElement("label");
            const select = document.createElement("select");
            select.id = "opt-folders-specials";
            select.style.width = "min(100%, 50rem)";  // as wide as the format inputs above it
            for (const [value, text] of [["season", "Season folder format (Season 00)"], ["specials", "A folder named Specials"]]) {
                select.add(new Option(text, value, false, values.specials === value));
            }
            select.addEventListener("change", () => update("specials", select.value));
            specials.append("Specials (season 0)", select);
            preview.textContent = `Example: ${example()}`;
            container.append(
                checkbox("enabled", "Move videos and their sidecars into movie, show and season folders", update),
                textField("movieFolder", "Movie folder", update),
                textField("showFolder", "Show folder", update),
                textField("seasonFolder", "Season folder", update),
                specials,
                checkbox("tidy", "Remove a folder once its last video and sidecars have moved out and nothing else is in it", update),
                note("Movie folder fields: {title}, {year}. Show folder fields: {show}, {year}. " +
                    "Season folder fields: {season} (01), {seasonNumber} (1), {show}, {year}. " +
                    "Folders are made inside the same library when the rename is applied, and undo removes them again. " +
                    "Files in a Specials folder are skipped by later scans, like extras."),
                preview,
            );
        },
        read() {
            return { ...values };
        },
    });
})();
