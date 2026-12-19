/* Rename naming options: the technical section (see rename-options.js). */
(() => {
    let values = {};
    RenameOptions.register("technical", {
        render(container, saved) {
            values = { ...saved };
        },
        read() {
            return { ...values };
        },
    });
})();
