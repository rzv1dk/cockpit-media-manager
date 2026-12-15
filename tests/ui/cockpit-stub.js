/* Test stand-in for Cockpit's cockpit.js. cockpit.spawn posts the command to the
   test server, which runs Media Manager's own helpers from a temporary copy. */
(function () {
    function spawn(argv, options) {
        let input = "", streamer = null, rejectWith;
        const promise = new Promise((resolve, reject) => {
            rejectWith = reject;
            setTimeout(async () => {
                try {
                    const reply = await fetch("/spawn", { method: "POST",
                        body: JSON.stringify({ argv: Array.from(argv), input, superuser: (options || {}).superuser || "" }) });
                    const result = await reply.json();
                    if (result.status !== 0) { reject({ message: result.err || `exit ${result.status}`, exit_status: result.status }); return }
                    if (streamer) { streamer(result.out); resolve("") } else resolve(result.out);
                } catch (e) { reject({ message: e.message, problem: "internal-error" }) }
            }, 5);
        });
        promise.input = data => { input += data || ""; return promise };
        promise.stream = fn => { streamer = fn; return promise };
        promise.close = problem => rejectWith({ problem: problem || "terminated" });
        return promise;
    }
    window.cockpit = {
        spawn,
        script: (text, args, options) => spawn(["sh", "-c", text, ...(args || [])], options),
        file() { return { read: () => Promise.resolve(null), replace: () => Promise.resolve("tag"), watch() { return { remove() {} } }, close() {} } },
        dbus: () => ({ proxy: () => ({ Current: window.limitedAccess ? "none" : "root", wait(fn) { setTimeout(fn, 1) }, addEventListener() {} }), close() {} }),
        user: () => Promise.resolve({ name: "tester", home: "/home/tester" }),
        location: { path: [], options: {}, go() {}, replace() {} },
        jump(path) { window.__jumps = (window.__jumps || []).concat([path]) },
        hidden: false,
        transport: { wait(fn) { fn() }, host: "localhost", csrf_token: "test", uri: p => `/cockpit/${p}` },
        addEventListener() {},
        removeEventListener() {},
        format_bytes: n => `${n} B`,
        gettext: s => s,
    };
})();
