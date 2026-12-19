/* Rename naming options: the characters section (see rename-options.js). */
(() => {
    let values = {};
    RenameOptions.register("characters", {
        render(container, saved) {
            values = { ...saved };
        },
        read() {
            return { ...values };
        },
    });
})();
