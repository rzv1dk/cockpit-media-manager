/* Rename naming options: the folders section (see rename-options.js). */
(() => {
    let values = {};
    RenameOptions.register("folders", {
        render(container, saved) {
            values = { ...saved };
        },
        read() {
            return { ...values };
        },
    });
})();
