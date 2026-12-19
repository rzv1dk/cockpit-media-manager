/* Naming options on the Rename page. Each section (technical tag, characters, subtitles, folders)
   lives in its own rename-opt-*.js file and registers here with:
     RenameOptions.register(name, { title, render(container, values, changed), read() })
   render draws the section's controls from its saved values and calls changed() on every edit;
   read() returns the section's values in the shape its Python module (rename_*.py) accepts.
   rename-formats.js loads, saves and sends the whole object. */
const RenameOptions = (() => {
    const sections = new Map();
    let saved = {};
    let onChange = () => {};

    function register(name, section) {
        sections.set(name, section);
    }

    function render(values, changed) {
        saved = values || {};
        onChange = changed || (() => {});
        for (const [name, section] of sections) {
            const container = document.getElementById(`opt-${name}`);
            if (!container) continue;
            container.replaceChildren();
            section.render(container, saved[name] || {}, () => onChange(name));
        }
    }

    function read() {
        const result = {};
        for (const [name, section] of sections) result[name] = section.read();
        return result;
    }

    return { register, render, read };
})();
