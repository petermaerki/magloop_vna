(() => {
    const databaseName = "magloop_vna";
    const storeName = "calibrations";

    function openDatabase() {
        return new Promise((resolve, reject) => {
            if (!globalThis.indexedDB) {
                reject(new Error("IndexedDB is unavailable"));
                return;
            }
            const request = indexedDB.open(databaseName, 1);
            let blocked = false;
            request.onupgradeneeded = () => {
                request.result.createObjectStore(storeName);
            };
            request.onblocked = () => {
                blocked = true;
                reject(new Error("IndexedDB upgrade is blocked by another tab"));
            };
            request.onerror = () => reject(request.error);
            request.onsuccess = () => {
                if (blocked) {
                    request.result.close();
                } else {
                    resolve(request.result);
                }
            };
        });
    }

    async function transaction(mode, action) {
        const db = await openDatabase();
        try {
            return await new Promise((resolve, reject) => {
                const tx = db.transaction(storeName, mode);
                const request = action(tx.objectStore(storeName));
                let result = null;
                request.onsuccess = () => { result = request.result ?? null; };
                tx.oncomplete = () => resolve(result);
                tx.onabort = () => reject(tx.error || request.error || new Error("IndexedDB transaction aborted"));
            });
        } finally {
            db.close();
        }
    }

    globalThis.calibrationStore = {
        load: async (deviceId, part) =>
            (await transaction("readonly", store => store.get([deviceId, part]))) ?? "",
        save: (deviceId, part, data) =>
            transaction("readwrite", store => store.put(data, [deviceId, part])),
        remove: (deviceId, part) =>
            transaction("readwrite", store => store.delete([deviceId, part])),
        loadSetting: async (name) =>
            (await transaction("readonly", store => store.get(["settings", name, "value"]))) ?? "",
        saveSetting: (name, data) =>
            transaction("readwrite", store => store.put(data, ["settings", name, "value"])),
    };

    function download(data, filename, type) {
        const url = URL.createObjectURL(new Blob([data], { type }));
        const link = document.createElement("a");
        link.href = url;
        link.download = filename;
        try {
            document.body.appendChild(link);
            link.click();
        } finally {
            link.remove();
            setTimeout(() => URL.revokeObjectURL(url), 0);
        }
    }

    globalThis.calibrationFiles = {
        suggestS1pPrefix(mode, frequency) {
            const now = new Date();
            const pad = value => String(value).padStart(2, "0");
            const date = [now.getFullYear(), now.getMonth() + 1, now.getDate()].map(pad).join("");
            const time = [now.getHours(), now.getMinutes()].map(pad).join("");
            return `${date}_${time}_${mode}_${frequency ? `${frequency}MHz_` : ""}`;
        },
        saveS1p(data, filename) {
            download(data, filename, "text/plain");
        },
        save(data, text) {
            const now = new Date();
            const pad = value => String(value).padStart(2, "0");
            const date = [now.getFullYear(), now.getMonth() + 1, now.getDate()].map(pad).join("");
            const time = [now.getHours(), now.getMinutes(), now.getSeconds()].map(pad).join("");
            const description = text.trim()
                .replace(/[<>:"/\\|?*\u0000-\u001f]/g, "_")
                .replace(/\s+/g, "_")
                .replace(/\.+$/g, "") || "calibration";
            download(data, `${date}_${time}_${description}.json`, "application/json");
        },
    };
})();
