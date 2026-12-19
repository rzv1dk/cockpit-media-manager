/* Rename naming options: the subtitles section (see rename-options.js). */
(() => {
    let values = {};
    RenameOptions.register("subtitles", {
        render(container, saved) {
            values = { ...saved };
        },
        read() {
            return { ...values };
        },
    });
})();
